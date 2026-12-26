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
    errors = []
    schema_type = schema.get("type")

    if schema_type == "object":
        if not isinstance(data, dict):
            return [f"{path}: expected object, got {type(data).__name__}"]
        for key in set(schema.get("required", [])):
            if key not in data:
                errors.append(f"{path}.{key}: required field missing")
        for key, prop_schema in schema.get("properties", {}).items():
            if key in data:
                errors.extend(_validate(data[key], prop_schema, f"{path}.{key}"))

    elif schema_type == "array":
        if not isinstance(data, list):
            return [f"{path}: expected array, got {type(data).__name__}"]
        for i, item in enumerate(data):
            errors.extend(_validate(item, schema.get("items", {}), f"{path}[{i}]"))

    elif schema_type in SCALAR_TYPES:
        # In Python True is an int, but it is not a JSON integer.
        is_bool_as_integer = schema_type == "integer" and isinstance(data, bool)
        if is_bool_as_integer or not isinstance(data, SCALAR_TYPES[schema_type]):
            errors.append(f"{path}: expected {schema_type}, got {type(data).__name__}")
        enum = schema.get("enum")
        if schema_type == "string" and enum and data not in enum:
            errors.append(f"{path}: value must be one of {enum}")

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
