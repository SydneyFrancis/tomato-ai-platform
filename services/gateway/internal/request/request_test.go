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

func TestParseExtractsModelAndStream(t *testing.T) {
	body := `{"model":"gpt-4o","messages":[{"role":"user","content":"hi"}],"stream":true}`
	req, err := Parse([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	if req.Model != "gpt-4o" {
		t.Fatalf("model = %q, want gpt-4o", req.Model)
	}
	if !req.Stream {
		t.Fatal("stream should be true")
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
