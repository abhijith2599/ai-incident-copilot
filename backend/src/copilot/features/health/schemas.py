"""Response bodies of the health endpoints."""

from pydantic import BaseModel

from copilot.features.health.constants import ComponentState


class LivenessResponse(BaseModel):
    """Body of `/healthz`."""

    status: str


class ReadinessResponse(BaseModel):
    """Body of `/readyz`: the state of each dependency."""

    db: ComponentState
    redis: ComponentState

    @property
    def is_ready(self) -> bool:
        """True when every dependency is up."""
        return self.db == "ok" and self.redis == "ok"
