import pytest

from app.json_validator import build_repair_messages, schema_problem, validate_json_output

PERSON = {
    "type": "object", "required": ["name"], "additionalProperties": False,
    "properties": {
        "name": {"type": "string"}, "age": {"type": ["integer", "null"], "minimum": 0},
        "color": {"enum": ["red", "blue"]}, "tags": {"type": "array", "items": {"type": "string"}},
        "home": {"$ref": "#/$defs/place"}, "id": {"anyOf": [{"type": "integer"}, {"type": "string"}]},
    },
    "$defs": {"place": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}},
}


@pytest.mark.parametrize("content", [
    '{"name": "Asha"}', '{"name": "Asha", "age": null}', '{"name": "Asha", "age": 30, "color": "red", "tags": ["a"]}',
    '{"name": "Asha", "home": {"city": "Pune"}, "id": "x"}',
])
def test_valid(content):
    assert validate_json_output(content, PERSON) == []


@pytest.mark.parametrize("content,where", [
    ("not json", "Invalid JSON"), ("[]", "$: "), ("{}", "'name' is a required property"),
    ('{"name": 5}', "$.name: "), ('{"name": "A", "age": "x"}', "$.age: "), ('{"name": "A", "age": true}', "$.age: "),
    ('{"name": "A", "age": -1}', "$.age: "), ('{"name": "A", "color": "green"}', "$.color: "),
    ('{"name": "A", "tags": ["a", 1]}', "$.tags[1]: "), ('{"name": "A", "home": {}}', "$.home: "),
    ('{"name": "A", "id": []}', "$.id: "), ('{"name": "A", "more": 1}', "'more' was unexpected"),
])
def test_invalid(content, where):
    [error] = validate_json_output(content, PERSON)
    assert where in error


def test_schema_problem():
    assert schema_problem(PERSON) is None
    assert "$.type" in schema_problem({"type": "text"})
    assert "unknown reference" in schema_problem({"$ref": "http://example.com/schema.json"})


def test_build_repair_messages():
    original = [{"role": "user", "content": "Give me JSON"}]
    first, wrong, repair = build_repair_messages(original, '{"bad": true}', ["$.name: required"], {"type": "object"})
    assert first == original[0]
    assert wrong == {"role": "assistant", "content": '{"bad": true}'}
    assert repair["role"] == "user" and "required" in repair["content"] and "schema" in repair["content"].lower()
