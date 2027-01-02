"""The shop as the executor sees it. No other module of this repository's backend may import `shop_control`.

The texts of the library's errors can hold whatever Docker printed, so they are never logged or passed on.
"""

import asyncio
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Final, Self

from shop_control.constants import Service
from shop_control.errors import BusyError, RefusedError, ShopError
from shop_control.locking import exclusive_lock
from shop_control.rollout import image_name
from shop_control.shop import ServiceState, Shop

from copilot.core.logging import get_logger
from copilot.engine.actions import (
    FULL_COMMIT_PATTERN,
    IMAGE_ID_PATTERN,
    Action,
    ActionFailedError,
    ActionImpossibleError,
    ActionType,
    ShopState,
)
from copilot.executor.errors import AlreadyRunningError, ShopBusyError, ShopNotReadyError

INSTANCE_LOCK: Final = "executor.lock"
log = get_logger(__name__)


class DockerShop:
    """A `ShopControl` on the running demo. Docker's commands block, so they run in a thread."""

    def __init__(self, shop: Shop) -> None:
        """Look at and change `shop`."""
        self._shop = shop

    @classmethod
    def connect(cls, root: Path, env_files: Sequence[Path] = ()) -> Self:
        """The shop of this machine; `env_files` are those the stack was started with.

        Raises:
            ShopNotReadyError: `root` is no checkout, or git is missing.
        """
        try:
            return cls(Shop.connect(root, env_files))
        except ShopError as error:
            log.warning("shop_not_ready", error=type(error).__name__)
            raise ShopNotReadyError from None

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Keep the fault injector and everybody else away from the shop.

        Raises:
            ShopBusyError: Somebody else holds the lock.
        """
        try:
            with self._shop.lock():
                yield
        except BusyError:
            raise ShopBusyError from None

    @contextmanager
    def only_one(self) -> Iterator[None]:
        """Be the only executor of this machine.

        Raises:
            AlreadyRunningError: There is another one.
        """
        try:
            with exclusive_lock(self._shop.control.path / INSTANCE_LOCK):
                yield
        except BusyError:
            raise AlreadyRunningError from None

    async def observe(self, action: Action) -> ShopState:
        """See `ShopControl.observe`.

        Raises:
            ActionImpossibleError: As there.
            ShopNotReadyError: Docker or the connection control does not answer.
        """
        try:
            return await asyncio.to_thread(self._observe, action)
        except RefusedError:
            raise ActionImpossibleError from None
        except ShopError as error:
            log.warning("shop_not_ready", error=type(error).__name__)
            raise ShopNotReadyError from None

    async def apply(self, action: Action) -> None:
        """See `ShopControl.apply`. After an `ActionFailedError` only `observe` knows what runs."""
        try:
            await asyncio.to_thread(self._apply, action)
        except RefusedError:
            raise ActionImpossibleError from None
        except ShopError as error:
            log.warning("shop_command_failed", error=type(error).__name__)
            raise ActionFailedError from None

    def _observe(self, action: Action) -> ShopState:
        if action.address is not None:
            return ShopState(is_altered=self._shop.connection_altered(action.address))
        service = _service(action)
        if action.type is ActionType.ROLLBACK_SERVICE:
            self._require_release(service, str(action.to_commit))
        # First, because a setting that cannot be restored is refused here.
        default = self._shop.known_good(service, action.setting) if action.setting else None
        state = self._shop.state(service)
        if state is None:
            raise ActionImpossibleError
        return _shop_state(state, action, default)

    def _require_release(self, service: Service, commit: str) -> None:
        known = self._shop.log.exists() and self._shop.log.has_commit(commit)
        if not known or not self._shop.compose.has_image(image_name(service, commit)):
            raise ActionImpossibleError

    def _apply(self, action: Action) -> None:
        match action.type:
            case ActionType.ROLLBACK_SERVICE:
                self._shop.rollback(_service(action), str(action.to_commit))
            case ActionType.RESTORE_SETTING:
                self._shop.restore_setting(_service(action), str(action.setting))
            case ActionType.RESET_CONNECTION:
                self._shop.reset_connection(str(action.address))
            case ActionType.RESTART_SERVICE:
                self._shop.restart(_service(action))
            case _:
                raise ActionImpossibleError


def _service(action: Action) -> Service:
    try:
        return Service(str(action.service))
    except ValueError:
        raise ActionImpossibleError from None


def _shop_state(state: ServiceState, action: Action, default: str | None) -> ShopState:
    if state.deployed_commit != state.commit:
        log.warning("release_is_not_recorded", service=action.service)
    return ShopState(
        commit=state.commit if re.fullmatch(FULL_COMMIT_PATTERN, state.commit) else None,
        container_started_at=state.started_at,
        image_id=state.image_id if re.fullmatch(IMAGE_ID_PATTERN, state.image_id) else None,
        is_running=state.is_running,
        is_altered=action.setting in state.changed_settings if action.setting else None,
        restored_value=default,
    )
