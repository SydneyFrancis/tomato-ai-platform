// Package proxy is the gateway's request path: authenticate, limit, forward to
// ai-service, relay the response, then settle real usage asynchronously.
package proxy

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"io"
	"log/slog"
	"math/rand/v2"
	"net"
	"net/http"
	"slices"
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
	keepAlive       = 30 * time.Second
	requestIDPrefix = "req_"
	bearerPrefix    = "bearer "
	eventStreamType = "text/event-stream"
	codeOK          = "ok"
	codeUpstream    = "upstream_error"
	tomatoPrefix    = "X-Tomato-"

	headerRequestID       = "X-Request-Id"
	headerTraceID         = "X-Tomato-Trace-Id"
	headerChaos           = "X-Tomato-Chaos"
	headerMockScript      = "X-Mock-Script"
	headerInternal        = "X-Tomato-Internal-Token"
	headerTenant          = "X-Tomato-Tenant"
	headerKey             = "X-Tomato-Key"
	headerBudgetRemaining = "X-Tomato-Budget-Remaining-Tokens"
	headerBudgetPolicy    = "X-Tomato-Budget-Policy"
	headerRoutingPolicy   = "X-Tomato-Routing-Policy"
	headerCache           = "X-Tomato-Cache"
	headerGatewayMs       = "X-Tomato-Gateway-Ms"
	cacheHitValue         = "hit"
)

var (
	reqSeq                atomic.Uint64
	copiedRequestHeaders  = []string{"Accept", headerChaos, headerTraceID, headerCache}
	copiedResponseHeaders = []string{"Content-Type", "Cache-Control", "Retry-After"}
)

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
	Admit(ctx context.Context, apiKey string, now time.Time, estimatedTokens int64) (limits.Decision, error)
	Settle(ctx context.Context, usage limits.Usage) error
	Release(ctx context.Context, tenantID, estimatedTokens int64) error
}

// Upstream sends a request to ai-service.
type Upstream interface {
	Do(req *http.Request) (*http.Response, error)
}

// TraceSink receives trace events.
type TraceSink interface {
	Emit(ev trace.Event)
}

// Deps are the handler's injected collaborators. A nil Log discards. RunAsync
// runs budget settlement off the request path; the caller waits for it before
// exiting.
type Deps struct {
	Limiter  Limiter
	Upstream Upstream
	Traces   TraceSink
	Log      *slog.Logger
	RunAsync func(func())
}

// Handler serves POST /v1/chat/completions.
type Handler struct {
	cfg config.Config
	Deps
}

// New builds the handler from its dependencies.
func New(cfg config.Config, deps Deps) *Handler {
	if deps.Log == nil {
		deps.Log = slog.New(slog.DiscardHandler)
	}
	return &Handler{cfg: cfg, Deps: deps}
}

