"""A process of its own that reserves one call, prints the outcome and stays until its input closes.

Usage: python -m tests.integration.postgres.reserve_once <requests per day>, with DATABASE_URL set.
"""

import asyncio
import sys

from copilot.core.config import get_settings
from copilot.core.db import create_database
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from tests.integration.postgres.quota_rows import quota


async def main(requests_per_day: int) -> None:
    database = create_database(get_settings())
    outcome = await PostgresQuotaStore(database.sessions).reserve(quota(rpd=requests_per_day), 10)
    sys.stdout.write(f"{type(outcome).__name__}\n")
    sys.stdout.flush()
    await asyncio.to_thread(sys.stdin.read)
    await database.close()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1])))
