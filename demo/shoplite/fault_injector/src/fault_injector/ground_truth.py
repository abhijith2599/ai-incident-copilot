"""The answer to an incident. It exists in `evals/ground_truth/` only and is never mounted or exported."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer, ValidationError

from fault_injector.constants import FaultId, Service
from fault_injector.errors import InjectorError
from fault_injector.incident import INCIDENT_ID_PATTERN, format_utc
from fault_injector.paths import record_path

UtcTime = Annotated[AwareDatetime, PlainSerializer(format_utc, return_type=str)]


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


def _dump(truth: GroundTruth) -> str:
    return truth.model_dump_json(indent=2) + "\n"


def write_ground_truth(root: Path, truth: GroundTruth) -> Path:
    """Write a new record; an existing one is never overwritten."""
    path = record_path(root, truth.incident_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8", newline="\n") as file:
            file.write(_dump(truth))
    except FileExistsError as exc:
        raise InjectorError(f"{path} already exists") from exc
    return path


def read_ground_truth(path: Path) -> GroundTruth:
    """Read one record."""
    try:
        return GroundTruth.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValidationError) as exc:
        raise InjectorError(f"{path} is not a readable ground-truth record ({type(exc).__name__})") from exc


def close(path: Path, cleared_at: datetime) -> GroundTruth:
    """Record when the recovery was confirmed; a record that is already closed keeps its time."""
    truth = read_ground_truth(path)
    if truth.cleared_at is not None:
        return truth
    closed = truth.model_copy(update={"cleared_at": cleared_at})
    temporary = path.with_suffix(".tmp")
    temporary.write_text(_dump(closed), encoding="utf-8", newline="\n")
    temporary.replace(path)
    return closed
