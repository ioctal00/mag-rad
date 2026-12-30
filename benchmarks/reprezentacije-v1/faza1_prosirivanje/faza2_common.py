#!/usr/bin/env python3
"""Shared schema builders, 56-state query catalog, safe GUC helpers, and cluster snapshot/restore
for Phase 2 Spill-Free TPC-H-Inspired Campaign (PROTOKOL_FAZA2_SPILL_FREE_TPCH.md v2.0-frozen).

Isolated schemas: faza2_s1 (1x), faza2_s2 (4x) on EU/US/APAC coordinators, and
faza2_s1_{eu,us,apac}, faza2_s2_{eu,us,apac} foreign schemas on GAC (eu-analytics-1).
Never touches existing public/stats/benchmark tables or dokazi/.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "benchmarks" / "reprezentacije-v1" / "live"))
import live_common as lc  # noqa: E402

FAZA2_DIR = REPO_ROOT / "local" / "live-faza2-tpch"
ALL_NODES = lc.ALL_NODES
COORDS = lc.COORDS
WORKERS = lc.WORKERS
DB_NODES = lc.DB_NODES
GAC_HOST = lc.GAC_HOST
REGIONS = lc.REGIONS

# Memory-budgeted spill-free settings for 1,957 MiB RAM nodes (Correction #9):
#   - Coordinators: work_mem=64MB, citus.max_adaptive_executor_pool_size=4, parallel=0, hash_mem_mult=2
#   - Workers:      work_mem=32MB, parallel=0, hash_mem_mult=2
#     (worst-case 4 concurrent shard tasks x 2 hash ops x 32MB x 2 = 512 MiB << 1,300 MiB free RAM!)
#   - GAC:          work_mem=64MB, parallel=0, hash_mem_mult=2
REG_WORK_MEM = "64MB"
WRK_WORK_MEM = "32MB"
COORD_POOL_SIZE = "4"
GAC_SETTINGS = {
    "work_mem": "64MB",
    "max_parallel_workers_per_gather": "0",
    "hash_mem_multiplier": "2",
}


def capture_faza2_cluster_state() -> dict[str, Any]:
    """Snapshot clean-slate DB GUCs (including Citus pool size), role settings, faza2 schemas, tc qdisc."""
    def inspect_node(n: str) -> tuple[str, dict[str, Any]]:
        citus_expr = (
            "current_setting('citus.max_adaptive_executor_pool_size')"
            if n in DB_NODES
            else "'n/a'"
        )
        db_info = lc.psql_exec(
            n,
            f"""
            SELECT json_build_object(
              'version', version(),
              'work_mem', current_setting('work_mem'),
              'max_parallel_workers_per_gather', current_setting('max_parallel_workers_per_gather'),
              'hash_mem_multiplier', current_setting('hash_mem_multiplier'),
              'citus_pool_size', {citus_expr},
              'role_settings', COALESCE((
                SELECT json_agg(json_build_object('db', d.datname, 'role', r.rolname, 'cfg', s.setconfig) ORDER BY d.datname, r.rolname)
                FROM pg_db_role_setting s
                LEFT JOIN pg_database d ON d.oid = s.setdatabase
                LEFT JOIN pg_roles r ON r.oid = s.setrole
              ), '[]'::json),
              'faza2_schemas', COALESCE((
                SELECT json_agg(nspname ORDER BY nspname)
                FROM pg_namespace WHERE nspname LIKE 'faza2%'
              ), '[]'::json)
            )::text;
            """,
        ).strip()
        qdisc = lc.remote_cmd(n, "tc qdisc show").decode("utf-8")
        return n, {"db": json.loads(db_info), "tc_qdisc": qdisc.splitlines()}

    with ThreadPoolExecutor(max_workers=10) as ex:
        snap = dict(ex.map(inspect_node, ALL_NODES))
    return {"captured_at_unix": time.time(), "nodes": snap}


def apply_faza2_gucs(*, restore: bool = False) -> dict[str, Any]:
    """Apply (or restore) calculated spill-free memory settings on all 9 DB nodes, verified on fresh connections."""
    def apply_one(n: str) -> tuple[str, dict[str, str]]:
        is_coord = n in COORDS
        if restore:
            stmts = [
                "BEGIN;",
                "SET LOCAL citus.enable_ddl_propagation = off;",
                "ALTER ROLE postgres IN DATABASE app RESET work_mem;",
                "ALTER ROLE postgres IN DATABASE app RESET max_parallel_workers_per_gather;",
                "ALTER ROLE postgres IN DATABASE app RESET hash_mem_multiplier;",
                "ALTER ROLE postgres IN DATABASE app RESET citus.max_adaptive_executor_pool_size;",
                "COMMIT;",
            ]
        else:
            wm = REG_WORK_MEM if is_coord else WRK_WORK_MEM
            stmts = [
                "BEGIN;",
                "SET LOCAL citus.enable_ddl_propagation = off;",
                f"ALTER ROLE postgres IN DATABASE app SET work_mem = '{wm}';",
                "ALTER ROLE postgres IN DATABASE app SET max_parallel_workers_per_gather = '0';",
                "ALTER ROLE postgres IN DATABASE app SET hash_mem_multiplier = '2';",
            ]
            if is_coord:
                stmts.append(f"ALTER ROLE postgres IN DATABASE app SET citus.max_adaptive_executor_pool_size = '{COORD_POOL_SIZE}';")
            stmts.append("COMMIT;")
        lc.psql_exec(n, "\n".join(stmts))
        check = lc.psql_exec(
            n,
            "SELECT current_setting('work_mem') || '|' || current_setting('max_parallel_workers_per_gather') || '|' || "
            "current_setting('hash_mem_multiplier') || '|' || current_setting('citus.max_adaptive_executor_pool_size');",
        ).strip()
        p = check.split("|")
        return n, {"work_mem": p[0], "max_parallel": p[1], "hash_mem_mult": p[2], "citus_pool": p[3]}

    with ThreadPoolExecutor(max_workers=4) as ex:
        res = dict(ex.map(apply_one, DB_NODES))

    if not restore:
        for n in COORDS:
            assert res[n]["work_mem"] == REG_WORK_MEM and res[n]["citus_pool"] == COORD_POOL_SIZE, f"Coord GUC mismatch {n}: {res[n]}"
            assert res[n]["max_parallel"] == "0", f"Coord parallel!=0 {n}: {res[n]}"
        for n in WORKERS:
            assert res[n]["work_mem"] == WRK_WORK_MEM and res[n]["max_parallel"] == "0", f"Worker GUC mismatch {n}: {res[n]}"
    return res


def restore_faza2_cluster() -> dict[str, Any]:
    """Drop all faza2_* schemas, reset all role GUC overrides, and verify exact match vs before_cluster_state.json."""
    print("\n=== RESTORING CLUSTER AFTER PHASE 2 ===", flush=True)
    drop_gac = []
    for sc in ("faza2_s1", "faza2_s2"):
        for reg in REGIONS:
            drop_gac.append(f"DROP SCHEMA IF EXISTS {sc}_{reg} CASCADE;")
    lc.psql_exec(GAC_HOST, "\n".join(drop_gac))
    for coord in COORDS:
        lc.psql_exec(coord, "DROP SCHEMA IF EXISTS faza2_s1 CASCADE; DROP SCHEMA IF EXISTS faza2_s2 CASCADE;")
    guc_res = apply_faza2_gucs(restore=True)
    after = capture_faza2_cluster_state()
    before = json.loads((FAZA2_DIR / "before_cluster_state.json").read_text(encoding="utf-8"))

    checks = {}
    for n in ALL_NODES:
        b_db = before["nodes"][n]["db"]
        a_db = after["nodes"][n]["db"]
        assert a_db["faza2_schemas"] == [], f"Leftover faza2 schemas on {n}: {a_db['faza2_schemas']}"
        assert a_db["work_mem"] == b_db["work_mem"], f"work_mem drift on {n}: {a_db['work_mem']} vs {b_db['work_mem']}"
        assert a_db["citus_pool_size"] == b_db["citus_pool_size"], f"citus_pool drift on {n}: {a_db['citus_pool_size']} vs {b_db['citus_pool_size']}"
        assert a_db["role_settings"] == b_db["role_settings"], f"role_settings drift on {n}"
        assert all("netem" not in ln for ln in after["nodes"][n]["tc_qdisc"]), f"netem leftover on {n}"
        checks[n] = {
            "schemas_clean": True,
            "work_mem": a_db["work_mem"],
            "citus_pool_size": a_db["citus_pool_size"],
            "role_settings_match": True,
        }
    report = {
        "restored_at_unix": time.time(),
        "guc_restored": guc_res,
        "node_checks": checks,
        "all_verified": True,
    }
    lc.atomic_write_json(FAZA2_DIR / "restoration_verified.json", report)
    print("ALL 10 NODES VERIFIED CLEAN & RESTORED TO before_cluster_state.json!", flush=True)
    return report


# ---------------------------------------------------------------------------
# 1. Deterministic TPC-H-Inspired Regional Schema Builder (faza2_s1 & faza2_s2)
# ---------------------------------------------------------------------------

def build_tpch_region_sql(reg_idx: int, schema_name: str, scale_mult: int) -> str:
    """Create isolated schema faza2_s1 (scale_mult=1) or faza2_s2 (scale_mult=4) on one Citus coordinator."""
    assert scale_mult in (1, 4)
    n_cust = 3750 * scale_mult          # S1: 3,750   | S2: 15,000
    n_orders = 8 * n_cust               # S1: 30,000  | S2: 120,000 (8 orders/cust)
    n_line = 4 * n_orders               # S1: 120,000 | S2: 480,000 (4 items/order = 32/cust)
    off = reg_idx * 10_000_000          # Disjoint regional key ranges

    return f"""
