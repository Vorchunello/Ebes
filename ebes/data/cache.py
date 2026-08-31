"""
Кэш ответов внешних источников поверх SQLite из stdlib.

Реализует протокол `Cache` из `data/fetchers/base.py`: `get(key)` и `set(key, value)`.
Фетчер про устройство хранилища ничего не знает и менять его не пришлось.

Срок жизни обязателен и не имеет значения по умолчанию
------------------------------------------------------
`ttl_seconds` передаётся явно. Причина та же, по которой обязателен `ZakatRuleset`
(ADR-001): допустимая несвежесть — это решение, а не деталь реализации, и у разных
данных она разная. Цена золота живёт минуты; показатели World Bank обновляются
раз в год, и держать их сутки совершенно нормально.

Молчаливое «пусть будет час» однажды подставило бы вчерашнюю цену золота в расчёт
нисаба. Вчерашняя цена выглядит как сегодняшняя, порог получается неверным,
и ни один признак неисправности при этом не загорается (ADR-002).

Просроченная запись не выдаётся
-------------------------------
`get` на просроченном ключе возвращает `None` — то же самое, что промах. Запись
при этом остаётся на месте: чтение не должно менять хранилище. Убрать накопившееся
можно `purge_expired()`.

Ошибки хранилища не проглатываются
----------------------------------
Сломанный кэш, тихо превратившийся в «всегда мимо», выглядит как работающий: запросы
идут, данные приходят. При этом он молча выжигает квоту источника с лимитом обращений,
и понять, почему она кончилась, будет неоткуда. Поэтому отказ SQLite поднимается
как `CacheError`.

Что попадает на диск
--------------------
Тело ответа как есть. Ключ API в ключ кэша не входит (это `base.py` берёт на себя),
но если сам источник вернёт его в теле ответа, оно ляжет в файл. Автор конкретного
фетчера должен это учитывать. Файл `data/cache.db` закрыт `.gitignore`.

Один поток
----------
Соединение живёт вместе с объектом, и объект не рассчитан на использование
из нескольких потоков. Симуляция однопоточная, поэтому усложнять нечем.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Callable

from data.fetchers.base import FetcherError

# Имя корня иерархии осталось от фетчеров, но роль у него шире: это общий предок
# ошибок всего слоя данных. Вызывающему не нужно знать, отказала сеть или хранилище —
# одного `except FetcherError` достаточно.


class CacheError(FetcherError):
    """Хранилище кэша недоступно или повреждено."""


SCHEMA = """
CREATE TABLE IF NOT EXISTS responses (
    key       TEXT PRIMARY KEY,
    value     TEXT NOT NULL,
    stored_at REAL NOT NULL
)
"""

MEMORY = ":memory:"


class SqliteCache:
    """
    Кэш ответов в SQLite.

    Пример:
        >>> cache = SqliteCache("data/cache.db", ttl_seconds=900)
        >>> fetcher = MetalsApiFetcher(api_key=key, cache=cache)

    Один и тот же файл могут делить несколько экземпляров с разным сроком жизни:
    срок — свойство экземпляра, а не записи, поэтому фетчер цены металла и фетчер
    макро-данных настраиваются каждый по-своему.
    """

    def __init__(
        self,
        path: str | Path = MEMORY,
        *,
        ttl_seconds: float | None,
        now: Callable[[], float] = time.time,
    ) -> None:
        """
        Аргументы:
            path: файл базы; `":memory:"` — база в памяти, живёт до `close()`
            ttl_seconds: сколько запись считается свежей. Обязателен и без значения
                по умолчанию. `None` означает «не устаревает никогда» — это тоже
                решение, и принять его должен вызывающий, а не модуль
            now: источник текущего времени. Подставляется в тестах, чтобы проверять
                истечение срока мгновенно, а не ожиданием

        Исключения:
            ValueError: неположительный `ttl_seconds`
            CacheError: базу не удалось открыть или создать в ней таблицу
        """
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError(
                f"ttl_seconds: должен быть больше нуля либо None, получено {ttl_seconds}"
            )

        self.path = str(path)
        self.ttl_seconds = ttl_seconds
        self.now = now

        if self.path != MEMORY:
            parent = Path(self.path).parent
            if parent and not parent.exists():
                try:
                    parent.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise CacheError(f"не удалось создать каталог для {self.path}: {exc}") from exc

        try:
            self._connection = sqlite3.connect(self.path)
            self._connection.execute(SCHEMA)
            self._connection.commit()
        except sqlite3.Error as exc:
            raise CacheError(f"не удалось открыть кэш {self.path}: {exc}") from exc

    # -- протокол Cache -----------------------------------------------------

    def get(self, key: str) -> str | None:
        """
        Значение по ключу или `None`, если его нет либо срок истёк.

        Просроченная запись не удаляется: чтение не меняет хранилище.
        Для уборки есть `purge_expired`.
        """
        try:
            row = self._connection.execute(
                "SELECT value, stored_at FROM responses WHERE key = ?", (key,)
            ).fetchone()
        except sqlite3.Error as exc:
            raise CacheError(f"чтение кэша не удалось: {exc}") from exc

        if row is None:
            return None

        value, stored_at = row
        if self._is_expired(stored_at):
            return None
        return value

    def set(self, key: str, value: str) -> None:
        """Положить значение, заменив прежнее по этому ключу."""
        try:
            self._connection.execute(
                "INSERT OR REPLACE INTO responses (key, value, stored_at) VALUES (?, ?, ?)",
                (key, value, self.now()),
            )
            self._connection.commit()
        except sqlite3.Error as exc:
            raise CacheError(f"запись в кэш не удалась: {exc}") from exc

    # -- обслуживание -------------------------------------------------------

    def purge_expired(self) -> int:
        """Удалить просроченные записи и вернуть их число."""
        if self.ttl_seconds is None:
            return 0
        threshold = self.now() - self.ttl_seconds
        try:
            cursor = self._connection.execute(
                "DELETE FROM responses WHERE stored_at <= ?", (threshold,)
            )
            self._connection.commit()
        except sqlite3.Error as exc:
            raise CacheError(f"очистка кэша не удалась: {exc}") from exc
        return cursor.rowcount

    def clear(self) -> None:
        """Удалить всё содержимое кэша."""
        try:
            self._connection.execute("DELETE FROM responses")
            self._connection.commit()
        except sqlite3.Error as exc:
            raise CacheError(f"очистка кэша не удалась: {exc}") from exc

    def __len__(self) -> int:
        """Сколько записей лежит в кэше, считая просроченные."""
        try:
            (count,) = self._connection.execute("SELECT COUNT(*) FROM responses").fetchone()
        except sqlite3.Error as exc:
            raise CacheError(f"чтение кэша не удалось: {exc}") from exc
        return count

    def close(self) -> None:
        """Закрыть соединение. База в памяти после этого перестаёт существовать."""
        self._connection.close()

    def __enter__(self) -> SqliteCache:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- внутреннее ---------------------------------------------------------

    def _is_expired(self, stored_at: float) -> bool:
        if self.ttl_seconds is None:
            return False
        return self.now() - stored_at > self.ttl_seconds
