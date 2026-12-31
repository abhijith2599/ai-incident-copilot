"""From a diagnosis to the options: what the shop is known to have, and the function that maps the two."""

from collections.abc import Sequence
from typing import Protocol

from copilot.engine.actions.action import Address, FullCommit, Option, SettingName
from copilot.engine.agent.contracts import Evidence, RunReport, ToolFailure
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime


class KnownDeploy(FrozenModel):
    """One deploy tag."""

    service: str
    commit: FullCommit
    previous_commit: FullCommit | None  # None for the first one, which nothing can be rolled back to
    deployed_at: UtcDatetime


class KnownSetting(FrozenModel):
    """A setting that may be put back to its default."""

    service: str
    setting: SettingName
    default: str  # what compose uses without an override


class ShopCatalogue(FrozenModel):
    """Everything an action may name. Filled from the deploy repository and constants, never from evidence.

    The worker fills it from the live repository; P6 fills it from a snapshot.
    """

    deploys: tuple[KnownDeploy, ...]  # oldest first, full history
    settings: tuple[KnownSetting, ...]
    addresses: frozenset[Address]  # the five connections that can be reset

    def running(self, service: str) -> FullCommit | None:
        """The commit that should run: the one of the last deploy."""
        return next((item.commit for item in reversed(self.deploys) if item.service == service), None)


class OptionBuilder(Protocol):
    """The signature of `build_options`, written by 2c in this package. The worker calls it, P6 scores it."""

    def __call__(
        self, report: RunReport, results: Sequence[Evidence | ToolFailure], catalogue: ShopCatalogue
    ) -> tuple[Option, ...]:
        """The options for the first hypothesis, the recommended one first and `no_action` last.

        Pure: no I/O, no clock, the same input always gives the same options. `results` are untrusted; they
        may decide which option fits, but every value of an action comes from `catalogue`. There is always
        `no_action`, also for a report without a hypothesis. It never raises for odd evidence.
        """
        ...
