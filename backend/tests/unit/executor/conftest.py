"""The command sets up logging for a whole process; other tests must not inherit it."""

import logging
from collections.abc import Iterator

import pytest

from copilot.core.logging import HANDLER_NAME_PREFIX


@pytest.fixture(autouse=True)
def own_logging() -> Iterator[None]:
    yield
    root = logging.getLogger()
    for handler in [h for h in root.handlers if (h.get_name() or "").startswith(HANDLER_NAME_PREFIX)]:
        root.removeHandler(handler)
        handler.close()
