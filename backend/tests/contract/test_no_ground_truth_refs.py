"""Agent code must not know where the answers are."""

from copilot.core.config import BACKEND_ROOT

SOURCE_ROOT = BACKEND_ROOT / "src" / "copilot"
# These name the path or marker only to block it.
GUARDS = frozenset({"core/config.py", "engine/telemetry/snapshot/leakage.py"})


def test_copilot_source_never_mentions_ground_truth() -> None:
    offenders = [
        name
        for path in SOURCE_ROOT.rglob("*.py")
        if (name := path.relative_to(SOURCE_ROOT).as_posix()) not in GUARDS
        and "ground_truth" in path.read_text(encoding="utf-8").casefold()
    ]
    assert offenders == []
