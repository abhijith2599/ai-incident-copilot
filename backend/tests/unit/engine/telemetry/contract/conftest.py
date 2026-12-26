"""Every test of this folder runs once per provider."""

from collections.abc import Callable

import httpx
import pytest
import respx

from copilot.engine.telemetry import TelemetryProvider
from tests.unit.engine.telemetry.contract.live_backend import live_provider
from tests.unit.engine.telemetry.contract.scenario import Scenario, incident
from tests.unit.engine.telemetry.contract.snapshot_backend import snapshot_provider

Serve = Callable[..., TelemetryProvider]


@pytest.fixture(params=["snapshot", "live"])
def serve(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    router: respx.MockRouter,
    http_client: httpx.AsyncClient,
) -> Serve:
    """Build the provider under test from a scenario; `down` names the sources that fail."""

    def build(scenario: Scenario, down: frozenset[str] = frozenset()) -> TelemetryProvider:
        if request.param == "live":
            return live_provider(scenario, router, http_client, down)
        return snapshot_provider(scenario, tmp_path_factory.mktemp("backend"), down)

    return build


@pytest.fixture
def provider(serve: Serve) -> TelemetryProvider:
    return serve(incident())
