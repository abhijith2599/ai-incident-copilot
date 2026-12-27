"""The evidence tools: plain functions from a provider and checked arguments to a small, clean answer.

Cleaning and shortening hostile text can take a second, so every tool does it in a worker thread.
"""

from copilot.engine.mcp_server.tools.answer import MAX_CHARS, TARGET_CHARS, Answer
from copilot.engine.mcp_server.tools.catalogue import run_tool
from copilot.engine.mcp_server.tools.descriptions import SERVER_INSTRUCTIONS
from copilot.engine.mcp_server.tools.registration import AllowedCall, register_tools

__all__ = [
    "MAX_CHARS",
    "SERVER_INSTRUCTIONS",
    "TARGET_CHARS",
    "AllowedCall",
    "Answer",
    "register_tools",
    "run_tool",
]
