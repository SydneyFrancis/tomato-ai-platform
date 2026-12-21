// Command gateway is the public entry point of the Tomato AI Platform: it
// authenticates keys, enforces rate limits and budgets, and forwards
// OpenAI-compatible requests to ai-service.
package main

import (
	"context"
	"errors"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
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
	idleTimeout        = 120 * time.Second
	shutdownTimeout    = 30 * time.Second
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
	traces := trace.NewEmitter(rdb, cfg.TraceStream, cfg.TraceMaxLen, metrics.TracesDropped.Inc, log)
	go traces.Run(ctx)

	handler := proxy.New(cfg, proxy.Deps{
		Limiter:  limiter,
		Upstream: proxy.NewUpstreamClient(cfg.UpstreamHeaderTimeout, cfg.AIServiceURL),
		Traces:   traces,
		Log:      log,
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
	mux.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
		apierr.Write(w, http.StatusNotFound, "not_found", "Unknown endpoint.")
	})

	srv := &http.Server{
		Addr:              cfg.ListenAddr,
		Handler:           mux,
		ReadHeaderTimeout: readHeaderTimeout,
		IdleTimeout:       idleTimeout,
	}
	go func() {
		<-ctx.Done()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		_ = srv.Shutdown(shutdownCtx)
	}()

	log.Info("gateway listening", "addr", cfg.ListenAddr, "ai_service", cfg.AIServiceURL, "test_hooks", cfg.TestHooks)
	if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Error("server stopped", "error", err)
		os.Exit(1)
	}
}

func healthcheck() int {
	addr := os.Getenv("LISTEN_ADDR")
	if addr == "" {
		addr = ":8080"
	}
	_, port, err := net.SplitHostPort(addr)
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
	switch strings.ToLower(level) {
	case "debug":
		lvl = slog.LevelDebug
	case "warn":
		lvl = slog.LevelWarn
	case "error":
		lvl = slog.LevelError
	default:
		lvl = slog.LevelInfo
	}
	return slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: lvl}))
}
