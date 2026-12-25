from app.json_validator import validate_json_output, build_repair_messages


def test_valid_object():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    assert validate_json_output('{"name": "Alice"}', schema) == []


def test_missing_required_field():
    schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}
    errors = validate_json_output('{}', schema)
    assert any("required" in e for e in errors)


def test_wrong_type():
    schema = {"type": "object", "properties": {"age": {"type": "integer"}}, "required": ["age"]}
    errors = validate_json_output('{"age": "not a number"}', schema)
    assert any("expected integer" in e for e in errors)


def test_invalid_json():
    errors = validate_json_output("not json at all", {"type": "object"})
    assert any("Invalid JSON" in e for e in errors)


def test_nested_object():
    schema = {
        "type": "object",
        "properties": {
            "user": {
                "type": "object",
                "properties": {"email": {"type": "string"}},
                "required": ["email"],
            }
        },
        "required": ["user"],
    }
    assert validate_json_output('{"user": {"email": "a@b.com"}}', schema) == []
    errors = validate_json_output('{"user": {}}', schema)
    assert any("email" in e and "required" in e for e in errors)


def test_array_of_objects():
    schema = {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"id": {"type": "integer"}},
            "required": ["id"],
        },
    }
    assert validate_json_output('[{"id": 1}, {"id": 2}]', schema) == []
    errors = validate_json_output('[{"id": 1}, {}]', schema)
    assert any("[1]" in e and "required" in e for e in errors)


def test_enum_validation():
    schema = {"type": "string", "enum": ["red", "green", "blue"]}
    assert validate_json_output('"red"', schema) == []
    errors = validate_json_output('"purple"', schema)
    assert any("must be one of" in e for e in errors)


def test_boolean_type():
    schema = {"type": "boolean"}
    assert validate_json_output("true", schema) == []
    errors = validate_json_output("1", schema)
    assert any("expected boolean" in e for e in errors)


def test_number_type():
    schema = {"type": "number"}
    assert validate_json_output("3.14", schema) == []
    errors = validate_json_output('"text"', schema)
    assert any("expected number" in e for e in errors)


def test_integer_rejects_bool():
    schema = {"type": "integer"}
    errors = validate_json_output("true", schema)
    assert any("expected integer" in e for e in errors)


def test_expected_object_got_array():
    schema = {"type": "object"}
    errors = validate_json_output("[]", schema)
    assert any("expected object" in e for e in errors)


def test_expected_array_got_object():
    schema = {"type": "array", "items": {"type": "string"}}
    errors = validate_json_output("{}", schema)
    assert any("expected array" in e for e in errors)


def test_build_repair_messages():
    original = [{"role": "user", "content": "Give me JSON"}]
    result = build_repair_messages(original, '{"bad": true}', ["$.name: required"], {"type": "object"})
    assert len(result) == 3
    assert result[0] == original[0]
    assert result[1]["role"] == "assistant"
    assert result[1]["content"] == '{"bad": true}'
    assert result[2]["role"] == "user"
    assert "required" in result[2]["content"]
    assert "schema" in result[2]["content"].lower()
