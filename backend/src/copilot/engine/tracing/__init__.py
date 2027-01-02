"""Traces of live runs for Langfuse: how long a run took, which models it asked and what they cost in tokens.

Only facts from a fixed list leave the laptop: ids, aliases of models, numbers, times, our own status words
and names of tools. Never a prompt, an answer, evidence, an argument of a tool or the name of a person.
"""

from copilot.engine.tracing.langfuse import LangfuseSink
from copilot.engine.tracing.run_trace import ModelCall, RunTrace, read_trace

__all__ = ["LangfuseSink", "ModelCall", "RunTrace", "read_trace"]
