import pytest

from scripts.check_commit_msg import find_problems


@pytest.mark.parametrize(
    "message",
    [
        "feat: add settings",
        "fix(config): reject demo mode with live LLMs\n\nBody explaining why.",
        "chore!: drop python 3.11",
        "docs(readme): add setup steps",
    ],
)
def test_clean_conventional_message_passes(message: str) -> None:
    assert find_problems(message) == []


@pytest.mark.parametrize(
    "trailer",
    [
        "Co-Authored-By: Someone <someone@example.com>",
        "co-authored-by: someone <someone@example.com>",
        "Generated with some tool",
        "Created with Claude Code",
        "Written by an AI assistant",
    ],
)
def test_attribution_is_rejected(trailer: str) -> None:
    problems = find_problems(f"feat: add settings\n\n{trailer}")
    assert any("attribution" in p for p in problems)


@pytest.mark.parametrize("subject", ["Add settings", "feature: add settings", "feat add settings", "feat: "])
def test_non_conventional_subject_is_rejected(subject: str) -> None:
    assert any("Conventional" in p for p in find_problems(subject))


def test_long_subject_is_rejected() -> None:
    assert any("72" in p for p in find_problems("feat: " + "x" * 70))


def test_comment_lines_are_ignored() -> None:
    message = (
        "feat: add settings\n# Co-Authored-By lines in git's template comments are not part of the message"
    )
    assert find_problems(message) == []


def test_merge_and_revert_messages_pass() -> None:
    assert find_problems("Merge branch 'main' into feat/p0-settings") == []
    assert find_problems('Revert "feat: add settings"') == []
