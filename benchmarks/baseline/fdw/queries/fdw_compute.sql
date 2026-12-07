WITH src AS MATERIALIZED (
  SELECT tenant_id, user_id FROM fdw_eu.events WHERE tenant_id <= 40
)
SELECT count(*)::bigint AS rows_read,
       sum(tenant_id)::bigint AS tenant_sum,
       sum(user_id)::bigint AS user_sum, sum(length(md5(repeat(user_id::text, 4696))))::bigint AS hash_lengths
FROM src;
