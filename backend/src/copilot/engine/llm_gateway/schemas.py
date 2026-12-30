"""The JSON schema a model gets, reduced to what every provider's strict mode accepts."""

from typing import Any, Final

from pydantic import BaseModel

# Everything else, such as `maxItems`, `pattern` or `format`, is refused by at least one strict mode. The
# answer is always validated locally, so dropping a limit here loses nothing; name it in the description.
_KEPT: Final = frozenset({"type", "description", "enum", "required", "additionalProperties"})
JsonSchema = dict[str, Any]  # Any: JSON of any shape


def strict_json_schema(model: type[BaseModel]) -> JsonSchema:
    """The schema of `model` for strict structured output.

    Raises:
        ValueError: `model` or a nested one has a default, accepts unknown properties, holds a free-form
            object, or describes a field whose type is a definition of its own. Gemini allows nothing next
            to `$ref`, so that description belongs to the type. A field that may be missing is written
            `X | None` without a default, so the model answers null.
    """
    schema = model.model_json_schema()
    definitions = {name: _strict(part, name) for name, part in schema.pop("$defs", {}).items()}
    strict = _strict(schema, model.__name__)
    return {**strict, "$defs": definitions} if definitions else strict


def _strict(schema: JsonSchema, where: str) -> JsonSchema:
    if "$ref" in schema:
        if "description" in schema:
            raise ValueError(f"{where}: move the description to the type, nothing may stand next to $ref")
        return {"$ref": schema["$ref"]}
    if schema.get("type") == "object":
        _check_object(schema, where)
    kept = {key: value for key, value in schema.items() if key in _KEPT}
    if "const" in schema:
        kept["enum"] = [schema["const"]]
    if "properties" in schema:
        kept["properties"] = {
            name: _strict(part, f"{where}.{name}") for name, part in schema["properties"].items()
        }
    if "items" in schema:
        kept["items"] = _strict(schema["items"], f"{where}[]")
    if "anyOf" in schema:
        kept["anyOf"] = [_strict(part, where) for part in schema["anyOf"]]
    if not {"type", "enum", "anyOf"} & set(kept):
        raise ValueError(f"{where}: a value of any type is not allowed")
    return kept


def _check_object(schema: JsonSchema, where: str) -> None:
    if schema.get("additionalProperties") is not False or "properties" not in schema:
        raise ValueError(f'{where}: an object needs named fields and extra="forbid"')
    optional = set(schema["properties"]) - set(schema.get("required", ()))
    if optional:
        raise ValueError(f"{where}: {', '.join(sorted(optional))} must have no default")
