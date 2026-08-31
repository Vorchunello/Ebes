"""
Базовый фетчер: таймауты, повторы, единый формат ошибок и точка подключения кэша.

Слой инфраструктуры — единственное место, где проект ходит наружу. Ядро сюда
не заглядывает: оно получает уже добытые числа аргументами (см. `ARCHITECTURE.md`,
граница 1↔2).

Что даёт этот модуль наследникам
--------------------------------
Конкретный фетчер отвечает только за то, какой адрес дёрнуть и как разобрать ответ.
Всё остальное — здесь, в одном месте и одинаково для всех источников: таймаут,
политика повторов, приведение любой внешней неприятности к своему набору исключений
и обращение к кэшу до похода в сеть.

Транспорт подставляется, а не жёстко зашит
------------------------------------------
HTTP-клиент передаётся объектом `Transport`. По умолчанию это `RequestsTransport`,
но в тестах на его место встаёт заглушка — поэтому логику повторов и обработки
статусов можно проверять без сети и без моков библиотеки. То же и со `sleep`:
пауза между попытками передаётся вызовом, иначе тесты повторов ждали бы по-настоящему.

Секреты
-------
Ключи API приходят обычными параметрами запроса, поэтому наследник перечисляет их
имена в `secret_params`. Такие параметры вырезаются из ключа кэша и из текста ошибок:
в сообщение об ошибке и в базу кэша ключ попасть не должен (SEC-05).
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

import requests

# Сколько символов тела ответа попадает в текст ошибки. Больше и не нужно:
# сообщение читает человек, а не парсер, а полный ответ может быть огромным.
ERROR_BODY_LIMIT = 200

REDACTED = "<скрыто>"


# ---------------------------------------------------------------------------
# Ошибки
# ---------------------------------------------------------------------------


class FetcherError(Exception):
    """
    Общий предок всех ошибок слоя данных.

    Вызывающему достаточно поймать его одного: что бы ни случилось внизу —
    оборванное соединение, таймаут, 500 от сервера или неразобранный JSON, —
    наружу выходит эта иерархия, а не исключения `requests` и `json`.
    """


class TransportError(FetcherError):
    """Источник не ответил: сеть, таймаут, DNS, оборванное соединение."""


class HTTPStatusError(FetcherError):
    """Источник ответил, но статусом, означающим отказ."""

    def __init__(self, message: str, *, status: int) -> None:
        super().__init__(message)
        self.status = status


class RateLimitError(HTTPStatusError):
    """Источник ответил 429: превышен лимит обращений."""


class ParseError(FetcherError):
    """Ответ получен, но разобрать его не удалось."""


# ---------------------------------------------------------------------------
# Транспорт и кэш
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RawResponse:
    """Ответ источника до разбора: статус и тело."""

    status: int
    body: str


class Transport(Protocol):
    """
    Способ сходить наружу.

    Реализация обязана привести отказ соединения к `TransportError`. Статус
    ответа она не проверяет: решение о том, какие статусы считать поводом
    повторить, принимает фетчер.
    """

    def __call__(self, *, url: str, params: Mapping[str, Any], timeout: float) -> RawResponse:
        ...


class Cache(Protocol):
    """Кэш ответов. Реализация появится в `data/cache.py` (T011)."""

    def get(self, key: str) -> str | None:
        ...

    def set(self, key: str, value: str) -> None:
        ...


class RequestsTransport:
    """Транспорт по умолчанию — поверх `requests`."""

    def __call__(self, *, url: str, params: Mapping[str, Any], timeout: float) -> RawResponse:
        try:
            response = requests.get(url, params=dict(params), timeout=timeout)
        except requests.RequestException as exc:
            # Наружу не должно вылетать ничего из requests: вызывающий не обязан
            # знать, каким клиентом мы ходим в сеть.
            raise TransportError(f"источник не ответил: {exc}") from exc
        return RawResponse(status=response.status_code, body=response.text)


# ---------------------------------------------------------------------------
# Политика повторов
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetryPolicy:
    """
    Когда и сколько раз повторять запрос.

    Повторяются только отказы, которые могут пройти сами: обрыв связи и статусы
    из `retry_statuses`. Ответ 401 или 404 повторять бессмысленно — он таким
    и останется, а лишние попытки лишь задержат сообщение об ошибке.

    Атрибуты:
        attempts: сколько всего попыток, считая первую; не меньше одной
        initial_backoff: пауза перед вторым заходом, в секундах
        backoff_factor: во сколько раз растёт пауза с каждой попыткой
        retry_statuses: статусы ответа, при которых имеет смысл повторить
    """

    attempts: int = 3
    initial_backoff: float = 0.5
    backoff_factor: float = 2.0
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})

    def __post_init__(self) -> None:
        if self.attempts < 1:
            raise ValueError(f"attempts: нужна хотя бы одна попытка, получено {self.attempts}")
        if self.initial_backoff < 0:
            raise ValueError(
                f"initial_backoff: пауза не может быть отрицательной, "
                f"получено {self.initial_backoff}"
            )
        if self.backoff_factor < 1:
            raise ValueError(
                f"backoff_factor: пауза не должна сокращаться, получено {self.backoff_factor}"
            )
        object.__setattr__(self, "retry_statuses", frozenset(self.retry_statuses))


NO_RETRY = RetryPolicy(attempts=1)


# ---------------------------------------------------------------------------
# Базовый фетчер
# ---------------------------------------------------------------------------


class BaseFetcher:
    """
    Общее поведение всех фетчеров.

    Наследник задаёт `source_name`, при необходимости `secret_params`, и строит
    адреса. Сеть, повторы, ошибки и кэш он не трогает.

    Атрибуты класса:
        source_name: имя источника, попадает в текст ошибок и в ключ кэша.
            Обязательно — фетчер без имени не отличить в логе от любого другого
        secret_params: имена параметров, которые нельзя показывать и нельзя
            класть в ключ кэша (SEC-05)
    """

    source_name: str = ""
    secret_params: frozenset[str] = frozenset()

    def __init__(
        self,
        *,
        transport: Transport | None = None,
        timeout: float = 10.0,
        retry_policy: RetryPolicy | None = None,
        cache: Cache | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """
        Аргументы:
            transport: чем ходить наружу; по умолчанию `RequestsTransport`
            timeout: таймаут одного запроса в секундах, строго больше нуля.
                Запрос без таймаута может висеть до конца света и подвесить
                вместе с собой прогон симуляции
            retry_policy: политика повторов; по умолчанию три попытки
            cache: кэш ответов; без него каждый вызов идёт в сеть
            sleep: чем выдерживать паузу между попытками
        """
        if not type(self).source_name.strip():
            raise TypeError(
                f"{type(self).__name__}: нужно задать source_name — "
                f"по нему источник опознаётся в ошибках и в кэше"
            )
        if timeout <= 0:
            raise ValueError(f"timeout: должен быть больше нуля, получено {timeout}")

        self.transport: Transport = transport if transport is not None else RequestsTransport()
        self.timeout = timeout
        self.retry_policy = retry_policy if retry_policy is not None else RetryPolicy()
        self.cache = cache
        self.sleep = sleep

    # -- секреты и ключ кэша ------------------------------------------------

    def public_params(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """Параметры без секретов — то, что можно показать и записать."""
        return {
            name: (REDACTED if name in self.secret_params else value)
            for name, value in params.items()
        }

    def cache_key(self, url: str, params: Mapping[str, Any]) -> str:
        """
        Ключ кэша по адресу и несекретным параметрам.

        Ключ API в него не входит намеренно: он не должен попасть в базу кэша,
        а два запроса, различающиеся только ключом, возвращают одни и те же данные.
        """
        public = {
            name: value for name, value in params.items() if name not in self.secret_params
        }
        payload = json.dumps(
            {"source": self.source_name, "url": url, "params": public},
            sort_keys=True,
            ensure_ascii=False,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]
        return f"{self.source_name}:{digest}"

    # -- запросы ------------------------------------------------------------

    def fetch_text(self, *, url: str, params: Mapping[str, Any] | None = None) -> str:
        """
        Получить тело ответа: сначала из кэша, при промахе — из сети.

        Исключения:
            TransportError: источник не ответил и попытки исчерпаны
            RateLimitError: источник ответил 429
            HTTPStatusError: источник ответил отказным статусом
        """
        query = dict(params or {})
        key = self.cache_key(url, query)

        if self.cache is not None:
            cached = self.cache.get(key)
            if cached is not None:
                return cached

        body = self._request_with_retries(url, query)

        if self.cache is not None:
            self.cache.set(key, body)
        return body

    def fetch_json(self, *, url: str, params: Mapping[str, Any] | None = None) -> Any:
        """
        То же, что `fetch_text`, но с разбором JSON.

        Исключения:
            ParseError: ответ пришёл, но JSON в нём не разобрался
        """
        body = self.fetch_text(url=url, params=params)
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise ParseError(
                f"{self.source_name}: ответ не разобрался как JSON ({exc}). "
                f"Начало ответа: {body[:ERROR_BODY_LIMIT]!r}"
            ) from exc

    # -- внутреннее ---------------------------------------------------------

    def _request_with_retries(self, url: str, params: Mapping[str, Any]) -> str:
        policy = self.retry_policy
        delay = policy.initial_backoff
        last_error: FetcherError | None = None

        for attempt in range(1, policy.attempts + 1):
            try:
                response = self.transport(url=url, params=params, timeout=self.timeout)
            except TransportError as exc:
                last_error = exc
            else:
                if 200 <= response.status < 300:
                    return response.body

                error = self._status_error(url, params, response)
                if response.status not in policy.retry_statuses:
                    # Отказ, который сам не пройдёт: 401, 404 и подобные.
                    # Повторять его — только тянуть время.
                    raise error
                last_error = error

            if attempt < policy.attempts:
                self.sleep(delay)
                delay *= policy.backoff_factor

        assert last_error is not None  # цикл не может завершиться без ошибки
        raise last_error

    def _status_error(
        self,
        url: str,
        params: Mapping[str, Any],
        response: RawResponse,
    ) -> HTTPStatusError:
        message = (
            f"{self.source_name}: ответ {response.status} на {url} "
            f"с параметрами {self.public_params(params)}. "
            f"Тело: {response.body[:ERROR_BODY_LIMIT]!r}"
        )
        if response.status == 429:
            return RateLimitError(message, status=response.status)
        return HTTPStatusError(message, status=response.status)
