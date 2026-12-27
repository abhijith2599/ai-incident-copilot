from typing import Any

from copilot.engine.mcp_server.contracts import ToolName
from copilot.engine.telemetry import CommitDiff, DeployMarker, QueryResult
from tests.unit.engine.mcp_server.tools.calling import ask
from tests.unit.engine.mcp_server.tools.stub_provider import StubProvider
from tests.unit.engine.telemetry.analysis.builders import at


def deployed(service: str, seconds: float, message: str = "tidy up") -> DeployMarker:
    return DeployMarker(
        service=service, commit_sha="c" * 40, deployed_at=at(seconds), image="i:1", message=message
    )


def file_diff(path: str, *hunks: str) -> str:
    header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
    return header + "".join(f"@@ -1 +1 @@\n{hunk}\n" for hunk in hunks)


def change(text: str, *other_files: str) -> StubProvider:
    found: QueryResult[Any] = QueryResult.ok([CommitDiff(diff=text, other_files=list(other_files))])
    return StubProvider(commit_diff=found)


async def test_deploys_of_every_allowed_service_newest_first() -> None:
    markers = [deployed("orders", 1), deployed("payments", 2), deployed("gateway", 3)]
    provider = StubProvider(deploys=QueryResult.ok(markers))
    answer = await ask(provider, ToolName.RECENT_DEPLOYS, frozenset({"orders", "gateway"}))
    assert [deploy["service"] for deploy in answer["deploys"]] == ["gateway", "orders"]
    assert "payments" not in str(answer)
    assert answer["deploys"][0]["commit"] == "c" * 12


async def test_a_small_diff_is_shown_as_it_is() -> None:
    text = file_diff("src/a.py", "-a\n+b", "-c\n+d") + file_diff("src/b.py", "+\tnew")
    answer = await ask(change(text, "src/orders/x.py"), ToolName.DIFF)
    assert answer["diff"] == text
    assert answer["files"] == ["src/a.py", "src/b.py"]
    assert answer["other_files"] == ["src/orders/x.py"]
    assert answer["truncated"] is False


async def test_code_is_kept_before_tests_and_lock_files() -> None:
    noise = [f"+{n}\n" * 400 for n in range(10, 16)]
    text = file_diff("a/uv.lock", *noise) + file_diff("src/z.py", "-old\n+new")
    answer = await ask(change(text), ToolName.DIFF)
    assert "+new" in answer["diff"]
    assert answer["files"] == ["a/uv.lock", "src/z.py"]
    assert answer["omitted_hunks"] > 0


async def test_a_huge_hunk_is_cut_between_lines_and_says_so() -> None:
    lines = [f"+line {n}" for n in range(1000)]
    answer = await ask(change(file_diff("src/a.py", "\n".join(lines))), ToolName.DIFF)
    *shown, note = answer["diff"].splitlines()[4:]
    assert shown == lines[: len(shown)]
    assert note == f"[{1000 - len(shown)} more lines left out]"


async def test_files_of_hidden_services_are_not_named() -> None:
    provider = change(file_diff("src/a.py", "+x"), "src/orders/x.py", "src/gateway/y.py")
    answer = await ask(provider, ToolName.DIFF, frozenset({"payments", "gateway"}))
    assert answer["other_files"] == ["src/gateway/y.py"]
