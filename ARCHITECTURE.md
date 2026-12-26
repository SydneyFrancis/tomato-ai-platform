# Architecture

## Design Principles

1. **Separation of concerns**: The gateway handles only access control (auth, throttle, budget). All AI work (guardrails, cache, routing, provider calls) lives in ai-service. Admin and observability live in platform.
2. **Multi-tenancy**: One deployment serves all 40 teams. The tenant is the team, identified by a numeric ID. Each team has isolated rate limits (per key) and budgets (per team).
3. **No-reservation budget model**: The gateway admits a request if `tok_used < tok_limit` (a simple gate). Exact token counting happens in ai-service using tiktoken. Settlement (adding real usage) is async after the response completes.
4. **Provider-agnostic routing**: Model name determines provider (gpt-* -> OpenAI, gemini-* -> Gemini, qwen/* -> Groq, qwen2.5-llamacpp -> llama.cpp, qwen2.5:* -> Ollama). Circuit breaker per provider, automatic fallback on failure. A/B experiments split traffic by variant assignment.
5. **Three-store architecture**: PostgreSQL primary for relational data and semantic cache vectors via pgvector (source of truth), PostgreSQL read replica for the MCP service's read-only queries, Redis for hot-path operations (rate limits, budgets, traces).
6. **Contracts before code**: Services are polyglot, so `contracts/` (JSON Schema / OpenAPI) is the inter-service source of truth.

## Service Architecture

```
┌─────────────────────────────────────────────────────────┐
│                     Product Teams                        │
│              POST /v1/chat/completions                   │
│              Authorization: Bearer <key>                 │
└─────────────────────┬───────────────────────────────────┘
                      │
                      ▼
┌─────────────────────────────────────────────────────────┐
│                   GATEWAY (Go :8080)                     │
│                                                          │
│  1. Extract Bearer token                                 │
│  2. Redis lookup: apikey:{sha256(key)} -> tenant_id      │
│  3. Lua admit.lua (atomic):                              │
│     - Team status check (enabled/disabled)               │
│     - RPM rate limit (INCR + EXPIRE per key)             │
│     - Budget gate (tok_used >= tok_limit)                │
│  4. Forward to ai-service with internal headers          │
│  5. Relay response (SSE stream or JSON)                  │
│  6. Async: Lua settle.lua (add real usage to budget)     │
│  7. Emit trace event to Redis stream                     │
└─────────────────────┬───────────────────────────────────┘
                      │
         X-Tomato-Tenant: <number>
         X-Request-Id: <uuid>
         X-Tomato-Budget-Remaining-Tokens: <n>
         X-Tomato-Budget-Policy: soft|hard
         X-Tomato-Routing-Policy: default|cheapest|...
                      │
                      ▼
┌─────────────────────────────────────────────────────────┐
│                 AI SERVICE (Python :8000)                 │
│                                                          │
│  1. Parse request (OpenAI chat completion format)        │
│  2. Guardrails:                                          │
│     - Blocked topic detection (regex patterns)           │
│     - PII redaction (email, phone, Aadhaar, PAN, etc.)   │
│  3. Semantic cache lookup (pgvector):                     │
│     - Trigram hash to 256-d vector                       │
│     - Cosine similarity in Postgres (per-tenant, RLS)    │
│     - Hit: return cached response, skip billing          │
│  4. Provider routing:                                    │
│     - Model name -> provider (gpt-* -> openai, etc.)     │
│     - Circuit breaker: skip open providers               │
│     - Fallback: try remaining providers in order         │
│  5. Provider call (stream or JSON)                       │
│  6. JSON schema validation with LLM repair retry         │
│  7. Cache store (non-streaming responses, TTL=3600s)     │
│  8. Emit trace event                                     │
└─────────────────────────────────────────────────────────┘
                      │
         ┌──────────┼──────────┼──────────┼──────────┼──────────┐
         ▼          ▼          ▼          ▼          ▼          ▼
    ┌─────────┐ ┌────────┐ ┌──────┐ ┌────────┐ ┌────────┐ ┌──────┐
    │ OpenAI  │ │ Gemini │ │ Groq │ │llama.cpp│ │ Ollama │ │ Mock │
    │   API   │ │  API   │ │  API │ │(local)  │ │(local) │ │      │
    └─────────┘ └────────┘ └──────┘ └────────┘ └────────┘ └──────┘
```

## Data Architecture

### Three stores, three concerns

```
┌──────────────────────────────────────────────────────────┐
│  PostgreSQL 17 (pgvector)                                │
│  Source of truth for all relational data                  │
│                                                          │
│  18 tables: tenants, users, user_links, tenant_members,  │
│  api_keys, model_prices, budgets, usage_events, prompts, │
│  prompt_versions, datasets, dataset_cases, eval_runs,    │
│  eval_results, request_traces, audit_events,             │
│  cache_entries (vector(256)), server_meta                │
│                                                          │
│  Row-Level Security on 14 tenant-scoped tables           │
│  Least-privilege grants (tomato_platform, tomato_ai)     │
└──────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────┐
│  Redis 7                                                 │
│  Hot-path only, all volatile                             │
│                                                          │
│  apikey:{sha256} - gateway key lookup (synced from PG)   │
│  team:{id} - team config cache                           │
│  rl:{tid}:{kid}:{minute} - rate limit counters (TTL)     │
│  bud:{tid} - budget accumulators (Lua atomic ops)        │
│  price:{model} - pricing cache                           │
│  trace.events:{tid} - trace streams (MAXLEN~)            │
│  login_fail:* - login throttle counters (TTL)            │
│  refund.processed:{tid} - idempotent refund tracking     │
│  refund.log:{tid} - refund history                       │
└──────────────────────────────────────────────────────────┘

Semantic cache vectors stored in cache_entries table (pgvector vector(256)),
cosine distance computed in Postgres, per-tenant isolation via RLS, TTL expiry.
```

### PostgreSQL schema highlights

- **Row-Level Security**: `current_tenant()` function reads `app.tenant_id` GUC, set per transaction. Tenant 0 (PLATFORM) sees all rows.
- **Least privilege**: Two service roles (`tomato_platform`, `tomato_ai`) with minimal grants. No TRUNCATE on any table. Limited DELETE. Services never connect as the owner.
- **Budget triggers**: `apply_usage()` trigger on `usage_events` automatically updates the `budgets` table on every charge, refund, or reset.
- **Root protection**: `keep_root()` trigger prevents deletion or transfer of the root account at the database level.
- **Deferred constraints**: `active_version_exists` FK is `DEFERRABLE INITIALLY DEFERRED` for atomic prompt + first version creation.

## Gateway Internals (Go)

### Request Flow

```
ChatCompletions()
  ├── extractBearer(r) -> token
  ├── readBody(r) -> raw bytes
  ├── parseRequest(raw) -> ChatRequest (model, messages, stream, tools)
  ├── limiter.Admit(token)
  │     └── admit.lua (atomic Redis)
  │           ├── HMGET apikey:{sha256(token)} -> key_id, tenant_id, rpm, status
  │           ├── team status != "active" -> reject 403
  │           ├── INCR rl:{tenant_id}:{key_id}:{minute} + EXPIRE 120s
  │           │     └── count > rpm_limit -> reject 429
  │           └── HMGET bud:{tenant_id} tok_used
  │                 └── tok_used >= tok_limit -> reject 429
  ├── buildUpstreamRequest(raw, headers)
  │     └── POST http://ai-service:8000/v1/chat/completions
  │           + X-Tomato-Tenant, X-Tomato-Request-Id, etc.
  ├── relay(upstreamResp, clientWriter)
  │     ├── stream: SSE Copy() line by line, parse usage from [DONE]-1
  │     └── json: io.Copy, parse usage from body
  ├── async go limiter.Settle(tenant_id, model, usage)
  │     └── settle.lua (atomic Redis)
  │           ├── HGET price:{model} -> in_micro_per_1k, out_micro_per_1k
  │           ├── cost = prompt*in_rate + completion*out_rate
  │           ├── HINCRBY bud:{tenant_id} tok_used (prompt+completion)
  │           └── HINCRBY bud:{tenant_id} inr_used_micro cost
  └── async go traceSink.Emit(traceEvent)
        └── XADD trace.events:{tenant_id} * data {json}
```

### Key Design Decisions

**Lua scripts for atomicity**: `admit.lua` combines key lookup + team status + RPM check + budget check in one Redis round trip. No race conditions between concurrent requests checking the same budget.

**No-reservation model**: We don't reserve tokens upfront because the output length is unknown. Instead: admit if `used < limit` (a simple gate), pass remaining budget to ai-service which does exact token counting with tiktoken, then settle actual usage after response. A team can slightly overshoot their limit on concurrent requests, but this is acceptable for an internal platform.

**Buffered trace channel**: Trace events go through a Go channel (buffer=4096) with a background goroutine writing to Redis XADD. The hot path never blocks on trace I/O. If the channel is full, events are dropped (non-blocking send).

**Graceful shutdown**: Signal handler with `context.WithCancel`, `sync.WaitGroup` for background goroutines (settlement loop, trace writer), timed shutdown to drain in-flight requests.

## AI Service Internals (Python)

### Guardrails

Regex-based detection, runs before cache lookup:

| Pattern | Action |
|---------|--------|
| Blocked topics (violence, illegal, etc.) | Reject 400 |
| Email addresses | Redact -> `[EMAIL]` |
| Indian phone (+91...) | Redact -> `[PHONE]` |
| International phone | Redact -> `[PHONE]` |
| Aadhaar (12 digits) | Redact -> `[AADHAAR]` |
| PAN (ABCDE1234F) | Redact -> `[PAN]` |
| SSN (123-45-6789) | Redact -> `[SSN]` |
| Credit card (16 digits) | Redact -> `[CREDIT_CARD]` |
| Hindi/Devanagari phone numbers | Redact -> `[REDACTED]` |
| Hindi Aadhaar patterns | Redact -> `[REDACTED]` |
| Hindi names (common patterns) | Redact -> `[REDACTED]` |
| Hindi addresses | Redact -> `[REDACTED]` |

### Semantic Cache (pgvector)

```
Input: model + messages array
  -> context_hash: SHA-256 of model + all messages except last + last message role (must match exactly)
  -> text_hash: SHA-256 of last message (for upsert dedup)
  -> Trigram hash last message to 256-dimension vector
  -> Cosine similarity search in Postgres (per-tenant, RLS enforced)
     Hit (score >= 0.85):  return cached response (skip provider, skip billing)
     Miss: call provider, then INSERT into cache_entries with TTL
```

Cache hits set `X-Tomato-Cache: hit` header. Per-tenant isolation via RLS on `cache_entries`. TTL-based expiry (`expires_at` column, default 1 hour).

### Circuit Breaker (per provider)

```
States: CLOSED -> OPEN -> HALF_OPEN -> CLOSED

CLOSED:  requests pass through
         failure_count++
         if failure_count >= 5 -> OPEN

OPEN:    all requests fail immediately
         after 30s -> HALF_OPEN

HALF_OPEN: one probe request allowed
           success -> CLOSED (reset count)
           failure -> OPEN (reset timer)
```

### Provider Routing

```
Model name resolution:
  gpt-*              -> openai
  gemini-*           -> gemini
  qwen/*, allam-*    -> groq
  qwen2.5-llamacpp   -> llamacpp (self-hosted)
  qwen2.5:*          -> ollama (self-hosted)
  mock               -> mock
  auto               -> routes by team policy

Routing policies:
  default   -> model name determines provider
  cheapest  -> llamacpp, ollama, groq, gemini, openai
  fastest   -> groq, gemini, openai, ollama, llamacpp
  quality   -> openai, gemini, groq, ollama, llamacpp

Chaos header: X-Tomato-Chaos: fail-provider=mock
  -> skip mock provider, try others

Fallback order: [primary, ...remaining providers]
  -> try each until one succeeds
  -> all fail -> 502 all_providers_failed
```

### JSON Schema Validation

When the request includes `response_format: {"type": "json_schema", "json_schema": {...}}`:
1. Validate the LLM output against the schema (type checks, required fields, enums)
2. On failure: send original + errors back to the model for one repair retry
3. Second failure: return 422

## Platform Service

### Auth and RBAC

- JWT cookie sessions (`tomato_session`): HS256, HttpOnly, SameSite=Strict, 8h expiry
- Roles: viewer (read), member (read+write), owner (read+write+delete+manage)
- Platform scope (tenant 0) roles apply to all tenants
- Root: claimed once via CLI, protected by database trigger, cannot be changed in portal
- Login throttling: per-email (5 attempts) and per-IP (50 attempts) in 15-minute window

### Eval Runner

Runs prompt evaluations asynchronously:
1. Loads dataset cases
2. For each case x version x model: renders prompt, calls gateway, measures latency
3. Word-overlap accuracy scoring (`_similarity`: Jaccard on word sets)
4. Optional LLM judge scoring (sends prompt+expected+output to judge model)
5. Results stored in `eval_results` table with per-case metrics

### Refund Agent (M8)

Scans `trace.events:{tenant_id}` for failed requests (500, 502) and credits the team's budget:
1. Reads recent trace events from Redis stream
2. Filters for refundable statuses (500, 502 = provider errors)
3. Decrements `bud:{tenant_id}.tok_used` by settled tokens
4. Tracks processed events in `refund.processed:{tid}` set (idempotent)
5. Logs every refund to `refund.log:{tid}` list
6. Manual refunds via `POST /api/refunds/{tenant_id}`

### Dashboard Analytics

Queries request traces from PostgreSQL for:
- p50/p95/p99 latency (overall and per-team)
- Error rate (overall and per-provider)
- Request volume by team, provider, model
- Timeline buckets for charts
- Cache hit rate

## Redis Keyspace

See `contracts/redis-keyspace.md` for every key, its fields, and which service writes and reads it.

## Admin UI

React 18 + TypeScript + Tailwind CSS single-page application.

| Page | Features |
|------|----------|
| Dashboard | Request count, active teams, cache hit rate, error rate, p50/p95/p99 latency, by-team and by-provider breakdowns, timeline chart, recent traces |
| Teams | List teams, create team, enable/disable, set limits and routing policy |
| Team Detail | Budget usage (progress bars), API key management (issue/revoke), budget reset |
| Users | Invite by email, change roles per team, password links, disable/enable (admins only) |
| Pricing | Per-model pricing (micro-INR/1K tokens), input and output rates |
| Prompts | Create, list, edit with automatic version incrementing, promote versions |
| Evals | Create datasets, start eval runs, view accuracy/latency/token summaries |
| Playground | Interactive chat with model selector, prompt templates, variable substitution |

Served by nginx in production (Docker). API calls proxied to platform service. Auth state managed via React context with tenant switching.

## Portal Access

People sign in to the portal; applications use API keys. The two never mix: a session does not work on `/v1/*` and an API key does not work on `/api/*`.

- **Multi-tenancy:** a team is a tenant, identified by a unique number. `tenants` maps each number to an optional name. Every table with tenant data carries the number. Users hold a role per team (`viewer`, `member`, `owner`), mapped to read, write, delete and manage in `services/platform/app/roles.py`. A team you have no role on returns 404.
- **Session:** an HS256 JWT with the user id, one signed `tenant_id` and a session version, in an `HttpOnly`, `SameSite=Strict` cookie for 8 hours. Editing `tenant_id` breaks the signature (401). Working in another team needs a new token from `POST /api/auth/switch`, which checks membership.
- **Root:** the server owner. Claimed once with a command on the server, has all access, and cannot be changed or transferred through the portal.
- **Joining:** admins invite by one-time link. Owners give roles on their own team to existing users.
- **Enforcement:** `services/platform/tests/test_access.py` lists every route with the access it needs and fails if a new route is missing.

## Deployment

### Local Development

```bash
docker compose up -d --build
```

Twelve containers: redis, postgres, postgres-replica, migrate, mock-provider, ollama, llamacpp, ai-service, platform, gateway, mcp-service, admin-ui. Services communicate over Docker network. Ports bound to 127.0.0.1 for host debugging.

### Production

```bash
cd deploy
docker compose -f docker-compose.prod.yml up -d
```

Uses Caddy as reverse proxy with automatic HTTPS. Single server deployment (all services on one machine). Estimated ~1.8 GB RAM total.

```
Routing:
  /v1/*            -> gateway:8080
  /mcp             -> mcp-service:8002
  /tools, /tools/* -> mcp-service:8002
  /api/*  /auth/*  -> platform:8001
  /                -> admin-ui static (SPA)
```

## Async Trace Pipeline

The trace pipeline never blocks the request path:

```
Request handler (completions.py)
  └── emit_bg() -> Redis XADD trace.events:{tenant_id} (fire-and-forget)

Background consumer (trace.py, started in ai-service lifespan)
  └── XREADGROUP group=trace-persist, consumer=ai-service
      ├── SCAN for all trace.events:* streams
      ├── Create consumer groups if missing
      ├── Read pending events (batch size 50, block 2s)
      ├── INSERT INTO request_traces (Postgres)
      └── XACK each processed event
```

The request path writes only to Redis Streams. A background asyncio task in ai-service reads from those streams and persists to Postgres. If the consumer falls behind, events accumulate in Redis (bounded by MAXLEN~) and are caught up on the next read cycle.

## A/B Routing

Experiments are stored in the `experiments` table with traffic percentage and variant configurations. Variant assignment uses `MD5(request_id) mod 100` for deterministic, reproducible splits. The MCP `get_experiment_metrics` tool reports per-variant request count, error rate, latency percentiles, and token usage.

## Data Flow Summary

| Step | Service | Action |
|------|---------|--------|
| 1 | Gateway | Authenticate key (SHA-256 lookup in Redis) |
| 2 | Gateway | Check RPM rate limit (atomic Redis counter) |
| 3 | Gateway | Check budget (atomic Lua: tok_used >= tok_limit) |
| 4 | AI Service | Redact PII, check blocked topics |
| 5 | AI Service | Cache lookup (hit -> return cached, skip 6-8) |
| 6 | AI Service | Route to provider (policy + circuit breaker + fallback) |
| 7 | AI Service | Call provider API (stream or JSON) |
| 8 | AI Service | Validate JSON schema, cache store (non-streaming) |
| 9 | Gateway | Relay response to client |
| 10 | Gateway | Settle budget with real token usage (async) |
| 11 | Gateway | Emit trace event to Redis stream (async) |
| 12 | Platform | Dashboard reads traces, refund agent scans for errors |
