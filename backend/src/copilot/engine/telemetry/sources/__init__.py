"""Read-only clients for the live telemetry backends.

Every client raises `TelemetrySourceError` when its backend cannot answer, so a caller never mistakes an
outage for "nothing matched".
"""

from copilot.engine.telemetry.sources.alertmanager import AlertmanagerSource, started_in
from copilot.engine.telemetry.sources.bundle import TelemetrySources
from copilot.engine.telemetry.sources.deploys import GitTagDeploySource
from copilot.engine.telemetry.sources.errors import TelemetrySourceError
from copilot.engine.telemetry.sources.health import PrometheusHealth
from copilot.engine.telemetry.sources.jaeger import JaegerSource
from copilot.engine.telemetry.sources.loki import LineFilter, LokiSource
from copilot.engine.telemetry.sources.prometheus import PrometheusSource
from copilot.engine.telemetry.sources.result import Fetched

__all__ = [
    "AlertmanagerSource",
    "Fetched",
    "GitTagDeploySource",
    "JaegerSource",
    "LineFilter",
    "LokiSource",
    "PrometheusHealth",
    "PrometheusSource",
    "TelemetrySourceError",
    "TelemetrySources",
    "started_in",
]
