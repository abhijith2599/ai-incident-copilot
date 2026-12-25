from pathlib import Path

import pytest

from copilot.core.config import get_settings
from copilot.engine.telemetry.metric_queries import load_metric_queries, render
from copilot.engine.telemetry.models import MetricName


def test_metric_queries_cover_every_metric_name() -> None:
    assert set(load_metric_queries(get_settings().metric_queries_file)) == set(MetricName)


@pytest.mark.parametrize("metric", MetricName)
def test_shipped_templates_render(metric: MetricName) -> None:
    template = load_metric_queries(get_settings().metric_queries_file)[metric]
    promql = render(template, "shoplite-postgres")
    assert 'service_name="shoplite-postgres"' in promql
    assert "{service}" not in promql


@pytest.mark.parametrize("name", ['x"} or vector(1)', "gateway\n", "Gateway", "-gateway", "a" * 42, ""])
def test_render_rejects_bad_service_name(name: str) -> None:
    with pytest.raises(ValueError, match="invalid service name"):
        render('up{service_name="{service}"}', name)


def write_queries(path: Path, skip: MetricName | None = None, template: str = '"up{service}"') -> Path:
    lines = [f"{metric.value}: {template}" for metric in MetricName if metric is not skip]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def test_load_rejects_missing_metric(tmp_path: Path) -> None:
    file = write_queries(tmp_path / "metrics.yaml", skip=MetricName.SATURATION)
    with pytest.raises(ValueError, match="no query for saturation"):
        load_metric_queries(file)


def test_load_rejects_template_without_placeholder(tmp_path: Path) -> None:
    file = write_queries(tmp_path / "metrics.yaml", template="up")
    with pytest.raises(ValueError, match=r"no \{service\} placeholder"):
        load_metric_queries(file)


def test_load_rejects_unknown_metric(tmp_path: Path) -> None:
    file = write_queries(tmp_path / "metrics.yaml")
    file.write_text(file.read_text(encoding="utf-8") + '\nlatency_p99: "up{service}"', encoding="utf-8")
    with pytest.raises(ValueError, match="latency_p99"):
        load_metric_queries(file)
