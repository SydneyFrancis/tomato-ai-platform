package proxy

import (
	"net/http"
	"testing"
)

func TestBearerToken(t *testing.T) {
	cases := map[string]string{
		"Bearer tmt_abc":   "tmt_abc",
		"bearer  tmt_abc ": "tmt_abc",
		"Basic abc":        "",
		"Bearer ":          "",
		"":                 "",
	}
	for in, want := range cases {
		if got := bearerToken(in); got != want {
			t.Errorf("bearerToken(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestCopyResponseHeadersFiltersInternal(t *testing.T) {
	src := http.Header{}
	src.Set("Content-Type", "text/event-stream")
	src.Set("X-Tomato-Provider", "openai")
	src.Set("X-Tomato-Internal-Token", "secret")
	src.Set("Server", "uvicorn")
	dst := http.Header{}
	copyResponseHeaders(dst, src)
	if dst.Get("X-Tomato-Internal-Token") != "" || dst.Get("Server") != "" {
		t.Fatalf("leaked headers: %v", dst)
	}
	if dst.Get("X-Tomato-Provider") != "openai" || dst.Get("Content-Type") != "text/event-stream" {
		t.Fatalf("missing headers: %v", dst)
	}
}
