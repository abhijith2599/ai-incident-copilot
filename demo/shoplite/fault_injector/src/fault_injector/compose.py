"""Recreating single ShopLite containers with docker compose, from any checkout of the repository."""

import json
import os
import subprocess
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fault_injector.constants import COMPOSE_FILE, COMPOSE_PROJECT, Service
from fault_injector.errors import InjectorError
from fault_injector.interrupts import hold_interrupts
from fault_injector.runtime_env import KEY, RuntimeEnv

COMMAND_TIMEOUT_S = 120
# Below COMMAND_TIMEOUT_S, so compose gives up by itself and never outlives this process.
WAIT_TIMEOUT_S = 90
STDERR_TAIL = 500
IMAGE = "image"
# A separate process group keeps Ctrl+C in the console away from docker while it changes containers.
if sys.platform == "win32":
    NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP
else:
    NEW_GROUP = 0


@dataclass(frozen=True)
class Container:
    """A container as Docker reports it; `settings` is its environment plus its image."""

    settings: dict[str, str]
    is_running: bool
    started_at: datetime


def _child_env() -> dict[str, str]:
    """Shell variables beat env files in compose, so drop those that would override the injector's."""
    return {k: v for k, v in os.environ.items() if not KEY.fullmatch(k) and not k.startswith("COMPOSE_")}


def run_docker(args: Sequence[str]) -> str:
    """Run one docker command to completion and return its output."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed program, arguments built here, no shell
            ["docker", *args],  # noqa: S607 - docker is wherever the laptop installed it
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=COMMAND_TIMEOUT_S,
            env=_child_env(),
            creationflags=NEW_GROUP,
            start_new_session=sys.platform != "win32",
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise InjectorError(f"docker {args[0]} did not finish: {type(exc).__name__}") from exc
    if result.returncode != 0:
        raise InjectorError(f"docker {args[0]} failed: {result.stderr.strip()[-STDERR_TAIL:]}")
    return result.stdout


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
        labels = {"project": COMPOSE_PROJECT, "service": service, "oneoff": "False"}
        filters = [f"--filter=label=com.docker.compose.{key}={value}" for key, value in labels.items()]
        ids = run_docker(["ps", "-aq", *filters]).split()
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

    def recreate(self, service: Service, changing: Collection[str]) -> Container:
        """Replace the container and wait until it is healthy; only `changing` settings may differ.

        Raises:
            InjectorError: compose failed, or the stack was started with other settings, which this
                would silently replace.
        """
        with hold_interrupts():
            self._require_same_settings(service, changing)
            wait = ("--wait", "--wait-timeout", str(WAIT_TIMEOUT_S))
            self._compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", *wait, service)
            container = self.container(service)
        if container is None:
            raise InjectorError(f"{service} has no single container after it was recreated")
        return container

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
                "pass the --env-file the stack was started with"
            )
