"""Runs the snapshot queries in DuckDB, off the event loop and within a memory limit."""

import asyncio
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Final

import duckdb

from copilot.engine.telemetry.snapshot.rows import Row

DEFAULT_MEMORY_LIMIT: Final = "1GB"
_MAX_CONCURRENT_QUERIES: Final = 2
_DUCKDB_THREADS: Final = 2
_BATCH_ROWS: Final = 5000
# Its own threads: slow queries must not take those that the rest of the process shares. Their number also
# bounds the total memory of DuckDB.
_threads = ThreadPoolExecutor(_MAX_CONCURRENT_QUERIES, thread_name_prefix="duckdb")


class ParquetStore:
    """Executes SQL over the Parquet files of one snapshot."""

    def __init__(self, memory_limit: str) -> None:
        """Allow each query `memory_limit` of memory."""
        self._memory_limit = memory_limit

    async def fetch(self, sql: str, *params: Any) -> list[Row]:  # DuckDB parameters are untyped
        """All rows of a query."""
        return await self.read(list, sql, *params)

    async def read[T](self, reader: Callable[[Iterator[Row]], T], sql: str, *params: Any) -> T:
        """Pass the rows to `reader` as they arrive, so a large result is never held as a whole."""
        plain = [_plain(value) for value in params]
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_threads, self._execute, reader, sql, plain)

    def _execute[T](self, reader: Callable[[Iterator[Row]], T], sql: str, params: list[Any]) -> T:
        config: dict[str, str | bool | int | float | list[str]] = {
            "memory_limit": self._memory_limit,
            "threads": _DUCKDB_THREADS,
        }
        connection = duckdb.connect(":memory:", config=config)
        try:
            return reader(_rows(connection.execute(sql, params)))
        finally:
            connection.close()


def _rows(result: duckdb.DuckDBPyConnection) -> Iterator[Row]:
    while batch := result.fetchmany(_BATCH_ROWS):
        yield from batch


def _plain(value: Any) -> Any:
    return str(value) if isinstance(value, Path) else value
