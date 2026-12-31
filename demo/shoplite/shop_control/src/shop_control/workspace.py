"""The folder through which everything that changes the shop takes turns: the lock and the settings file."""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from shop_control.constants import (
    CONTROL_DIR,
    LEGACY_CONTROL_DIR,
    LOCK_NAME,
    REDIS_URL,
    RUNTIME_ENV_NAME,
    TOKEN_VARIABLE,
)
from shop_control.locking import exclusive_lock
from shop_control.paths import main_checkout
from shop_control.runtime_env import RuntimeEnv, shell_token

TOKEN_BYTES = 32


@dataclass(frozen=True)
class ControlDir:
    """The control folder of this machine, and the folder that held its files before."""

    path: Path
    legacy: Path

    @classmethod
    def of(cls, root: Path) -> "ControlDir":
        """Return the folder shared by every checkout of the repository at `root`."""
        main = main_checkout(root)
        return cls(main / CONTROL_DIR, main / LEGACY_CONTROL_DIR)

    @property
    def lock_file(self) -> Path:
        """The file that allows one run at a time."""
        return self.path / LOCK_NAME

    @property
    def runtime_env(self) -> RuntimeEnv:
        """The settings that differ from the compose defaults."""
        return RuntimeEnv(self.path / RUNTIME_ENV_NAME)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Hold the machine's lock and bring over the settings an older checkout left behind.

        The lock of an older checkout is taken too, so that the two still take turns.

        Raises:
            BusyError: another run holds it.
        """
        with exclusive_lock(self.lock_file), exclusive_lock(self.legacy / LOCK_NAME):
            self._take_over()
            yield

    def proxy_token(self) -> str | None:
        """Return the token of the Toxiproxy API: the environment's, else the one of the settings file."""
        stored = self.runtime_env.values().get(TOKEN_VARIABLE)
        return shell_token() or stored

    def ensure_proxy_token(self) -> None:
        """Create a token for this machine, unless there is one already."""
        if not self.proxy_token():
            self.runtime_env.set(TOKEN_VARIABLE, secrets.token_hex(TOKEN_BYTES))

    def _take_over(self) -> None:
        old = RuntimeEnv(self.legacy / RUNTIME_ENV_NAME)
        if not old.path.exists():
            return
        new = self.runtime_env
        if not new.path.exists():
            old.path.replace(new.path)
            return
        # Both exist when an older checkout wrote again, and the later writer is right where they disagree.
        # A Redis URL it lacks stays unset: the default works, a revived override could bring a fault back.
        first, last = sorted((old, new), key=lambda env: env.path.stat().st_mtime_ns)
        kept = {k: v for k, v in first.values().items() if not k.endswith(f"_{REDIS_URL}")}
        new.replace({**kept, **last.values()})
        old.path.unlink()
