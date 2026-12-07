-- Puni SQL nekolocirane realizacije u Paru 1 skrivenog regionalnog rada (FDW priliv 13,1 kB)
-- Poglavlje 7 (Odjeljak 7.3)
-- Kolocirana varijanta razlikuje se samo po pogledu u klauzuli FROM (spajanje s tabelom users).
SELECT e.user_segment, e.user_status,
       count(*) AS events_count,
       round(sum(e.value::numeric), 6) AS total_value
FROM fdw_eu.mr_joined_events_repartition e
WHERE e.created_at >= coalesce(to_timestamp(nullif(1782864000, 0)), now())
                      - make_interval(days => 30::int)
  AND (1::bigint = 0 OR e.tenant_id = 1::bigint)
  AND mod(e.tenant_id, 1::bigint) = 0
  AND e.user_id <= 2147483647::bigint
GROUP BY e.user_segment, e.user_status
ORDER BY total_value DESC, e.user_segment, e.user_status
LIMIT 50;