SET auto_explain.log_min_duration = -1;
SET citus.multi_shard_modify_mode = sequential;
SET work_mem = '64MB';
DROP SCHEMA IF EXISTS {schema_name} CASCADE;
CREATE SCHEMA {schema_name};
SET search_path = {schema_name}, public;
SET citus.shard_count = 16;

-- Reference tables (colocated joins without unintended repartition)
CREATE TABLE part (
    p_partkey integer PRIMARY KEY,
    p_type_grp integer NOT NULL,
    p_brand_grp integer NOT NULL,
    p_size integer NOT NULL
);
CREATE TABLE supplier (
    s_suppkey integer PRIMARY KEY,
    s_nationkey integer NOT NULL
);
SELECT create_reference_table('part');
SELECT create_reference_table('supplier');

INSERT INTO part
SELECT i, (i % 10) + 1, (i % 25) + 1, (i % 50) + 1
FROM generate_series(1, 4000) i;

INSERT INTO supplier
SELECT i, (i % 25) + 1
FROM generate_series(1, 1000) i;

-- Distributed business tables (uniform by custkey, 16 shards, colocated)
CREATE TABLE customer (
    c_custkey integer NOT NULL,
    c_nationkey integer NOT NULL,
    c_mktsegment integer NOT NULL,
    c_acctbal_grp integer NOT NULL
);
CREATE TABLE orders (
    o_orderkey integer NOT NULL,
    o_custkey integer NOT NULL,
    o_orderpriority integer NOT NULL,
    o_orderstatus integer NOT NULL,
    o_orderdate_day integer NOT NULL
);
CREATE TABLE lineitem (
    l_orderkey integer NOT NULL,
    l_custkey integer NOT NULL,
    l_linenumber integer NOT NULL,
    l_partkey integer NOT NULL,
    l_suppkey integer NOT NULL,
    l_quantity integer NOT NULL,
    l_extendedprice integer NOT NULL,
    l_discount_bp integer NOT NULL,
    l_returnflag integer NOT NULL,
    l_linestatus integer NOT NULL,
    l_shipmode_id integer NOT NULL,
    l_shipdate_day integer NOT NULL,
    l_receiptdate_day integer NOT NULL,
    l_payload text NOT NULL
);
CREATE TABLE lineitem_noindex (LIKE lineitem);

