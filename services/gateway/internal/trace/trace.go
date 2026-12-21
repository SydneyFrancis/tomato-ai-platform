// Package trace emits trace events to a Redis stream without ever blocking a request.
package trace

import (
	"context"
	"encoding/json"
	"log/slog"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	bufferSize   = 4096
	writeTimeout = 500 * time.Millisecond
	eventField   = "event"
	sourceName   = "gateway"
)

// Event follows contracts/schemas/trace-event.schema.json. The gateway only
// emits events for requests it answers itself (rejections, upstream failures);
// ai-service emits the event for every request it serves.
type Event struct {
	ID        string  `json:"id"`
	TS        string  `json:"ts"`
	Source    string  `json:"source"`
	TeamID    string  `json:"team_id,omitempty"`
	KeyID     string  `json:"key_id,omitempty"`
	Status    int     `json:"status"`
	ErrorCode string  `json:"error_code,omitempty"`
	Stream    bool    `json:"stream"`
	LatencyMS float64 `json:"latency_ms"`
	GatewayMS float64 `json:"gateway_ms"`
}

// Emitter queues events in memory and writes them from one goroutine.
type Emitter struct {
	rdb    *redis.Client
	stream string
	maxLen int64
	events chan Event
	onDrop func()
	log    *slog.Logger
}

// NewEmitter returns an emitter; call Run to start writing.
func NewEmitter(rdb *redis.Client, stream string, maxLen int64, onDrop func(), log *slog.Logger) *Emitter {
	return &Emitter{rdb: rdb, stream: stream, maxLen: maxLen, events: make(chan Event, bufferSize), onDrop: onDrop, log: log}
}

// NewEvent starts an event for a request received at start.
func NewEvent(requestID string, start time.Time) Event {
	return Event{ID: requestID, TS: start.UTC().Format(time.RFC3339Nano), Source: sourceName}
}

// Emit queues an event, dropping it when the buffer is full.
func (e *Emitter) Emit(ev Event) {
	select {
	case e.events <- ev:
	default:
		e.onDrop()
	}
}

// Run writes queued events until ctx is cancelled.
func (e *Emitter) Run(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			return
		case ev := <-e.events:
			e.write(ev)
		}
	}
}

func (e *Emitter) write(ev Event) {
	payload, err := json.Marshal(ev)
	if err != nil {
		e.onDrop()
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), writeTimeout)
	defer cancel()
	err = e.rdb.XAdd(ctx, &redis.XAddArgs{
		Stream: e.stream,
		MaxLen: e.maxLen,
		Approx: true,
		Values: map[string]any{eventField: payload},
	}).Err()
	if err != nil {
		e.onDrop()
		e.log.Warn("trace write failed", "error", err)
	}
}
