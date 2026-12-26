"""Runs the snapshot queries in DuckDB, off the event loop and within a memory limit."""

import asyncio
import threading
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
        running = _Running()
        try:
            return await loop.run_in_executor(_threads, self._execute, running, reader, sql, plain)
        except asyncio.CancelledError:
            running.abandon()  # otherwise the query goes on and keeps its thread from the next caller
            raise

    def _execute[T](
        self, running: "_Running", reader: Callable[[Iterator[Row]], T], sql: str, params: list[Any]
    ) -> T:
        config: dict[str, str | bool | int | float | list[str]] = {
            "memory_limit": self._memory_limit,
            "threads": _DUCKDB_THREADS,
        }
        connection = duckdb.connect(":memory:", config=config)
        try:
            running.start(connection)
            return reader(running.rows(connection.execute(sql, params)))
        finally:
            running.finish()
            connection.close()


class _Running:
    """Connects a query in its thread with the caller, who may stop waiting for it at any moment."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._is_abandoned = False

    def start(self, connection: duckdb.DuckDBPyConnection) -> None:
        with self._lock:
            self._connection = connection
        self._check()

    def abandon(self) -> None:
        with self._lock:
            self._is_abandoned = True
            if self._connection is not None:
                self._connection.interrupt()

    def finish(self) -> None:
        with self._lock:
            self._connection = None

    def rows(self, result: duckdb.DuckDBPyConnection) -> Iterator[Row]:
        while batch := result.fetchmany(_BATCH_ROWS):
            self._check()
            yield from batch

    def _check(self) -> None:
        # An interrupt between two steps of a query is lost, so the flag is looked at as well.
        if self._is_abandoned:
            raise duckdb.InterruptException("nobody waits for this query")


def _plain(value: Any) -> Any:
    return str(value) if isinstance(value, Path) else value
