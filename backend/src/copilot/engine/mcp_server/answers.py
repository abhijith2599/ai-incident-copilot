"""Turns what the SDK returns for a tool into the answer we send and the outcome we record."""

import hashlib
from dataclasses import dataclass
from typing import Any, Final

from mcp_types import SERVER_INFO_META_KEY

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
    """Give an answer its evidence id. The text of a failure is replaced, because it can quote internals.

    Raises `ValueError` unless the tool returned exactly one text block. The answer is rebuilt from that text:
    whatever else the result held, structured content included, would reach the client without being recorded.
    """
    if raw.get("isError"):
        return Conclusion(_answer(raw, [ServerMessages.TOOL_FAILED.text], is_error=True), FAILED)
    content = raw.get("content") or []
    if len(content) != 1 or content[0].get("type") != "text":
        raise ValueError("a tool must return one text block")
    text = content[0]["text"]
    # From the recorded arguments, so that anyone can recompute the id from the audit log.
    evidence = evidence_id(record.tool, record.arguments or {}, text)
    answer = _answer(raw, [text, EVIDENCE_LINE.format(id=evidence)])
    answer["_meta"][CALL_ID_META] = str(record.id)
    result = CallResult(
        outcome=CallOutcome.UNAVAILABLE if report.unavailable else CallOutcome.OK,
        duration_ms=0,
        chars=len(text),
        truncated=report.truncated,
        sha256=hashlib.sha256(text.encode("utf-8", "backslashreplace")).hexdigest(),
        evidence_id=evidence,
    )
    return Conclusion(answer, result)


def _answer(raw: WireResult, texts: list[str], *, is_error: bool = False) -> WireResult:
    """A result with these texts, and of `raw` only what the SDK itself added for the protocol."""
    meta = {key: value for key, value in (raw.get("_meta") or {}).items() if key == SERVER_INFO_META_KEY}
    protocol = {key: raw[key] for key in ("resultType",) if key in raw}
    content = [{"type": "text", "text": text} for text in texts]
    return {**protocol, "content": content, "isError": is_error, "_meta": meta}
