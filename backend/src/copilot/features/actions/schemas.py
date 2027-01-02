"""The body of a decision."""

from pydantic import BaseModel, ConfigDict, Field

from copilot.engine.actions import Sha256


class DecisionCreate(BaseModel):
    """Approve or reject exactly what was shown."""

    model_config = ConfigDict(extra="forbid", strict=True)

    approved: bool
    sha256: Sha256 = Field(description="The `sha256` of the action as it was shown.")
