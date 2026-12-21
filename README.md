# Tomato AI Platform

An internal LLM gateway platform designed for 40+ product teams. Provides a unified OpenAI-compatible API with multi-provider routing, per-team budgets, semantic caching, PII redaction, and an admin dashboard.

Built for [India AI Open Round 2 (Scale track)](https://indiaaiopen.acciojob.com/aiopen/).

## Architecture

```
                    ┌─────────────┐
   Product Teams ──>│   Gateway   │──> Authentication, Rate Limiting, Budget Check
   (40+ teams)     │    (Go)     │
                    └──────┬──────┘
                           │
                    ┌──────▼──────┐
                    │ AI Service  │──> Guardrails, Cache, Routing, Provider Calls
                    │  (Python)   │
                    └──────┬──────┘
                           │
              ┌────────────┼────────────┐
              ▼            ▼            ▼
         ┌────────┐  ┌─────────┐  ┌─────────┐
         │ OpenAI │  │ Gemini  │  │  Mock   │
         └────────┘  └─────────┘  └─────────┘

   ┌──────────────┐    ┌───────────┐
   │   Platform   │    │  Admin UI │
   │   (Python)   │    │  (React)  │
   └──────────────┘    └───────────┘
```

**Four services, one Redis:**

| Service | Language | Port | Responsibility |
|---------|----------|------|----------------|
| **Gateway** | Go | 8080 | Auth, rate limiting, budget admission, SSE relay, trace emit |
| **AI Service** | Python | 8000 | PII redaction, semantic cache, routing, circuit breaker, provider calls |
| **Platform** | Python | 8001 | Team/key CRUD, budgets, pricing, prompts, dashboard, traces, refund agent |
| **Admin UI** | React/TS | 3000 | Dashboard, team management, budget monitoring, pricing, prompt editor |

All backed by a single **Redis** instance (key-value store, streams, rate limit counters).

## Quick Start

### Prerequisites

- Docker & Docker Compose (or Colima on macOS)
- Git

### 1. Clone and configure

```bash
git clone https://github.com/SydneyFrancis/tomato-ai-platform.git
cd tomato-ai-platform
```

Create a `.env` file:

```bash
INTERNAL_TOKEN=your-random-internal-token
OPENAI_API_KEY=sk-...        # optional, for real OpenAI calls
GEMINI_API_KEY=AIza...       # optional, for real Gemini calls
```

The mock provider works out of the box with no API keys.

### 2. Start the stack

```bash
docker compose up -d --build
```

This starts: Redis, mock-provider, ai-service, platform, gateway, admin-ui.

### 3. Verify

```bash
# Health checks
curl http://localhost:8080/healthz   # gateway
curl http://localhost:8001/health    # platform

# Create a test team
curl -X POST http://localhost:8001/api/eval/team \
  -H "Content-Type: application/json" \
  -d '{"team_id": "demo"}'

# Use the returned API key
curl http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <api_key>" \
  -H "Content-Type: application/json" \
  -d '{"model": "mock", "messages": [{"role": "user", "content": "Hello"}]}'
```

### 4. Admin UI

Open [http://localhost:3000](http://localhost:3000) in your browser. Default admin token: `admin`.

## API Contract

### `POST /v1/chat/completions`

OpenAI-compatible endpoint. Supports `stream: true` and tool calling.

```bash
curl http://localhost:8080/v1/chat/completions \
  -H "Authorization: Bearer <team_api_key>" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "gpt-4o-mini",
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": true
  }'
```

**Headers:**
- `Authorization: Bearer <key>` - Team API key (required)
- `X-Tomato-Chaos: fail-provider=<name>` - Chaos testing: force a provider to fail

**Models:**
- `gpt-*` routes to OpenAI
- `gemini-*` routes to Gemini
- `mock` routes to the mock provider (deterministic, no API key needed)
- `auto` routes by team policy (defaults to `gpt-4o-mini`)

**Error codes:** `invalid_api_key` (401), `team_disabled` (403), `rate_limit_rpm` (429), `budget_tokens` (429), `budget_inr` (429), `invalid_request` (400), `all_providers_failed` (502).

### Platform Admin API

All admin endpoints require `Authorization: Bearer <admin_token>`.

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/teams` | Create team |
| GET | `/api/teams` | List teams |
| PUT | `/api/teams/{id}` | Update team (enable/disable) |
| POST | `/api/teams/{id}/keys` | Issue API key |
| GET | `/api/teams/{id}/keys` | List keys |
| DELETE | `/api/teams/{id}/keys/{hash}` | Revoke key |
| GET | `/api/teams/{id}/budget` | Get budget usage |
| POST | `/api/teams/{id}/budget/reset` | Reset budget |
| PUT | `/api/pricing/{model}` | Set model pricing |
| GET | `/api/pricing` | List pricing |
| POST | `/api/prompts` | Create prompt |
| GET | `/api/prompts/{id}` | Get prompt |
| PUT | `/api/prompts/{id}` | Update prompt (versions) |
| GET | `/api/dashboard/stats` | Dashboard statistics |
| GET | `/api/dashboard/traces` | Recent traces |
| POST | `/api/refunds/scan` | Auto-scan for refundable errors |
| POST | `/api/refunds/{team_id}` | Manual refund |
| GET | `/api/refunds` | Refund log |

### Test Hooks (enabled with `TOMATO_TEST_HOOKS=1`)

| Method | Path | Description |
|--------|------|-------------|
| POST | `/api/eval/team` | Create team + issue key in one call |
| GET | `/api/eval/providers` | List available providers |

## Testing

### Unit tests

```bash
# AI service (23 tests)
cd services/ai-service && python -m pytest tests/ -v

# Platform service (14 tests)
cd services/platform && python -m pytest tests/ -v
```

### End-to-end tests (44 tests)

Requires the full stack running with `TOMATO_TEST_HOOKS=1`:

```bash
python3 tests/e2e_test.py
```

Covers all mandatory requirements (M1-M8) and the G2 load test:

| Suite | Tests | Coverage |
|-------|-------|----------|
| M1: Gateway + SSE | 6 | Non-streaming, streaming, error shape, auth |
| M2: Routing + fallback | 3 | Chaos header, auto routing, unknown model |
| M3: Per-team budgets | 6 | Token limit, RPM, INR limit, settlement, reset, disable |
| M4: Semantic cache | 4 | Miss/hit, latency, isolation, billing skip |
| M5: PII + guardrails | 4 | Blocked topics, email/phone redaction, passthrough |
| M6: Prompts + eval | 4 | CRUD, versioning, eval endpoints |
| M7: Traces + dashboard | 4 | Stream events, stats, API, filtering |
| M8: Refund agent | 5 | Auto-scan, manual refund, log, filtering, idempotency |
| G2: Load test | 2 | 50 concurrent (p95 < 5ms gateway overhead) |
| Health + platform | 6 | Health checks, team/key/pricing CRUD |

### Load test results

- 50 concurrent non-streaming: **p50=0.3ms, p95=2.2ms, p99=3.4ms** gateway overhead
- 50 concurrent streaming: **p50=0.2ms, p95=2.8ms** gateway overhead
- Both well under the 50ms p95 requirement

## Requirement Coverage

| ID | Requirement | Status |
|----|-------------|--------|
| M1 | Gateway with SSE streaming | Done |
| M2 | Routing policies with fallback / circuit breaker | Done |
| M3 | Per-team budgets (token + INR) | Done |
| M4 | Semantic cache | Done |
| M5 | PII redaction + guardrails | Done |
| M6 | Prompt registry + eval hooks | Done |
| M7 | Traces + dashboard | Done |
| M8 | Refund agent | Done |
| G1 | Admin UI | Done |
| G2 | Load test (p95 < 50ms) | Done (p95 < 3ms) |

## Project Structure

```
tomato-ai-platform/
├── services/
│   ├── gateway/          # Go - auth, rate limit, budget, SSE relay
│   │   ├── cmd/gateway/  # Entry point
│   │   └── internal/     # proxy, limits, trace, sse, config, metrics
│   ├── ai-service/       # Python - guardrails, cache, routing, providers
│   │   ├── app/          # FastAPI application
│   │   └── tests/        # Unit tests (23)
│   ├── platform/         # Python - admin API, dashboard, refund agent
│   │   ├── app/          # FastAPI application
│   │   └── tests/        # Unit tests (14)
│   └── admin-ui/         # React + TypeScript + Tailwind
│       └── src/          # Components, pages, API client
├── contracts/            # HTTP + Redis keyspace contracts
├── tests/                # E2E test suite (44 tests)
├── deploy/               # Production compose, Caddyfile, setup script
└── docker-compose.yml    # Local development stack
```

## Tech Stack

| Component | Technology |
|-----------|-----------|
| Gateway | Go 1.22, net/http, go-redis |
| AI Service | Python 3.12, FastAPI, httpx |
| Platform | Python 3.12, FastAPI, redis-py |
| Admin UI | React 18, TypeScript, Vite, Tailwind CSS |
| Data Store | Redis (keys, streams, rate counters) |
| Reverse Proxy | Caddy (production), nginx (admin-ui container) |
| Container | Docker Compose |

## License

MIT
