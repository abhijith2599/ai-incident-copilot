"""Makes evidence small enough for a model and keeps foreign text recognisable as data."""

from copilot.engine.agent.compression.compress import compress, read_answer

__all__ = ["compress", "read_answer"]
