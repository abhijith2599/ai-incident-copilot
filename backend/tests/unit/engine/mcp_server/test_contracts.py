import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import TypeAdapter, ValidationError

from copilot.engine.mcp_server.contracts import (
    CATALOGUE,
    MAX_TOOL_CHARS,
    Caller,
    CheckedCall,
    DecisionCode,
    DiffArgs,
    LogErrorsArgs,
    Policy,
    Role,
    ToolCallRecord,
    ToolName,
    TraceArgs,
    evidence_id,
)
from copilot.engine.telemetry import IncidentId

POLICY_FILE = Path(__file__).parents[4] / "config" / "mcp" / "policy.yaml"
INCIDENT = "inc-20261225T190000Z-313dd0"
START = datetime(2026, 12, 25, 19, tzinfo=UTC)
CLAIMS = {"sub": "triage-agent", "role": "agent", "scope": "live", "jti": "t1"}


def caller(**claims: Any) -> Caller:  # raw JWT claims, valid unless changed
    return Caller.from_claims({**CLAIMS, **claims})


def arguments(**changes: Any) -> dict[str, Any]:  # raw tool arguments, valid unless changed
    return {"service": "gateway", "start": START, "end": START + timedelta(minutes=30), **changes}


def refused(tool: str, raw: object) -> ToolCallRecord:
    return ToolCallRecord.of(caller(), tool, raw, CheckedCall(code=DecisionCode.TOOL_NOT_AVAILABLE))


def test_scope_names_live_or_one_snapshot() -> None:
    assert caller().snapshot_id is None
    assert caller(scope=f"snapshot:{INCIDENT}").snapshot_id == INCIDENT


@pytest.mark.parametrize(
    "scope",
    [
        "",
        "all",
        None,
        "snapshot:",
        "snapshot:../../evals",
        f"snapshot:{INCIDENT}/..",
        f"snapshot:{INCIDENT}\n",
    ],
)
def test_other_scopes_are_refused(scope: str | None) -> None:
    with pytest.raises(ValidationError):
        caller(scope=scope)


@pytest.mark.parametrize("change", [{"role": "admin"}, {"sub": None}, {"jti": ""}, {"run_id": "run 7"}])
def test_malformed_claims_are_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        caller(**change)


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
        {"start": "0001-01-01T00:00:00+14:00"},
        {"end": "9999-12-31T23:59:59-10:00"},
        {"contains": ""},
        {"contains": "x" * 201},
        {"contains": "a\x00b"},
        {"contains": "a\nb"},
        {"level": "INFO"},
        {"scope": "live"},
        {"query": "{service_name=~'.+'}"},
    ],
)
def test_unsafe_arguments_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        LogErrorsArgs.model_validate(arguments(**changes))


@pytest.mark.parametrize("commit", ["HEAD", "--output=x", "a1b8b4", "a1b8b41\n", "A1B8B41"])
def test_only_a_commit_sha_names_a_commit(commit: str) -> None:
    DiffArgs(service="payments", commit="a1b8b41")
    with pytest.raises(ValidationError):
        DiffArgs(service="payments", commit=commit)


def test_trace_id_is_exact() -> None:
    TraceArgs(trace_id="0" * 32)
    with pytest.raises(ValidationError):
        TraceArgs(trace_id="0" * 31)


def test_valid_arguments_give_a_window() -> None:
    args = LogErrorsArgs.model_validate(arguments(contains='"} |= "'))
    assert args.window.end - args.window.start == timedelta(minutes=30)
    assert args.level == "ERROR"


def test_shipped_policy_gives_external_clients_no_source_code() -> None:
    policy = Policy.model_validate(yaml.safe_load(POLICY_FILE.read_text(encoding="utf-8")))
    assert policy.roles[Role.AGENT].tools == set(ToolName)
    assert set(ToolName) - policy.roles[Role.EXTERNAL].tools == {ToolName.RECENT_DEPLOYS, ToolName.DIFF}


@pytest.mark.parametrize(
    "change", [{"tool": ["diff"]}, {"tools": ["drop_table"]}, {"services": []}, {"max_window_minutes": 121}]
)
def test_policy_mistakes_fail_loudly(change: dict[str, Any]) -> None:
    role = {"tools": ["diff"], "services": ["gateway"], "max_window_minutes": 60}
    role |= {"rate_limit": {"calls": 1, "per_seconds": 1}}
    Policy.model_validate({"roles": {"agent": role}})
    with pytest.raises(ValidationError):
        Policy.model_validate({"roles": {"agent": role | change}})


