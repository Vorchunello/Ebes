"""
Тесты кэша ответов (T011).

Время подставляется, поэтому истечение срока проверяется мгновенно, а не ожиданием.
База берётся в памяти, кроме тестов, где важен именно файл.

Главный тест — `test_expired_entry_is_not_returned`: просроченная цена золота
выглядит как свежая, даёт неверный порог нисаба и ничем себя не выдаёт (ADR-002).
"""

import json
import sqlite3

import pytest

from data.cache import CacheError, SqliteCache
from data.fetchers.base import BaseFetcher, FetcherError, RawResponse
from tests.test_fetchers import FakeTransport, RecordingSleep


class FakeClock:
    """Часы, которые идут только когда их двигают."""

    def __init__(self, start=1000.0):
        self.value = start

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


def memory_cache(ttl_seconds=60, clock=None):
    return SqliteCache(ttl_seconds=ttl_seconds, now=clock or FakeClock())


# ---------------------------------------------------------------------------
# Протокол Cache
# ---------------------------------------------------------------------------


def test_stores_and_returns_a_value():
    with memory_cache() as cache:
        cache.set("ключ", "значение")
        assert cache.get("ключ") == "значение"


def test_missing_key_returns_none():
    with memory_cache() as cache:
        assert cache.get("нет такого") is None


def test_set_replaces_the_previous_value():
    with memory_cache() as cache:
        cache.set("ключ", "старое")
        cache.set("ключ", "новое")
        assert cache.get("ключ") == "новое"
        assert len(cache) == 1


def test_keys_do_not_collide():
    with memory_cache() as cache:
        cache.set("a", "1")
        cache.set("b", "2")
        assert cache.get("a") == "1"
        assert cache.get("b") == "2"


# ---------------------------------------------------------------------------
# Срок жизни
# ---------------------------------------------------------------------------


def test_fresh_entry_is_returned():
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("ключ", "значение")
        clock.advance(59)
        assert cache.get("ключ") == "значение"


def test_expired_entry_is_not_returned():
    """
    Просроченная запись — это промах, а не «почти свежая».

    Вчерашняя цена золота выглядит как сегодняшняя: порог нисаба получится
    неверным, и ни один признак неисправности не загорится (ADR-002).
    """
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("ключ", "значение")
        clock.advance(61)
        assert cache.get("ключ") is None


def test_entry_at_exactly_the_ttl_is_still_fresh():
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("ключ", "значение")
        clock.advance(60)
        assert cache.get("ключ") == "значение"


def test_expired_entry_stays_until_purged():
    """Чтение не меняет хранилище: запись убирает `purge_expired`, а не `get`."""
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("ключ", "значение")
        clock.advance(61)

        assert cache.get("ключ") is None
        assert len(cache) == 1

        assert cache.purge_expired() == 1
        assert len(cache) == 0


def test_purge_keeps_fresh_entries():
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("старое", "1")
        clock.advance(61)
        cache.set("свежее", "2")

        assert cache.purge_expired() == 1
        assert cache.get("свежее") == "2"


def test_refresh_resets_the_clock_for_that_key():
    clock = FakeClock()
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        cache.set("ключ", "первое")
        clock.advance(59)
        cache.set("ключ", "второе")
        clock.advance(59)
        assert cache.get("ключ") == "второе"


def test_ttl_none_means_never_expires():
    """`None` — тоже осознанное решение, и принимает его вызывающий."""
    clock = FakeClock()
    with SqliteCache(ttl_seconds=None, now=clock) as cache:
        cache.set("ключ", "значение")
        clock.advance(10_000_000)
        assert cache.get("ключ") == "значение"
        assert cache.purge_expired() == 0


def test_ttl_is_required():
    """Срок жизни не имеет значения по умолчанию — как ruleset в ADR-001."""
    with pytest.raises(TypeError):
        SqliteCache()


@pytest.mark.parametrize("ttl", [0, -1])
def test_ttl_must_be_positive_or_none(ttl):
    with pytest.raises(ValueError, match="ttl_seconds"):
        SqliteCache(ttl_seconds=ttl)


def test_two_caches_can_share_a_file_with_different_ttl(tmp_path):
    """Срок — свойство экземпляра, поэтому фетчеры настраиваются каждый по-своему."""
    path = tmp_path / "cache.db"
    clock = FakeClock()

    with SqliteCache(path, ttl_seconds=60, now=clock) as short:
        short.set("ключ", "значение")

    clock.advance(120)

    with SqliteCache(path, ttl_seconds=30, now=clock) as also_short:
        assert also_short.get("ключ") is None
    with SqliteCache(path, ttl_seconds=600, now=clock) as long:
        assert long.get("ключ") == "значение"


