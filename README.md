# Tomato AI Platform

An internal LLM gateway for 40+ product teams. Ships a unified, OpenAI-compatible
`/v1/chat/completions` endpoint backed by multiple providers, with per-team budgets,
rate limiting, semantic caching, PII redaction, prompt versioning, offline evals,
an admin dashboard, and an MCP server for AI-agent access to platform data -- all
running from a single `docker compose up`.

---

## Table of Contents

- [Architecture](#architecture)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [API Reference](#api-reference)
- [Admin Portal](#admin-portal)
- [Testing](#testing)
- [Project Structure](#project-structure)
- [Data Model](#data-model)
- [Design Decisions](#design-decisions)
- [Behaviour During Outages](#behaviour-during-outages)
- [Security Model](#security-model)
- [Known Limitations](#known-limitations)
- [Tech Stack](#tech-stack)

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
  -d '{"model":"gemini-flash-lite-latest","messages":[{"role":"user","content":"Hello"}],"max_tokens":10}'

# Streaming
curl http://129.203.53.124/v1/chat/completions \
  -H "Authorization: Bearer sk-1-0b38591e3b6afb03cdb7379f3520896f" \
  -H "Content-Type: application/json" \
  -d '{"model":"gemini-flash-lite-latest","messages":[{"role":"user","content":"Count to 3"}],"stream":true,"max_tokens":30}'
```

### Run the reference agent

The refund agent is a small [LangGraph](https://langchain-ai.github.io/langgraph/) graph: a model step and a tools step
that take turns. It looks up orders with its tools and explains what the refund policy says. Every model call goes through
the gateway, so it is limited, charged and traced like any other. Sign in with the demo account above, then ask:

```bash
curl -s -c cookies.txt http://129.203.53.124/api/auth/login -H "Content-Type: application/json" \
  -d '{"email":"<demo email>","password":"<demo password>"}'

curl -s -b cookies.txt http://129.203.53.124/api/agent/chat -H "Content-Type: application/json" \
  -d '{"tenant_id":1,"message":"Does order ORD-1003 qualify for a refund?"}'
```

The answer lists the tools it used and a `trace_id` that all its model calls share. Orders `ORD-1001` to `ORD-1008`
exist. The demo account can ask, but only an admin can have the agent issue a refund.

### LLM Providers

Status is what answered on the live server on 26 Dec 2026, one request per model name.

| Provider | Type | Models | Status |
|----------|------|--------|--------|
| **llama.cpp** | Self-hosted | qwen2.5:0.5b | Live |
| **Groq** | Cloud (free tier) | qwen/qwen3.8-27b | Live |
| **Gemini** | Cloud (free tier) | gemini-flash-lite-latest, gemini-flash-latest, gemini-3.5-flash-lite | Live |
| **OpenAI** | Cloud | gpt-4o, gpt-4o-mini | No valid key on the server: the next provider answers |
| **Mock** | Built-in | any | Last fallback; the model name `mock` is answered by Gemini |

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

### Services

| Service | Language | Port | Responsibility |
|---------|----------|------|----------------|
| **Gateway** | Go | 8080 | API key auth, per-key RPM rate limiting, per-team budget admission, SSE relay, async budget settlement, trace emission |
| **AI Service** | Python 3.12 | 8000 | PII redaction (incl. Hindi), topic guardrails, checks on answers and running streams, semantic cache (per-tenant, pgvector), multi-provider routing with circuit breaker, health checks, fallback, A/B experiments, JSON schema validation, async trace consumer (Redis Streams to Postgres), OpenTelemetry export |
| **Platform** | Python 3.12 | 8001 | JWT session auth, RBAC, team/key/user CRUD, budget management, prompt versioning, eval runner, dashboard analytics, usage ledger, refund agent, cost anomaly detection, audit log |
| **Admin UI** | React 18 / TS | 3000 | SPA dashboard: real-time metrics (p50/p95/p99 latency, error rate, by-team/provider/model breakdowns), team management, prompt editor, eval harness, prompt playground |
| **MCP Service** | Python 3.12 | 8002 | Model Context Protocol server with 8 tools (sql_query, nl_to_sql, list_tables, get_traces, get_analytics, get_eval_results, get_team_stats, get_experiment_metrics), SQL guardrails, read-only DB access |
| **Jaeger** | v1 all-in-one | 16686 | Shows the OpenTelemetry spans of ai-service, one per request. Only on the server itself, because it has no login |

### Data Stores

| Store | Technology | Purpose |
|-------|-----------|---------|
| **PostgreSQL 17** (pgvector) | Relational | Users, teams, memberships, API keys, budgets, prompts, datasets, eval runs/results, usage events, request traces, audit log, semantic cache vectors |
| **Redis 7** | In-memory | Rate limits, budget counters (Lua scripts), API key lookup, circuit breaker state, streams (traces, charges, alerts), login throttling, refund tracking |
| **PostgreSQL Read Replica** | Relational | Streaming replication from primary, read-only access for MCP service, SQL guardrails (keyword blocklist, LIMIT enforcement) |
| **pgvector** (in PostgreSQL) | Vector | Semantic cache: one entry per question, with a trigram-hashed 256-d embedding of its wording |

---

## Quick Start

### Prerequisites

- Docker and Docker Compose v2 (or [Colima](https://github.com/abiosoft/colima) on macOS)
- Git

### 1. Clone and configure

```bash
git clone https://github.com/SydneyFrancis/tomato-ai-platform.git
cd tomato-ai-platform
cp .env.example .env && chmod 600 .env
```

Fill in `.env`:

```bash
INTERNAL_TOKEN=<openssl rand -hex 32>              # shared by the internal services
JWT_SECRET=<openssl rand -hex 32>                  # signs portal sessions (32+ chars required)
POSTGRES_PASSWORD=<openssl rand -hex 24>           # DB owner password
PLATFORM_DB_PASSWORD=<openssl rand -hex 24>        # platform service DB login
AI_DB_PASSWORD=<openssl rand -hex 24>              # ai-service DB login
READONLY_DB_PASSWORD=<openssl rand -hex 24>        # mcp-service DB login
REPLICATOR_PASSWORD=<openssl rand -hex 24>         # read replica streaming login
TOMATO_TEST_HOOKS=true                             # local only: enables eval test helpers
OPENAI_API_KEY=sk-...                              # optional, for real OpenAI calls
GEMINI_API_KEY=AIza...                             # optional, for real Gemini calls
```

No API key is needed: without one, llama.cpp answers, and the mock provider is the last fallback.
Set `DEFAULT_PROVIDER=mock` to get mock replies without downloading a model.

Caddy needs a certificate in `certs/` (git-ignored). For local use:

```bash
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=localhost" \
  -keyout certs/server.key -out certs/server.crt
```

### 2. Start the stack

```bash
docker compose up -d --build
```

This starts thirteen containers: Redis, PostgreSQL (with pgvector), PostgreSQL read replica, database setup (runs once and exits), mock-provider, llama.cpp, ai-service, platform, gateway, mcp-service, admin-ui, Jaeger, and Caddy. On its first start llama.cpp downloads its model (about 470 MB); until that is done, other providers answer.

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

All configuration is via environment variables. Nothing secret is in the repository:

| What | Where it lives |
|------|----------------|
| Secrets | `.env` on the machine that runs the stack, never committed. No defaults: compose and the services stop with a message when one is missing |
| Settings and toggles | The same `.env`. Defaults are in `docker-compose.yml` and in each service's `config` module |
| Settings a team can change (limits, policies, blocked topics, prices, experiments) | Postgres, through the portal |
| Fixed values (time windows, thresholds, prefixes) | Named constants in the code |

[`.env.example`](.env.example) has the full list, grouped the same way.

| Variable | Required | Description |
|----------|----------|-------------|
| `INTERNAL_TOKEN` | Yes | Shared secret of the internal services, and the Bearer token of the MCP service |
| `JWT_SECRET` | Yes | Signs portal session JWTs (min 32 characters) |
| `POSTGRES_PASSWORD` | Yes | PostgreSQL owner (`tomato_owner`) password |
| `PLATFORM_DB_PASSWORD` | Yes | Platform service DB login password |
| `AI_DB_PASSWORD` | Yes | AI service DB login password |
| `READONLY_DB_PASSWORD` | Yes | MCP service DB login password (read replica) |
| `REPLICATOR_PASSWORD` | Yes | Streaming replication login password |
| `DEFAULT_PROVIDER` | No | Provider for model names no rule matches (default: `gemini`; if it has no key, the next configured provider answers) |
| `OPENAI_API_KEY` | No | OpenAI API key (for `gpt-*` models) |
| `GEMINI_API_KEY` | No | Google Gemini API key (for `gemini-*` models) |
| `GROQ_API_KEY` | No | Groq API key (for Groq-hosted models) |
| `CACHE_ENABLED`, `GUARDRAILS_ENABLED` | No | Turn the semantic cache or the guardrails off (default: `true`) |
| `OTEL_ENABLED` | No | Send a span for every request to Jaeger (default: `true`) |
| `AI_WORKERS` | No | ai-service processes (default: `4`). Each has up to 5 database connections; keep the total below `max_connections` |
| `AGENT_API_KEY` | No | Team API key the refund agent uses to call the gateway. Without it `/api/agent/chat` returns 503 |
| `PORTAL_ORIGIN` | No | Exact browser address of the admin portal. Changes sent from any other origin get a 403 (default: `http://localhost:3000`) |
| `COOKIE_SECURE` | No | `true` once the portal is on HTTPS (default: `false`) |
| `TOMATO_TEST_HOOKS` | No | Set to `true` to enable `/api/eval/team` and `/api/eval/providers` |
| `GATEWAY_PORT` | No | Host port mapped to the gateway (default: `8080`) |
| `LOG_LEVEL` | No | Log verbosity: `debug`, `info`, `warn`, `error` (default: `info`) |

---

## API Reference

### Chat Completions

```
POST /v1/chat/completions
Authorization: Bearer <team_api_key>
```

OpenAI-compatible endpoint. Supports `stream: true` and tool/function calling. Parameters passed on to the provider: `max_tokens`, `temperature`, `top_p`, `n`, `stop`, `tools`, `tool_choice`, `response_format`. Others are dropped.

**Model routing** (team policy `default`; the name is matched by prefix):

| Model pattern | Provider | Notes |
|---------------|----------|-------|
| `gpt-4*`, `gpt-3.5-turbo*` | OpenAI | gpt-4o, gpt-4o-mini, etc. |
| `gemini-*` | Gemini | Through its OpenAI-compatible endpoint, like every provider |
| `qwen/qwen3*`, `allam-2*`, `openai/gpt-oss*` | Groq | Cloud-hosted, free tier |
| `qwen2.5*` | llama.cpp | Self-hosted, runs in Docker. It has one model, Qwen2.5-0.5B as `qwen2.5:0.5b`, whatever name is asked for |
| `auto` | OpenAI | Becomes `gpt-4o-mini`; a team policy other than `default` then picks the provider order |
| Anything else, including `mock` | `DEFAULT_PROVIDER` | Gemini unless changed |

A provider that is used as a fallback gets a model name it serves. The mock provider has no name rule. It is reached as the last fallback, with a policy, or by setting `DEFAULT_PROVIDER`.

**Routing policies** (set per team): `default`, `cheapest` (free tiers, then self-hosted, then paid), `fastest` (Groq first), `quality` (OpenAI first). With any policy except `default`, the policy order decides the provider even when the model name is known.

**Error codes:**

| Code | HTTP | Meaning |
|------|------|---------|
| `invalid_request` | 400 | Body is not valid JSON, or `model` / `messages` is missing |
| `invalid_api_key` | 401 | Key missing, not found or revoked |
| `team_disabled` | 403 | Team is disabled by admin |
| `rate_limit_rpm` | 429 | Per-key RPM limit exceeded |
| `budget_tokens` | 429 | Team token budget exhausted (a limit of 0 means no budget), input larger than what is left, or `max_tokens` does not fit under a `hard` policy |
| `budget_inr` | 429 | Team INR budget exhausted |
| `blocked_topic` | 451 | Guardrails rejected the content |
| `request_too_large` | 413 | Body above 32 MB |
| `all_providers_failed` | 502 | Every provider returned an error |
| `upstream_unavailable` | 502 | ai-service unreachable |
| `limits_unavailable` | 503 | Redis unavailable; the gateway fails closed |

**Response headers:**

| Header | Description |
|--------|-------------|
| `X-Request-Id` | Unique request identifier for tracing |
| `X-Tomato-Gateway-Ms` | Time spent in the gateway before forwarding |
| `X-Tomato-Provider` | Provider that answered, or `cache` |
| `X-Tomato-Cache` | `hit` when served from semantic cache, else `miss` |

**Request headers (optional):**

| Header | Description |
|--------|-------------|
| `X-Tomato-Trace-Id` | Pass the same ID on every call in an agentic loop to correlate traces. All calls sharing a trace ID are grouped in the trace store and filterable via the MCP service or REST API |
| `X-Tomato-Chaos` | `fail-provider=<name>` treats that provider as failing (for testing) |
| `X-Tomato-Cache` | `off` skips the semantic cache for this request |

### Portal API

Session-based (JWT cookie from `POST /api/auth/login`). Every route and the access it needs is listed in [`tests/platform/test_access.py`](tests/platform/test_access.py).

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
| GET | `/api/users/{id}/keys` | Active API keys the user created |
| GET | `/api/teams` | List teams |
| POST | `/api/teams` | Create team |
| GET | `/api/teams/{id}` | Get one team |
| PUT | `/api/teams/{id}` | Update team (status, limits, routing policy, budget policy) |
| GET | `/api/teams/{id}/members` | List team members |
| PUT | `/api/teams/{id}/members` | Set a member's role |
| DELETE | `/api/teams/{id}/members/{uid}` | Remove a member |
| POST | `/api/teams/{id}/keys` | Issue API key |
| GET | `/api/teams/{id}/keys` | List API keys |
| DELETE | `/api/teams/{id}/keys/{key_id}` | Revoke API key |
| GET | `/api/teams/{id}/budget` | Budget usage |
| POST | `/api/teams/{id}/budget/reset` | Reset budget counters |
| GET, POST | `/api/teams/{id}/experiments` | List or create A/B experiments |
| GET, PATCH | `/api/teams/{id}/experiments/{eid}` | Read or update an experiment |
| GET | `/api/teams/{id}/experiments/{eid}/metrics` | Per-variant metrics |
| GET | `/api/pricing` | List model pricing |
| PUT | `/api/pricing/{model}` | Set model pricing |
| GET | `/api/prompts` | List prompts |
| POST | `/api/prompts` | Create prompt |
| GET | `/api/prompts/{id}` | Get prompt with versions |
| PUT | `/api/prompts/{id}` | Update prompt (creates new version) |
| POST | `/api/prompts/{id}/promote` | Promote a version to active |
| POST | `/api/prompts/{id}/render` | Render prompt with variables |
| GET | `/api/prompts/{id}/versions` | List all versions |
| GET | `/api/prompts/{id}/versions/{n}` | Get one version |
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
| POST | `/api/refunds/scan` | Auto-scan for refundable errors (admins only) |
| POST | `/api/refunds/{id}` | Manual refund (admins only) |
| GET | `/api/refunds` | Refund log |
| GET | `/api/refunds/{id}` | Refund log of one team |
| POST | `/api/agent/chat` | Refund agent: `{"message", "tenant_id"}`. Needs write access to the team; only admins can have it issue refunds. All its model calls share the `trace_id` in the answer |
| GET | `/api/audit` | Audit log |
| POST | `/api/playground/completions` | Chat completions for the playground, as the session's team |

</details>

### Test hooks (only when `TOMATO_TEST_HOOKS=true`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/eval/team` | Create team + issue key in one call |
| GET | `/api/eval/providers` | Fixed list of provider names (accepted by the chaos header) and example models |

### MCP Service (port 8002)

Speaks [Model Context Protocol](https://modelcontextprotocol.io/) (JSON-RPC over `POST /mcp`, protocol version 2024-11-05), plus plain REST on `/tools`. Every call needs `Authorization: Bearer <INTERNAL_TOKEN>`:

| Tool | Description |
|------|-------------|
| `sql_query` | Run read-only SQL against the platform database with guardrails (keyword blocklist, LIMIT enforcement, optional tenant scope) |
| `nl_to_sql` | Turns a question into SQL with Groq's Qwen model, then runs it with the same guardrails as `sql_query` |
| `list_tables` | All public tables with their columns |
| `get_traces` | Fetch recent request traces from Redis Streams with filters (tenant, provider, status, trace_id) |
| `get_analytics` | p50/p95/p99 latency, error rate, request counts by model and provider |
| `get_eval_results` | Retrieve eval run results and comparisons |
| `get_team_stats` | One team's limits, tokens used, INR used and trace count |
| `get_experiment_metrics` | A/B experiment metrics: per-variant request count, error rate, latency, tokens |

The MCP service connects exclusively to the **read replica** (port 15433) for SQL queries and to Redis for trace stream reads. It never writes to any data store.

### Traces API (ai-service, internal)

```
GET /traces?tenant_id=1&limit=50&trace_id=<id>
```

Filter request traces from Postgres. Needs the `X-Tomato-Internal-Token` header and is not routed publicly. The `trace_id` parameter returns all calls within an agentic loop that share the same `X-Tomato-Trace-Id` header.

---

## Admin Portal

### Access control

People sign in with email and password. Applications use API keys. The two never mix.

| Role | Permissions |
|------|-------------|
| **Viewer** | Read team data: dashboard, keys (never the secret), budget, traces |
| **Member** | + Create API keys, set routing and budget policy, edit prompts, datasets and evals |
| **Owner** | + Revoke keys, disable team, manage members and experiments |
| **Admin** | Everything: users, all teams, budgets, pricing, audit |

Each team is a **tenant** with an auto-assigned numeric ID. Users hold roles per team; a role on "All teams" (tenant 0) covers every tenant. Sessions are scoped to one team at a time, switchable via the UI.

**Root** is the server owner: claimed once via CLI, has full access, cannot be changed or removed through the portal.

### Portal pages

| Page | Features |
|------|----------|
| **Dashboard** | Request count, p50/p95 latency, error rate, total spend, by-team and by-provider breakdowns, timeline chart, recent traces |
| **Teams** | Create, enable/disable, set token and INR limits, routing policy |
| **Team Detail** | Budget usage and reset, routing and budget policy, API key management (issue/revoke), members |
| **Users** | Invite by email, change roles per team, generate password links, disable/enable |
| **Pricing** | Per-model pricing in micro-INR/1K tokens, input and output rates |
| **Prompts** | Create and edit with automatic version incrementing, promote versions, render with variables |
| **Evals** | Create datasets, run evals across prompt versions and models, view accuracy/latency/token summaries |
| **Experiments** | Create A/B experiments between two models, pause and activate them |
| **Playground** | Interactive chat UI with model selector, prompt template picker, variable substitution, proxied completions |

---

## Testing

```bash
pip install -r services/<service>/requirements.txt -r tests/requirements.txt

# Throwaway databases for the tests that need them: TEST_POSTGRES=localhost:55432, TEST_REDIS_URL=redis://localhost:56379/15
docker run -d --name tomato-test-redis -p 56379:6379 redis:7-alpine
docker run -d --name tomato-test-db -p 55432:5432 -v ./db:/db:ro -e POSTGRES_USER=tomato_owner -e POSTGRES_DB=tomato \
  -e POSTGRES_PASSWORD=localdev -e PGPASSWORD=localdev -e DATABASE_ADMIN_URL=postgresql://tomato_owner@localhost/tomato \
  -e PLATFORM_DB_PASSWORD=localdev -e AI_DB_PASSWORD=localdev -e READONLY_DB_PASSWORD=localdev \
  -e REPLICATOR_PASSWORD=localdev pgvector/pgvector:pg17
sleep 5 && docker exec tomato-test-db sh /db/init.sh
```

| Suite | Command | Needs | Tests | Coverage |
|-------|---------|-------|-------|----------|
| ai-service | `python -m pytest tests/ai-service` | nothing | 111 | 98% |
| platform | `TEST_POSTGRES=host:port python -m pytest tests/platform` | Postgres; **empties its tables** | 156 | 94% |
| mcp-service | `TEST_POSTGRES=host:port python -m pytest tests/mcp-service` | Postgres, only reads | 15 | 91% |
| Database schema | `DATABASE_ADMIN_URL=... python -m pytest db/tests` | Postgres; leaves rows behind | 26 | row-level security, grants, ledger trigger |
| Gateway | `TEST_REDIS_URL=redis://host:port/15 go test -race ./...` | Redis; **empties that database and number 14** | 49 | 87% |
| Mock provider | `go test ./...` | nothing | 13 | 68% |
| End to end | `python -m pytest tests/e2e_test.py` | the running stack with `TOMATO_TEST_HOOKS=true` | 27 | every public API, 50 parallel requests |

Without `TEST_POSTGRES` or `TEST_REDIS_URL` the tests that need them are skipped. Never point them at a database you
want to keep. CI (`.github/workflows/ci.yml`) runs everything except the end-to-end suite.

### Load test results

Time a request spends in the gateway itself, 50 requests at once:

| Where | Request | p50 | p95 |
|-------|---------|-----|-----|
| Live server, 1 OCPU (2 threads) / 8 GB, all services on it | JSON | 2.9-5.4 ms | 7.8-19.2 ms |
| Live server, 1 OCPU (2 threads) / 8 GB, all services on it | Streaming | 2.4-3.2 ms | 6.4-14.1 ms |
| Laptop, Docker with 4 CPUs, mock provider | JSON | 0.3-0.5 ms | 1.5-5.0 ms |
| Laptop, Docker with 4 CPUs, mock provider | Streaming | 0.1-0.3 ms | 0.3-1.1 ms |

The live numbers are the range of three rounds each on 26 Dec 2026, called over the internet with a cached answer, so
the small model on the same server does not take the CPU. With 200 requests at once on the laptop, the whole answer took p50 0.2 s and p95 0.3-0.4 s at
about 500 requests per second.

---

## Project Structure

```
tomato-ai-platform/
├── services/
│   ├── gateway/                  # Go: API keys, rate limit, budget, relay
│   │   ├── cmd/gateway/          #   Entry point, graceful shutdown
│   │   └── internal/
│   │       ├── limits/           #   admit.lua and settle.lua: atomic Redis operations
│   │       ├── proxy/            #   Request handler, forwarding to ai-service
│   │       ├── sse/              #   Event relay that also reads the token usage
│   │       ├── trace/            #   Traces of requests the gateway refuses
│   │       └── apierr/ config/ metrics/ request/
│   ├── ai-service/app/           # Python: everything between a request and a provider
│   │   ├── completions.py        #   The request flow: guardrails, cache, routing, fallback, trace
│   │   ├── routing.py            #   Provider order by model name and policy
│   │   ├── providers/            #   Provider client, circuit breaker, provider rate limit
│   │   ├── cache.py              #   Semantic cache
│   │   ├── sse.py                #   Stream to answer, and cached answer to stream
│   │   ├── guardrails.py         #   PII redaction, blocked topics
│   │   ├── json_validator.py     #   Checks the answer against a JSON schema
│   │   ├── ab_router.py          #   A/B experiments
│   │   ├── trace.py              #   Trace events, and the worker that stores them
│   │   ├── database.py           #   Pool, tenant sessions, deadlines
│   │   └── health_checker.py otel_exporter.py tokens.py schemas.py config.py main.py
│   ├── platform/app/             # Python: portal API and background workers
│   │   ├── routes/               #   One module per resource
│   │   ├── stores/               #   All SQL, one store per subject: teams, keys, prompts, evals, users, ...
│   │   ├── auth.py roles.py deps.py # Sessions, permissions
│   │   ├── streams.py ledger.py alerts.py anomaly.py # Workers: charges, budget emails, spend spikes
│   │   ├── eval_runner.py analytics.py
│   │   ├── refund_agent.py resolution_agent.py agent_tools.py
│   │   └── create_admin.py create_demo.py # Command line tools
│   ├── mcp-service/app/          # Python: MCP server, read only. tools.py: each tool is a function under @tool
│   ├── admin-ui/src/             # React, TypeScript, Tailwind CSS
│   └── mock-provider/            # Go: predictable provider for tests
├── db/
│   ├── schema.sql                # Complete database schema: tables, RLS, GRANTs, seed data
│   ├── init.sh                   # Creates the service logins and applies the schema
│   └── tests/
├── tests/                        # One folder per Python service, and e2e_test.py
├── Caddyfile                     # Public routes, TLS from certs/
└── docker-compose.yml            # The full stack: 12 services, plus db init which runs once
```

---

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

---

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
2. **May differ**: capitals, punctuation, and openings or endings such as "Hi, could you tell me ... Thanks!". An
   embedding similarity of at least 0.6 has to confirm the match.

This gives fewer hits than pure similarity, and no answers to a different question. A hit costs no budget. Clients can
send `X-Tomato-Cache: off` where every answer should be new.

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

---

## Behaviour During Outages

| What fails | What happens |
|------------|--------------|
| A provider | The next one answers, also for streams until the first piece of text is sent |
| All providers | `502 all_providers_failed` |
| Postgres is down | Completions keep working without cache and experiments. Traces and charges wait in Redis and are saved later. The portal does not work |
| Postgres does not answer | The same, after at most 1 s for each of the two lookups |
| Redis | `503 limits_unavailable`: without budgets and limits no request is let through |
| Redis lost its data | Teams, keys, prices and budget totals are restored from Postgres when platform starts |

---

## Security Model

### Authentication

- **API keys**: SHA-256 hashed before storage (the plaintext is shown once at creation, never stored). Looked up in Redis for hot-path speed; synced from PostgreSQL on startup.
- **Portal sessions**: HS256 JWT in an `HttpOnly`, `SameSite=Strict`, `Secure` cookie. 8-hour expiry. Contains user ID, tenant ID, and a token version. Incrementing `token_version` invalidates all sessions for that user.
- **Service-to-service**: Shared `INTERNAL_TOKEN`, sent as `X-Tomato-Internal-Token` from gateway and platform to ai-service, and as a Bearer token to mcp-service. Never forwarded to clients.
- **Cross-site protection**: Middleware refuses `POST`/`PUT`/`PATCH`/`DELETE` from wrong `Origin`. The cookie is `Secure` with a `__Host-` prefix unless `TOMATO_COOKIE_SECURE=false`, which the root `docker-compose.yml` sets because the portal is also served over plain HTTP.

### Authorization

- RBAC with four levels: viewer < member < owner < admin. Permissions per team. Platform scope (tenant 0) roles apply globally.
- Root account can only be claimed via CLI on the server. Protected by a database trigger that prevents removal or transfer.
- Every route's access requirement is enforced by test (`test_access.py`).

### Data isolation

- PostgreSQL Row-Level Security on all 16 tenant-owned tables. A session that sets no tenant sees nothing.
- Every query also filters by `tenant_id` itself; the schema explains why (index use).
- Each service has its own database login with only the rights it needs.
- Semantic cache entries are strictly per-tenant via RLS on `cache_entries` table.
- Login throttling: per-email and per-IP counters in Redis, 15 minutes each.

### Password handling

- Argon2id hashing via `argon2-cffi`.
- One-time password links with SHA-256 hashed tokens, 72-hour expiry.
- Links are deleted after use. Only one active link per user.

### Secrets management

- All secrets come from environment variables, and `.env` is in `.gitignore`. None has a default: a service does not start without the ones it needs.
- The internal token is compared in constant time.
- Database passwords are set via `\getenv` in psql (never in a process list).
- The `hide_input_in_errors: True` setting in Pydantic prevents leaking config values in validation errors.

---

## Known Limitations

- **Streamed answers** are not redacted or checked against a JSON schema, because the text is already on its way. Harmful text is noticed every 10 chunks and ends the stream, so its first words can get through.
- **Hindi personal data** is found by rules: phone and Aadhaar numbers, names after a title such as श्री, and addresses. A name without a title is not found.
- **The self-hosted model** is small, so that it is quick enough on one CPU thread. It is a backup for when no cloud provider can answer, and less accurate than they are.
- **Database changes**: `db/schema.sql` is applied to an empty database only. Changes to an existing one are made by hand.
- **A stream that breaks after it started** ends early, without an error event. It is traced as a 500.
- **Schema repair**: the answer gets one repair attempt. If it is still invalid it is returned with status 200, and it is not cached.
- **The semantic cache** recognises the same question in slightly different wording, not a real paraphrase. That would need an embedding model plus a second check of the match.
- **Rate limits** count per clock minute, so a key can use two minutes' worth around the turn of a minute.
- **Playground** requests run as the team but do not use its budget or rate limit.
- **Traces** in Postgres are kept forever, and there is no scheduled backup.
- **One server**: every service runs once, so a restart of Redis or of the gateway is a short interruption.

---

## Tech Stack

| Component | Technology | Version |
|-----------|-----------|---------|
| Gateway | Go, net/http, go-redis, Prometheus | Go 1.26 |
| AI Service | Python, FastAPI, httpx, uvicorn, uvloop, numpy | Python 3.12 |
| Platform | Python, FastAPI, SQLAlchemy (async), asyncpg, argon2-cffi, PyJWT, LangGraph | Python 3.12 |
| Admin UI | React, TypeScript, Vite, Tailwind CSS | React 18 |
| Database | PostgreSQL with pgvector | PostgreSQL 17 |
| Cache/Streams | Redis | Redis 7 |
| Reverse Proxy | Caddy, nginx (admin-ui container) | |
| Containers | Docker Compose | v2 |

---

## License

MIT
