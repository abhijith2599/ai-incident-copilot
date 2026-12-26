"""Recreating single ShopLite containers with docker compose, from any checkout of the repository."""

import json
import os
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fault_injector.constants import COMPOSE_FILE, COMPOSE_PROJECT, DOCKERFILE, REDIS_URL, Service
from fault_injector.errors import InjectorError
from fault_injector.interrupts import hold_interrupts
from fault_injector.processes import run
from fault_injector.runtime_env import KEY, RuntimeEnv

COMMAND_TIMEOUT_S = 120
# Below COMMAND_TIMEOUT_S, so compose normally gives up by itself.
WAIT_TIMEOUT_S = 90
# A cold build downloads the base image and every dependency.
BUILD_TIMEOUT_S = 900
IMAGE = "image"
DEPLOY_SETTINGS = frozenset({IMAGE, "SHOPLITE_RELEASE_SHA", "OTEL_RESOURCE_ATTRIBUTES"})
# Everything the injector ever changes.
MANAGED_SETTINGS = DEPLOY_SETTINGS | {REDIS_URL}
LOAD_SERVICE = "locust"


@dataclass(frozen=True)
class Container:
    """A container as Docker reports it; `settings` is its environment plus its image."""

    settings: dict[str, str]
    is_running: bool
    started_at: datetime


def _child_env() -> dict[str, str]:
    """Shell variables beat env files in compose, so drop those that would override the injector's."""
    return {k: v for k, v in os.environ.items() if not KEY.fullmatch(k) and not k.startswith("COMPOSE_")}


def run_docker(args: Sequence[str], timeout_s: float = COMMAND_TIMEOUT_S) -> str:
    """Run one docker command to completion and return its output."""
    return run(["docker", *args], _child_env(), timeout_s)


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
        """`env_files` are those the stack was started with; the injector's own file is applied last."""
        self._root = root
        self._runtime_env = runtime_env
        self._env_files = tuple(env_files)

    def _compose(self, *args: str) -> str:
        files = [*self._env_files, self._runtime_env.ensure()]
        options = [option for path in files for option in ("--env-file", str(path))]
        compose_file = str(self._root / COMPOSE_FILE)
        base = ["compose", "-p", COMPOSE_PROJECT, "-f", compose_file, *options, "--profile", "demo"]
        return run_docker([*base, *args])

    def configured(self, service: Service) -> dict[str, str]:
        """Return the environment and image the service would get now."""
        document: dict[str, Any] = json.loads(self._compose("config", "--format", "json"))
        entry = document["services"][service]  # `Any`: the rendered compose file is untyped JSON
        settings = {key: value for key, value in entry["environment"].items() if value is not None}
        return {**settings, IMAGE: entry["image"]}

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
            InjectorError: compose failed, or the stack was started with other settings, which this
                would silently replace.
        """
        with hold_interrupts():
            self._require_same_settings(service, changing)
            options = ["--wait", "--wait-timeout", str(WAIT_TIMEOUT_S)]
            if force:
                options.append("--force-recreate")
            self._compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", *options, service)
            container = self.container(service)
        if container is None:
            raise InjectorError(f"{service} has no single container after it was recreated")
        return container

    def has_image(self, image: str) -> bool:
        """True when the image exists locally."""
        return bool(run_docker(["images", "-q", image]).strip())

    def build_image(self, context: Path, service: Service, image: str) -> None:
        """Build one service's image from an exported release."""
        dockerfile = str(self._root / DOCKERFILE)
        options = ["-f", dockerfile, "--build-arg", f"SERVICE={service}", "-t", image]
        run_docker(["build", *options, str(context)], BUILD_TIMEOUT_S)

    def _require_same_settings(self, service: Service, changing: Collection[str]) -> None:
        current = self.container(service)
        if current is None:
            return
        configured = self.configured(service)
        # Names only: the values include passwords.
        other = sorted(k for k, v in configured.items() if k not in changing and current.settings.get(k) != v)
        if other:
            raise InjectorError(
                f"{service} runs with other settings than this checkout gives it ({', '.join(other)}); "
                "pass the --env-file the stack was started with, or run `setup`"
            )
