"""What a trace is made of, read from the stored run, so that tracing can never slow down or break a run."""

from collections import Counter
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import Integer, select
from sqlalchemy.ext.asyncio import AsyncSession

from copilot.engine.agent.contracts import RunStatus
from copilot.engine.agent.store.models import EvidenceRow, Run
from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.recorder.models import LlmCall
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime


class ModelCall(FrozenModel):
    """One answered call of a model."""

    seq: int
    node: str
    model: str  # our alias, not what the provider says
    input_tokens: int
    output_tokens: int
    started_at: UtcDatetime
    ended_at: UtcDatetime


class RunTrace(FrozenModel):
    """Everything that may be sent about a run. A new field here is a decision about privacy."""

    run_id: UUID
    incident_id: UUID
    status: RunStatus
    stop_code: str | None
    started_at: UtcDatetime
    ended_at: UtcDatetime
    tools: dict[ToolName, int]  # answers per tool
    calls: tuple[ModelCall, ...]


async def read_trace(session: AsyncSession, run_id: UUID, incident_id: UUID) -> RunTrace | None:
    """The trace of a run that has ended; None for one that was never stored or still goes on."""
    columns = (Run.status, Run.stop_code, Run.created_at, Run.finished_at)
    run = (await session.execute(select(*columns).where(Run.id == run_id))).one_or_none()
    if run is None or run.finished_at is None:
        return None
    used = Counter(
        (await session.scalars(select(EvidenceRow.tool).where(EvidenceRow.run_id == run_id))).all()
    )
    return RunTrace(
        run_id=run_id,
        incident_id=incident_id,
        status=RunStatus(run.status),
        stop_code=run.stop_code,
        started_at=run.created_at,
        ended_at=run.finished_at,
        tools={tool: used[tool] for tool in ToolName if used[tool]},
        calls=await _calls(session, run_id),
    )


async def _calls(session: AsyncSession, run_id: UUID) -> tuple[ModelCall, ...]:
    answer = LlmCall.response
    numbers = ("input_tokens", "output_tokens", "latency_ms")
    asked = select(
        LlmCall.seq,
        LlmCall.node,
        LlmCall.created_at,
        answer["model"].astext.label("model"),
        *(answer[name].astext.cast(Integer).label(name) for name in numbers),
    )
    rows = await session.execute(asked.where(LlmCall.run_id == run_id).order_by(LlmCall.seq))
    return tuple(
        ModelCall(
            seq=row.seq,
            node=row.node,
            model=row.model,
            input_tokens=row.input_tokens,
            output_tokens=row.output_tokens,
            started_at=_before(row.created_at, row.latency_ms),
            ended_at=row.created_at,
        )
        for row in rows
    )


def _before(stored_at: datetime, latency_ms: int) -> datetime:
    """A call is stored at once after its answer."""
    return stored_at - timedelta(milliseconds=latency_ms)
