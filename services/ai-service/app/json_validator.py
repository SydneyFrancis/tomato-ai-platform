from __future__ import annotations

import json
import logging
from typing import Any

log = logging.getLogger(__name__)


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
        required = set(schema.get("required", []))
        properties = schema.get("properties", {})
        for key in required:
            if key not in data:
                errors.append(f"{path}.{key}: required field missing")
        for key, prop_schema in properties.items():
            if key in data:
                errors.extend(_validate(data[key], prop_schema, f"{path}.{key}"))

    elif schema_type == "array":
        if not isinstance(data, list):
            return [f"{path}: expected array, got {type(data).__name__}"]
        items_schema = schema.get("items", {})
        for i, item in enumerate(data):
            errors.extend(_validate(item, items_schema, f"{path}[{i}]"))

    elif schema_type == "string":
        if not isinstance(data, str):
            errors.append(f"{path}: expected string, got {type(data).__name__}")
        enum = schema.get("enum")
        if enum and data not in enum:
            errors.append(f"{path}: value must be one of {enum}")

    elif schema_type == "number":
        if not isinstance(data, (int, float)):
            errors.append(f"{path}: expected number, got {type(data).__name__}")

    elif schema_type == "integer":
        if not isinstance(data, int) or isinstance(data, bool):
            errors.append(f"{path}: expected integer, got {type(data).__name__}")

    elif schema_type == "boolean":
        if not isinstance(data, bool):
            errors.append(f"{path}: expected boolean, got {type(data).__name__}")

    return errors


def build_repair_messages(
    original_messages: list[dict],
    bad_output: str,
    errors: list[str],
    schema: dict,
) -> list[dict]:
    error_text = "\n".join(f"- {e}" for e in errors[:10])
    repair_msg = (
        f"Your previous response was invalid JSON or did not match the required schema.\n\n"
        f"Schema: {json.dumps(schema, indent=2)[:1000]}\n\n"
        f"Your output: {bad_output[:500]}\n\n"
        f"Validation errors:\n{error_text}\n\n"
        f"Please respond again with valid JSON matching the schema exactly. Output ONLY the JSON, nothing else."
    )
    return original_messages + [
        {"role": "assistant", "content": bad_output},
        {"role": "user", "content": repair_msg},
    ]
