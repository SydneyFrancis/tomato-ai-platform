package config

import (
	"testing"
	"time"
)

func TestDefaultsNeedOnlyTheInternalToken(t *testing.T) {
	if _, err := Load(); err == nil {
		t.Fatal("a missing INTERNAL_TOKEN must stop the gateway")
	}
	t.Setenv("INTERNAL_TOKEN", "secret")
	cfg, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if cfg.ListenAddr != ":8080" || cfg.AIServiceURL != "http://ai-service:8000" || cfg.UpstreamHeaderTimeout != 120*time.Second || cfg.TestHooks {
		t.Fatalf("defaults = %+v", cfg)
	}
}

func TestSettingsAreReadAndChecked(t *testing.T) {
	t.Setenv("INTERNAL_TOKEN", "secret")
	t.Setenv("REDIS_POOL_SIZE", "9")
	t.Setenv("UPSTREAM_HEADER_TIMEOUT", "5s")
	t.Setenv("TOMATO_TEST_HOOKS", "1")
	cfg, err := Load()
	if err != nil || cfg.RedisPoolSize != 9 || cfg.UpstreamHeaderTimeout != 5*time.Second || !cfg.TestHooks {
		t.Fatalf("cfg = %+v, err = %v", cfg, err)
	}
	for name, bad := range map[string]string{
		"REDIS_POOL_SIZE": "0", "MAX_BODY_BYTES": "lots", "TRACE_MAXLEN": "-1", "UPSTREAM_HEADER_TIMEOUT": "5",
		"TOMATO_TEST_HOOKS": "maybe",
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv(name, bad)
			if _, err := Load(); err == nil {
				t.Fatalf("%s=%s must be refused", name, bad)
			}
		})
	}
}
