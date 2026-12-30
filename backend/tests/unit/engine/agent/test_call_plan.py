"""The windows of the planned calls. The alert starts at 10:00."""

from datetime import timedelta

import pytest

from copilot.engine.agent.call_plan import (
    from_answer,
    metric_calls,
    service_calls,
    slow_requests,
    triage_calls,
)
from copilot.engine.agent.contracts import RunRequest, ToolRequest
from copilot.engine.mcp_server.contracts import ToolName
from tests.unit.engine.agent.parts import run_request

EARLY = run_request()  # "now" is 10:02
RUN = run_request(as_of=EARLY.alert.starts_at + timedelta(minutes=30))


def asked(*requests: ToolRequest) -> list[tuple[str, str, str]]:
    """Tool and window, as clock times."""
    return [(r.tool.value, r.arguments["start"][11:16], r.arguments["end"][11:16]) for r in requests]


def everything(run: RunRequest) -> tuple[ToolRequest, ...]:
    metrics = metric_calls(run, ToolName.CPU_CORES, ["web"])
    return (*triage_calls(run), *service_calls(run, ["web", "db"]), slow_requests(run), *metrics)


def test_the_planned_windows() -> None:
    assert asked(*everything(RUN)) == [
        ("error_rate", "09:50", "10:03"),
        ("latency_p95", "09:50", "10:03"),
        ("service_graph", "09:45", "09:55"),
        ("service_graph", "10:00", "10:03"),
        ("recent_deploys", "09:00", "10:03"),
        *[
            ("error_signatures", "09:45", "09:55"),
            ("error_signatures", "09:55", "10:03"),
            ("container_restarts", "09:45", "10:03"),
        ]
        * 2,
        ("slow_traces", "10:00", "10:03"),
        ("cpu_cores", "09:45", "10:03"),
    ]


def test_no_planned_call_looks_beyond_now() -> None:
    assert max(end for _, _, end in asked(*everything(EARLY))) == "10:02"


@pytest.mark.parametrize(("symptom", "only_failed"), [("error_rate", True), ("latency", False)])
def test_failing_requests_are_read_for_an_error_alert(symptom: str, only_failed: bool) -> None:
    run = run_request(alert=RUN.alert.model_copy(update={"symptom": symptom}))

    assert slow_requests(run).arguments["errors_only"] is only_failed


def test_values_from_an_answer_must_be_valid_arguments() -> None:
    assert from_answer(ToolName.GET_TRACE, {"trace_id": "../secret"}) is None
    assert from_answer(ToolName.DIFF, {"service": "web", "commit": "abcdef012345"}) is not None
