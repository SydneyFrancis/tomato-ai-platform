ALTER TABLE tenants ADD COLUMN IF NOT EXISTS blocked_topics jsonb NOT NULL DEFAULT '[]';

CREATE TABLE IF NOT EXISTS server_meta (
    key   text PRIMARY KEY,
    value text NOT NULL
);
GRANT SELECT, INSERT, UPDATE ON server_meta TO tomato_platform;
GRANT SELECT ON server_meta TO tomato_readonly;

ALTER ROLE tomato_platform SET app.tenant_id = '0';
ALTER ROLE tomato_ai SET app.tenant_id = '0';
