-- Without a price nothing is charged, so a budget in rupees would never be used up.
INSERT INTO model_prices (model, in_micro_per_1k, out_micro_per_1k) VALUES ('__default__', 500, 1500)
  ON CONFLICT (model) DO NOTHING;
