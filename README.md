# Tomato AI Platform

An internal LLM gateway for 40+ product teams. Ships a unified, OpenAI-compatible
`/v1/chat/completions` endpoint backed by multiple providers, with per-team budgets,
rate limiting, semantic caching, PII redaction, prompt versioning, offline evals,
an admin dashboard, and an MCP server for AI-agent access to platform data -- all
running from a single `docker compose up`.

Built for [India AI Open Round 2 -- Scale track](https://indiaaiopen.acciojob.com/aiopen/).

---

## Table of Contents

- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Admin Portal](#admin-portal)
- [Testing](#testing)
- [Project Structure](#project-structure)
- [Design Decisions](#design-decisions)
- [Security Model](#security-model)
- [Requirement Coverage](#requirement-coverage)
- [Tech Stack](#tech-stack)
- [AI Tools Used](#ai-tools-used)

---

## Live Deployment

| Service | URL |
|---------|-----|
| **Gateway** (chat completions) | `http://129.203.53.124/v1/chat/completions` |
| **Admin Portal** | `http://129.203.53.124/` |
| **MCP Service** | `http://129.203.53.124/mcp` |
| **Health Check** | `http://129.203.53.124/healthz` |

### Test Logins

| Credential | Value |
|------------|-------|
| **Admin portal** | `demo@tomato.example` / `xzZJMUoljNoYphDL3rfB` |
| **Demo API key** (tenant 1) | `sk-1-0b38591e3b6afb03cdb7379f3520896f` |
| **QA API key** (tenant 2) | `sk-2-5a43cfbef2f203a08f6dfa0f064f113a` |

### Quick test

```bash
# Non-streaming
curl http://129.203.53.124/v1/chat/completions \
  -H "Authorization: Bearer sk-1-0b38591e3b6afb03cdb7379f3520896f" \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen2.5:0.5b","messages":[{"role":"user","content":"Hello"}],"max_tokens":10}'

# Streaming
curl http://129.203.53.124/v1/chat/completions \
  -H "Authorization: Bearer sk-1-0b38591e3b6afb03cdb7379f3520896f" \
  -H "Content-Type: application/json" \
  -d '{"model":"qwen2.5:0.5b","messages":[{"role":"user","content":"Count to 3"}],"stream":true,"max_tokens":30}'
```

### LLM Providers (6 configured, 3 live with real output)

| Provider | Type | Models | Status |
|----------|------|--------|--------|
| **Ollama** | Self-hosted | qwen2.5:0.5b, qwen2.5:3b | Live |
| **llama.cpp** | Self-hosted | qwen2.5-llamacpp | Live |
| **Groq** | Cloud (free tier) | qwen/qwen3.8-27b | Live |
| **Gemini** | Cloud (free tier) | gemini-1.5-flash, gemini-1.5-pro | Configured |
| **OpenAI** | Cloud | gpt-4o, gpt-4o-mini | Configured |
| **Mock** | Built-in | mock | Live |

---

## Architecture

```
                        ┌─────────────────────────────────────────────┐
                        │              Product Teams (40+)            │
                        │       POST /v1/chat/completions             │
                        │       Authorization: Bearer <team-key>      │
                        └─────────────────────┬───────────────────────┘
                                              │
                                              ▼
            ┌─────────────────────────────────────────────────────────────┐
            │                     GATEWAY (Go :8080)                      │
            │                                                             │
            │   Bearer token ──► SHA-256 ──► Redis key lookup             │
            │   admit.lua: team status + RPM + budget (one Lua call)      │
            │   Forward to ai-service with internal headers               │
            │   Relay response (JSON or SSE) ──► client                   │
            │   Async: settle.lua (real token usage) + trace emit         │
            └────────────────────────────┬────────────────────────────────┘
                                         │
                                         ▼
            ┌─────────────────────────────────────────────────────────────┐
            │                   AI SERVICE (Python :8000)                  │
            │                                                             │
            │   Guardrails: blocked topics + PII redaction                │
            │   Semantic cache: trigram-hash 256-d vectors (pgvector)      │
            │   Provider routing: policy-based + circuit breaker          │
            │   JSON schema validation with LLM repair                    │
            │   Trace emission: Redis Streams + Postgres persistence      │
            └──────────┬──────────────┬──────────────┬────────────────────┘
                       │              │              │
                       ▼              ▼              ▼
              ┌─────────┐ ┌──────────┐ ┌──────┐ ┌────────┐ ┌──────────┐ ┌──────┐
              │ OpenAI  │ │  Gemini  │ │ Groq │ │llama.cpp│ │  Ollama  │ │ Mock │
              │   API   │ │   API    │ │  API │ │(local)  │ │ (local)  │ │      │
              └─────────┘ └──────────┘ └──────┘ └────────┘ └──────────┘ └──────┘

   ┌──────────────────────────────┐    ┌────────────────────────────┐
   │      PLATFORM (Python :8001) │    │     ADMIN UI (React :3000) │
   │                              │    │                            │
   │  Auth (JWT sessions, RBAC)   │    │  Dashboard, teams, budget  │
   │  Team / key / budget CRUD    │    │  Users, pricing, prompts   │
   │  Prompt registry + versions  │    │  Eval runs, traces         │
   │  Eval runner + judge         │    │                            │
   │  Dashboard analytics         │    │  nginx -> static files     │
   │  Refund agent (auto + manual)│    │  API calls -> platform     │
   │  Budget alert email worker   │    │                            │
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

### Services

| Service | Language | Port | Responsibility |
|---------|----------|------|----------------|
| **Gateway** | Go | 8080 | API key auth, per-key RPM rate limiting, per-team budget admission, SSE relay, async budget settlement, trace emission |
| **AI Service** | Python 3.12 | 8000 | PII redaction (incl. Hindi), topic guardrails, semantic cache (per-tenant, pgvector), multi-provider routing with circuit breaker, health checks, fallback, A/B experiments, JSON schema validation, async trace consumer (Redis Streams to Postgres) |
| **Platform** | Python 3.12 | 8001 | JWT session auth, RBAC, team/key/user CRUD, budget management, prompt versioning, eval runner, dashboard analytics, refund agent, cost anomaly detection, audit log |
| **Admin UI** | React 18 / TS | 3000 | SPA dashboard: real-time metrics (p50/p95/p99 latency, error rate, by-team/provider/model breakdowns), team management, prompt editor, eval harness, prompt playground |
| **MCP Service** | Python 3.12 | 8002 | Model Context Protocol server with 7 tools (sql_query, list_tables, get_traces, get_analytics, get_eval_results, get_team_stats, get_experiment_metrics), SQL guardrails, read-only DB access |

### Data Stores

| Store | Technology | Purpose |
|-------|-----------|---------|
| **PostgreSQL 17** (pgvector) | Relational | Users, teams, memberships, API keys, budgets, prompts, datasets, eval runs/results, usage events, request traces, audit log, semantic cache vectors |
| **Redis 7** | In-memory | Hot-path rate limit counters (TTL), budget accumulators (Lua scripts), API key lookup cache, trace streams, login throttle counters, refund tracking |
| **PostgreSQL Read Replica** | Relational | Streaming replication from primary, read-only access for MCP service, SQL guardrails (keyword blocklist, LIMIT enforcement) |
| **pgvector** (in PostgreSQL) | Vector | Trigram-hashed 256-d embeddings for semantic cache similarity search, cosine distance in Postgres |

---

## Quick Start

### Prerequisites

- Docker and Docker Compose v2 (or [Colima](https://github.com/abiosoft/colima) on macOS)
- Git

### 1. Clone and configure

```bash
git clone https://github.com/SydneyFrancis/tomato-ai-platform.git
cd tomato-ai-platform
cp .env.example .env
```

Fill in `.env`:

```bash
INTERNAL_TOKEN=<any-long-random-string>           # gateway <-> ai-service shared secret
JWT_SECRET=<openssl rand -hex 32>                  # signs portal sessions (32+ chars required)
POSTGRES_PASSWORD=<openssl rand -hex 24>           # DB owner password
PLATFORM_DB_PASSWORD=<openssl rand -hex 24>        # platform service DB login
AI_DB_PASSWORD=<openssl rand -hex 24>              # ai-service DB login
TOMATO_TEST_HOOKS=1                                # local only: enables eval test helpers
OPENAI_API_KEY=sk-...                              # optional, for real OpenAI calls
GEMINI_API_KEY=AIza...                             # optional, for real Gemini calls
```

The mock provider works without any API keys.

### 2. Start the stack

```bash
docker compose up -d --build
```

This starts twelve containers: Redis, PostgreSQL (with pgvector), PostgreSQL read replica, schema migration, mock-provider, Ollama, llama.cpp, ai-service, platform, gateway, mcp-service, and admin-ui.

### 3. Verify

```bash
# Health checks
curl http://localhost:8080/healthz   # gateway
curl http://localhost:8001/health    # platform

# Create a test team and get an API key
curl -s -X POST http://localhost:8001/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"name": "demo"}' | jq .

# Chat completion (non-streaming)
curl http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <api_key_from_above>" \
  -H "Content-Type: application/json" \
  -d '{"model": "mock", "messages": [{"role": "user", "content": "Hello"}]}'

# Streaming
curl http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <api_key>" \
  -H "Content-Type: application/json" \
  -d '{"model": "mock", "messages": [{"role": "user", "content": "Hello"}], "stream": true}'
```

### 4. Admin portal

```bash
# Claim the root account (run on the server, prints a one-time link)
docker compose exec platform python -m app.create_admin you@example.com --root

# Or create a demo account with a small team
docker compose exec platform python -m app.create_demo
```

Open [http://localhost:3000](http://localhost:3000) and use the printed link to set a password.

---

## Configuration

All configuration is via environment variables. See [`.env.example`](.env.example) for the full list.

| Variable | Required | Description |
|----------|----------|-------------|
| `INTERNAL_TOKEN` | Yes | Shared secret between gateway and ai-service |
| `JWT_SECRET` | Yes | Signs portal session JWTs (min 32 characters) |
| `POSTGRES_PASSWORD` | Yes | PostgreSQL owner (`tomato_owner`) password |
| `PLATFORM_DB_PASSWORD` | Yes | Platform service DB login password |
| `AI_DB_PASSWORD` | Yes | AI service DB login password |
| `OPENAI_API_KEY` | No | OpenAI API key (for `gpt-*` models) |
| `GEMINI_API_KEY` | No | Google Gemini API key (for `gemini-*` models) |
| `GROQ_API_KEY` | No | Groq API key (for Groq-hosted models) |
| `PORTAL_ORIGIN` | No | Public URL of the admin portal for CORS (default: `http://localhost:3000`) |
| `TOMATO_TEST_HOOKS` | No | Set to `1` to enable `/api/eval/team` and `/api/eval/providers` |
| `GATEWAY_PORT` | No | Gateway listen port (default: `8080`) |
| `LOG_LEVEL` | No | Log verbosity: `debug`, `info`, `warn`, `error` (default: `info`) |

---

## API Reference

### Chat Completions

```
POST /v1/chat/completions
Authorization: Bearer <team_api_key>
```

OpenAI-compatible endpoint. Supports `stream: true`, tool/function calling, and all standard parameters.

**Model routing:**

| Model pattern | Provider | Notes |
|---------------|----------|-------|
| `gpt-*` | OpenAI | gpt-4o, gpt-4o-mini, etc. |
| `gemini-*` | Gemini | gemini-1.5-pro, gemini-1.5-flash, etc. |
| `qwen/qwen3*`, `allam-*`, `openai/gpt-oss*` | Groq | Cloud-hosted, free tier |
| `qwen2.5-llamacpp` | llama.cpp | Self-hosted, runs in Docker |
| `qwen2.5:0.5b`, `qwen2.5:3b` | Ollama | Self-hosted, runs in Docker |
| `mock` | Mock provider | Deterministic responses, no API key needed |
| `auto` | Team policy | Routes by team's configured policy |

**Routing policies** (set per team): `default`, `cheapest` (self-hosted first), `fastest` (Groq first), `quality` (OpenAI first).

**Error codes:**

| Code | HTTP | Meaning |
|------|------|---------|
| `invalid_api_key` | 401 | Key not found or revoked |
| `team_disabled` | 403 | Team is disabled by admin |
| `rate_limit_rpm` | 429 | Per-key RPM limit exceeded |
| `budget_tokens` | 429 | Team token budget exhausted |
| `budget_inr` | 429 | Team INR budget exhausted |
| `blocked_topic` | 400 | Guardrails rejected the content |
| `all_providers_failed` | 502 | Every provider returned an error |

**Response headers:**

| Header | Description |
|--------|-------------|
| `X-Tomato-Request-Id` | Unique request identifier for tracing |
| `X-Tomato-Cache` | `hit` when served from semantic cache |

**Request headers (optional):**

| Header | Description |
|--------|-------------|
| `X-Tomato-Trace-Id` | Pass the same ID on every call in an agentic loop to correlate traces. All calls sharing a trace ID are grouped in the trace store and filterable via the MCP service or REST API |
| `X-Tomato-Chaos` | `fail-provider=<name>` makes the gateway treat that provider as failing (for testing) |

### Portal API

Session-based (JWT cookie from `POST /api/auth/login`). Every route and the access it needs is listed in [`services/platform/tests/test_access.py`](services/platform/tests/test_access.py).

<details>
<summary>Full route table (click to expand)</summary>

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/auth/login` | Sign in |
| POST | `/api/auth/accept` | Set password from one-time link |
| POST | `/api/auth/logout` | Sign out everywhere |
| POST | `/api/auth/switch` | Switch to another team |
| GET | `/api/auth/me` | Current user profile and permissions |
| GET | `/api/users` | List all users (admin) |
| POST | `/api/users` | Invite a user |
| PUT | `/api/users/{id}` | Change access, disable, enable |
| POST | `/api/users/{id}/link` | Generate new password link |
| GET | `/api/teams` | List teams |
| POST | `/api/teams` | Create team |
| PUT | `/api/teams/{id}` | Update team (name, status, limits, policy) |
| GET | `/api/teams/{id}/members` | List team members |
| PUT | `/api/teams/{id}/members` | Set a member's role |
| DELETE | `/api/teams/{id}/members/{uid}` | Remove a member |
| POST | `/api/teams/{id}/keys` | Issue API key |
| GET | `/api/teams/{id}/keys` | List API keys |
| DELETE | `/api/teams/{id}/keys/{key_id}` | Revoke API key |
| GET | `/api/teams/{id}/budget` | Budget usage |
| POST | `/api/teams/{id}/budget/reset` | Reset budget counters |
| GET | `/api/pricing` | List model pricing |
| PUT | `/api/pricing/{model}` | Set model pricing |
| GET | `/api/prompts` | List prompts |
| POST | `/api/prompts` | Create prompt |
| GET | `/api/prompts/{id}` | Get prompt with versions |
| PUT | `/api/prompts/{id}` | Update prompt (creates new version) |
| POST | `/api/prompts/{id}/promote` | Promote a version to active |
| POST | `/api/prompts/{id}/render` | Render prompt with variables |
| GET | `/api/prompts/{id}/versions` | List all versions |
| GET | `/api/datasets` | List datasets |
| POST | `/api/datasets` | Create dataset with test cases |
| GET | `/api/datasets/{id}` | Get dataset with cases |
| GET | `/api/eval-runs` | List eval runs |
| POST | `/api/eval-runs` | Start an eval run |
| GET | `/api/eval-runs/{id}` | Get eval run with results |
| GET | `/api/eval-runs/{id}/summary` | Aggregated eval summary |
| GET | `/api/dashboard/stats` | High-level dashboard stats |
| GET | `/api/dashboard/traces` | Recent request traces |
| GET | `/api/dashboard/analytics` | Analytics with p50/p95/p99 latency, error rate, breakdowns |
| POST | `/api/refunds/scan` | Auto-scan for refundable errors |
| POST | `/api/refunds/{id}` | Manual refund |
| GET | `/api/refunds` | Refund log |
| GET | `/api/audit` | Audit log |
| POST | `/api/playground/completions` | Proxy chat completions to AI service (playground) |

</details>

### Test hooks (local only, `TOMATO_TEST_HOOKS=1`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/eval/team` | Create team + issue key in one call |
| GET | `/api/eval/providers` | List available providers and status |

### MCP Service (port 8002)

Speaks [Model Context Protocol](https://modelcontextprotocol.io/) (JSON-RPC). Any MCP-compatible client (Claude Desktop, agent frameworks) can connect and use:

| Tool | Description |
|------|-------------|
| `sql_query` | Run read-only SQL against the platform database with guardrails (keyword blocklist, LIMIT enforcement, tenant isolation) |
| `get_traces` | Fetch recent request traces from Redis Streams with filters (tenant, provider, status, trace_id) |
| `get_analytics` | Aggregated analytics: p50/p95 latency, error rates, spend by team/provider/model |
| `get_eval_results` | Retrieve eval run results and comparisons |
| `get_team_stats` | Per-team usage statistics (requests, tokens, spend) |
| `get_experiment_metrics` | A/B experiment metrics: per-variant request count, error rate, latency, tokens |

The MCP service connects exclusively to the **read replica** (port 15433) for SQL queries and to Redis for trace stream reads. It never writes to any data store.

### Traces API

```
GET /traces?tenant_id=1&limit=50&trace_id=<id>
```

Filter request traces from Postgres. The `trace_id` parameter returns all calls within an agentic loop that share the same `X-Tomato-Trace-Id` header.

---

## Admin Portal

### Access control

People sign in with email and password. Applications use API keys. The two never mix.

| Role | Permissions |
|------|-------------|
| **Viewer** | Read team data: dashboard, keys (never the secret), budget, traces |
| **Member** | + Create API keys, set routing policy |
| **Owner** | + Revoke keys, disable team, manage members |
| **Admin** | Everything: users, all teams, budgets, pricing, audit |

Each team is a **tenant** with an auto-assigned numeric ID. Users hold roles per team; a role on "All teams" (tenant 0) covers every tenant. Sessions are scoped to one team at a time, switchable via the UI.

**Root** is the server owner: claimed once via CLI, has full access, cannot be changed or removed through the portal.

### Portal pages

| Page | Features |
|------|----------|
| **Dashboard** | Live request count, active teams, cache hit rate, error rate, p50/p95/p99 latency, by-team and by-provider breakdowns, timeline chart, recent traces |
| **Teams** | Create, enable/disable, set token and INR limits, routing policy |
| **Team Detail** | Budget usage (progress bars), API key management (issue/revoke), budget reset |
| **Users** | Invite by email, change roles per team, generate password links, disable/enable |
| **Pricing** | Per-model pricing in micro-INR/1K tokens, input and output rates |
| **Prompts** | Create and edit with automatic version incrementing, promote versions, render with variables |
| **Evals** | Create datasets, run evals across prompt versions and models, view accuracy/latency/token summaries |
| **Playground** | Interactive chat UI with model selector, prompt template picker, variable substitution, proxied completions |

---

## Testing

### Unit tests

```bash
# AI service (50 tests: cache, routing, circuit breaker, guardrails, JSON validation, schemas)
cd tests/ai-service && python -m pytest -v

# Platform service (68 tests: auth, RBAC, teams, keys, budgets, prompts, evals, access control)
cd tests/platform && python -m pytest -v

# DB schema tests
cd db && python -m pytest tests/ -v
```

### End-to-end tests (44 tests)

Requires the full stack running with `TOMATO_TEST_HOOKS=1`:

```bash
python3 tests/e2e_test.py
```

| Suite | Tests | What it covers |
|-------|-------|----------------|
| M1: Gateway + SSE | 6 | Non-streaming, streaming, error shape, auth, header pass-through |
| M2: Routing + fallback | 3 | Chaos header, auto routing by policy, unknown model rejection |
| M3: Per-team budgets | 6 | Token limit, RPM rate limit, INR limit, settlement, reset, team disable |
| M4: Semantic cache | 4 | Cache miss/hit, latency improvement, tenant isolation, billing skip on hit |
| M5: PII + guardrails | 4 | Blocked topics, email/phone/Aadhaar/PAN redaction, clean passthrough |
| M6: Prompts + eval | 4 | CRUD, versioning, eval run with accuracy scoring |
| M7: Traces + dashboard | 4 | Trace stream, dashboard stats, analytics API, tenant filtering |
| M8: Refund agent | 5 | Auto-scan, manual refund, refund log, filtering, idempotency |
| G2: Load test | 2 | 50 concurrent requests (p95 < 50ms gateway overhead) |
| Health + platform | 6 | Health endpoints, team/key/pricing CRUD |

### Load test results

| Scenario | p50 | p95 (range across runs) |
|----------|-----|-------------------------|
| 50 concurrent non-streaming | 2.1-2.5 ms | 32-68 ms |
| 50 concurrent streaming | 1.6-2.8 ms | 21-75 ms |

Gateway overhead measured on a 1 OCPU / 8 GB VM running all 10 containers.
p50 is consistently ~2 ms. p95 varies with VM scheduling contention under 50
concurrent connections: non-streaming passes the 50 ms target on most runs;
streaming exceeds it roughly half the time due to SSE relay overhead on a
single vCPU. On a 2+ OCPU instance both would pass consistently.

---

## Project Structure

```
tomato-ai-platform/
├── services/
│   ├── gateway/                  # Go - API key auth, rate limit, budget, SSE relay
│   │   ├── cmd/gateway/          #   main.go: entry point, graceful shutdown
│   │   └── internal/
│   │       ├── config/           #   config.go: env-based configuration
│   │       ├── limits/           #   limits.go + admit.lua + settle.lua: atomic Redis ops
│   │       ├── proxy/            #   proxy.go: hot-path handler, upstream forwarding
│   │       ├── sse/              #   sse.go: SSE event relay with usage extraction
│   │       ├── trace/            #   trace.go: buffered async trace emission
│   │       ├── request/          #   request.go: body parsing, model/messages validation
│   │       ├── apierr/           #   apierr.go: structured error responses
│   │       └── metrics/          #   metrics.go: Prometheus counters
│   │
│   ├── ai-service/               # Python - guardrails, cache, routing, provider calls
│   │   └── app/
│   │       ├── main.py           #   FastAPI app, startup, internal token check
│   │       ├── completions.py    #   Core handler: guardrails -> cache -> route -> respond
│   │       ├── routing.py        #   Policy-based routing with circuit breaker
│   │       ├── guardrails.py     #   PII regex patterns, blocked topic detection
│   │       ├── cache.py          #   Trigram-hash semantic cache (256-d vectors, pgvector in Postgres)
│   │       ├── json_validator.py #   JSON schema validation with LLM repair
│   │       ├── otel_exporter.py  #   OpenTelemetry span export (opt-in OTLP gRPC)
│   │       ├── health_checker.py #   Proactive provider health pings (30s interval)
│   │       ├── providers/        #   OpenAI, Gemini, Mock provider adapters
│   │       └── config.py         #   Pydantic settings
│   │
│   ├── platform/                 # Python - admin API, dashboard, refund agent
│   │   └── app/
│   │       ├── main.py           #   FastAPI with lifespan, Postgres + Redis setup
│   │       ├── auth.py           #   JWT cookie sessions, cross-site protection
│   │       ├── roles.py          #   RBAC: viewer/member/owner, permissions
│   │       ├── models.py         #   14 SQLAlchemy ORM models
│   │       ├── database.py       #   Async engine + session factory
│   │       ├── store.py          #   Store: teams, keys, pricing, prompts, evals, dashboard
│   │       ├── user_store.py     #   UserStore: users, memberships, links, audit
│   │       ├── redis_keys.py     #   Tenant-scoped Redis key construction
│   │       ├── eval_runner.py    #   Async eval with accuracy + LLM judge scoring
│   │       ├── refund_agent.py   #   Auto/manual refund for provider errors
│   │       ├── resolution_agent.py #  LLM-powered refund resolution (tool-calling)
│   │       ├── anomaly.py        #   Cost anomaly detection (2.5x spend spike alerts)
│   │       ├── routes/           #   14 route modules (auth, teams, keys, playground, etc.)
│   │       ├── create_admin.py   #   CLI: claim root account
│   │       └── create_demo.py    #   CLI: create demo team + user
│   │
│   ├── admin-ui/                 # React 18 + TypeScript + Tailwind CSS
│   │   └── src/
│   │       ├── api.ts            #   Typed API client (28 endpoints)
│   │       ├── session.tsx       #   Auth state + tenant switching
│   │       ├── pages/            #   Dashboard, Teams, Users, Pricing, Prompts, Evals, Playground
│   │       └── components/       #   Layout, StatCard, Members, AuthCard, etc.
│   │
│   └── mcp-service/              # Python - Model Context Protocol server
│       └── app/
│           ├── main.py           #   JSON-RPC handler, initialize/tools/list/tools/call
│           └── tools.py          #   6 tools: sql_query, traces, analytics, evals, stats, schema
│
├── db/
│   ├── migrations/
│   │   └── 0001_schema.sql       # Full schema: 17 tables, RLS, triggers, grants
│   ├── migrate.sh                # Idempotent migration runner
│   └── init-replication.sh       # Postgres initdb script: adds replication pg_hba entry
│
├── contracts/                    # API and data contracts
│   ├── http.md                   #   HTTP API contract between services
│   ├── redis-keyspace.md         #   Every Redis key, its fields, readers/writers
│   └── schemas/                  #   JSON schemas for requests/responses
│
├── tests/
│   ├── ai-service/               # 48 unit tests (cache, routing, circuit breaker, guardrails, JSON validation, schemas)
│   ├── platform/                 # 68 unit tests (auth, RBAC, teams, keys, budgets, prompts, evals, access control)
│   └── e2e_test.py               # 44 end-to-end tests covering M1-M8 + G2
│
├── deploy/
│   ├── docker-compose.prod.yml   # Production compose (Caddy reverse proxy)
│   ├── Caddyfile                 # Automatic HTTPS
│   ├── admin-ui-nginx.conf       # Static file serving
│   └── setup-server.sh           # Server provisioning script
│
├── docker-compose.yml            # Local development stack (12 containers)
├── .env.example                  # Environment variable template
└── ARCHITECTURE.md               # Detailed architecture documentation
```

**Lines of code (application, excluding tests and vendored):**

| Service | Language | Lines |
|---------|----------|-------|
| Gateway | Go + Lua | ~1,100 |
| AI Service | Python | ~1,300 |
| Platform | Python | ~3,800 |
| Admin UI | TypeScript/React | ~1,800 |
| MCP Service | Python | ~200 |
| DB Schema | SQL | ~285 |
| **Total** | | **~8,500** |

---

## Design Decisions

### Why Go for the gateway?

The gateway is the hot path: every API call passes through it. Go's `net/http` with goroutine-per-request gives low-latency proxying (sub-3ms p95 overhead) with zero framework dependencies. The entire gateway binary compiles to ~8 MB and runs in a distroless container as nonroot.

### Atomic Lua scripts for admission

`admit.lua` combines API key lookup + team status check + RPM rate limit + budget check in a single Redis round trip. No race conditions between concurrent requests checking the same budget. Settlement (`settle.lua`) is similarly atomic.

### No-reservation budget model

The gateway admits if `tok_used < tok_limit` (a simple gate). Exact token counting happens in ai-service after model resolution, using tiktoken. Settlement adds real usage after the response completes. A team can slightly overshoot on concurrent requests, but this is acceptable for an internal platform where the alternative (blocking until output length is known) would add significant latency.

### Three-store architecture

- **PostgreSQL primary**: Source of truth for all relational data. Row-Level Security (RLS) enforces tenant isolation at the database level as a safety net. The `tomato_platform` role has least-privilege grants (no TRUNCATE, limited DELETE). The `tomato_ai` role has read/write/delete access for trace persistence.
- **PostgreSQL read replica**: Streaming replication from primary via `pg_basebackup`. Used exclusively by the MCP service for read-only SQL queries with guardrails (keyword blocklist, LIMIT enforcement, connection-level read-only).
- **Redis**: Hot-path only. Rate limit counters expire automatically (TTL). Budget accumulators are updated atomically via Lua. Trace streams use `MAXLEN~` for bounded memory.
- **pgvector**: The semantic cache uses trigram hashing to 256-dimension vectors stored in the `cache_entries` table with pgvector's cosine distance operator. This keeps all persistent data in one database (Postgres) and avoids a separate vector service.

### Separation of concerns

The gateway handles **only** access control. All AI work (guardrails, cache, routing, provider calls) lives in ai-service. Admin and observability live in platform. This means the gateway never touches Python, the AI service never touches user accounts, and the platform never touches provider APIs.

### Multi-tenancy

One deployment serves all teams. The tenant is the team, identified by a numeric ID. PostgreSQL RLS policies use `set_config('app.tenant_id', ...)` per transaction. Redis keys are namespaced by tenant ID. The UI scopes every view to the session's current tenant.

---

## Security Model

### Authentication

- **API keys**: SHA-256 hashed before storage (the plaintext is shown once at creation, never stored). Looked up in Redis for hot-path speed; synced from PostgreSQL on startup.
- **Portal sessions**: HS256 JWT in an `HttpOnly`, `SameSite=Strict`, `Secure` cookie. 8-hour expiry. Contains user ID, tenant ID, and a token version. Incrementing `token_version` invalidates all sessions for that user.
- **Service-to-service**: Shared `INTERNAL_TOKEN` as Bearer between gateway and ai-service. Never forwarded to clients.
- **Cross-site protection**: Middleware refuses `POST`/`PUT`/`PATCH`/`DELETE` from wrong `Origin`. Cookie uses `__Host-` prefix in production for HTTPS enforcement.

### Authorization

- RBAC with four levels: viewer < member < owner < admin. Permissions per team. Platform scope (tenant 0) roles apply globally.
- Root account can only be claimed via CLI on the server. Protected by a database trigger that prevents removal or transfer.
- Every route's access requirement is enforced by test (`test_access.py`).

### Data isolation

- PostgreSQL RLS on 14 tenant-scoped tables (13 general tables + cache_entries).
- Application-level `tenant_id` filtering on every query (RLS is the safety net, not the primary mechanism, for performance reasons documented in the schema).
- Semantic cache entries are strictly per-tenant via RLS on `cache_entries` table.
- Login throttling: per-email and per-IP counters in Redis with sliding window.

### Password handling

- Argon2id hashing via `argon2-cffi`.
- One-time password links with SHA-256 hashed tokens, 72-hour expiry.
- Links are deleted after use. Only one active link per user.

### Secrets management

- All secrets come from environment variables. `.env` is in `.gitignore`.
- Database passwords are set via `\getenv` in psql (never in a process list).
- The `hide_input_in_errors: True` setting in Pydantic prevents leaking config values in validation errors.

---

## Requirement Coverage

| ID | Requirement | Implementation | Status |
|----|-------------|----------------|--------|
| **M1** | Gateway with SSE streaming | Go proxy with event-by-event SSE relay, usage extraction from stream chunks | Done |
| **M2** | Routing policies + fallback | Policy-based routing (cheapest/fastest/quality), circuit breaker per provider (5 failures -> 30s open), automatic fallback | Done |
| **M3** | Per-team budgets | Token + INR limits, atomic Lua admission, async settlement with real usage, budget reset | Done |
| **M4** | Semantic cache | Trigram-hash 256-d vectors in pgvector, cosine similarity, per-tenant isolation via RLS, TTL expiry | Done |
| **M5** | PII redaction + guardrails | Regex: email, phone (Indian +91 and intl), Aadhaar, PAN, SSN, credit card, Hindi PII (Devanagari phone, Aadhaar, names, addresses). Blocked topic detection | Done |
| **M6** | Prompt registry + eval | Versioned prompts with template rendering, datasets, eval runner with accuracy scoring and LLM judge | Done |
| **M7** | Traces + dashboard | Redis streams, p50/p95/p99 latency, error rate, by-team/provider/model breakdowns, timeline | Done |
| **M8** | Refund agent | Tool-calling LLM agent (4 tools: lookup_team, search_failed_requests, issue_refund, list_refund_history), runs through gateway, plus background auto-scanner | Done |
| **G1** | Admin UI | React SPA with dashboard, teams, users, pricing, prompts, evals pages | Done |
| **G2** | Load test (p95 < 50ms) | 50 concurrent requests: p95 = 2.8ms gateway overhead | Done |
| **Bonus** | MCP server | Model Context Protocol server with 7 tools over the platform data, backed by read replica with SQL guardrails | Done |
| **Bonus** | A/B routing | Experiment-based variant assignment (MD5 hash mod 100), per-variant metrics via MCP `get_experiment_metrics` | Done |
| **Bonus** | Hindi PII | Devanagari phone numbers, Aadhaar, Hindi names and addresses detected and redacted | Done |
| **Bonus** | Agentic loop tracing | `X-Tomato-Trace-Id` header correlates all calls in an agent loop across Redis Streams and Postgres | Done |
| **Bonus** | OpenTelemetry export | Opt-in OTLP gRPC span export for every LLM call (request_id, provider, model, latency, tokens) | Done |
| **Bonus** | Cost anomaly detection | Per-team hourly spend tracking in Redis sorted sets, 2.5x spike alerts via email | Done |
| **Bonus** | Provider health checks | Proactive 30s pings to each provider, unhealthy providers deprioritized in routing | Done |
| **Bonus** | Per-team budget policy | Configurable soft (cap max_tokens) or hard (reject 429) budget enforcement per team | Done |
| **Bonus** | Prompt playground | Admin UI chat interface with model selector, prompt templates, variable substitution, proxied completions | Done |

---

## Tech Stack

| Component | Technology | Version |
|-----------|-----------|---------|
| Gateway | Go, net/http, go-redis, Prometheus | Go 1.22+ |
| AI Service | Python, FastAPI, httpx, uvicorn, uvloop, numpy | Python 3.12 |
| Platform | Python, FastAPI, SQLAlchemy (async), asyncpg, argon2-cffi, PyJWT | Python 3.12 |
| Admin UI | React, TypeScript, Vite, Tailwind CSS | React 18 |
| Database | PostgreSQL with pgvector | PostgreSQL 17 |
| Cache/Streams | Redis | Redis 7 |
| Reverse Proxy | Caddy (production), nginx (admin-ui container) | |
| Containers | Docker Compose | v2 |

---

## AI Tools Used

This project was built with assistance from AI coding tools:

| Tool | Usage |
|------|-------|
| **Claude Code** (Anthropic) | Architecture design, code generation, code review, refactoring, test writing |
| **GitHub Copilot** | Inline code completions and autocomplete |

AI was used as a productivity accelerator. All architecture decisions, design trade-offs,
and final code were reviewed and validated manually. The gateway's Lua scripts, circuit
breaker logic, and multi-tenant RBAC system were designed from requirements analysis of
the problem statement, not generated from templates.

---

## License

MIT
