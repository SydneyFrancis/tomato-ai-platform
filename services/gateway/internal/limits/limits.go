// Package limits enforces API keys, per-key rate limits and team budgets in
// Redis with one Lua call per request, and settles real usage afterwards.
package limits

import (
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"fmt"
	"strconv"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	OutcomeOK           = "ok"
	OutcomeInvalidKey   = "invalid_key"
	OutcomeTeamDisabled = "team_disabled"
	OutcomeRateLimit    = "rate_limit_rpm"
	OutcomeBudgetTokens = "budget_tokens"
	OutcomeBudgetINR    = "budget_inr"
)

const (
	apiKeyPrefix   = "apikey:"
	budgetPrefix   = "bud:"
	reservedPrefix = "reserved:"
	secondsPerSlot = 60
	// Entries kept in usage.events while platform is down.
	usageStreamLen = 100_000
	// Reservations a crashed gateway left behind disappear after this time without requests.
	reservationTTL = 15 * time.Minute
)

//go:embed admit.lua
var admitSource string

//go:embed settle.lua
var settleSource string

//go:embed release.lua
var releaseSource string

var (
	admitScript   = redis.NewScript(admitSource)
	settleScript  = redis.NewScript(settleSource)
	releaseScript = redis.NewScript(releaseSource)
)

// Decision is the result of admission.
type Decision struct {
	Outcome         string
	KeyID           string
	TenantID        int64 // 0 when the key is unknown
	RetryAfter      int
	RemainingTokens int64
	RoutingPolicy   string
	BudgetPolicy    string
}

// Limits talks to Redis.
type Limits struct {
	rdb *redis.Client
}

// New returns a Limits instance.
func New(rdb *redis.Client) *Limits {
	return &Limits{rdb: rdb}
}

// HashKey is how API keys are stored: only their SHA-256 is ever in Redis.
func HashKey(apiKey string) string {
	sum := sha256.Sum256([]byte(apiKey))
	return hex.EncodeToString(sum[:])
}

// Admit checks the key, the rpm limit and the team budget gate.
// It atomically reserves estimatedTokens so concurrent requests cannot all
// slip past the budget gate. After OutcomeOK the caller must Release them.
func (l *Limits) Admit(ctx context.Context, apiKey string, now time.Time, estimatedTokens int64) (Decision, error) {
	reply, err := admitScript.Run(ctx, l.rdb, []string{apiKeyPrefix + HashKey(apiKey)},
		now.Unix()/secondsPerSlot, estimatedTokens, int(reservationTTL.Seconds())).StringSlice()
	if err != nil {
		return Decision{}, fmt.Errorf("admit: %w", err)
	}
	if len(reply) != 6 {
		return Decision{}, fmt.Errorf("admit: unexpected reply %v", reply)
	}
	tenantID, err := strconv.ParseInt(reply[2], 10, 64)
	if err != nil {
		return Decision{}, fmt.Errorf("admit: tenant_id is not a number: %w", err)
	}
	remaining, _ := strconv.ParseInt(reply[3], 10, 64)
	d := Decision{
		Outcome:         reply[0],
		KeyID:           reply[1],
		TenantID:        tenantID,
		RemainingTokens: remaining,
		RoutingPolicy:   reply[4],
		BudgetPolicy:    reply[5],
	}
	if d.Outcome == OutcomeRateLimit {
		d.RetryAfter = secondsPerSlot - int(now.Unix()%secondsPerSlot)
	}
	return d, nil
}

// Usage is what one answered request consumed.
type Usage struct {
	TenantID         int64
	KeyID            string
	RequestID        string
	Model            string
	PromptTokens     int64
	CompletionTokens int64
}

// Settle adds real usage to the team's budget and to the ledger stream.
func (l *Limits) Settle(ctx context.Context, u Usage) error {
	err := settleScript.Run(ctx, l.rdb, []string{budgetPrefix + strconv.FormatInt(u.TenantID, 10)},
		u.Model, u.PromptTokens, u.CompletionTokens, u.TenantID, u.RequestID, u.KeyID, usageStreamLen).Err()
	if err != nil {
		return fmt.Errorf("settle: %w", err)
	}
	return nil
}

// Release gives back the tokens that Admit reserved for one request.
func (l *Limits) Release(ctx context.Context, tenantID, estimatedTokens int64) error {
	key := reservedPrefix + strconv.FormatInt(tenantID, 10)
	if err := releaseScript.Run(ctx, l.rdb, []string{key}, estimatedTokens).Err(); err != nil {
		return fmt.Errorf("release: %w", err)
	}
	return nil
}

// Ping reports whether Redis is reachable.
func (l *Limits) Ping(ctx context.Context) error {
	return l.rdb.Ping(ctx).Err()
}
