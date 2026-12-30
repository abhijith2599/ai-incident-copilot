from collections.abc import Iterator
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict, Field

from copilot.engine.agent.contracts import Diagnosis
from copilot.engine.llm_gateway.schemas import strict_json_schema


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Titled(Strict):
    title: str = Field(max_length=5, pattern="^a", description="A field named like a keyword.")
    note: str | None
    items: tuple[int, ...] = Field(max_length=3)


class WithDefault(Strict):
    note: str | None = None


class Open(BaseModel):
    note: str


class FreeForm(Strict):
    values: dict[str, str]


class Anything(Strict):
    value: Any


class Nested(Strict):
    inner: list[WithDefault]


class Described(Strict):
    inner: Titled = Field(description="Lost next to a reference.")


def references(schema: Any) -> Iterator[dict[str, Any]]:
    if isinstance(schema, dict):
        if "$ref" in schema:
            yield schema
        for part in schema.values():
            yield from references(part)
    elif isinstance(schema, list):
        for part in schema:
            yield from references(part)


def objects(schema: Any) -> Iterator[dict[str, Any]]:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for part in schema.values():
            yield from objects(part)
    elif isinstance(schema, list):
        for part in schema:
            yield from objects(part)


def test_limits_are_left_out_and_fields_named_like_keywords_stay() -> None:
    assert strict_json_schema(Titled) == {
        "type": "object",
        "additionalProperties": False,
        "required": ["title", "note", "items"],
        "properties": {
            "title": {"type": "string", "description": "A field named like a keyword."},
            "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "items": {"type": "array", "items": {"type": "integer"}},
        },
    }


@pytest.mark.parametrize("model", [WithDefault, Open, FreeForm, Anything, Nested, Described])
def test_a_model_without_a_strict_form_is_refused(model: type[BaseModel]) -> None:
    with pytest.raises(ValueError, match=r"default|extra|any type|description"):
        strict_json_schema(model)


def test_the_diagnosis_is_strict_at_every_level() -> None:
    found = list(objects(strict_json_schema(Diagnosis)))

    assert len(found) == 4
    for schema in found:
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"])


def test_nothing_stands_next_to_a_reference_in_the_diagnosis() -> None:
    schema = strict_json_schema(Diagnosis)
    found = list(references(schema))

    assert len(found) == 4
    assert all(list(reference) == ["$ref"] for reference in found)
    assert "has to be changed" in schema["$defs"]["Category"]["description"]
