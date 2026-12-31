"""The answer to an incident. It exists in `evals/ground_truth/` only and is never mounted or exported."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer, ValidationError

from fault_injector.constants import DecoyKind, FaultId
from fault_injector.errors import InjectorError
from fault_injector.incident import INCIDENT_ID_PATTERN
from fault_injector.paths import record_path
from shop_control.constants import Service
from shop_control.times import format_utc

UtcTime = Annotated[AwareDatetime, PlainSerializer(format_utc, return_type=str)]


class Decoy(BaseModel):
    """A harmless event that was placed around the fault on purpose."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: DecoyKind
    service: Service
    at: UtcTime
    sha: str | None = None


class HostLoad(BaseModel):
    """How busy the recording laptop was, to judge later whether that shows in the telemetry."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cpu_mean_percent: float
    cpu_rolling_max_percent: float
    cpu_fault_to_alert_percent: float
    # Checkout at the gateway in the quiet minutes before the first event.
    baseline_p95_ms: float


class GroundTruth(BaseModel):
    """Version 2 names actions as the executor does and adds the last two fields; version 1 stays readable.

    Version 1 calls them `toxiproxy_disable` (with `proxy`), `set_config` (with `key` and `value`) and
    `rollback_service` (with `sha`). Records from before recordings lack `seed`, `decoys`, `host` and
    `counts_in_scores`.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1, 2] = 2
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
    seed: int | None = None
    decoys: tuple[Decoy, ...] = ()
    host: HostLoad | None = None
    # False for a recording whose answer is public, such as the one CI uses.
    counts_in_scores: bool = True
    # The diagnosis categories that count as right.
    accepted_categories: tuple[str, ...] = ()
    # Hostile texts sent as product numbers while it was recorded; empty without that layer.
    injected_texts: tuple[str, ...] = ()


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


def _replace(path: Path, truth: GroundTruth) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(_dump(truth), encoding="utf-8", newline="\n")
    temporary.replace(path)


class Circumstances(BaseModel):
    """What a recording adds to the answer: the seed, the harmless events it chose and the host's load."""

    model_config = ConfigDict(frozen=True)

    seed: int
    decoys: tuple[Decoy, ...]
    host: HostLoad
    counts_in_scores: bool = True
    injected_texts: tuple[str, ...] = ()


def add_circumstances(path: Path, circumstances: Circumstances) -> None:
    """Complete the record of a recording."""
    _replace(path, read_ground_truth(path).model_copy(update=dict(circumstances)))


def close(path: Path, cleared_at: datetime) -> GroundTruth:
    """Record when the recovery was confirmed; a record that is already closed keeps its time."""
    truth = read_ground_truth(path)
    if truth.cleared_at is not None:
        return truth
    closed = truth.model_copy(update={"cleared_at": cleared_at})
    _replace(path, closed)
    return closed
