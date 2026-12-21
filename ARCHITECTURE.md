# Architecture

## Design Principles

1. **Separation of concerns**: The gateway handles only access control (auth, throttle, budget). All AI work (guardrails, cache, routing, provider calls) lives in ai-service. Admin and observability live in platform.
2. **Multi-tenancy**: One deployment serves all 40 teams. The tenant is the team, identified by API key. Each team has isolated rate limits (per key) and budgets (per team) via separate Redis keys.
3. **No-reservation budget model**: The gateway admits a request if `tok_used + input_estimate < tok_limit`. Settlement (adding real usage) is async after the response completes.
4. **Provider-agnostic routing**: Model name determines provider (gpt-* -> OpenAI, gemini-* -> Gemini). Circuit breaker per provider, automatic fallback on failure.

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
│  2. Redis lookup: apikey:{sha256(key)} -> team_id        │
│  3. Lua admit.lua (atomic):                              │
│     - Team status check (enabled/disabled)               │
│     - RPM rate limit (INCR + EXPIRE per key)             │
│     - Budget check (tok_used + estimate < tok_limit)     │
│  4. Forward to ai-service with internal headers          │
│  5. Relay response (SSE stream or JSON)                  │
│  6. Async: Lua settle.lua (add real usage to budget)     │
│  7. Emit trace event to Redis stream                     │
└─────────────────────┬───────────────────────────────────┘
                      │
         X-Tomato-Team-Id: <team>
         X-Tomato-Request-Id: <uuid>
         X-Tomato-Budget-Remaining-Tokens: <n>
         X-Tomato-Chaos: fail-provider=<name>  (passthrough)
                      │
                      ▼
┌─────────────────────────────────────────────────────────┐
│                 AI SERVICE (Python :8000)                 │
│                                                          │
│  1. Parse request (OpenAI chat completion format)        │
│  2. Guardrails:                                          │
│     - Blocked topic detection (regex patterns)           │
│     - PII redaction (email, phone, Aadhaar, PAN, etc.)   │
│  3. Semantic cache lookup:                               │
│     - Normalize: lowercase + collapse whitespace         │
│     - Key: SHA-256(model + normalized messages)          │
│     - Redis GET -> hit: return cached, skip billing      │
│  4. Provider routing:                                    │
│     - Model name -> provider (gpt-* -> openai, etc.)     │
│     - Chaos header: skip named provider                  │
│     - Circuit breaker: skip open providers               │
│     - Fallback: try remaining providers in order         │
│  5. Provider call (stream or JSON)                       │
│  6. Cache store (non-streaming responses, TTL=300s)      │
│  7. Emit trace event                                     │
└─────────────────────────────────────────────────────────┘
                      │
         ┌────────────┼────────────┐
         ▼            ▼            ▼
    ┌─────────┐ ┌──────────┐ ┌─────────┐
    │ OpenAI  │ │  Gemini  │ │  Mock   │
    │   API   │ │   API    │ │Provider │
    └─────────┘ └──────────┘ └─────────┘
```

## Gateway Internals (Go)

### Request Flow

```
ChatCompletions()
  ├── extractBearer(r) -> token
  ├── readBody(r) -> raw bytes
  ├── parseRequest(raw) -> ChatRequest (model, messages, stream, tools)
  ├── estimateInputTokens(raw) -> len(raw)/4
  ├── limiter.Admit(token, model, estimate)
  │     └── admit.lua (atomic Redis)
  │           ├── HGETALL apikey:{sha256(token)} -> team_id, status
  │           ├── team status != "enabled" -> reject 403
  │           ├── INCR rpm:{key_hash}:{minute} + EXPIRE 60s
  │           │     └── count > rpm_limit -> reject 429
  │           └── HGET bud:{team_id} tok_used
  │                 └── tok_used + estimate > tok_limit -> reject 429
  ├── buildUpstreamRequest(raw, headers)
  │     └── POST http://ai-service:8000/v1/chat/completions
  │           + X-Tomato-Team-Id, X-Tomato-Request-Id, etc.
  ├── relay(upstreamResp, clientWriter)
  │     ├── stream: SSE Copy() line by line, parse usage from [DONE]-1
  │     └── json: io.Copy, parse usage from body
  ├── async go limiter.Settle(team_id, model, usage)
  │     └── settle.lua (atomic Redis)
  │           ├── HGET price:{model} -> in_micro_per_1k, out_micro_per_1k
  │           ├── cost = prompt*in_rate + completion*out_rate
  │           ├── HINCRBY bud:{team_id} tok_used (prompt+completion)
  │           └── HINCRBY bud:{team_id} inr_used_micro cost
  └── async go traceSink.Emit(traceEvent)
        └── XADD trace.events * data {json}
