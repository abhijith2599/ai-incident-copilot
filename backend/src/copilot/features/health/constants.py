"""Health feature constants."""

from typing import Literal

CHECK_TIMEOUT_SECONDS = 2.0
HEALTH_TAG = "health"
ComponentState = Literal["ok", "down"]
