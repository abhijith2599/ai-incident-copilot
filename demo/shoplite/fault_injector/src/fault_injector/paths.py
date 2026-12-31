"""The injector's own places: its private state and the ground truth."""

from pathlib import Path

from fault_injector.constants import GROUND_TRUTH_DIR, STATE_DIR
from shop_control.paths import main_checkout


def state_dir(root: Path) -> Path:
    """Return the shared folder with the open incidents, the breaking commits and the recordings."""
    return main_checkout(root) / STATE_DIR


def record_path(root: Path, incident_id: str) -> Path:
    """Return where the ground truth of an incident belongs."""
    return root / GROUND_TRUTH_DIR / f"{incident_id}.json"