```

### Key Design Decisions

**Lua scripts for atomicity**: `admit.lua` combines key lookup + team status + RPM check + budget check in one Redis round trip. No race conditions between concurrent requests checking the same budget.

**No-reservation model**: We don't reserve tokens upfront because the output length is unknown. Instead: admit if `used + input_estimate < limit`, then settle actual usage after response. A team can slightly overshoot their limit on concurrent requests, but this is acceptable for an internal platform.

**Buffered trace channel**: Trace events go through a Go channel (buffer=4096) with a background goroutine writing to Redis XADD. The hot path never blocks on trace I/O.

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

### Semantic Cache

```
Input: model + messages array
  -> Normalize: lowercase, collapse whitespace
  -> SHA-256 hash
  -> Redis GET cache:{hash}
     Hit:  return cached response (skip provider, skip billing)
     Miss: call provider, then SET cache:{hash} with TTL=300s
```

Cache hits set `X-Tomato-Cache: hit` header. The gateway skips budget settlement when it sees this header.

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
  gpt-*       -> openai
  gemini-*    -> gemini
  mock        -> mock
  auto        -> gpt-4o-mini (default)

Chaos header: X-Tomato-Chaos: fail-provider=mock
  -> skip mock provider, try others

Fallback order: [primary, ...remaining providers]
  -> try each until one succeeds
  -> all fail -> 502 all_providers_failed
```

## Redis Keyspace

```
apikey:{sha256(key)}     HASH  team_id, status, rpm, created_at
team:{team_id}           HASH  name, status, tok_limit, inr_limit_micro, ...
bud:{team_id}            HASH  tok_used, inr_used_micro
rpm:{key_hash}:{minute}  STRING  request count (TTL 60s)
price:{model}            HASH  in_micro_per_1k, out_micro_per_1k
cache:{sha256}           STRING  cached response JSON (TTL 300s)
prompt:{id}              HASH  name, template, version, ...
trace.events             STREAM  request traces (team, model, status, latency, tokens)
refund:processed         SET    trace entry IDs already refunded
refund:log               LIST   refund records (JSON)
```

## Platform Service

### Refund Agent (M8)

Scans `trace.events` for failed requests (status 500, 502) and credits the team's budget back:

1. `POST /api/refunds/scan` reads recent trace events
2. Filters for refundable statuses (500, 502 = provider errors)
3. For each: decrements `bud:{team_id}.tok_used` by the settled tokens
4. Tracks processed events in `refund:processed` set (idempotent)
5. Logs every refund to `refund:log` list

Manual refunds via `POST /api/refunds/{team_id}` for cases the auto-scan doesn't cover.

### Eval Hooks

When `TOMATO_TEST_HOOKS=1`:

- `POST /api/eval/team` - creates a team and issues an API key in one call (for automated testing)
- `GET /api/eval/providers` - lists available providers and their status

## Admin UI

React 18 + TypeScript + Tailwind CSS single-page application.

| Page | Features |
|------|----------|
| Dashboard | Request count, active teams, cache hit rate, error rate, recent traces |
| Teams | List teams, create team, enable/disable |
| Team Detail | Budget usage (progress bar), API key management (issue/revoke), budget reset |
| Pricing | Per-model pricing (INR/1K tokens), set input/output rates |
| Prompts | Create, list, edit with automatic version incrementing |

Served by nginx in production (Docker), Vite dev server locally. API calls proxied to platform service.

## Deployment

### Local Development

```bash
docker compose up -d --build
```

Services communicate over Docker network. Redis on port 6379 (internal), mapped to 16379 on host for debugging.

### Production

```bash
cd deploy
docker compose -f docker-compose.prod.yml up -d
```

Uses Caddy as reverse proxy with automatic HTTPS. Single server deployment (all services on one machine).

## Data Flow Summary

| Step | Service | Action |
|------|---------|--------|
| 1 | Gateway | Authenticate key, check rate limit, check budget |
| 2 | AI Service | Redact PII, check blocked topics |
| 3 | AI Service | Cache lookup (hit -> return cached, skip 4-6) |
| 4 | AI Service | Route to provider (with circuit breaker + fallback) |
| 5 | AI Service | Call provider API (stream or JSON) |
| 6 | AI Service | Cache store (non-streaming only) |
| 7 | Gateway | Relay response to client |
| 8 | Gateway | Settle budget (async, real token usage) |
| 9 | Gateway | Emit trace event to Redis stream |
| 10 | Platform | Dashboard reads traces, refund agent scans for errors |
