-- Add real usage to the team's budget. No reservation to remove.
-- KEYS[1] bud:{tenant_id}
-- ARGV[1] model that answered
-- ARGV[2] prompt tokens
-- ARGV[3] completion tokens
-- ARGV[4] tenant_id (for alert stream)
-- Returns the charged cost in micro-INR.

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

redis.call('HINCRBY', KEYS[1], 'tok_used', prompt + completion)
local new_used = redis.call('HINCRBY', KEYS[1], 'inr_used_micro', cost)

-- Check budget threshold crossings and emit alerts.
local tenant_id = ARGV[4] or '0'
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

return cost
