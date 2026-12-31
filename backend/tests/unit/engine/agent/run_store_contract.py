"""Behaviour every run store must have. Each implementation subclasses it and provides `harness`."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from copilot.engine.agent.contracts import (
    Evidence,
    Impact,
    RunReport,
    RunRequest,
    RunStatus,
    RunStop,
    RunStore,
)
from copilot.engine.agent.errors import RunEndedElsewhereError
from copilot.engine.agent.store import StoredRun
from tests.unit.engine.agent.parts import ROUTE, run_request, tool_request

RETRY = datetime(2026, 12, 2, 8, tzinfo=UTC)


@dataclass
class Harness:
    store: RunStore
    stored: Callable[[UUID], Awaitable[StoredRun]]

    async def started(self) -> RunRequest:
        request = run_request()
        await self.store.start(request, ROUTE)
        return request


def evidence(number: int, **changes: Any) -> Evidence:
    values: dict[str, Any] = {
        "evidence_id": f"ev_{number:016x}",
        "request": tool_request("diff", service="web", commit="0123abc"),
        "status": "ok",
        "text": f'{{"n": {number}}}',
    }
    return Evidence(**values | changes)


def report(status: RunStatus = RunStatus.NOT_DIAGNOSED, **changes: Any) -> RunReport:
    values: dict[str, Any] = {
        "status": status,
        "alert": run_request().alert,
        "impact": None,
        "first_failure_at": None,
        "hypotheses": (),
        "not_enough_evidence": None,
        "second_round_problem": None,
        "citations_dropped": 0,
        "evidence": (),
        "ruled_out": (),
        "deploys": (),
        "deploys_not_listed": 0,
        "deploys_asked": None,
        "deploys_covered": None,
        "process_starts": (),
        "not_looked_at": (),
        "unavailable": (),
        "dropped": (),
        "rejected_checks": (),
        "next_check": None,
    }
    return RunReport(**values | changes)


class RunStoreContract:
    async def test_a_new_run_is_running(self, harness: Harness) -> None:
        request = await harness.started()

        stored = await harness.stored(request.run_id)

        assert stored == StoredRun(request=request, models=ROUTE.models)
        assert stored.status is RunStatus.RUNNING

    async def test_a_run_id_is_used_once(self, harness: Harness) -> None:
        request = await harness.started()

        with pytest.raises(ValueError, match="already"):
            await harness.store.start(request, ROUTE)

    async def test_answers_keep_their_order_and_an_id_is_kept_once(self, harness: Harness) -> None:
        run_id = (await harness.started()).run_id
        asked = evidence(
            2,
            request=tool_request("diff", service="web", commit="4567def").model_copy(
                update={"asked_by_model": True}
            ),
            status="unavailable",
        )

        await harness.store.add_evidence(run_id, [evidence(3), asked, evidence(3, text="again")])
        await harness.store.add_evidence(run_id, [evidence(1), evidence(2, text="again")])

        assert (await harness.stored(run_id)).evidence == [evidence(3), asked, evidence(1)]

    async def test_a_report_ends_a_run(self, harness: Harness) -> None:
        run_id = (await harness.started()).run_id

        await harness.store.finish(run_id, RunStatus.NOT_DIAGNOSED, report=report())

        stored = await harness.stored(run_id)
        assert (stored.status, stored.report, stored.stop) == (RunStatus.NOT_DIAGNOSED, report(), None)

    @pytest.mark.parametrize(
        ("status", "stop"),
        [
            (RunStatus.DEFERRED, RunStop(code="day_limit", retry_at=RETRY)),
            (RunStatus.FAILED, RunStop(code="recorder.stale")),
        ],
    )
    async def test_a_stop_ends_a_run(self, harness: Harness, status: RunStatus, stop: RunStop) -> None:
        run_id = (await harness.started()).run_id

        await harness.store.finish(run_id, status, stop=stop)

        stored = await harness.stored(run_id)
        assert (stored.status, stored.report, stored.stop) == (status, None, stop)

    @pytest.mark.parametrize(
        ("status", "parts"),
        [
            (RunStatus.RUNNING, {}),
            (RunStatus.DIAGNOSED, {}),
            (RunStatus.DIAGNOSED, {"report": report()}),
            (RunStatus.NOT_DIAGNOSED, {"report": report(), "stop": RunStop(code="x")}),
            (RunStatus.DEFERRED, {}),
            (RunStatus.DEFERRED, {"stop": RunStop(code="x"), "report": report()}),
            (RunStatus.FAILED, {"stop": RunStop(code="x", retry_at=RETRY)}),
        ],
    )
    async def test_an_end_that_does_not_fit_is_refused(
        self, harness: Harness, status: RunStatus, parts: dict[str, Any]
    ) -> None:
        run_id = (await harness.started()).run_id

        with pytest.raises(ValueError, match="fit"):
            await harness.store.finish(run_id, status, **parts)

        assert (await harness.stored(run_id)).status is RunStatus.RUNNING

    async def test_an_ended_run_takes_nothing_more(self, harness: Harness) -> None:
        run_id = (await harness.started()).run_id
        await harness.store.finish(run_id, RunStatus.FAILED, stop=RunStop(code="x"))

        with pytest.raises(RunEndedElsewhereError):
            await harness.store.add_evidence(run_id, [evidence(1)])
        with pytest.raises(RunEndedElsewhereError):
            await harness.store.finish(run_id, RunStatus.FAILED, stop=RunStop(code="y"))

        stored = await harness.stored(run_id)
        assert (stored.stop, stored.evidence) == (RunStop(code="x"), [])

    @pytest.mark.parametrize("items", [[], [evidence(1)]])
    async def test_an_unknown_run_takes_nothing(self, harness: Harness, items: list[Evidence]) -> None:
        with pytest.raises(RunEndedElsewhereError):
            await harness.store.add_evidence(uuid4(), items)
        with pytest.raises(RunEndedElsewhereError):
            await harness.store.finish(uuid4(), RunStatus.FAILED, stop=RunStop(code="x"))

    @pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
    async def test_text_that_the_database_refuses_is_refused(self, harness: Harness, bad: str) -> None:
        run_id = (await harness.started()).run_id
        impact = Impact(
            metric=bad,
            unit="ms",
            before=1,
            now=2,
            began_at=None,
            is_ongoing=True,
            now_at=RETRY,
            evidence_id="ev_0123456789abcdef",
        )

        with pytest.raises(ValueError, match="cannot be stored"):
            await harness.store.add_evidence(run_id, [evidence(1), evidence(2, text=bad)])
        with pytest.raises(ValueError, match="cannot be stored"):
            await harness.store.finish(run_id, RunStatus.NOT_DIAGNOSED, report=report(impact=impact))

        stored = await harness.stored(run_id)
        assert (stored.status, stored.evidence) == (RunStatus.RUNNING, [])

    @pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
    async def test_a_number_that_the_database_refuses_is_refused(
        self, harness: Harness, number: float
    ) -> None:
        run_id = (await harness.started()).run_id
        impact = Impact(
            metric="error_rate",
            unit="ratio",
            before=number,
            now=2,
            began_at=None,
            is_ongoing=True,
            now_at=RETRY,
            evidence_id="ev_0123456789abcdef",
        )

        with pytest.raises(ValueError, match="cannot be stored"):
            await harness.store.finish(run_id, RunStatus.NOT_DIAGNOSED, report=report(impact=impact))

        assert (await harness.stored(run_id)).status is RunStatus.RUNNING

    async def test_parallel_runs_do_not_mix_and_lose_nothing(self, harness: Harness) -> None:
        first, second = (await harness.started()).run_id, (await harness.started()).run_id
        adds = [
            harness.store.add_evidence(run_id, [evidence(start + number), evidence(start + number + 1)])
            for number in range(0, 20, 2)
            for run_id, start in ((first, 100), (second, 200))
        ]

        await asyncio.gather(*adds)

        for run_id, start in ((first, 100), (second, 200)):
            ids = sorted(item.evidence_id for item in (await harness.stored(run_id)).evidence)
            assert ids == [evidence(start + number).evidence_id for number in range(20)]
