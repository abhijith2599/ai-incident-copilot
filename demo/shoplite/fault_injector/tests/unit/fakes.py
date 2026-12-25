"""Stand-ins for Docker, Toxiproxy and the running services."""

from collections.abc import Collection
from datetime import UTC, datetime

from fault_injector.compose import Container
from fault_injector.constants import Service
from fault_injector.errors import InjectorError
from fault_injector.runtime_env import RuntimeEnv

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
        self.live = {service: self.configured(service) for service in DEFAULT_URLS}
        self.recreated: list[Service] = []
        self.error: BaseException | None = None

    def configured(self, service: Service) -> dict[str, str]:
        override = self.runtime_env.values().get(f"SHOPLITE_{service.upper()}_REDIS_URL")
        return {"REDIS_URL": override or DEFAULT_URLS[service]}

    def is_outdated(self, service: Service, keys: Collection[str]) -> bool:
        return self.live[service] != self.configured(service)

    def recreate(self, service: Service, changing: Collection[str]) -> Container:
        self.recreated.append(service)
        self.live[service] = self.configured(service)
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        return Container(settings=self.live[service], is_running=True, started_at=CONTAINER_START)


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
            f"{service}: redis"
            for service, url in DEFAULT_URLS.items()
            if live[service] != {"REDIS_URL": url}
        ]

    def wait_until_ready(self, timeout_s: float) -> None:
        self.wait_until_healthy(timeout_s)

    def wait_until_healthy(self, timeout_s: float) -> None:
        if self.readiness_problems():
            raise InjectorError(f"ShopLite is not healthy: {self.readiness_problems()}")

    def wait_until_failing(self, service: Service, check: str, timeout_s: float) -> None:
        if f"{service}: {check}" not in self.readiness_problems():
            raise InjectorError(f"{service} still works")
