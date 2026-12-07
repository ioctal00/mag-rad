SELECT sum(region_count)::bigint AS event_count
FROM (
  SELECT count(*)::bigint AS region_count FROM fdw_eu.events
  WHERE created_at >= timestamptz '1999-12-31 00:00:00+00'
  UNION ALL
  SELECT count(*)::bigint FROM fdw_us.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
  UNION ALL
  SELECT count(*)::bigint FROM fdw_apac.events
  WHERE created_at >= timestamptz '2026-06-30 00:00:00+00'
) regional_counts;
