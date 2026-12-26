// Package trace emits trace events to a Redis stream without ever blocking a request.
package trace

import (
	"context"
	"encoding/json"
	"log/slog"
	"strconv"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	bufferSize   = 4096
	writeTimeout = 500 * time.Millisecond
	streamPrefix = "trace.events:"
	eventField   = "event"
	sourceName   = "gateway"
)

// Event is the JSON written to the trace stream of the tenant. The gateway only
// emits events for requests it answers itself (rejections, upstream failures);
// ai-service emits the event for every request it serves.
type Event struct {
	ID        string  `json:"id"`
	TS        string  `json:"ts"`
	Source    string  `json:"source"`
	TenantID  int64   `json:"tenant_id"` // 0, the platform itself, when the API key is unknown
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
	maxLen int64
	events chan Event
	onDrop func()
	log    *slog.Logger
}

// NewEmitter returns an emitter; call Run to start writing.
func NewEmitter(rdb *redis.Client, maxLen int64, onDrop func(), log *slog.Logger) *Emitter {
	return &Emitter{rdb: rdb, maxLen: maxLen, events: make(chan Event, bufferSize), onDrop: onDrop, log: log}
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

// Run writes queued events until ctx is cancelled, then writes what is still
// queued and returns.
func (e *Emitter) Run(ctx context.Context) {
	for {
		select {
		case <-ctx.Done():
			e.drain()
			return
		case ev := <-e.events:
			e.write(ev)
		}
	}
}

func (e *Emitter) drain() {
	for {
		select {
		case ev := <-e.events:
			e.write(ev)
		default:
			return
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
		Stream: streamPrefix + strconv.FormatInt(ev.TenantID, 10),
		MaxLen: e.maxLen,
		Approx: true,
		Values: map[string]any{eventField: payload},
	}).Err()
	if err != nil {
		e.onDrop()
		e.log.Warn("trace write failed", "error", err)
	}
}
