"""What code adds to a diagnosis."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from copilot.engine.agent.compression.answers import Deploy
from copilot.engine.agent.contracts import Compressed, Diagnosis, Evidence, RunReport, ShownEvidence
from copilot.engine.agent.evidence_lines import cited_lines
from copilot.engine.agent.impact import impact_of
from copilot.engine.agent.next_check import next_check
from copilot.engine.agent.nodes.report import build_report
from copilot.engine.agent.run import run_agent
from copilot.engine.agent.state import RunState
from copilot.engine.agent.store import InMemoryRunStore
from copilot.engine.llm_gateway.contracts import ChatRequest
from tests.unit.engine.agent.compression.samples import ALERT, DAY, NOW, errors, evidence, group
from tests.unit.engine.agent.parts import (
    ScriptedChat,
    deps,
    diagnosis,
    hypothesis,
    recorded_run,
    run_request,
    tool_request,
    tools_for,
)
from tests.unit.engine.agent.test_run import evidence_id


def full_diagnosis(request: ChatRequest) -> dict[str, Any]:
    prompt = request.messages[1].content
    errors = evidence_id(request, "error_signatures", "payments")
    earlier = prompt.split(errors)[1].split("before: ")[1].split(":")[0]
    change = evidence_id(request, "diff", "payments")
    graph = prompt.split(" service_graph ")[0].rsplit("\n", 1)[1]
    other = {
        "subject": "87e6e4ecdde4",
        "reason": "Only names.",
        "evidence_ids": [evidence_id(request, "diff", "inventory")],
    }
    return diagnosis(
        hypotheses=[
            hypothesis("payments", errors, earlier, change),
            hypothesis("orders", graph, target="payments-upstream:18103", category="failing_dependency"),
        ],
        ruled_out=[other],
        not_enough_evidence=None,
    )


async def full_report(directory: Path) -> RunReport:
    run = await recorded_run()
    async with tools_for(run, directory) as (tools, _):
        return await run_agent(run, deps(ScriptedChat(full_diagnosis), tools, InMemoryRunStore()))


async def test_the_report_of_the_recorded_incident(tmp_path: Path) -> None:
    report = await full_report(tmp_path)

    assert report.impact is not None
    assert (report.impact.metric, report.impact.before, round(report.impact.now, 2)) == (
        "error_rate",
        0,
        0.13,
    )
    assert report.impact.is_ongoing
    # Harmless restarts raise the error rate first; the errors that go on began after the deploy.
    assert report.impact.began_at == datetime(2026, 12, 27, 1, 34, 50, 40_000, tzinfo=UTC)
    assert f"{report.first_failure_at:%H:%M:%S}" == "01:35:30"
    assert [f"{item.deployed_at:%H:%M:%S} {item.commit}" for item in report.deploys] == [
        "01:35:22 6a60ab9e3ee2",
        "01:34:36 87e6e4ecdde4",
    ]
    assert report.deploys_covered is not None
    assert f"{report.deploys_covered.start:%H:%M}" == "01:21"  # an hour was asked for
    assert report.deploys_asked is not None
    assert f"{report.deploys_asked.start:%H:%M}" == "00:36"
    starts = {item.service: [f"{at:%H:%M:%S}" for at in item.started_at] for item in report.process_starts}
    assert starts == {
        "gateway": ["01:34:56"],
        "inventory": ["01:34:39"],
        "payments": ["01:34:10", "01:35:28"],
    }
    assert report.next_check is not None
    assert "6a60ab9e3ee2 of payments" in report.next_check
    assert report.unavailable
    lines = [item.text for item in report.evidence]
    assert "KeyError: -1" in lines[0]
    assert lines[1] == "error_signatures payments 01:21:50-01:31:50: none"
    assert "divmod(amount.scaleb(2), 1)" in lines[2]
    assert 'orders > payments "payments-upstream:18103"' in lines[3]
    assert "failed 74/137 (0)" in lines[3]
    assert not [name for name in RunReport.model_fields if "confidence" in name or "fix" in name]


def metric(*values: float, tool: str = "error_rate", service: str = "web", last: float | None = None) -> Any:
    window: dict[str, Any] = {"start": f"{DAY}T09:50:00Z", "end": f"{DAY}T10:02:00Z"}
    clocks = ["09:50:00", "09:52:00", "09:58:00", "10:00:00", "10:01:00"]
    end = values[-1] if last is None else last
    series = {
        "unit": "u",
        "step_s": 60,
        "max": {"value": max(values), "at": f"{DAY}T10:00:00Z"},
        "last": {"value": end, "at": f"{DAY}T10:01:50Z"},
        "points": list(zip(clocks, values, strict=True)),
    }
    return evidence(tool, {"window": window, "service": service, "series": series}, service=service, **window)


def test_the_impact_of_a_problem_that_goes_on() -> None:
    impact = impact_of(ALERT, [metric(0, 0, 0.3, 0.5, 0.5)])

    assert impact is not None
    assert (impact.before, impact.now, impact.is_ongoing) == (0, 0.5, True)
    assert impact.began_at == datetime(2026, 12, 1, 9, 58, tzinfo=UTC)


def test_the_impact_of_a_problem_that_is_over() -> None:
    impact = impact_of(ALERT, [metric(0, 0, 0.3, 0.5, 0.1, last=0)])

    assert impact is not None
    assert impact.began_at is not None
    assert not impact.is_ongoing


def test_without_a_clear_change_there_is_no_start() -> None:
    impact = impact_of(ALERT, [metric(0.02, 0.02, 0.02, 0.021, 0.02)])

    assert impact is not None
    assert (impact.began_at, impact.is_ongoing) == (None, False)


def test_the_impact_is_about_the_alerted_service_and_metric() -> None:
    slow = ALERT.model_copy(update={"symptom": "latency"})
    answers = [metric(1, 1, 1, 1, 1, service="db"), metric(50, 50, 900, 900, 900, tool="latency_p95")]

    assert impact_of(ALERT, answers) is None
    found = impact_of(slow, answers)
    assert found is not None
    assert found.metric == "latency_p95"


def deploy(clock: str, commit: str, service: str = "web") -> Deploy:
    values = {"service": service, "deployed_at": f"{DAY}T{clock}Z", "commit": commit, "message": "m"}
    return Deploy.model_validate(values)


@pytest.mark.parametrize(
    ("deploys", "expected"),
    [
        (
            [deploy("10:01:00", "late"), deploy("09:58:00", "new"), deploy("09:30:00", "old")],
            "change new of web",
        ),
        ([deploy("09:58:00", "other", "db")], "no deploy of it was found"),
        ([], "no deploy of it was found"),
        (None, "was not available"),
    ],
)
def test_a_code_change_leads_to_its_deploy(deploys: list[Deploy] | None, expected: str) -> None:
    found = Diagnosis.model_validate(
        diagnosis(hypotheses=[hypothesis("web", "ev_1")], not_enough_evidence=None)
    )

    assert expected in next_check(ALERT, found, deploys)


@pytest.mark.parametrize(
    "category",
    [
        "configuration",
        "network",
        "failing_dependency",
        "connection_pool",
        "memory",
        "cpu",
        "traffic",
        "unknown",
    ],
)
def test_every_other_category_has_a_check_of_its_place(category: str) -> None:
    first = hypothesis("web", "ev_1", category=category, target="db:1")
    found = Diagnosis.model_validate(diagnosis(hypotheses=[first], not_enough_evidence=None))

    assert "web to db:1" in next_check(ALERT, found, ())


def test_without_a_diagnosis_the_alerted_service_is_next() -> None:
    assert "logs of web" in next_check(ALERT, None, ())


def state_with(*results: Evidence, component: str = "web") -> RunState:
    found = Diagnosis.model_validate(
        diagnosis(hypotheses=[hypothesis(component, "ev_1")], not_enough_evidence=None)
    )
    return {
        "request": run_request(),
        "results": list(results),
        "planned": (),
        "skipped": (),
        "round": 1,
        "diagnosis": found,
        "compressed": None,
        "citations_dropped": 0,
        "second_round_problem": None,
        "rejected": [],
        "report": None,
    }


def test_the_first_failure_is_the_earliest_that_still_goes_on() -> None:
    def seen(first: str, last: str) -> dict[str, Any]:
        return group(last) | {"first_seen": f"{DAY}T{first}Z", "last_seen": f"{DAY}T{last}Z"}

    own = errors(
        "web", seen("09:59:00", "10:02:00"), seen("09:58:00", "10:01:00"), seen("09:56:00", "09:59:00")
    )
    other = errors("db", seen("09:55:30", "10:02:00"))

    report = build_report(state_with(own, other))

    assert report.first_failure_at == datetime(2026, 12, 1, 9, 58, tzinfo=UTC)


def test_errors_that_ended_give_no_first_failure() -> None:
    assert build_report(state_with(errors("web", group(seen="09:59:00")))).first_failure_at is None


def test_old_process_starts_are_left_out() -> None:
    clocks = ["09:46:00", "09:55:00", "10:01:00"]
    answer = {"window": NOW, "process_starts": [f"{DAY}T{at}Z" for at in clocks], "process_starts_total": 5}
    [found] = build_report(
        state_with(evidence("container_restarts", answer, service="db", **NOW))
    ).process_starts

    assert (found.service, [f"{at:%H:%M}" for at in found.started_at]) == ("db", ["09:55", "10:01"])
    assert found.not_listed == 2


@pytest.mark.parametrize(
    ("subject", "chosen"),
    [("users", 2), ("users-db:5432", 0), ("users-db", 0), ("my-users", 1), ("nobody", 0)],
)
def test_an_evidence_line_must_name_its_subject_as_a_whole(subject: str, chosen: int) -> None:
    lines = ['web > "users-db:5432": failed 1', "my-users: failed 2", '"app/users/x.py:7" failed 3']
    request = tool_request("service_graph", **NOW)
    item = Evidence(evidence_id="ev_" + "1" * 16, request=request, status="ok", text="{}")
    shown = ShownEvidence(evidence_id=item.evidence_id, excerpts=tuple(lines))
    entry = {"subject": subject, "reason": "It is fine.", "evidence_ids": [item.evidence_id]}
    found = Diagnosis.model_validate(diagnosis(ruled_out=[entry]))

    [line] = cited_lines(found, Compressed(text="", shown=(shown,), dropped=()), [item], ALERT)

    assert line.text.endswith(lines[chosen])
