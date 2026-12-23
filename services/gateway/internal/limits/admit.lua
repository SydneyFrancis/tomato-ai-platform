-- Admission in one round trip: key lookup, per-key rpm, team budget check.
-- No reservation: the gateway passes the remaining budget to ai-service,
-- which caps output tokens. Settlement adds real usage after the response.
-- Keyspace: contracts/redis-keyspace.md
-- KEYS[1] apikey:{sha256(api_key)}
-- ARGV[1] input token estimate
-- ARGV[2] current epoch minute
-- Returns {outcome, key_id, tenant_id, remaining_tokens, routing_policy}

local key = redis.call('HMGET', KEYS[1], 'key_id', 'tenant_id', 'rpm', 'status')
local key_id, tenant_id = key[1], key[2]
if not key_id or not tenant_id or (key[4] and key[4] ~= 'active') then
  return {'invalid_key', '', '0', '0', ''}
end

local team = redis.call('HMGET', 'tenant:' .. tenant_id, 'status', 'tok_limit', 'inr_limit_micro', 'routing_policy')
if not team[1] then
  -- No tenant record means no known limits, so refuse instead of allowing everything.
  return {'invalid_key', '', '0', '0', ''}
end
if team[1] ~= 'active' then
  return {'team_disabled', key_id, tenant_id, '0', ''}
end
local routing_policy = team[4] or 'default'

local rpm = tonumber(key[3]) or 0
if rpm > 0 then
  local rl_key = 'rl:' .. tenant_id .. ':' .. key_id .. ':' .. ARGV[2]
  local count = redis.call('INCR', rl_key)
  if count == 1 then
    redis.call('EXPIRE', rl_key, 120)
  end
  if count > rpm then
    return {'rate_limit_rpm', key_id, tenant_id, '0', ''}
  end
end

local bud_key = 'bud:' .. tenant_id
local bud = redis.call('HMGET', bud_key, 'tok_used', 'inr_used_micro')
local tok_used = tonumber(bud[1]) or 0
local inr_used = tonumber(bud[2]) or 0
local tok_limit = tonumber(team[2]) or 0
local inr_limit = tonumber(team[3]) or 0
local input_est = tonumber(ARGV[1])

if tok_limit > 0 and tok_used + input_est >= tok_limit then
  return {'budget_tokens', key_id, tenant_id, '0', ''}
end
if inr_limit > 0 and inr_used >= inr_limit then
  return {'budget_inr', key_id, tenant_id, '0', ''}
end

local remaining_tok = 0
if tok_limit > 0 then
  remaining_tok = tok_limit - tok_used - input_est
end
return {'ok', key_id, tenant_id, tostring(remaining_tok), routing_policy}
