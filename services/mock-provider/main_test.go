package main

import (
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const hello = `{"model":"m","messages":[{"role":"user","content":"hello"}]`

func chat(t *testing.T, body, script string) (int, string) {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader(body))
	req.Header.Set(scriptHeader, script)
	w := httptest.NewRecorder()
	(&server{log: slog.New(slog.DiscardHandler)}).chat(w, req)
	return w.Code, w.Body.String()
}

func TestReplies(t *testing.T) {
	tools := `,"tools":[{"function":{"name":"a"}},{"function":{"name":"b"}}]`
	for name, tc := range map[string]struct {
		body, script string
		status       int
		want         []string
	}{
		"default reply": {hello + `}`, "", 200, []string{"deterministic reply", `"finish_reason":"stop"`, `"completion_tokens":10`}},
		"scripted":      {hello + `}`, `{"reply":"one two","prompt_tokens":3,"model":"x"}`, 200, []string{"one two", `"prompt_tokens":3`, `"completion_tokens":2`, `"model":"x"`}},
		"first tool":    {hello + tools + `}`, "", 200, []string{`"name":"a"`, `"finish_reason":"tool_calls"`}},
		"scripted tool": {hello + `}`, `{"tool_call":{"name":"z","arguments":"{}"}}`, 200, []string{`"name":"z"`}},
		"reply wins":    {hello + tools + `}`, `{"reply":"text"}`, 200, []string{`"content":"text"`}},
		"stream":        {hello + `,"stream":true,"stream_options":{"include_usage":true}}`, `{"reply":"a b"}`, 200, []string{`"content":" b"`, `"prompt_tokens"`, "data: [DONE]"}},
		"stream tool":   {hello + tools + `,"stream":true}`, "", 200, []string{`"arguments":"{}"`, `"finish_reason":"tool_calls"`}},
		"failure":       {hello + `}`, `{"fail":"429"}`, 429, []string{"rate_limit_exceeded"}},
		"bad script":    {hello + `}`, `{oops`, 200, []string{"deterministic"}},
		"no messages":   {`{}`, "", 400, []string{"invalid body"}},
		"judge":         {`{"messages":[{"role":"user","content":"rate it. Score:"}]}`, "", 200, []string{`"content":"0.85"`}},
	} {
		t.Run(name, func(t *testing.T) {
			status, body := chat(t, tc.body, tc.script)
			if status != tc.status {
				t.Fatalf("status %d, want %d: %s", status, tc.status, body)
			}
			for _, want := range tc.want {
				if !strings.Contains(body, want) {
					t.Errorf("missing %s in %s", want, body)
				}
			}
		})
	}
}

func TestToolsAreCalledOneAfterAnother(t *testing.T) {
	tools := make([]tool, 2)
	tools[0].Function.Name, tools[1].Function.Name = "a", "b"
	called := message{Role: "assistant", ToolCalls: make([]messageToolCall, 1)}
	called.ToolCalls[0].Function.Name = "a"
	if next := nextToolCall([]message{called}, tools); next == nil || next.Name != "b" {
		t.Fatalf("next = %+v, want b", next)
	}
	if next := nextToolCall([]message{called}, tools[:1]); next != nil {
		t.Fatalf("next = %+v, want none", next)
	}
}