def test_allowed_call_always_says_which_services() -> None:
    args = DiffArgs(service="payments", commit="a1b8b41")
    with pytest.raises(ValidationError):
        CheckedCall(code=DecisionCode.ALLOWED, tool=ToolName.DIFF, arguments=args)
    with pytest.raises(ValidationError):
        CheckedCall(code=DecisionCode.RATE_LIMITED, services=frozenset({"payments"}))


def test_audit_keeps_the_normalised_arguments_without_secrets() -> None:
    args = LogErrorsArgs.model_validate(arguments(contains="Bearer " + "x" * 40))
    checked = CheckedCall(
        code=DecisionCode.ALLOWED, tool=ToolName.LOG_ERRORS, arguments=args, services=frozenset({"gateway"})
    )
    record = ToolCallRecord.of(caller(run_id=str(uuid4())), "log_errors", {}, checked)
    assert record.arguments is not None
    assert record.arguments["service"] == "gateway"
    assert "x" * 40 not in record.arguments["contains"]
    assert record.rejected is None


@pytest.mark.parametrize(
    "tool", ["no_such_tool", "x" * 3_000_000, "a\x00b", "\ud800", "\u202egnp.exe", "\x1b[2J", ""]
)
def test_hostile_calls_always_leave_a_small_storable_record(tool: str) -> None:
    record = refused(tool, {"contains": "\x00\ud800" * 100_000})
    stored = record.model_dump_json()
    assert len(record.tool) <= MAX_TOOL_CHARS
    assert record.tool.isascii()
    assert record.tool.isprintable()
    assert record.arguments is None
    assert record.rejected is not None
    assert record.rejected.size > 100_000
    assert len(stored) < 1_000
    assert "\\u0000" not in json.dumps(json.loads(stored))


def test_evidence_id_is_stable_and_depends_on_the_answer() -> None:
    call = {"service": "gateway", "start": "2026-12-25T19:00:00Z"}
    first = evidence_id("error_rate", call, "{}")
    assert first == evidence_id("error_rate", dict(reversed(call.items())), "{}")
    assert first != evidence_id("error_rate", call, '{"items":[]}')
    assert first != evidence_id("latency_p95", call, "{}")


def test_allowed_call_must_match_its_tool_and_services() -> None:
    args = DiffArgs(service="payments", commit="a1b8b41")
    allowed = {"code": DecisionCode.ALLOWED, "arguments": args}
    CheckedCall(**allowed, tool=ToolName.DIFF, services=frozenset({"payments"}))
    with pytest.raises(ValidationError):
        CheckedCall(**allowed, tool=ToolName.LOG_ERRORS, services=frozenset({"payments"}))
    with pytest.raises(ValidationError):
        CheckedCall(**allowed, tool=ToolName.DIFF, services=frozenset({"gateway"}))


def test_stored_record_can_be_read_back() -> None:
    record = refused("a\x00b", {"x": 1})
    assert ToolCallRecord.model_validate_json(record.model_dump_json()) == record
    with pytest.raises(ValidationError):
        ToolCallRecord.model_validate(record.model_dump() | {"rejected": None})
    with pytest.raises(ValidationError):
        ToolCallRecord.model_validate(record.model_dump() | {"tool": "a\x00b"})


def test_unprintable_arguments_still_leave_a_record() -> None:
    nested: list[Any] = []  # deeper than repr() can follow
    for _ in range(100_000):
        nested = [nested]
    assert refused("x", nested).rejected is not None
    assert refused("x", 10**5000).rejected is not None


FULL_WIDTH = "inc-\uff12\uff10\uff12\uff1612\uff10\uff11T100000Z-0a1b2c"  # digits that are not ASCII


def test_incident_ids_take_ascii_digits_only() -> None:
    with pytest.raises(ValidationError):
        Caller(subject="x", role=Role.AGENT, scope=f"snapshot:{FULL_WIDTH}", jti="1")
    with pytest.raises(ValidationError):
        TypeAdapter(IncidentId).validate_python(FULL_WIDTH)
