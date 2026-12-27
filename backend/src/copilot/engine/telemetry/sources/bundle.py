"""All telemetry sources of one running stack, built from the settings."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Self

import httpx

from copilot.core.config import Settings
from copilot.engine.telemetry.metric_queries import load_metric_queries
from copilot.engine.telemetry.models import MetricName
from copilot.engine.telemetry.sources.alertmanager import AlertmanagerSource
from copilot.engine.telemetry.sources.deploys import GitTagDeploySource
from copilot.engine.telemetry.sources.jaeger import JaegerSource
from copilot.engine.telemetry.sources.loki import LokiSource
from copilot.engine.telemetry.sources.prometheus import PrometheusSource


@dataclass(frozen=True, slots=True)
class TelemetrySources:
    """The five clients, the PromQL template of every metric and how long two backends keep data."""

    prometheus: PrometheusSource
    loki: LokiSource
    jaeger: JaegerSource
    alertmanager: AlertmanagerSource
    deploys: GitTagDeploySource
    metric_queries: Mapping[MetricName, str]
    metric_retention: timedelta
    log_retention: timedelta

    @classmethod
    def from_settings(cls, settings: Settings, client: httpx.AsyncClient) -> Self:
        """Point every client at its configured backend; `client` is shared and stays owned by the caller."""
        return cls(
            prometheus=PrometheusSource(client, str(settings.prometheus_url)),
            loki=LokiSource(client, str(settings.loki_url)),
            jaeger=JaegerSource(client, str(settings.jaeger_url)),
            alertmanager=AlertmanagerSource(client, str(settings.alertmanager_url)),
            deploys=GitTagDeploySource(settings.deploy_repo, settings.telemetry_timeout_s),
            metric_queries=load_metric_queries(settings.metric_queries_file),
            metric_retention=settings.prom_retention,
            log_retention=settings.loki_retention,
        )
