SELECT region, day_at, event_count, total_value
FROM (
  SELECT 'eu'::text AS region,
         date_bin('1 day'::interval, created_at, timestamptz '2000-01-01 00:00:00+00') AS day_at,
         count(*)::bigint AS event_count,
         round(sum(value::numeric), 6) AS total_value
  FROM fdw_eu.events
  GROUP BY 2
  UNION ALL
  SELECT 'us'::text,
         date_bin('1 day'::interval, created_at, timestamptz '2000-01-01 00:00:00+00'),
         count(*)::bigint, round(sum(value::numeric), 6)
  FROM fdw_us.events
  GROUP BY 2
  UNION ALL
  SELECT 'apac'::text,
         date_bin('1 day'::interval, created_at, timestamptz '2000-01-01 00:00:00+00'),
         count(*)::bigint, round(sum(value::numeric), 6)
  FROM fdw_apac.events
  GROUP BY 2
) per_region
ORDER BY region, day_at;
