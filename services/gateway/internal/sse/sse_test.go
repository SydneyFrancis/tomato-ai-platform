package sse

import (
	"bytes"
	"strings"
	"testing"
)

const stream = "data: {\"model\":\"gpt-x\",\"choices\":[{\"delta\":{\"content\":\"Hi\"}}],\"usage\":null}\n\n" +
	"data: {\"model\":\"gpt-x\",\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}],\"usage\":null}\n\n" +
	"data: {\"model\":\"gpt-x\",\"choices\":[],\"usage\":{\"prompt_tokens\":7,\"completion_tokens\":3}}\n\n" +
	"data: [DONE]\n\n"

func TestCopyRecordsUsageAndDropsUsageChunk(t *testing.T) {
	var out bytes.Buffer
	flushes := 0
	res, err := Copy(&out, func() { flushes++ }, strings.NewReader(stream), true)
	if err != nil {
		t.Fatal(err)
	}
	if res.Model != "gpt-x" || res.Usage == nil || res.Usage.PromptTokens != 7 || res.Usage.CompletionTokens != 3 {
		t.Fatalf("result = %+v usage=%+v", res, res.Usage)
	}
	if strings.Contains(out.String(), "prompt_tokens") {
		t.Fatal("usage-only chunk should have been dropped")
	}
	if !strings.HasSuffix(out.String(), "data: [DONE]\n\n") || flushes != 3 {
		t.Fatalf("unexpected output (%d flushes):\n%s", flushes, out.String())
	}
}

func TestCopyKeepsUsageChunkWhenClientAsked(t *testing.T) {
	var out bytes.Buffer
	if _, err := Copy(&out, func() {}, strings.NewReader(stream), false); err != nil {
		t.Fatal(err)
	}
	if out.String() != stream {
		t.Fatalf("stream changed:\n%s", out.String())
	}
}

func TestParseJSON(t *testing.T) {
	res := ParseJSON([]byte(`{"model":"m","usage":{"prompt_tokens":1,"completion_tokens":2}}`))
	if res.Model != "m" || res.Usage.CompletionTokens != 2 {
		t.Fatalf("%+v", res)
	}
}
