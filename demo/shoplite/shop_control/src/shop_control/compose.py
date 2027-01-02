"""Recreating single ShopLite containers with docker compose, from any checkout of the repository."""

import json
import os
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from shop_control.constants import (
    COMPOSE_FILE,
    COMPOSE_PROJECT,
    DOCKERFILE,
    PROXY_SERVICE,
    REDIS_URL,
    TOKEN_VARIABLE,
    Service,
)
from shop_control.errors import SettingsMismatchError, ShopError, UnknownStateError
from shop_control.interrupts import hold_interrupts
from shop_control.processes import run
from shop_control.runtime_env import KEY, RuntimeEnv, shell_token

COMMAND_TIMEOUT_S = 120
# Below COMMAND_TIMEOUT_S, so compose normally gives up by itself.
WAIT_TIMEOUT_S = 90
# A cold build downloads the base image and every dependency.
BUILD_TIMEOUT_S = 900
IMAGE = "image"
RELEASE = "SHOPLITE_RELEASE_SHA"
DEPLOY_SETTINGS = frozenset({IMAGE, RELEASE, "OTEL_RESOURCE_ATTRIBUTES"})
# Every setting of a service that is ever changed.
MANAGED_SETTINGS = DEPLOY_SETTINGS | {REDIS_URL}
LOAD_SERVICE = "locust"


@dataclass(frozen=True)
class Container:
    """A container as Docker reports it; `settings` is its environment plus its image."""

    settings: dict[str, str]
    is_running: bool
    started_at: datetime
    image_id: str = ""

    @property
    def was_started(self) -> bool:
        """False for one that was only created: Docker then reports the year 1."""
        return self.started_at.year > 1


def _child_env() -> dict[str, str]:
    """Shell variables beat env files in compose, so drop those that would override the settings file."""
    env = {k: v for k, v in os.environ.items() if not KEY.fullmatch(k) and not k.startswith("COMPOSE_")}
    # Compose must get the value our clients send; a blank one would hide the settings file's.
    env.pop(TOKEN_VARIABLE, None)
    token = shell_token()
    return {**env, TOKEN_VARIABLE: token} if token else env


def run_docker(args: Sequence[str], timeout_s: float = COMMAND_TIMEOUT_S) -> str:
    """Run one docker command to completion and return its output."""
    return run(["docker", *args], _child_env(), timeout_s)


def _environment(entry: dict[str, Any]) -> dict[str, str]:
    return {key: value for key, value in (entry.get("environment") or {}).items() if value is not None}


def container_ids(service: str, *options: str) -> list[str]:
    """Return the containers of a compose service, stopped ones included if `options` holds `-a`."""
    labels = {"project": COMPOSE_PROJECT, "service": service, "oneoff": "False"}
    filters = [f"--filter=label=com.docker.compose.{key}={value}" for key, value in labels.items()]
    return run_docker(["ps", "-q", *options, *filters]).split()


def load_container() -> str | None:
    """Return the running Locust container, if there is one."""
    return next(iter(container_ids(LOAD_SERVICE)), None)


