package main

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"

	"github.com/tomato-ai/platform/services/gateway/internal/limits"
)

// Not the database of the limits tests, which run at the same time and empty theirs.
const redisDB = "/14"

// TestGatewayFromStartToStop runs the real program against Redis and scripted services.
func TestGatewayFromStartToStop(t *testing.T) {
	redisURL := os.Getenv("TEST_REDIS_URL")
	if redisURL == "" {
		t.Skip("TEST_REDIS_URL is not set")
	}
	parsed, err := url.Parse(redisURL)
	if err != nil {
		t.Fatal(err)
	}
	parsed.Path = redisDB
	opts, err := redis.ParseURL(parsed.String())
	if err != nil {
		t.Fatal(err)
	}
	rdb := redis.NewClient(opts)
	defer rdb.Close()
	ctx := context.Background()
	rdb.FlushDB(ctx)
	rdb.HSet(ctx, "apikey:"+limits.HashKey("sk-7-run"), "key_id", "k", "tenant_id", 7, "rpm", 0, "status", "active")
	rdb.HSet(ctx, "tenant:7", "status", "active", "tok_limit", 1000, "inr_limit_micro", 1000)

	service := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasPrefix(r.URL.Path, "/api/eval/") {
			_, _ = io.WriteString(w, "from platform")
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{"model":"m","choices":[],"usage":{"prompt_tokens":5,"completion_tokens":2}}`)
	}))
	defer service.Close()

	addr := freeAddr(t)
	for name, value := range map[string]string{
		"LISTEN_ADDR": addr, "REDIS_URL": parsed.String(), "AI_SERVICE_URL": service.URL, "PLATFORM_SERVICE_URL": service.URL,
		"INTERNAL_TOKEN": "secret", "TOMATO_TEST_HOOKS": "1", "LOG_LEVEL": "error",
	} {
		t.Setenv(name, value)
	}
	if healthcheck() == 0 {
		t.Fatal("healthy before the start")
	}
	stopped := make(chan struct{})
	os.Args = os.Args[:1]
	go func() { main(); close(stopped) }()
	for deadline := time.Now().Add(testTimeout); healthcheck() != 0; time.Sleep(10 * time.Millisecond) {
		if time.Now().After(deadline) {
			t.Fatal("the gateway did not start")
		}
	}

	for _, tc := range []struct {
		method, path, key string
		status            int
		want              string
	}{
		{"GET", "/readyz", "", 200, ""},
		{"GET", "/metrics", "", 200, "go_goroutines"},
		{"GET", "/api/eval/providers", "", 200, "from platform"},
		{"GET", "/nope", "", 404, "not_found"},
		{"POST", "/v1/chat/completions", "wrong", 401, "invalid_api_key"},
		{"POST", "/v1/chat/completions", "sk-7-run", 200, `"prompt_tokens":5`},
	} {
		req, _ := http.NewRequest(tc.method, "http://"+addr+tc.path, strings.NewReader(`{"model":"m","messages":[{"role":"user","content":"hi"}]}`))
		req.Header.Set("Authorization", "Bearer "+tc.key)
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		body, _ := io.ReadAll(resp.Body)
		resp.Body.Close()
		if resp.StatusCode != tc.status || !strings.Contains(string(body), tc.want) {
			t.Errorf("%s = %d %.200s, want %d with %q", tc.path, resp.StatusCode, body, tc.status, tc.want)
		}
	}

	if err := syscall.Kill(os.Getpid(), syscall.SIGTERM); err != nil {
		t.Fatal(err)
	}
	select {
	case <-stopped:
	case <-time.After(testTimeout):
		t.Fatal("the gateway did not stop")
	}
	// Settlement and traces are finished before the program ends.
	if used := rdb.HGet(ctx, "bud:7", "tok_used").Val(); used != "7" {
		t.Errorf("tok_used = %q, want 7", used)
	}
	if n := rdb.XLen(ctx, "trace.events:0").Val(); n != 1 {
		t.Errorf("%d traces of the refused request, want 1", n)
	}
}

func freeAddr(t *testing.T) string {
	t.Helper()
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	return l.Addr().String()
}
