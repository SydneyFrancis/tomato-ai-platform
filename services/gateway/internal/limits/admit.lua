-- Admission in one round trip: key lookup, per-key rpm, team budget gate.
-- Checks the budget and reserves the estimated input in one step, so
-- concurrent requests cannot all pass the gate. Exact token counting happens
-- in ai-service. The gateway releases the reservation when the request ends.
-- A limit of 0 means no budget: every request is refused.
-- KEYS[1] apikey:{sha256(api_key)}
-- ARGV[1] length of the rate limit window in seconds. It starts with a key's first request.
-- ARGV[2] estimated tokens for this request (reservation)
-- ARGV[3] seconds after which reservations expire when no request comes in
-- Returns {outcome, key_id, tenant_id, remaining_tokens, routing_policy, budget_policy}.
-- With rate_limit_rpm the fourth value is the seconds until the window ends.

local key = redis.call('HMGET', KEYS[1], 'key_id', 'tenant_id', 'rpm', 'status')
local key_id, tenant_id = key[1], key[2]
if not key_id or not tenant_id or (key[4] and key[4] ~= 'active') then
  return {'invalid_key', '', '0', '0', '', ''}
end

local team = redis.call('HMGET', 'tenant:' .. tenant_id, 'status', 'tok_limit', 'inr_limit_micro', 'routing_policy', 'budget_policy')
if not team[1] then
  return {'invalid_key', '', '0', '0', '', ''}
end
if team[1] ~= 'active' then
  return {'team_disabled', key_id, tenant_id, '0', '', ''}
end
local routing_policy = team[4] or 'default'
local budget_policy = team[5] or 'soft'

local rpm = tonumber(key[3]) or 0
if rpm > 0 then
  local rl_key = 'rl:' .. tenant_id .. ':' .. key_id
  local count = redis.call('INCR', rl_key)
  if count == 1 then
    redis.call('EXPIRE', rl_key, ARGV[1])
  end
  if count > rpm then
    return {'rate_limit_rpm', key_id, tenant_id, tostring(math.max(1, redis.call('TTL', rl_key))), '', ''}
  end
end

local estimated = tonumber(ARGV[2]) or 0
local bud_key = 'bud:' .. tenant_id
local bud = redis.call('HMGET', bud_key, 'tok_used', 'inr_used_micro')
local reserved_key = 'reserved:' .. tenant_id
local tok_used = tonumber(bud[1]) or 0
local inr_used = tonumber(bud[2]) or 0
local tok_reserved = tonumber(redis.call('GET', reserved_key)) or 0
local tok_limit = tonumber(team[2]) or -1
local inr_limit = tonumber(team[3]) or -1

if tok_limit >= 0 and (tok_used + tok_reserved) >= tok_limit then
  return {'budget_tokens', key_id, tenant_id, '0', '', ''}
end
if inr_limit >= 0 and inr_used >= inr_limit then
  return {'budget_inr', key_id, tenant_id, '0', '', ''}
end

if estimated > 0 then
  redis.call('INCRBY', reserved_key, estimated)
  redis.call('EXPIRE', reserved_key, ARGV[3])
end

local remaining_tok = 0
if tok_limit >= 0 then
  -- Without this request's own estimate, because ai-service subtracts its exact input.
  remaining_tok = tok_limit - tok_used - tok_reserved
end
return {'ok', key_id, tenant_id, tostring(remaining_tok), routing_policy, budget_policy}
