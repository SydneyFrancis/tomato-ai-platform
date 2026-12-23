// Package sse relays a Server-Sent Events stream event by event and records
// the model and token usage reported by the upstream.
package sse

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io"
)

const readBufferSize = 64 << 10

var (
	dataPrefix = []byte("data:")
	doneMarker = []byte("[DONE]")
	usageField = []byte(`"usage"`)
)

// Usage is the OpenAI usage object.
type Usage struct {
	PromptTokens     int64 `json:"prompt_tokens"`
	CompletionTokens int64 `json:"completion_tokens"`
}

// Result is what the gateway learns from a response.
type Result struct {
	Model string
	Usage *Usage
}

type chunk struct {
	Model   string            `json:"model"`
	Choices []json.RawMessage `json:"choices"`
	Usage   *Usage            `json:"usage"`
}

// Copy relays src to dst one event at a time, flushing after each event so
// the client sees tokens as they arrive. When dropUsageOnly is set, the
// usage-only chunk (no choices) is recorded but not forwarded.
func Copy(dst io.Writer, flush func(), src io.Reader, dropUsageOnly bool) (Result, error) {
	var res Result
	reader := bufio.NewReaderSize(src, readBufferSize)
	var event bytes.Buffer
	emit := func() error {
		if event.Len() == 0 {
			return nil
		}
		keep := inspect(event.Bytes(), &res, dropUsageOnly)
		var err error
		if keep {
			if _, err = dst.Write(event.Bytes()); err == nil {
				flush()
			}
		}
		event.Reset()
		return err
	}
	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 0 {
			event.Write(line)
			if len(bytes.TrimRight(line, "\r\n")) == 0 {
				if err := emit(); err != nil {
					return res, err
				}
			}
		}
		if readErr != nil {
			if err := emit(); err != nil {
				return res, err
			}
			if errors.Is(readErr, io.EOF) {
				return res, nil
			}
			return res, readErr
		}
	}
}

// ParseJSON reads model and usage from a non-streamed response body.
func ParseJSON(body []byte) Result {
	var c chunk
	if err := json.Unmarshal(body, &c); err != nil {
		return Result{}
	}
	return Result{Model: c.Model, Usage: c.Usage}
}

// inspect updates res from one event and reports whether to forward it.
func inspect(event []byte, res *Result, dropUsageOnly bool) bool {
	keep := true
	for _, line := range bytes.Split(event, []byte("\n")) {
		if !bytes.HasPrefix(line, dataPrefix) {
			continue
		}
		payload := bytes.TrimSpace(line[len(dataPrefix):])
		if bytes.Equal(payload, doneMarker) {
			continue
		}
		hasUsage := bytes.Contains(payload, usageField)
		if res.Model != "" && !hasUsage {
			continue
		}
		var c chunk
		if err := json.Unmarshal(payload, &c); err != nil {
			continue
		}
		if c.Model != "" {
			res.Model = c.Model
		}
		if c.Usage != nil {
			res.Usage = c.Usage
			if dropUsageOnly && len(c.Choices) == 0 {
				keep = false
			}
		}
	}
	return keep
}
