"""A report for a person who was just woken up: what is broken, why we think so, what to look at next."""

from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import datetime

from copilot.commands.terminal import line
from copilot.engine.agent.contracts import Hypothesis, Impact, RejectedCheck, RunReport, RunStatus
from copilot.engine.mcp_server.contracts import ToolName

_HEADLINES = {
    RunStatus.DIAGNOSED: "DIAGNOSED",
    RunStatus.NOT_ENOUGH_EVIDENCE: "NOT ENOUGH EVIDENCE",
    RunStatus.NOT_DIAGNOSED: "NOT DIAGNOSED: the model gave no usable answer",
}
_DETAIL = 3
_BULLET = 2
_NUMBER = 3
_REFUSED_IN_FULL = 3  # refused checks with the same reason; more than these share one line


def report_text(report: RunReport) -> str:
    """The whole report. Times are UTC."""
    parts = (_head, _causes, _ruled_out, _next_check, _deploys, _process_starts, _unknown)
    sections = ("\n".join(part(report)) for part in parts)
    return "\n\n".join(section for section in sections if section)


def _head(report: RunReport) -> Iterator[str]:
    alert = report.alert
    yield line(f"{_HEADLINES[report.status]}: {alert.name} on {alert.service}")
    yield line(f"Alert since {_moment(alert.starts_at)} (all times UTC)")
    if report.impact:
        yield line(_impact(report.impact))
    else:
        yield line("Impact: not known, the metric of the alert or its usual level is missing")


def _impact(impact: Impact) -> str:
    now, before = (_value(impact, value) for value in (impact.now, impact.before))
    text = f"Impact: {impact.metric} {now} at {impact.now_at:%H:%M:%S}, usually {before}"
    if impact.began_at is None:
        return f"{text}; no clear change [{impact.evidence_id}]"
    state = "still going on" if impact.is_ongoing else "back to normal"
    return f"{text}; changed at about {impact.began_at:%H:%M:%S}, {state} [{impact.evidence_id}]"


def _value(impact: Impact, value: float) -> str:
    if impact.metric == ToolName.ERROR_RATE:
        return f"{value:.1%}"
    return f"{value:.0f} {impact.unit}"


def _causes(report: RunReport) -> Iterator[str]:
    if report.not_enough_evidence:
        yield line("What is missing")
        yield line(report.not_enough_evidence, _DETAIL)
    if report.hypotheses:
        yield line("Likely cause, most likely first (it cites the evidence below, that is no proof)")
    evidence = {item.evidence_id: item.text for item in report.evidence}
    for number, hypothesis in enumerate(report.hypotheses, start=1):
        yield line(f"{number}. {_place(hypothesis)}: {hypothesis.claim}", hang=_NUMBER)
        for evidence_id in dict.fromkeys(hypothesis.evidence_ids):
            text = evidence.pop(evidence_id, None)  # each only once, however often it is cited
            yield line(f"- {evidence_id} {text}" if text else f"- {evidence_id}, see above", _DETAIL, _BULLET)
    if report.first_failure_at:
        yield line(
            f"The errors of {report.hypotheses[0].component} that still go on began at "
            f"{report.first_failure_at:%H:%M:%S}. Compare that with the deploys: restarts cause errors too."
        )
    if report.second_round_problem:
        yield line(
            "The model wanted more checks, but the round with them gave no diagnosis "
            f"(reason {report.second_round_problem}). This is the one from before them."
        )
    if report.citations_dropped:
        yield line(
            f"Citations left out because they said nothing about their subject: {report.citations_dropped}"
        )


def _place(hypothesis: Hypothesis) -> str:
    target = f" > {hypothesis.target}" if hypothesis.target else ""
    extra = ", a second fault" if hypothesis.independent_of_first else ""
    return f"{hypothesis.component}{target} ({hypothesis.category.value}{extra})"


def _ruled_out(report: RunReport) -> Iterator[str]:
    if report.ruled_out:
        yield line("Ruled out by the model")
    for item in report.ruled_out:
        yield line(f"- {item.subject}: {item.reason} [{', '.join(item.evidence_ids)}]", hang=_BULLET)


def _next_check(report: RunReport) -> Iterator[str]:
    if report.next_check:
        yield line("Look at next")
        yield line(report.next_check, _DETAIL)


def _deploys(report: RunReport) -> Iterator[str]:
    covered = report.deploys_covered
    if covered is None:
        yield line("Deploys: not known")
        return
    amount = "none" if not report.deploys else str(len(report.deploys))
    older = f", {report.deploys_not_listed} older ones not listed" if report.deploys_not_listed else ""
    yield line(f"Deploys between {_moment(covered.start)} and {covered.end:%H:%M:%S}: {amount}{older}")
    if report.deploys_asked and report.deploys_asked.start < covered.start:
        asked, known = (
            _minutes_before(report, start) for start in (report.deploys_asked.start, covered.start)
        )
        yield line(
            f"Asked for the {asked} minutes before the alert, but only {known} of them are known.", _DETAIL
        )
    for deploy in report.deploys:
        yield line(
            f'- {deploy.deployed_at:%H:%M:%S} {deploy.service} {deploy.commit} "{deploy.message}"',
            hang=_BULLET,
        )


def _process_starts(report: RunReport) -> Iterator[str]:
    if report.process_starts:
        yield line("Services that started shortly before the alert or later")
    for item in report.process_starts:
        times = ", ".join(f"{at:%H:%M:%S}" for at in item.started_at)
        more = f" and {item.not_listed} more" if item.not_listed else ""
        yield line(f"- {item.service} {times}{more}", hang=_BULLET)


def _minutes_before(report: RunReport, moment: datetime) -> int:
    return round((report.alert.starts_at - moment).total_seconds() / 60)


def _unknown(report: RunReport) -> Iterator[str]:
    lines = [
        *(f"- no answer: {question}" for question in report.unavailable),
        *(f"- not shown to the model: {item.what} [{item.evidence_id}]" for item in report.dropped),
        *_not_made(report.rejected_checks),
    ]
    if report.not_looked_at:
        lines.append(f"- services nobody looked at: {', '.join(report.not_looked_at)}")
    if lines:
        yield line("What this report does not know")
        yield from (line(text, hang=_BULLET) for text in lines)


def _not_made(items: Sequence[RejectedCheck]) -> Iterator[str]:
    """A model can ask for any number of checks, so a long list must not bury the rest of the report."""
    for reason in dict.fromkeys(item.reason for item in items):
        refused = [item for item in items if item.reason == reason]
        if len(refused) <= _REFUSED_IN_FULL:
            for item in refused:
                yield f"- check not made, {reason}: {_asked(item)} ({item.check.reason})"
            continue
        kinds = Counter(map(_asked, refused))
        named = [f"{asked} ({times}x)" for asked, times in kinds.most_common(_REFUSED_IN_FULL)]
        more = f" and {len(kinds) - len(named)} more" if len(kinds) > len(named) else ""
        yield f"- {len(refused)} checks not made, {reason}: {', '.join(named)}{more}"


def _asked(item: RejectedCheck) -> str:
    return " ".join(filter(None, (item.check.tool, item.check.service)))


def _moment(at: datetime) -> str:
    return f"{at:%Y-%m-%d %H:%M:%S}"
