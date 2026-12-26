"""Checks answers against the JSON schema of the request, and asks for a repair."""

from __future__ import annotations

import json

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from referencing import Registry
from referencing.exceptions import Unresolvable

NO_REMOTE_SCHEMAS = Registry()  # a "$ref" to a web address is never fetched


def schema_problem(schema: dict) -> str | None:
    """Why this is not a JSON schema, or None."""
    try:
        Draft202012Validator.check_schema(schema)
        next(Draft202012Validator(schema, registry=NO_REMOTE_SCHEMAS).iter_errors({}), None)
    except SchemaError as exc:
        return f"{exc.json_path}: {exc.message}"
    except Unresolvable as exc:
        return f"unknown reference: {exc}"
    return None


def validate_json_output(content: str, schema: dict) -> list[str]:
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError) as exc:
        return [f"Invalid JSON: {exc}"]
    validator = Draft202012Validator(schema, registry=NO_REMOTE_SCHEMAS)
    return [f"{error.json_path}: {error.message}" for error in validator.iter_errors(data)]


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
