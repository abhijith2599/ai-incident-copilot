"""Show the newest incident and decide about its actions, until there is a web page for it.

Usage (from backend/): uv run python -m scripts.incident [--show] [--incident ID] [--token-file FILE]
It asks for a token of the api; `scripts/api_token.py create` makes one. A decision needs the role `responder`
and a person at the keyboard; --show only prints. Exit codes: 0 shown or decided, 1 not.
"""

import argparse
import getpass
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Final
from uuid import UUID

import httpx

from copilot.commands.terminal import harmless, line, print_everything

API: Final = "http://127.0.0.1:8000/api/v1"
SHORT: Final = 12
LISTED: Final = 20
WHAT: Final = {
    "rollback_service": "roll {service} back from {from_commit} to {to_commit}",
    "restore_setting": "set {setting} of {service} back to {restored_value}",
    "reset_connection": "make the connections to {address} normal again",
    "restart_service": "restart {service}",
    "no_action": "do nothing",
}
SCANS: Final = {
    "clean": None,
    "flagged": "a text in the evidence reads like an instruction to the model",
    "not_scanned": "the evidence was not checked for instructions to the model",
}

# Any: JSON of the api.
type Json = dict[str, Any]


def describe(action: Json) -> str:
    """What an option does. Every value in it was written by code."""
    code = action["written_by_code"]
    values = {**code["action"], "restored_value": code["restored_value"]}
    short = {key: str(value)[:SHORT] if key.endswith("_commit") else value for key, value in values.items()}
    return WHAT[code["action"]["type"]].format(**short)


def shown(detail: Json) -> Iterator[str]:
    """The lines for the terminal: what code knows first, the model's words last."""
    incident = detail["incident"]
    yield f"Incident {incident['id']}: {incident['status']}, opened {incident['opened_at']}"
    for run in detail["runs"]:
        yield f"  run: {run['job_status']}, {run['run_status']} {run['end_code'] or ''}"
    newest = detail["actions"][0]["run_id"] if detail["actions"] else None
    offered = [item for item in detail["actions"] if item["run_id"] == newest]
    yield "" if offered else "No actions are offered yet."
    for number, item in enumerate(offered, 1):
        yield from _option(number, item)
    if not detail["executor"]["is_on"]:
        yield "The executor is OFF: nothing that is approved is carried out until it runs."
    opinion = (detail["report"] or {}).get("model_opinion")
    for guess in opinion["hypotheses"] if opinion else ():
        yield ""
        yield f"The model's opinion (not proven): {guess['component']}, {guess['category']}"
        yield f"  {guess['claim']}"


def _option(number: int, item: Json) -> Iterator[str]:
    code = item["written_by_code"]
    mark = " (recommended)" if item["is_recommended"] else ""
    yield f"[{number}] {describe(item)}{mark}: {item['status']}"
    if code["later_releases"]:
        yield f"    also undoes {len(code['later_releases'])} later release(s)"
    if code["interrupts_service"]:
        yield "    the service is away for a moment"
    if (worst := code["health_at_proposal"]["worst"]) is not None:
        failed = f"{worst['error_share']:.0%} of the requests failed"
        yield f"    when it was offered: {worst['route']}, {failed}, median {worst['median_s'] * 1000:.0f} ms"
    if (warning := SCANS[item["injection_scan"]["state"]]) is not None:
        yield f"    CAREFUL: {warning}"
    if item["status"] == "open":
        yield f"    can be decided until {code['expires_at']}"
    if item["execution"] is not None:
        yield f"    carried out: {item['execution']['outcome']}"
    if item["recovery"] is not None:
        yield f"    the shop: {item['recovery']['recovery']}"


def decide(client: httpx.Client, detail: Json) -> int:
    """Ask the person and send the decision with the hash of what was shown."""
    newest = detail["actions"][0]["run_id"] if detail["actions"] else None
    offered = [item for item in detail["actions"] if item["run_id"] == newest]
    if not any(item["status"] == "open" for item in offered):
        return 0
    answer = input("\nNumber to approve, or -number to reject (Enter: leave it open): ").strip()
    if not answer:
        return 0
    number, approved = answer.removeprefix("-"), not answer.startswith("-")
    if not number.isascii() or not number.isdigit() or not 1 <= int(number) <= len(offered):
        print("There is no such option. Nothing was decided.")
        return 1
    chosen = offered[int(number) - 1]
    word = "approve" if approved else "reject"
    if input(f"Type {word} to {word}: {harmless(describe(chosen))}\n> ").strip() != word:
        print("Nothing was decided.")
        return 0
    body = {"approved": approved, "sha256": chosen["sha256"]}
    try:
        answered = client.post(f"/actions/{chosen['id']}/decision", json=body)
    except httpx.TransportError as error:
        print(f"No answer ({type(error).__name__}). It may be stored all the same: look with --show.")
        return 1
    print("Stored." if answered.is_success else line(f"Refused: {_reason(answered)}"))
    return 0 if answered.is_success else 1


def _reason(answer: httpx.Response) -> str:
    try:
        return f"{answer.status_code}, {answer.json()['detail']}"
    except (ValueError, KeyError, TypeError):  # not written by the api itself
        return str(answer.status_code)


def _chosen(client: httpx.Client, wanted: UUID | None) -> str | None:
    """The id of the incident to show. Others that are open are named, so that none is overlooked."""
    page = client.get("/incidents", params={"limit": LISTED}).raise_for_status().json()
    if wanted is None and not page["items"]:
        return None
    chosen = str(wanted or page["items"][0]["id"])
    for item in page["items"]:
        if item["status"] == "open" and item["id"] != chosen:
            print(line(f"Also open: {item['service']}, show it with --incident {item['id']}"))
    return chosen


def main(argv: Sequence[str]) -> int:
    """Show, and ask if somebody is there; return the process exit code."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--show", action="store_true", help="only print")
    parser.add_argument("--incident", type=UUID, help="this one instead of the newest")
    parser.add_argument("--token-file", type=Path, help="read the token from here instead of asking")
    args = parser.parse_args(argv)
    print_everything()
    file: Path | None = args.token_file
    token = file.read_text(encoding="utf-8-sig").strip() if file else getpass.getpass("Token of the api: ")
    headers = {"Authorization": f"Bearer {token}"}
    try:
        with httpx.Client(base_url=API, headers=headers, timeout=20, trust_env=False) as client:
            if (chosen := _chosen(client, args.incident)) is None:
                print("There is no incident.")
                return 0
            detail = client.get(f"/incidents/{chosen}").raise_for_status().json()
            print("\n".join(line(text, len(text) - len(text.lstrip()), 2) for text in shown(detail)))
            return 0 if args.show or not sys.stdin.isatty() else decide(client, detail)
    except httpx.HTTPStatusError as error:
        print(f"The api refused: {error.response.status_code}", file=sys.stderr)
    except httpx.HTTPError as error:
        print(f"The api does not answer ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
