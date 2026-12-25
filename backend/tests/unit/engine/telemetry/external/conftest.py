from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

CASE = "re3ob_cartservice_f1_1"
START = 1_700_000_000
END = START + 1440
INJECT = START + 720
ROWS = [START + 500, INJECT, START + 900]


@pytest.fixture
def case_dir(tmp_path: Path) -> Path:
    """A synthetic case with the column layout recorded from RE3-OB."""
    root = tmp_path / "cache" / CASE
    root.mkdir(parents=True)
    (root / "inject_time.txt").write_text(str(INJECT), encoding="utf-8")
    _write_metrics(root)
    logs = {
        "timestamp": ROWS,
        "container_name": ["frontend", "cartservice", "frontend"],
        "message": ["request started", "fail: System.OverflowException", "warn: slow"],
    }
    pq.write_table(pa.table(logs), root / "logs.parquet")
    _write_traces(root)
    return root


def _write_metrics(root: Path) -> None:
    metrics = {
        "time": [START, INJECT, END],
        "frontend_cpu": [1.0, 2.0, 3.0],
        "frontend-external_latency-90": [0.1, float("nan"), 0.3],
    }
    pq.write_table(pa.table(metrics), root / "metrics.parquet")


def _write_traces(root: Path) -> None:
    traces = {
        "traceID": ["t1", "t1", "t1"],
        "spanID": ["a", "b", "c"],
        "serviceName": ["frontend", "cartservice", "frontend"],
        "methodName": [None, "AddItem", "AddItem"],
        "operationName": ["frontend", "CartService/AddItem", "CartService/AddItem"],
        "parentSpanID": [None, "a", "a"],
        "startTime": [INJECT * 1_000_000 + 5] * 3,
        "duration": [57_561, 4_000, 3_000],
        "statusCode": pa.array([None, 9, 0], type=pa.int64()),
    }
    pq.write_table(pa.table(traces), root / "traces.parquet")
