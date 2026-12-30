-- Selektivno filtriranje po ključu raspodjele koje usmjerava većinu rada na jedan worker
-- Poglavlje 7 i Prilog B (ključ: sql:h1-raspored-worker-1)
WITH detail AS MATERIALIZED (
  SELECT user_id FROM fdw_eu.users
  WHERE (tenant_id = 1 AND user_id BETWEEN 1 AND 15) OR (tenant_id = 2 AND user_id BETWEEN 1 AND 3)
  UNION ALL
  SELECT user_id FROM fdw_us.users
  WHERE (tenant_id = 10001 AND user_id BETWEEN 1 AND 15) OR (tenant_id = 10003 AND user_id BETWEEN 1 AND 3)
)
SELECT count(*)::bigint AS n FROM detail;
