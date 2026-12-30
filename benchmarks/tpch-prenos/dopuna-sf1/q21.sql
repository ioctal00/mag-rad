WITH orders_with_one_late_supplier AS MATERIALIZED (
  SELECT l_orderkey, min(l_suppkey) FILTER (WHERE l_receiptdate>l_commitdate) AS late_supplier,
         count(*) FILTER (WHERE l_receiptdate>l_commitdate) AS late_lines
  FROM ct_tpch_sf1_v1_global.lineitem
  GROUP BY l_orderkey
  HAVING min(l_suppkey)<>max(l_suppkey)
     AND min(l_suppkey) FILTER (WHERE l_receiptdate>l_commitdate)
       = max(l_suppkey) FILTER (WHERE l_receiptdate>l_commitdate)
)
SELECT s.s_name,sum(l.late_lines)::bigint AS numwait
FROM orders_with_one_late_supplier l
JOIN ct_tpch_sf1_v1_global.orders o ON o.o_orderkey=l.l_orderkey
JOIN ct_tpch_sf1_v1_global.supplier s ON s.s_suppkey=l.late_supplier
JOIN ct_tpch_sf1_v1_global.nation n ON n.n_nationkey=s.s_nationkey
WHERE o.o_orderstatus='F' AND n.n_name='ARGENTINA'
GROUP BY s.s_name ORDER BY numwait DESC,s.s_name LIMIT 100;
