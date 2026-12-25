select
	sum(l_extendedprice * l_discount) as revenue
from
	h3_optb_tpch_fed_20261206.lineitem
where
	l_shipdate >= date '1993-01-01'
	and l_shipdate < date '1993-01-01' + interval '1' year
	and l_discount between 0.05 - 0.01 and 0.05 + 0.01
	and l_quantity < 25;
