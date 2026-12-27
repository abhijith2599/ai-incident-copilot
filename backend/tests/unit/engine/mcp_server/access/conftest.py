"""Log output as the served process writes it."""

import io
import logging
import sys
from collections.abc import Callable, Iterator

import pytest

from copilot.core.config import Settings
from copilot.core.logging import HANDLER_NAME_PREFIX, configure_logging


@pytest.fixture
def written_logs(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[], str]]:
    """Set logging up as in production, at DEBUG; call the result to read everything written so far."""
    root = logging.getLogger()
    level, output = root.level, io.StringIO()
    # Not capsys: its stream of the setup phase is closed when the test starts.
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", output)
        configure_logging(Settings(log_level="DEBUG", log_json=True))
    yield output.getvalue
    root.setLevel(level)
    for handler in [h for h in root.handlers if (h.get_name() or "").startswith(HANDLER_NAME_PREFIX)]:
        root.removeHandler(handler)
        handler.close()
