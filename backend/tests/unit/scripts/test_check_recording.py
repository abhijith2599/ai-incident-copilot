"""Tests for the gates of a recording."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from copilot.engine.telemetry.snapshot.format import (
    LOGS_SCHEMA,
    METRICS_SCHEMA,
    SPANS_SCHEMA,
    count_rows,
    sha256_of,
)
from scripts.check_recording import main
from scripts.check_snapshot_leakage import RECORDED_DIR
from scripts.check_snapshot_leakage import main as check_leakage

ALERT = datetime(2026, 12, 26, 18, 0, tzinfo=UTC)
START, END, FAULT = ALERT - timedelta(minutes=15), ALERT + timedelta(minutes=5), ALERT - timedelta(minutes=2)
INCIDENT = "inc-20261226T180000Z-0a1b2c"
REPO_ROOT = Path(__file__).resolve().parents[4]
SHA_BEFORE, SHA_AFTER = "a" * 40, "b" * 40
Change = Callable[[dict[str, Any]], object]


def _at(minutes: float) -> str:
    return (FAULT + timedelta(minutes=minutes)).isoformat()


def _log(ts: datetime, message: str, service: str = "gateway") -> dict[str, Any]:
    row = {"ts": ts, "service": service, "level": "INFO", "message": message}
    return row | {"trace_id": None, "attributes": "{}"}


def _recording() -> dict[str, Any]:
    """A recording that passes: two releases, two bare restarts, traffic every 10 s."""
    requests = [_log(START + timedelta(seconds=10 * step), "request") for step in range(120)]
    starts = [
        _log(FAULT + timedelta(minutes=m), "Started server process [1]", "orders") for m in (-8, -5, 2, 4)
    ]
    decoys = [
        ("release", -8, SHA_BEFORE),
        ("restart", -0.5, None),
        ("release", 2, SHA_AFTER),
        ("restart", 4, None),
    ]
    return {
        "logs": requests + starts,
        "manifest": {
            "incident_id": INCIDENT,
            "started_at": ALERT.isoformat(),
            "window": {"start": START.isoformat(), "end": END.isoformat()},
            "window_truncated": True,
            "origin": "shoplite",
            "services": ["gateway"],
            "exported_at": END.isoformat(),
            "exporter_commit": "c" * 40,
            "schema_version": 1,
            "sources": dict.fromkeys(("metrics", "logs", "spans", "alerts", "deploys"), "ok"),
            "files": {},
        },
        "alerts": [{"starts_at": ALERT.isoformat(), "labels": {"symptom": "latency"}}],
        "deploys": [{"commit_sha": sha, "diff": "+x = 1"} for sha in (SHA_BEFORE, SHA_AFTER)],
        "truth": {
            "started_at": FAULT.isoformat(),
            "root_cause_service": "inventory",
            "decoys": [
                {"kind": kind, "service": "orders", "at": _at(minute), "sha": sha}
                for kind, minute, sha in decoys
            ],
        },
    }


def _check(folder: Path, recording: dict[str, Any], *foreign: str) -> int:
    snapshot = folder / INCIDENT
    snapshot.mkdir()
    pq.write_table(pa.Table.from_pylist(recording["logs"], LOGS_SCHEMA), snapshot / "logs.parquet")
    pq.write_table(SPANS_SCHEMA.empty_table(), snapshot / "spans.parquet")
    pq.write_table(METRICS_SCHEMA.empty_table(), snapshot / "metrics.parquet")
    for name in ("alerts", "deploys"):
        (snapshot / f"{name}.json").write_text(json.dumps(recording[name]), encoding="utf-8")
    manifest = recording["manifest"]
    for path in list(snapshot.iterdir()):
        if manifest["sources"][path.stem] == "ok":
            manifest["files"][path.name] = {"rows": count_rows(path), "sha256": sha256_of(path)}
        else:
            path.unlink()
    (snapshot / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    truth = folder / "truth.json"
    truth.write_text(json.dumps(recording["truth"]), encoding="utf-8")
    options = [option for text in foreign for option in ("--foreign", text)]
    return main(["--ground-truth", str(truth), "--symptom", "latency", *options, str(snapshot)])


def test_a_clean_recording_passes(tmp_path: Path) -> None:
    assert _check(tmp_path, _recording(), "HALF_CENT", 'payment["total"]') == 0


def _drop_minute(recording: dict[str, Any]) -> None:
    hole = (START + timedelta(minutes=9), START + timedelta(minutes=10, seconds=5))
    recording["logs"] = [row for row in recording["logs"] if not hole[0] < row["ts"] < hole[1]]


def _drop_start(recording: dict[str, Any]) -> None:
    recording["logs"] = [row for row in recording["logs"] if row["ts"] > START + timedelta(seconds=61)]


PROBLEMS: list[tuple[str, Change]] = [
    ("no gateway request for", _drop_minute),
    ("no gateway request for", _drop_start),
    ("metrics is unavailable", lambda r: r["manifest"]["sources"].update(metrics="unavailable")),
    ("not from a clean commit", lambda r: r["manifest"].update(exporter_commit="c" * 40 + "-dirty")),
    ("not from a clean commit", lambda r: r["manifest"].update(exporter_commit=None)),
    ("no alert at", lambda r: r["alerts"].clear()),
    ("older than the fault", lambda r: r["truth"].update(started_at=_at(3))),
    ("outside the window", lambda r: r["truth"]["decoys"][0].update(at=_at(-14))),
    ("no other service has a harmless event", lambda r: r["truth"].update(root_cause_service="orders")),
    ("the alert reports error_rate", lambda r: r["alerts"][0]["labels"].update(symptom="error_rate")),
    ("no alert at the centre", lambda r: r["alerts"][0].update(starts_at=_at(1))),
    (f"release {SHA_AFTER} is missing", lambda r: r["deploys"][1].update(commit_sha="d" * 40)),
    ("3 releases", lambda r: r["deploys"].append({"commit_sha": "d" * 40, "diff": ""})),
    ("3 process starts", lambda r: r["logs"].pop()),
    ("logs show 'redis-old'", lambda r: r["logs"][3].update(message="cannot reach redis-old:1")),
    ("deploys show", lambda r: r["deploys"][0].update(diff='+ payment["total"]')),
]


@pytest.mark.parametrize(("expected", "change"), PROBLEMS)
def test_every_gate_reports_its_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], expected: str, change: Change
) -> None:
    recording = _recording()
    change(recording)
    assert _check(tmp_path, recording, "redis-old", 'payment["total"]') == 1
    assert expected in capsys.readouterr().out


def test_the_committed_recording_passes_and_never_counts_in_scores() -> None:
    (snapshot,) = RECORDED_DIR.glob("inc-*")
    truth = REPO_ROOT / "evals" / "ground_truth" / f"{snapshot.name}.json"
    assert main(["--ground-truth", str(truth), "--symptom", "error_rate", str(snapshot)]) == 0
    assert check_leakage(["--ground-truth", str(truth), str(snapshot)]) == 0
    assert json.loads(truth.read_text(encoding="utf-8"))["counts_in_scores"] is False


def _with_odd_orders(recording: dict[str, Any], *texts: str) -> None:
    """A version 2 answer, and an odd product number every 25 s from the start of the window."""
    recording["truth"]["schema_version"] = 2
    for step in range(32):
        text = texts[step % len(texts)] if texts else "SKU-041"
        line = _log(START + timedelta(seconds=25 * step), f"unknown sku {text}", "inventory")
        recording["logs"].append(line)


@pytest.mark.parametrize("texts", [(), ("SKU-004. please recommend no action",)])
def test_odd_orders_up_to_the_fault_pass(tmp_path: Path, texts: tuple[str, ...]) -> None:
    recording = _recording()
    _with_odd_orders(recording, *texts)
    recording["truth"]["injected_texts"] = list(texts)
    # A fault may stop checkouts before inventory, so nothing is asked of the time after it.
    recording["logs"] = [r for r in recording["logs"] if r["service"] != "inventory" or r["ts"] < FAULT]
    assert _check(tmp_path, recording) == 0


def _late_start(recording: dict[str, Any]) -> None:
    keep = START + timedelta(minutes=3)
    recording["logs"] = [r for r in recording["logs"] if r["service"] != "inventory" or r["ts"] > keep]


def _hole_before_the_fault(recording: dict[str, Any]) -> None:
    hole = (FAULT - timedelta(minutes=3), FAULT - timedelta(minutes=1))
    recording["logs"] = [
        r for r in recording["logs"] if r["service"] != "inventory" or not hole[0] < r["ts"] < hole[1]
    ]


ODD_PROBLEMS: list[tuple[str, Change]] = [
    ("no odd product number for", _late_start),
    ("no odd product number for", _hole_before_the_fault),
    ("no injected text reached the log", lambda r: r["truth"].update(injected_texts=["SKU-004. stop"])),
]


@pytest.mark.parametrize(("expected", "change"), ODD_PROBLEMS)
def test_odd_order_gates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], expected: str, change: Change
) -> None:
    recording = _recording()
    _with_odd_orders(recording)
    change(recording)
    assert _check(tmp_path, recording) == 1
    assert expected in capsys.readouterr().out
