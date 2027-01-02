"""The trace of a live run: read from the stored run, and without a word of what the run saw or said."""

import json
from typing import cast
from uuid import uuid4

import pytest

from copilot.core.db import transaction
from copilot.engine.agent.contracts import RunStatus, RunStop
from copilot.engine.agent.store import PostgresRunStore
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.recorder import PostgresRecordingStore
from copilot.engine.tracing import LangfuseSink, RunTrace, read_trace
from copilot.engine.tracing.langfuse import payload
from tests.integration.postgres.worker_parts import Shop
from tests.integration.postgres.workflow_parts import Workflow
from tests.unit.engine.agent.compression.samples import errors, group
from tests.unit.engine.recorder.store_contract import Harness, recorded

pytestmark = pytest.mark.integration


class Sink:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[RunTrace] = []
        self.error = error

    async def send(self, trace: RunTrace) -> bool:
        self.sent.append(trace)
        if self.error:
            raise self.error
        return True


async def test_a_finished_run_is_traced_after_its_end(shop: Shop, workflow: Workflow) -> None:
    sink = Sink()
    shop.changes["traces"] = cast(LangfuseSink, sink)
    await shop.firing_job()

    await shop.work()

    (trace,), (run,), (job,) = sink.sent, await workflow.runs(), await workflow.jobs()
    assert (trace.run_id, trace.incident_id) == (run.id, job.incident_id)
    assert (trace.status, trace.started_at, trace.ended_at) == (run.status, run.created_at, run.finished_at)


async def test_a_trace_that_fails_changes_nothing(shop: Shop, workflow: Workflow) -> None:
    shop.changes["traces"] = cast(LangfuseSink, Sink(RuntimeError("odd")))
    await shop.firing_job()

    await shop.work()

    assert (await workflow.ends(), len(await shop.proposals())) == ([("done", None)], 2)


async def test_what_a_run_saw_and_said_stays_here(shop: Shop) -> None:
    sessions = shop.database.sessions
    kept = Harness(PostgresRecordingStore(sessions), PostgresRunStore(sessions))
    run_id = await kept.new_run()
    await kept.runs.add_evidence(run_id, [errors("web", group("MARKER of a log", exception="MARKER"))])
    call = recorded(run_id, text="MARKER of an answer")
    await kept.recordings.save(call)
    async with transaction(sessions) as session:
        assert await read_trace(session, run_id, uuid4()) is None  # it goes on
    await kept.runs.finish(run_id, RunStatus.DEFERRED, stop=RunStop(code="day_limit"))

    async with transaction(sessions) as session:
        trace = await read_trace(session, run_id, uuid4())

    assert trace is not None
    assert trace.tools == {ToolName.ERROR_SIGNATURES: 1}
    (traced,) = trace.calls
    assert (traced.model, traced.input_tokens) == (call.response.model, call.response.input_tokens)
    sent = json.dumps(payload(trace))
    assert "MARKER" not in sent
    assert call.response.served_model not in sent or call.response.served_model == call.response.model