-- Ensure non-TOASTed, non-compressed PLAIN storage BEFORE distributing shards
ALTER TABLE lineitem ALTER COLUMN l_payload SET STORAGE PLAIN;
ALTER TABLE lineitem_noindex ALTER COLUMN l_payload SET STORAGE PLAIN;

SELECT create_distributed_table('customer', 'c_custkey', colocate_with => 'none');
SELECT create_distributed_table('orders', 'o_custkey', colocate_with => 'customer');
SELECT create_distributed_table('lineitem', 'l_custkey', colocate_with => 'customer');
SELECT create_distributed_table('lineitem_noindex', 'l_custkey', colocate_with => 'customer');

-- Populate customer (c_mktsegment in 1..20 -> =1 is exact 5%, c_nationkey in 1..20 -> =1 is 5%, c_acctbal_grp in 1..20 -> =1 is 5%)
INSERT INTO customer
SELECT {off} + i,
       ((i - 1) % 20) + 1,
       (((i - 1) * 7) % 20) + 1,
       (((i - 1) * 13) % 20) + 1
FROM generate_series(1, {n_cust}) i;

-- Populate orders (8 orders per customer, o_custkey cycles cleanly across 1..n_cust)
INSERT INTO orders
SELECT {off} + i,
       {off} + 1 + ((i - 1) % {n_cust}),
       ((i - 1) % 5) + 1,
       ((i - 1) % 3) + 1,
       (((i - 1)::bigint * 990) / {n_orders})::integer
FROM generate_series(1, {n_orders}) i;

-- Populate lineitem in ascending l_shipdate_day order (correlation ~ +1.0 within every shard!)
-- Every order has 4 lineitems; l_custkey matches orders.o_custkey exactly.
INSERT INTO lineitem
SELECT {off} + 1 + ((i - 1) / 4),
       {off} + 1 + (((i - 1) / 4) % {n_cust}),
       ((i - 1) % 4) + 1,
       1 + (((i::bigint * 37) % 4000))::integer,
       1 + (((i::bigint * 19) % 1000))::integer,
       1 + ((i * 11) % 50)::integer,
       100 + ((i::bigint * 7919) % 9000)::integer,
       ((i * 3) % 10)::integer,
       ((i * 5) % 3) + 1,
       ((i * 7) % 2) + 1,
       ((i * 13) % 7) + 1,
       (((i - 1)::bigint * 1000) / {n_line})::integer,
       ((((i - 1)::bigint * 1000) / {n_line})::integer) + 1 + (i % 7),
       repeat(md5((i + {off})::text), 16)
FROM generate_series(1, {n_line}) i;

-- Bit-identical copy without any secondary indexes (Scenario A Seq Scan)
INSERT INTO lineitem_noindex
SELECT * FROM lineitem ORDER BY l_shipdate_day, l_orderkey, l_linenumber;

-- B-tree indexes ONLY on lineitem (Scenario A Index/Bitmap Scan)
CREATE INDEX idx_li_shipdate ON lineitem (l_shipdate_day, l_discount_bp);
CREATE INDEX idx_li_receiptdate ON lineitem (l_receiptdate_day, l_shipmode_id);
CREATE INDEX idx_li_ship_part ON lineitem (l_shipdate_day, l_partkey);

