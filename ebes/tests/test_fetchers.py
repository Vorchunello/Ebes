"""
Тесты базового фетчера (T007).

Сети здесь нет: транспорт и пауза подставляются заглушками, поэтому повторы
проверяются мгновенно и детерминированно. Тесты конкретных фетчеров
(World Bank, Alpha Vantage, цена металла) появятся тут же и будут использовать
`responses` — они относятся к T032 и пока не написаны.

Отдельно проверяется, что ключ API не попадает ни в ключ кэша, ни в текст
ошибки: утечка секрета в лог или в базу — это SEC-05.
"""

import json

import pytest
import requests

from data.fetchers.base import (
    NO_RETRY,
    BaseFetcher,
    HTTPStatusError,
    ParseError,
    RateLimitError,
    RawResponse,
    RequestsTransport,
    RetryPolicy,
    TransportError,
)


class FakeTransport:
    """Транспорт-заглушка: отдаёт заготовленные ответы по очереди."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, *, url, params, timeout):
        self.calls.append({"url": url, "params": dict(params), "timeout": timeout})
        outcome = self.outcomes.pop(0) if self.outcomes else RawResponse(200, "ok")
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeCache:
    """Кэш в памяти, повторяющий протокол `Cache`."""

    def __init__(self, initial=None):
        self.storage = dict(initial or {})
        self.reads = []
        self.writes = []

    def get(self, key):
        self.reads.append(key)
        return self.storage.get(key)

    def set(self, key, value):
        self.writes.append((key, value))
        self.storage[key] = value


class RecordingSleep:
    """Пауза-заглушка: ничего не ждёт, но помнит запрошенные задержки."""

    def __init__(self):
        self.delays = []

    def __call__(self, seconds):
        self.delays.append(seconds)


class DemoFetcher(BaseFetcher):
    source_name = "demo"
    secret_params = frozenset({"apikey"})


def make(transport=None, **kwargs):
    kwargs.setdefault("sleep", RecordingSleep())
    return DemoFetcher(transport=transport or FakeTransport(), **kwargs)


# ---------------------------------------------------------------------------
# Удачный путь
# ---------------------------------------------------------------------------


def test_returns_body_on_success():
    fetcher = make(FakeTransport(RawResponse(200, "тело")))
    assert fetcher.fetch_text(url="https://example.test/data") == "тело"


def test_passes_url_params_and_timeout_to_transport():
    transport = FakeTransport(RawResponse(200, "ok"))
    fetcher = make(transport, timeout=3.5)
    fetcher.fetch_text(url="https://example.test/x", params={"country": "kz"})

    assert transport.calls[0]["url"] == "https://example.test/x"
    assert transport.calls[0]["params"] == {"country": "kz"}
    assert transport.calls[0]["timeout"] == 3.5


def test_fetch_json_parses_the_body():
    payload = {"gdp": [1, 2, 3]}
    fetcher = make(FakeTransport(RawResponse(200, json.dumps(payload))))
    assert fetcher.fetch_json(url="https://example.test/j") == payload


def test_fetch_json_raises_parse_error_on_garbage():
    fetcher = make(FakeTransport(RawResponse(200, "<html>not json</html>")))
    with pytest.raises(ParseError, match="JSON"):
        fetcher.fetch_json(url="https://example.test/j")


# ---------------------------------------------------------------------------
# Повторы
# ---------------------------------------------------------------------------


def test_retries_after_transport_failure_and_succeeds():
    transport = FakeTransport(TransportError("обрыв"), RawResponse(200, "ok"))
    fetcher = make(transport)
    assert fetcher.fetch_text(url="https://example.test/") == "ok"
    assert len(transport.calls) == 2


def test_retries_on_retryable_status():
    transport = FakeTransport(RawResponse(503, "перегрузка"), RawResponse(200, "ok"))
    fetcher = make(transport)
    assert fetcher.fetch_text(url="https://example.test/") == "ok"
    assert len(transport.calls) == 2


def test_gives_up_after_exhausting_attempts():
    transport = FakeTransport(*[TransportError("обрыв")] * 3)
    fetcher = make(transport)
    with pytest.raises(TransportError):
        fetcher.fetch_text(url="https://example.test/")
    assert len(transport.calls) == 3


def test_does_not_retry_a_permanent_refusal():
    """
    404 сам не пройдёт.

    Повторять его — только задерживать сообщение об ошибке, поэтому запрос
    уходит ровно один раз и паузы не выдерживаются.
    """
    transport = FakeTransport(RawResponse(404, "нет такого"))
    sleep = RecordingSleep()
    fetcher = make(transport, sleep=sleep)

    with pytest.raises(HTTPStatusError) as caught:
        fetcher.fetch_text(url="https://example.test/")

    assert caught.value.status == 404
    assert len(transport.calls) == 1
    assert sleep.delays == []


def test_rate_limit_gets_its_own_error_type():
    transport = FakeTransport(*[RawResponse(429, "слишком часто")] * 3)
    fetcher = make(transport)
    with pytest.raises(RateLimitError) as caught:
        fetcher.fetch_text(url="https://example.test/")
    assert caught.value.status == 429


def test_backoff_grows_between_attempts():
    transport = FakeTransport(*[TransportError("обрыв")] * 3)
    sleep = RecordingSleep()
    fetcher = make(
        transport,
        sleep=sleep,
        retry_policy=RetryPolicy(attempts=3, initial_backoff=0.5, backoff_factor=2.0),
    )
    with pytest.raises(TransportError):
        fetcher.fetch_text(url="https://example.test/")

    # Пауз на одну меньше, чем попыток: после последней ждать уже нечего.
    assert sleep.delays == [0.5, 1.0]


def test_no_retry_policy_makes_a_single_attempt():
    transport = FakeTransport(TransportError("обрыв"), RawResponse(200, "ok"))
    fetcher = make(transport, retry_policy=NO_RETRY)
    with pytest.raises(TransportError):
        fetcher.fetch_text(url="https://example.test/")
    assert len(transport.calls) == 1


# ---------------------------------------------------------------------------
# Кэш
# ---------------------------------------------------------------------------


def test_cache_hit_does_not_touch_the_network():
    transport = FakeTransport()
    cache = FakeCache()
    fetcher = make(transport, cache=cache)
    url = "https://example.test/data"

    key = fetcher.cache_key(url, {})
    cache.storage[key] = "из кэша"

    assert fetcher.fetch_text(url=url) == "из кэша"
    assert transport.calls == []


def test_cache_miss_stores_the_response():
    transport = FakeTransport(RawResponse(200, "свежее"))
    cache = FakeCache()
    fetcher = make(transport, cache=cache)

    assert fetcher.fetch_text(url="https://example.test/data") == "свежее"
    assert cache.writes == [(fetcher.cache_key("https://example.test/data", {}), "свежее")]


def test_failed_request_is_not_cached():
    transport = FakeTransport(*[RawResponse(500, "упало")] * 3)
    cache = FakeCache()
    fetcher = make(transport, cache=cache)

    with pytest.raises(HTTPStatusError):
        fetcher.fetch_text(url="https://example.test/")
    assert cache.writes == []


def test_without_cache_every_call_goes_to_the_network():
    transport = FakeTransport(RawResponse(200, "a"), RawResponse(200, "b"))
    fetcher = make(transport)
    fetcher.fetch_text(url="https://example.test/")
    fetcher.fetch_text(url="https://example.test/")
    assert len(transport.calls) == 2


def test_different_params_get_different_cache_keys():
    fetcher = make()
    url = "https://example.test/"
    assert fetcher.cache_key(url, {"country": "kz"}) != fetcher.cache_key(url, {"country": "tr"})


def test_cache_key_does_not_depend_on_parameter_order():
    fetcher = make()
    url = "https://example.test/"
    assert fetcher.cache_key(url, {"a": 1, "b": 2}) == fetcher.cache_key(url, {"b": 2, "a": 1})


# ---------------------------------------------------------------------------
# Секреты
# ---------------------------------------------------------------------------


def test_api_key_stays_out_of_the_cache_key():
    """
    Ключ API не попадает в ключ кэша.

    Два запроса, различающиеся только ключом, возвращают одни и те же данные,
    поэтому и запись в кэше у них общая — а секрет в базу не уезжает (SEC-05).
    """
    fetcher = make()
    url = "https://example.test/"
    with_key = fetcher.cache_key(url, {"symbol": "XAU", "apikey": "секрет-1"})
    other_key = fetcher.cache_key(url, {"symbol": "XAU", "apikey": "секрет-2"})
    without = fetcher.cache_key(url, {"symbol": "XAU"})

    assert with_key == other_key == without
    assert "секрет" not in with_key


def test_api_key_is_redacted_in_error_messages():
    transport = FakeTransport(RawResponse(404, "нет"))
    fetcher = make(transport)

    with pytest.raises(HTTPStatusError) as caught:
        fetcher.fetch_text(url="https://example.test/", params={"apikey": "секрет-в-логе"})

    message = str(caught.value)
    assert "секрет-в-логе" not in message
    assert "<скрыто>" in message


def test_secret_is_still_sent_to_the_source():
    """Скрывать ключ надо в логах и кэше, но источнику он нужен целым."""
    transport = FakeTransport(RawResponse(200, "ok"))
    fetcher = make(transport)
    fetcher.fetch_text(url="https://example.test/", params={"apikey": "настоящий"})
    assert transport.calls[0]["params"]["apikey"] == "настоящий"


# ---------------------------------------------------------------------------
# Единый формат ошибок
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcome",
    [TransportError("обрыв"), RawResponse(500, "упало"), RawResponse(404, "нет")],
)
def test_every_failure_is_a_fetcher_error(outcome):
    """Наружу выходит только своя иерархия — ни requests, ни json не протекают."""
    from data.fetchers.base import FetcherError

    fetcher = make(FakeTransport(*[outcome] * 3))
    with pytest.raises(FetcherError):
        fetcher.fetch_text(url="https://example.test/")


def test_requests_exception_is_converted_to_transport_error(monkeypatch):
    def boom(*args, **kwargs):
        raise requests.ConnectTimeout("не достучались")

    monkeypatch.setattr(requests, "get", boom)
    with pytest.raises(TransportError, match="не ответил"):
        RequestsTransport()(url="https://example.test/", params={}, timeout=1.0)


def test_error_message_names_the_source():
    fetcher = make(FakeTransport(RawResponse(404, "нет")))
    with pytest.raises(HTTPStatusError, match="demo"):
        fetcher.fetch_text(url="https://example.test/")


# ---------------------------------------------------------------------------
# Настройка фетчера
# ---------------------------------------------------------------------------


def test_source_name_is_required():
    class Nameless(BaseFetcher):
        pass

    with pytest.raises(TypeError, match="source_name"):
        Nameless()


def test_timeout_must_be_positive():
    with pytest.raises(ValueError, match="timeout"):
        DemoFetcher(timeout=0)


def test_default_transport_is_requests():
    assert isinstance(DemoFetcher().transport, RequestsTransport)


@pytest.mark.parametrize(
    "kwargs",
    [{"attempts": 0}, {"initial_backoff": -1}, {"backoff_factor": 0.5}],
)
def test_retry_policy_rejects_nonsense(kwargs):
    with pytest.raises(ValueError):
        RetryPolicy(**kwargs)
