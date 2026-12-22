-- Add real usage to the team's budget. No reservation to remove.
-- KEYS[1] bud:{tenant_id}
-- ARGV[1] model that answered
-- ARGV[2] prompt tokens
-- ARGV[3] completion tokens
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
redis.call('HINCRBY', KEYS[1], 'inr_used_micro', cost)
return cost
