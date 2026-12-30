"""The one input of the agent that no tool returns: the alert of a recorded incident."""

import asyncio
from uuid import uuid4

from pydantic import ValidationError

from copilot.commands.messages import CommandMessages, SetupError
from copilot.core.config import Settings
from copilot.core.errors import AppError
from copilot.engine.agent.contracts import AlertFacts, RunRequest
from copilot.engine.mcp_server.contracts import SNAPSHOT_PREFIX
from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider


async def request_for(settings: Settings, incident_id: str, *, pinned: bool) -> RunRequest:
    """A new run about the alert of a snapshot. Everything else in there is reached only through the tools.

    Raises:
        SetupError: The snapshot is missing, damaged or has no usable alert.
    """
    folder = settings.snapshot_dir / incident_id
    if not folder.is_dir():
        raise SetupError(
            CommandMessages.NO_SNAPSHOT.format(incident=incident_id, folder=settings.snapshot_dir)
        )
    try:
        provider = await asyncio.to_thread(SnapshotProvider.open, folder, settings.duckdb_memory_limit)
    except AppError as error:
        reason = error.message.text
        raise SetupError(CommandMessages.BAD_SNAPSHOT.format(incident=incident_id, reason=reason)) from None
    return RunRequest(
        run_id=uuid4(),
        alert=await _alert(provider),
        scope=f"{SNAPSHOT_PREFIX}{incident_id}",
        as_of=provider.manifest.window.end,
        pinned=pinned,
    )


async def _alert(provider: SnapshotProvider) -> AlertFacts:
    """The alert that began the incident; with several at once, the first by time and name."""
    manifest = provider.manifest
    found = await provider.alerts(TimeWindow.around(manifest.started_at, minutes=1))
    for alert in sorted(found.items, key=lambda item: (item.starts_at, item.name, item.fingerprint)):
        try:
            return AlertFacts.of(alert)
        except ValidationError:
            continue
    raise SetupError(CommandMessages.NO_ALERT.format(incident=manifest.incident_id))
