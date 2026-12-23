// Package metrics declares the gateway's Prometheus metrics.
package metrics

import (
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
)

var overheadBuckets = []float64{0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1}

var (
	// Requests counts responses by HTTP status and error code ("ok" on success).
	Requests = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "gateway_requests_total",
		Help: "Requests handled by the gateway, by status and error code.",
	}, []string{"status", "code"})

	// Overhead is the time from receiving a request to forwarding it.
	Overhead = promauto.NewHistogram(prometheus.HistogramOpts{
		Name:    "gateway_overhead_seconds",
		Help:    "Time spent in the gateway before forwarding to ai-service.",
		Buckets: overheadBuckets,
	})

	// Upstream is the time until ai-service finished the response.
	Upstream = promauto.NewHistogram(prometheus.HistogramOpts{
		Name: "gateway_upstream_seconds",
		Help: "Time from forwarding to the end of the ai-service response.",
	})

	// InFlight is the number of requests currently being served.
	InFlight = promauto.NewGauge(prometheus.GaugeOpts{
		Name: "gateway_in_flight_requests",
		Help: "Requests currently in flight.",
	})

	// SettleErrors counts failed budget settlements.
	SettleErrors = promauto.NewCounter(prometheus.CounterOpts{
		Name: "gateway_settle_errors_total",
		Help: "Budget settlements that failed.",
	})

	// TracesDropped counts trace events that could not be queued or written.
	TracesDropped = promauto.NewCounter(prometheus.CounterOpts{
		Name: "gateway_traces_dropped_total",
		Help: "Trace events dropped because the buffer was full or Redis failed.",
	})
)
