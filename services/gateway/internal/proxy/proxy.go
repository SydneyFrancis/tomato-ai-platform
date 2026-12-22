// Package proxy is the gateway's request path: authenticate, limit, forward to
// ai-service, relay the response, then settle real usage asynchronously.
package proxy

import (
	"bytes"
	"context"
	"encoding/hex"
	"errors"
	"io"
	"log/slog"
	"math/rand/v2"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync/atomic"
	"time"

	"github.com/tomato-ai/platform/services/gateway/internal/apierr"
	"github.com/tomato-ai/platform/services/gateway/internal/config"
	"github.com/tomato-ai/platform/services/gateway/internal/limits"
	"github.com/tomato-ai/platform/services/gateway/internal/metrics"
	"github.com/tomato-ai/platform/services/gateway/internal/request"
	"github.com/tomato-ai/platform/services/gateway/internal/sse"
	"github.com/tomato-ai/platform/services/gateway/internal/trace"
)

const (
	upstreamPath    = "/v1/chat/completions"
	maxUpstreamBody = 32 << 20
	settleTimeout   = 3 * time.Second
	maxIdleConns    = 1024
	idleConnTimeout = 90 * time.Second
	dialTimeout     = 5 * time.Second
	requestIDBytes  = 12
	requestIDPrefix = "req_"
	bearerPrefix    = "bearer "
	eventStreamType = "text/event-stream"
	codeOK          = "ok"
	codeUpstream    = "upstream_error"
	tomatoPrefix    = "X-Tomato-"

	headerRequestID       = "X-Request-Id"
	headerChaos           = "X-Tomato-Chaos"
	headerMockScript      = "X-Mock-Script"
	headerInternal        = "X-Tomato-Internal-Token"
	headerTeam            = "X-Tomato-Team"
	headerKey             = "X-Tomato-Key"
	headerBudgetRemaining = "X-Tomato-Budget-Remaining-Tokens"
	headerRoutingPolicy   = "X-Tomato-Routing-Policy"
	headerCache           = "X-Tomato-Cache"
	headerGatewayMs       = "X-Tomato-Gateway-Ms"
	cacheHitValue         = "hit"
)

var copiedResponseHeaders = []string{"Content-Type", "Cache-Control", "Retry-After"}

var rejections = map[string]struct {
	status  int
	code    string
	message string
}{
	limits.OutcomeInvalidKey:   {http.StatusUnauthorized, "invalid_api_key", "Invalid or revoked API key."},
	limits.OutcomeTeamDisabled: {http.StatusForbidden, "team_disabled", "This team is disabled."},
	limits.OutcomeRateLimit:    {http.StatusTooManyRequests, "rate_limit_rpm", "Requests per minute limit reached for this key."},
	limits.OutcomeBudgetTokens: {http.StatusTooManyRequests, "budget_tokens", "Team token budget exhausted."},
	limits.OutcomeBudgetINR:    {http.StatusTooManyRequests, "budget_inr", "Team INR budget exhausted."},
}

// Limiter is what the handler needs from the budget store.
type Limiter interface {
	Admit(ctx context.Context, apiKey string, estInputTokens int64, now time.Time) (limits.Decision, error)
	Settle(ctx context.Context, teamID, model string, promptTokens, completionTokens int64) (int64, error)
}

// Upstream sends a request to ai-service.
type Upstream interface {
	Do(req *http.Request) (*http.Response, error)
}

// TraceSink receives trace events.
type TraceSink interface {
	Emit(ev trace.Event)
}

// Deps are the handler's injected collaborators.
type Deps struct {
	Limiter  Limiter
	Upstream Upstream
	Traces   TraceSink
	Log      *slog.Logger
	RunAsync func(func())
}

// Handler serves POST /v1/chat/completions.
type Handler struct {
	cfg      config.Config
	limiter  Limiter
	upstream Upstream
	traces   TraceSink
	log      *slog.Logger
	runAsync func(func())
}

// New builds the handler from its dependencies.
func New(cfg config.Config, deps Deps) *Handler {
	runAsync := deps.RunAsync
	if runAsync == nil {
		runAsync = func(f func()) { go f() }
	}
	log := deps.Log
	if log == nil {
		log = slog.New(slog.DiscardHandler)
	}
	return &Handler{cfg: cfg, limiter: deps.Limiter, upstream: deps.Upstream, traces: deps.Traces, log: log, runAsync: runAsync}
}

