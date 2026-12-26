// Command mock-provider is an OpenAI-compatible fake LLM used for tests and
// load tests: no cost, deterministic output, configurable latency and failures.
//
// Per-request behaviour via the X-Mock-Behavior header:
//
//	429      answer 429 rate_limit_exceeded
//	500      answer 500 server_error
//	timeout  never answer (until the caller gives up)
//
// X-Mock-Script (JSON) overrides: reply, tool_call{name,arguments},
// prompt_tokens, completion_tokens, model, fail (429/500/timeout),
// first_token_ms, token_ms.
package main

import (
	"cmp"
	"encoding/json"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const (
	defaultListenAddr   = ":9000"
	defaultFirstTokenMS = 50
	defaultTokenMS      = 10
	defaultModel        = "mock-small"
	behaviorHeader      = "X-Mock-Behavior"
	scriptHeader        = "X-Mock-Script"
	providerHeader      = "X-Tomato-Provider"
	providerName        = "mock"
	charsPerToken       = 4
	perMessageTokens    = 4
	healthcheckArg      = "-healthcheck"
	toolCallID          = "call_mock_1"
	toolCallTokens      = 5
)

var replyWords = strings.Fields("This is a deterministic reply from the Tomato mock provider.")

type mockScript struct {
	Reply            string          `json:"reply"`
	ToolCall         *scriptToolCall `json:"tool_call"`
	PromptTokens     *int            `json:"prompt_tokens"`
	CompletionTokens *int            `json:"completion_tokens"`
	Model            string          `json:"model"`
	Fail             string          `json:"fail"`
	FirstTokenMS     *int            `json:"first_token_ms"`
	TokenMS          *int            `json:"token_ms"`
}

type scriptToolCall struct {
	Name      string `json:"name"`
	Arguments string `json:"arguments"`
}

// parseScript returns an empty script, which changes nothing, when the header
// is missing or not valid JSON.
func parseScript(h string) mockScript {
	var s mockScript
	if json.Unmarshal([]byte(h), &s) != nil {
		return mockScript{}
	}
	return s
}

func orDefault[T any](override *T, fallback T) T {
	if override != nil {
		return *override
	}
	return fallback
}

func milliseconds(override *int, fallback time.Duration) time.Duration {
	if override == nil {
		return fallback
	}
	return time.Duration(*override) * time.Millisecond
}

type messageToolCall struct {
	Function struct {
		Name string `json:"name"`
	} `json:"function"`
}

type message struct {
	Role      string            `json:"role"`
	Content   any               `json:"content"`
	ToolCalls []messageToolCall `json:"tool_calls,omitempty"`
}

type tool struct {
	Function struct {
		Name string `json:"name"`
	} `json:"function"`
}

type chatRequest struct {
	Model         string    `json:"model"`
	Messages      []message `json:"messages"`
	Stream        bool      `json:"stream"`
	StreamOptions *struct {
		IncludeUsage bool `json:"include_usage"`
	} `json:"stream_options"`
	Tools []tool `json:"tools"`
}

type server struct {
	firstToken time.Duration
	perToken   time.Duration
	log        *slog.Logger
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == healthcheckArg {
		os.Exit(healthcheck())
	}
	s := &server{
		firstToken: time.Duration(envInt("MOCK_FIRST_TOKEN_MS", defaultFirstTokenMS)) * time.Millisecond,
		perToken:   time.Duration(envInt("MOCK_TOKEN_MS", defaultTokenMS)) * time.Millisecond,
		log:        slog.New(slog.NewJSONHandler(os.Stdout, nil)),
	}
	mux := http.NewServeMux()
	mux.HandleFunc("POST /v1/chat/completions", s.chat)
	mux.HandleFunc("GET /v1/models", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{"object": "list", "data": []any{map[string]any{"id": defaultModel, "object": "model"}}})
	})
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusOK) })
	addr := envStr("LISTEN_ADDR", defaultListenAddr)
	s.log.Info("mock provider listening", "addr", addr)
	if err := http.ListenAndServe(addr, mux); err != nil {
		s.log.Error("server stopped", "error", err)
		os.Exit(1)
	}
}

