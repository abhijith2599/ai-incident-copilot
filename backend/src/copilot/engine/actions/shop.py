"""How the executor looks at the shop and changes it."""

from typing import Annotated, Final, Protocol

from pydantic import StringConstraints

from copilot.engine.actions.action import Action, FullCommit
from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

IMAGE_ID_PATTERN: Final = r"^sha256:[0-9a-f]{64}$"
ImageId = Annotated[str, StringConstraints(pattern=IMAGE_ID_PATTERN)]


class ShopState(FrozenModel):
    """What really runs. The first four fields are None for an action without a service."""

    commit: FullCommit | None = None  # None also for a container that never came from a deploy
    container_started_at: UtcDatetime | None = None
    image_id: ImageId | None = None
    is_running: bool | None = None
    is_altered: bool | None = None  # the setting is not the default, or the connection is not normal
    restored_value: str | None = None  # the default that a setting would get, by the shop's own files


class ShopControl(Protocol):
    """Implemented by 2d for Docker, on the library `demo/shoplite/shop_control`. Used by the executor only.

    The caller holds the lock that the fault injector uses too, from before `observe` until after `apply`.
    """

    async def observe(self, action: Action) -> ShopState:
        """Look at the service of the action, without changing anything. Also used after `apply`.

        Raises:
            ActionImpossibleError: The shop does not have what the action names, or the image is gone.
        """
        ...

    async def apply(self, action: Action) -> None:
        """Do it, once and without building anything. `no_action` never gets here.

        Raises:
            ActionImpossibleError: As in `observe`; nothing was changed.
            ActionFailedError: It was tried and did not work. A timeout stays a `TimeoutError`: nobody knows
                then, and the outcome is `unknown`.
        """
        ...
