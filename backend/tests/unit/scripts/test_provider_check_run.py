import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest
import respx
from pydantic import SecretStr

from copilot.core.config import Settings
from copilot.engine.llm_gateway.contracts import DayExhausted, Reservation, RetryAt
from copilot.engine.llm_gateway.errors import DeferReason, LlmDeferredError
from copilot.engine.llm_gateway.registry import Limits, ModelQuota, Provider, Registry
from scripts.check_ledger import NO_DATABASE, CheckLedger
from scripts.provider_check import CheckResult, main, run_check
from tests.unit.scripts.test_provider_check import OK_BODY, spec

KNOWN_LIMITS = {"reset_tz": "UTC", "rpm": 10, "rpd": 100, "verified_on": "2026-12-20", "source": "docs"}


class Store:
    """Answers every reservation with one outcome."""

    def __init__(self, outcome: Reservation | RetryAt | DayExhausted | LlmDeferredError) -> None:
        self.outcome = outcome
        self.asked = 0

    async def reserve(self, quota: ModelQuota, tokens: int) -> Reservation | RetryAt | DayExhausted:
        self.asked += 1
        if isinstance(self.outcome, LlmDeferredError):
            raise self.outcome
        return self.outcome

    async def settle(self, reservation_id: UUID, tokens: int) -> None: ...

    async def block(self, quota: ModelQuota, *, wait_s: float | None) -> None: ...


PLACE = Reservation(id=UUID(int=1), tokens=50)


def ledger(registry: Registry, store: Store | None = None) -> CheckLedger:
    return CheckLedger(store or Store(PLACE), registry)


def limited_registry(*names: str) -> Registry:
    limits = Limits.model_validate(KNOWN_LIMITS)
    models = [spec(name).model_copy(update={"limits": limits}) for name in names]
    return Registry(models=models, accounts={Provider.GROQ: "groq-main"})


@respx.mock
async def test_check_continues_after_404_and_429() -> None:
    url = Provider.GROQ.chat_completions_url
    respx.post(url, json__model="missing").respond(404)
    respx.post(url, json__model="busy").respond(429)
    respx.post(url, json__model="fine").respond(200, json=OK_BODY)
    registry = Registry(
        models=[spec("a", model_id="missing"), spec("b", model_id="busy"), spec("c", model_id="fine")]
    )
    settings = Settings(groq_api_key=SecretStr("k"))
    assert [r.status for r in await run_check(registry, settings, ledger(registry))] == [
        "not_entitled",
        "rate_limited",
        "ok",
    ]


@respx.mock
def test_main_works_without_a_database_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("scripts.provider_check.RESULTS_DIR", tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://nobody:x@127.0.0.1:1/none")
    registry = limited_registry("a")
    monkeypatch.setattr("scripts.provider_check.load_registry", lambda _path: registry)
    route = respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    assert main([]) == 0
    assert NO_DATABASE in capsys.readouterr().out
    route.respond(500)
    assert main([]) == 1
    records = sorted(tmp_path.glob("*.json"))
    assert records
    saved = [CheckResult.model_validate(r) for r in json.loads(records[-1].read_text(encoding="utf-8"))]
    assert [(r.name, r.counted) for r in saved] == [("a", False)]


@respx.mock
async def test_a_reserved_check_is_marked_as_counted() -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    registry = Registry(
        models=[*limited_registry("a").models, spec("no-limits")], accounts={Provider.GROQ: "groq-main"}
    )

    results = await run_check(registry, Settings(groq_api_key=SecretStr("k")), ledger(registry))

    assert [(r.status, r.counted) for r in results] == [("ok", True), ("ok", False)]


@pytest.mark.parametrize(
    "outcome",
    [
        RetryAt(at=datetime(2026, 12, 30, 12, 0, tzinfo=UTC), wait_s=9),
        DayExhausted(until=datetime(2026, 12, 31, 0, 0, tzinfo=UTC)),
    ],
)
@respx.mock
async def test_a_check_without_room_is_not_sent(outcome: RetryAt | DayExhausted) -> None:
    route = respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    registry = limited_registry("a")

    results = await run_check(
        registry, Settings(groq_api_key=SecretStr("k")), ledger(registry, Store(outcome))
    )

    assert results[0].status == "limit_reached"
    assert not route.called


@respx.mock
async def test_an_unavailable_store_is_asked_once(capsys: pytest.CaptureFixture[str]) -> None:
    respx.post(Provider.GROQ.chat_completions_url).respond(200, json=OK_BODY)
    registry = limited_registry("a", "b")
    store = Store(LlmDeferredError(DeferReason.QUOTA_STORE_UNAVAILABLE))

    results = await run_check(registry, Settings(groq_api_key=SecretStr("k")), ledger(registry, store))

    assert [(r.status, r.counted) for r in results] == [("ok", False), ("ok", False)]
    assert store.asked == 1
    assert capsys.readouterr().out.count(NO_DATABASE) == 1
