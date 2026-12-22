# Redis keyspace contract

Shared by `platform` (config, prompts, evals, refunds), `gateway` (limits and
budgets) and `ai-service` (semantic cache, traces). Changing a key that more
than one service uses is a breaking change for all of them. Circuit breaker
state is not in Redis; each ai-service worker keeps its own in memory.

Money is stored as integer **micro-INR** (1 INR = 1,000,000 micro-INR) so that
Lua and every language do exact integer arithmetic.

## Tenant-owned tables

A tenant is a product team. `tenant_id` is a unique number, given in order from 1 and
never reused. Every table that holds a tenant's data has that number in its name:
`{table}:{tenant_id}[:{id}]`, for example `bud:12`. Number 0 is the platform itself
("All teams"). A name is an optional label, stored only in `tenants` and never used
to find anything.

| Key | Type | Fields / value | Writer | Reader |
|---|---|---|---|---|
| `tenants` | HASH | tenant_id -> name (may be empty). The list of all tenants | platform | platform, ai-service |
| `tenant_sequence` | STRING | last number given out | platform | platform |
| `tenant:{tenant_id}` | HASH | `tenant_id`, `status` (`active`/`disabled`), `tok_limit`, `inr_limit_micro` (0 or missing = unlimited), `routing_policy` (`default`/`cheapest`/`fastest`/`quality`), `blocked_topics` (optional JSON list of strings), `created_at`. A key whose tenant record is missing is refused | platform | gateway, platform, ai-service (`blocked_topics`) |
| `tenant_members:{tenant_id}` | HASH | user id -> `viewer`/`member`/`owner`. On tenant 0 the role covers every tenant | platform | platform |
| `bud:{tenant_id}` | HASH | `tok_used`, `inr_used_micro` | gateway (settlement), platform (reset, token refunds) | gateway, platform |
| `api_keys:{tenant_id}` | HASH | key id -> sha256 of the API key | platform | platform |
| `rl:{tenant_id}:{key_id}:{epoch_minute}` | STRING | request counter, expires after 120 s | gateway | gateway |
| `trace.events:{tenant_id}` | STREAM | newest 10,000 events, see `schemas/trace-event.schema.json`. JSON is in field `event` (gateway) or `data` (ai-service); readers must accept both. Requests with an unknown key go to tenant 0 | gateway, ai-service | platform |
| `audit.events:{tenant_id}` | STREAM | `ts`, `user_id`, `action`, `tenant_id`, `target`; newest 10,000 | platform | platform |
| `prompts:{tenant_id}`, `datasets:{tenant_id}` | SET | ids | platform | platform |
| `prompt:{tenant_id}:{id}` | HASH | `name`, `active_version`, `latest_version`, `created_at` | platform | platform |
| `prompt:{tenant_id}:{id}:v:{n}` | HASH | `template`, `created_at` | platform | platform |
| `dataset:{tenant_id}:{id}` | HASH | `name`, `prompt_id`, `case_count`, `created_at` | platform | platform |
| `dataset:{tenant_id}:{id}:cases` | LIST | one JSON case per item | platform | platform |
| `eval_runs:{tenant_id}` | ZSET | run id scored by creation time | platform | platform |
| `eval_run:{tenant_id}:{id}` | HASH | `prompt_id`, `dataset_id`, `versions`, `models`, `status`, `created_at`, `finished_at` | platform | platform |
| `eval_run:{tenant_id}:{id}:results` | LIST | one JSON result per item | platform | platform |
| `refund.processed:{tenant_id}` | SET | trace entry ids already checked | platform | platform |
| `refund.log:{tenant_id}` | LIST | JSON refund records, newest first | platform | platform |
| `sem_cache:{tenant_id}` | HASH | entry id -> JSON `{vec, resp, ts}`; at most 200 entries, each valid for 1 h | ai-service | ai-service |
| `cache_metrics:{tenant_id}` | HASH | `hits`, `misses` | ai-service | ai-service |

## Not tenant-owned, and why

| Key | Type | Fields / value | Why |
|---|---|---|---|
| `apikey:{sha256(api_key)}` | HASH | `key_id`, `tenant_id`, `rpm` (0 = unlimited), `status` (`active`/`revoked`), `created_by`, `created_at` | The gateway knows only the key; this record tells it the tenant |
| `price:{model}`, `price:__default__` | HASH | `in_micro_per_1k`, `out_micro_per_1k` | One price list for the platform |
| `user:{user_id}` | HASH | `email`, `password_hash` (argon2id), `status` (`invited`/`active`/`disabled`), `is_admin`, `token_version`, `link_hash`, `created_at`, `created_by`, `last_login_at` | One person can belong to several tenants |
| `users` | SET | user ids | Same |
| `user_email:{email}` | STRING | user id | Same |
| `root_user` | STRING | user id of the server owner. Written once, by `app.create_admin --root` | There is one per server |
| `demo_tenant` | STRING | number of the demo account's team, so `app.create_demo` can run again | Set up from the server |
| `user_link:{sha256(token)}` | STRING | user id, expires after 72 h, used once | Used before sign-in |
| `login_fail:{email}:{ip}`, `login_fail_ip:{ip}` | STRING | attempts, expires after 15 min | Used before sign-in |

## Budget rule

A request is admitted when `tok_used + input_estimate < tok_limit`. The gateway
does not reserve output tokens. Instead it passes the remaining budget
(`tok_limit - tok_used - input_estimate`) to ai-service via the
`X-Tomato-Budget-Remaining-Tokens` header. ai-service caps the LLM call at
`min(requested_max_tokens, remaining)`, so the response never exceeds the team's
budget.

After the response, the gateway settles exact usage (`prompt + completion`
tokens, INR from `price:{model}`) by incrementing `tok_used` and
`inr_used_micro` on `bud:{tenant_id}`. Concurrent requests may cause a slight
budget overshoot (bounded by concurrency × one response), but the next request
is rejected.

The admission script looks up the tenant and counter keys from the API-key record,
so it is single-node only. Moving to Redis Cluster requires hash tags on
`{tenant_id}`.
