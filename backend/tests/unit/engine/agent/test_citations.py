from typing import Any

import pytest

from copilot.engine.agent.citations import citation_problems
from copilot.engine.agent.contracts import Compressed, Connection, Diagnosis, ShownEvidence
from tests.unit.engine.agent.parts import diagnosis, hypothesis

GRAPH, WEB, DB, DEPLOY, UNSEEN = (f"ev_{digit * 16}" for digit in "12345")
COMMIT = "abcdef123456"
TO_DB = Connection(service="web", address="db:5432")
TO_CACHE = Connection(service="orders", address="cache:6379")
COMPRESSED = Compressed(
    text="",
    shown=(
        ShownEvidence(
            evidence_id=GRAPH, services=frozenset({"web", "orders"}), connections=frozenset({TO_DB, TO_CACHE})
        ),
        ShownEvidence(evidence_id=WEB, services=frozenset({"web"})),
        ShownEvidence(evidence_id=DB, services=frozenset({"db"})),
        ShownEvidence(evidence_id=DEPLOY, services=frozenset({"web"}), commits=frozenset({COMMIT})),
    ),
    dropped=(),
)


def problems(**changes: Any) -> list[str]:
    return citation_problems(Diagnosis.model_validate(diagnosis(**changes)), COMPRESSED)


def test_evidence_about_the_component_or_its_connection_counts() -> None:
    answers = [
        hypothesis("web", WEB),
        hypothesis("web", GRAPH, DEPLOY, target="db:5432"),
        hypothesis("db", DB),
    ]

    assert problems(hypotheses=answers) == []


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (hypothesis("web", UNSEEN), "not an evidence id you were shown"),
        (hypothesis("web", DB), "shows nothing about 'web'"),
        (hypothesis("mail", WEB), "'mail' is no service"),
        (hypothesis(COMMIT, DEPLOY), "is no service"),
        (hypothesis("db:5432", GRAPH), "'db:5432' is no service"),
        (hypothesis("web", GRAPH, target="orders"), "'orders' is no address"),
        (hypothesis("web", GRAPH, target="cache:6379"), "'cache:6379' is no address that 'web' calls"),
        (hypothesis("web", GRAPH, target=COMMIT), "is no address"),
    ],
)
def test_other_citations_are_problems(answer: dict[str, Any], problem: str) -> None:
    assert problem in " ".join(problems(hypotheses=[answer]))


@pytest.mark.parametrize(
    ("subject", "cited", "is_valid"),
    [
        ("web", WEB, True),
        ("db:5432", GRAPH, True),
        (COMMIT, DEPLOY, True),
        ("web", DB, False),
        ("db:5432", WEB, False),
        (COMMIT, WEB, False),
        ("web", UNSEEN, False),
    ],
)
def test_what_is_ruled_out_needs_evidence_about_it(subject: str, cited: str, is_valid: bool) -> None:
    entry = {"subject": subject, "reason": "It was fine.", "evidence_ids": [cited]}

    assert (problems(ruled_out=[entry]) == []) is is_valid
