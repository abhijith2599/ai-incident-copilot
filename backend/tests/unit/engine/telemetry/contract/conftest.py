"""Every test of this folder runs once per provider."""

from collections.abc import Callable

import pytest

from copilot.engine.telemetry import TelemetryProvider
from tests.unit.engine.telemetry.contract.scenario import Scenario, incident
from tests.unit.engine.telemetry.contract.snapshot_backend import snapshot_provider

Serve = Callable[..., TelemetryProvider]


@pytest.fixture(params=["snapshot"])
def serve(tmp_path_factory: pytest.TempPathFactory) -> Serve:
    """Build the provider under test from a scenario; `down` names the sources that fail."""

    def build(scenario: Scenario, down: frozenset[str] = frozenset()) -> TelemetryProvider:
        return snapshot_provider(scenario, tmp_path_factory.mktemp("backend"), down)

    return build


@pytest.fixture
def provider(serve: Serve) -> TelemetryProvider:
    return serve(incident())
