WITH eligible AS MATERIALIZED (
  SELECT p.p_partkey,p.p_mfgr,s.s_acctbal,s.s_name,n.n_name,s.s_address,
         s.s_phone,s.s_comment,ps.ps_supplycost,
         min(ps.ps_supplycost) OVER (PARTITION BY p.p_partkey) AS lowest
  FROM ct_tpch_sf1_v1_global.part p
  JOIN ct_tpch_sf1_v1_global.partsupp ps ON ps.ps_partkey=p.p_partkey
  JOIN ct_tpch_sf1_v1_global.supplier s ON s.s_suppkey=ps.ps_suppkey
  JOIN ct_tpch_sf1_v1_global.nation n ON n.n_nationkey=s.s_nationkey
  JOIN ct_tpch_sf1_v1_global.region r ON r.r_regionkey=n.n_regionkey
  WHERE p.p_size=35 AND p.p_type LIKE '%BRASS' AND r.r_name='AFRICA'
)
SELECT s_acctbal,s_name,n_name,p_partkey,p_mfgr,s_address,s_phone,s_comment FROM eligible
WHERE ps_supplycost=lowest
ORDER BY s_acctbal DESC,n_name,s_name,p_partkey LIMIT 100;
