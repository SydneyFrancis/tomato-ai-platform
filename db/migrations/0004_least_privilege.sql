-- A session that sets no tenant must see nothing. 0002 had made "All teams" the default of both logins.
ALTER ROLE tomato_platform RESET app.tenant_id;
ALTER ROLE tomato_ai RESET app.tenant_id;

-- ai-service reads prices and team settings from Redis, not from these tables.
REVOKE SELECT ON tenants, model_prices FROM tomato_ai;
