from __future__ import annotations

import json
from typing import Any

SCALAR_TYPES = {"string": str, "number": (int, float), "integer": int, "boolean": bool}


def validate_json_output(content: str, schema: dict) -> list[str]:
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        return [f"Invalid JSON: {exc}"]
    return _validate(data, schema, path="$")


def _validate(data: Any, schema: dict, path: str) -> list[str]:
    schema_type = schema.get("type")
    if schema_type == "object":
        return _validate_object(data, schema, path)
    if schema_type == "array":
        return _validate_array(data, schema, path)
    if schema_type in SCALAR_TYPES:
        return _validate_scalar(data, schema, path)
    return []


def _wrong_type(data: Any, expected: str, path: str) -> str:
    return f"{path}: expected {expected}, got {type(data).__name__}"


def _validate_object(data: Any, schema: dict, path: str) -> list[str]:
    if not isinstance(data, dict):
        return [_wrong_type(data, "object", path)]
    errors = [f"{path}.{key}: required field missing" for key in schema.get("required", []) if key not in data]
    for key, prop_schema in schema.get("properties", {}).items():
        if key in data:
            errors += _validate(data[key], prop_schema, f"{path}.{key}")
    return errors


def _validate_array(data: Any, schema: dict, path: str) -> list[str]:
    if not isinstance(data, list):
        return [_wrong_type(data, "array", path)]
    item_schema = schema.get("items", {})
    return [error for i, item in enumerate(data) for error in _validate(item, item_schema, f"{path}[{i}]")]


def _validate_scalar(data: Any, schema: dict, path: str) -> list[str]:
    errors, expected = [], schema["type"]
    # In Python True is an int, but it is not a JSON integer.
    is_bool_as_integer = expected == "integer" and isinstance(data, bool)
    if is_bool_as_integer or not isinstance(data, SCALAR_TYPES[expected]):
        errors.append(_wrong_type(data, expected, path))
    allowed = schema.get("enum")
    if expected == "string" and allowed and data not in allowed:
        errors.append(f"{path}: value must be one of {allowed}")
    return errors


def build_repair_messages(
    original_messages: list[dict],
    bad_output: str,
    errors: list[str],
    schema: dict,
) -> list[dict]:
    error_text = "\n".join(f"- {e}" for e in errors[:10])
    repair_msg = (
        "Your previous response was invalid JSON or did not match the required schema.\n\n"
        f"Schema: {json.dumps(schema, indent=2)[:1000]}\n\n"
        f"Your output: {bad_output[:500]}\n\n"
        f"Validation errors:\n{error_text}\n\n"
        "Please respond again with valid JSON matching the schema exactly. Output ONLY the JSON, nothing else."
    )
    return original_messages + [
        {"role": "assistant", "content": bad_output},
        {"role": "user", "content": repair_msg},
    ]
