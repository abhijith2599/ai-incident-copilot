"""Incidents: the alerts that opened them, the jobs that run the agent and the events that tell the story.

Who calls what (the part about actions is in `copilot.engine.actions`):

| Contract | Written by | Called by | Login |
|---|---|---|---|
| `AlertNotice` | webhook 2a, from the body | 2a: open or join an incident | `copilot_api` |
| `JobQueue.enqueue` | 2a | webhook, `POST /incidents/{id}/runs` | `copilot_api` |
| `JobQueue.sweep`, `claim`, `renew`, `finish` | 2a | worker 2a | `copilot_worker` |
| `run_jobs.cancel_requested_at` | 2b | `POST /runs/{id}/cancel`; worker 2a reads it | `copilot_api` |
| `EventLog.append` | 2b | api 2a and 2b, worker 2a, executor 2d; see each payload | all three |
| `EventLog.after` | 2b | server-sent events 2b, and through them the web app P8a | `copilot_api` |
| `Incident`, `Event` | here | answers of the api 2b, P8a | none |
| closing an incident | 2a | worker, by `Health` or when an alert is not confirmed | `copilot_worker` |

A change and its event are stored in one transaction, which the use case opens with `core.db.transaction`; the
stores get its session and never commit. Rows are locked in one order, or two processes could wait for each
other for ever: first the job, then the incident (`append` does it), then nothing else. So `JobQueue` comes
before `EventLog.append` in every transaction, `enqueue` included. Take the lock of the incident with an
UPDATE or `FOR NO KEY UPDATE`; `FOR UPDATE` would also stop inserts that refer to it.

The tables are in `incidents.models`. Import everything else from here.
"""

from copilot.engine.incidents.errors import IncidentNotFoundError, LeaseLostError
from copilot.engine.incidents.events import (
    EVENT_CHANNEL,
    EVENT_DATA,
    ActionDecided,
    ActionEnded,
    ActionsProposed,
    ActionStarted,
    AlertEnded,
    AlertJoined,
    CancelRequested,
    Event,
    EventData,
    EventKind,
    EventLog,
    IncidentClosed,
    IncidentOpened,
    Recovery,
    RecoveryChecked,
    RunEnded,
    RunQueued,
    RunStarted,
)
from copilot.engine.incidents.incident import AlertKey, AlertNotice, Incident, IncidentStatus
from copilot.engine.incidents.jobs import (
    ACTIVE,
    ATTEMPTS_USED_UP,
    MAX_ATTEMPTS,
    TOO_LATE,
    EndedJob,
    Job,
    JobEnd,
    JobQueue,
    JobStatus,
    JobTrigger,
    Lease,
    NewJob,
    swept_end,
)

__all__ = [
    "ACTIVE",
    "ATTEMPTS_USED_UP",
    "EVENT_CHANNEL",
    "EVENT_DATA",
    "MAX_ATTEMPTS",
    "TOO_LATE",
    "ActionDecided",
    "ActionEnded",
    "ActionStarted",
    "ActionsProposed",
    "AlertEnded",
    "AlertJoined",
    "AlertKey",
    "AlertNotice",
    "CancelRequested",
    "EndedJob",
    "Event",
    "EventData",
    "EventKind",
    "EventLog",
    "Incident",
    "IncidentClosed",
    "IncidentNotFoundError",
    "IncidentOpened",
    "IncidentStatus",
    "Job",
    "JobEnd",
    "JobQueue",
    "JobStatus",
    "JobTrigger",
    "Lease",
    "LeaseLostError",
    "NewJob",
    "Recovery",
    "RecoveryChecked",
    "RunEnded",
    "RunQueued",
    "RunStarted",
    "swept_end",
]
