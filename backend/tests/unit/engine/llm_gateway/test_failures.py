from typing import Any

import pytest

from copilot.engine.llm_gateway.failures import CallFailure, FailureKind, sort_failure
from tests.unit.engine.llm_gateway import provider_errors as errors


@pytest.mark.parametrize(
    ("body", "headers", "kind", "wait_s"),
    [
        pytest.param(errors.GEMINI_DAY, {}, FailureKind.DAY_LIMIT, 1, id="gemini-forum-96899-day"),
        pytest.param(errors.GEMINI_MINUTE, {}, FailureKind.MINUTE_LIMIT, 58, id="gemini-forum-82899-minute"),
        pytest.param(errors.GEMINI_DAY_AND_MINUTE, {}, FailureKind.DAY_LIMIT, 58, id="gemini-both"),
        pytest.param(errors.GEMINI_BARE, {}, FailureKind.UNKNOWN_LIMIT, None, id="gemini-forum-177317-bare"),
        pytest.param(
            errors.GROQ_DAY_TOKENS,
            {"retry-after": "410"},
            FailureKind.DAY_LIMIT,
            410,
            id="groq-discourse-402334-tokens-per-day",
        ),
        pytest.param(errors.GROQ_DAY_REQUESTS, {}, FailureKind.DAY_LIMIT, None, id="groq-vapi-rpd"),
        pytest.param(
            errors.GROQ_MINUTE, {"retry-after": "8"}, FailureKind.MINUTE_LIMIT, 8, id="groq-docs-rate-limits"
        ),
        pytest.param(None, {}, FailureKind.UNKNOWN_LIMIT, None, id="no-json"),
    ],
)
def test_429_is_sorted_by_the_limit_it_names(
    body: Any, headers: dict[str, str], kind: FailureKind, wait_s: float | None
) -> None:
    assert sort_failure(429, headers, body) == CallFailure(kind, 429, wait_s)


@pytest.mark.parametrize(
    ("status", "body", "kind"),
    [
        (500, None, FailureKind.OVERLOADED),
        (503, errors.GEMINI_OVERLOADED, FailureKind.OVERLOADED),
        (498, None, FailureKind.OVERLOADED),
        (408, None, FailureKind.OVERLOADED),
        (413, errors.GROQ_TOO_LARGE, FailureKind.TOO_LARGE),
        (400, errors.GROQ_BAD_GENERATION, FailureKind.UNREADABLE),
        (400, None, FailureKind.REFUSED),
        (401, None, FailureKind.REFUSED),
        (403, None, FailureKind.REFUSED),
        (404, None, FailureKind.REFUSED),
        (307, None, FailureKind.REFUSED),
    ],
)
def test_other_statuses(status: int, body: Any, kind: FailureKind) -> None:
    assert sort_failure(status, {}, body).kind is kind


@pytest.mark.parametrize(
    "body",
    [
        [],
        [None],
        "text",
        7,
        {"error": "text"},
        {"error": {"message": None, "details": {}}},
        {"error": {"details": [None, {"@type": errors.GEMINI_QUOTA}, {"@type": errors.GEMINI_RETRY}]}},
        {"error": {"details": [{"@type": errors.GEMINI_QUOTA, "violations": [None, {"quotaId": 3}]}]}},
    ],
)
def test_an_odd_body_is_an_unknown_limit(body: Any) -> None:
    assert sort_failure(429, {}, body) == CallFailure(FailureKind.UNKNOWN_LIMIT, 429, None)


@pytest.mark.parametrize(
    ("header", "wait_s"),
    [("2.5", 2.5), ("0", 0), ("-1", None), ("nan", None), ("inf", None), ("soon", None), ("1e12", 86400)],
)
def test_the_suggested_wait_is_a_sane_number(header: str, wait_s: float | None) -> None:
    assert sort_failure(429, {"retry-after": header}, None).wait_s == wait_s
