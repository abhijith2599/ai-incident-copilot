"""Broken answers are named as unreadable. Nothing raises."""

import json
from collections.abc import Iterator
from typing import Any

import pytest

from copilot.engine.agent.contracts import Evidence
from tests.unit.engine.agent.compression.samples import golden_answers, shown

EXTREME_TIMES = ["9999-12-31T23:59:59Z", "0001-01-01T00:00:00+14:00"]
ODD: list[Any] = [None, -1, 10**400, 1e300, "", "x", [], {}, [None], True, *EXTREME_TIMES]
ANSWERS = golden_answers()


def damaged(value: Any) -> Iterator[Any]:  # Any: parsed JSON
    """`value` with one field or entry replaced by each odd value, or missing."""
    if isinstance(value, dict | list):
        for key in list(value) if isinstance(value, dict) else range(len(value)):
            rest = value.copy()
            for changed in [*ODD, *damaged(value[key])]:
                rest[key] = changed
                yield rest
            del rest[key]
            yield rest


@pytest.mark.parametrize("item", ANSWERS, ids=lambda item: item.request.tool.value)
def test_one_odd_value_anywhere_never_raises(item: Evidence) -> None:
    for answer in damaged(json.loads(item.text)):
        result = shown(item.model_copy(update={"text": json.dumps(answer)}), *ANSWERS[:3])
        assert result.text.endswith("\nEND EVIDENCE")


@pytest.mark.parametrize(
    "text",
    ["", "{", "null", "[]", "NaN", "[" * 100_000, '{"a":' * 5_000, '"\\ud800"', "\ud800", "{}\x00"],
    ids=["empty", "cut", "null", "list", "nan", "deep", "deep object", "surrogate", "raw surrogate", "nul"],
)
@pytest.mark.parametrize("status", ["ok", "unavailable"])
def test_text_that_is_no_answer_is_named(text: str, status: str) -> None:
    for item in ANSWERS:
        broken = item.model_copy(update={"text": text, "status": status})
        result = shown(broken)

        assert result.shown == ()
        assert item.request.tool.value in result.text
        assert [found.evidence_id for found in result.dropped] == [item.evidence_id] * (status == "ok")
