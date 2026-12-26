from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from copilot.engine.mcp_server.contracts import (
    CATALOGUE,
    Caller,
    Decision,
    DecisionCode,
    LogErrorsArgs,
    Policy,
    Role,
    ToolCallRecord,
    ToolName,
    ToolResult,
)
from copilot.engine.telemetry.models import MetricPoint, QueryResult

POLICY_FILE = Path(__file__).parents[4] / "config" / "mcp" / "policy.yaml"
INCIDENT = "inc-20261225T190000Z-313dd0"
START = datetime(2026, 12, 25, 19, tzinfo=UTC)


def caller(scope: str = "live") -> Caller:
    return Caller(subject="triage-agent", role=Role.AGENT, scope=scope, jti="t1")


def arguments(**changes: Any) -> dict[str, Any]:  # raw tool arguments, valid unless changed
    return {"service": "gateway", "start": START, "end": START + timedelta(minutes=30), **changes}


def test_scope_names_live_or_one_snapshot() -> None:
    assert caller().snapshot_id is None
    assert caller(f"snapshot:{INCIDENT}").snapshot_id == INCIDENT


@pytest.mark.parametrize(
    "scope",
    ["", "all", "snapshot:", "snapshot:../../evals", f"snapshot:{INCIDENT}/..", f"snapshot:{INCIDENT}\n"],
)
def test_other_scopes_are_refused(scope: str) -> None:
    with pytest.raises(ValidationError):
        caller(scope)


def test_every_tool_is_in_the_catalogue() -> None:
    assert set(CATALOGUE) == set(ToolName)


@pytest.mark.parametrize(
    "changes",
    [
        {"service": 'gateway"} or vector(1)'},
        {"service": "gateway\n"},
        {"start": "2026-12-25T19:00:00"},
        {"end": START},
        {"end": START + timedelta(hours=3)},
        {"contains": ""},
        {"contains": "x" * 201},
        {"scope": "live"},
        {"query": "{service_name=~'.+'}"},
    ],
)
def test_unsafe_arguments_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LogErrorsArgs.model_validate(arguments(**changes))


def test_valid_arguments_give_a_window() -> None:
    args = LogErrorsArgs.model_validate(arguments(contains='"} |= "'))
    assert args.window.end - args.window.start == timedelta(minutes=30)


def test_result_keeps_unavailable_apart_from_empty() -> None:
    unavailable = ToolResult[MetricPoint].from_query(QueryResult[MetricPoint].unavailable("no metrics"))
    empty = ToolResult[MetricPoint].from_query(QueryResult[MetricPoint].ok([]))
    assert (unavailable.status, unavailable.reason) == ("unavailable", "no metrics")
    assert (empty.status, empty.reason) == ("ok", None)


def test_shipped_policy_gives_external_clients_no_source_code() -> None:
    policy = Policy.model_validate(yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8")))
    assert policy.roles[Role.AGENT].tools == set(ToolName)
    assert set(ToolName) - policy.roles[Role.EXTERNAL].tools == {ToolName.RECENT_COMMITS, ToolName.DIFF}


@pytest.mark.parametrize(
    "change", [{"tool": ["diff"]}, {"tools": ["drop_table"]}, {"services": []}, {"max_window_minutes": 121}]
)
def test_policy_mistakes_fail_loudly(change: dict[str, Any]) -> None:
    role = {"tools": ["diff"], "services": ["gateway"], "max_window_minutes": 60}
    role |= {"rate_limit": {"calls": 1, "per_seconds": 1}}
    Policy.model_validate({"roles": {"agent": role}})
    with pytest.raises(ValidationError):
        Policy.model_validate({"roles": {"agent": role | change}})


def test_only_the_allowed_code_allows() -> None:
    assert [code for code in DecisionCode if Decision(code=code).allowed] == [DecisionCode.ALLOWED]


def test_audit_record_needs_an_absolute_time() -> None:
    fields: dict[str, Any] = {"id": uuid4(), "caller": caller(), "server": "git", "tool": "no_such_tool"}
    fields |= {"arguments": {}, "decision": Decision(code=DecisionCode.TOOL_NOT_ALLOWED)}
    assert ToolCallRecord(called_at=START, **fields).tool == "no_such_tool"
    with pytest.raises(ValidationError):
        ToolCallRecord(called_at=START.replace(tzinfo=None), **fields)
