import json

import pytest
from pydantic import BaseModel

from desk.agents.schemas import OUTPUTS, RiskStances, strict_json_schema

FORBIDDEN_KEYS = {"$defs", "$ref", "anyOf", "oneOf", "allOf", "default", "title", "definitions"}


def _objects(node: object) -> list[dict]:
    if isinstance(node, list):
        return [o for item in node for o in _objects(item)]
    if not isinstance(node, dict):
        return []
    found = [node] if node.get("type") == "object" else []
    return found + [o for v in node.values() for o in _objects(v)]


def _keys(node: object) -> set[str]:
    if isinstance(node, list):
        return {k for item in node for k in _keys(item)}
    if not isinstance(node, dict):
        return set()
    return set(node) | {k for v in node.values() for k in _keys(v)}


@pytest.mark.parametrize("model", OUTPUTS, ids=lambda m: m.__name__)
def test_strict_json_schema_has_no_defs_or_anyof(model: type[BaseModel]) -> None:
    schema = strict_json_schema(model)

    assert not FORBIDDEN_KEYS & _keys(schema["properties"]) - set(schema["properties"])
    assert not FORBIDDEN_KEYS & (set(schema) - {"properties"})
    for obj in _objects(schema):
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(obj["properties"])
    assert json.loads(json.dumps(schema)) == schema


def test_nested_models_are_inlined() -> None:
    schema = strict_json_schema(RiskStances)

    assert schema["properties"]["aggressive"]["properties"]["size_multiplier"]["type"] == "number"
    assert "$defs" not in schema


def test_a_property_named_like_a_schema_keyword_survives() -> None:
    class Odd(BaseModel):
        title: str
        default: int

    schema = strict_json_schema(Odd)

    assert list(schema["properties"]) == ["title", "default"]
    assert schema["required"] == ["title", "default"]


def test_optional_fields_are_rejected_because_anyof_is_not_flat() -> None:
    class Loose(BaseModel):
        note: str | None = None

    with pytest.raises(ValueError, match="anyOf"):
        strict_json_schema(Loose)