func (s *server) chat(w http.ResponseWriter, r *http.Request) {
	var req chatRequest
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil || len(req.Messages) == 0 {
		writeError(w, http.StatusBadRequest, "invalid_request_error", "invalid body")
		return
	}

	script := parseScript(r.Header.Get(scriptHeader))

	switch cmp.Or(script.Fail, r.Header.Get(behaviorHeader)) {
	case "429":
		w.Header().Set("Retry-After", "1")
		writeError(w, http.StatusTooManyRequests, "rate_limit_exceeded", "mock rate limit")
		return
	case "500":
		writeError(w, http.StatusInternalServerError, "server_error", "mock server error")
		return
	case "timeout":
		<-r.Context().Done()
		return
	}

	model := req.Model
	if model == "" || model == "auto" {
		model = defaultModel
	}
	model = cmp.Or(script.Model, model)

	id := fmt.Sprintf("chatcmpl-mock-%d", time.Now().UnixNano())
	created := time.Now().Unix()
	promptTokens := orDefault(script.PromptTokens, estimatePrompt(req.Messages))

	call := script.ToolCall
	if call == nil {
		call = nextToolCall(req.Messages, req.Tools)
	}
	words := replyWords
	switch {
	case script.Reply != "":
		call = nil
		words = strings.Fields(script.Reply)
	case call == nil && looksLikeJudge(req.Messages):
		words = []string{"0.85"}
	}
	completionTokens := len(words)
	if call != nil {
		completionTokens = toolCallTokens
	}
	completionTokens = orDefault(script.CompletionTokens, completionTokens)

	usage := map[string]int{"prompt_tokens": promptTokens, "completion_tokens": completionTokens, "total_tokens": promptTokens + completionTokens}
	w.Header().Set(providerHeader, providerName)

	if !sleep(r, milliseconds(script.FirstTokenMS, s.firstToken)) {
		return
	}
	if !req.Stream {
		msg := map[string]any{"role": "assistant", "content": strings.Join(words, " ")}
		finish := "stop"
		if call != nil {
			msg = map[string]any{"role": "assistant", "content": nil, "tool_calls": []any{toolCall(call.Name, call.Arguments)}}
			finish = "tool_calls"
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"id": id, "object": "chat.completion", "created": created, "model": model,
			"choices": []any{map[string]any{"index": 0, "message": msg, "finish_reason": finish}},
			"usage":   usage,
		})
		return
	}

	w.Header().Set("Content-Type", "text/event-stream")
	w.Header().Set("Cache-Control", "no-cache")
	w.WriteHeader(http.StatusOK)
	rc := http.NewResponseController(w)
	send := func(choices []any, u map[string]int) bool {
		payload, _ := json.Marshal(map[string]any{
			"id": id, "object": "chat.completion.chunk", "created": created, "model": model,
			"choices": choices, "usage": u,
		})
		if _, err := fmt.Fprintf(w, "data: %s\n\n", payload); err != nil {
			return false
		}
		return rc.Flush() == nil
	}
	sendDelta := func(delta map[string]any, finish any) bool {
		return send([]any{map[string]any{"index": 0, "delta": delta, "finish_reason": finish}}, nil)
	}
	includeUsage := req.StreamOptions != nil && req.StreamOptions.IncludeUsage
	finish := "stop"
	if call != nil {
		finish = "tool_calls"
		args := map[string]any{"index": 0, "function": map[string]any{"arguments": call.Arguments}}
		if !sendDelta(map[string]any{"role": "assistant", "tool_calls": []any{toolCall(call.Name, "")}}, nil) ||
			!sendDelta(map[string]any{"tool_calls": []any{args}}, nil) {
			return
		}
	} else {
		perToken := milliseconds(script.TokenMS, s.perToken)
		for i, word := range words {
			delta := map[string]any{"content": " " + word}
			if i == 0 {
				delta = map[string]any{"role": "assistant", "content": word}
			}
			if !sendDelta(delta, nil) || !sleep(r, perToken) {
				return
			}
		}
	}
	if !sendDelta(map[string]any{}, finish) {
		return
	}
	if includeUsage && !send([]any{}, usage) {
		return
	}
	_, _ = fmt.Fprint(w, "data: [DONE]\n\n")
	_ = rc.Flush()
}

func looksLikeJudge(msgs []message) bool {
	for i := len(msgs) - 1; i >= 0; i-- {
		if s, ok := msgs[i].Content.(string); ok && msgs[i].Role == "user" {
			return strings.HasSuffix(strings.TrimSpace(s), "Score:")
		}
	}
	return false
}

// nextToolCall picks the first tool the assistant has not called yet.
func nextToolCall(msgs []message, tools []tool) *scriptToolCall {
	called := map[string]bool{}
	for _, m := range msgs {
		if m.Role == "assistant" {
			for _, tc := range m.ToolCalls {
				called[tc.Function.Name] = true
			}
		}
	}
	for _, t := range tools {
		if !called[t.Function.Name] {
			return &scriptToolCall{Name: t.Function.Name, Arguments: "{}"}
		}
	}
	return nil
}

func toolCall(name, arguments string) map[string]any {
	return map[string]any{
		"index": 0, "id": toolCallID, "type": "function",
		"function": map[string]any{"name": name, "arguments": arguments},
	}
}

func estimatePrompt(messages []message) int {
	chars := 0
	for _, m := range messages {
		if s, ok := m.Content.(string); ok {
			chars += utf8.RuneCountInString(s)
		}
	}
	return (chars+charsPerToken-1)/charsPerToken + len(messages)*perMessageTokens
}

func sleep(r *http.Request, d time.Duration) bool {
	if d <= 0 {
		return true
	}
	select {
	case <-time.After(d):
		return true
	case <-r.Context().Done():
		return false
	}
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]any{"error": map[string]any{"message": message, "type": code, "code": code}})
}

func envStr(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func envInt(key string, fallback int) int {
	n, err := strconv.Atoi(os.Getenv(key))
	if err != nil || n < 0 {
		return fallback
	}
	return n
}

func healthcheck() int {
	_, port, err := net.SplitHostPort(envStr("LISTEN_ADDR", defaultListenAddr))
	if err != nil {
		return 1
	}
	client := http.Client{Timeout: 2 * time.Second}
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
