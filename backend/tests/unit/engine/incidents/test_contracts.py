"""Alerts, jobs and events refuse what makes no sense, and every kind of event has one payload."""

from datetime import UTC, datetime, timedelta
from typing import Any, get_args
from uuid import UUID

import pytest

from copilot.engine.agent.contracts import AlertFacts, RunStatus
from copilot.engine.incidents import (
    ATTEMPTS_USED_UP,
    EVENT_DATA,
    MAX_ATTEMPTS,
    TOO_LATE,
    AlertJoined,
    AlertKey,
    AlertNotice,
    EventData,
    EventKind,
    IncidentClosed,
    JobEnd,
    JobStatus,
    JobTrigger,
    Lease,
    NewJob,
    RunEnded,
    swept_end,
)

NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)
LATER = NOW + timedelta(minutes=1)
ID = UUID("00000000-0000-4000-8000-000000000001")
KEY = AlertKey(fingerprint="0123456789abcdef", starts_at=NOW)
ALERT = AlertFacts(
    name="GatewayHighLatency", service="gateway", symptom="latency", severity="page", starts_at=NOW
)


def test_a_notice_has_one_start_and_ends_after_it() -> None:
    assert AlertNotice(key=KEY, alert=ALERT, ends_at=LATER).ends_at == LATER

    with pytest.raises(ValueError, match="different times"):
        AlertNotice(key=KEY.model_copy(update={"starts_at": LATER}), alert=ALERT)
    with pytest.raises(ValueError, match="before it starts"):
        AlertNotice(key=KEY, alert=ALERT, ends_at=NOW - timedelta(seconds=1))


@pytest.mark.parametrize("fingerprint", ["0123456789ABCDEF", "0123", "0123456789abcdef\n"])
def test_a_fingerprint_is_the_one_of_alertmanager(fingerprint: str) -> None:
    with pytest.raises(ValueError, match="fingerprint"):
        AlertKey(fingerprint=fingerprint, starts_at=NOW)


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"requested_by": "someone"}, "somebody who made it"),
        ({"trigger": JobTrigger.REQUEST}, "somebody who made it"),
        ({"expires_at": NOW}, "must expire after"),
    ],
)
def test_a_new_job_is_consistent(changes: dict[str, Any], problem: str) -> None:
    values: dict[str, Any] = {
        "incident_id": ID,
        "alert": KEY,
        "trigger": JobTrigger.ALERT,
        "not_before": NOW,
        "expires_at": LATER,
    }
    assert NewJob(**values).requested_by is None

    with pytest.raises(ValueError, match=problem):
        NewJob(**values | changes)


@pytest.mark.parametrize("status", JobStatus)
def test_a_job_that_failed_or_was_skipped_says_why(status: JobStatus) -> None:
    allowed = {
        code
        for code in (None, "not_confirmed")
        if not _raises(lambda code=code: JobEnd(status=status, code=code))
    }

    assert allowed == {
        JobStatus.WAITING: set(),
        JobStatus.RUNNING: set(),
        JobStatus.DONE: {None},
        JobStatus.CANCELLED: {None},
        JobStatus.FAILED: {"not_confirmed"},
        JobStatus.SKIPPED: {"not_confirmed"},
    }.get(status)


def _raises(build: Any) -> bool:
    try:
        build()
    except ValueError:
        return True
    return False


@pytest.mark.parametrize(
    ("status", "attempts", "cancelled", "late", "end"),
    [
        (JobStatus.WAITING, 0, False, False, None),
        (JobStatus.WAITING, 0, False, True, JobEnd(status=JobStatus.SKIPPED, code=TOO_LATE)),
        (JobStatus.WAITING, 0, True, True, JobEnd(status=JobStatus.CANCELLED)),
        (JobStatus.RUNNING, 1, False, False, None),
        # Its worker may have asked a model before it was lost.
        (JobStatus.RUNNING, 1, False, True, JobEnd(status=JobStatus.FAILED, code=TOO_LATE)),
        (
            JobStatus.RUNNING,
            MAX_ATTEMPTS,
            False,
            False,
            JobEnd(status=JobStatus.FAILED, code=ATTEMPTS_USED_UP),
        ),
        (JobStatus.RUNNING, 1, True, False, JobEnd(status=JobStatus.CANCELLED)),
    ],
)
def test_skipped_means_that_no_model_was_asked(
    status: JobStatus, attempts: int, cancelled: bool, late: bool, end: JobEnd | None
) -> None:
    assert swept_end(status, attempts, is_cancelled=cancelled, is_too_late=late) == end


def test_every_kind_of_event_has_one_payload() -> None:
    payloads = get_args(get_args(EventData)[0])

    assert [payload.model_fields["kind"].default for payload in payloads] == list(EventKind)


@pytest.mark.parametrize(
    "data",
    [
        AlertJoined(alert=ALERT, after_action=False),
        RunEnded(job_id=ID, end=JobEnd(status=JobStatus.DONE), run_status=RunStatus.DIAGNOSED),
    ],
)
def test_a_payload_reads_back_from_json(data: EventData) -> None:
    assert EVENT_DATA.validate_python(data.model_dump(mode="json")) == data


@pytest.mark.parametrize(
    "stored",
    [{"kind": "incident_closed", "status": "open"}, {"kind": "other"}, {"status": "resolved"}],
)
def test_an_event_that_makes_no_sense_is_refused(stored: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="validation error"):
        EVENT_DATA.validate_python(stored)


def test_a_payload_takes_nothing_extra() -> None:
    with pytest.raises(ValueError, match="Extra inputs"):
        IncidentClosed.model_validate({"status": "resolved", "claim": "text of a model"})


def test_every_answer_to_a_renewal_is_true() -> None:
    """The reason for the warning at `Lease`: `if await queue.renew(...)` would never stop."""
    assert all(Lease)
