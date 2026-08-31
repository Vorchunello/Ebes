"""
Тесты фетчеров: базового (T007), цены металла (T010) и World Bank (T008, T050).

Сети здесь нет ни в одном тесте. Транспорт и пауза подставляются заглушками,
поэтому повторы проверяются мгновенно и детерминированно, а разбор ответа —
на записанных образцах. `responses` при таком устройстве не понадобился.

Отдельно проверяется, что ключ API не попадает ни в ключ кэша, ни в текст
ошибки: утечка секрета в лог или в базу — это SEC-05.

Фетчер Alpha Vantage (T009) ещё не написан — он ждёт T052, пока не назван
калибруемый им параметр. Его тесты появятся здесь же и закроют остаток T032.
"""

import json
from decimal import Decimal

import pytest
import requests

from core.zakat import EXAMPLE_GOLD_NISAB, NisabMetal, nisab_threshold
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
from data.fetchers.gold_api import (
    TROY_OUNCE_GRAMS,
    MetalPrice,
    MetalsApiFetcher,
    MissingApiKey,
    SuspiciousPriceError,
    check_price_direction,
    per_gram,
)
from data.fetchers.world_bank import Indicator, Unit, WorldBankFetcher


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


# ===========================================================================
# Цена металла (T010)
# ===========================================================================

# Котировки подобраны так, чтобы цена за грамм получалась круглой:
# 3110.34768 / 31.1034768 = 100 ровно.
GOLD_OUNCE = "3110.34768"
SILVER_OUNCE = "31.1034768"


def metals_payload(symbol="XAU", price=GOLD_OUNCE, base="USD", date="2026-08-31"):
    return {"success": True, "base": base, "date": date, "rates": {symbol: price}}


def gold_fetcher(*outcomes, **kwargs):
    transport = FakeTransport(*outcomes) if outcomes else FakeTransport()
    kwargs.setdefault("sleep", RecordingSleep())
    return MetalsApiFetcher(api_key="ключ", transport=transport, **kwargs)


def response_of(payload):
    return RawResponse(200, json.dumps(payload))


# ---------------------------------------------------------------------------
# Пересчёт в граммы
# ---------------------------------------------------------------------------


def test_troy_ounce_is_converted_to_grams():
    """Металлы котируются за унцию, нисаб задан в граммах — пересчёт обязателен."""
    assert per_gram(Decimal(GOLD_OUNCE)) == Decimal("100")
    assert TROY_OUNCE_GRAMS == Decimal("31.1034768")


def test_fetched_price_is_per_gram():
    fetcher = gold_fetcher(response_of(metals_payload()))
    price = fetcher.fetch_price(NisabMetal.GOLD)

    assert price.price_per_gram == Decimal("100")
    assert price.price_per_troy_ounce == Decimal(GOLD_OUNCE)
    assert price.metal is NisabMetal.GOLD


def test_price_carries_currency_and_date():
    """
    Валюта не теряется по дороге.

    Порог нисаба в долларах, сопоставленный с имуществом в тенге, даёт
    правдоподобное и полностью неверное число (ADR-002).
    """
    fetcher = gold_fetcher(response_of(metals_payload(base="EUR", date="2026-08-30")))
    price = fetcher.fetch_price(NisabMetal.GOLD)

    assert price.currency == "EUR"
    assert price.as_of == "2026-08-30"
    assert price.source == "metals-api"


def test_silver_is_fetched_by_its_own_symbol():
    fetcher = gold_fetcher(response_of(metals_payload(symbol="XAG", price=SILVER_OUNCE)))
    price = fetcher.fetch_price(NisabMetal.SILVER)

    assert price.price_per_gram == Decimal("1")
    assert fetcher.transport.calls[0]["params"]["symbols"] == "XAG"


def test_price_feeds_the_nisab_threshold():
    """
    Смычка слоёв: фетчер добыл, ядро посчитало.

    Ядро в сеть не ходит — цена приходит ему аргументом (граница 1↔2).
    """
    fetcher = gold_fetcher(response_of(metals_payload()))
    price = fetcher.fetch_price(NisabMetal.GOLD)

    assert nisab_threshold(EXAMPLE_GOLD_NISAB, price.price_per_gram) == Decimal("8500.0")


