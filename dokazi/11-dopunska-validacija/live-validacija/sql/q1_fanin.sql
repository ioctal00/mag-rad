WITH events_all AS MATERIALIZED (
  SELECT 'eu'::text AS source_region, tenant_id, user_id, value, created_at
  FROM fdw_eu.events
  WHERE created_at >= timestamptz '1999-12-31 00:00:00+00'
  UNION ALL
  SELECT 'us'::text, tenant_id, user_id, value, created_at
  FROM fdw_us.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
  UNION ALL
  SELECT 'apac'::text, tenant_id, user_id, value, created_at
  FROM fdw_apac.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
)
SELECT source_region,
       date_trunc('hour', created_at) AS hour_at,
       count(*)::bigint AS event_count,
       count(DISTINCT user_id)::bigint AS active_users,
       round(sum(value::numeric), 6) AS total_value
FROM events_all
GROUP BY source_region, date_trunc('hour', created_at)
ORDER BY source_region, hour_at;
