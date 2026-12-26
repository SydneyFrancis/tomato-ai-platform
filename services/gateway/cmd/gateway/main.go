// Command gateway is the public entry point of the Tomato AI Platform: it
// authenticates keys, enforces rate limits and budgets, and forwards
// OpenAI-compatible requests to ai-service.
package main

import (
	"context"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"sync"
	"syscall"
	"time"

	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/redis/go-redis/v9"

	"github.com/tomato-ai/platform/services/gateway/internal/apierr"
	"github.com/tomato-ai/platform/services/gateway/internal/config"
	"github.com/tomato-ai/platform/services/gateway/internal/limits"
	"github.com/tomato-ai/platform/services/gateway/internal/metrics"
	"github.com/tomato-ai/platform/services/gateway/internal/proxy"
	"github.com/tomato-ai/platform/services/gateway/internal/trace"
)

const (
	healthcheckArg     = "-healthcheck"
	healthcheckTimeout = 2 * time.Second
	readyTimeout       = time.Second
	readHeaderTimeout  = 10 * time.Second
	idleTimeout        = 180 * time.Second

	// Shutdown takes at most shutdownTimeout + flushTimeout. The container's
	// stop_grace_period must be longer, or Docker kills the process first.
	shutdownTimeout = 30 * time.Second
	flushTimeout    = 5 * time.Second
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == healthcheckArg {
		os.Exit(healthcheck())
	}
	cfg, err := config.Load()
	if err != nil {
		slog.Error("invalid configuration", "error", err)
		os.Exit(1)
	}
	log := newLogger(cfg.LogLevel)

	redisOpts, err := redis.ParseURL(cfg.RedisURL)
	if err != nil {
		log.Error("invalid REDIS_URL", "error", err)
		os.Exit(1)
	}
	redisOpts.PoolSize = cfg.RedisPoolSize
	rdb := redis.NewClient(redisOpts)
	defer rdb.Close()

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	limiter := limits.New(rdb)
	traces := trace.NewEmitter(rdb, cfg.TraceMaxLen, metrics.TracesDropped.Inc, log)
	bg := startBackground(traces.Run)

	handler := proxy.New(cfg, proxy.Deps{
		Limiter:  limiter,
		Upstream: proxy.NewUpstreamClient(cfg.UpstreamHeaderTimeout),
		Traces:   traces,
		Log:      log,
		RunAsync: bg.settlements.Go,
	})
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/chat/completions", handler.ChatCompletions)
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		pingCtx, cancel := context.WithTimeout(r.Context(), readyTimeout)
		defer cancel()
		if err := limiter.Ping(pingCtx); err != nil {
			http.Error(w, "redis unavailable", http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusOK)
	})
	mux.Handle("GET /metrics", promhttp.Handler())
	if cfg.TestHooks {
		platformURL, parseErr := url.Parse(cfg.PlatformServiceURL)
		if parseErr != nil {
			log.Error("invalid PLATFORM_SERVICE_URL", "error", parseErr)
			os.Exit(1)
		}
		evalProxy := httputil.NewSingleHostReverseProxy(platformURL)
		mux.Handle("/api/eval/", evalProxy)
	}
	mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
		apierr.Write(w, http.StatusNotFound, "not_found", "Unknown endpoint.")
	})

	srv := &http.Server{
		Handler:           mux,
		ReadHeaderTimeout: readHeaderTimeout,
		IdleTimeout:       idleTimeout,
	}
	listener, err := net.Listen("tcp", cfg.ListenAddr)
	if err != nil {
		log.Error("cannot listen", "addr", cfg.ListenAddr, "error", err)
		os.Exit(1)
	}
	log.Info("gateway listening", "addr", cfg.ListenAddr, "ai_service", cfg.AIServiceURL, "test_hooks", cfg.TestHooks)
	serveErr := serve(ctx, srv, listener, shutdownTimeout)
	if serveErr != nil {
		log.Error("server stopped", "error", serveErr)
	}
	bg.finish(flushTimeout, log)
	if serveErr != nil {
		os.Exit(1)
	}
}

// background is the work that outlives a request: budget settlements and the
// trace writer. It ignores the stop signal, because draining requests still
// start settlements and emit traces.
type background struct {
	settlements sync.WaitGroup
	tracing     sync.WaitGroup
	stopTraces  context.CancelFunc
}

func startBackground(runTraces func(context.Context)) *background {
	ctx, cancel := context.WithCancel(context.Background())
	bg := &background{stopTraces: cancel}
	bg.tracing.Go(func() { runTraces(ctx) })
	return bg
}

// finish waits up to timeout in total for settlements, then for queued traces.
// Call it once requests have drained.
func (b *background) finish(timeout time.Duration, log *slog.Logger) {
	ctx, cancel := context.WithTimeout(context.Background(), timeout)
	defer cancel()
	if !waitFor(ctx, &b.settlements) {
		log.Error("exiting with unfinished budget settlements")
	}
	b.stopTraces()
	if !waitFor(ctx, &b.tracing) {
		log.Warn("exiting with unwritten traces")
	}
}

// serve handles requests until ctx is cancelled, then stops accepting new ones
// and waits up to drainTimeout for the active ones to finish. It returns nil
// only after a complete drain.
func serve(ctx context.Context, srv *http.Server, listener net.Listener, drainTimeout time.Duration) error {
	failed := make(chan error, 1)
	go func() { failed <- srv.Serve(listener) }()
	select {
	case err := <-failed:
		return err
	case <-ctx.Done():
	}
	drainCtx, cancel := context.WithTimeout(context.Background(), drainTimeout)
	defer cancel()
	if err := srv.Shutdown(drainCtx); err != nil {
		return fmt.Errorf("requests still active after %s: %w", drainTimeout, err)
	}
	return nil
}

// waitFor reports whether wg finished before ctx ended.
func waitFor(ctx context.Context, wg *sync.WaitGroup) bool {
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	select {
	case <-done:
		return true
	case <-ctx.Done():
		return false
	}
}

func healthcheck() int {
	_, port, err := net.SplitHostPort(config.ListenAddr())
	if err != nil {
		return 1
	}
	client := http.Client{Timeout: healthcheckTimeout}
	resp, err := client.Get("http://127.0.0.1:" + port + "/healthz")
	if err != nil {
		return 1
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}

func newLogger(level string) *slog.Logger {
	var lvl slog.Level
	if err := lvl.UnmarshalText([]byte(level)); err != nil {
		lvl = slog.LevelInfo
	}
	return slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: lvl}))
}