// NewUpstreamClient is the production Upstream: a pooled HTTP client.
// If aiServiceURL starts with "unix://", connect via Unix socket instead of TCP.
func NewUpstreamClient(headerTimeout time.Duration, aiServiceURL string) *http.Client {
	transport := &http.Transport{
		MaxIdleConns:          maxIdleConns,
		MaxIdleConnsPerHost:   maxIdleConns,
		IdleConnTimeout:       idleConnTimeout,
		ResponseHeaderTimeout: headerTimeout,
		DisableCompression:    true,
	}
	if strings.HasPrefix(aiServiceURL, "unix://") {
		sockPath := strings.TrimPrefix(aiServiceURL, "unix://")
		transport.DialContext = func(ctx context.Context, _, _ string) (net.Conn, error) {
			return (&net.Dialer{Timeout: dialTimeout}).DialContext(ctx, "unix", sockPath)
		}
	} else {
		transport.DialContext = (&net.Dialer{Timeout: dialTimeout, KeepAlive: 30 * time.Second}).DialContext
	}
	return &http.Client{Transport: transport}
}

// ChatCompletions is the hot path.
func (h *Handler) ChatCompletions(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	metrics.InFlight.Inc()
	defer metrics.InFlight.Dec()

	requestID := newRequestID()
	w.Header().Set(headerRequestID, requestID)
	ev := trace.NewEvent(requestID, start)

	apiKey := bearerToken(r.Header.Get("Authorization"))
	if apiKey == "" {
		h.reject(w, ev, start, http.StatusUnauthorized, "invalid_api_key", "Missing bearer API key.")
		return
	}

	body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, h.cfg.MaxBodyBytes))
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			h.reject(w, ev, start, http.StatusRequestEntityTooLarge, "request_too_large", "Request body too large.")
			return
		}
		h.reject(w, ev, start, http.StatusBadRequest, "invalid_request", "Could not read request body.")
		return
	}
	req, err := request.Parse(body)
	if err != nil {
		h.reject(w, ev, start, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	ev.Stream = req.Stream

	decision, err := h.limiter.Admit(r.Context(), apiKey, req.EstimatedTokens, start)
	if err != nil {
		h.log.Error("admission failed, failing closed", "request_id", requestID, "error", err)
		h.reject(w, ev, start, http.StatusServiceUnavailable, "limits_unavailable", "Limits service unavailable, please retry.")
		return
	}
	ev.KeyID, ev.TeamID = decision.KeyID, decision.TeamID
	if decision.Outcome != limits.OutcomeOK {
		rej, known := rejections[decision.Outcome]
		if !known {
			h.reject(w, ev, start, http.StatusServiceUnavailable, "limits_unavailable", "Unexpected admission result.")
			return
		}
		if decision.RetryAfter > 0 {
			w.Header().Set("Retry-After", strconv.Itoa(decision.RetryAfter))
		}
		h.reject(w, ev, start, rej.status, rej.code, rej.message)
		return
	}

	forward, err := req.ForwardBody()
	if err != nil {
		h.reject(w, ev, start, http.StatusBadRequest, "invalid_request", "Could not prepare request.")
		return
	}
	upReq, err := http.NewRequestWithContext(r.Context(), http.MethodPost, h.cfg.AIServiceHTTPBase+upstreamPath, bytes.NewReader(forward))
	if err != nil {
		h.reject(w, ev, start, http.StatusBadGateway, "upstream_unavailable", "Could not reach ai-service.")
		return
	}
	h.setUpstreamHeaders(upReq, r, requestID, decision)

	gatewayTime := time.Since(start)
	metrics.Overhead.Observe(gatewayTime.Seconds())
	ev.GatewayMS = millis(gatewayTime)
	w.Header().Set(headerGatewayMs, strconv.FormatFloat(ev.GatewayMS, 'f', 2, 64))

	upstreamStart := time.Now()
	resp, err := h.upstream.Do(upReq)
	if err != nil {
		if r.Context().Err() != nil {
			return
		}
		h.log.Warn("ai-service request failed", "request_id", requestID, "error", err)
		h.reject(w, ev, start, http.StatusBadGateway, "upstream_unavailable", "ai-service is unavailable.")
		return
	}
	defer resp.Body.Close()

	copyResponseHeaders(w.Header(), resp.Header)
	cacheHit := resp.Header.Get(headerCache) == cacheHitValue
	result, err := h.relay(w, resp, req)
	if err != nil {
		h.log.Info("response relay ended early", "request_id", requestID, "error", err)
	}
	metrics.Upstream.Observe(time.Since(upstreamStart).Seconds())
	code := codeOK
	if resp.StatusCode != http.StatusOK {
		code = codeUpstream
	}
	metrics.Requests.WithLabelValues(strconv.Itoa(resp.StatusCode), code).Inc()

	if resp.StatusCode == http.StatusOK && !cacheHit && result.Usage != nil {
		teamID := decision.TeamID
		h.runAsync(func() {
			ctx, cancel := context.WithTimeout(context.Background(), settleTimeout)
			defer cancel()
			if _, err := h.limiter.Settle(ctx, teamID, result.Model, result.Usage.PromptTokens, result.Usage.CompletionTokens); err != nil {
				metrics.SettleErrors.Inc()
				h.log.Error("settlement failed", "request_id", requestID, "error", err)
			}
		})
	}
}

func (h *Handler) relay(w http.ResponseWriter, resp *http.Response, req *request.ChatRequest) (sse.Result, error) {
	isStream := strings.HasPrefix(resp.Header.Get("Content-Type"), eventStreamType)
	if isStream {
		w.Header().Set("X-Accel-Buffering", "no")
	}
	w.WriteHeader(resp.StatusCode)
	if isStream {
		rc := http.NewResponseController(w)
		flush := func() { _ = rc.Flush() }
		flush()
		return sse.Copy(w, flush, resp.Body, req.Stream && !req.ClientWantsUsage)
	}
	data, err := io.ReadAll(io.LimitReader(resp.Body, maxUpstreamBody))
	if _, werr := w.Write(data); werr != nil && err == nil {
		err = werr
	}
	if resp.StatusCode != http.StatusOK {
		return sse.Result{}, err
	}
	return sse.ParseJSON(data), err
}

func (h *Handler) reject(w http.ResponseWriter, ev trace.Event, start time.Time, status int, code, message string) {
	apierr.Write(w, status, code, message)
	metrics.Requests.WithLabelValues(strconv.Itoa(status), code).Inc()
	ev.Status, ev.ErrorCode, ev.LatencyMS = status, code, millis(time.Since(start))
	h.traces.Emit(ev)
}

func (h *Handler) setUpstreamHeaders(upReq, r *http.Request, requestID string, d limits.Decision) {
	upReq.Header.Set("Content-Type", "application/json")
	if accept := r.Header.Get("Accept"); accept != "" {
		upReq.Header.Set("Accept", accept)
	}
	if chaos := r.Header.Get(headerChaos); chaos != "" {
		upReq.Header.Set(headerChaos, chaos)
	}
	if h.cfg.TestHooks {
		if script := r.Header.Get(headerMockScript); script != "" {
			upReq.Header.Set(headerMockScript, script)
		}
	}
	upReq.Header.Set(headerInternal, h.cfg.InternalToken)
	upReq.Header.Set(headerTeam, d.TeamID)
	upReq.Header.Set(headerKey, d.KeyID)
	upReq.Header.Set(headerRequestID, requestID)
	if d.RemainingTokens > 0 {
		upReq.Header.Set(headerBudgetRemaining, strconv.FormatInt(d.RemainingTokens, 10))
	}
	if d.RoutingPolicy != "" {
		upReq.Header.Set(headerRoutingPolicy, d.RoutingPolicy)
	}
}

func copyResponseHeaders(dst, src http.Header) {
	for name, values := range src {
		canonical := http.CanonicalHeaderKey(name)
		if canonical == headerInternal || !relayed(canonical) {
			continue
		}
		for _, v := range values {
			dst.Add(canonical, v)
		}
	}
}

func relayed(name string) bool {
	if strings.HasPrefix(name, tomatoPrefix) {
		return true
	}
	for _, h := range copiedResponseHeaders {
		if name == h {
			return true
		}
	}
	return false
}

func bearerToken(header string) string {
	if len(header) <= len(bearerPrefix) || !strings.EqualFold(header[:len(bearerPrefix)], bearerPrefix) {
		return ""
	}
	return strings.TrimSpace(header[len(bearerPrefix):])
}

var reqSeq atomic.Uint64

func newRequestID() string {
	seq := reqSeq.Add(1)
	rnd := rand.Uint64()
	var buf [16]byte
	buf[0] = byte(seq >> 56)
	buf[1] = byte(seq >> 48)
	buf[2] = byte(seq >> 40)
	buf[3] = byte(seq >> 32)
	buf[4] = byte(seq >> 24)
	buf[5] = byte(seq >> 16)
	buf[6] = byte(seq >> 8)
	buf[7] = byte(seq)
	buf[8] = byte(rnd >> 56)
	buf[9] = byte(rnd >> 48)
	buf[10] = byte(rnd >> 40)
	buf[11] = byte(rnd >> 32)
	buf[12] = byte(rnd >> 24)
	buf[13] = byte(rnd >> 16)
	buf[14] = byte(rnd >> 8)
	buf[15] = byte(rnd)
	return requestIDPrefix + hex.EncodeToString(buf[:])
}

func millis(d time.Duration) float64 {
	return float64(d.Microseconds()) / 1000
}
