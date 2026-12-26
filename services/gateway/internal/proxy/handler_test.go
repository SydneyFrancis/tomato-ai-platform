package proxy

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/tomato-ai/platform/services/gateway/internal/config"
	"github.com/tomato-ai/platform/services/gateway/internal/limits"
	"github.com/tomato-ai/platform/services/gateway/internal/trace"
)

const (
	testKey        = "tmt_test"
	testTenant     = 7
	testKeyID      = "key_1"
	testToken      = "internal-secret"
	helloBody      = `{"model":"auto","messages":[{"role":"user","content":"hello"}]}`
	streamBody     = `{"model":"auto","stream":true,"messages":[{"role":"user","content":"hello"}]}`
	scriptedStream = "data: {\"model\":\"gpt-test\",\"choices\":[{\"delta\":{\"content\":\"Hi\"}}],\"usage\":null}\n\n" +
		"data: {\"model\":\"gpt-test\",\"choices\":[],\"usage\":{\"prompt_tokens\":11,\"completion_tokens\":4}}\n\n" +
		"data: [DONE]\n\n"
)

type fakeLimiter struct {
	decision limits.Decision
	err      error
	settled  []limits.Usage
	reserved int64 // what is still held after the requests
}

func (f *fakeLimiter) Admit(_ context.Context, _ string, _ time.Time, estimated int64) (limits.Decision, error) {
	if f.err == nil && f.decision.Outcome == limits.OutcomeOK {
		f.reserved += estimated
	}
	return f.decision, f.err
}

func (f *fakeLimiter) Settle(_ context.Context, usage limits.Usage) error {
	f.settled = append(f.settled, usage)
	return nil
}

func (f *fakeLimiter) Release(_ context.Context, _, estimated int64) error {
	f.reserved -= estimated
	return nil
}

type traceRecorder struct{ events []trace.Event }

func (t *traceRecorder) Emit(ev trace.Event) { t.events = append(t.events, ev) }

type scriptedUpstream struct {
	status  int
	headers map[string]string
	body    string
	err     error
	seen    *http.Request
	seenRaw string
	calls   int
}

func (s *scriptedUpstream) Do(req *http.Request) (*http.Response, error) {
	s.calls++
	s.seen = req
	raw, _ := io.ReadAll(req.Body)
	s.seenRaw = string(raw)
	if s.err != nil {
		return nil, s.err
	}
	h := http.Header{}
	for k, v := range s.headers {
		h.Set(k, v)
	}
	return &http.Response{StatusCode: s.status, Header: h, Body: io.NopCloser(strings.NewReader(s.body))}, nil
}

func newTestHandler(lim *fakeLimiter, up *scriptedUpstream, testHooks bool) (*Handler, *traceRecorder) {
	rec := &traceRecorder{}
	cfg := config.Config{AIServiceURL: "http://ai-service", InternalToken: testToken, MaxBodyBytes: 1 << 20, TestHooks: testHooks}
	h := New(cfg, Deps{Limiter: lim, Upstream: up, Traces: rec, RunAsync: func(f func()) { f() }})
	return h, rec
}

func okDecision() limits.Decision {
	return limits.Decision{Outcome: limits.OutcomeOK, KeyID: testKeyID, TenantID: testTenant, RemainingTokens: 5000}
}

func serve(h *Handler, body string, headers map[string]string) *httptest.ResponseRecorder {
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+testKey)
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	w := httptest.NewRecorder()
	h.ChatCompletions(w, req)
	return w
}

func TestStreamSettledWithProviderUsage(t *testing.T) {
	lim := &fakeLimiter{decision: okDecision()}
	up := &scriptedUpstream{status: 200, headers: map[string]string{"Content-Type": "text/event-stream", "X-Tomato-Provider": "openai"}, body: scriptedStream}
	h, _ := newTestHandler(lim, up, false)

	w := serve(h, streamBody, nil)

	if w.Code != 200 || !strings.Contains(w.Body.String(), `"content":"Hi"`) {
		t.Fatalf("status %d body:\n%s", w.Code, w.Body.String())
	}
	if strings.Contains(w.Body.String(), "prompt_tokens") {
		t.Fatal("usage chunk must be hidden")
	}
	want := limits.Usage{TenantID: testTenant, KeyID: testKeyID, RequestID: w.Header().Get("X-Request-Id"), Model: "gpt-test", PromptTokens: 11, CompletionTokens: 4}
	if len(lim.settled) != 1 || lim.settled[0] != want {
		t.Fatalf("settle calls = %+v", lim.settled)
	}
}

func TestUpstreamGetsInternalHeadersAndBudget(t *testing.T) {
	lim := &fakeLimiter{decision: okDecision()}
	up := &scriptedUpstream{status: 200, headers: map[string]string{"Content-Type": "application/json"}, body: `{"model":"m","usage":{"prompt_tokens":1,"completion_tokens":1}}`}
	h, _ := newTestHandler(lim, up, false)

	serve(h, helloBody, map[string]string{"X-Tomato-Chaos": "fail-provider=openai"})

	got := up.seen.Header
	if got.Get("Authorization") != "" {
		t.Fatal("client key must not reach ai-service")
	}
	if got.Get("X-Tomato-Internal-Token") != testToken || got.Get("X-Tomato-Tenant") != strconv.Itoa(testTenant) || got.Get("X-Tomato-Key") != testKeyID {
		t.Fatalf("internal headers wrong: %v", got)
	}
	if got.Get("X-Tomato-Chaos") != "fail-provider=openai" {
		t.Fatal("chaos header must pass through")
	}
	if got.Get("X-Tomato-Budget-Remaining-Tokens") != "5000" {
		t.Fatalf("budget remaining header = %q", got.Get("X-Tomato-Budget-Remaining-Tokens"))
	}
}

