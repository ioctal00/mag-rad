WITH limits AS MATERIALIZED (
  SELECT l_partkey, 0.2 * avg(l_quantity) AS threshold
  FROM ct_tpch_sf1_v1_global.lineitem GROUP BY l_partkey
)
SELECT sum(l.l_extendedprice) / 7.0 AS avg_yearly
FROM ct_tpch_sf1_v1_global.part p
JOIN limits a ON a.l_partkey=p.p_partkey
JOIN ct_tpch_sf1_v1_global.lineitem l ON l.l_partkey=p.p_partkey
WHERE p.p_brand='Brand#31' AND p.p_container='MED DRUM' AND l.l_quantity<a.threshold;
