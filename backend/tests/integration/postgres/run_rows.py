"""Reads `runs` and `evidence` back into what the in-memory store keeps."""

from uuid import UUID

from sqlalchemy import select

from copilot.core.db import Database
from copilot.engine.agent.contracts import Evidence, RunReport, RunRequest, RunStatus, RunStop, ToolRequest
from copilot.engine.agent.store import StoredRun
from copilot.engine.agent.store.models import EvidenceRow, Run


def _evidence(row: EvidenceRow) -> Evidence:
    request = ToolRequest.model_validate(
        {"tool": row.tool, "arguments": row.arguments, "asked_by_model": row.asked_by_model}
    )
    return Evidence.model_validate(
        {"evidence_id": row.evidence_id, "request": request, "status": row.status, "text": row.answer}
    )


async def read_run(database: Database, run_id: UUID) -> StoredRun:
    async with database.sessions() as session:
        run = (await session.scalars(select(Run).where(Run.id == run_id))).one()
        ordered = select(EvidenceRow).where(EvidenceRow.run_id == run_id).order_by(EvidenceRow.position)
        rows = (await session.scalars(ordered)).all()
    request = RunRequest.model_validate(
        {"run_id": run.id, "alert": run.alert, "scope": run.scope, "as_of": run.as_of, "pinned": run.pinned}
    )
    assert (run.finished_at is None) == (run.status == RunStatus.RUNNING)
    return StoredRun(
        request=request,
        models=tuple(run.models),
        status=RunStatus(run.status),
        report=None if run.report is None else RunReport.model_validate(run.report),
        stop=None if run.stop_code is None else RunStop(code=run.stop_code, retry_at=run.retry_at),
        evidence=[_evidence(row) for row in rows],
    )
