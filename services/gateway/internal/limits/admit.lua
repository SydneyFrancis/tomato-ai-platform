-- Admission in one round trip: key lookup, per-key rpm, team budget gate.
-- Checks the budget and reserves the estimated input in one step, so
-- concurrent requests cannot all pass the gate. Exact token counting happens
-- in ai-service. The gateway releases the reservation when the request ends.
-- A limit of 0 means no budget: every request is refused.
-- KEYS[1] apikey:{sha256(api_key)}
-- ARGV[1] length of the sliding rate limit window in seconds
-- ARGV[2] estimated tokens for this request (reservation)
-- ARGV[3] seconds after which reservations expire when no request comes in
-- Returns {outcome, key_id, tenant_id, remaining_tokens, routing_policy, budget_policy}.
-- With rate_limit_rpm the fourth value is the seconds until the next request is allowed.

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
  -- One entry per allowed request of the last window, with its time in milliseconds as score.
  local requests = 'requests:' .. tenant_id .. ':' .. key_id
  local clock = redis.call('TIME')
  local now = clock[1] * 1000 + math.floor(clock[2] / 1000)
  local window = ARGV[1] * 1000
  redis.call('ZREMRANGEBYSCORE', requests, '-inf', now - window)
  local count = redis.call('ZCARD', requests)
  if count >= rpm then
    local oldest = tonumber(redis.call('ZRANGE', requests, 0, 0, 'WITHSCORES')[2])
    return {'rate_limit_rpm', key_id, tenant_id, tostring(math.ceil((oldest + window - now) / 1000)), '', ''}
  end
  redis.call('ZADD', requests, now, clock[1] .. '.' .. clock[2] .. '.' .. count)
  redis.call('PEXPIRE', requests, window)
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
