"""A Docker that renders the compose file from the env files it is given, and keeps containers."""

import json
from collections.abc import Sequence
from pathlib import Path

from shop_control.constants import Service
from shop_control.errors import ShopError

DEFAULT_REDIS = "redis://shoplite-redis:6379/0"
STARTED = "2026-12-25T17:00:54.079474188Z"


class FakeDocker:
    def __init__(self) -> None:
        self.images: set[str] = set()
        self.is_running = True
        self.failing = ""
        self.fails_after_up = False
        self.is_unhealthy = False  # `up` replaces the container and fails then
        self.started: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.live = {str(service): self._render(service, {}) for service in Service}
        self.live["toxiproxy"] = {"environment": {"TOXIPROXY_AUTH_TOKEN": ""}, "image": "toxiproxy"}

    def ups(self) -> list[list[str]]:
        return [call for call in self.calls if "up" in call]

    def __call__(self, args: Sequence[str], timeout_s: float = 0) -> str:
        self.calls.append(list(args))
        step = args[0] if args[0] != "compose" else ("config" if "config" in args else "up")
        if step == self.failing and bool(self.ups()[: -1 if step == "up" else None]) == self.fails_after_up:
            raise ShopError(f"docker {step} failed")
        if args[0] == "images":
            return "0123\n" if args[-1] in self.images else ""
        if args[0] == "ps":
            (service,) = [word for word in args if ".service=" in word]
            return service.rpartition("=")[2] + "\n"
        if args[0] == "inspect":
            return self._inspect(args[1])
        values: dict[str, str] = {}
        for index, word in enumerate(args):
            if word == "--env-file":
                lines = Path(args[index + 1]).read_text(encoding="utf-8").splitlines()
                values.update((key, value) for key, _, value in (line.partition("=") for line in lines))
        if "config" in args:
            services = {name: self._render(name, values) for name in self.live}
            return json.dumps({"services": services})
        if "up" in args:
            self.live[args[-1]] = self._render(args[-1], values)
            self.started[args[-1]] = f"2026-12-25T18:00:{len(self.ups()):02}Z"
            if self.is_unhealthy:
                raise ShopError("the container is not healthy")
        return ""

    def _render(self, name: str, values: dict[str, str]) -> dict[str, object]:
        if name == "toxiproxy":
            token = values.get("TOXIPROXY_AUTH_TOKEN", "")
            return {"environment": {"TOXIPROXY_AUTH_TOKEN": token}, "image": "toxiproxy"}
        prefix = f"SHOPLITE_{name.upper()}"
        environment = {
            "REDIS_URL": values.get(f"{prefix}_REDIS_URL", DEFAULT_REDIS),
            "SHOPLITE_RELEASE_SHA": values.get(f"{prefix}_RELEASE_SHA", "baseline"),
        }
        return {"environment": environment, "image": values.get(f"{prefix}_IMAGE", f"{name}:baseline")}

    def _inspect(self, name: str) -> str:
        entry = self.live[name]
        environment = entry["environment"]
        assert isinstance(environment, dict)
        config = {"Env": [f"{k}={v}" for k, v in environment.items()], "Image": entry["image"]}
        state = {"Running": self.is_running, "StartedAt": self.started.get(name, STARTED)}
        return json.dumps([{"State": state, "Config": config, "Image": f"sha256:{name}"}])
