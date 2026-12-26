// Package config loads the gateway configuration from environment variables.
package config

import (
	"fmt"
	"os"
	"strconv"
	"time"
)

const (
	defaultListenAddr            = ":8080"
	defaultRedisURL              = "redis://redis:6379/0"
	defaultAIServiceURL          = "http://ai-service:8000"
	defaultPlatformServiceURL    = "http://platform:8001"
	defaultMaxBodyBytes          = 32 << 20
	defaultUpstreamHeaderTimeout = 120 * time.Second
	defaultRedisPoolSize         = 256
	defaultTraceMaxLen           = 10_000 // per tenant
	defaultLogLevel              = "info"
)

// Config holds every setting the gateway reads at startup.
type Config struct {
	ListenAddr            string
	RedisURL              string
	RedisPoolSize         int
	AIServiceURL          string
	PlatformServiceURL    string
	InternalToken         string
	MaxBodyBytes          int64
	UpstreamHeaderTimeout time.Duration
	TraceMaxLen           int64
	LogLevel              string
	TestHooks             bool
}

// Load reads the configuration and fails on malformed values or a missing internal token.
func Load() (Config, error) {
	var err error
	cfg := Config{
		ListenAddr:         ListenAddr(),
		RedisURL:           str("REDIS_URL", defaultRedisURL),
		AIServiceURL:       str("AI_SERVICE_URL", defaultAIServiceURL),
		PlatformServiceURL: str("PLATFORM_SERVICE_URL", defaultPlatformServiceURL),
		LogLevel:           str("LOG_LEVEL", defaultLogLevel),
	}
	cfg.InternalToken = os.Getenv("INTERNAL_TOKEN")
	if cfg.InternalToken == "" {
		return cfg, fmt.Errorf("INTERNAL_TOKEN must be set")
	}
	if cfg.TestHooks, err = boolean("TOMATO_TEST_HOOKS"); err != nil {
		return cfg, err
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

// ListenAddr is the address the gateway listens on. The container health check
// uses it without loading the full configuration.
func ListenAddr() string {
	return str("LISTEN_ADDR", defaultListenAddr)
}

func str(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

// boolean is off when the variable is not set.
func boolean(key string) (bool, error) {
	v := os.Getenv(key)
	if v == "" {
		return false, nil
	}
	on, err := strconv.ParseBool(v)
	if err != nil {
		return false, fmt.Errorf("%s must be true or false, got %q", key, v)
	}
	return on, nil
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
