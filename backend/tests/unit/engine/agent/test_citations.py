from typing import Any

import pytest

from copilot.engine.agent.citations import citation_problems, without_careless_citations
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
        (
            hypothesis("db:5432", GRAPH),
            "the component is a caller and the target this address. Callers: 'web'",
        ),
        (hypothesis("orders", GRAPH, target="db:5432"), "that address is called by 'web'"),
        (hypothesis("web", GRAPH, target="orders"), "'orders' is no address"),
        (hypothesis("web", GRAPH, target="cache:6379"), "'cache:6379' is no address that 'web' calls"),
        (hypothesis("web", GRAPH, target=COMMIT), "is no address"),
    ],
)
def test_other_citations_are_problems(answer: dict[str, Any], problem: str) -> None:
    assert problem in " ".join(problems(hypotheses=[answer]))


@pytest.mark.parametrize(
    ("subject", "cited", "is_kept"),
    [
        ("web", WEB, True),
        ("db:5432", GRAPH, True),
        (COMMIT, DEPLOY, True),
        ("web", DB, False),
        ("db:5432", WEB, False),
        (COMMIT, WEB, False),
        ("everything else", WEB, False),
    ],
)
def test_what_is_ruled_out_without_evidence_about_it_is_dropped(
    subject: str, cited: str, is_kept: bool
) -> None:
    entry = {"subject": subject, "reason": "It was fine.", "evidence_ids": [cited]}
    given = Diagnosis.model_validate(diagnosis(ruled_out=[entry]))

    assert citation_problems(given, COMPRESSED) == []
    cleaned = without_careless_citations(given, COMPRESSED)
    assert bool(cleaned.diagnosis.ruled_out) is is_kept
    assert cleaned.dropped == (0 if is_kept else 1)


def test_an_id_never_shown_is_refused_wherever_it_stands() -> None:
    entry = {"subject": "web", "reason": "It was fine.", "evidence_ids": [WEB, UNSEEN]}

    assert problems(ruled_out=[entry]) == [f"ruled_out 1: {UNSEEN!r} is not an evidence id you were shown"]
    assert problems(hypotheses=[hypothesis("web", WEB, UNSEEN)])


def test_a_careless_citation_costs_only_itself() -> None:
    given = Diagnosis.model_validate(diagnosis(hypotheses=[hypothesis("web", DB, WEB, DEPLOY)]))

    assert citation_problems(given, COMPRESSED) == []
    cleaned = without_careless_citations(given, COMPRESSED)
    assert cleaned.diagnosis.hypotheses[0].evidence_ids == (WEB, DEPLOY)
    assert cleaned.dropped == 1


def test_what_is_missing_is_ignored_next_to_a_hypothesis() -> None:
    both = Diagnosis.model_validate(
        diagnosis(hypotheses=[hypothesis("web", WEB)], not_enough_evidence="Something.")
    )
    alone = Diagnosis.model_validate(diagnosis(not_enough_evidence="Something."))

    assert without_careless_citations(both, COMPRESSED).diagnosis.not_enough_evidence is None
    assert without_careless_citations(alone, COMPRESSED).diagnosis.not_enough_evidence == "Something."


def test_the_advice_comes_before_a_long_list_of_callers() -> None:
    callers = frozenset(Connection(service=f"service-{number}", address="db:5432") for number in range(9))
    graph = ShownEvidence(evidence_id=GRAPH, services=frozenset({"web"}), connections=callers)
    compressed = Compressed(text="", shown=(graph,), dropped=())
    answer = Diagnosis.model_validate(diagnosis(hypotheses=[hypothesis("db:5432", GRAPH)]))

    (problem,) = citation_problems(answer, compressed)

    assert problem.index("the target this address") < problem.index("Callers")
    assert problem.endswith("and 4 more")
