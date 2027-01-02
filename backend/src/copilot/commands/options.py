"""`copilot options`: the actions that a recorded run leads to. Offline, like a replay.

The deploys come from the snapshot, which knows nothing about a service that was not deployed within it. Such
a service gets no option that would change it, unlike in the live shop.
"""

from datetime import timedelta
from pathlib import Path
from typing import Final

from copilot.commands.replay import replay_recording
from copilot.commands.terminal import line
from copilot.core.config import Settings
from copilot.engine.actions import Action, Option, build_options
from copilot.engine.actions.catalogue import catalogue_of
from copilot.engine.recorder import read_recording
from copilot.engine.telemetry.models import TimeWindow
from copilot.engine.telemetry.snapshot.provider import SnapshotProvider

_AROUND_ALERT: Final = timedelta(hours=1)  # each way: the longest window that a snapshot can be asked for
_DETAIL: Final = 3


async def options_of_recording(settings: Settings, path: Path) -> tuple[Option, ...]:
    """Replay the run in `path` and derive its options. `settings` should be `offline_settings()`.

    Raises like `replay_file`. A replay that differs still has options: those of the report as it is now.
    """
    recording = read_recording(path)
    done = await replay_recording(settings, recording)
    incident = str(recording.run["scope"]).partition(":")[2]
    began = done.report.alert.starts_at
    window = TimeWindow(start=began - _AROUND_ALERT, end=began + _AROUND_ALERT)
    deploys = await SnapshotProvider.open(settings.snapshot_dir / incident).deploys(window)
    return build_options(done.report, done.evidence, catalogue_of(deploys.items))


def options_text(options: tuple[Option, ...]) -> str:
    """One line per option, the recommended one first and marked."""
    lines = [line("Options (* recommended); a person decides, nothing is done")]
    for option in options:
        mark = "*" if option.recommended else "-"
        lines.append(line(f"{mark} {_words(option.action)}{_details(option)}", hang=_DETAIL))
    return "\n".join(lines)


def _words(action: Action) -> str:
    values = action.model_dump(exclude={"type"}, exclude_none=True)
    return " ".join([action.type.value, *(f"{name}={value}" for name, value in values.items())])


def _details(option: Option) -> str:
    if option.restored_value is not None:
        return f" (back to {option.restored_value})"
    if option.later_releases:
        return f" (also undoes {len(option.later_releases)} later releases)"
    return ""