-- Scenario C (Correction #6): 100% IDENTICAL business tuples + separate technical dist_skew_key!
-- 80% of customers (and all their orders & lineitems!) map to dist_skew_key = 1 (single hot shard -> ~90%/10% worker split).
CREATE TABLE customer_skew (
    dist_skew_key integer NOT NULL,
    c_custkey integer NOT NULL,
    c_nationkey integer NOT NULL,
    c_mktsegment integer NOT NULL,
    c_acctbal_grp integer NOT NULL
);
CREATE TABLE orders_skew (
    dist_skew_key integer NOT NULL,
    o_orderkey integer NOT NULL,
    o_custkey integer NOT NULL,
    o_orderpriority integer NOT NULL,
    o_orderstatus integer NOT NULL,
    o_orderdate_day integer NOT NULL
);
CREATE TABLE lineitem_skew (
    dist_skew_key integer NOT NULL,
    l_orderkey integer NOT NULL,
    l_custkey integer NOT NULL,
    l_linenumber integer NOT NULL,
    l_partkey integer NOT NULL,
    l_suppkey integer NOT NULL,
    l_quantity integer NOT NULL,
    l_extendedprice integer NOT NULL,
    l_discount_bp integer NOT NULL,
    l_returnflag integer NOT NULL,
    l_linestatus integer NOT NULL,
    l_shipmode_id integer NOT NULL,
    l_shipdate_day integer NOT NULL,
    l_receiptdate_day integer NOT NULL,
    l_payload text NOT NULL
);
ALTER TABLE lineitem_skew ALTER COLUMN l_payload SET STORAGE PLAIN;
SELECT create_distributed_table('customer_skew', 'dist_skew_key', colocate_with => 'none');
SELECT create_distributed_table('orders_skew', 'dist_skew_key', colocate_with => 'customer_skew');
SELECT create_distributed_table('lineitem_skew', 'dist_skew_key', colocate_with => 'customer_skew');

INSERT INTO customer_skew
SELECT CASE WHEN (c_custkey % 10) < 8 THEN 1 ELSE 2 + (c_custkey % 1000) END,
       c_custkey, c_nationkey, c_mktsegment, c_acctbal_grp
FROM customer;

INSERT INTO orders_skew
SELECT CASE WHEN (o_custkey % 10) < 8 THEN 1 ELSE 2 + (o_custkey % 1000) END,
       o_orderkey, o_custkey, o_orderpriority, o_orderstatus, o_orderdate_day
FROM orders;

INSERT INTO lineitem_skew
SELECT CASE WHEN (l_custkey % 10) < 8 THEN 1 ELSE 2 + (l_custkey % 1000) END,
       l_orderkey, l_custkey, l_linenumber, l_partkey, l_suppkey, l_quantity,
       l_extendedprice, l_discount_bp, l_returnflag, l_linestatus,
       l_shipmode_id, l_shipdate_day, l_receiptdate_day, l_payload
FROM lineitem;

ANALYZE part; ANALYZE supplier;
ANALYZE customer; ANALYZE orders; ANALYZE lineitem; ANALYZE lineitem_noindex;
ANALYZE customer_skew; ANALYZE orders_skew; ANALYZE lineitem_skew;

-- =========================================================================
-- VIEWS FOR SCENARIO A (Index/Bitmap Scan vs Seq Scan, 3 TPC-H families)
-- =========================================================================
-- A1 (TPC-H Q6-like): selective 10-day l_shipdate (~1% rows) + discount + quantity
CREATE VIEW v_a1_idx AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice::bigint * l_discount_bp)::bigint AS v
FROM lineitem
WHERE l_shipdate_day BETWEEN 400 AND 409 AND l_discount_bp BETWEEN 4 AND 7 AND l_quantity < 30
GROUP BY 1;

CREATE VIEW v_a1_seq AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice::bigint * l_discount_bp)::bigint AS v
FROM lineitem_noindex
WHERE l_shipdate_day BETWEEN 400 AND 409 AND l_discount_bp BETWEEN 4 AND 7 AND l_quantity < 30
GROUP BY 1;

-- A2 (TPC-H Q12-like): selective 10-day l_receiptdate (~1% rows) + shipmode
CREATE VIEW v_a2_idx AS
SELECT l_shipmode_id::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice)::bigint AS v
FROM lineitem
WHERE l_receiptdate_day BETWEEN 520 AND 529 AND l_shipmode_id IN (1, 2, 3)
GROUP BY 1;

CREATE VIEW v_a2_seq AS
SELECT l_shipmode_id::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice)::bigint AS v
FROM lineitem_noindex
WHERE l_receiptdate_day BETWEEN 520 AND 529 AND l_shipmode_id IN (1, 2, 3)
GROUP BY 1;

-- A3 (TPC-H Q14-like): selective 10-day l_shipdate (~1% rows) JOIN reference part
CREATE VIEW v_a3_idx AS
SELECT p.p_type_grp::integer AS k,
       count(*)::bigint AS cnt,
       sum(CASE WHEN p.p_brand_grp <= 5 THEN l.l_extendedprice ELSE 0 END)::bigint AS v