# ---------------------------------------------------------------------------
# Без ключа
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "   "])
def test_fetcher_refuses_to_exist_without_a_key(key):
    """
    Нет ключа — нет фетчера.

    Зашитая или «последняя известная» цена выглядела бы работающим кодом
    и делала бы неверным каждый расчёт закята (ADR-002).
    """
    with pytest.raises(MissingApiKey, match="METALS_API_KEY"):
        MetalsApiFetcher(api_key=key)


def test_error_without_key_points_at_the_manual_path():
    """Пользователь без ключа не заблокирован: цену можно передать руками."""
    with pytest.raises(MissingApiKey, match="metal_price_per_gram"):
        MetalsApiFetcher(api_key=None)


# ---------------------------------------------------------------------------
# Секрет источника
# ---------------------------------------------------------------------------


def test_metals_api_key_is_sent_but_not_cached():
    cache = FakeCache()
    fetcher = MetalsApiFetcher(
        api_key="настоящий-ключ",
        transport=FakeTransport(response_of(metals_payload())),
        cache=cache,
        sleep=RecordingSleep(),
    )
    fetcher.fetch_price(NisabMetal.GOLD)

    assert fetcher.transport.calls[0]["params"]["access_key"] == "настоящий-ключ"
    assert all("настоящий-ключ" not in key for key, _ in cache.writes)


def test_metals_api_key_is_redacted_in_errors():
    fetcher = MetalsApiFetcher(
        api_key="настоящий-ключ",
        transport=FakeTransport(RawResponse(401, "нет доступа")),
        sleep=RecordingSleep(),
    )
    with pytest.raises(HTTPStatusError) as caught:
        fetcher.fetch_price(NisabMetal.GOLD)
    assert "настоящий-ключ" not in str(caught.value)


# ---------------------------------------------------------------------------
# Разбор ответа
# ---------------------------------------------------------------------------


def test_source_error_becomes_parse_error():
    payload = {"success": False, "error": {"code": 101, "info": "неверный ключ"}}
    fetcher = gold_fetcher(response_of(payload))
    with pytest.raises(ParseError, match="источник вернул ошибку"):
        fetcher.fetch_price(NisabMetal.GOLD)


def test_missing_rates_is_a_parse_error():
    fetcher = gold_fetcher(response_of({"success": True, "base": "USD"}))
    with pytest.raises(ParseError, match="rates"):
        fetcher.fetch_price(NisabMetal.GOLD)


def test_missing_symbol_is_a_parse_error():
    fetcher = gold_fetcher(response_of(metals_payload(symbol="XAG", price=SILVER_OUNCE)))
    with pytest.raises(ParseError, match="XAU"):
        fetcher.fetch_price(NisabMetal.GOLD)


@pytest.mark.parametrize("value", ["не число", None, "0", "-5"])
def test_unusable_quote_is_a_parse_error(value):
    fetcher = gold_fetcher(response_of(metals_payload(price=value)))
    with pytest.raises(ParseError):
        fetcher.fetch_price(NisabMetal.GOLD)


def test_float_quote_does_not_pick_up_binary_error():
    """Число из JSON приходит float — до Decimal его ведём через str."""
    fetcher = gold_fetcher(response_of(metals_payload(price=3110.34768)))
    price = fetcher.fetch_price(NisabMetal.GOLD)
    assert price.price_per_troy_ounce == Decimal("3110.34768")


def test_metal_must_be_a_nisab_metal():
    fetcher = gold_fetcher()
    with pytest.raises(TypeError, match="NisabMetal"):
        fetcher.fetch_price("gold")


# ---------------------------------------------------------------------------
# Направление котировки
# ---------------------------------------------------------------------------


def make_price(metal, per_gram_value, currency="USD"):
    return MetalPrice(
        metal=metal,
        currency=currency,
        price_per_gram=Decimal(per_gram_value),
        price_per_troy_ounce=Decimal(per_gram_value) * TROY_OUNCE_GRAMS,
        source="тест",
        as_of=None,
    )