# ---------------------------------------------------------------------------
# Файл на диске
# ---------------------------------------------------------------------------


def test_value_survives_reopening_the_file(tmp_path):
    path = tmp_path / "cache.db"
    clock = FakeClock()

    with SqliteCache(path, ttl_seconds=600, now=clock) as first:
        first.set("ключ", "значение")
    with SqliteCache(path, ttl_seconds=600, now=clock) as second:
        assert second.get("ключ") == "значение"


def test_missing_parent_directory_is_created(tmp_path):
    path = tmp_path / "нет" / "такого" / "cache.db"
    with SqliteCache(path, ttl_seconds=60) as cache:
        cache.set("ключ", "значение")
    assert path.exists()


def test_memory_cache_does_not_touch_the_disk(tmp_path):
    with memory_cache() as cache:
        cache.set("ключ", "значение")
    assert list(tmp_path.iterdir()) == []


def test_clear_empties_the_cache():
    with memory_cache() as cache:
        cache.set("a", "1")
        cache.set("b", "2")
        cache.clear()
        assert len(cache) == 0
        assert cache.get("a") is None


# ---------------------------------------------------------------------------
# Ошибки
# ---------------------------------------------------------------------------


def test_unopenable_database_raises_cache_error(tmp_path):
    # Каталог там, где ожидается файл базы: SQLite открыть его не сможет.
    path = tmp_path / "cache.db"
    path.mkdir()
    with pytest.raises(CacheError, match="не удалось открыть"):
        SqliteCache(path, ttl_seconds=60)


def test_broken_storage_is_not_silently_swallowed():
    """
    Отказ хранилища виден, а не превращается в «всегда мимо».

    Тихо сломанный кэш выглядит работающим и при этом молча выжигает квоту
    источника с лимитом обращений — а понять, почему она кончилась, будет неоткуда.
    """
    cache = memory_cache()
    cache.close()

    with pytest.raises(CacheError):
        cache.get("ключ")
    with pytest.raises(CacheError):
        cache.set("ключ", "значение")


def test_cache_error_belongs_to_the_data_layer_hierarchy():
    """Вызывающему не нужно знать, отказала сеть или хранилище."""
    assert issubclass(CacheError, FetcherError)


def test_closing_twice_is_harmless():
    cache = memory_cache()
    cache.close()
    cache.close()


# ---------------------------------------------------------------------------
# Работа в связке с фетчером
# ---------------------------------------------------------------------------


class DemoFetcher(BaseFetcher):
    source_name = "demo"


def test_fetcher_uses_the_cache_and_skips_the_network():
    transport = FakeTransport(RawResponse(200, "из сети"))
    with memory_cache(ttl_seconds=60) as cache:
        fetcher = DemoFetcher(transport=transport, cache=cache, sleep=RecordingSleep())

        assert fetcher.fetch_text(url="https://example.test/") == "из сети"
        assert fetcher.fetch_text(url="https://example.test/") == "из сети"
        assert len(transport.calls) == 1


def test_fetcher_goes_back_to_the_network_after_expiry():
    clock = FakeClock()
    transport = FakeTransport(RawResponse(200, "первое"), RawResponse(200, "второе"))
    with memory_cache(ttl_seconds=60, clock=clock) as cache:
        fetcher = DemoFetcher(transport=transport, cache=cache, sleep=RecordingSleep())

        assert fetcher.fetch_text(url="https://example.test/") == "первое"
        clock.advance(61)
        assert fetcher.fetch_text(url="https://example.test/") == "второе"
        assert len(transport.calls) == 2


def test_cached_json_round_trips():
    payload = {"rates": {"XAU": "3110.34768"}, "base": "USD"}
    transport = FakeTransport(RawResponse(200, json.dumps(payload)))
    with memory_cache(ttl_seconds=60) as cache:
        fetcher = DemoFetcher(transport=transport, cache=cache, sleep=RecordingSleep())
        assert fetcher.fetch_json(url="https://example.test/") == payload
        assert fetcher.fetch_json(url="https://example.test/") == payload
        assert len(transport.calls) == 1


def test_sqlite_comes_from_the_standard_library():
    """Новой зависимости кэш не добавил."""
    assert sqlite3.__name__ == "sqlite3"
    assert "site-packages" not in (sqlite3.__file__ or "")
