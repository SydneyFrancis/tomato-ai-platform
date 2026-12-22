from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx

from .redis_store import Store

log = logging.getLogger(__name__)

ACCURACY_THRESHOLD = 0.8


def _similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    a_lower, b_lower = a.strip().lower(), b.strip().lower()
    if a_lower == b_lower:
        return 1.0
    a_words = set(a_lower.split())
    b_words = set(b_lower.split())
    if not a_words or not b_words:
        return 0.0
    intersection = a_words & b_words
    return len(intersection) / max(len(a_words), len(b_words))


async def run_eval(
    store: Store,
    tenant_id: int,
    run_id: str,
    prompt_id: str,
    dataset_id: str,
    versions: list[int],
    models: list[str],
    api_key: str,
    gateway_url: str,
    judge_model: str | None = None,
) -> None:
    try:
        dataset = await store.get_dataset(tenant_id, dataset_id)
        if not dataset:
            await store.finish_eval_run(tenant_id, run_id, "failed")
            return

        cases = dataset["cases"]
        async with httpx.AsyncClient(timeout=httpx.Timeout(60)) as client:
            for case_idx, case in enumerate(cases):
                variables = case.get("variables", case.get("input", {}))
                expected = case.get("expected", "")

                for version in versions:
                    rendered = await store.render_prompt(tenant_id, prompt_id, variables, version)
                    if rendered is None:
                        await store.append_eval_result(tenant_id, run_id, {
                            "case_index": case_idx,
                            "version": version,
                            "model": "",
                            "error": f"prompt version {version} not found",
                        })
                        continue

                    for model in models:
                        result = await _run_single(
                            client, gateway_url, api_key,
                            model, rendered, case_idx, version, expected,
                        )
                        if judge_model and expected and "error" not in result:
                            judge_score = await _judge_output(
                                client, gateway_url, api_key, judge_model,
                                rendered, result.get("output", ""), expected,
                            )
                            result["judge_score"] = judge_score
                            if judge_score is not None:
                                result["accuracy"] = judge_score
                        await store.append_eval_result(tenant_id, run_id, result)

        await store.finish_eval_run(tenant_id, run_id, "completed")
    except Exception as exc:
        log.exception("eval run %s failed", run_id)
        await store.finish_eval_run(tenant_id, run_id, f"failed: {exc}")


async def _run_single(
    client: httpx.AsyncClient,
    gateway_url: str,
    api_key: str,
    model: str,
    rendered_prompt: str,
    case_index: int,
    version: int,
    expected: str,
) -> dict[str, Any]:
    start = time.monotonic()
    try:
        resp = await client.post(
            f"{gateway_url}/v1/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": rendered_prompt}],
            },
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        latency_ms = (time.monotonic() - start) * 1000
        if resp.status_code != 200:
            return {
                "case_index": case_index,
                "version": version,
                "model": model,
                "error": f"status {resp.status_code}",
                "latency_ms": round(latency_ms, 1),
            }

        data = resp.json()
        output = ""
        choices = data.get("choices", [])
        if choices:
            output = choices[0].get("message", {}).get("content", "")

        usage = data.get("usage", {})
        prompt_tokens = usage.get("prompt_tokens", 0)
        completion_tokens = usage.get("completion_tokens", 0)

        accuracy = _similarity(output, expected) if expected else None

        return {
            "case_index": case_index,
            "version": version,
            "model": model,
            "output": output[:500],
            "expected": expected[:500] if expected else None,
            "accuracy": round(accuracy, 3) if accuracy is not None else None,
            "latency_ms": round(latency_ms, 1),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        }
    except Exception as exc:
        latency_ms = (time.monotonic() - start) * 1000
        return {
            "case_index": case_index,
            "version": version,
            "model": model,
            "error": str(exc),
            "latency_ms": round(latency_ms, 1),
        }


JUDGE_PROMPT = """Score the AI output against the expected answer on a scale of 0.0 to 1.0.
Respond with ONLY a number between 0.0 and 1.0.

Prompt given: {prompt}
Expected answer: {expected}
AI output: {output}

Score:"""


async def _judge_output(
    client: httpx.AsyncClient,
    gateway_url: str,
    api_key: str,
    judge_model: str,
    prompt: str,
    output: str,
    expected: str,
) -> float | None:
    try:
        resp = await client.post(
            f"{gateway_url}/v1/chat/completions",
            json={
                "model": judge_model,
                "messages": [{"role": "user", "content": JUDGE_PROMPT.format(
                    prompt=prompt[:300], expected=expected[:300], output=output[:300],
                )}],
                "max_tokens": 10,
            },
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        if resp.status_code != 200:
            return None
        content = resp.json().get("choices", [{}])[0].get("message", {}).get("content", "").strip()
        return max(0.0, min(1.0, float(content)))
    except (ValueError, TypeError, KeyError):
        return None
    except Exception:
        log.debug("judge call failed", exc_info=True)
        return None
