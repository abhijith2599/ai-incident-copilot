from datetime import timedelta
from typing import Any

import pytest

from copilot.engine.agent.checks import grant_checks
from copilot.engine.agent.contracts import WantedCheck
from tests.unit.engine.agent.parts import run_request, wanted

RUN = run_request()  # the alert starts at 10:00, "now" is 10:02

KNOWN = {"web", "a", "b", "c", "d"}


def checks(*values: dict[str, Any]) -> list[WantedCheck]:
    return [WantedCheck.model_validate(value) for value in values]


def test_a_granted_check_gets_the_usual_window() -> None:
    granted, rejected = grant_checks(
        checks(wanted("log_errors", service="web", contains="pool")),
        RUN,
        (),
        services=KNOWN,
        is_last_round=False,
    )

    assert rejected == []
    assert granted[0].asked_by_model
    assert granted[0].arguments == {
        "service": "web",
        "contains": "pool",
        "level": "ERROR",
        "start": "2026-12-01T09:55:00Z",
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
    granted, rejected = grant_checks(checks(check), RUN, (), services=KNOWN, is_last_round=False)

    assert granted == ()
    assert [item.reason for item in rejected] == ["not a valid call"]


def test_repeats_and_checks_beyond_the_fourth_are_rejected() -> None:
    first = wanted("error_rate", service="web")
    others = [wanted("error_rate", service=name) for name in ("a", "b", "c", "d")]
    asked = [
        grant_checks(
            checks(wanted("latency_p95", service="web")), RUN, (), services=KNOWN, is_last_round=False
        )[0][0]
    ]

    granted, rejected = grant_checks(
        checks(first, first, wanted("latency_p95", service="web"), *others),
        RUN,
        asked,
        services=KNOWN,
        is_last_round=False,
    )

    assert [request.arguments["service"] for request in granted] == ["web", "a", "b", "c"]
    assert [item.reason for item in rejected] == ["already asked", "already asked", "too many checks"]


@pytest.mark.parametrize("end", ["2026-12-01T10:30:00Z", "2026-12-01T10:30:00", "2026-12-01T16:00:00+05:30"])
def test_the_end_of_a_check_is_cut_at_now(end: str) -> None:
    asked = wanted("error_rate", service="web", start="2026-12-01T09:59:00", end=end)

    granted, _ = grant_checks(checks(asked), RUN, (), services=KNOWN, is_last_round=False)

    assert granted[0].arguments == {
        "service": "web",
        "start": "2026-12-01T09:59:00Z",
        "end": "2026-12-01T10:02:00Z",
    }


@pytest.mark.parametrize(
    "start", ["2026-12-01T10:02:00Z", "0001-01-01T00:00:00+05:30", "2026-12-01T05:00:00Z"]
)
def test_a_window_after_now_or_out_of_bounds_is_rejected(start: str) -> None:
    asked = wanted("error_rate", service="web", start=start)

    granted, rejected = grant_checks(checks(asked), RUN, (), services=KNOWN, is_last_round=False)

    assert (granted, len(rejected)) == ((), 1)


def test_the_last_round_grants_nothing_and_still_says_why() -> None:
    wishes = checks(wanted("error_rate", service="web"), wanted("run_shell"))

    granted, rejected = grant_checks(wishes, RUN, (), services=KNOWN, is_last_round=True)

    assert granted == ()
    assert [item.reason for item in rejected] == ["no round left", "not a valid call"]


def test_a_service_outside_the_policy_is_not_asked_about() -> None:
    wishes = checks(wanted("error_rate", service="billing"), wanted("recent_deploys"))

    granted, rejected = grant_checks(wishes, RUN, (), services=KNOWN, is_last_round=False)

    assert [request.tool for request in granted] == ["recent_deploys"]
    assert [item.reason for item in rejected] == ["not a service it may ask about"]


@pytest.mark.parametrize(
    ("tool", "start"),
    [
        ("slow_traces", "10:00"),
        ("service_graph", "10:00"),
        ("error_signatures", "09:55"),
        ("log_errors", "09:55"),
        ("recent_deploys", "09:00"),
        ("error_rate", "09:45"),
        ("latency_p95", "09:45"),
        ("cpu_cores", "09:45"),
        ("db_connections", "09:45"),
        ("container_restarts", "09:45"),
    ],
)
def test_every_tool_has_its_usual_window(tool: str, start: str) -> None:
    service = {} if tool == "service_graph" else {"service": "web"}
    run = run_request(as_of=RUN.alert.starts_at + timedelta(minutes=30))

    granted, _ = grant_checks(checks(wanted(tool, **service)), run, (), services=KNOWN, is_last_round=False)

    window = (granted[0].arguments["start"], granted[0].arguments["end"])
    assert window == (f"2026-12-01T{start}:00Z", "2026-12-01T10:03:00Z")
