# Redis keyspace contract

Shared by `platform` (writer of config), `gateway` (limits and budgets) and
`ai-service` (breaker, cache config). Any change here is a breaking change for
all three services.

Money is stored as integer **micro-INR** (1 INR = 1,000,000 micro-INR) so that
Lua and every language do exact integer arithmetic.

| Key | Type | Fields / value | Writer | Reader |
|---|---|---|---|---|
| `apikey:{sha256(api_key)}` | HASH | `key_id`, `team_id`, `rpm` (0 = unlimited), `status` (`active`/`revoked`) | platform | gateway |
| `team:{team_id}` | HASH | `status` (`active`/`disabled`), `tok_limit`, `inr_limit_micro` (0 or missing = unlimited) | platform | gateway |
| `bud:{team_id}` | HASH | `tok_used`, `inr_used_micro` | gateway (platform resets per period) | gateway, platform |
| `rl:{key_id}:{epoch_minute}` | STRING | request counter, expires after 120 s | gateway | gateway |
| `price:{model}` | HASH | `in_micro_per_1k`, `out_micro_per_1k` | platform | gateway, ai-service |
| `price:__default__` | HASH | same fields, used when a model has no price | platform | gateway |
| `trace.events` | STREAM | trace events, see `schemas/trace-event.schema.json` | gateway, ai-service | trace-writer |

## Budget rule

A request is admitted when `tok_used + input_estimate < tok_limit`. The gateway
does not reserve output tokens. Instead it passes the remaining budget
(`tok_limit - tok_used - input_estimate`) to ai-service via the
`X-Tomato-Budget-Remaining-Tokens` header. ai-service caps the LLM call at
`min(requested_max_tokens, remaining)`, so the response never exceeds the team's
budget.

After the response, the gateway settles exact usage (`prompt + completion`
tokens, INR from `price:{model}`) by incrementing `tok_used` and
`inr_used_micro` on `bud:{team_id}`. Concurrent requests may cause a slight
budget overshoot (bounded by concurrency × one response), but the next request
is rejected.

The admission script looks up the team and counter keys from the API-key record,
so it is single-node only. Moving to Redis Cluster requires hash tags on
`{team_id}`.
