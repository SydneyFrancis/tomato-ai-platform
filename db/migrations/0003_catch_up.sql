-- 0001 was extended after the first databases had been created from it. This adds what they lack, and changes
-- nothing in a database that already has it.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS budget_policy text NOT NULL DEFAULT 'soft' CHECK (budget_policy IN ('soft', 'hard'));
ALTER TABLE request_traces ADD COLUMN IF NOT EXISTS experiment_id text;
ALTER TABLE request_traces ADD COLUMN IF NOT EXISTS variant text CHECK (variant IN ('A', 'B'));

CREATE TABLE IF NOT EXISTS ab_experiments (
  tenant_id    bigint      NOT NULL REFERENCES tenants,
  experiment_id text       NOT NULL,
  name         text        NOT NULL,
  status       text        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'completed')),
  traffic_pct  int         NOT NULL DEFAULT 50 CHECK (traffic_pct BETWEEN 1 AND 99),
  variant_a    jsonb       NOT NULL DEFAULT '{}',
  variant_b    jsonb       NOT NULL DEFAULT '{}',
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, experiment_id)
);
CREATE TABLE IF NOT EXISTS mock_orders (
  tenant_id    bigint      NOT NULL REFERENCES tenants,
  order_id     text        NOT NULL,
  customer     text        NOT NULL,
  product      text        NOT NULL,
  amount_inr   integer     NOT NULL,
  status       text        NOT NULL DEFAULT 'delivered' CHECK (status IN ('pending','shipped','delivered','cancelled','returned')),
  ordered_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, order_id)
);

DO $$
DECLARE t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['ab_experiments', 'mock_orders'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant_rows ON %I', t);
    EXECUTE format('CREATE POLICY tenant_rows ON %I USING (tenant_id = current_tenant() OR current_tenant() = 0)', t);
  END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE ON ab_experiments, mock_orders TO tomato_platform;
GRANT SELECT ON ab_experiments TO tomato_ai;
GRANT SELECT ON ab_experiments, mock_orders TO tomato_readonly;

-- Metrics of one A/B experiment, without reading all traces of the team
CREATE INDEX IF NOT EXISTS request_traces_tenant_id_experiment_id_idx
  ON request_traces (tenant_id, experiment_id) WHERE experiment_id IS NOT NULL;
