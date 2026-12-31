"""What can be done to the shop, and the offer that a person approves."""

from enum import StrEnum
from typing import Annotated, Final, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from copilot.common.hashing import canonical_sha256
from copilot.engine.agent.contracts import EvidenceId
from copilot.engine.telemetry.health import RouteHealth
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime
from copilot.engine.telemetry.service_names import APP_SERVICES

# The deploy repository uses SHA-1. The tools show 12 characters, which are never enough here.
FULL_COMMIT_PATTERN: Final = r"^[0-9a-f]{40}$"
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
FullCommit = Annotated[str, StringConstraints(pattern=FULL_COMMIT_PATTERN)]
Sha256 = Annotated[str, StringConstraints(pattern=SHA256_PATTERN)]
SettingName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]{0,63}$")]  # as the service calls it
Address = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9.-]{0,62}:[0-9]{1,5}$")]  # "host:port"
# Part of the hash, so that an approval of an older format can never fit to a newer one.
HASH_FORMAT: Final = 1


class ActionType(StrEnum):
    """The fixed list. The names say nothing about how a fault was made."""

    ROLLBACK_SERVICE = "rollback_service"
    RESTORE_SETTING = "restore_setting"
    RESET_CONNECTION = "reset_connection"
    RESTART_SERVICE = "restart_service"
    NO_ACTION = "no_action"


# Which fields each type has besides `type`; every other field must be None.
_FIELDS: Final = {
    ActionType.ROLLBACK_SERVICE: frozenset({"service", "from_commit", "to_commit"}),
    ActionType.RESTORE_SETTING: frozenset({"service", "from_commit", "setting"}),
    ActionType.RESET_CONNECTION: frozenset({"address"}),
    ActionType.RESTART_SERVICE: frozenset({"service", "from_commit"}),
    ActionType.NO_ACTION: frozenset[str](),
}


class Action(FrozenModel):
    """One thing to do, with everything it needs. Built by code only, never from evidence text.

    The form is checked here. Whether the service, commit, setting or address exists is checked by
    `build_options`, and again by the executor against its own lists.
    """

    type: ActionType
    service: str | None = None  # one of the four apps
    from_commit: FullCommit | None = None  # expected to run now
    to_commit: FullCommit | None = None
    setting: SettingName | None = None  # goes back to its default, so there is no value here
    address: Address | None = None

    @model_validator(mode="after")
    def _has_the_fields_of_its_type(self) -> Self:
        given = {
            name for name in type(self).model_fields if name != "type" and getattr(self, name) is not None
        }
        if given != _FIELDS[self.type]:
            raise ValueError(f"{self.type} needs exactly these fields: {sorted(_FIELDS[self.type])}")
        if self.service is not None and self.service not in APP_SERVICES:
            raise ValueError("only the services of the shop itself can be changed")
        if self.to_commit is not None and self.to_commit == self.from_commit:
            raise ValueError("a rollback needs another commit")
        return self


class Release(FrozenModel):
    """A deploy that a rollback also undoes."""

    commit: FullCommit
    deployed_at: UtcDatetime


class Option(FrozenModel):
    """An action that `build_options` offers, before it is stored."""

    action: Action
    recommended: bool = False  # for at most one option of a run
    later_releases: tuple[
        Release, ...
    ] = ()  # newer than the blamed deploy, oldest first; only for a rollback
    restored_value: str | None = Field(default=None, max_length=200)  # the default; only for a setting

    @model_validator(mode="after")
    def _details_fit_the_type(self) -> Self:
        if self.later_releases and self.action.type is not ActionType.ROLLBACK_SERVICE:
            raise ValueError("only a rollback undoes releases")
        if (self.restored_value is not None) != (self.action.type is ActionType.RESTORE_SETTING):
            raise ValueError("a restored setting, and nothing else, has a value")
        return self


class ScanState(StrEnum):
    """What the injection detector said about the evidence of the run."""

    NOT_SCANNED = "not_scanned"  # switched off, not reachable, over its limit, or only a part was looked at
    CLEAN = "clean"  # everything was looked at, and nothing found. No proof: it misses attacks
    FLAGGED = "flagged"


class Scan(FrozenModel):
    """A mark for the person who approves. It never decides anything and never reaches a prompt."""

    state: ScanState = ScanState.NOT_SCANNED
    evidence_ids: tuple[EvidenceId, ...] = ()  # the flagged ones, each once

    @model_validator(mode="after")
    def _names_what_was_flagged(self) -> Self:
        if bool(self.evidence_ids) != (self.state is ScanState.FLAGGED):
            raise ValueError("a flagged scan, and no other, names evidence")
        if len(set(self.evidence_ids)) != len(self.evidence_ids):
            raise ValueError("an evidence id is named twice")
        return self


class ProposalContent(FrozenModel):
    """A stored option without its hash: exactly what the person sees and what the hash covers."""

    id: UUID  # of the action: a decision and an execution have the same
    incident_id: UUID
    run_id: UUID
    action: Action
    recommended: bool
    as_of: UtcDatetime  # the time the data of the run ends
    expires_at: UtcDatetime  # by the clock of the database
    later_releases: tuple[Release, ...] = ()
    restored_value: str | None = None
    health: RouteHealth  # when the proposal was made
    scan: Scan = Scan()


class Proposal(ProposalContent):
    """An offer. The person sends back `sha256`, and the executor acts only on the same one."""

    sha256: Sha256

    @property
    def is_intact(self) -> bool:
        """Whether the hash still belongs to the content. Check it after every read."""
        return self.sha256 == action_sha256(self)


def action_sha256(proposal: ProposalContent) -> str:
    """The hash of every field of `ProposalContent`, so of all that the person was shown."""
    shown = proposal.model_dump(mode="json", include=set(ProposalContent.model_fields))
    return canonical_sha256({"format": HASH_FORMAT, "proposal": shown})


def seal(content: ProposalContent) -> Proposal:
    """The proposal with its hash."""
    return Proposal(**dict(content), sha256=action_sha256(content))
