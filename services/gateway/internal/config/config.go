// Package config loads the gateway configuration from environment variables.
package config

import (
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"
)

const (
	defaultListenAddr            = ":8080"
	defaultRedisURL              = "redis://redis:6379/0"
	defaultAIServiceURL          = "http://ai-service:8081"
	defaultMaxBodyBytes          = 4 << 20
	defaultUpstreamHeaderTimeout = 120 * time.Second
	defaultRedisPoolSize         = 256
	defaultTraceStream           = "trace.events"
	defaultTraceMaxLen           = 1_000_000
	defaultLogLevel              = "info"
)

// Config holds every setting the gateway reads at startup.
type Config struct {
	ListenAddr            string
	RedisURL              string
	RedisPoolSize         int
	AIServiceURL          string
	AIServiceHTTPBase     string // HTTP base URL for requests (differs from AIServiceURL when using Unix sockets)
	InternalToken         string
	MaxBodyBytes          int64
	UpstreamHeaderTimeout time.Duration
	TraceStream           string
	TraceMaxLen           int64
	LogLevel              string
	TestHooks             bool
}

// Load reads the configuration and fails on malformed values or a missing internal token.
func Load() (Config, error) {
	var err error
	cfg := Config{
		ListenAddr:   str("LISTEN_ADDR", defaultListenAddr),
		RedisURL:     str("REDIS_URL", defaultRedisURL),
		AIServiceURL: str("AI_SERVICE_URL", defaultAIServiceURL),
		TraceStream:  str("TRACE_STREAM", defaultTraceStream),
		LogLevel:     str("LOG_LEVEL", defaultLogLevel),
	}
	if strings.HasPrefix(cfg.AIServiceURL, "unix://") {
		cfg.AIServiceHTTPBase = "http://localhost"
	} else {
		cfg.AIServiceHTTPBase = cfg.AIServiceURL
	}
	cfg.TestHooks = os.Getenv("TOMATO_TEST_HOOKS") == "1"
	cfg.InternalToken = os.Getenv("INTERNAL_TOKEN")
	if cfg.InternalToken == "" {
		return cfg, fmt.Errorf("INTERNAL_TOKEN must be set")
	}
	if cfg.RedisPoolSize, err = integer("REDIS_POOL_SIZE", defaultRedisPoolSize); err != nil {
		return cfg, err
	}
	maxBody, err := integer("MAX_BODY_BYTES", defaultMaxBodyBytes)
	if err != nil {
		return cfg, err
	}
	cfg.MaxBodyBytes = int64(maxBody)
	traceMaxLen, err := integer("TRACE_MAXLEN", defaultTraceMaxLen)
	if err != nil {
		return cfg, err
	}
	cfg.TraceMaxLen = int64(traceMaxLen)
	if cfg.UpstreamHeaderTimeout, err = duration("UPSTREAM_HEADER_TIMEOUT", defaultUpstreamHeaderTimeout); err != nil {
		return cfg, err
	}
	return cfg, nil
}

func str(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func integer(key string, fallback int) (int, error) {
	v := os.Getenv(key)
	if v == "" {
		return fallback, nil
	}
	n, err := strconv.Atoi(v)
	if err != nil || n <= 0 {
		return 0, fmt.Errorf("%s must be a positive integer, got %q", key, v)
	}
	return n, nil
}

func duration(key string, fallback time.Duration) (time.Duration, error) {
	v := os.Getenv(key)
	if v == "" {
		return fallback, nil
	}
	d, err := time.ParseDuration(v)
	if err != nil || d <= 0 {
		return 0, fmt.Errorf("%s must be a positive duration such as 30s, got %q", key, v)
	}
	return d, nil
}
