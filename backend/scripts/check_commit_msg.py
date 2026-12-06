"""commit-msg hook: enforce Conventional Commit subjects and forbid attribution lines.

Usage (pre-commit passes the message file): python scripts/check_commit_msg.py .git/COMMIT_EDITMSG
"""

import re
import sys
from pathlib import Path

MAX_SUBJECT_LENGTH = 72
TYPES = ("feat", "fix", "refactor", "perf", "test", "docs", "chore", "ci", "build", "style", "revert")
SUBJECT_PATTERN = re.compile(rf"^({'|'.join(TYPES)})(\([a-z0-9._/-]+\))?!?: \S.*$")
EXEMPT_SUBJECT_PATTERN = re.compile(r"^(Merge |Revert \")")
# Tool names alone are allowed because ".claude/" and ".codex/" are real paths in this repo;
# only attribution phrasing is rejected.
ATTRIBUTION_PATTERN = re.compile(
    r"co-authored-by:|\b(generated|created|written|authored|assisted) (with|by)\b|\U0001f916",
    re.IGNORECASE,
)


def message_lines(message: str) -> list[str]:
    return [line for line in message.splitlines() if not line.startswith("#")]


def subject_problems(subject: str) -> list[str]:
    if EXEMPT_SUBJECT_PATTERN.match(subject):
        return []
    problems = []
    if not SUBJECT_PATTERN.match(subject):
        problems.append(f"subject is not a Conventional Commit (<type>[(scope)]: <summary>): {subject!r}")
    if len(subject) > MAX_SUBJECT_LENGTH:
        problems.append(f"subject is {len(subject)} characters (max {MAX_SUBJECT_LENGTH})")
    return problems


def find_problems(message: str) -> list[str]:
    lines = message_lines(message)
    subject = lines[0].strip() if lines else ""
    problems = subject_problems(subject)
    for line in lines:
        if ATTRIBUTION_PATTERN.search(line):
            problems.append(f"attribution is not allowed in commit messages: {line.strip()!r}")
    return problems


def main(argv: list[str]) -> int:
    problems = find_problems(Path(argv[0]).read_text(encoding="utf-8"))
    for problem in problems:
        print(f"commit-msg: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
