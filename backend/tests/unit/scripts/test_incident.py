"""The terminal helper sends the decision of a person about exactly what it showed, and nothing else."""

import io
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from copilot.engine.actions import ActionType, ScanState
from scripts.incident import API, SCANS, WHAT, main

ID = "11111111-1111-4111-8111-111111111111"
OLDER = "22222222-2222-4222-8222-222222222222"


def action(number: int, kind: str, **changes: Any) -> dict[str, Any]:
    values = {"service": "payments", "from_commit": "b" * 40, "to_commit": "a" * 40, "setting": None}
    code: dict[str, Any] = {
        "action": {"type": kind, "address": None, **values},
        "restored_value": None,
        "later_releases": [],
        "interrupts_service": True,
        "health_at_proposal": {"worst": {"route": "/checkout", "error_share": 0.5, "median_s": 0.2}},
        "expires_at": "2027-01-02T15:00:00Z",
    }
    item: dict[str, Any] = {
        "id": f"action-{number}",
        "run_id": "run",
        "sha256": str(number) * 64,
        "status": "open",
    }
    item |= {"is_recommended": number == 1, "injection_scan": {"state": "clean"}}
    return item | {"written_by_code": code, "execution": None, "recovery": None} | changes


def detail(*actions: dict[str, Any]) -> dict[str, Any]:
    guess = {
        "component": "payments",
        "category": "code_change",
        "claim": "see \x1b[2J [here](http://x.example)",
    }
    return {
        "incident": {"id": ID, "status": "open", "opened_at": "2027-01-02T14:45:00Z"},
        "runs": [{"job_status": "done", "run_status": "diagnosed", "end_code": None}],
        "actions": list(actions),
        "executor": {"is_on": False},
        "report": {"model_opinion": {"hypotheses": [guess]}},
    }


def listed(incident: str) -> dict[str, str]:
    return {"id": incident, "status": "open", "service": f"service-{incident[0]}"}


@pytest.fixture
def token(tmp_path: Path) -> list[str]:
    file = tmp_path / "token"
    file.write_text("secret-token\n", encoding="utf-8")
    return ["--token-file", str(file)]


@pytest.fixture
def decision(monkeypatch: pytest.MonkeyPatch) -> respx.Route:
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    respx.get(f"{API}/incidents").respond(json={"items": [listed(ID), listed(OLDER)]})
    shown = detail(action(1, "rollback_service"), action(2, "no_action"))
    respx.get(f"{API}/incidents/{ID}").respond(json=shown)
    return respx.post(url__regex=rf"{API}/actions/.+/decision").respond(json={})


def answers(monkeypatch: pytest.MonkeyPatch, *given: str) -> list[str]:
    """Answer the questions in this order; return the list that collects what was asked."""
    left, asked = list(given), list[str]()

    def answer(question: str = "") -> str:
        asked.append(question)
        return left.pop(0)

    monkeypatch.setattr("builtins.input", answer)
    return asked


def test_every_action_has_a_description() -> None:
    assert set(WHAT) == set(ActionType)
    assert set(SCANS) == set(ScanState)


