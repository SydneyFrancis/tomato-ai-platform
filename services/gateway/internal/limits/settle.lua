-- Add real usage to the team's budget and release the reservation.
-- KEYS[1] bud:{tenant_id}
-- ARGV[1] model that answered
-- ARGV[2] prompt tokens
-- ARGV[3] completion tokens
-- ARGV[4] tenant_id
-- ARGV[5] request id
-- ARGV[6] key id
-- ARGV[7] how many entries usage.events keeps
-- ARGV[8] estimated tokens reserved at admission

local prompt = tonumber(ARGV[2]) or 0
local completion = tonumber(ARGV[3]) or 0
local cost = 0
if prompt + completion > 0 then
  local price = redis.call('HMGET', 'price:' .. ARGV[1], 'in_micro_per_1k', 'out_micro_per_1k')
  if not price[1] then
    price = redis.call('HMGET', 'price:__default__', 'in_micro_per_1k', 'out_micro_per_1k')
  end
  cost = math.ceil(prompt * (tonumber(price[1]) or 0) / 1000 + completion * (tonumber(price[2]) or 0) / 1000)
end

local reserved = tonumber(ARGV[8]) or 0
if reserved > 0 then
  local cur = tonumber(redis.call('HGET', KEYS[1], 'tok_reserved')) or 0
  local dec = math.min(reserved, cur)
  if dec > 0 then redis.call('HINCRBY', KEYS[1], 'tok_reserved', -dec) end
end
redis.call('HINCRBY', KEYS[1], 'tok_used', prompt + completion)
local new_used = redis.call('HINCRBY', KEYS[1], 'inr_used_micro', cost)

-- The ledger entry. platform copies it to usage_events in Postgres.
redis.call('XADD', 'usage.events', 'MAXLEN', '~', ARGV[7], '*',
  'tenant_id', ARGV[4], 'request_id', ARGV[5], 'key_id', ARGV[6], 'model', ARGV[1],
  'tokens', tostring(prompt + completion), 'cost_micro', tostring(cost))

-- Check budget threshold crossings and emit alerts.
local tenant_id = ARGV[4]
local inr_limit = tonumber(redis.call('HGET', 'tenant:' .. tenant_id, 'inr_limit_micro')) or 0
if inr_limit > 0 and cost > 0 then
  local prev = new_used - cost
  local thresholds = {80, 100}
  for _, pct in ipairs(thresholds) do
    local boundary = math.floor(inr_limit * pct / 100)
    if prev < boundary and new_used >= boundary then
      local dedup_key = 'alerted:' .. tenant_id .. ':' .. pct
      if redis.call('EXISTS', dedup_key) == 0 then
        redis.call('SETEX', dedup_key, 86400, '1')
        redis.call('XADD', 'budget.alerts', '*',
          'tenant_id', tenant_id, 'threshold', tostring(pct),
          'used_micro', tostring(new_used), 'limit_micro', tostring(inr_limit))
      end
    end
  end
end

return redis.status_reply('OK')