FROM lineitem l JOIN part p ON l.l_partkey = p.p_partkey
WHERE l.l_shipdate_day BETWEEN 650 AND 659
GROUP BY 1;

CREATE VIEW v_a3_seq AS
SELECT p.p_type_grp::integer AS k,
       count(*)::bigint AS cnt,
       sum(CASE WHEN p.p_brand_grp <= 5 THEN l.l_extendedprice ELSE 0 END)::bigint AS v
FROM lineitem_noindex l JOIN part p ON l.l_partkey = p.p_partkey
WHERE l.l_shipdate_day BETWEEN 650 AND 659
GROUP BY 1;

-- =========================================================================
-- VIEWS FOR SCENARIO B (Join-order intermediate JOIN flow explosion, 3 families)
-- Both strategies read colocated (customer, orders, lineitem) with ~identical W & DRF!
-- Strategy 1 (good): early selective customer filter (5% customers) before M:N O x L join.
-- Strategy 2 (bad): FILTER(WHERE ...) forces full M:N O x L x C join (20x larger JOIN flow!)
-- =========================================================================
-- B1 (TPC-H Q3-like): customer(c_mktsegment=1) x orders x lineitem
CREATE VIEW v_b1_good AS
SELECT (o.o_orderpriority * 10 + l.l_shipmode_id)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l.l_extendedprice)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
WHERE c.c_mktsegment = 1
GROUP BY 1;

CREATE VIEW v_b1_bad AS
SELECT (o.o_orderpriority * 10 + l.l_shipmode_id)::integer AS k,
       count(*) FILTER (WHERE c.c_mktsegment = 1)::bigint AS cnt,
       COALESCE(sum(l.l_extendedprice) FILTER (WHERE c.c_mktsegment = 1), 0)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
GROUP BY 1
HAVING count(*) FILTER (WHERE c.c_mktsegment = 1) > 0;

-- B2 (TPC-H Q5-like): customer(c_nationkey=1) x orders x lineitem x supplier (ref)
CREATE VIEW v_b2_good AS
SELECT (s.s_nationkey * 10 + l.l_returnflag)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l.l_extendedprice)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
JOIN supplier s ON l.l_suppkey = s.s_suppkey
WHERE c.c_nationkey = 1
GROUP BY 1;

CREATE VIEW v_b2_bad AS
SELECT (s.s_nationkey * 10 + l.l_returnflag)::integer AS k,
       count(*) FILTER (WHERE c.c_nationkey = 1)::bigint AS cnt,
       COALESCE(sum(l.l_extendedprice) FILTER (WHERE c.c_nationkey = 1), 0)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
JOIN supplier s ON l.l_suppkey = s.s_suppkey
GROUP BY 1
HAVING count(*) FILTER (WHERE c.c_nationkey = 1) > 0;

-- B3 (TPC-H Q10-like): customer(c_acctbal_grp=1) x orders x lineitem x part (ref)
CREATE VIEW v_b3_good AS
SELECT (c.c_nationkey * 100 + p.p_type_grp)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l.l_extendedprice)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
JOIN part p ON l.l_partkey = p.p_partkey
WHERE c.c_acctbal_grp = 1
GROUP BY 1;

CREATE VIEW v_b3_bad AS
SELECT (c.c_nationkey * 100 + p.p_type_grp)::integer AS k,
       count(*) FILTER (WHERE c.c_acctbal_grp = 1)::bigint AS cnt,
       COALESCE(sum(l.l_extendedprice) FILTER (WHERE c.c_acctbal_grp = 1), 0)::bigint AS v
FROM customer c
JOIN orders o ON c.c_custkey = o.o_custkey
JOIN lineitem l ON o.o_custkey = l.l_custkey
JOIN part p ON l.l_partkey = p.p_partkey
GROUP BY 1
HAVING count(*) FILTER (WHERE c.c_acctbal_grp = 1) > 0;

-- =========================================================================
-- VIEWS FOR SCENARIO C (Worker Skew with 100% IDENTICAL business data, 3 families)
-- =========================================================================
-- C1 (TPC-H Q1-like): full lineitem regional aggregation
CREATE VIEW v_c1_unif AS
SELECT (l_returnflag * 10 + l_linestatus)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice)::bigint AS v
FROM lineitem_noindex
GROUP BY 1;

CREATE VIEW v_c1_skew AS
SELECT (l_returnflag * 10 + l_linestatus)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice)::bigint AS v
FROM lineitem_skew
GROUP BY 1;

-- C2 (TPC-H Q3-like): colocated orders x lineitem join + regional agg (exact same business rows!)
CREATE VIEW v_c2_unif AS
SELECT (o.o_orderpriority * 10 + l.l_returnflag)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l.l_extendedprice)::bigint AS v
FROM orders o JOIN lineitem_noindex l
  ON o.o_custkey = l.l_custkey AND o.o_orderkey = l.l_orderkey
GROUP BY 1;

