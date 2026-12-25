from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import respx

from copilot.core.config import get_settings
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.export_snapshot import main
from tests.unit.engine.telemetry.fake_stack import FakeStack

INCIDENT_ID = "inc-20261228T101500Z-3fa9c1"


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStack]:
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    monkeypatch.setenv("DEPLOY_REPO", str(tmp_path / "deploy-repo"))
    monkeypatch.setattr("scripts.export_snapshot.configure_logging", lambda *_: None)
    get_settings.cache_clear()
    started_at = (datetime.now(UTC) - timedelta(minutes=5)).replace(microsecond=0)
    with respx.mock(assert_all_called=False) as router:
        yield FakeStack(started_at, tmp_path / "deploy-repo", router)


def args_for(started_at: str, incident_id: str = INCIDENT_ID) -> list[str]:
    return ["--incident-id", incident_id, "--started-at", started_at]


def zulu(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_cli_writes_a_snapshot_and_prints_the_counts(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(args_for(zulu(stack.started_at))) == 0
    root = tmp_path / "snapshots" / INCIDENT_ID
    expected = f"snapshot written: {root} (metrics=52 logs=6 spans=2 alerts=1 deploys=0)"
    assert expected in capsys.readouterr().out
    assert SnapshotProvider.open(root).manifest.exporter_commit


def test_cli_reports_an_unavailable_source_and_succeeds(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.down = {"jaeger"}
    assert main([*args_for(zulu(stack.started_at)), "--out", str(tmp_path / "other")]) == 0
    assert "spans=unavailable" in capsys.readouterr().out
    assert (tmp_path / "other" / INCIDENT_ID).is_dir()


def test_cli_exits_1_when_every_source_is_down(
    stack: FakeStack, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.down = {"prometheus", "loki", "jaeger", "alertmanager"}
    monkeypatch.setenv("DEPLOY_REPO", str(tmp_path / "missing"))
    get_settings.cache_clear()
    assert main(args_for(zulu(stack.started_at))) == 1
    assert "No telemetry source" in capsys.readouterr().err
    assert not (tmp_path / "snapshots").exists()


def test_cli_exits_1_when_the_snapshot_exists(stack: FakeStack, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = args_for(zulu(stack.started_at))
    assert main(arguments) == 0
    assert main(arguments) == 1
    assert "already exists" in capsys.readouterr().err


def test_cli_configures_logging_before_the_first_request(
    stack: FakeStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests_before: list[int] = []
    monkeypatch.setattr(
        "scripts.export_snapshot.configure_logging",
        lambda *_: requests_before.append(stack.prometheus.call_count),
    )
    main(args_for(zulu(stack.started_at)))
    assert requests_before == [0]
    assert stack.prometheus.called


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (args_for("2026-12-28T10:15:00"), "UTC"),
        (args_for("2026-12-28T10:15:00+05:30"), "UTC"),
        (args_for("yesterday"), "ISO 8601"),
        (args_for("2026-12-01T10:15:00Z", "inc-payments"), "incident_id"),
        ([*args_for("2026-12-01T10:15:00Z"), "--window-minutes", "61"], "window_minutes"),
        (args_for("9998-01-01T00:00:00Z"), "future"),
    ],
)
def test_cli_rejects_bad_arguments(
    arguments: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(arguments)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_cli_help_says_to_export_while_the_alert_fires(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "while the alert is still firing" in capsys.readouterr().out
