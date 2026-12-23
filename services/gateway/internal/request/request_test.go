package request

import (
	"encoding/json"
	"errors"
	"testing"
)

func TestParseRejectsInvalidBodies(t *testing.T) {
	cases := map[string]string{
		"not json":       `nope`,
		"array":          `[]`,
		"missing model":  `{"messages":[{"role":"user","content":"hi"}]}`,
		"empty messages": `{"model":"auto","messages":[]}`,
		"bad stream":     `{"model":"auto","messages":[{"role":"user","content":"hi"}],"stream":"yes"}`,
	}
	for name, body := range cases {
		if _, err := Parse([]byte(body)); !errors.Is(err, ErrInvalid) {
			t.Errorf("%s: want ErrInvalid, got %v", name, err)
		}
	}
}

func TestEstimateIsInputOnly(t *testing.T) {
	// "user" (4 chars) + "abcdefgh" (8 chars) = 12 chars -> 3 tokens, 1 message -> 4 overhead.
	body := `{"model":"auto","messages":[{"role":"user","content":"abcdefgh"}]}`
	req, err := Parse([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	if want := int64(3 + 4); req.EstimatedTokens != want {
		t.Fatalf("estimate = %d, want %d", req.EstimatedTokens, want)
	}
	// max_tokens in body does NOT affect the input estimate.
	body = `{"model":"auto","max_tokens":10,"messages":[{"role":"user","content":"abcdefgh"}]}`
	req, _ = Parse([]byte(body))
	if want := int64(3 + 4); req.EstimatedTokens != want {
		t.Fatalf("estimate with max_tokens = %d, want %d", req.EstimatedTokens, want)
	}
}

func TestForwardBodyForcesUsageOnStreams(t *testing.T) {
	body := `{"model":"auto","stream":true,"stream_options":{"foo":1},"messages":[{"role":"user","content":"hi"}]}`
	req, err := Parse([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	if req.ClientWantsUsage {
		t.Fatal("client did not ask for usage")
	}
	out, err := req.ForwardBody()
	if err != nil {
		t.Fatal(err)
	}
	var decoded struct {
		StreamOptions map[string]any `json:"stream_options"`
	}
	if err := json.Unmarshal(out, &decoded); err != nil {
		t.Fatal(err)
	}
	if decoded.StreamOptions["include_usage"] != true || decoded.StreamOptions["foo"] != float64(1) {
		t.Fatalf("stream_options = %v", decoded.StreamOptions)
	}
}

func TestForwardBodyUnchangedForNonStream(t *testing.T) {
	body := `{"model":"auto","messages":[{"role":"user","content":"hi"}]}`
	req, _ := Parse([]byte(body))
	out, _ := req.ForwardBody()
	if string(out) != body {
		t.Fatalf("body changed: %s", out)
	}
}