class ComposeRunner:
    """Acts on one ShopLite service at a time and leaves every other container alone."""

    def __init__(self, root: Path, runtime_env: RuntimeEnv, env_files: Sequence[Path] = ()) -> None:
        """`env_files` are those the stack was started with; the settings file is applied last."""
        self._root = root
        self._runtime_env = runtime_env
        self._env_files = tuple(env_files)

    def _compose(self, *args: str, defaults: bool = False) -> str:
        """Run compose; with `defaults`, without the settings file."""
        files = [*self._env_files, *([] if defaults else [self._runtime_env.ensure()])]
        options = [option for path in files for option in ("--env-file", str(path))]
        compose_file = str(self._root / COMPOSE_FILE)
        base = ["compose", "-p", COMPOSE_PROJECT, "-f", compose_file, *options, "--profile", "demo"]
        return run_docker([*base, *args])

    def configured(self, service: Service) -> dict[str, str]:
        """Return the environment and image the service would get now."""
        entry = self._rendered(service)
        return {**_environment(entry), IMAGE: entry["image"]}

    def default_setting(self, service: Service, key: str) -> str | None:
        """Return what the service gets for a setting when the settings file says nothing."""
        return _environment(self._rendered(service, defaults=True)).get(key)

    def apply_proxy_token(self) -> None:
        """Replace the Toxiproxy container when it was started with another API token than it gets now.

        This drops its connections and toxics, so it is for a stack without a fault.

        Raises:
            ShopError: it would have to be replaced from a linked worktree, whose files it would then mount.
        """
        ids = container_ids(PROXY_SERVICE, "-a")
        if not ids:
            return
        entries = json.loads(run_docker(["inspect", ids[0]]))[0]["Config"]["Env"]
        running = dict(entry.split("=", 1) for entry in entries if "=" in entry).get(TOKEN_VARIABLE, "")
        if running != _environment(self._rendered(PROXY_SERVICE)).get(TOKEN_VARIABLE, ""):
            # A linked worktree has a `.git` file instead of a folder.
            if (self._root / ".git").is_file():
                raise ShopError(
                    "Toxiproxy has another API token. Replacing it from a linked worktree would tie it to "
                    "files that go away with the worktree; run `setup` from the main checkout"
                )
            with hold_interrupts():
                self._compose("up", "-d", "--no-deps", "--pull", "never", "--wait", PROXY_SERVICE)

    def container(self, service: Service) -> Container | None:
        """Return the service's container; None unless there is exactly one."""
        ids = container_ids(service, "-a")
        if len(ids) != 1:
            return None
        details = json.loads(run_docker(["inspect", ids[0]]))[0]
        env = dict(entry.split("=", 1) for entry in details["Config"]["Env"] if "=" in entry)
        return Container(
            settings={**env, IMAGE: details["Config"]["Image"]},
            is_running=bool(details["State"]["Running"]),
            started_at=datetime.fromisoformat(details["State"]["StartedAt"]),
            image_id=str(details.get("Image", "")),
        )

    def is_outdated(self, service: Service, keys: Collection[str]) -> bool:
        """True when the container is not running with the configured value of every key."""
        container = self.container(service)
        if container is None or not container.is_running:
            return True
        configured = self.configured(service)
        return any(container.settings.get(key) != configured.get(key) for key in keys)

    def recreate(self, service: Service, changing: Collection[str], force: bool = False) -> Container:
        """Replace the container and wait until it is healthy; only `changing` settings may differ.

        Without `force`, compose keeps a container whose settings are already right.

        Raises:
            SettingsMismatchError: the stack was started with other settings, which this would
                silently replace.
            UnknownStateError: it failed from `up` on.
            ShopError: it failed before, and the container is as it was.
        """
        with hold_interrupts():
            self._require_same_settings(service, changing)
            options = ["--wait", "--wait-timeout", str(WAIT_TIMEOUT_S)]
            if force:
                options.append("--force-recreate")
            try:
                self._compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", *options, service)
                container = self.container(service)
            except Exception as exc:
                raise UnknownStateError(str(exc)) from exc
        if container is None:
            raise UnknownStateError(f"{service} has no single container after it was recreated")
        return container

    def has_image(self, image: str) -> bool:
        """True when the image exists locally."""
        return bool(run_docker(["images", "-q", image]).strip())

    def build_image(self, context: Path, service: Service, image: str) -> None:
        """Build one service's image from an exported release."""
        dockerfile = str(self._root / DOCKERFILE)
        options = ["-f", dockerfile, "--build-arg", f"SERVICE={service}", "-t", image]
        run_docker(["build", *options, str(context)], BUILD_TIMEOUT_S)

    def _rendered(self, service: str, defaults: bool = False) -> dict[str, Any]:
        # `Any`: the rendered compose file is untyped JSON.
        text = self._compose("config", "--format", "json", defaults=defaults)
        entry: dict[str, Any] = json.loads(text)["services"][service]
        return entry

    def _require_same_settings(self, service: Service, changing: Collection[str]) -> None:
        current = self.container(service)
        if current is None:
            return
        configured = self.configured(service)
        # Names only: the values include passwords.
        other = sorted(k for k, v in configured.items() if k not in changing and current.settings.get(k) != v)
        if other:
            raise SettingsMismatchError(
                f"{service} runs with other settings than this checkout gives it ({', '.join(other)}); "
                "pass the --env-file the stack was started with, or run `setup`"
            )
