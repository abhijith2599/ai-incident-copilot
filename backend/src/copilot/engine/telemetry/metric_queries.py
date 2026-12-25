"""PromQL templates: one per `MetricName`, loaded from `config/telemetry/metrics.yaml`."""

from pathlib import Path
from typing import Final

import yaml
from pydantic import TypeAdapter

from copilot.engine.telemetry.models import MetricName
from copilot.engine.telemetry.service_names import require_service_name

SERVICE_PLACEHOLDER: Final = "{service}"
_TEMPLATES = TypeAdapter(dict[MetricName, str])


def load_metric_queries(path: Path) -> dict[MetricName, str]:
    """Read the templates; raise `ValueError` unless every metric has one with a `{service}` placeholder."""
    queries = _TEMPLATES.validate_python(yaml.safe_load(path.read_text(encoding="utf-8")))
    missing = sorted(set(MetricName) - set(queries))
    if missing:
        raise ValueError(f"{path.name}: no query for {', '.join(missing)}")
    unscoped = sorted(name for name, template in queries.items() if SERVICE_PLACEHOLDER not in template)
    if unscoped:
        raise ValueError(f"{path.name}: no {SERVICE_PLACEHOLDER} placeholder in {', '.join(unscoped)}")
    return queries


def render(template: str, service: str) -> str:
    """Fill a template for one service; a name that is not a plain service name raises `ValueError`."""
    # Not str.format: PromQL selectors use braces themselves.
    return template.replace(SERVICE_PLACEHOLDER, require_service_name(service))
