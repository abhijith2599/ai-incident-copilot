"""The answer to an incident. It exists in `evals/ground_truth/` only and is never mounted or exported."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer, ValidationError

from fault_injector.constants import GROUND_TRUTH_DIR, FaultId, Service
from fault_injector.errors import InjectorError
from fault_injector.incident import INCIDENT_ID_PATTERN, format_utc

UtcTime = Annotated[AwareDatetime, PlainSerializer(format_utc, return_type=str)]
FILE_PATTERN = "inc-*.json"


class GroundTruth(BaseModel):
    """Schema version 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    incident_id: Annotated[str, Field(pattern=INCIDENT_ID_PATTERN.pattern)]
    fault_id: FaultId
    variation: int
    root_cause_service: str
    root_cause: str
    symptom_service: Service = Service.GATEWAY
    expected_action: dict[str, str]
    params: dict[str, str | int]
    started_at: UtcTime
    cleared_at: UtcTime | None = None


def _path(root: Path, incident_id: str) -> Path:
    return root / GROUND_TRUTH_DIR / f"{incident_id}.json"


def _dump(truth: GroundTruth) -> str:
    return truth.model_dump_json(indent=2) + "\n"


def write_ground_truth(root: Path, truth: GroundTruth) -> Path:
    """Write a new record; an existing one is never overwritten."""
    path = _path(root, truth.incident_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(_dump(truth))
    except FileExistsError as exc:
        raise InjectorError(f"{path} already exists") from exc
    return path


def discard(root: Path, incident_id: str) -> None:
    """Delete the record of an injection that was rolled back."""
    _path(root, incident_id).unlink(missing_ok=True)


def _read(path: Path) -> GroundTruth:
    try:
        return GroundTruth.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise InjectorError(f"{path} is not a valid ground-truth record; fix or delete it") from exc


def find_open(root: Path) -> list[GroundTruth]:
    """Return every incident that has not been cleared, oldest first."""
    records = [_read(path) for path in sorted((root / GROUND_TRUTH_DIR).glob(FILE_PATTERN))]
    return sorted((r for r in records if r.cleared_at is None), key=lambda r: r.started_at)


def close(root: Path, incident_id: str, cleared_at: datetime) -> None:
    """Record when the recovery was confirmed."""
    path = _path(root, incident_id)
    closed = _read(path).model_copy(update={"cleared_at": cleared_at})
    temporary = path.with_suffix(".tmp")
    temporary.write_text(_dump(closed), encoding="utf-8", newline="\n")
    temporary.replace(path)
