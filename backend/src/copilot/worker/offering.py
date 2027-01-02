"""Works out what a person can choose from after a run, and marks suspicious evidence."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from copilot.core.config import Settings
from copilot.core.db import Database
from copilot.engine.actions import build_options
from copilot.engine.actions.catalogue import live_catalogue
from copilot.engine.agent.contracts import RunReport
from copilot.engine.guardrails.detector import MODEL, InjectionDetector
from copilot.engine.llm_gateway.quota import PostgresQuotaStore
from copilot.engine.llm_gateway.registry import load_registry
from copilot.engine.llm_gateway.sender import HttpSender
from copilot.worker.parts import MakeOffer, Offer, Results


def offer_maker(deploy_repo: Path, detector: InjectionDetector) -> MakeOffer:
    """A `MakeOffer` for the shop whose deploys are in `deploy_repo`."""

    async def make_offer(run_id: UUID, report: RunReport, results: Results) -> Offer:
        # The options first: when they cannot be worked out, none of the detector's 100 calls a day is spent.
        options = build_options(report, results, await live_catalogue(deploy_repo))
        return Offer(options, await detector.scan(run_id, results))

    return make_offer


@asynccontextmanager
async def open_offers(settings: Settings, database: Database) -> AsyncIterator[MakeOffer]:
    """The real one. Without a key for the detector, or with live calls switched off, nothing is scanned."""
    registry = load_registry(settings.models_file)
    provider = registry.model(MODEL).provider
    key = settings.api_key(provider.key_env) if settings.allow_live_llm else None
    sender = HttpSender({} if key is None else {provider: key})
    try:
        detector = InjectionDetector(registry, sender, PostgresQuotaStore(database.sessions))
        yield offer_maker(settings.deploy_repo, detector)
    finally:
        await sender.close()
