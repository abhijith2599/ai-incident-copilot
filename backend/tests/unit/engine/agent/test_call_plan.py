from typing import Any

import pytest

from copilot.engine.agent.call_plan import grant_checks, service_calls, triage_calls
from copilot.engine.agent.contracts import WantedCheck
from tests.unit.engine.agent.parts import run_request, wanted

RUN = run_request()  # the alert starts at 10:00, "now" is 10:02


def checks(*values: dict[str, Any]) -> list[WantedCheck]:
    return [WantedCheck.model_validate(value) for value in values]


def test_no_planned_call_looks_beyond_now() -> None:
    ends = {request.arguments["end"] for request in (*triage_calls(RUN), *service_calls(RUN, ["web", "db"]))}

    assert ends == {"2026-12-01T10:02:00Z"}


def test_a_granted_check_gets_the_usual_window() -> None:
    granted, rejected = grant_checks(checks(wanted("log_errors", service="web", contains="pool")), RUN, ())

    assert rejected == []
    assert granted[0].asked_by_model
    assert granted[0].arguments == {
        "service": "web",
        "contains": "pool",
        "level": "ERROR",
        "start": "2026-12-01T09:45:00Z",
        "end": "2026-12-01T10:02:00Z",
    }


@pytest.mark.parametrize(
    "check",
    [
        wanted("run_shell", service="web"),
        wanted("error_rate"),
        wanted("error_rate", service="web; rm"),
        wanted("error_rate", service="web", start="yesterday"),
        wanted("error_rate", service="web", trace_id="0" * 32),
        wanted("get_trace", trace_id="../secret"),
    ],
)
def test_an_invalid_check_is_rejected_and_kept_for_the_report(check: dict[str, Any]) -> None:
    granted, rejected = grant_checks(checks(check), RUN, ())

    assert granted == ()
    assert [item.reason for item in rejected] == ["not a valid call"]


def test_repeats_and_checks_beyond_the_fourth_are_rejected() -> None:
    first = wanted("error_rate", service="web")
    others = [wanted("error_rate", service=name) for name in ("a", "b", "c", "d")]
    asked = [grant_checks(checks(wanted("latency_p95", service="web")), RUN, ())[0][0]]

    granted, rejected = grant_checks(
        checks(first, first, wanted("latency_p95", service="web"), *others), RUN, asked
    )

    assert [request.arguments["service"] for request in granted] == ["web", "a", "b", "c"]
    assert [item.reason for item in rejected] == ["already asked", "already asked", "too many checks"]
