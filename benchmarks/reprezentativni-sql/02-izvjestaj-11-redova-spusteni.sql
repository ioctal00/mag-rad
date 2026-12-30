-- Preoblikovani globalni SQL upit s regionalnim spajanjem i parcijalnom agregacijom
-- Poglavlje 5 (Odjeljak 5.1 i 5.3)
WITH regional_agg AS (
  SELECT u.user_segment, u.user_status,
         count(*) AS events_count,
         round(sum(e.value::numeric), 6) AS total_value
  FROM fdw_eu.events AS e
  JOIN fdw_eu.users AS u
    ON u.tenant_id = e.tenant_id AND u.user_id = e.user_id
  WHERE e.created_at >= :od AND mod(e.tenant_id, 8::bigint) = 0
  GROUP BY u.user_segment, u.user_status
  UNION ALL
  SELECT u.user_segment, u.user_status,
         count(*) AS events_count,
         round(sum(e.value::numeric), 6) AS total_value
  FROM fdw_us.events AS e
  JOIN fdw_us.users AS u
    ON u.tenant_id = e.tenant_id AND u.user_id = e.user_id
  WHERE e.created_at >= :od AND mod(e.tenant_id, 8::bigint) = 0
  GROUP BY u.user_segment, u.user_status
)
SELECT user_segment, user_status,
       sum(events_count)::bigint AS events_count,
       round(sum(total_value), 6) AS total_value
FROM regional_agg
GROUP BY user_segment, user_status
ORDER BY total_value DESC, user_segment, user_status;
