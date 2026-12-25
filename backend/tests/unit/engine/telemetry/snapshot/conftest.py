import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
import respx

from copilot.engine.telemetry.snapshot import collectors
from tests.fixtures.snapshots.make_fixture import FIXTURE_ROOT, INCIDENT_ID
from tests.unit.engine.telemetry.fake_stack import FakeStack
from tests.unit.engine.telemetry.snapshot.exporting import INJECTED_AT

FIXTURE_DIR = FIXTURE_ROOT / INCIDENT_ID


@pytest.fixture
def fixture_copy(tmp_path: Path) -> Path:
    """A writable copy of the fixture snapshot."""
    target = tmp_path / INCIDENT_ID
    shutil.copytree(FIXTURE_DIR, target)
    return target


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStack]:
    """The live backends of one incident; failed queries are retried at once."""
    monkeypatch.setattr(collectors, "RETRY_DELAY_S", 0)
    with respx.mock(assert_all_called=False) as router:
        yield FakeStack(INJECTED_AT, tmp_path / "deploy-repo", router)