def test_normal_prices_pass_the_direction_check():
    check_price_direction(
        make_price(NisabMetal.GOLD, "100"),
        make_price(NisabMetal.SILVER, "1"),
    )


def test_inverted_quote_is_caught_by_the_ratio():
    """
    Перевёрнутую котировку ловим отношением, а не диапазоном.

    Курсовые API возвращают количество металла на единицу валюты, а не цену
    металла. Число выходит положительное и внешне приличное — «разумный диапазон»
    его не поймает, да и устареет. Отношение золота к серебру верно всегда.
    """
    with pytest.raises(SuspiciousPriceError, match="перевёрнута"):
        check_price_direction(
            make_price(NisabMetal.GOLD, "1"),
            make_price(NisabMetal.SILVER, "100"),
        )


def test_direction_check_refuses_to_compare_across_currencies():
    with pytest.raises(ValueError, match="разных валютах"):
        check_price_direction(
            make_price(NisabMetal.GOLD, "100", currency="USD"),
            make_price(NisabMetal.SILVER, "1", currency="EUR"),
        )


def test_direction_check_wants_gold_and_silver_in_order():
    with pytest.raises(ValueError, match="цена золота и цена серебра"):
        check_price_direction(
            make_price(NisabMetal.SILVER, "1"),
            make_price(NisabMetal.GOLD, "100"),
        )


# ---------------------------------------------------------------------------
# MetalPrice
# ---------------------------------------------------------------------------


def test_metal_price_requires_a_currency():
    with pytest.raises(ValueError, match="currency"):
        make_price(NisabMetal.GOLD, "100", currency="  ")


def test_metal_price_rejects_non_positive_value():
    with pytest.raises(ValueError, match="price_per_gram"):
        make_price(NisabMetal.GOLD, "0")


def test_metal_price_is_immutable():
    price = make_price(NisabMetal.GOLD, "100")
    with pytest.raises(Exception):
        price.price_per_gram = Decimal("1")


# ===========================================================================
# Макро-показатели World Bank (T008)
# ===========================================================================


def wb_row(year, value, country="KZ", name="Казахстан"):
    return {
        "indicator": {"id": "NY.GDP.MKTP.CD", "value": "GDP (current US$)"},
        "country": {"id": country, "value": name},
        "countryiso3code": "KAZ",
        "date": str(year),
        "value": value,
        "unit": "",
        "obs_status": "",
        "decimal": 0,
    }


def wb_payload(rows, page=1, pages=1):
    """Ответ World Bank: массив из метаданных и списка наблюдений."""
    return [
        {"page": page, "pages": pages, "per_page": 1000, "total": len(rows)},
        rows,
    ]


def wb_fetcher(*payloads, **kwargs):
    outcomes = [RawResponse(200, json.dumps(p)) for p in payloads]
    kwargs.setdefault("sleep", RecordingSleep())
    return WorldBankFetcher(transport=FakeTransport(*outcomes), **kwargs)


def gdp_series(fetcher, **kwargs):
    return fetcher.fetch_series(country="KZ", indicator=Indicator.GDP_CURRENT_USD, **kwargs)


# ---------------------------------------------------------------------------
# Разбор ряда
# ---------------------------------------------------------------------------


def test_series_is_parsed_from_the_two_element_response():
    fetcher = wb_fetcher(wb_payload([wb_row(2023, 261_421_000_000)]))
    series = gdp_series(fetcher)

    assert len(series.observations) == 1
    observation = series.observations[0]
    assert observation.year == 2023
    assert observation.value == Decimal("261421000000")
    assert observation.country == "KZ"
    assert observation.country_name == "Казахстан"
    assert observation.indicator is Indicator.GDP_CURRENT_USD


def test_observations_are_ordered_by_year():
    """Источник отдаёт свежие годы первыми — ряд разворачиваем по возрастанию."""
    fetcher = wb_fetcher(wb_payload([wb_row(2023, 3), wb_row(2022, 2), wb_row(2021, 1)]))
    series = gdp_series(fetcher)
    assert [item.year for item in series.observations] == [2021, 2022, 2023]


