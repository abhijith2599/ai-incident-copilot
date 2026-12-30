"""The printed report."""

from typing import Any

from copilot.commands.report_text import report_text
from copilot.engine.agent.contracts import RunReport, RunStatus
from tests.unit.engine.agent.compression.samples import DAY
from tests.unit.engine.agent.parts import hypothesis, wanted
from tests.unit.engine.agent.run_store_contract import report

ID, OTHER = "ev_0123456789abcdef", "ev_1111111111111111"
IMPACT = {
    "metric": "error_rate",
    "unit": "share",
    "before": 0.001,
    "now": 0.42,
    "now_at": f"{DAY}T10:01:00Z",
    "began_at": f"{DAY}T09:58:00Z",
    "is_ongoing": True,
    "evidence_id": ID,
}


def printed(status: RunStatus = RunStatus.DIAGNOSED, **changes: Any) -> str:
    values = report().model_dump() | {"status": status} | changes
    return report_text(RunReport.model_validate(values))


FULL = f"""DIAGNOSED: HighErrorRate on web
Alert since 2026-12-01 10:00:00 (all times UTC)
Impact: error_rate 42.0% at 10:01:00, usually 0.1%; changed at about 09:58:00, still going on
[{ID}]

Likely cause, most likely first (it cites the evidence below, that is no proof)
1. web (code_change): A change broke it.
   - {ID} seven errors
   - {OTHER} a change
2. web > db:5432 (network, a second fault): A change broke it.
   - {ID}, see above
The errors of web that still go on began at 09:58:30. Compare that with the deploys: restarts cause errors
too.

Ruled out by the model
- mail: It is calm. [{OTHER}]

Look at next
   Read the change.

Deploys between 2026-12-01 09:30:00 and 10:02:00: 1, 2 older ones not listed
   Asked for the 60 minutes before the alert, but only 30 of them are known.
- 09:57:00 web abc "tidy"

Services that started shortly before the alert or later
- web 09:57:05, 09:59:00 and 1 more"""


def test_a_full_report() -> None:
    text = printed(
        impact=IMPACT,
        first_failure_at=f"{DAY}T09:58:30Z",
        hypotheses=[
            hypothesis("web", ID, OTHER, claim="A change broke it."),
            hypothesis("web", ID, target="db:5432", category="network", independent_of_first=True),
        ],
        evidence=[{"evidence_id": ID, "text": "seven errors"}, {"evidence_id": OTHER, "text": "a change"}],
        ruled_out=[{"subject": "mail", "reason": "It is calm.", "evidence_ids": [OTHER]}],
        deploys=[{"service": "web", "commit": "abc", "deployed_at": f"{DAY}T09:57:00Z", "message": "tidy"}],
        deploys_not_listed=2,
        deploys_asked={"start": f"{DAY}T09:00:00Z", "end": f"{DAY}T10:02:00Z"},
        deploys_covered={"start": f"{DAY}T09:30:00Z", "end": f"{DAY}T10:02:00Z"},
        process_starts=[
            {"service": "web", "started_at": [f"{DAY}T09:57:05Z", f"{DAY}T09:59:00Z"], "not_listed": 1}
        ],
        next_check="Read the change.",
    )

    assert text == FULL


def test_what_is_not_known_is_said() -> None:
    text = printed(
        RunStatus.NOT_ENOUGH_EVIDENCE,
        not_enough_evidence="Nothing about memory.",
        unavailable=["cpu_cores web (no data)"],
        dropped=[{"evidence_id": ID, "what": "3 log lines"}],
        rejected_checks=[{"check": wanted("run_shell", service="web"), "reason": "not a valid call"}],
        not_looked_at=["mail"],
    )

    assert text.startswith("NOT ENOUGH EVIDENCE")
    for expected in (
        "Nothing about memory.",
        "Impact: not known",
        "Deploys: not known",
        "- no answer: cpu_cores web (no data)",
        f"- not shown to the model: 3 log lines [{ID}]",
        "- check not made, not a valid call: run_shell web (It would decide.)",
        "- services nobody looked at: mail",
    ):
        assert expected in text


def test_a_kept_first_diagnosis_is_marked() -> None:
    assert "(reason day_limit)" in printed(second_round_problem="day_limit")


def test_hostile_text_is_only_text() -> None:
    nasty = "\x1b[2J![x](http://evil)\u202e<script>"
    text = printed(
        hypotheses=[hypothesis("web", ID, claim=nasty)], evidence=[{"evidence_id": ID, "text": nasty}]
    )

    assert not {"\x1b", "\u202e"} & set(text)
    assert "](" not in text
    assert "<script" not in text


def test_dropped_citations_are_counted() -> None:
    assert "nothing about their subject: 2" in printed(citations_dropped=2)
    assert "nothing about their subject" not in printed()


def refused(reason: str, *tools: str) -> list[dict[str, Any]]:
    return [{"check": wanted(tool, service="web"), "reason": reason} for tool in tools]


def test_a_few_refused_checks_keep_why_they_were_wanted() -> None:
    text = printed(rejected_checks=refused("no round left", "diff", "diff", "get_trace"))

    assert text.count("- check not made, no round left: diff web (It would decide.)") == 2
    assert text.count("check not made") == 3


def test_many_refused_checks_share_a_line_for_each_reason() -> None:
    tools = ["cpu_cores"] * 30 + ["diff"] * 2 + ["get_trace", "log_errors", "slow_traces"]
    many = refused("too many checks", *tools) + refused("already asked", "diff")

    text = " ".join(printed(rejected_checks=many).split())

    assert text.count("not made") == 2
    assert (
        "- 35 checks not made, too many checks: cpu_cores web (30x), diff web (2x), get_trace web (1x) "
        "and 2 more - check not made, already asked: diff web (It would decide.)"
    ) in text
