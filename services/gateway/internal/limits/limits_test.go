package limits

import (
	"context"
	"os"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	apiKey   = "sk-7-test"
	tenantID = int64(7)
)

// These tests run the real Lua scripts, so they need a Redis they may empty:
// TEST_REDIS_URL=redis://localhost:6379/15 go test ./...
func newLimits(t *testing.T, key, team map[string]any) (*Limits, *redis.Client) {
	t.Helper()
	url := os.Getenv("TEST_REDIS_URL")
	if url == "" {
		t.Skip("TEST_REDIS_URL is not set")
	}
	opts, err := redis.ParseURL(url)
	if err != nil {
		t.Fatal(err)
	}
	rdb := redis.NewClient(opts)
	t.Cleanup(func() { _ = rdb.Close() })
	ctx := context.Background()
	if err := rdb.FlushDB(ctx).Err(); err != nil {
		t.Fatal(err)
	}
	record := map[string]any{"key_id": "key_1", "tenant_id": tenantID, "rpm": 0, "status": "active"}
	for name, value := range key {
		record[name] = value
	}
	rdb.HSet(ctx, apiKeyPrefix+HashKey(apiKey), record)
	settings := map[string]any{"status": "active", "tok_limit": 1_000_000, "inr_limit_micro": 1_000_000_000}
	for name, value := range team {
		settings[name] = value
	}
	rdb.HSet(ctx, "tenant:7", settings)
	rdb.HSet(ctx, "price:m", "in_micro_per_1k", 1000, "out_micro_per_1k", 2000)
	rdb.HSet(ctx, "price:__default__", "in_micro_per_1k", 10_000, "out_micro_per_1k", 10_000)
	return New(rdb), rdb
}

func admit(t *testing.T, l *Limits, key string) Decision {
	t.Helper()
	d, err := l.Admit(context.Background(), key, 0)
	if err != nil {
		t.Fatal(err)
	}
	return d
}

func TestAdmitOutcomes(t *testing.T) {
	for name, tc := range map[string]struct {
		key, team, used map[string]any
		apiKey          string
		want            string
	}{
		"active key":      {want: OutcomeOK},
		"unknown key":     {apiKey: "sk-7-other", want: OutcomeInvalidKey},
		"revoked key":     {key: map[string]any{"status": "revoked"}, want: OutcomeInvalidKey},
		"disabled team":   {team: map[string]any{"status": "disabled"}, want: OutcomeTeamDisabled},
		"tokens left":     {team: map[string]any{"tok_limit": 100}, used: map[string]any{"tok_used": 99}, want: OutcomeOK},
		"tokens used up":  {team: map[string]any{"tok_limit": 100}, used: map[string]any{"tok_used": 100}, want: OutcomeBudgetTokens},
		"money used up":   {team: map[string]any{"inr_limit_micro": 5}, used: map[string]any{"inr_used_micro": 5}, want: OutcomeBudgetINR},
		"no token budget": {team: map[string]any{"tok_limit": 0}, want: OutcomeBudgetTokens},
		"no money budget": {team: map[string]any{"inr_limit_micro": 0}, want: OutcomeBudgetINR},
	} {
		t.Run(name, func(t *testing.T) {
			l, rdb := newLimits(t, tc.key, tc.team)
			if tc.used != nil {
				rdb.HSet(context.Background(), "bud:7", tc.used)
			}
			key := tc.apiKey
			if key == "" {
				key = apiKey
			}
			if got := admit(t, l, key); got.Outcome != tc.want {
				t.Fatalf("outcome = %s, want %s", got.Outcome, tc.want)
			}
		})
	}
}

func TestAdmitReturnsWhatAIServiceNeeds(t *testing.T) {
	l, rdb := newLimits(t, nil, map[string]any{"tok_limit": 100, "routing_policy": "cheapest", "budget_policy": "hard"})
	rdb.HSet(context.Background(), "bud:7", "tok_used", 40)
	want := Decision{Outcome: OutcomeOK, KeyID: "key_1", TenantID: tenantID, RemainingTokens: 60, RoutingPolicy: "cheapest", BudgetPolicy: "hard"}
	if got := admit(t, l, apiKey); got != want {
		t.Fatalf("got %+v, want %+v", got, want)
	}
}

