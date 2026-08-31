"""
Макро-показатели World Bank: ВВП, население, неравенство.

Фетчер поверх `data/fetchers/base.py`. Даёт ряды по годам, из которых слой сценариев
(`macro/`) собирает агрегаты и сравнивает их с результатами симуляции.

Ключа не требует
----------------
World Bank отдаёт данные без регистрации, поэтому `secret_params` здесь пуст,
а логика ADR-002 «нет ключа — отказ» к этому источнику не относится: отказывать
не в чем.

Три особенности API, которые легко пропустить
---------------------------------------------
1. **Ответ — массив из двух элементов**, а не объект: сначала метаданные
   с разбивкой по страницам, потом список наблюдений. Форма непривычная,
   и разбор её проверяет явно
2. **`value` бывает `null`, и это норма.** По многим странам и годам наблюдения
   просто нет. Отсутствие наблюдения сохраняется как `None` и **никогда
   не превращается в ноль**: страна без данных о ВВП — это не страна с нулевым
   ВВП, и подстановка нуля тихо испортила бы любой агрегат
3. **Ошибка приходит со статусом 200.** Неверный код показателя даёт обычный
   успешный ответ, внутри которого лежит объект `message`. Проверка статуса
   в `base.py` такое не ловит, поэтому разбор смотрит на содержимое

Величины бывают отрицательными
------------------------------
Дефляция и отрицательная реальная ставка — обычные явления, а не признак порчи
данных. Никакой проверки «величина должна быть положительной» здесь нет и быть
не должно: она отвергала бы верные наблюдения.

Единицы измерения
-----------------
Доллары, проценты и число людей приходят одинаковыми `Decimal`. Чтобы их нельзя
было сложить по недосмотру, у каждого показателя есть `unit` — слой сценариев
обязан на него смотреть, прежде чем агрегировать.

Постраничная выдача
-------------------
По умолчанию API отдаёт 50 записей на страницу и молча обрывает остальное. Ряд
с 1960 года в такой лимит не умещается. Фетчер запрашивает большую страницу и,
если метаданные сообщают о продолжении, дочитывает остальные — обрыв ряда
на середине был бы незаметен и исказил бы всё, что по нему считается.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Any, Iterable, Mapping, Sequence

from data.fetchers.base import BaseFetcher, ParseError

DEFAULT_BASE_URL = "https://api.worldbank.org/v2"

# Сколько записей просить на странице. Ряд по одной стране с 1960 года — около 65
# наблюдений, но выборка по нескольким странам легко перерастает любой разумный
# предел, поэтому продолжение всё равно дочитывается.
DEFAULT_PER_PAGE = 1000

# Предохранитель от бесконечного обхода, если источник вернёт странные метаданные.
DEFAULT_MAX_PAGES = 20


class Unit(str, Enum):
    """
    В чём измерен показатель.

    Единица нужна не для красоты: доллары, проценты и число людей приходят
    одинаковыми `Decimal`, и без метки ничто не мешает сложить инфляцию с ВВП
    или усреднить население с коэффициентом Джини. Слой сценариев обязан
    смотреть на `Indicator.unit` прежде, чем что-либо агрегировать.
    """

    MONEY_USD = "money_usd"
    COUNT = "count"
    PERCENT = "percent"
    INDEX = "index"


class Indicator(str, Enum):
    """
    Показатели World Bank, которые нужны проекту.

    Значение элемента — код показателя в API. Единицу измерения даёт `unit`.
    """

    # Выпуск и население
    GDP_CURRENT_USD = "NY.GDP.MKTP.CD"
    GDP_PER_CAPITA_USD = "NY.GDP.PCAP.CD"
    POPULATION = "SP.POP.TOTL"

    # Неравенство
    GINI_INDEX = "SI.POV.GINI"

    # Инфляция: без неё сравнение ВВП по годам бессмысленно, а номинальный
    # порог нисаба плывёт вместе с ценами.
    INFLATION_CPI = "FP.CPI.TOTL.ZG"

    # Базовая линия долговой экономики. Симулятору беспроцентной модели ставки
    # нужны именно для сравнения: без них утверждение «Джини получился такой-то»
    # не с чем сопоставить (CALIBRATION.md, раздел 6).
    LENDING_RATE = "FR.INR.LEND"
    REAL_INTEREST_RATE = "FR.INR.RINR"

    # Торговля — питание для macro/trade.py
    TRADE_PERCENT_OF_GDP = "NE.TRD.GNFS.ZS"

    @property
    def unit(self) -> Unit:
        """Единица измерения показателя."""
        return _UNITS[self]


_UNITS: dict[Indicator, Unit] = {
    # Оба показателя ВВП World Bank пересчитывает в текущие доллары — валюта
    # зашита в сам код показателя. У рядов в местной валюте коды другие
    # (`NY.GDP.MKTP.CN`), и смешивать их с этими нельзя.
    Indicator.GDP_CURRENT_USD: Unit.MONEY_USD,
    Indicator.GDP_PER_CAPITA_USD: Unit.MONEY_USD,
    Indicator.POPULATION: Unit.COUNT,
    # Джини у World Bank публикуется по шкале 0–100, а не 0–1.
    Indicator.GINI_INDEX: Unit.INDEX,
    Indicator.INFLATION_CPI: Unit.PERCENT,
    Indicator.LENDING_RATE: Unit.PERCENT,
    Indicator.REAL_INTEREST_RATE: Unit.PERCENT,
    Indicator.TRADE_PERCENT_OF_GDP: Unit.PERCENT,
}


@dataclass(frozen=True)
class Observation:
    """
    Одно наблюдение показателя.

    Атрибуты:
        country: код страны, как его вернул источник
        country_name: название страны
        indicator: какой показатель
        year: год наблюдения
        value: величина либо `None`, если наблюдения нет. `None` — это отсутствие
            данных, а не ноль, и подменять его нельзя
    """

    country: str
    country_name: str
    indicator: Indicator
    year: int
    value: Decimal | None


@dataclass(frozen=True)
class Series:
    """
    Ряд наблюдений по одной стране и одному показателю, упорядоченный по году.

    Атрибуты:
        country: код страны
        indicator: показатель
        observations: наблюдения от раннего года к позднему, включая пропуски
        source: имя источника
    """

    country: str
    indicator: Indicator
    observations: tuple[Observation, ...]
    source: str

    def observed(self) -> tuple[Observation, ...]:
        """Только наблюдения, у которых есть величина."""
        return tuple(item for item in self.observations if item.value is not None)

    def missing_years(self) -> tuple[int, ...]:
        """Годы, по которым данных нет. Полезно увидеть до того, как считать среднее."""
        return tuple(item.year for item in self.observations if item.value is None)

    def latest(self) -> Observation | None:
        """
        Последнее наблюдение, у которого есть величина.

        Именно с величиной, а не просто последнее по году: свежие годы часто
        приходят пустыми, и «последняя строка» оказалась бы пропуском.
        """
        for item in reversed(self.observations):
            if item.value is not None:
                return item
        return None

    def value_for(self, year: int) -> Decimal | None:
        """Величина за конкретный год или `None`, если наблюдения нет."""
        for item in self.observations:
            if item.year == year:
                return item.value
        return None


@dataclass(frozen=True)
class PageInfo:
    """Метаданные постраничной выдачи из первого элемента ответа."""

    page: int
    pages: int
    total: int


class WorldBankFetcher(BaseFetcher):
    """
    Ряды макро-показателей из World Bank API v2.

    Пример:
        >>> fetcher = WorldBankFetcher(cache=SqliteCache("data/cache.db", ttl_seconds=86400))
        >>> series = fetcher.fetch_series(country="KZ", indicator=Indicator.GDP_CURRENT_USD)
        >>> series.latest().value
    """

    source_name = "world-bank"
    secret_params: frozenset[str] = frozenset()

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_BASE_URL,
        per_page: int = DEFAULT_PER_PAGE,
        max_pages: int = DEFAULT_MAX_PAGES,
        **kwargs: Any,
    ) -> None:
        """
        Аргументы:
            base_url: адрес API; по умолчанию публичный
            per_page: сколько записей просить на странице
            max_pages: предохранитель от бесконечного обхода страниц
            **kwargs: уходит в `BaseFetcher` — транспорт, таймаут, повторы, кэш
        """
        if not base_url.strip():
            raise ValueError("base_url: адрес API обязателен")
        if per_page < 1:
            raise ValueError(f"per_page: должно быть не меньше единицы, получено {per_page}")
        if max_pages < 1:
            raise ValueError(f"max_pages: должно быть не меньше единицы, получено {max_pages}")

        super().__init__(**kwargs)
        self.base_url = base_url.rstrip("/")
        self.per_page = per_page
        self.max_pages = max_pages

    def fetch_series(
        self,
        *,
        country: str,
        indicator: Indicator,
        years: tuple[int, int] | None = None,
    ) -> Series:
        """
        Получить ряд наблюдений по стране и показателю.

        Аргументы:
            country: код страны, например `"KZ"` или `"KAZ"`
            indicator: показатель
            years: диапазон лет `(с, по)` включительно; без него — весь доступный ряд

        Возвращает:
            Series с наблюдениями по возрастанию года, включая пропуски.

        Исключения:
            ParseError: ответ пришёл, но разобрать его не удалось либо источник
                сообщил об ошибке внутри успешного ответа
            TransportError, HTTPStatusError: см. `base.BaseFetcher`
        """
        if not isinstance(indicator, Indicator):
            raise TypeError(f"indicator: ожидается Indicator, получено {type(indicator).__name__}")
        if not country.strip():
            raise ValueError("country: код страны обязателен")

        url = f"{self.base_url}/country/{country}/indicator/{indicator.value}"
        params: dict[str, Any] = {"format": "json", "per_page": self.per_page}
        if years is not None:
            start, end = years
            if start > end:
                raise ValueError(f"years: начало {start} позже конца {end}")
            params["date"] = f"{start}:{end}"

        collected: list[Observation] = []
        page = 1
        while page <= self.max_pages:
            payload = self.fetch_json(url=url, params={**params, "page": page})
            info, rows = self.parse_page(payload, indicator)
            collected.extend(rows)

            if page >= info.pages:
                break
            page += 1
        else:
            raise ParseError(
                f"{self.source_name}: выдача не закончилась за {self.max_pages} страниц — "
                f"похоже на неверные метаданные источника"
            )

        collected.sort(key=lambda item: item.year)
        return Series(
            country=country,
            indicator=indicator,
            observations=tuple(collected),
            source=self.source_name,
        )

    def parse_page(
        self,
        payload: Any,
        indicator: Indicator,
    ) -> tuple[PageInfo, list[Observation]]:
        """
        Разобрать одну страницу ответа.

        Здесь и только здесь модуль знает форму ответа World Bank: массив из
        метаданных и списка наблюдений. Смена формата чинится в этом методе.
        """
        if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
            raise ParseError(
                f"{self.source_name}: ожидался массив, получено {type(payload).__name__}"
            )

        self._raise_if_source_reported_error(payload)

        if len(payload) < 2:
            raise ParseError(
                f"{self.source_name}: в ответе {len(payload)} элемент(ов), "
                f"ожидались метаданные и список наблюдений"
            )

        info = self._parse_page_info(payload[0])
        rows = payload[1]
        if rows is None:
            # Пустая выборка: страна или показатель без данных. Это не ошибка.
            return info, []
        if not isinstance(rows, Iterable) or isinstance(rows, (str, bytes, Mapping)):
            raise ParseError(
                f"{self.source_name}: второй элемент ответа должен быть списком наблюдений"
            )

        return info, [self._parse_observation(row, indicator) for row in rows]

    # -- внутреннее ---------------------------------------------------------

    def _raise_if_source_reported_error(self, payload: Sequence[Any]) -> None:
        """
        Поймать ошибку, пришедшую со статусом 200.

        Неверный код показателя World Bank возвращает обычным успешным ответом,
        внутри которого лежит `message`. Проверка статуса в `base.py` такое
        не видит, поэтому смотрим на содержимое.
        """
        if payload and isinstance(payload[0], Mapping) and "message" in payload[0]:
            raise ParseError(
                f"{self.source_name}: источник сообщил об ошибке в успешном ответе: "
                f"{payload[0]['message']}"
            )

    def _parse_page_info(self, raw: Any) -> PageInfo:
        if not isinstance(raw, Mapping):
            raise ParseError(
                f"{self.source_name}: метаданные должны быть объектом, "
                f"получено {type(raw).__name__}"
            )
        try:
            return PageInfo(
                page=int(raw.get("page", 1)),
                pages=int(raw.get("pages", 1)),
                total=int(raw.get("total", 0)),
            )
        except (TypeError, ValueError) as exc:
            raise ParseError(f"{self.source_name}: метаданные не разобрались: {raw}") from exc

    def _parse_observation(self, row: Any, indicator: Indicator) -> Observation:
        if not isinstance(row, Mapping):
            raise ParseError(
                f"{self.source_name}: наблюдение должно быть объектом, "
                f"получено {type(row).__name__}"
            )

        country = row.get("country")
        if not isinstance(country, Mapping):
            raise ParseError(f"{self.source_name}: в наблюдении нет объекта country: {row}")

        raw_year = row.get("date")
        try:
            # Показатели годовые, поэтому date — это год. Квартальные ряды
            # («2023Q1») этот фетчер не описывает и молча их не проглотит.
            year = int(str(raw_year))
        except (TypeError, ValueError) as exc:
            raise ParseError(
                f"{self.source_name}: год наблюдения не разобрался: {raw_year!r}"
            ) from exc

        return Observation(
            country=str(country.get("id") or ""),
            country_name=str(country.get("value") or ""),
            indicator=indicator,
            year=year,
            value=self._parse_value(row.get("value")),
        )

    def _parse_value(self, raw: Any) -> Decimal | None:
        """
        Разобрать величину наблюдения, сохранив отсутствие как отсутствие.

        `None` не превращается в ноль ни при каких условиях: страна без данных
        о ВВП — это не страна с нулевым ВВП, и такая подмена тихо испортила бы
        любой агрегат, посчитанный по ряду.
        """
        if raw is None:
            return None
        try:
            # str() до Decimal: число приходит из JSON как float, и прямой
            # Decimal(float) потянул бы двоичную погрешность.
            value = Decimal(str(raw))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ParseError(
                f"{self.source_name}: величина наблюдения не разобралась: {raw!r}"
            ) from exc

        if not value.is_finite():
            raise ParseError(f"{self.source_name}: величина должна быть конечной: {raw!r}")
        return value