// NewUpstreamClient is the production Upstream: a pooled HTTP client.
func NewUpstreamClient(headerTimeout time.Duration) *http.Client {
	return &http.Client{Transport: &http.Transport{
		DialContext:           (&net.Dialer{Timeout: dialTimeout, KeepAlive: keepAlive}).DialContext,
		MaxIdleConns:          maxIdleConns,
		MaxIdleConnsPerHost:   maxIdleConns,
		IdleConnTimeout:       idleConnTimeout,
		ResponseHeaderTimeout: headerTimeout,
		DisableCompression:    true,
	}}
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

	decision, err := h.Limiter.Admit(r.Context(), apiKey, start, req.EstimatedTokens)
	if err != nil {
		h.Log.Error("admission failed, failing closed", "request_id", requestID, "error", err)
		h.reject(w, ev, start, http.StatusServiceUnavailable, "limits_unavailable", "Limits service unavailable, please retry.")
		return
	}
	ev.KeyID, ev.TenantID = decision.KeyID, decision.TenantID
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
	// However the request ends, its reservation is given back.
	var usage *limits.Usage
	defer func() { h.settle(requestID, decision.TenantID, req.EstimatedTokens, usage) }()

	forward, err := req.ForwardBody()
	if err != nil {
		h.reject(w, ev, start, http.StatusBadRequest, "invalid_request", "Could not prepare request.")
		return
	}
	upReq, err := http.NewRequestWithContext(r.Context(), http.MethodPost, h.cfg.AIServiceURL+upstreamPath, bytes.NewReader(forward))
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
	resp, err := h.Upstream.Do(upReq)
	if err != nil {
		if r.Context().Err() != nil {
			return
		}
		h.Log.Warn("ai-service request failed", "request_id", requestID, "error", err)
		h.reject(w, ev, start, http.StatusBadGateway, "upstream_unavailable", "ai-service is unavailable.")
		return
	}
	defer resp.Body.Close()

	copyResponseHeaders(w.Header(), resp.Header)
	cacheHit := resp.Header.Get(headerCache) == cacheHitValue
	result, err := h.relay(w, resp, req)
	if err != nil {
		h.Log.Info("response relay ended early", "request_id", requestID, "error", err)
	}
	metrics.Upstream.Observe(time.Since(upstreamStart).Seconds())
	code := codeOK
	if resp.StatusCode != http.StatusOK {
		code = codeUpstream
	}
	metrics.Requests.WithLabelValues(strconv.Itoa(resp.StatusCode), code).Inc()

	if resp.StatusCode == http.StatusOK && !cacheHit && result.Usage != nil {
		usage = &limits.Usage{
			TenantID: decision.TenantID, KeyID: decision.KeyID, RequestID: requestID, Model: result.Model,
			PromptTokens: result.Usage.PromptTokens, CompletionTokens: result.Usage.CompletionTokens,
		}
	}
}

// settle charges the usage, if there is any, and then releases the reservation. The client does not wait for it.
func (h *Handler) settle(requestID string, tenantID, reserved int64, usage *limits.Usage) {
	h.RunAsync(func() {
		ctx, cancel := context.WithTimeout(context.Background(), settleTimeout)
		defer cancel()
		if usage != nil {
			if err := h.Limiter.Settle(ctx, *usage); err != nil {
				metrics.SettleErrors.Inc()
				h.Log.Error("settlement failed", "request_id", requestID, "error", err)
			}
		}
		if err := h.Limiter.Release(ctx, tenantID, reserved); err != nil {
			h.Log.Warn("reservation not released", "request_id", requestID, "error", err)
		}
	})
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
	h.Traces.Emit(ev)
}

func (h *Handler) setUpstreamHeaders(upReq, r *http.Request, requestID string, d limits.Decision) {
	upReq.Header.Set("Content-Type", "application/json")
	for _, name := range copiedRequestHeaders {
		setIfPresent(upReq.Header, name, r.Header.Get(name))
	}
	if h.cfg.TestHooks {
		setIfPresent(upReq.Header, headerMockScript, r.Header.Get(headerMockScript))
	}
	upReq.Header.Set(headerInternal, h.cfg.InternalToken)
	upReq.Header.Set(headerTenant, strconv.FormatInt(d.TenantID, 10))
	upReq.Header.Set(headerKey, d.KeyID)
	upReq.Header.Set(headerRequestID, requestID)
	if d.RemainingTokens > 0 {
		upReq.Header.Set(headerBudgetRemaining, strconv.FormatInt(d.RemainingTokens, 10))
	}
	setIfPresent(upReq.Header, headerBudgetPolicy, d.BudgetPolicy)
	setIfPresent(upReq.Header, headerRoutingPolicy, d.RoutingPolicy)
}

func setIfPresent(dst http.Header, name, value string) {
	if value != "" {
		dst.Set(name, value)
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
	return strings.HasPrefix(name, tomatoPrefix) || slices.Contains(copiedResponseHeaders, name)
}

func bearerToken(header string) string {
	if len(header) <= len(bearerPrefix) || !strings.EqualFold(header[:len(bearerPrefix)], bearerPrefix) {
		return ""
	}
	return strings.TrimSpace(header[len(bearerPrefix):])
}

func newRequestID() string {
	var buf [16]byte
	binary.BigEndian.PutUint64(buf[:8], reqSeq.Add(1))
	binary.BigEndian.PutUint64(buf[8:], rand.Uint64())
	return requestIDPrefix + hex.EncodeToString(buf[:])
}

func millis(d time.Duration) float64 {
	return float64(d.Microseconds()) / 1000
}
