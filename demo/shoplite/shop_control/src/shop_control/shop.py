"""What the action executor does with the shop: look at it, and change one thing.

Call everything inside `Shop.lock()`: the settings file and the containers must not move meanwhile.

A change raises RefusedError when nothing was done, and UnknownStateError when it failed after it had begun:
then only `state` says what runs now.
"""

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from shop_control.compose import ComposeRunner
from shop_control.constants import RESTORABLE_SETTINGS, Service
from shop_control.deploy_log import DeployLog, DeployRecord
from shop_control.errors import RefusedError, ShopError, UnknownStateError
from shop_control.paths import deploy_repo_dir
from shop_control.proxy import ProxyClient
from shop_control.rollout import Rollout
from shop_control.workspace import ControlDir


@dataclass(frozen=True)
class ServiceState:
    """A service as it runs now."""

    commit: str
    deployed_commit: str | None
    started_at: datetime
    is_running: bool
    image: str
    image_id: str
    changed_settings: frozenset[str]


@dataclass(frozen=True)
class Shop:
    """The running shop, as far as it may be changed."""

    control: ControlDir
    compose: ComposeRunner
    log: DeployLog
    proxies: ProxyClient
    now: Callable[[], datetime] = lambda: datetime.now(UTC)

    @classmethod
    def connect(cls, root: Path, env_files: Sequence[Path] = ()) -> "Shop":
        """Use the checkout at `root`; `env_files` are those the stack was started with."""
        control = ControlDir.of(root)
        compose = ComposeRunner(root, control.runtime_env, env_files)
        return cls(control, compose, DeployLog(deploy_repo_dir(root)), ProxyClient(control.proxy_token))

    def lock(self) -> AbstractContextManager[None]:
        """Keep everything else from changing the shop; raises BusyError while something does."""
        return self.control.lock()

    def state(self, service: Service) -> ServiceState | None:
        """Return the service as it runs; None unless it has exactly one container."""
        container = self.compose.container(service)
        if container is None:
            return None
        last = self.log.last_deploy(service) if self.log.exists() else None
        changed = frozenset(
            setting
            for setting in RESTORABLE_SETTINGS.get(service, ())
            if container.settings.get(setting) != self.compose.default_setting(service, setting)
        )
        return ServiceState(
            commit=container.settings.get("SHOPLITE_RELEASE_SHA", ""),
            deployed_commit=last.sha if last else None,
            started_at=container.started_at,
            is_running=container.is_running,
            image=container.settings["image"],
            image_id=container.image_id,
            changed_settings=changed,
        )

    def known_good(self, service: Service, setting: str) -> str:
        """Return the value the compose defaults give a setting that may be restored."""
        self._require_restorable(service, setting)
        value = self.compose.default_setting(service, setting)
        if value is None:
            raise RefusedError(f"{setting} of {service} has no default")
        return value

    def rollback(self, service: Service, to_commit: str) -> DeployRecord:
        """Run an earlier release, from the image it has; record the deploy and keep it in the settings."""
        with self._refused_unless_begun(service):
            if not self.log.exists() or not self.log.has_commit(to_commit):
                raise RefusedError(f"that release of {service} is unknown")
            return Rollout(self.log, self.compose, self.control.runtime_env).deploy(service, to_commit)

    def restore_setting(self, service: Service, setting: str) -> datetime:
        """Start the service with the default of one setting; return when the new container started."""
        self._require_restorable(service, setting)
        with self._refused_unless_begun(service):
            self.control.runtime_env.unset(f"SHOPLITE_{service.upper()}_{setting}")
            return self.compose.recreate(service, changing={setting}).started_at

    def restart(self, service: Service) -> datetime:
        """Replace the container by one with the same settings; return when it started."""
        with self._refused_unless_begun(service):
            return self.compose.recreate(service, changing=(), force=True).started_at

    def connection_altered(self, address: str) -> bool:
        """True when the connections to this address are not normal."""
        return self.proxies.is_altered(address)

    def reset_connection(self, address: str) -> None:
        """Make the connections to this address normal again."""
        self.proxies.clear(address)

    def _require_restorable(self, service: Service, setting: str) -> None:
        if setting not in RESTORABLE_SETTINGS.get(service, ()):
            raise RefusedError(f"that setting of {service} cannot be restored")

    @contextmanager
    def _refused_unless_begun(self, service: Service) -> Iterator[None]:
        """The settings file goes back to what it was when a change fails and the old container stays."""
        env = self.control.runtime_env
        before, old = env.values(), None
        try:
            old = self.compose.container(service)
            yield
        except UnknownStateError:
            # Else the next recreate, for whatever reason, would carry the failed change out.
            with suppress(ShopError):
                if old is not None and self.compose.container(service) == old:
                    env.replace(before)
            raise
        except Exception as exc:
            env.replace(before)
            raise RefusedError(str(exc)) from exc