def test_no_api_key_is_needed():
    """World Bank отдаёт данные без регистрации — отказывать не в чем (ср. ADR-002)."""
    assert WorldBankFetcher.secret_params == frozenset()
    WorldBankFetcher()


def test_url_and_params_are_built_from_country_and_indicator():
    fetcher = wb_fetcher(wb_payload([]))
    gdp_series(fetcher)
    call = fetcher.transport.calls[0]

    assert call["url"].endswith("/country/KZ/indicator/NY.GDP.MKTP.CD")
    assert call["params"]["format"] == "json"


def test_year_range_becomes_a_date_parameter():
    fetcher = wb_fetcher(wb_payload([]))
    gdp_series(fetcher, years=(2000, 2020))
    assert fetcher.transport.calls[0]["params"]["date"] == "2000:2020"


def test_reversed_year_range_is_rejected():
    fetcher = wb_fetcher(wb_payload([]))
    with pytest.raises(ValueError, match="years"):
        gdp_series(fetcher, years=(2020, 2000))


# ---------------------------------------------------------------------------
# Пропущенные наблюдения
# ---------------------------------------------------------------------------


def test_missing_value_stays_none_and_never_becomes_zero():
    """
    Отсутствие наблюдения — это не ноль.

    Страна без данных о ВВП не является страной с нулевым ВВП. Подстановка нуля
    тихо испортила бы любое среднее, сумму и коэффициент, посчитанные по ряду.
    """
    fetcher = wb_fetcher(wb_payload([wb_row(2022, None), wb_row(2023, 100)]))
    series = gdp_series(fetcher)

    assert series.value_for(2022) is None
    assert series.value_for(2022) != Decimal("0")
    assert series.value_for(2023) == Decimal("100")


def test_latest_skips_trailing_gaps():
    """
    Последнее наблюдение — то, у которого есть величина.

    Свежие годы часто приходят пустыми, и «последняя строка ряда» оказалась бы
    пропуском, а не самым свежим значением.
    """
    fetcher = wb_fetcher(
        wb_payload([wb_row(2021, 50), wb_row(2022, 100), wb_row(2023, None)])
    )
    series = gdp_series(fetcher)

    latest = series.latest()
    assert latest.year == 2022
    assert latest.value == Decimal("100")


def test_latest_is_none_when_nothing_was_observed():
    fetcher = wb_fetcher(wb_payload([wb_row(2022, None), wb_row(2023, None)]))
    assert gdp_series(fetcher).latest() is None


def test_gaps_are_visible_before_anything_is_computed():
    fetcher = wb_fetcher(
        wb_payload([wb_row(2021, 1), wb_row(2022, None), wb_row(2023, None)])
    )
    series = gdp_series(fetcher)

    assert series.missing_years() == (2022, 2023)
    assert [item.year for item in series.observed()] == [2021]


def test_empty_selection_is_not_an_error():
    """Страна или показатель без данных: список наблюдений приходит пустым."""
    fetcher = wb_fetcher([{"page": 1, "pages": 1, "per_page": 1000, "total": 0}, None])
    series = gdp_series(fetcher)
    assert series.observations == ()
    assert series.latest() is None


# ---------------------------------------------------------------------------
# Постраничная выдача
# ---------------------------------------------------------------------------


def test_all_pages_are_collected():
    """
    Обрыв ряда на середине был бы незаметен.

    API по умолчанию отдаёт 50 записей и молча отбрасывает остальное, поэтому
    продолжение дочитывается по метаданным.
    """
    fetcher = wb_fetcher(
        wb_payload([wb_row(2023, 3)], page=1, pages=2),
        wb_payload([wb_row(2022, 2)], page=2, pages=2),
    )
    series = gdp_series(fetcher)

    assert [item.year for item in series.observations] == [2022, 2023]
    assert len(fetcher.transport.calls) == 2
    assert fetcher.transport.calls[1]["params"]["page"] == 2


def test_single_page_does_not_ask_for_more():
    fetcher = wb_fetcher(wb_payload([wb_row(2023, 1)], page=1, pages=1))
    gdp_series(fetcher)
    assert len(fetcher.transport.calls) == 1