func TestMockScriptForwardedOnlyWithTestHooks(t *testing.T) {
	script := map[string]string{"X-Mock-Script": `{"reply":"scripted"}`}
	for _, enabled := range []bool{false, true} {
		up := &scriptedUpstream{status: 200, headers: map[string]string{"Content-Type": "application/json"}, body: `{}`}
		h, _ := newTestHandler(&fakeLimiter{decision: okDecision()}, up, enabled)
		serve(h, helloBody, script)
		forwarded := up.seen.Header.Get("X-Mock-Script") != ""
		if forwarded != enabled {
			t.Fatalf("test hooks %v: script forwarded = %v", enabled, forwarded)
		}
	}
}

func TestAdmissionRejections(t *testing.T) {
	cases := []struct {
		outcome    string
		status     int
		code       string
		retryAfter bool
	}{
		{limits.OutcomeInvalidKey, 401, "invalid_api_key", false},
		{limits.OutcomeTeamDisabled, 403, "team_disabled", false},
		{limits.OutcomeRateLimit, 429, "rate_limit_rpm", true},
		{limits.OutcomeBudgetTokens, 429, "budget_tokens", false},
		{limits.OutcomeBudgetINR, 429, "budget_inr", false},
	}
	for _, tc := range cases {
		lim := &fakeLimiter{decision: limits.Decision{Outcome: tc.outcome, RetryAfter: 30}}
		if !tc.retryAfter {
			lim.decision.RetryAfter = 0
		}
		up := &scriptedUpstream{}
		h, traces := newTestHandler(lim, up, false)
		w := serve(h, helloBody, nil)

		var body struct {
			Error struct{ Code, Type string }
		}
		_ = json.Unmarshal(w.Body.Bytes(), &body)
		if w.Code != tc.status || body.Error.Code != tc.code {
			t.Errorf("%s: got %d %q, want %d %q", tc.outcome, w.Code, body.Error.Code, tc.status, tc.code)
		}
		if (w.Header().Get("Retry-After") != "") != tc.retryAfter {
			t.Errorf("%s: Retry-After = %q", tc.outcome, w.Header().Get("Retry-After"))
		}
		if up.calls != 0 {
			t.Errorf("%s: rejected request reached ai-service", tc.outcome)
		}
		if len(traces.events) != 1 || traces.events[0].ErrorCode != tc.code {
			t.Errorf("%s: trace events = %+v", tc.outcome, traces.events)
		}
	}
}

func TestLimiterFailureFailsClosed(t *testing.T) {
	up := &scriptedUpstream{}
	h, _ := newTestHandler(&fakeLimiter{err: errors.New("redis down")}, up, false)
	w := serve(h, helloBody, nil)
	if w.Code != 503 || !strings.Contains(w.Body.String(), "limits_unavailable") || up.calls != 0 {
		t.Fatalf("got %d %s, upstream calls %d", w.Code, w.Body.String(), up.calls)
	}
}

func TestUpstreamFailureDoesNotSettle(t *testing.T) {
	lim := &fakeLimiter{decision: okDecision()}
	h, _ := newTestHandler(lim, &scriptedUpstream{err: errors.New("connection refused")}, false)
	w := serve(h, helloBody, nil)
	if w.Code != 502 || !strings.Contains(w.Body.String(), "upstream_unavailable") {
		t.Fatalf("got %d %s", w.Code, w.Body.String())
	}
	if len(lim.settled) != 0 {
		t.Fatalf("should not settle on upstream failure: %+v", lim.settled)
	}
}

func TestReservationIsReleasedHoweverTheRequestEnds(t *testing.T) {
	for name, up := range map[string]*scriptedUpstream{
		"answer":    {status: 200, headers: map[string]string{"Content-Type": "text/event-stream"}, body: scriptedStream},
		"cache hit": {status: 200, headers: map[string]string{"X-Tomato-Cache": "hit"}, body: `{}`},
		"refused":   {status: 451, body: `{}`},
		"down":      {err: io.ErrUnexpectedEOF},
	} {
		lim := &fakeLimiter{decision: okDecision()}
		h, _ := newTestHandler(lim, up, false)
		serve(h, streamBody, nil)
		if lim.reserved != 0 {
			t.Errorf("%s: %d tokens still reserved", name, lim.reserved)
		}
	}
}

func TestCacheHitIsNotCharged(t *testing.T) {
	lim := &fakeLimiter{decision: okDecision()}
	up := &scriptedUpstream{status: 200, headers: map[string]string{"Content-Type": "application/json", "X-Tomato-Cache": "hit"},
		body: `{"model":"m","usage":{"prompt_tokens":50,"completion_tokens":50}}`}
	h, _ := newTestHandler(lim, up, false)
	serve(h, helloBody, nil)
	if len(lim.settled) != 0 {
		t.Fatalf("cache hit should not settle: %+v", lim.settled)
	}
}

func TestUpstreamErrorStatusNotSettled(t *testing.T) {
	lim := &fakeLimiter{decision: okDecision()}
	up := &scriptedUpstream{status: 502, headers: map[string]string{"Content-Type": "application/json"},
		body: `{"error":{"message":"all failed","type":"api_error","code":"all_providers_failed"}}`}
	h, _ := newTestHandler(lim, up, false)
	w := serve(h, helloBody, nil)
	if w.Code != 502 || len(lim.settled) != 0 {
		t.Fatalf("got %d settled %+v", w.Code, lim.settled)
	}
}