func TestReservationsHoldBudgetUntilReleased(t *testing.T) {
	l, rdb := newLimits(t, nil, map[string]any{"tok_limit": 100})
	ctx := context.Background()
	reserve := func(want string, remaining int64) {
		t.Helper()
		got, err := l.Admit(ctx, apiKey, 60)
		if err != nil || got.Outcome != want || got.RemainingTokens != remaining {
			t.Fatalf("got %+v (%v), want %s with %d left", got, err, want, remaining)
		}
	}
	reserve(OutcomeOK, 100) // its own estimate is not taken off: ai-service subtracts the exact input
	reserve(OutcomeOK, 40)
	reserve(OutcomeBudgetTokens, 0)
	if ttl := rdb.TTL(ctx, "reserved:7").Val(); ttl <= 0 || ttl > reservationTTL {
		t.Fatalf("reservations of a crashed gateway would stay: ttl %v", ttl)
	}
	for range 3 { // once more than reserved, as after an expiry: must not go below zero
		if err := l.Release(ctx, tenantID, 60); err != nil {
			t.Fatal(err)
		}
	}
	if left := rdb.Get(ctx, "reserved:7").Val(); left != "0" {
		t.Fatalf("still reserved: %s", left)
	}
	reserve(OutcomeOK, 100)
}

func TestRateLimitLooksAtTheLastMinute(t *testing.T) {
	l, rdb := newLimits(t, map[string]any{"rpm": 2}, nil)
	ctx, requests := context.Background(), "requests:7:key_1"
	ago := func(d time.Duration) redis.Z {
		return redis.Z{Score: float64(time.Now().Add(-d).UnixMilli()), Member: d.String()}
	}
	rdb.ZAdd(ctx, requests, ago(61*time.Second), ago(15*time.Second)) // the first one no longer counts
	if got := admit(t, l, apiKey); got.Outcome != OutcomeOK {
		t.Fatalf("second request of this minute: %s", got.Outcome)
	}
	for range 3 { // refused requests do not make the wait longer
		got := admit(t, l, apiKey)
		if got.Outcome != OutcomeRateLimit || got.RetryAfter < 44 || got.RetryAfter > 46 || got.RemainingTokens != 0 {
			t.Fatalf("got %+v, want to retry after 45 s", got)
		}
	}
	if ttl := rdb.TTL(ctx, requests).Val(); ttl <= 0 || ttl > rateWindow {
		t.Fatalf("the entries would stay: ttl %v", ttl)
	}
}

func TestSettleChargesTheBudgetAndWritesTheLedger(t *testing.T) {
	l, rdb := newLimits(t, nil, nil)
	ctx := context.Background()
	for _, u := range []Usage{
		{TenantID: tenantID, KeyID: "key_1", RequestID: "r1", Model: "m", PromptTokens: 1500, CompletionTokens: 250},
		{TenantID: tenantID, KeyID: "key_1", RequestID: "r2", Model: "unlisted", PromptTokens: 1, CompletionTokens: 0},
	} {
		if err := l.Settle(ctx, u); err != nil {
			t.Fatal(err)
		}
	}
	// 1500 at 1000 and 250 at 2000 per 1k is 2000. One token at the default price is 10.
	if used := rdb.HGetAll(ctx, "bud:7").Val(); used["tok_used"] != "1751" || used["inr_used_micro"] != "2010" {
		t.Fatalf("budget = %v", used)
	}
	ledger := rdb.XRange(ctx, "usage.events", "-", "+").Val()
	if len(ledger) != 2 || ledger[0].Values["request_id"] != "r1" || ledger[0].Values["key_id"] != "key_1" ||
		ledger[0].Values["tenant_id"] != "7" || ledger[0].Values["tokens"] != "1750" || ledger[0].Values["cost_micro"] != "2000" {
		t.Fatalf("ledger = %+v", ledger)
	}
}

func TestEachBudgetThresholdAlertsOnce(t *testing.T) {
	l, rdb := newLimits(t, nil, map[string]any{"inr_limit_micro": 1000})
	ctx := context.Background()
	for range 12 { // 100 micro-INR each: passes 80% and then 100%
		if err := l.Settle(ctx, Usage{TenantID: tenantID, Model: "m", PromptTokens: 100}); err != nil {
			t.Fatal(err)
		}
	}
	alerts := rdb.XRange(ctx, "budget.alerts", "-", "+").Val()
	if len(alerts) != 2 || alerts[0].Values["threshold"] != "80" || alerts[1].Values["threshold"] != "100" {
		t.Fatalf("alerts = %+v", alerts)
	}
}

func TestParallelSettlementsLoseNothing(t *testing.T) {
	l, rdb := newLimits(t, nil, nil)
	ctx := context.Background()
	errs := make(chan error, 100)
	for range cap(errs) {
		go func() { errs <- l.Settle(ctx, Usage{TenantID: tenantID, Model: "m", PromptTokens: 7}) }()
	}
	for range cap(errs) {
		if err := <-errs; err != nil {
			t.Fatal(err)
		}
	}
	if used := rdb.HGet(ctx, "bud:7", "tok_used").Val(); used != "700" {
		t.Fatalf("tok_used = %s, want 700", used)
	}
}
