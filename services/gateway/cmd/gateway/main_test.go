package main

import (
	"context"
	"io"
	"log/slog"
	"net"
	"net/http"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

const (
	testTimeout  = 5 * time.Second
	shortTimeout = 50 * time.Millisecond
)

// startServe runs serve with one request already in flight. The handler sends
// "first ", then waits for release before sending "last".
func startServe(t *testing.T, drainTimeout time.Duration) (resp *http.Response, release, stop func(), result chan error) {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	gate := make(chan struct{})
	release = sync.OnceFunc(func() { close(gate) })
	srv := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, "first ")
		_ = http.NewResponseController(w).Flush()
		<-gate
		_, _ = io.WriteString(w, "last")
	})}
	ctx, stop := context.WithCancel(context.Background())
	result = make(chan error, 1)
	go func() { result <- serve(ctx, srv, listener, drainTimeout) }()

	client := &http.Client{Timeout: testTimeout}
	resp, err = client.Get("http://" + listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		stop()
		release()
		resp.Body.Close()
		srv.Close()
	})
	return resp, release, stop, result
}

func TestServeWaitsForActiveRequest(t *testing.T) {
	resp, release, stop, result := startServe(t, testTimeout)

	stop()
	select {
	case err := <-result:
		t.Fatalf("serve returned (%v) while a request was active", err)
	case <-time.After(shortTimeout):
	}
	release()

	body, err := io.ReadAll(resp.Body)
	if err != nil || string(body) != "first last" {
		t.Fatalf("body = %q, error = %v", body, err)
	}
	if err := <-result; err != nil {
		t.Fatalf("serve = %v, want nil after a complete drain", err)
	}
}

func TestServeReportsDrainTimeout(t *testing.T) {
	_, _, stop, result := startServe(t, shortTimeout)
	stop()
	select {
	case err := <-result:
		if err == nil {
			t.Fatal("serve = nil, want an error when a request outlives the drain")
		}
	case <-time.After(testTimeout):
		t.Fatal("serve did not give up after the drain timeout")
	}
}

func TestFinishWaitsForSettlement(t *testing.T) {
	bg := startBackground(func(ctx context.Context) { <-ctx.Done() })
	var settled atomic.Bool
	bg.settlements.Go(func() {
		time.Sleep(shortTimeout)
		settled.Store(true)
	})

	start := time.Now()
	bg.finish(testTimeout, slog.New(slog.DiscardHandler))

	if !settled.Load() {
		t.Fatal("finish returned before the settlement completed")
	}
	if time.Since(start) >= testTimeout {
		t.Fatal("finish used the whole timeout: the trace writer was never stopped")
	}
}

func TestFinishWaitsForTraces(t *testing.T) {
	var written atomic.Bool
	bg := startBackground(func(ctx context.Context) {
		<-ctx.Done()
		time.Sleep(shortTimeout)
		written.Store(true)
	})

	bg.finish(testTimeout, slog.New(slog.DiscardHandler))

	if !written.Load() {
		t.Fatal("finish returned before queued traces were written")
	}
}

func TestFinishGivesUpAfterTimeout(t *testing.T) {
	bg := startBackground(func(ctx context.Context) { <-ctx.Done() })
	stuck := make(chan struct{})
	defer close(stuck)
	bg.settlements.Go(func() { <-stuck })

	start := time.Now()
	bg.finish(shortTimeout, slog.New(slog.DiscardHandler))

	if time.Since(start) >= testTimeout {
		t.Fatal("finish did not give up on a stuck settlement")
	}
}

func TestWaitFor(t *testing.T) {
	var wg sync.WaitGroup
	release := make(chan struct{})
	wg.Go(func() { <-release })

	ctx, cancel := context.WithTimeout(context.Background(), shortTimeout)
	defer cancel()
	if waitFor(ctx, &wg) {
		t.Fatal("waitFor = true while work is unfinished")
	}
	close(release)
	if !waitFor(context.Background(), &wg) {
		t.Fatal("waitFor = false after work finished")
	}
}
