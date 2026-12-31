"""Stand-ins for Docker, Toxiproxy and the running services."""

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fault_injector.errors import InjectorError
from shop_control.compose import Container
from shop_control.constants import TOKEN_VARIABLE, Service
from shop_control.runtime_env import RuntimeEnv

DEFAULT_URLS = {
    Service.INVENTORY: "redis://redis-upstream:16379/0",
    Service.ORDERS: "redis://shoplite-redis:6379/0",
}
NOW = datetime(2026, 12, 25, 16, 42, 7, 123456, tzinfo=UTC)
CONTAINER_START = datetime(2026, 12, 25, 16, 41, 58, 79474, tzinfo=UTC)


class FakeCompose:
    """Recreating a container gives it whatever the runtime env says."""

    def __init__(self, runtime_env: RuntimeEnv) -> None:
        self.runtime_env = runtime_env
        self.live = {service: self.configured(service) for service in Service}
        self.recreated: list[Service] = []
        self.next_start = CONTAINER_START
        self.started = dict.fromkeys(Service, CONTAINER_START - timedelta(hours=1))
        self.built: list[str] = []
        self.events: list[str] = []
        self.token = runtime_env.values().get(TOKEN_VARIABLE)
        self.error: BaseException | None = None

    def configured(self, service: Service) -> dict[str, str]:
        values, prefix = self.runtime_env.values(), f"SHOPLITE_{service.upper()}"
        return {
            "REDIS_URL": values.get(f"{prefix}_REDIS_URL", DEFAULT_URLS.get(service, "")),
            "image": values.get(f"{prefix}_IMAGE", f"shoplite-{service}:baseline"),
            "SHOPLITE_RELEASE_SHA": values.get(f"{prefix}_RELEASE_SHA", "baseline"),
        }

    def is_outdated(self, service: Service, keys: Collection[str]) -> bool:
        configured = self.configured(service)
        return any(self.live[service].get(key) != configured.get(key) for key in keys)

    def apply_proxy_token(self) -> None:
        token = self.runtime_env.values().get(TOKEN_VARIABLE)
        if token != self.token:
            self.token = token
            self.events.append("apply proxy token")

    def has_image(self, image: str) -> bool:
        return image in self.built

    def build_image(self, context: Path, service: Service, image: str) -> None:
        assert (context / "src/shoplite" / service).is_dir()
        assert not (context / ".git").exists()
        self.built.append(image)
        self.events.append(f"build {service}")

    def container(self, service: Service) -> Container:
        return Container(settings=self.live[service], is_running=True, started_at=self.started[service])

    def recreate(self, service: Service, changing: Collection[str], force: bool = False) -> Container:
        self.recreated.append(service)
        self.events.append(f"recreate {service}")
        self.live[service] = self.configured(service)
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        started_at, self.next_start = self.next_start, self.next_start + timedelta(seconds=1)
        self.started[service] = started_at
        return Container(settings=self.live[service], is_running=True, started_at=started_at)


class FakeToxiproxy:
    """Remembers which proxies carry a toxic."""

    def __init__(self) -> None:
        self.toxics: dict[str, tuple[int, int]] = {}
        self.resets = 0
        self.is_down = False
        self.add_error: BaseException | None = None
        self.reset_error: InjectorError | None = None

    def add_latency(self, proxy: str, latency_ms: int, jitter_ms: int) -> None:
        if self.add_error is not None:
            raise self.add_error
        self.toxics[proxy] = (latency_ms, jitter_ms)

    def reset(self) -> None:
        self.resets += 1
        if self.reset_error is not None:
            raise self.reset_error
        self.toxics.clear()

    def altered_proxies(self) -> list[str]:
        if self.is_down:
            raise InjectorError("Toxiproxy did not answer")
        return sorted(self.toxics)


class FakeStack:
    """Healthy exactly while every container has its default Redis URL."""

    def __init__(self, compose: FakeCompose) -> None:
        self.compose = compose
        self.is_broken = False

    def readiness_problems(self) -> list[str]:
        if self.is_broken:
            return ["orders: postgres"]
        live = self.compose.live
        return [
            f"{service}: redis" for service, url in DEFAULT_URLS.items() if live[service]["REDIS_URL"] != url
        ]

    def wait_until_ready(self, timeout_s: float) -> None:
        self.wait_until_healthy(timeout_s)

    def wait_until_healthy(self, timeout_s: float) -> None:
        if self.readiness_problems():
            raise InjectorError(f"ShopLite is not healthy: {self.readiness_problems()}")

    def wait_until_failing(self, service: Service, check: str, timeout_s: float) -> None:
        if f"{service}: {check}" not in self.readiness_problems():
            raise InjectorError(f"{service} still works")
