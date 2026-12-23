package trace

import (
	"context"
	"log/slog"
	"testing"

	"github.com/redis/go-redis/v9"
)

// Nothing listens on this address, so every write fails and is counted by
// onDrop: the count shows how many queued events Run tried to write.
const unreachableRedis = "127.0.0.1:1"

func TestRunWritesQueuedEventsBeforeReturning(t *testing.T) {
	rdb := redis.NewClient(&redis.Options{Addr: unreachableRedis, MaxRetries: -1, DialerRetries: 1})
	defer rdb.Close()
	attempted := 0
	e := NewEmitter(rdb, 100, func() { attempted++ }, slog.New(slog.DiscardHandler))
	const queued = 5
	for range queued {
		e.Emit(Event{})
	}

	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	e.Run(ctx)

	if attempted != queued {
		t.Fatalf("Run tried to write %d of %d queued events", attempted, queued)
	}
}
