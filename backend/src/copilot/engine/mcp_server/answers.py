"""Turns what the SDK returns for a tool into the answer we send and the outcome we record."""

import hashlib
from dataclasses import dataclass
from typing import Any, Final

from copilot.engine.mcp_server.contracts import CallOutcome, CallResult, ToolCallRecord, evidence_id
from copilot.engine.mcp_server.messages import ServerMessages
from copilot.engine.mcp_server.tool_call import ToolReport

CALL_ID_META: Final = "incident-copilot/call_id"
EVIDENCE_LINE: Final = "evidence_id: {id}"
FAILED: Final = CallResult(outcome=CallOutcome.ERROR, duration_ms=0)
WireResult = dict[str, Any]  # an MCP result as JSON


@dataclass(frozen=True, slots=True)
class Conclusion:
    """The answer for the client and its record, which still lacks the duration."""

    answer: WireResult
    result: CallResult


def conclude(raw: WireResult, record: ToolCallRecord, report: ToolReport) -> Conclusion:
    """Give an answer its evidence id. The text of a failure is replaced, because it can quote internals."""
    if raw.get("isError"):
        return Conclusion(_failure(raw), FAILED)
    text = "\n".join(block["text"] for block in raw["content"] if block.get("type") == "text")
    # From the recorded arguments, so that anyone can recompute the id from the audit log.
    evidence = evidence_id(record.tool, record.arguments or {}, text)
    line = {"type": "text", "text": EVIDENCE_LINE.format(id=evidence)}
    meta = {**(raw.get("_meta") or {}), CALL_ID_META: str(record.id)}
    result = CallResult(
        outcome=CallOutcome.UNAVAILABLE if report.unavailable else CallOutcome.OK,
        duration_ms=0,
        chars=len(text),
        truncated=report.truncated,
        sha256=hashlib.sha256(text.encode("utf-8", "backslashreplace")).hexdigest(),
        evidence_id=evidence,
    )
    return Conclusion({**raw, "content": [*raw["content"], line], "_meta": meta}, result)


def _failure(raw: WireResult) -> WireResult:
    kept = {key: value for key, value in raw.items() if key != "structuredContent"}
    return {**kept, "content": [{"type": "text", "text": ServerMessages.TOOL_FAILED.text}]}
