// Package request validates a chat completion body, estimates its token cost
// and prepares the body forwarded to ai-service.
package request

import (
	"encoding/json"
	"errors"
	"fmt"
	"unicode/utf8"
)

const (
	charsPerToken    = 4
	perMessageTokens = 4
)

// ErrInvalid marks a body the gateway rejects with 400.
var ErrInvalid = errors.New("invalid request")

// ChatRequest is the part of the body the gateway needs; unknown fields are kept untouched.
type ChatRequest struct {
	raw              map[string]json.RawMessage
	original         []byte
	Model            string
	Stream           bool
	ClientWantsUsage bool
	EstimatedTokens  int64
}

// Parse validates the body and estimates input tokens as prompt characters / 4
// plus a per-message overhead. Output tokens are not estimated here: ai-service
// caps them from the remaining budget the gateway passes.
func Parse(body []byte) (*ChatRequest, error) {
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(body, &raw); err != nil || raw == nil {
		return nil, fmt.Errorf("%w: body must be a JSON object", ErrInvalid)
	}
	req := &ChatRequest{raw: raw, original: body}
	if err := json.Unmarshal(raw["model"], &req.Model); err != nil || req.Model == "" {
		return nil, fmt.Errorf("%w: 'model' is required", ErrInvalid)
	}
	var messages []any
	if err := json.Unmarshal(raw["messages"], &messages); err != nil || len(messages) == 0 {
		return nil, fmt.Errorf("%w: 'messages' must be a non-empty array", ErrInvalid)
	}
	if s, ok := raw["stream"]; ok {
		if err := json.Unmarshal(s, &req.Stream); err != nil {
			return nil, fmt.Errorf("%w: 'stream' must be a boolean", ErrInvalid)
		}
	}
	if so, ok := raw["stream_options"]; ok {
		var opts struct {
			IncludeUsage bool `json:"include_usage"`
		}
		if err := json.Unmarshal(so, &opts); err != nil {
			return nil, fmt.Errorf("%w: 'stream_options' must be an object", ErrInvalid)
		}
		req.ClientWantsUsage = opts.IncludeUsage
	}
	chars := countChars(messages)
	if t, ok := raw["tools"]; ok {
		var tools any
		if err := json.Unmarshal(t, &tools); err == nil {
			chars += countChars(tools)
		}
	}
	req.EstimatedTokens = int64((chars+charsPerToken-1)/charsPerToken) +
		int64(len(messages))*perMessageTokens
	return req, nil
}

// ForwardBody returns the body for ai-service. Streams always request the
// final usage chunk so the gateway can settle the budget from real counts.
func (r *ChatRequest) ForwardBody() ([]byte, error) {
	if !r.Stream || r.ClientWantsUsage {
		return r.original, nil
	}
	opts := map[string]any{}
	if so, ok := r.raw["stream_options"]; ok {
		if err := json.Unmarshal(so, &opts); err != nil {
			return nil, err
		}
	}
	opts["include_usage"] = true
	encoded, err := json.Marshal(opts)
	if err != nil {
		return nil, err
	}
	r.raw["stream_options"] = encoded
	return json.Marshal(r.raw)
}

func countChars(v any) int {
	switch t := v.(type) {
	case string:
		return utf8.RuneCountInString(t)
	case []any:
		total := 0
		for _, item := range t {
			total += countChars(item)
		}
		return total
	case map[string]any:
		total := 0
		for _, item := range t {
			total += countChars(item)
		}
		return total
	default:
		return 0
	}
}
