"""What the renderers make: blocks of units, where a unit is the smallest thing that can be left out."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum

from copilot.engine.agent.compression.answers import View
from copilot.engine.agent.contracts import Connection, Evidence


class Rank(IntEnum):
    """How much a unit is needed. When room is short, the highest number goes first."""

    CORE = 0  # new addresses, active errors, deploys, starts just before the alert, metrics of the alert
    STRONG = 1  # connections that got worse, other process starts, changes of suspicious services
    STEPS = 2  # one request step by step: long, but it shows where the time went
    USEFUL = 3
    QUIET_CHANGE = 4
    UNCHANGED = 5
    ENDED = 6  # over before the alert


@dataclass(frozen=True, slots=True)
class Facts:
    """What a unit is about, taken from the fields of the answer and never from free text."""

    services: frozenset[str] = frozenset()
    connections: frozenset[Connection] = frozenset()
    commits: frozenset[str] = frozenset()

    @classmethod
    def of(cls, *services: str | None, calls: str | None = None, commit: str | None = None) -> "Facts":
        """`calls` is the address that the first of `services` calls."""
        caller = services[0] if services else None
        return cls(
            services=frozenset(service for service in services if service),
            connections=frozenset({Connection(service=caller, address=calls)} if caller and calls else ()),
            commits=frozenset({commit} if commit else ()),
        )

    def __or__(self, other: "Facts") -> "Facts":
        """Both."""
        return Facts(
            self.services | other.services,
            self.connections | other.connections,
            self.commits | other.commits,
        )


@dataclass(frozen=True, slots=True)
class Unit:
    """Lines that stay or go together. `text` is empty when the title of the block says it all."""

    text: str
    rank: Rank
    kind: str  # what it is called when it is left out, together with others of its kind
    facts: Mapping[str, Facts] = field(default_factory=dict)  # by evidence id
    label: str | None = None  # names it on its own when it is left out; for what must never go silently
    is_whole: bool = False  # the only one of its kind in the block, so it is named and not counted


@dataclass(frozen=True, slots=True)
class Block:
    """One answer, or two that are compared. The title is shown with the first unit."""

    title: str
    ids: tuple[str, ...]  # of the answers in it; the first is the one that the units belong to
    about: Facts
    units: tuple[Unit, ...]
    asked_by_model: bool
    uses_before_window: bool = False  # the title relies on the line that says what "before" is


@dataclass(frozen=True, slots=True)
class Answer[V: View]:
    """An answer that could be read."""

    item: Evidence
    view: V

    @property
    def id(self) -> str:
        """Its evidence id."""
        return self.item.evidence_id

    @property
    def asked_window(self) -> tuple[datetime, datetime]:
        """Start and end as they were asked for."""
        arguments = self.item.request.arguments
        return datetime.fromisoformat(arguments["start"]), datetime.fromisoformat(arguments["end"])

    @property
    def service(self) -> str | None:
        """The service that was asked about."""
        service: str | None = self.item.request.arguments.get("service")
        return service
