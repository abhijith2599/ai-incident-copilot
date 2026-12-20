import shutil
from pathlib import Path

import pytest

from tests.fixtures.snapshots.make_fixture import FIXTURE_ROOT, INCIDENT_ID

FIXTURE_DIR = FIXTURE_ROOT / INCIDENT_ID


@pytest.fixture
def fixture_copy(tmp_path: Path) -> Path:
    """A writable copy of the fixture snapshot."""
    target = tmp_path / INCIDENT_ID
    shutil.copytree(FIXTURE_DIR, target)
    return target
