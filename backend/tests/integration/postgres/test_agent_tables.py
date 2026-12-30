"""The database itself refuses rows of the agent's tables that make no sense."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from copilot.core.db import Base
from copilot.engine.agent.store.models import EvidenceRow, Run
from copilot.engine.llm_gateway.models import QuotaRow
from copilot.engine.recorder.models import LlmCall

pytestmark = pytest.mark.integration

RUN_ID = UUID("00000000-0000-4000-8000-000000000001")
NOW = datetime(2026, 12, 1, 10, tzinfo=UTC)
SHA = "0" * 64
Values = dict[str, Any]

RUN: Values = {
    "id": RUN_ID,
    "status": "running",
    "scope": "live",
    "as_of": NOW,
    "pinned": True,
    "alert": {},
    "models": ["model-a"],
}
STOP: Values = {"stop_code": "day_limit", "retry_at": NOW}
ENDED: Values = {"finished_at": NOW}
EVIDENCE: Values = {
    "run_id": RUN_ID,
    "evidence_id": "ev_0123456789abcdef",
    "position": 1,
    "tool": "diff",
    "arguments": {},
    "asked_by_model": False,
    "status": "ok",
    "answer": "{}",
}
CALL: Values = {
    "run_id": RUN_ID,
    "node": "diagnose",
    "seq": 1,
    "request": {},
    "request_sha256": SHA,
    "response": {},
    "response_sha256": SHA,
    "model_settings": {},
}
QUOTA: Values = {
    "account": "gemini-main",
    "provider": "gemini",
    "model_id": "model-a",
    "kind": "call",
    "reserved_tokens": 100,
}
BLOCK: Values = QUOTA | {"kind": "day_block", "reserved_tokens": None, "blocked_until": NOW}


@pytest.fixture
async def session(migrated_database: str) -> AsyncIterator[AsyncSession]:
    """A session on a database that holds one running run."""
    engine = create_async_engine(migrated_database)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(Run(**RUN))
        await session.commit()
        yield session
    await engine.dispose()


async def test_valid_rows_are_stored(session: AsyncSession) -> None:
    session.add_all(
        [
            Run(**RUN | {"id": uuid4(), "status": "diagnosed", "finished_at": NOW, "report": {}}),
            Run(**RUN | {"id": uuid4(), "status": "deferred", "finished_at": NOW} | STOP),
            Run(**RUN | {"id": uuid4(), "status": "failed", "finished_at": NOW, "stop_code": "llm.x"}),
            EvidenceRow(**EVIDENCE),
            LlmCall(**CALL),
            QuotaRow(id=uuid4(), **QUOTA),
            QuotaRow(id=uuid4(), **QUOTA, settled_tokens=0, settled_at=NOW),
            QuotaRow(id=uuid4(), **BLOCK),
        ]
    )
    await session.commit()


async def test_an_answer_with_nul_and_half_a_character_comes_back_unchanged(session: AsyncSession) -> None:
    answer = {"text": "a\x00b\ud800"}
    session.add(LlmCall(**CALL | {"response": answer}))
    await session.commit()
    session.expunge_all()

    assert (await session.scalars(select(LlmCall.response))).one() == answer


@pytest.mark.parametrize(
    ("table", "valid", "change"),
    [
        (Run, RUN, {"status": "done"}),
        (Run, RUN, {"scope": "snapshot:../etc"}),
        (Run, RUN, {"models": []}),
        (Run, RUN, {"models": {}}),
        (Run, RUN, {"alert": []}),
        (Run, RUN, {"finished_at": NOW}),
        (Run, RUN, {"report": {}}),
        (Run, RUN, {"stop_code": "day_limit"}),
        (Run, RUN, {"retry_at": NOW}),
        (Run, RUN, {"status": "failed", "stop_code": "x"}),
        (Run, RUN, ENDED | {"status": "failed"}),
        (Run, RUN, ENDED | {"status": "failed", "stop_code": "Free text!"}),
        (Run, RUN, ENDED | {"status": "failed", "stop_code": "x", "report": {}}),
        (Run, RUN, ENDED | {"status": "failed", "stop_code": "x", "retry_at": NOW}),
        (Run, RUN, ENDED | {"status": "diagnosed", "report": {}, "stop_code": "x"}),
        (Run, RUN, {"status": "diagnosed", "finished_at": NOW}),
        (Run, RUN, {"status": "diagnosed", "finished_at": NOW, "report": []}),
        (EvidenceRow, EVIDENCE, {"evidence_id": "ev_1"}),
        (EvidenceRow, EVIDENCE, {"position": 0}),
        (EvidenceRow, EVIDENCE, {"tool": "caf\u00e9"}),
        (EvidenceRow, EVIDENCE, {"tool": "a" * 65}),
        (EvidenceRow, EVIDENCE, {"arguments": []}),
        (EvidenceRow, EVIDENCE, {"status": "error"}),
        (LlmCall, CALL, {"node": "Diagnose"}),
        (LlmCall, CALL, {"seq": 0}),
        (LlmCall, CALL, {"request": []}),
        (LlmCall, CALL, {"response": "text"}),
        (LlmCall, CALL, {"request_sha256": "xyz"}),
        (LlmCall, CALL, {"response_sha256": SHA.upper().replace("0", "A")}),
        (LlmCall, CALL, {"model_settings": []}),
        (QuotaRow, QUOTA, {"account": "someone@example.com"}),
        (QuotaRow, QUOTA, {"provider": "paid"}),
        (QuotaRow, QUOTA, {"model_id": ""}),
        (QuotaRow, QUOTA, {"kind": "other"}),
        (QuotaRow, QUOTA, {"reserved_tokens": None}),
        (QuotaRow, QUOTA, {"reserved_tokens": 0}),
        (QuotaRow, QUOTA, {"settled_tokens": 1}),
        (QuotaRow, QUOTA, {"settled_tokens": -1, "settled_at": NOW}),
        (QuotaRow, QUOTA, {"blocked_until": NOW}),
        (QuotaRow, BLOCK, {"blocked_until": None}),
        (QuotaRow, BLOCK, {"reserved_tokens": 1}),
        (QuotaRow, BLOCK, {"settled_tokens": 1, "settled_at": NOW}),
    ],
)
async def test_bad_rows_are_refused(
    session: AsyncSession, table: type[Base], valid: Values, change: Values
) -> None:
    own_id = {"id": uuid4()} if "id" in table.__table__.columns else {}
    session.add(table(**valid | own_id | change))

    with pytest.raises(IntegrityError, match="violates check constraint"):
        await session.commit()


@pytest.mark.parametrize(
    ("table", "first", "second"),
    [
        (EvidenceRow, EVIDENCE, {}),
        (EvidenceRow, EVIDENCE, {"evidence_id": "ev_fedcba9876543210"}),
        (LlmCall, CALL, {}),
        (LlmCall, CALL, {"node": "other"}),
    ],
)
async def test_an_id_and_a_position_are_used_once(
    session: AsyncSession, table: type[Base], first: Values, second: Values
) -> None:
    session.add(table(**first))
    await session.commit()
    session.expunge_all()
    session.add(table(**first | second))

    with pytest.raises(IntegrityError, match="unique constraint"):
        await session.commit()


@pytest.mark.parametrize(("table", "valid"), [(EvidenceRow, EVIDENCE), (LlmCall, CALL)])
async def test_rows_need_their_run(session: AsyncSession, table: type[Base], valid: Values) -> None:
    session.add(table(**valid | {"run_id": uuid4()}))

    with pytest.raises(IntegrityError, match="foreign key"):
        await session.commit()