def test_endless_pagination_is_stopped():
    """Предохранитель на случай, если источник вернёт неверные метаданные."""
    payloads = [wb_payload([wb_row(2000 + i, i)], page=i + 1, pages=99) for i in range(3)]
    fetcher = wb_fetcher(*payloads, max_pages=3)
    with pytest.raises(ParseError, match="не закончилась"):
        gdp_series(fetcher)


# ---------------------------------------------------------------------------
# Ошибка со статусом 200
# ---------------------------------------------------------------------------


def test_error_inside_a_successful_response_is_caught():
    """
    Неверный код показателя World Bank возвращает статусом 200.

    Проверка статуса в `base.py` такое не видит — ошибку ловит разбор содержимого.
    """
    payload = [
        {
            "message": [
                {"id": "120", "key": "Invalid value", "value": "Параметр не подходит"}
            ]
        }
    ]
    fetcher = wb_fetcher(payload)
    with pytest.raises(ParseError, match="в успешном ответе"):
        gdp_series(fetcher)


# ---------------------------------------------------------------------------
# Порченый ответ
# ---------------------------------------------------------------------------


def test_object_instead_of_array_is_a_parse_error():
    fetcher = wb_fetcher({"page": 1})
    with pytest.raises(ParseError, match="массив"):
        gdp_series(fetcher)


def test_single_element_response_is_a_parse_error():
    fetcher = wb_fetcher([{"page": 1, "pages": 1, "total": 0}])
    with pytest.raises(ParseError, match="ожидались метаданные"):
        gdp_series(fetcher)


def test_row_without_country_is_a_parse_error():
    row = wb_row(2023, 1)
    del row["country"]
    fetcher = wb_fetcher(wb_payload([row]))
    with pytest.raises(ParseError, match="country"):
        gdp_series(fetcher)


@pytest.mark.parametrize("year", ["2023Q1", "позапрошлый", None])
def test_unparseable_year_is_a_parse_error(year):
    """Квартальные ряды модуль не описывает и молча их не проглотит."""
    fetcher = wb_fetcher(wb_payload([wb_row(2023, 1) | {"date": year}]))
    with pytest.raises(ParseError, match="год наблюдения"):
        gdp_series(fetcher)


@pytest.mark.parametrize("value", ["не число", "NaN", "Infinity"])
def test_unusable_value_is_a_parse_error(value):
    fetcher = wb_fetcher(wb_payload([wb_row(2023, value)]))
    with pytest.raises(ParseError):
        gdp_series(fetcher)


def test_float_value_does_not_pick_up_binary_error():
    fetcher = wb_fetcher(wb_payload([wb_row(2023, 261421000000.5)]))
    assert gdp_series(fetcher).value_for(2023) == Decimal("261421000000.5")


# ---------------------------------------------------------------------------
# Настройка
# ---------------------------------------------------------------------------


def test_indicator_must_be_an_indicator():
    fetcher = wb_fetcher(wb_payload([]))
    with pytest.raises(TypeError, match="Indicator"):
        fetcher.fetch_series(country="KZ", indicator="NY.GDP.MKTP.CD")


def test_country_is_required():
    fetcher = wb_fetcher(wb_payload([]))
    with pytest.raises(ValueError, match="country"):
        fetcher.fetch_series(country="  ", indicator=Indicator.GDP_CURRENT_USD)


@pytest.mark.parametrize(
    "kwargs", [{"base_url": " "}, {"per_page": 0}, {"max_pages": 0}]
)
def test_fetcher_rejects_nonsense_settings(kwargs):
    with pytest.raises(ValueError):
        WorldBankFetcher(**kwargs)


def test_indicators_cover_what_the_project_needs():
    assert Indicator.GDP_CURRENT_USD.value == "NY.GDP.MKTP.CD"
    assert Indicator.POPULATION.value == "SP.POP.TOTL"
    assert Indicator.GINI_INDEX.value == "SI.POV.GINI"


