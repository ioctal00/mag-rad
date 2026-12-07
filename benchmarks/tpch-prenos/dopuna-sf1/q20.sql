WITH quantities AS MATERIALIZED (
  SELECT l_partkey, l_suppkey, 0.5 * sum(l_quantity) AS threshold
  FROM ct_tpch_sf1_v1_global.lineitem
  WHERE l_shipdate >= date '1993-01-01' AND l_shipdate < date '1994-01-01'
  GROUP BY l_partkey,l_suppkey
), eligible AS MATERIALIZED (
  SELECT DISTINCT ps.ps_suppkey
  FROM ct_tpch_sf1_v1_global.partsupp ps
  JOIN ct_tpch_sf1_v1_global.part p ON p.p_partkey=ps.ps_partkey
  JOIN quantities q ON (q.l_partkey,q.l_suppkey)=(ps.ps_partkey,ps.ps_suppkey)
  WHERE p.p_name LIKE 'grey%' AND ps.ps_availqty>q.threshold
)
SELECT s.s_name,s.s_address FROM ct_tpch_sf1_v1_global.supplier s
JOIN ct_tpch_sf1_v1_global.nation n ON s.s_nationkey=n.n_nationkey
JOIN eligible e ON e.ps_suppkey=s.s_suppkey
WHERE n.n_name='INDIA' ORDER BY s.s_name;