@respx.mock
def test_a_decision_is_about_what_was_shown(
    decision: respx.Route,
    token: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answers(monkeypatch, "1", "approve")

    assert main(token) == 0

    request = decision.calls.last.request
    assert request.url.path.endswith("/actions/action-1/decision")
    assert json.loads(request.content) == {"approved": True, "sha256": "1" * 64}
    printed = capsys.readouterr().out
    assert "[1] roll payments back from bbbbbbbbbbbb to aaaaaaaaaaaa (recommended): open" in printed
    assert "executor is OFF" in printed
    assert "\x1b" not in printed
    assert "](" not in printed
    assert "secret-token" not in printed


@respx.mock
@pytest.mark.parametrize(
    "given", [[""], ["1", ""], ["1", "yes"], ["3"], ["0"], ["-"], ["²"], ["-2", "approve"]]
)
def test_without_the_word_nothing_is_sent(
    decision: respx.Route, token: list[str], monkeypatch: pytest.MonkeyPatch, given: list[str]
) -> None:
    answers(monkeypatch, *given)

    main(token)

    assert not decision.called


@respx.mock
def test_without_a_person_or_with_show_nobody_is_asked(
    decision: respx.Route, token: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    answers(monkeypatch)

    assert main([*token, "--show"]) == 0
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert main(token) == 0

    assert not decision.called


@respx.mock
@pytest.mark.parametrize(("typed", "word"), [("2", "approve"), ("-2", "reject")])
def test_the_number_and_the_sign_decide_which_and_how(
    decision: respx.Route,
    token: list[str],
    monkeypatch: pytest.MonkeyPatch,
    typed: str,
    word: str,
) -> None:
    asked = answers(monkeypatch, typed, word)

    assert main(token) == 0

    request = decision.calls.last.request
    assert request.url.path.endswith("/actions/action-2/decision")
    assert json.loads(request.content) == {"approved": word == "approve", "sha256": "2" * 64}
    assert f"Type {word} to {word}: do nothing" in asked[-1]


@respx.mock
def test_the_last_question_holds_nothing_a_terminal_obeys(
    decision: respx.Route, token: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hostile = action(1, "restart_service")
    hostile["written_by_code"]["action"]["service"] = "pay\x1b[2Jments\nStored."
    respx.get(f"{API}/incidents/{ID}").respond(json=detail(hostile))
    asked = answers(monkeypatch, "1", "")

    main(token)

    assert "\x1b" not in asked[-1]
    assert asked[-1].count("\n") == 1  # its own, before the prompt


@respx.mock
@pytest.mark.parametrize(
    ("state", "said"),
    [("clean", None), ("flagged", "reads like an instruction"), ("not_scanned", "not checked")],
)
def test_the_person_is_told_what_the_detector_did(
    decision: respx.Route, token: list[str], capsys: pytest.CaptureFixture[str], state: str, said: str | None
) -> None:
    item = action(1, "restart_service", injection_scan={"state": state})
    respx.get(f"{API}/incidents/{ID}").respond(json=detail(item))

    main([*token, "--show"])

    printed = capsys.readouterr().out
    assert said in printed if said else "CAREFUL" not in printed


@respx.mock
@pytest.mark.parametrize(
    "case",
    [
        (httpx.Response(409, json={"detail": "The action changed."}), "Refused: 409, The action changed."),
        (httpx.Response(500, text="Internal Server Error"), "Refused: 500"),
        (httpx.Response(502, json=["odd"]), "Refused: 502"),
        (httpx.ReadTimeout("slow"), "It may be stored all the same"),
    ],
)
def test_a_decision_that_was_not_confirmed_is_never_called_stored(
    decision: respx.Route,
    token: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[httpx.Response | Exception, str],
) -> None:
    answer, said = case
    decision.mock(side_effect=[answer])
    answers(monkeypatch, "1", "approve")

    assert main(token) == 1

    printed = capsys.readouterr().out
    assert said in printed
    assert "Stored." not in printed


@respx.mock
def test_another_open_incident_is_named_and_can_be_shown(
    decision: respx.Route, token: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    older = respx.get(f"{API}/incidents/{OLDER}").respond(json=detail())

    assert main([*token, "--show"]) == 0
    assert f"Also open: service-2, show it with --incident {OLDER}" in capsys.readouterr().out
    assert not older.called

    assert main([*token, "--show", "--incident", OLDER]) == 0
    assert older.called


@respx.mock
def test_files_and_streams_of_windows_are_no_obstacle(
    decision: respx.Route, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = detail()
    shown["report"]["model_opinion"]["hypotheses"][0]["claim"] = "gateway \u2192 payments"
    incident = respx.get(f"{API}/incidents/{ID}").respond(json=shown)
    file = tmp_path / "token"
    file.write_text("secret-token\n", encoding="utf-8-sig")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))

    assert main(["--token-file", str(file), "--show"]) == 0

    sys.stdout.flush()
    assert b"gateway \\u2192 payments" in raw.getvalue()
    assert incident.calls.last.request.headers["authorization"] == "Bearer secret-token"
