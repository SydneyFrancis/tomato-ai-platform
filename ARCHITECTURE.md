# Architecture

How the platform is built, and why. Setup, API and operation are in the [README](README.md).

- [Overview](#overview)
- [The path of a request](#the-path-of-a-request)
- [Circuit breaker](#circuit-breaker)
- [Traces and charges](#traces-and-charges)
- [Data Model](#data-model)
- [Design Decisions](#design-decisions)
- [Behaviour During Outages](#behaviour-during-outages)
- [Scaling to ten times the traffic](#scaling-to-ten-times-the-traffic)

## Overview

```
                        ┌─────────────────────────────────────────────┐
                        │              Product Teams (40+)            │
                        │       POST /v1/chat/completions             │
                        │       Authorization: Bearer <team-key>      │
                        └─────────────────────┬───────────────────────┘
                                              │
                                              ▼
            ┌─────────────────────────────────────────────────────────────┐
            │               CADDY (reverse proxy :80, :443)               │
            │                                                             │
            │   The only public entry: TLS, security headers, routing     │
            │   /v1/*, /healthz ──► gateway      /api/* ──► platform      │
            │   /mcp, /tools/*  ──► mcp-service  the rest ──► admin-ui    │
            └────────────────────────────┬────────────────────────────────┘
                                         │
                                         ▼
            ┌─────────────────────────────────────────────────────────────┐
            │                     GATEWAY (Go :8080)                      │
            │                                                             │
            │   Bearer token ──► SHA-256 ──► Redis key lookup             │
            │   admit.lua: team status + RPM + budget (one Lua call)      │
            │   Forward to ai-service with internal headers               │
            │   Relay response (JSON or SSE) ──► client                   │
            │   Async: settle.lua (real usage, ledger event) + trace      │
            └────────────────────────────┬────────────────────────────────┘
                                         │
                                         ▼
            ┌─────────────────────────────────────────────────────────────┐
            │                   AI SERVICE (Python :8000)                  │
            │                                                             │
            │   Guardrails: blocked topics + PII redaction                │
            │   Semantic cache: exact facts + similar wording (pgvector)   │
            │   Provider routing: policy-based + circuit breaker          │
            │   JSON schema validation with LLM repair                    │
            │   Trace emission: Redis Streams + Postgres persistence      │
            └──────────┬──────────────┬──────────────┬────────────────────┘
                       │              │              │
                       ▼              ▼              ▼
        ┌───────────┐ ┌───────────┐ ┌───────────┐ ┌───────────┐ ┌───────────┐
        │   OpenAI  │ │   Gemini  │ │    Groq   │ │ llama.cpp │ │    Mock   │
        │    API    │ │    API    │ │    API    │ │  (local)  │ │           │
        └───────────┘ └───────────┘ └───────────┘ └───────────┘ └───────────┘

   ┌──────────────────────────────┐    ┌────────────────────────────┐
   │      PLATFORM (Python :8001) │    │     ADMIN UI (React :3000) │
   │                              │    │                            │
   │  Auth (JWT sessions, RBAC)   │    │  Dashboard, teams, budget  │
   │  Team / key / budget CRUD    │    │  Users, pricing, prompts   │
   │  Prompt registry + versions  │    │  Eval runs, traces         │
   │  Eval runner + judge         │    │                            │
   │  Dashboard analytics         │    │  nginx -> static files     │
   │  Refund agent (auto + manual)│    │  API calls -> platform     │
   │  Workers: ledger, alerts     │    │                            │
   └──────────────────────────────┘    └────────────────────────────┘

   ┌──────────────────────────────┐    ┌────────────────────────────┐
   │   MCP SERVICE (Python :8002) │    │   POSTGRES READ REPLICA    │
   │                              │    │          (:15433)           │
   │  Model Context Protocol API  │    │  Streaming replication     │
   │  Tools: sql_query, traces,   │    │  from primary              │
   │    analytics, eval results,  │    │  Read-only for MCP service │
   │    team stats, schema        │    │                            │
   │  SQL guardrails + validation │    │                            │
   └──────────────────────────────┘    └────────────────────────────┘
```

Caddy is a ready-made reverse proxy in its own container, configured in the [Caddyfile](Caddyfile). It decides only where a
request goes. The gateway only decides who may send a request and what it costs. ai-service does everything that has to do with the
content of a request. platform is the control plane: it is not needed to answer a request that is already allowed.

## The path of a request

```mermaid
sequenceDiagram
    participant C as Client
    participant E as Caddy
    participant G as Gateway
    participant R as Redis
    participant A as ai-service
    participant P as Postgres
    participant M as Provider
    C->>E: POST /v1/chat/completions
    E->>G: the same request, without TLS
    G->>R: admit.lua: key, team, requests per minute, budget
    R-->>G: allowed, tokens left, policies
    G->>A: request with internal headers
    A->>P: experiment and blocked topics of the team
    Note over A: blocked topic: 451<br/>personal data removed<br/>input tokens counted
    A->>P: similar question in the cache of this team?
    alt cache hit
        P-->>A: stored answer
    else miss
        A->>M: first healthy provider of the policy
        M-->>A: answer, or the next provider after an error
    end
    A-->>G: JSON or stream
    G-->>E: JSON or stream
    E-->>C: JSON or stream
    Note over G,A: The hot path ends here. The rest never delays an answer.
    G-)R: settle.lua: real usage and ledger entry, release.lua: reservation
    A-)R: trace event
    A-)P: answer into the cache
```

The hot path ends when the last byte is sent. Budget totals, traces, the ledger and cache entries are written
afterwards, in the background.

## Circuit breaker

Each provider has one breaker. Its state is in Redis, so all ai-service processes share it.

| State | Meaning | Leaves it when |
|-------|---------|----------------|
| Closed | Requests go through. Failures in a row are counted, a success sets the count to 0 | 5 failures: open |
| Open | The provider is skipped | After 30 s: half open |
| Half open | One trial request is let through | It succeeds: closed. It fails: open again |

5xx, timeouts and connection errors count as failures. A 429 does not: it is retried once if the
provider asks for at most 2 s, then the next provider is asked. Answers such as 400 or 422 do not count either, because the provider works and refused that one request.

## Traces and charges

Both go through Redis Streams, so a slow or stopped Postgres does not hold up a request.

- **Traces**: ai-service adds one event per request to `trace.events:<team>`: route, provider, model, tokens, cost,
  latency, cache hit, fallback. The gateway adds the requests it refuses. The dashboard reads the stream. A worker in
  ai-service copies the events of ai-service to `request_traces`, and deletes them after `TRACE_RETENTION_DAYS`.
- **Charges**: `settle.lua` adds usage to the team's totals and to `usage.events` in one step. A worker in platform
  copies it to `usage_events`, once per request.
- **Alerts**: crossing 80% or 100% of the INR budget, and unusual spending, go to their own streams and become emails when a mail server is set.

## Data Model

```mermaid
erDiagram
    tenants ||--o{ tenant_members : has
    users ||--o{ tenant_members : "has a role in"
    users ||--o{ user_links : "sets a password with"
    tenants ||--o{ api_keys : owns
    tenants ||--o{ usage_events : "is charged by"
    api_keys |o--o{ usage_events : caused
    tenants ||--o| budgets : "has totals in"
    tenants ||--o{ prompts : owns
    prompts ||--|{ prompt_versions : "has, one is active"
    prompts ||--o{ datasets : "is tested by"
    datasets ||--o{ dataset_cases : contains
    datasets ||--o{ eval_runs : "is run in"
    eval_runs ||--o{ eval_results : produces
    tenants ||--o{ ab_experiments : runs
    tenants ||--o{ request_traces : "is traced in"
    tenants ||--o{ cache_entries : "reuses answers from"
    tenants ||--o{ audit_events : "is audited in"
    tenants ||--o{ mock_orders : "sells (demo)"
```

`model_prices` and `server_meta` stand alone. Every tenant-owned table has `tenant_id` first in its primary key, and
foreign keys include it, so a row cannot point at another tenant's row. `usage_events` is append-only; a trigger keeps
`budgets` as its running total. Traces have a B-tree on `(tenant_id, created_at)` for the dashboard, a BRIN index on
time, and partial indexes for experiments and trace ids.

## Design Decisions

### Patterns

| Pattern | Where |
|---------|-------|
| API gateway | One entry point for keys, limits and budgets, in front of all providers |
| Control plane / data plane | platform writes settings to Postgres and copies them to Redis; the gateway only reads Redis |
| Adapter | `OpenAIProvider`: every provider speaks the OpenAI format, so one client serves all of them |
| Strategy | Routing policies, each a ranking of the providers: `default`, `cheapest`, `fastest`, `quality` |
| Circuit breaker, retry, fallback | A provider that fails 5 times is skipped for 30 s, then gets one trial request. The state is in Redis, so all processes share it |
| Cache-aside | Semantic cache in ai-service |
| Repository | `platform/app/stores`: one store per subject (teams, keys, prompts, ...) holds all SQL of the portal |
| Template method | `CachedStore`: a store whose rows the gateway reads from Redis must say how to `sync()` them |
| Registry | `@tool` in mcp-service: a tool's name, schema and function are declared in one place |
| Producer / consumer | Redis Streams between requests and slow work: traces, charges, alerts |
| Dependency injection | `Services.create()` builds everything once; FastAPI `Depends` gives each route only the stores it uses |

### Why Go for the gateway?

Every API call passes through it. One goroutine per request relays thousands of open streams cheaply, and the binary
has no framework and runs in a distroless container as nonroot.

### Atomic Lua scripts

`admit.lua` checks the key, the team, the rate limit and the budget in one Redis call, so parallel requests cannot race
each other. `settle.lua` adds the real usage and, in the same step, writes the charge to the `usage.events` stream. The
ledger worker saves it in Postgres, once per request id even if it is delivered twice.

### Reservation of budget

`admit.lua` also reserves a rough estimate of the input, so that parallel requests count against each other before any
of them is charged. `release.lua` gives it back when the request ends, however it ends. Reservations live in their own
Redis key, which expires after 15 minutes without requests, so a crash of the gateway cannot block a team for good.
ai-service then counts the input tokens exactly and caps `max_tokens` (`soft` policy) or refuses (`hard`). Parallel
requests can still overshoot a little, because the length of an answer is not known in advance.

### Semantic cache: when may two prompts share an answer?

Similarity alone is not safe: "offer for Asha, who spent Rs 1200" and "offer for Ravi, who spent Rs 9800" are over 90%
similar and need different answers. So the cache compares in two steps:

1. **Must be identical**: team, model, parameters, tools, all earlier messages, and every meaningful word of the last
   message, including names, amounts, dates and "not". These go into a hash.
2. **May differ**: capitals, punctuation, openings or endings such as "Hi, could you tell me ... Thanks!", and the way
   to ask for an explanation: "What is X", "Explain X", "Tell me about X". An embedding similarity of at least 0.6 has to confirm the match.

This gives fewer hits than pure similarity, and no answers to a different question. A hit costs no budget. Clients can
send `X-Tomato-Cache: off` where every answer should be new.

### One public entry

Only Caddy listens on public ports. All other services are published on the server's own loopback address at most, so
the gateway, the portal and the MCP service share one address, one certificate and one set of security headers.

- **Certificate**: Caddy requests it from Let's Encrypt for `PUBLIC_HOST`, a domain or an IP address, and renews it by
  itself. For `localhost`, or while Let's Encrypt cannot be reached, it issues its own. The volume `caddy-data` keeps it.
- **HTTP and HTTPS** both answer, so API clients can use either.
- **No business rules**: keys, budgets and limits are checked in the gateway, sessions and roles in platform. So Caddy
  can be replaced by a cloud load balancer without a change in the services.

### Concurrency and connection pools

- **Gateway**: goroutines. Traces and settlement run after the response, with a bounded buffer and a graceful shutdown.
- **Python services**: `asyncio`, one event loop per process. ai-service runs 4 processes. Slow work (cache writes,
  traces) runs in background tasks.
- **Postgres**: 4 x 5 connections for ai-service and 10 for platform, without overflow, so at most 30 of 50. Under
  load a request waits for a free connection instead of failing on `max_connections`. mcp-service uses the replica.
- **Kept-alive connections**: each server keeps an idle connection longer than its caller does, so a request is never
  sent on a connection that is just being closed.

### Multi-tenancy

A tenant is a team, identified by a number; 0 stands for all teams. Every database session is opened for one tenant,
and Row-Level Security hides the rows of all others. Queries still filter by `tenant_id` themselves: the policy is the
safety net. Redis keys contain the tenant number.

### Trade-offs

| Choice | Why | What it costs |
|--------|--------|----------|
| Gateway in Go, the rest in Python | Little overhead on every request; the AI libraries of Python | Two languages, one more network hop |
| Budget checked before, charged after | No waiting, and the charge matches the provider's token count | Parallel requests can overshoot a little |
| Refuse requests when Redis is down | No unlimited spending | Redis must be up |
| Meaningful words must match in the cache | Never the answer to a different question | Fewer hits than with similarity alone |
| Text hashing as embedding | No model call and no cost per lookup | It compares wording, so the exact match above decides about meaning |
| Streams run through a small window | A phone number that arrives in pieces is still removed, and harmful text stops before any of it is sent | The text arrives about 80 characters later |
| Answers with a JSON schema are checked before they are sent, also as streams | The client never gets JSON that does not match | Such a stream arrives in one piece |
| Redis Streams as queue | No extra system to run | Streams are shortened, so a very long outage loses the oldest events |
| One server with Docker Compose | Simple, cheap, the same on a laptop | High availability would need a second server |

## Behaviour During Outages

| What fails | What happens |
|------------|--------------|
| A provider | The next one answers, also for streams until the first piece of text is sent |
| All providers | `502 all_providers_failed` |
| Postgres is down | Completions keep working without cache and experiments. Traces and charges wait in Redis and are saved later. The portal is back as soon as Postgres is |
| Postgres does not answer | The same, after at most 1 s for each of the two lookups |
| Redis | `503 limits_unavailable`: without budgets and limits no request is let through |
| Redis lost its data | Teams, keys, prices and budget totals are restored from Postgres when platform starts |

## Scaling to ten times the traffic

The parts that need attention, in the order in which they reach their limit:

1. **Provider rate limits.** The free tiers allow few requests per minute. The router then falls back until only the
   self-hosted model is left, which answers one request at a time. Paid tiers or more providers come first.
2. **CPU of the one server.** ai-service needs the most (redaction, token counting, parsing streams). It keeps no state,
   so more copies on more servers work without changes.
3. **Postgres connections.** Every ai-service process has 5. More copies need a pooler such as PgBouncer.
4. **Redis.** One instance does all limits. A command takes microseconds, so this comes much later. Keys contain the
   team, so they can be spread over a cluster after the scripts get all their keys as arguments.
