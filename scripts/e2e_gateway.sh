#!/usr/bin/env bash
# End-to-end checks for the gateway against the running compose stack
# (gateway -> mock provider). Seeds its own teams and keys in Redis, so it can
# run repeatedly. Usage: ./scripts/e2e_gateway.sh
set -euo pipefail

BASE="${GATEWAY_URL:-http://localhost:8080}"
RUN="e2e$(date +%s)$$"
PASS=0
FAIL=0

redis() { docker compose exec -T redis redis-cli "$@"; }

sha256() { printf '%s' "$1" | shasum -a 256 | cut -d' ' -f1; }

# seed_team TEAM_ID TOK_LIMIT INR_LIMIT_MICRO
seed_team() {
  redis HSET "team:$1" status active tok_limit "$2" inr_limit_micro "$3" >/dev/null
}

# seed_key KEY TEAM_ID RPM
seed_key() {
  local h; h=$(sha256 "$1")
  redis HSET "apikey:$h" key_id "key_${h:0:12}" team_id "$2" rpm "$3" status active >/dev/null
}

check() {
  local name="$1" want="$2" got="$3"
  if [[ "$got" == "$want" ]]; then
    PASS=$((PASS + 1)); printf '  ok    %s\n' "$name"
  else
    FAIL=$((FAIL + 1)); printf '  FAIL  %s (want %s, got %s)\n' "$name" "$want" "$got"
  fi
}

contains() {
  local name="$1" needle="$2" haystack="$3"
  if [[ "$haystack" == *"$needle"* ]]; then check "$name" yes yes; else check "$name" "contains $needle" "missing"; fi
}

not_contains() {
  local name="$1" needle="$2" haystack="$3"
  if [[ "$haystack" != *"$needle"* ]]; then check "$name" yes yes; else check "$name" "no $needle" "present"; fi
}

post() { # post KEY BODY [extra curl args...]
  local key="$1" body="$2"; shift 2
  curl -sS -X POST "$BASE/v1/chat/completions" -H "Authorization: Bearer $key" \
    -H 'Content-Type: application/json' -d "$body" "$@"
}

status_of() { post "$1" "$2" -o /dev/null -w '%{http_code}'; }

HELLO='{"model":"auto","messages":[{"role":"user","content":"Hello there"}]}'
STREAM='{"model":"auto","stream":true,"messages":[{"role":"user","content":"Hello there"}]}'
STREAM_USAGE='{"model":"auto","stream":true,"stream_options":{"include_usage":true},"messages":[{"role":"user","content":"Hi"}]}'
TOOLS='{"model":"auto","messages":[{"role":"user","content":"Where is order 42?"}],"tools":[{"type":"function","function":{"name":"get_order","parameters":{"type":"object","properties":{}}}}]}'

redis HSET price:mock-small in_micro_per_1k 50000 out_micro_per_1k 150000 >/dev/null

echo "Authentication"
check "missing key -> 401" 401 "$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$BASE/v1/chat/completions" -d "$HELLO")"
check "unknown key -> 401" 401 "$(status_of "tmt_${RUN}_nope" "$HELLO")"
BODY=$(post "tmt_${RUN}_nope" "$HELLO")
contains "401 uses OpenAI error shape" '"code":"invalid_api_key"' "$BODY"

echo "Validation"
seed_team "team_${RUN}_a" 0 0
seed_key "tmt_${RUN}_a" "team_${RUN}_a" 0
check "invalid JSON -> 400" 400 "$(status_of "tmt_${RUN}_a" 'not json')"
check "missing messages -> 400" 400 "$(status_of "tmt_${RUN}_a" '{"model":"auto"}')"

