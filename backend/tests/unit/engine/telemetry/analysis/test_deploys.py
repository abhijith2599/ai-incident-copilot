from datetime import timedelta

import pytest

from copilot.engine.telemetry import DeployMarker, UnavailableReason
from copilot.engine.telemetry.analysis.answers import NoAnswerError
from copilot.engine.telemetry.analysis.deploys import find_deploy, split_diff
from tests.unit.engine.telemetry.analysis.builders import START

OLD, NEW = "abc1234" + "0" * 33, "abc1234" + "1" * 33


def deploy(sha: str, previous: str | None, minute: int = 0, service: str = "payments") -> DeployMarker:
    at = START + timedelta(minutes=minute)
    return DeployMarker(
        service=service, commit_sha=sha, previous_sha=previous, deployed_at=at, image="i", message="m"
    )


def reason_for(deploys: list[DeployMarker], sha: str, service: str = "payments") -> UnavailableReason:
    with pytest.raises(NoAnswerError) as caught:
        find_deploy(deploys, service, sha)
    return caught.value.reason


def test_prefix_finds_the_latest_deploy_that_replaced_a_commit() -> None:
    rollback = deploy(OLD, NEW, 9)
    assert find_deploy([rollback, deploy(OLD, None), deploy(NEW, OLD, 5)], "payments", OLD[:8]) is rollback


def test_first_unknown_and_foreign_deploys_look_the_same() -> None:
    deploys = [deploy(OLD, None), deploy(NEW, OLD, service="orders")]
    for sha in (OLD, NEW, "f" * 40, NEW[:6], NEW.upper(), "HEAD", "--output=x", NEW + "\n"):
        assert reason_for(deploys, sha) is UnavailableReason.NOT_FOUND


def test_prefix_of_two_commits_is_ambiguous_only_within_the_service() -> None:
    assert reason_for([deploy(OLD, NEW), deploy(NEW, OLD)], "abc1234") is UnavailableReason.AMBIGUOUS
    mine = deploy(OLD, NEW)
    assert find_deploy([mine, deploy(NEW, OLD, service="orders")], "payments", "abc1234") is mine


def test_files_of_other_services_are_only_named() -> None:
    parts = {
        path: f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-a\n+b\n"
        for path in ("src/shoplite/gateway/router.py", "src/shoplite/payments/service.py", "src/common/x.py")
    }
    result = split_diff("".join(parts.values()), "payments", frozenset({"gateway", "payments"}))
    assert result.other_files == ["src/shoplite/gateway/router.py"]
    assert result.diff == parts["src/shoplite/payments/service.py"] + parts["src/common/x.py"]
    assert split_diff("", "payments", frozenset()).diff == ""


GATEWAY = "src/shoplite/gateway"


@pytest.mark.parametrize(
    ("section", "named"),
    [
        (
            f"diff --git a/{GATEWAY}/a.py b/lib/a.py\nsimilarity index 100%\n"
            f"rename from {GATEWAY}/a.py\nrename to lib/a.py\n",
            ["lib/a.py"],
        ),
        (
            f"diff --git a/{GATEWAY}/a.py b/{GATEWAY}/a.py\ndeleted file mode 100644\n"
            f"--- a/{GATEWAY}/a.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n",
            [f"{GATEWAY}/a.py"],
        ),
        (
            f"diff --git a/{GATEWAY}/a.png b/{GATEWAY}/a.png\nBinary files differ\n",
            [f"{GATEWAY}/a.png"],
        ),
        (
            f"diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n+++ b/{GATEWAY}\n",
            [],
        ),
    ],
)
def test_both_paths_of_a_file_are_checked(section: str, named: list[str]) -> None:
    result = split_diff(section, "payments", frozenset({"gateway", "payments"}))
    assert (result.other_files, result.diff) == (named, "" if named else section)


def test_only_newlines_separate_the_lines_of_a_diff() -> None:
    text = "diff --git a/x b/x\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n+a\x0cdiff --git a/gateway/y b/gateway/y\n"
    assert split_diff(text, "payments", frozenset({"gateway"})).diff == text