# ---------------------------------------------------------------------------
# Инфляция, ставки, торговля (T050)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "indicator, code",
    [
        (Indicator.INFLATION_CPI, "FP.CPI.TOTL.ZG"),
        (Indicator.LENDING_RATE, "FR.INR.LEND"),
        (Indicator.REAL_INTEREST_RATE, "FR.INR.RINR"),
        (Indicator.TRADE_PERCENT_OF_GDP, "NE.TRD.GNFS.ZS"),
    ],
)
def test_new_indicators_carry_their_api_codes(indicator, code):
    assert indicator.value == code


def test_interest_rates_are_available_for_the_debt_baseline():
    """
    Ставки нужны симулятору беспроцентной модели именно для сравнения.

    Без долговой базовой линии утверждение «Джини получился такой-то» не с чем
    сопоставить (CALIBRATION.md, раздел 6).
    """
    fetcher = wb_fetcher(wb_payload([wb_row(2023, "17.5")]))
    series = fetcher.fetch_series(country="KZ", indicator=Indicator.LENDING_RATE)
    assert series.latest().value == Decimal("17.5")
    assert series.indicator is Indicator.LENDING_RATE


def test_indicator_url_uses_the_new_codes():
    fetcher = wb_fetcher(wb_payload([]))
    fetcher.fetch_series(country="KZ", indicator=Indicator.INFLATION_CPI)
    assert fetcher.transport.calls[0]["url"].endswith("/indicator/FP.CPI.TOTL.ZG")


# ---------------------------------------------------------------------------
# Единицы измерения
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "indicator, unit",
    [
        (Indicator.GDP_CURRENT_USD, Unit.MONEY_USD),
        (Indicator.GDP_PER_CAPITA_USD, Unit.MONEY_USD),
        (Indicator.POPULATION, Unit.COUNT),
        (Indicator.GINI_INDEX, Unit.INDEX),
        (Indicator.INFLATION_CPI, Unit.PERCENT),
        (Indicator.LENDING_RATE, Unit.PERCENT),
        (Indicator.REAL_INTEREST_RATE, Unit.PERCENT),
        (Indicator.TRADE_PERCENT_OF_GDP, Unit.PERCENT),
    ],
)
def test_each_indicator_declares_its_unit(indicator, unit):
    """
    Доллары, проценты и люди приходят одинаковыми Decimal.

    Без метки единицы ничто не мешает сложить инфляцию с ВВП или усреднить
    население с коэффициентом Джини.
    """
    assert indicator.unit is unit


def test_every_indicator_has_a_unit():
    """Новый показатель без единицы не должен проскочить незамеченным."""
    for indicator in Indicator:
        assert isinstance(indicator.unit, Unit)


def test_money_and_percent_are_distinguishable():
    assert Indicator.GDP_CURRENT_USD.unit is not Indicator.INFLATION_CPI.unit


# ---------------------------------------------------------------------------
# Отрицательные величины — норма
# ---------------------------------------------------------------------------


def test_deflation_is_not_rejected():
    """Отрицательная инфляция — это дефляция, а не порча данных."""
    fetcher = wb_fetcher(wb_payload([wb_row(2020, "-1.25")]))
    series = fetcher.fetch_series(country="KZ", indicator=Indicator.INFLATION_CPI)
    assert series.latest().value == Decimal("-1.25")


def test_negative_real_rate_is_not_rejected():
    """
    Отрицательная реальная ставка встречается регулярно.

    Проверка «величина должна быть положительной» отвергала бы верные
    наблюдения, поэтому её здесь нет и быть не должно.
    """
    fetcher = wb_fetcher(wb_payload([wb_row(2022, "-8.4")]))
    series = fetcher.fetch_series(country="KZ", indicator=Indicator.REAL_INTEREST_RATE)
    assert series.latest().value == Decimal("-8.4")


def test_zero_is_a_value_not_a_gap():
    """Ноль — это наблюдение, а `None` — его отсутствие. Путать нельзя."""
    fetcher = wb_fetcher(wb_payload([wb_row(2021, 0), wb_row(2022, None)]))
    series = fetcher.fetch_series(country="KZ", indicator=Indicator.INFLATION_CPI)

    assert series.value_for(2021) == Decimal("0")
    assert series.value_for(2022) is None
    assert series.missing_years() == (2022,)
    assert [item.year for item in series.observed()] == [2021]
