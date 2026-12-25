# HTTP contracts

## Public (served by gateway)

`POST /v1/chat/completions`: OpenAI Chat Completions request and response
shape, including `stream: true` (SSE) and `tools`. The key is sent as
`Authorization: Bearer <api_key>`.

Errors always use the OpenAI shape:

```json
{"error": {"message": "...", "type": "...", "code": "..."}}
```

| Status | `code` | Raised by | Meaning |
|---|---|---|---|
| 400 | `invalid_request` | gateway | Body is not valid JSON, or `model` / `messages` missing |
| 401 | `invalid_api_key` | gateway | Missing, unknown or revoked key |
| 401 | `unauthorized` | ai-service | Internal token missing or wrong (gateway misconfigured) |
| 403 | `team_disabled` | gateway | Team is disabled |
| 404 | `not_found` | gateway | Unknown endpoint |
| 413 | `request_too_large` | gateway | Body above the configured limit |
| 429 | `rate_limit_rpm` | gateway | Per-key requests per minute exceeded; `Retry-After` set |
| 429 | `budget_tokens` | gateway | Team token budget exhausted |
| 429 | `budget_inr` | gateway | Team INR budget exhausted |
| 502 | `upstream_unavailable` | gateway | ai-service unreachable or failed before responding |
| 503 | `limits_unavailable` | gateway | Redis unavailable; the gateway fails closed |
| 400 | `blocked_topic` | ai-service | Blocked-topics policy |
| 502 | `all_providers_failed` | ai-service | Every candidate provider failed |

Response headers added by the gateway: `X-Request-Id`, `X-Tomato-Gateway-Ms`
(time spent in the gateway before forwarding).

The gateway always generates its own `X-Request-Id` (`req_` + 32 hex chars);
client-supplied ids are not forwarded.

Client headers passed through: `X-Tomato-Chaos`, `X-Tomato-Trace-Id` (for
agentic loop correlation). When `TOMATO_TEST_HOOKS=1`, `X-Mock-Script` (JSON)
is also forwarded to the upstream (see below). All other inbound `X-Tomato-*`
headers and `Authorization` are removed before forwarding.

## Internal: gateway to ai-service

`POST {AI_SERVICE_URL}/v1/chat/completions` with the client body, except that
for streams the gateway forces `stream_options.include_usage = true`.

| Header | Value |
|---|---|
| `X-Tomato-Internal-Token` | Shared secret; ai-service rejects requests without it |
| `X-Tomato-Tenant` | Tenant number resolved from the key |
| `X-Tomato-Key` | Key id (never the key itself) |
| `X-Tomato-Budget-Remaining-Tokens` | Tokens left (`tok_limit - tok_used`); omitted when the team has no token limit |
| `X-Tomato-Budget-Policy` | Team budget policy: `soft` (cap max_tokens silently) or `hard` (reject 429 when max_tokens won't fit) |
| `X-Tomato-Routing-Policy` | Team policy: `default`, `cheapest`, `fastest` or `quality` |
| `X-Request-Id` | Request id |
| `X-Tomato-Chaos` | Passed through from the client |
| `X-Tomato-Trace-Id` | Passed through from the client (agentic loop correlation) |

ai-service must:

- return the actual `model` and `usage` (prompt and completion tokens as reported
  by the provider) in the JSON body, or in the final usage chunk of a stream;
- set `X-Tomato-Cache: hit` on cache hits (the gateway then charges nothing);
- set `X-Tomato-Provider` to the provider that answered.

If the client did not ask for `include_usage`, the gateway removes the
usage-only chunk before it reaches the client.

## Test-time dependency injection

Env `TOMATO_TEST_HOOKS=1` enables the `X-Mock-Script` header. The gateway
forwards it to the upstream; the mock provider reads it and returns a
scripted response instead of the default deterministic reply.

ai-service does not pass this header on to the mock provider, so scripts only
take effect when the gateway's `AI_SERVICE_URL` points directly at the mock
provider.

`X-Mock-Script` is a JSON object (all fields optional):

| Field | Type | Effect |
|---|---|---|
| `reply` | string | Use this text instead of the default reply |
| `tool_call` | `{name, arguments}` | Force a tool call response |
| `prompt_tokens` | int | Override prompt token count |
| `completion_tokens` | int | Override completion token count |
| `model` | string | Override the model name in the response |
| `fail` | `"429"` / `"500"` / `"timeout"` | Simulate a provider failure |
| `first_token_ms` | int | Override first-token latency |
| `token_ms` | int | Override per-token latency |

When `TOMATO_TEST_HOOKS=0` (default), the gateway strips `X-Mock-Script`
before forwarding.

## Public (served by mcp-service)

Read-only MCP server for external AI agents. Auth: `Authorization: Bearer <internal_token>`.

### HTTP REST

| Method | Path | Description |
|---|---|---|
| `GET` | `/tools` | List all 6 tool definitions |
| `POST` | `/tools/{name}` | Invoke a tool by name |
| `GET` | `/health` | Health check |

### MCP JSON-RPC

`POST /mcp`: Standard Model Context Protocol JSON-RPC 2.0 endpoint.

| Method | Description |
|---|---|
| `tools/list` | List available tools |
| `tools/call` | Invoke a tool (`name` + `arguments`) |

Tools: `sql_query`, `list_tables`, `get_traces`, `get_analytics`, `get_eval_results`, `get_team_stats`.