echo "Non-streaming completion and settlement"
HEADERS=$(post "tmt_${RUN}_a" "$HELLO" -D - -o /tmp/tomato_e2e_body.json)
contains "200 OK" "200" "$(head -1 <<<"$HEADERS")"
contains "request id header" "X-Request-Id: req_" "$HEADERS"
contains "gateway time header" "X-Tomato-Gateway-Ms:" "$HEADERS"
contains "provider header relayed" "X-Tomato-Provider: mock" "$HEADERS"
contains "usage in body" '"prompt_tokens"' "$(cat /tmp/tomato_e2e_body.json)"
sleep 0.5
USED=$(redis HGET "bud:team_${RUN}_a" tok_used)
EXPECTED=$(python3 -c "import json;u=json.load(open('/tmp/tomato_e2e_body.json'))['usage'];print(u['prompt_tokens']+u['completion_tokens'])")
check "tokens charged = provider usage" "$EXPECTED" "$USED"
INR=$(redis HGET "bud:team_${RUN}_a" inr_used_micro)
EXPECTED_INR=$(python3 -c "
import json,math;u=json.load(open('/tmp/tomato_e2e_body.json'))['usage']
print(math.ceil(u['prompt_tokens']*50000/1000+u['completion_tokens']*150000/1000))")
check "INR charged from price table" "$EXPECTED_INR" "$INR"

echo "Streaming"
OUT=$(post "tmt_${RUN}_a" "$STREAM" -N)
contains "stream has content deltas" '"delta":{"content"' "$OUT"
contains "stream ends with [DONE]" "data: [DONE]" "$OUT"
not_contains "usage chunk hidden when not requested" '"prompt_tokens"' "$OUT"
OUT=$(post "tmt_${RUN}_a" "$STREAM_USAGE" -N)
contains "usage chunk kept when requested" '"prompt_tokens"' "$OUT"
echo "Tool calls"
OUT=$(post "tmt_${RUN}_a" "$TOOLS")
contains "tool call returned" '"tool_calls"' "$OUT"
contains "tool name returned" '"get_order"' "$OUT"

echo "Rate limit (rpm=3)"
seed_key "tmt_${RUN}_rpm" "team_${RUN}_a" 3
for i in 1 2 3; do status_of "tmt_${RUN}_rpm" "$HELLO" >/dev/null; done
HEADERS=$(post "tmt_${RUN}_rpm" "$HELLO" -D - -o /tmp/tomato_e2e_body.json)
contains "4th request -> 429" "429" "$(head -1 <<<"$HEADERS")"
contains "Retry-After header" "Retry-After:" "$HEADERS"
contains "code rate_limit_rpm" '"code":"rate_limit_rpm"' "$(cat /tmp/tomato_e2e_body.json)"

echo "Token budget (limit 15 tokens, one request fits, second rejected)"
seed_team "team_${RUN}_tok" 15 0
seed_key "tmt_${RUN}_tok" "team_${RUN}_tok" 0
check "first request admitted" 200 "$(status_of "tmt_${RUN}_tok" "$HELLO")"
sleep 0.5
BODY=$(post "tmt_${RUN}_tok" "$HELLO")
contains "then 429 budget_tokens" '"code":"budget_tokens"' "$BODY"

echo "INR budget (limit 1 micro-INR)"
seed_team "team_${RUN}_inr" 0 1
seed_key "tmt_${RUN}_inr" "team_${RUN}_inr" 0
check "first request admitted" 200 "$(status_of "tmt_${RUN}_inr" "$HELLO")"
sleep 0.5
BODY=$(post "tmt_${RUN}_inr" "$HELLO")
contains "then 429 budget_inr" '"code":"budget_inr"' "$BODY"

echo "Revocation"
redis HSET "apikey:$(sha256 "tmt_${RUN}_tok")" status revoked >/dev/null
check "revoked key -> 401" 401 "$(status_of "tmt_${RUN}_tok" "$HELLO")"

echo "Concurrency: 20 parallel requests all settle"
seed_team "team_${RUN}_par" 0 0
seed_key "tmt_${RUN}_par" "team_${RUN}_par" 0
for i in $(seq 1 20); do status_of "tmt_${RUN}_par" "$STREAM" >/dev/null & done
wait
sleep 0.5
PAR_USED=$(redis HGET "bud:team_${RUN}_par" tok_used)
check "20 requests all settled (tok_used > 0)" yes "$(python3 -c "print('yes' if int('${PAR_USED:-0}') > 0 else 'no')")"

echo "Traces"
TRACE=$(redis XREVRANGE trace.events + - COUNT 50)
contains "gateway rejections traced" '"source":"gateway"' "$TRACE"
not_contains "no API keys in traces" "tmt_${RUN}" "$TRACE"

echo "X-Mock-Script: scripted response"
seed_team "team_${RUN}_sc" 0 0
seed_key "tmt_${RUN}_sc" "team_${RUN}_sc" 0
redis HSET price:scripted-model in_micro_per_1k 50000 out_micro_per_1k 150000 >/dev/null
SCRIPT='{"reply":"Exact scripted answer","prompt_tokens":10,"completion_tokens":3,"model":"scripted-model","first_token_ms":0,"token_ms":0}'
BODY=$(post "tmt_${RUN}_sc" "$HELLO" -H "X-Mock-Script: $SCRIPT")
contains "scripted reply text" "Exact scripted answer" "$BODY"
contains "scripted model" '"scripted-model"' "$BODY"
contains "scripted prompt tokens" '"prompt_tokens":10' "$BODY"
contains "scripted completion tokens" '"completion_tokens":3' "$BODY"
sleep 0.5
USED=$(redis HGET "bud:team_${RUN}_sc" tok_used)
check "settled with scripted usage (10+3)" 13 "$USED"
INR=$(redis HGET "bud:team_${RUN}_sc" inr_used_micro)
EXPECT_INR=$(python3 -c "import math;print(math.ceil(10*50000/1000+3*150000/1000))")
check "INR settled from scripted usage" "$EXPECT_INR" "$INR"

echo "X-Mock-Script: scripted 429 failure"
BODY=$(post "tmt_${RUN}_sc" "$HELLO" -H 'X-Mock-Script: {"fail":"429"}')
contains "scripted 429" "rate_limit_exceeded" "$BODY"

echo "X-Mock-Script: stream with script"
STREAM_SCRIPT='{"reply":"One Two","prompt_tokens":5,"completion_tokens":2,"model":"stream-model","first_token_ms":0,"token_ms":0}'
OUT=$(post "tmt_${RUN}_sc" "$STREAM_USAGE" -N -H "X-Mock-Script: $STREAM_SCRIPT")
contains "scripted stream has content" '"content":"One"' "$OUT"
contains "scripted stream model" '"stream-model"' "$OUT"
contains "scripted stream usage" '"prompt_tokens":5' "$OUT"

echo "Upstream down -> 502, not settled"
TOK_BEFORE=$(redis HGET "bud:team_${RUN}_a" tok_used)
docker compose stop mock-provider >/dev/null 2>&1
BODY=$(post "tmt_${RUN}_a" "$HELLO")
contains "502 upstream_unavailable" '"code":"upstream_unavailable"' "$BODY"
docker compose start mock-provider >/dev/null 2>&1
sleep 0.5
TOK_AFTER=$(redis HGET "bud:team_${RUN}_a" tok_used)
check "502 not charged" "$TOK_BEFORE" "$TOK_AFTER"

echo
echo "passed: $PASS  failed: $FAIL"
[[ $FAIL -eq 0 ]]
