"""Answers of a made-up shop, in the JSON that the tool server sends."""

import json
from pathlib import Path
from typing import Any

from copilot.engine.agent.compression import compress
from copilot.engine.agent.contracts import AlertFacts, Compressed, Evidence, ToolFailure
from copilot.engine.mcp_server.contracts import evidence_id
from tests.unit.engine.agent.parts import run_request, tool_request
from tests.unit.engine.mcp_server.tools.calling import CALLS

Json = dict[str, Any]
ALERT: AlertFacts = run_request().alert  # service `web`, 10:00:00
DAY = "2026-12-01"
BEFORE: Json = {"start": f"{DAY}T09:45:00Z", "end": f"{DAY}T09:55:00Z"}
NOW: Json = {"start": f"{DAY}T09:55:00Z", "end": f"{DAY}T10:03:00Z"}
PLENTY = 1_000_000
GOLDEN = Path(__file__).parents[2] / "mcp_server" / "tools" / "golden"
SERVICES = ("web", "orders", "payments", "stock", "mail", "users")


def evidence(tool: str, answer: Json | str, /, by_model: bool = False, **arguments: Any) -> Evidence:
    request = tool_request(tool, **arguments).model_copy(update={"asked_by_model": by_model})
    text = answer if isinstance(answer, str) else json.dumps({"status": "ok", "untrusted": True, **answer})
    return Evidence(
        evidence_id=evidence_id(tool, request.arguments, text), request=request, status="ok", text=text
    )


def group(example: str = "it broke", seen: str = "10:02:00", **changes: Any) -> Json:
    """An error group; `seen` is when it happened last."""
    times = {"first_seen": f"{DAY}T09:56:00Z", "last_seen": f"{DAY}T{seen}Z"}
    return {"level": "ERROR", "example": example, "occurrences": 7, "lines": 7, **times, **changes}


def errors(service: str, *groups: Json, window: Json = NOW, by_model: bool = False, **more: Any) -> Evidence:
    answer = {"window": window, "service": service, "lines_by_level": {"INFO": 40}, "groups": groups, **more}
    return evidence("error_signatures", answer, by_model=by_model, service=service, **window)


def edge(caller: str, target: str | None, callee: str | None = None, **changes: Any) -> Json:
    numbers = {"calls": 100, "errors": 0, "caller_p95_ms": 10.0}
    if callee:
        numbers["callee_p95_ms"] = 8.0
    found = {"caller": caller, "callee": callee, "target": target, **numbers, **changes}
    return {key: value for key, value in found.items() if value is not None}


def graph(*edges: Json, window: Json = NOW, by_model: bool = False, **more: Any) -> Evidence:
    return evidence("service_graph", {"window": window, "edges": edges, **more}, by_model=by_model, **window)


def deploys(*messages: str, service: str = "web") -> Evidence:
    listed = [
        {"service": service, "deployed_at": f"{DAY}T09:58:00Z", "commit": f"abcdef{i:06}", "message": text}
        for i, text in enumerate(messages)
    ]
    return evidence("recent_deploys", {"window": NOW, "deploys": listed}, **NOW)


def diff(text: str, service: str = "web", *, by_model: bool = False, **more: Any) -> Evidence:
    answer = {"service": service, "commit": "abcdef000000", "files": [], "diff": text, **more}
    return evidence("diff", answer, by_model=by_model, service=service, commit="abcdef000000")


def one_line_change(path: str, line: str) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+{line}\n"


def golden_answers() -> list[Evidence]:
    """The stored example answer of every tool."""
    found = []
    for tool, arguments in CALLS.items():
        text = (GOLDEN / f"{tool.value}.json").read_text(encoding="utf-8")
        item = evidence(tool.value, text, **arguments)
        found.append(item.model_copy(update={"status": json.loads(text)["status"]}))
    return found


def shown(*items: Evidence | ToolFailure, room: int = PLENTY) -> Compressed:
    return compress(items, ALERT, room)
