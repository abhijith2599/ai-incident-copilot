"""Whether the shop works for its customers, measured at the gateway.

The numbers mean the same as in the alert rules (`infra/prometheus/rules`): 5xx answers and the median
duration per route, for routes with enough traffic. The limit for errors is lower than the 20 % that alert,
because an incident is not over while one request in ten fails.
"""

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Final, Protocol, Self

from pydantic import Field, model_validator

from copilot.engine.telemetry.models import FrozenModel, UtcDatetime

MIN_REQUESTS: Final = 12
MAX_ERROR_SHARE: Final = 0.05
MAX_MEDIAN_S: Final = 0.75


class HealthState(StrEnum):
    """What one look at the gateway says. Only `HEALTHY` means that the shop works."""

    HEALTHY = "healthy"
    UNHEALTHY = "unhealthy"
    UNCLEAR = "unclear"  # too little traffic to tell
    UNAVAILABLE = "unavailable"  # Prometheus gave no usable answer


class RouteTraffic(FrozenModel):
    """What customers got from one route."""

    route: str = Field(min_length=1, max_length=200)
    requests: int = Field(ge=0)
    error_share: float = Field(ge=0, le=1, allow_inf_nan=False)  # answers with 5xx
    median_s: float = Field(ge=0, allow_inf_nan=False)

    @property
    def badness(self) -> float:
        """How far the worse of the two numbers is towards its limit; 1 is at the limit and too much."""
        return max(self.error_share / MAX_ERROR_SHARE, self.median_s / MAX_MEDIAN_S)


class RouteHealth(FrozenModel):
    """The state of the gateway and the route that decided it."""

    state: HealthState
    since: UtcDatetime
    until: UtcDatetime
    worst: RouteTraffic | None = None  # None without a route to judge by

    @model_validator(mode="after")
    def _has_a_route_to_judge_by(self) -> Self:
        if self.state in {HealthState.HEALTHY, HealthState.UNHEALTHY} and self.worst is None:
            raise ValueError("a judgement needs the route it is about")
        if self.state is HealthState.UNAVAILABLE and self.worst is not None:
            raise ValueError("nothing was measured")
        return self


class Health(Protocol):
    """Implemented by `PrometheusHealth` in `engine/telemetry/sources`.

    Used by the worker (is an open incident over?), by whoever stores proposals (the numbers shown to the
    person) and by the executor (before the action, and to see whether the shop recovered).
    """

    async def worst_route(self, since: datetime) -> RouteHealth:
        """Judge the gateway by its traffic from `since` until now.

        Never raises for a missing or broken Prometheus: that is `UNAVAILABLE`. A time that is not in the past
        gives `UNCLEAR`. Prometheus gets a sample every 10 s, so less than half a minute is mostly `UNCLEAR`.
        """
        ...


def judge(routes: Sequence[RouteTraffic], since: datetime, until: datetime) -> RouteHealth:
    """The rule behind `Health`. The worst route with enough requests decides.

    A route with fewer requests never makes the shop unhealthy, but if it looks bad, the shop is not called
    healthy either: requests that hang are few, and the other route may be fine.
    """
    counted = [route for route in routes if route.requests >= MIN_REQUESTS]
    thin = [route for route in routes if 0 < route.requests < MIN_REQUESTS and route.badness >= 1]
    worst = max(counted, key=lambda route: route.badness, default=None)
    if worst is not None and worst.badness >= 1:
        return RouteHealth(state=HealthState.UNHEALTHY, since=since, until=until, worst=worst)
    if worst is None or thin:
        doubtful = max(thin, key=lambda route: route.badness, default=None)
        return RouteHealth(state=HealthState.UNCLEAR, since=since, until=until, worst=doubtful)
    return RouteHealth(state=HealthState.HEALTHY, since=since, until=until, worst=worst)