CREATE VIEW v_c2_skew AS
SELECT (o.o_orderpriority * 10 + l.l_returnflag)::integer AS k,
       count(*)::bigint AS cnt,
       sum(l.l_extendedprice)::bigint AS v
FROM orders_skew o JOIN lineitem_skew l
  ON o.dist_skew_key = l.dist_skew_key AND o.o_custkey = l.l_custkey AND o.o_orderkey = l.l_orderkey
GROUP BY 1;

-- C3 (TPC-H Q6-like): filtered lineitem scan WITHOUT regional aggregation (detail stream -> GAC agg)
CREATE VIEW v_c3_unif AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       1::bigint AS cnt,
       l_extendedprice::bigint AS v
FROM lineitem_noindex
WHERE l_shipdate_day < 150;

CREATE VIEW v_c3_skew AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       1::bigint AS cnt,
       l_extendedprice::bigint AS v
FROM lineitem_skew
WHERE l_shipdate_day < 150;

-- =========================================================================
-- VIEWS FOR SCENARIO D (FDW Payload Width: Early vs Late Projection, 3 families)
-- =========================================================================
-- D1 (TPC-H Q1 detail stream -> GAC agg): ~10% rows (~12k S1, ~48k S2 per region)
CREATE VIEW v_d1_narrow AS
SELECT (l_returnflag * 10 + l_linestatus)::integer AS k,
       l_extendedprice::bigint AS v
FROM lineitem_noindex
WHERE l_shipdate_day < 100;

CREATE VIEW v_d1_wide AS
SELECT (l_returnflag * 10 + l_linestatus)::integer AS k,
       l_extendedprice::bigint AS v,
       l_payload AS payload
FROM lineitem_noindex
WHERE l_shipdate_day < 100;

-- D2 (TPC-H Q6 filtered detail stream -> GAC agg): ~10% rows
CREATE VIEW v_d2_narrow AS
SELECT l_shipmode_id::integer AS k,
       l_extendedprice::bigint AS v
FROM lineitem_noindex
WHERE l_discount_bp = 5;

CREATE VIEW v_d2_wide AS
SELECT l_shipmode_id::integer AS k,
       l_extendedprice::bigint AS v,
       l_payload AS payload
FROM lineitem_noindex
WHERE l_discount_bp = 5;

-- D3 (TPC-H Q12 colocated join detail stream -> GAC agg): ~10% rows
CREATE VIEW v_d3_narrow AS
SELECT o.o_orderpriority::integer AS k,
       l.l_extendedprice::bigint AS v
FROM orders o JOIN lineitem_noindex l
  ON o.o_custkey = l.l_custkey AND o.o_orderkey = l.l_orderkey
WHERE o.o_orderpriority = 1 AND l.l_linenumber <= 2;

CREATE VIEW v_d3_wide AS
SELECT o.o_orderpriority::integer AS k,
       l.l_extendedprice::bigint AS v,
       l.l_payload AS payload
FROM orders o JOIN lineitem_noindex l
  ON o.o_custkey = l.l_custkey AND o.o_orderkey = l.l_orderkey
WHERE o.o_orderpriority = 1 AND l.l_linenumber <= 2;

