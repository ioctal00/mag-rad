SELECT count(*)::bigint AS joined_rows,
       count(DISTINCT tenant_id)::bigint AS tenant_count,
       round(sum(value::numeric), 6) AS total_value
FROM fdw_eu.mr_joined_events_repartition
WHERE created_at >= timestamptz '1999-12-31 00:00:00+00';
