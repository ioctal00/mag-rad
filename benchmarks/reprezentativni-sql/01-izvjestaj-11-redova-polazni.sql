-- Polazni globalni SQL izvjestaj od 11 redova s CTE barijerama materijalizacije
-- Poglavlje 5 (Odjeljak 5.1, Ispis 1)
WITH events_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region, tenant_id, user_id, value
  FROM fdw_eu.events
  WHERE created_at >= :od AND mod(tenant_id, 8) = 0
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, value
  FROM fdw_us.events
  WHERE created_at >= :od AND mod(tenant_id, 8) = 0
), users_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region,
         tenant_id, user_id, user_segment, user_status
  FROM fdw_eu.users
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, user_segment, user_status
  FROM fdw_us.users
)
SELECT u.user_segment, u.user_status,
       count(*) AS events_count,
       round(sum(e.value::numeric), 6) AS total_value
FROM events_all e JOIN users_all u
  USING (source_region, tenant_id, user_id)
GROUP BY u.user_segment, u.user_status
ORDER BY total_value DESC, u.user_segment, u.user_status;
