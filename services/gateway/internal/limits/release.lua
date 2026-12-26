-- Give back what admit.lua reserved for one request.
-- KEYS[1] reserved:{tenant_id}
-- ARGV[1] tokens reserved for it

-- Less than that is left when the key expired in between.
local held = tonumber(redis.call('GET', KEYS[1])) or 0
if held > 0 then
  redis.call('DECRBY', KEYS[1], math.min(held, tonumber(ARGV[1])))
end
return redis.status_reply('OK')
