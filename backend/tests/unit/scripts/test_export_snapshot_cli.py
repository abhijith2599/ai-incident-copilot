from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import respx

from copilot.core.config import get_settings
from copilot.engine.telemetry.snapshot import collectors
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider
from scripts.export_snapshot import main
from tests.unit.engine.telemetry.fake_stack import FakeStack

GOOD_ID = "inc-20261201T100000Z-3fa9c1"


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeStack]:
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    monkeypatch.setenv("DEPLOY_REPO", str(tmp_path / "deploy-repo"))
    monkeypatch.setattr("scripts.export_snapshot.configure_logging", lambda *_: None)
    monkeypatch.setattr(collectors, "RETRY_DELAY_S", 0)
    get_settings.cache_clear()
    injected_at = (datetime.now(UTC) - timedelta(minutes=5)).replace(microsecond=0)
    with respx.mock(assert_all_called=False) as router:
        yield FakeStack(injected_at, tmp_path / "deploy-repo", router)


def id_of(stack: FakeStack) -> str:
    return f"inc-{stack.injected_at:%Y%m%dT%H}0000Z-3fa9c1"


def args_for(stack: FakeStack, *extra: str) -> list[str]:
    return ["--incident-id", id_of(stack), *extra]


def zulu(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_cli_writes_a_snapshot_and_prints_the_counts(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(args_for(stack)) == 0
    root = tmp_path / "snapshots" / id_of(stack)
    expected = f"snapshot written: {root} (metrics=42 logs=6 spans=2 alerts=1 deploys=0)"
    assert expected in capsys.readouterr().out
    assert SnapshotProvider.open(root).manifest.exporter_commit


def test_cli_reports_an_unavailable_source_and_succeeds(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.down = {"jaeger"}
    assert main(args_for(stack, "--out", str(tmp_path / "other"))) == 0
    assert "spans=unavailable" in capsys.readouterr().out
    assert (tmp_path / "other" / id_of(stack)).is_dir()


def test_cli_require_all_exits_1_and_writes_nothing(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.down = {"jaeger"}
    assert main(args_for(stack, "--require-all")) == 1
    assert "unavailable: spans" in capsys.readouterr().err
    assert not (tmp_path / "snapshots").exists()


def test_cli_exits_1_without_a_gateway_alert(stack: FakeStack, capsys: pytest.CaptureFixture[str]) -> None:
    stack.alerts.clear()
    assert main(args_for(stack)) == 1
    assert "--started-at" in capsys.readouterr().err


def test_cli_exits_2_when_the_override_meets_an_alert(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(args_for(stack, "--started-at", zulu(stack.alert_at))) == 2
    assert "drop --started-at" in capsys.readouterr().err
    assert not (tmp_path / "snapshots").exists()


def test_cli_output_never_shows_since(stack: FakeStack, capsys: pytest.CaptureFixture[str]) -> None:
    since = stack.injected_at - timedelta(seconds=13)
    assert main(args_for(stack, "--since", zulu(since))) == 0
    shown = "".join(capsys.readouterr())
    assert "snapshot written" in shown
    assert since.strftime("%H:%M:%S") not in shown


def test_cli_exits_1_when_the_output_cannot_be_written(
    stack: FakeStack, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("not a directory", encoding="utf-8")
    assert main(args_for(stack, "--out", str(tmp_path / "file"))) == 1
    assert "export failed" in capsys.readouterr().err


def test_cli_exits_1_when_the_snapshot_exists(stack: FakeStack, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = args_for(stack)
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
    main(args_for(stack))
    assert requests_before == [0]
    assert stack.prometheus.called


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([GOOD_ID, "--since", "2026-12-01T10:15:00"], "UTC"),
        ([GOOD_ID, "--started-at", "2026-12-01T10:15:00+05:30"], "UTC"),
        ([GOOD_ID, "--since", "yesterday"], "ISO 8601"),
        ([GOOD_ID, "--since", "9998-01-01T00:00:00Z"], "--since is in the future"),
        ([GOOD_ID, "--started-at", "9998-01-01T00:00:00Z"], "--started-at is in the future"),
        (["inc-payments"], "incident_id"),
        (["inc-20261201T101500Z-3fa9c1"], "full UTC hour"),
        ([GOOD_ID, "--window-minutes", "61"], "window_minutes"),
        ([GOOD_ID, "--wait-after-alert", "-1"], "wait_after_alert_s"),
    ],
)
def test_cli_rejects_bad_arguments(
    arguments: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--incident-id", *arguments])
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_cli_help_says_to_export_while_the_alert_fires(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    assert "while the alert is still firing" in capsys.readouterr().out
