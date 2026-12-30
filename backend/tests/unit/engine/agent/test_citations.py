from typing import Any

import pytest

from copilot.engine.agent.citations import citation_problems
from copilot.engine.agent.contracts import Compressed, Diagnosis, ShownEvidence
from tests.unit.engine.agent.parts import diagnosis, hypothesis

WEB, DB, UNSEEN = (f"ev_{digit * 16}" for digit in "123")
COMPRESSED = Compressed(
    text="",
    shown=(
        ShownEvidence(evidence_id=WEB, subjects=frozenset({"web", "db:5432"})),
        ShownEvidence(evidence_id=DB, subjects=frozenset({"db"})),
    ),
    dropped=(),
)


def problems(**changes: Any) -> list[str]:
    return citation_problems(Diagnosis.model_validate(diagnosis(**changes)), COMPRESSED)


def test_evidence_about_the_component_or_its_target_counts() -> None:
    assert problems(hypotheses=[hypothesis("web", WEB), hypothesis("db", WEB, target="db:5432")]) == []


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (hypothesis("web", UNSEEN), "not an evidence id you were shown"),
        (hypothesis("web", DB), "about something else"),
        (hypothesis("mail", WEB), "'mail' does not occur"),
        (hypothesis("web", WEB, target="cache:1"), "'cache:1' does not occur"),
    ],
)
def test_other_citations_are_problems(answer: dict[str, Any], problem: str) -> None:
    assert problem in " ".join(problems(hypotheses=[answer]))


def test_what_is_ruled_out_needs_evidence_too() -> None:
    entry = {"subject": "web", "reason": "It was fine.", "evidence_ids": [DB]}

    assert problems(ruled_out=[entry]) == [f"ruled_out 1: '{DB}' is about something else"]