-- =========================================================================
-- VIEWS FOR PRE-REGISTERED FDW-G5 CONTROL SUB-PANEL (D-filt & D-fetch, Correction #7)
-- =========================================================================
-- D-filt (remote pushdown vs late local GAC Foreign Scan Filter -> R_f/C = 0 vs ~0.90)
CREATE VIEW v_df_rem AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       l_extendedprice::bigint AS v
FROM lineitem_noindex
WHERE l_shipdate_day < 200 AND l_discount_bp = 5;

CREATE VIEW v_df_all AS
SELECT (l_returnflag * 10 + l_shipmode_id)::integer AS k,
       l_extendedprice::bigint AS v,
       l_discount_bp::integer AS disc
FROM lineitem_noindex
WHERE l_shipdate_day < 200;

-- D-fetch (fixed ~420 regional output rows across BOTH S1 and S2 -> fetch_size 10000 vs 50)
CREATE VIEW v_dfetch AS
SELECT (l_shipmode_id * 100 + l_returnflag * 20 + (l_partkey % 20))::integer AS k,
       count(*)::bigint AS cnt,
       sum(l_extendedprice)::bigint AS v
FROM lineitem_noindex
GROUP BY 1;
"""


# ---------------------------------------------------------------------------
# 2. GAC Foreign Tables & SQL Query Templates
# ---------------------------------------------------------------------------

REG_AGG_VIEWS = [
    "v_a1_idx", "v_a1_seq", "v_a2_idx", "v_a2_seq", "v_a3_idx", "v_a3_seq",
    "v_b1_good", "v_b1_bad", "v_b2_good", "v_b2_bad", "v_b3_good", "v_b3_bad",
    "v_c1_unif", "v_c1_skew", "v_c2_unif", "v_c2_skew", "v_c3_unif", "v_c3_skew",
]
NARROW_VIEWS = ["v_d1_narrow", "v_d2_narrow", "v_d3_narrow", "v_df_rem"]
WIDE_VIEWS = ["v_d1_wide", "v_d2_wide", "v_d3_wide"]
DF_ALL_VIEWS = ["v_df_all"]


def build_gac_faza2_foreign_sql() -> str:
    stmts = ["BEGIN;"]
    for sc in ("faza2_s1", "faza2_s2"):
        for reg in REGIONS:
            fs = f"{sc}_{reg}"
            stmts.append(f"DROP SCHEMA IF EXISTS {fs} CASCADE;")
            stmts.append(f"CREATE SCHEMA {fs};")
            for v in REG_AGG_VIEWS:
                stmts.append(
                    f"CREATE FOREIGN TABLE {fs}.{v} (k integer, cnt bigint, v bigint) "
                    f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name '{v}', fetch_size '1000');"
                )
            for v in NARROW_VIEWS:
                stmts.append(
                    f"CREATE FOREIGN TABLE {fs}.{v} (k integer, v bigint) "
                    f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name '{v}', fetch_size '1000');"
                )
            for v in WIDE_VIEWS:
                stmts.append(
                    f"CREATE FOREIGN TABLE {fs}.{v} (k integer, v bigint, payload text) "
                    f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name '{v}', fetch_size '1000');"
                )
            for v in DF_ALL_VIEWS:
                stmts.append(
                    f"CREATE FOREIGN TABLE {fs}.{v} (k integer, v bigint, disc integer) "
                    f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name '{v}', fetch_size '1000');"
                )
            # D-fetch: same regional view v_dfetch with fetch_size 10000 vs 50!
            stmts.append(
                f"CREATE FOREIGN TABLE {fs}.v_dfetch_fs10k (k integer, cnt bigint, v bigint) "
                f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name 'v_dfetch', fetch_size '10000');"
            )
            stmts.append(
                f"CREATE FOREIGN TABLE {fs}.v_dfetch_fs50 (k integer, cnt bigint, v bigint) "
                f"SERVER {reg}_citus OPTIONS (schema_name '{sc}', table_name 'v_dfetch', fetch_size '50');"
            )
    stmts.append("COMMIT;")
    return "\n".join(stmts) + "\n"


def sql_agg3(sc: str, view: str) -> str:
    """Global GAC rollup over (k, cnt, v) from all 3 regions."""
    return (
        f"WITH inc AS MATERIALIZED (\n"
        f"  SELECT k, cnt, v FROM {sc}_eu.{view}\n  UNION ALL\n"
        f"  SELECT k, cnt, v FROM {sc}_us.{view}\n  UNION ALL\n"
        f"  SELECT k, cnt, v FROM {sc}_apac.{view}\n"
        f")\nSELECT k, sum(cnt)::bigint AS cnt, sum(v)::bigint AS total FROM inc GROUP BY k ORDER BY k;\n"
    )


def sql_d_early(sc: str, view: str) -> str:
    """Scenario D Strategy 1 (early projection): streaming narrow (k, v) -> GAC HashAggregate (zero CTE spill)."""
    return (
        f"SELECT k, count(*)::bigint AS cnt, sum(v)::bigint AS total FROM (\n"
        f"  SELECT k, v FROM {sc}_eu.{view}\n  UNION ALL\n"
        f"  SELECT k, v FROM {sc}_us.{view}\n  UNION ALL\n"
        f"  SELECT k, v FROM {sc}_apac.{view}\n"
        f") inc GROUP BY k ORDER BY k;\n"
    )


def sql_d_late(sc: str, view: str) -> str:
    """Scenario D Strategy 2 (late projection): streaming wide (k, v, payload) -> exact same GAC result, zero spill!"""
    return (
        f"SELECT k, count(payload)::bigint AS cnt, sum(v)::bigint AS total FROM (\n"
        f"  SELECT k, v, payload FROM {sc}_eu.{view}\n  UNION ALL\n"
        f"  SELECT k, v, payload FROM {sc}_us.{view}\n  UNION ALL\n"
        f"  SELECT k, v, payload FROM {sc}_apac.{view}\n"
        f") inc GROUP BY k ORDER BY k;\n"
    )


def sql_dfilt_remote(sc: str) -> str:
    """D-filt Strategy 1 (remote pushdown filter): R_f = 0."""
    return sql_d_early(sc, "v_df_rem")


def sql_dfilt_local(sc: str) -> str:
    """D-filt Strategy 2 (non-shippable local filter directly on each Foreign Scan): R_f/C ~ 0.90, zero spill!"""
    return (
        f"SELECT k, count(*)::bigint AS cnt, sum(v)::bigint AS total FROM (\n"
        f"  SELECT k, v FROM {sc}_eu.v_df_all WHERE disc = 5 + (clock_timestamp() IS NULL)::int\n  UNION ALL\n"
        f"  SELECT k, v FROM {sc}_us.v_df_all WHERE disc = 5 + (clock_timestamp() IS NULL)::int\n  UNION ALL\n"
        f"  SELECT k, v FROM {sc}_apac.v_df_all WHERE disc = 5 + (clock_timestamp() IS NULL)::int\n"
        f") inc GROUP BY k ORDER BY k;\n"
    )


# ---------------------------------------------------------------------------
# 3. Complete Locked 56-State Catalog (48 Primary + 8 FDW-G5 Control)
# ---------------------------------------------------------------------------

def build_faza2_states() -> list[dict[str, Any]]:
    """Build exact 56 states: 12 primary families (48 states) + 2 FDW-G5 control families (8 states)."""
    # Each family has exact 4 states: A=(Strat1, S1), B=(Strat1, S2), C=(Strat2, S1), D=(Strat2, S2)
    family_specs = [
        # (panel, scenario, family_id, tpch_ref, strat1_name, strat2_name, sql_fn1, sql_fn2)
        ("primary", "A_access", "A1_q6_shipdate", "Q6", "idx", "seq", lambda sc: sql_agg3(sc, "v_a1_idx"), lambda sc: sql_agg3(sc, "v_a1_seq")),
        ("primary", "A_access", "A2_q12_receipt", "Q12", "idx", "seq", lambda sc: sql_agg3(sc, "v_a2_idx"), lambda sc: sql_agg3(sc, "v_a2_seq")),
        ("primary", "A_access", "A3_q14_part", "Q14", "idx", "seq", lambda sc: sql_agg3(sc, "v_a3_idx"), lambda sc: sql_agg3(sc, "v_a3_seq")),

        ("primary", "B_join", "B1_q3_col", "Q3", "good_order", "bad_order", lambda sc: sql_agg3(sc, "v_b1_good"), lambda sc: sql_agg3(sc, "v_b1_bad")),
        ("primary", "B_join", "B2_q5_supp", "Q5", "good_order", "bad_order", lambda sc: sql_agg3(sc, "v_b2_good"), lambda sc: sql_agg3(sc, "v_b2_bad")),
        ("primary", "B_join", "B3_q10_part", "Q10", "good_order", "bad_order", lambda sc: sql_agg3(sc, "v_b3_good"), lambda sc: sql_agg3(sc, "v_b3_bad")),

        ("primary", "C_skew", "C1_q1_agg", "Q1", "unif", "skew", lambda sc: sql_agg3(sc, "v_c1_unif"), lambda sc: sql_agg3(sc, "v_c1_skew")),
        ("primary", "C_skew", "C2_q3_join", "Q3", "unif", "skew", lambda sc: sql_agg3(sc, "v_c2_unif"), lambda sc: sql_agg3(sc, "v_c2_skew")),
        ("primary", "C_skew", "C3_q6_detail", "Q6", "unif", "skew", lambda sc: sql_agg3(sc, "v_c3_unif"), lambda sc: sql_agg3(sc, "v_c3_skew")),

        ("primary", "D_width", "D1_q1_proj", "Q1", "early_proj", "late_proj", lambda sc: sql_d_early(sc, "v_d1_narrow"), lambda sc: sql_d_late(sc, "v_d1_wide")),
        ("primary", "D_width", "D2_q6_proj", "Q6", "early_proj", "late_proj", lambda sc: sql_d_early(sc, "v_d2_narrow"), lambda sc: sql_d_late(sc, "v_d2_wide")),
        ("primary", "D_width", "D3_q12_proj", "Q12", "early_proj", "late_proj", lambda sc: sql_d_early(sc, "v_d3_narrow"), lambda sc: sql_d_late(sc, "v_d3_wide")),

        # Pre-registered FDW-G5 auxiliary control sub-panel (Correction #7)
        ("fdw_g5_ctrl", "D_g5_filter", "DF1_late_filter", "Q6_fdw", "remote_filt", "local_filt", sql_dfilt_remote, sql_dfilt_local),
        ("fdw_g5_ctrl", "D_g5_fetch", "DF2_fetch_size", "Q1_fdw", "fs_10000", "fs_50", lambda sc: sql_agg3(sc, "v_dfetch_fs10k"), lambda sc: sql_agg3(sc, "v_dfetch_fs50")),
    ]

    states: list[dict[str, Any]] = []
    for panel, scen, fam, tpch_ref, s1_name, s2_name, fn1, fn2 in family_specs:
        for role, strat_idx, strat_name, scale, sc_name, fn in (
            ("A", 1, s1_name, "S1", "faza2_s1", fn1),
            ("B", 1, s1_name, "S2", "faza2_s2", fn1),
            ("C", 2, s2_name, "S1", "faza2_s1", fn2),
            ("D", 2, s2_name, "S2", "faza2_s2", fn2),
        ):
            sql = fn(sc_name)
            sid = f"{fam}_{role}_{strat_name}_{scale}"
            states.append({
                "state_id": sid,
                "panel": panel,
                "scenario": scen,
                "family_id": fam,
                "tpch_ref": tpch_ref,
                "abcd_role": role,
                "strategy_idx": strat_idx,
                "strategy_name": strat_name,
                "data_scale": scale,
                "schema_name": sc_name,
                "sql": sql,
                "sql_sha256": hashlib.sha256(sql.encode("utf-8")).hexdigest(),
            })

    assert len([s for s in states if s["panel"] == "primary"]) == 48
    assert len([s for s in states if s["panel"] == "fdw_g5_ctrl"]) == 8
    assert len(states) == 56
    return states
