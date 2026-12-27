"""The small incident of the provider contract tests, served from a snapshot."""

import pytest

from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from tests.unit.engine.telemetry.contract.scenario import incident
from tests.unit.engine.telemetry.contract.snapshot_backend import snapshot_provider


@pytest.fixture(scope="session")
def provider(tmp_path_factory: pytest.TempPathFactory) -> SnapshotProvider:
    return snapshot_provider(incident(), tmp_path_factory.mktemp("incident"))
