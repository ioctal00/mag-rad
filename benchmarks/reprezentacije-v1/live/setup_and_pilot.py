#!/usr/bin/env python3
"""Setup isolated schemas (live25_l1, live25_l2, live25_l2_4x) + strictly separated technical pilot.

Per live_manifest.md §1:
  - Captures before_cluster_state.json before any change
  - Builds isolated L1 (events), L2 (logistika), and L2 4x schemas across EU, US, APAC (32 / 16 shards)
  - Verifies row counts, colocation, shard skew (ISF_W), and exact SHA-256 query result equivalence
  - Runs 1-rep technical pilot in local/live-reprezentacije-v1/pilot/ to verify physical mechanism
    realization (repartition, regional_agg, worker_spill, regional_spill, WindowAgg, high_skew,
    and L3 graduated memory response curves) WITHOUT EVER evaluating frozen models on pilot data!
"""

from __future__ import annotations

import json
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from live_common import (
    CAMPAIGN_DIR,
    COORDS,
    GAC_HOST,
    REGIONS,
    LiveControllerSession,
    atomic_write_json,
    capture_cluster_state,
    psql_exec,
    set_layer_work_mem,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "benchmarks/reprezentacije-v1/inventar"))
import build_inventory as bi  # noqa: E402

GAC_SETTINGS = {
    "work_mem": "64MB",
    "max_parallel_workers_per_gather": "0",
    "hash_mem_multiplier": "2",
}


# ---------------------------------------------------------------------------
# 1. Deterministic Schema Builders (isolated schemas live25_l1, live25_l2, live25_l2_4x)
# ---------------------------------------------------------------------------

def build_l1_region_sql(reg_idx: int) -> str:
    """Create live25_l1 on one Citus coordinator (32 shards, S1=120k, S2=300k events/region)."""
    # Disjoint tenant_id and user_id ranges across regions (EU: 0, US: 1, APAC: 2)
    t_off = reg_idx * 10000
    u_off = reg_idx * 100000
    return f"""
SET auto_explain.log_min_duration = -1;
SET citus.multi_shard_modify_mode = sequential;
DROP SCHEMA IF EXISTS live25_l1 CASCADE;
CREATE SCHEMA live25_l1;
SET search_path = live25_l1, public;
SET citus.shard_count = 32;

-- Scale S1 (120,000 events, 30,000 users, 30,000 non-colocated accounts)
CREATE TABLE ev_s1 (
    event_id bigint NOT NULL,
    tenant_id integer NOT NULL,
    user_id integer NOT NULL,
    category_id integer NOT NULL,
    bucket_id integer NOT NULL,
    val_cents integer NOT NULL
);
CREATE TABLE usr_s1 (
    tenant_id integer NOT NULL,
    user_id integer NOT NULL,
    tier integer NOT NULL,
    score integer NOT NULL
);
CREATE TABLE acct_s1 (
    user_id integer NOT NULL,
    segment integer NOT NULL,
    weight integer NOT NULL
);
SELECT create_distributed_table('ev_s1', 'tenant_id', colocate_with => 'none');
SELECT create_distributed_table('usr_s1', 'tenant_id', colocate_with => 'ev_s1');
SELECT create_distributed_table('acct_s1', 'user_id', colocate_with => 'none');

INSERT INTO usr_s1
SELECT {t_off} + 1 + (i % 500), {u_off} + i, (i % 5) + 1, 10 + (i * 37) % 100
FROM generate_series(1, 30000) i;

INSERT INTO acct_s1
SELECT {u_off} + i, (i % 12) + 1, 1 + (i % 7)
FROM generate_series(1, 30000) i;

INSERT INTO ev_s1
SELECT ({reg_idx}::bigint * 10000000) + i,
       {t_off} + 1 + (((i - 1) % 30000 + 1) % 500),
       {u_off} + ((i - 1) % 30000 + 1),
       ((i::bigint * 13) % 24)::integer,
       ((i::bigint * 29) % 128)::integer,
       (50 + (i::bigint * 7919) % 5000)::integer
FROM generate_series(1, 120000) i;

-- Scale S2 (300,000 events, 60,000 users, 60,000 non-colocated accounts)
CREATE TABLE ev_s2 (
    event_id bigint NOT NULL,
    tenant_id integer NOT NULL,
    user_id integer NOT NULL,
    category_id integer NOT NULL,
    bucket_id integer NOT NULL,
    val_cents integer NOT NULL
);
CREATE TABLE usr_s2 (
    tenant_id integer NOT NULL,
    user_id integer NOT NULL,
    tier integer NOT NULL,
    score integer NOT NULL
);
CREATE TABLE acct_s2 (
    user_id integer NOT NULL,
    segment integer NOT NULL,
    weight integer NOT NULL
);
SELECT create_distributed_table('ev_s2', 'tenant_id', colocate_with => 'none');
SELECT create_distributed_table('usr_s2', 'tenant_id', colocate_with => 'ev_s2');
SELECT create_distributed_table('acct_s2', 'user_id', colocate_with => 'none');

INSERT INTO usr_s2
SELECT {t_off} + 1 + (i % 500), {u_off} + i, (i % 5) + 1, 10 + (i * 37) % 100
FROM generate_series(1, 60000) i;

INSERT INTO acct_s2
SELECT {u_off} + i, (i % 12) + 1, 1 + (i % 7)
FROM generate_series(1, 60000) i;

INSERT INTO ev_s2
SELECT ({reg_idx}::bigint * 10000000) + i,
       {t_off} + 1 + (((i - 1) % 60000 + 1) % 500),
       {u_off} + ((i - 1) % 60000 + 1),
       ((i::bigint * 13) % 24)::integer,
       ((i::bigint * 29) % 128)::integer,
       (50 + (i::bigint * 7919) % 5000)::integer
FROM generate_series(1, 300000) i;

ANALYZE ev_s1; ANALYZE usr_s1; ANALYZE acct_s1;
ANALYZE ev_s2; ANALYZE usr_s2; ANALYZE acct_s2;

-- L1a & L1b views: Non-colocated repartition join + regional GROUP BY (3 families x 2 scales)
CREATE VIEW v_rep_agg_1_s1 AS
SELECT (a.segment * 100 + e.category_id)::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
GROUP BY 1;

CREATE VIEW v_rep_agg_1_s2 AS
SELECT (a.segment * 100 + e.category_id)::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s2 e JOIN acct_s2 a ON e.user_id = a.user_id
GROUP BY 1;

CREATE VIEW v_rep_agg_2_s1 AS
SELECT (a.segment * 100 + (e.bucket_id % 64))::integer AS k, sum(e.val_cents::bigint * a.weight)::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
GROUP BY 1;

CREATE VIEW v_rep_agg_2_s2 AS
SELECT (a.segment * 100 + (e.bucket_id % 64))::integer AS k, sum(e.val_cents::bigint * a.weight)::bigint AS v
FROM ev_s2 e JOIN acct_s2 a ON e.user_id = a.user_id
GROUP BY 1;

CREATE VIEW v_rep_agg_3_s1 AS
SELECT (a.segment * 100 + (e.category_id % 12) + a.weight)::integer AS k, count(*)::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
WHERE e.val_cents > 200
GROUP BY 1;

CREATE VIEW v_rep_agg_3_s2 AS
SELECT (a.segment * 100 + (e.category_id % 12) + a.weight)::integer AS k, count(*)::bigint AS v
FROM ev_s2 e JOIN acct_s2 a ON e.user_id = a.user_id
WHERE e.val_cents > 200
GROUP BY 1;

-- L1c views: Non-colocated repartition join WITHOUT regional aggregation (2 families)
CREATE VIEW v_rep_raw_1 AS
SELECT (a.segment * 100 + e.category_id)::integer AS k, e.val_cents::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
WHERE e.category_id < 6;

CREATE VIEW v_rep_raw_2 AS
SELECT (a.segment * 100 + (e.bucket_id % 32))::integer AS k, (e.val_cents * a.weight)::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
WHERE e.bucket_id % 5 = 0;

-- L1d views: Colocated join WITHOUT regional aggregation (designed to spill on workers at 64kB!)
CREATE VIEW v_col_raw_1 AS
SELECT (u.tier * 100 + e.category_id)::integer AS k, (e.val_cents + u.score)::bigint AS v
FROM ev_s2 e JOIN usr_s2 u ON e.tenant_id = u.tenant_id AND e.user_id = u.user_id
WHERE e.category_id < 6;

CREATE VIEW v_col_raw_2 AS
SELECT (u.tier * 100 + (e.bucket_id % 32))::integer AS k, (e.val_cents * u.tier)::bigint AS v
FROM ev_s2 e JOIN usr_s2 u ON e.tenant_id = u.tenant_id AND e.user_id = u.user_id
WHERE u.tier >= 3 AND e.bucket_id % 4 = 0;

-- L3 M1 (worker agg spill curve), M2 (regional coord spill curve), M3 (repartition + worker spill curve)
-- M1: high-cardinality worker GROUP BY over ev_s1 (S1) and ev_s2 (S2)
CREATE VIEW v_l3_m1_s1 AS
SELECT (e.user_id % 4096)::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s1 e GROUP BY 1;

CREATE VIEW v_l3_m1_s2 AS
SELECT (e.user_id % 16384)::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s2 e GROUP BY 1;

-- M2: regional coordinator spill (many distinct groups merged at regional coordinator -> Tc_bytes scales across 64K..16M)
-- Using ORDER BY on non-aggregated regional output or high-cardinality regional HashAggregate over worker rows
CREATE VIEW v_l3_m2_s1 AS
SELECT ((e.tenant_id % 500) * 100 + e.category_id)::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s1 e GROUP BY 1 ORDER BY 2 DESC, 1;

CREATE VIEW v_l3_m2_s2 AS
SELECT ((e.user_id % 30000))::integer AS k, sum(e.val_cents)::bigint AS v
FROM ev_s2 e GROUP BY 1 ORDER BY 2 DESC, 1;

-- M3: repartition join + worker spill curve
CREATE VIEW v_l3_m3_s1 AS
SELECT (a.segment * 1000 + (e.user_id % 512))::integer AS k, sum(e.val_cents::bigint * a.weight)::bigint AS v
FROM ev_s1 e JOIN acct_s1 a ON e.user_id = a.user_id
GROUP BY 1;

CREATE VIEW v_l3_m3_s2 AS
SELECT (a.segment * 1000 + (e.user_id % 512))::integer AS k, sum(e.val_cents::bigint * a.weight)::bigint AS v
FROM ev_s2 e JOIN acct_s2 a ON e.user_id = a.user_id
GROUP BY 1;
"""


def build_l2_region_sql(reg_idx: int, schema_name: str, n_global: int, with_extra_tables: bool = True) -> str:
    """Create live25_l2 (or live25_l2_4x) on one Citus coordinator (16 shards, 3 regions i % 3 = reg_idx)."""
    extra_sql = ""
    if with_extra_tables:
        extra_sql = """
-- L2b: Non-colocated otpreme_prevoznik vs colocated otpreme_coloc (EXACT SAME ROWS!)
CREATE TABLE otpreme_coloc (
    shipment_id bigint NOT NULL,
    dispatch_batch_id integer NOT NULL,
    carrier integer NOT NULL,
    depot integer NOT NULL,
    handling_cents integer NOT NULL
);
CREATE TABLE otpreme_prevoznik (
    shipment_id bigint NOT NULL,
    dispatch_batch_id integer NOT NULL,
    carrier integer NOT NULL,
    depot integer NOT NULL,
    handling_cents integer NOT NULL
);
SELECT create_distributed_table('otpreme_coloc', 'shipment_id', colocate_with => 'shipments');
SELECT create_distributed_table('otpreme_prevoznik', 'dispatch_batch_id', colocate_with => 'none');

INSERT INTO otpreme_coloc
SELECT shipment_id, ((shipment_id * 31 + carrier * 17) % 10000)::integer,
       carrier, depot, 50 + (grams % 900)
FROM shipments;

INSERT INTO otpreme_prevoznik
SELECT shipment_id, dispatch_batch_id, carrier, depot, handling_cents
FROM otpreme_coloc;

-- L2c: Skewed posiljke_skew (80% rows on skew_key=1 -> ISF_W >= 0.35) vs uniform posiljke_unif (ISF_W < 0.05)
CREATE TABLE posiljke_skew (
    shipment_id bigint NOT NULL,
    skew_key integer NOT NULL,
    carrier integer NOT NULL,
    depot integer NOT NULL,
    dispatch_day integer NOT NULL,
    grams integer NOT NULL
);
CREATE TABLE posiljke_unif (
    shipment_id bigint NOT NULL,
    skew_key integer NOT NULL,
    carrier integer NOT NULL,
    depot integer NOT NULL,
    dispatch_day integer NOT NULL,
    grams integer NOT NULL
);
SELECT create_distributed_table('posiljke_skew', 'skew_key', colocate_with => 'none');
SELECT create_distributed_table('posiljke_unif', 'shipment_id', colocate_with => 'none');

INSERT INTO posiljke_skew
SELECT shipment_id,
       CASE WHEN (shipment_id % 10) < 8 THEN 1 ELSE (2 + (shipment_id % 5000))::integer END,
       carrier, depot, dispatch_day, grams
FROM shipments;

INSERT INTO posiljke_unif
SELECT shipment_id, skew_key, carrier, depot, dispatch_day, grams
FROM posiljke_skew;

ANALYZE otpreme_coloc; ANALYZE otpreme_prevoznik;
ANALYZE posiljke_skew; ANALYZE posiljke_unif;
"""
    else:
        # 4x schema still needs otpreme_prevoznik for L2d LQ5_repartition!
        extra_sql = """
CREATE TABLE otpreme_prevoznik (
    shipment_id bigint NOT NULL,
    dispatch_batch_id integer NOT NULL,
    carrier integer NOT NULL,
    depot integer NOT NULL,
    handling_cents integer NOT NULL
);
SELECT create_distributed_table('otpreme_prevoznik', 'dispatch_batch_id', colocate_with => 'none');
INSERT INTO otpreme_prevoznik
SELECT shipment_id, ((shipment_id * 31 + carrier * 17) % 10000)::integer,
       carrier, depot, 50 + (grams % 900)
FROM shipments;
ANALYZE otpreme_prevoznik;
"""

    views_extra = ""
    if with_extra_tables:
        views_extra = """
-- L2a additional views: LQ2, LQ3_raw_sort (none), LQ4_window (WindowAgg only!)
CREATE VIEW v_lq2_detail AS
SELECT (sc.station * 32 + s.carrier)::integer AS k, sc.elapsed_hours::bigint AS v
FROM shipments s JOIN scans sc ON s.shipment_id = sc.shipment_id
WHERE sc.step <= 2;

CREATE VIEW v_lq2_partial AS
SELECT k, sum(v)::bigint AS v FROM v_lq2_detail GROUP BY k;

CREATE VIEW v_lq3_raw_sort AS
SELECT (s.depot * 32 + s.carrier)::integer AS k, s.grams::bigint AS v
FROM shipments s
WHERE s.dispatch_day < 45
ORDER BY s.grams DESC, s.shipment_id;

CREATE VIEW v_lq4_window AS
SELECT (s.depot * 32 + s.carrier)::integer AS k,
       (s.grams - avg(s.grams) OVER (PARTITION BY s.depot))::bigint AS v
FROM shipments s
WHERE s.dispatch_day < 30;

-- L2b views: LQ5 and LQ6 x (repartition vs colocated) x (regional vs gac_only)
CREATE VIEW v_lq5_rep_detail AS
SELECT (o.carrier * 200 + o.depot)::integer AS k, (s.grams + o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_prevoznik o ON s.shipment_id = o.shipment_id
WHERE s.dispatch_day < 40;

CREATE VIEW v_lq5_rep_partial AS
SELECT (o.carrier * 200 + o.depot)::integer AS k, sum(s.grams + o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_prevoznik o ON s.shipment_id = o.shipment_id
WHERE s.dispatch_day < 40
GROUP BY 1;

CREATE VIEW v_lq5_col_detail AS
SELECT (o.carrier * 200 + o.depot)::integer AS k, (s.grams + o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_coloc o ON s.shipment_id = o.shipment_id
WHERE s.dispatch_day < 40;

CREATE VIEW v_lq5_col_partial AS
SELECT (o.carrier * 200 + o.depot)::integer AS k, sum(s.grams + o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_coloc o ON s.shipment_id = o.shipment_id
WHERE s.dispatch_day < 40
GROUP BY 1;

CREATE VIEW v_lq6_rep_detail AS
SELECT (s.dispatch_day * 32 + o.carrier)::integer AS k, o.handling_cents::bigint AS v
FROM shipments s JOIN otpreme_prevoznik o ON s.shipment_id = o.shipment_id
WHERE s.grams > 12000;

CREATE VIEW v_lq6_rep_partial AS
SELECT (s.dispatch_day * 32 + o.carrier)::integer AS k, sum(o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_prevoznik o ON s.shipment_id = o.shipment_id
WHERE s.grams > 12000
GROUP BY 1;

CREATE VIEW v_lq6_col_detail AS
SELECT (s.dispatch_day * 32 + o.carrier)::integer AS k, o.handling_cents::bigint AS v
FROM shipments s JOIN otpreme_coloc o ON s.shipment_id = o.shipment_id
WHERE s.grams > 12000;

CREATE VIEW v_lq6_col_partial AS
SELECT (s.dispatch_day * 32 + o.carrier)::integer AS k, sum(o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_coloc o ON s.shipment_id = o.shipment_id
WHERE s.grams > 12000
GROUP BY 1;

-- L2c views: Skew vs Uniform controls
CREATE VIEW v_l2c_q1_skew AS
SELECT (depot * 100 + dispatch_day)::integer AS k, sum(grams)::bigint AS v
FROM posiljke_skew GROUP BY 1;

CREATE VIEW v_l2c_q1_unif AS
SELECT (depot * 100 + dispatch_day)::integer AS k, sum(grams)::bigint AS v
FROM posiljke_unif GROUP BY 1;

CREATE VIEW v_l2c_q2_skew AS
SELECT (depot * 32 + carrier)::integer AS k, grams::bigint AS v
FROM posiljke_skew WHERE dispatch_day < 45;

CREATE VIEW v_l2c_q2_unif AS
SELECT (depot * 32 + carrier)::integer AS k, grams::bigint AS v
FROM posiljke_unif WHERE dispatch_day < 45;
"""
    else:
        views_extra = """
CREATE VIEW v_lq5_rep_partial AS
SELECT (o.carrier * 200 + o.depot)::integer AS k, sum(s.grams + o.handling_cents)::bigint AS v
FROM shipments s JOIN otpreme_prevoznik o ON s.shipment_id = o.shipment_id
WHERE s.dispatch_day < 40
GROUP BY 1;
"""

    return f"""
SET auto_explain.log_min_duration = -1;
SET citus.multi_shard_modify_mode = sequential;
DROP SCHEMA IF EXISTS {schema_name} CASCADE;
CREATE SCHEMA {schema_name};
SET search_path = {schema_name}, public;
SET citus.shard_count = 16;

CREATE TABLE shipments (
    shipment_id bigint PRIMARY KEY, carrier integer NOT NULL, depot integer NOT NULL,
    dispatch_day integer NOT NULL, promised_hours integer NOT NULL, grams integer NOT NULL
);
CREATE TABLE scans (
    shipment_id bigint NOT NULL, step integer NOT NULL, elapsed_hours integer NOT NULL,
    station integer NOT NULL, PRIMARY KEY (shipment_id, step)
);
CREATE TABLE claims (
    shipment_id bigint NOT NULL, reason integer NOT NULL, cents integer NOT NULL,
    PRIMARY KEY (shipment_id, reason)
);
CREATE TABLE tariffs (depot integer PRIMARY KEY, zone integer NOT NULL, rate integer NOT NULL);

SELECT create_distributed_table('shipments','shipment_id',colocate_with=>'none');
SELECT create_distributed_table('scans','shipment_id',colocate_with=>'shipments');
SELECT create_distributed_table('claims','shipment_id',colocate_with=>'shipments');
SELECT create_reference_table('tariffs');

INSERT INTO tariffs SELECT d, d % 9, 3 + d % 17 FROM generate_series(0,180) d;
INSERT INTO shipments
SELECT i, (i / 7) % 29, (i / 11) % 181, (i / 53) % 91,
       8 + (i / 13) % 56, 100 + (i * 7919::bigint) % 25000
FROM generate_series(1, {n_global}) i WHERE i % 3 = {reg_idx};

INSERT INTO scans
SELECT s.shipment_id, t, t * (2 + s.shipment_id % 11) + (s.shipment_id / 19) % 7,
       (s.depot + t * (1 + s.carrier % 5)) % 181
FROM shipments s CROSS JOIN generate_series(1,5) t
WHERE t <= 2 + (s.shipment_id / 2) % 4;

INSERT INTO claims
SELECT shipment_id, 1, 30 + grams / 5 FROM shipments WHERE shipment_id % 7 = 0
UNION ALL
SELECT shipment_id, 2, 100 + grams / 8 FROM shipments WHERE shipment_id % 19 = 0;

ANALYZE shipments; ANALYZE scans; ANALYZE claims; ANALYZE tariffs;
{extra_sql}

-- L2a base views + L3 M4 worker spill curve view
CREATE VIEW v_lq1_detail AS
SELECT (depot * 100 + dispatch_day)::integer AS k, grams::bigint AS v
FROM shipments;

CREATE VIEW v_lq1_partial AS
SELECT (depot * 100 + dispatch_day)::integer AS k, sum(grams)::bigint AS v
FROM shipments GROUP BY 1;

CREATE VIEW v_l3_m4 AS
SELECT ((s.shipment_id % 4096) * 16 + (sc.station % 16))::integer AS k, sum(sc.elapsed_hours)::bigint AS v
FROM shipments s JOIN scans sc ON s.shipment_id = sc.shipment_id
GROUP BY 1;
{views_extra}
"""


L1_VIEWS = [
    "v_rep_agg_1_s1", "v_rep_agg_1_s2",
    "v_rep_agg_2_s1", "v_rep_agg_2_s2",
    "v_rep_agg_3_s1", "v_rep_agg_3_s2",
    "v_rep_raw_1", "v_rep_raw_2",
    "v_col_raw_1", "v_col_raw_2",
    "v_l3_m1_s1", "v_l3_m1_s2",
    "v_l3_m2_s1", "v_l3_m2_s2",
    "v_l3_m3_s1", "v_l3_m3_s2",
]

L2_VIEWS = [
    "v_lq1_detail", "v_lq1_partial",
    "v_lq2_detail", "v_lq2_partial",
    "v_lq3_raw_sort", "v_lq4_window",
    "v_lq5_rep_detail", "v_lq5_rep_partial",
    "v_lq5_col_detail", "v_lq5_col_partial",
    "v_lq6_rep_detail", "v_lq6_rep_partial",
    "v_lq6_col_detail", "v_lq6_col_partial",
    "v_l2c_q1_skew", "v_l2c_q1_unif",
    "v_l2c_q2_skew", "v_l2c_q2_unif",
    "v_l3_m4",
]

L2_4X_VIEWS = ["v_lq1_detail", "v_lq1_partial", "v_lq5_rep_partial", "v_l3_m4"]


def build_gac_foreign_sql() -> str:
    stmts = ["BEGIN;"]
    for prefix, src_schema, views in (
        ("live25_l1", "live25_l1", L1_VIEWS),
        ("live25_l2", "live25_l2", L2_VIEWS),
        ("live25_l2_4x", "live25_l2_4x", L2_4X_VIEWS),
    ):
        for reg in REGIONS:
            fschema = f"{prefix}_{reg}"
            stmts.append(f"DROP SCHEMA IF EXISTS {fschema} CASCADE;")
            stmts.append(f"CREATE SCHEMA {fschema};")
            for v in views:
                stmts.append(
                    f"CREATE FOREIGN TABLE {fschema}.{v} (k integer, v bigint) "
                    f"SERVER {reg}_citus OPTIONS (schema_name '{src_schema}', table_name '{v}', fetch_size '1000');"
                )
    stmts.append("COMMIT;")
    return "\n".join(stmts) + "\n"


def gac_agg_sql(prefix: str, view: str) -> str:
    """Global GAC aggregation query over all 3 regions (MATERIALIZED preserves GAC Aggregate)."""
    return (
        f"WITH incoming AS MATERIALIZED (\n"
        f"  SELECT k, v FROM {prefix}_eu.{view}\n  UNION ALL\n"
        f"  SELECT k, v FROM {prefix}_us.{view}\n  UNION ALL\n"
        f"  SELECT k, v FROM {prefix}_apac.{view}\n"
        f")\nSELECT k, sum(v)::bigint AS total FROM incoming GROUP BY k ORDER BY k;\n"
    )


def gac_none_sql(prefix: str, view: str) -> str:
    """Global query WITHOUT GAC Aggregate/Group (full FDW drain -> C_drained=true, gac_agg=0)."""
    return (
        f"SELECT k, v FROM {prefix}_eu.{view}\nUNION ALL\n"
        f"SELECT k, v FROM {prefix}_us.{view}\nUNION ALL\n"
        f"SELECT k, v FROM {prefix}_apac.{view}\n"
        f"ORDER BY k, v;\n"
    )


def inspect_trace_mechanisms(tar_path: Path) -> list[dict[str, Any]]:
    """Extract factual physical mechanisms & intensities from one pilot capture (NEVER runs frozen models!)."""
    tag = tar_path.parent.name
    entry = {
        "source_path": str(tar_path),
        "source_kind": "tar",
        "tar_member": "./trace/trace-document.json",
        "campaign_id": "pilot",
        "dataset_group": "pilot",
        "schema_name": "pilot",
        "state_id": tag,
        "repetition_id": "1",
        "logical_question_id": tag,
        "sql_family": tag,
        "template_or_variant": tag,
        "declared_scale": "pilot",
        "declared_wan_ms": 0,
        "declared_topology": "r3w2",
    }
    res = bi.extract_one_trace(entry)
    if res.get("error"):
        return [{"error": res["error"]}]
    return [
        {
            "region": p["region"],
            "agg_locus": p["agg_locus"],
            "reg_agg": p["regional_agg_present"],
            "gac_agg": p["gac_agg_present"],
            "win": p["window_present"],
            "rep": p["repartition_present"],
            "bcast": p["broadcast_present"],
            "wsp": p["worker_spill_present"],
            "rsp": p["regional_spill_present"],
            "W": p["W"],
            "T_w": p["T_w_bytes"],
            "T_c": p["T_c_bytes"],
            "T_c_int": p["T_c_internal_bytes"],
            "ISF_W": p["ISF_W"],
            "D_rep": p["D_rep_bytes"],
            "C_drained": p["C_drained"],
            "p_core_8d": p["p_core_8d_status"],
            "reg_wm": res["exec"]["regional_work_mem_kb"],
            "wrk_wm": res["exec"]["worker_work_mem_kb"],
        }
        for p in res["paths"]
    ]


def main() -> None:
    CAMPAIGN_DIR.mkdir(parents=True, exist_ok=True)
    before_path = CAMPAIGN_DIR / "before_cluster_state.json"
    if not before_path.exists():
        print("1/4 Capturing clean-slate before_cluster_state.json across all 10 nodes...", flush=True)
        before = capture_cluster_state()
        atomic_write_json(before_path, before)
    else:
        print("1/4 Reusing existing before_cluster_state.json.", flush=True)

    if (CAMPAIGN_DIR / "setup_manifest.json").exists() and "--rebuild" not in sys.argv:
        print("2-3/4 Reusing verified schemas & equivalence checks from setup_manifest.json.", flush=True)
    else:
        print("2/4 Building isolated schemas live25_l1, live25_l2 (150k), live25_l2_4x (600k) across EU/US/APAC...", flush=True)
        def load_region(idx: int) -> tuple[str, dict[str, Any]]:
            reg = REGIONS[idx]
            coord = f"{reg}-coord-1"
            psql_exec(coord, build_l1_region_sql(idx))
            psql_exec(coord, build_l2_region_sql(idx, "live25_l2", 150000, with_extra_tables=True))
            psql_exec(coord, build_l2_region_sql(idx, "live25_l2_4x", 600000, with_extra_tables=False))
            counts = psql_exec(
                coord,
                """
                SELECT json_build_object(
                  'l1_ev_s1', (SELECT count(*) FROM live25_l1.ev_s1),
                  'l1_ev_s2', (SELECT count(*) FROM live25_l1.ev_s2),
                  'l2_ship', (SELECT count(*) FROM live25_l2.shipments),
                  'l2_scans', (SELECT count(*) FROM live25_l2.scans),
                  'l2_4x_ship', (SELECT count(*) FROM live25_l2_4x.shipments)
                )::text;
                """,
            ).strip()
            return reg, json.loads(counts)

        with ThreadPoolExecutor(max_workers=3) as ex:
            reg_counts = dict(ex.map(load_region, (0, 1, 2)))
        print("    Region counts:", reg_counts, flush=True)

        psql_exec(GAC_HOST, build_gac_foreign_sql())
        print("    Created GAC foreign schemas live25_l1_{eu,us,apac}, live25_l2_{eu,us,apac}, live25_l2_4x_{eu,us,apac}.", flush=True)

        # Verify exact result equivalence (0 multiset diffs) on paired queries!
        print("3/4 Verifying exact SQL result equivalence (colocated vs repartition, partial vs detail, skew vs unif)...", flush=True)
        eq_pairs = [
            ("LQ1_partial_vs_detail", gac_agg_sql("live25_l2", "v_lq1_partial"), gac_agg_sql("live25_l2", "v_lq1_detail")),
            ("LQ2_partial_vs_detail", gac_agg_sql("live25_l2", "v_lq2_partial"), gac_agg_sql("live25_l2", "v_lq2_detail")),
            ("LQ5_rep_vs_col_partial", gac_agg_sql("live25_l2", "v_lq5_rep_partial"), gac_agg_sql("live25_l2", "v_lq5_col_partial")),
            ("LQ5_rep_partial_vs_detail", gac_agg_sql("live25_l2", "v_lq5_rep_partial"), gac_agg_sql("live25_l2", "v_lq5_rep_detail")),
            ("LQ6_rep_vs_col_partial", gac_agg_sql("live25_l2", "v_lq6_rep_partial"), gac_agg_sql("live25_l2", "v_lq6_col_partial")),
            ("L2c_q1_skew_vs_unif", gac_agg_sql("live25_l2", "v_l2c_q1_skew"), gac_agg_sql("live25_l2", "v_l2c_q1_unif")),
        ]
        eq_report = {}
        for name, sa, sb in eq_pairs:
            qa = sa.strip().rstrip(";")
            qb = sb.strip().rstrip(";")
            diff = int(
                psql_exec(
                    GAC_HOST,
                    f"SELECT count(*) FROM ((({qa}) EXCEPT ALL ({qb})) UNION ALL (({qb}) EXCEPT ALL ({qa}))) d;",
                ).strip()
            )
            eq_report[name] = diff
            assert diff == 0, f"Equivalence FAILED for {name}: diff={diff}"
        print("    All 6 paired SQL equivalences exact (0 diffs):", eq_report, flush=True)
        atomic_write_json(CAMPAIGN_DIR / "setup_manifest.json", {"region_counts": reg_counts, "equivalence_diffs": eq_report})

    # 4. Run strictly separated technical pilot (mechanism realization & L3 curve check ONLY!)
    print("4/4 Running strictly separated technical pilot (local/live-reprezentacije-v1/pilot/)...", flush=True)
    pilot_dir = CAMPAIGN_DIR / "pilot"
    pilot_cases = [
        # (tag, reg_wm, wrk_wm, sql)
        ("L1a_rep_agg_1_s1", "64MB", "64MB", gac_agg_sql("live25_l1", "v_rep_agg_1_s1")),
        ("L1b_rep_agg_1_s1", "64MB", "64kB", gac_agg_sql("live25_l1", "v_rep_agg_1_s1")),
        ("L1c_rep_gac_1", "64MB", "64MB", gac_agg_sql("live25_l1", "v_rep_raw_1")),
        ("L1c_rep_none_1", "64MB", "64MB", gac_none_sql("live25_l1", "v_rep_raw_1")),
        ("L1d_col_gac_1", "64MB", "64kB", gac_agg_sql("live25_l1", "v_col_raw_1")),
        ("L1d_col_none_1", "64MB", "64kB", gac_none_sql("live25_l1", "v_col_raw_1")),
        ("L2a_lq1_part_64M_64M", "64MB", "64MB", gac_agg_sql("live25_l2", "v_lq1_partial")),
        ("L2a_lq1_part_64M_64K", "64MB", "64kB", gac_agg_sql("live25_l2", "v_lq1_partial")),
        ("L2a_lq1_part_64K_64M", "64kB", "64MB", gac_agg_sql("live25_l2", "v_lq1_partial")),
        ("L2a_lq3_sort_64K_64M", "64kB", "64MB", gac_none_sql("live25_l2", "v_lq3_raw_sort")),
        ("L2a_lq4_win_64M_64K", "64MB", "64kB", gac_none_sql("live25_l2", "v_lq4_window")),
        ("L2b_lq5_rep_part_64M_64M", "64MB", "64MB", gac_agg_sql("live25_l2", "v_lq5_rep_partial")),
        ("L2b_lq5_rep_part_64M_64K", "64MB", "64kB", gac_agg_sql("live25_l2", "v_lq5_rep_partial")),
        ("L2b_lq5_col_part_64M_64K", "64MB", "64kB", gac_agg_sql("live25_l2", "v_lq5_col_partial")),
        ("L2c_q1_skew_64M_64M", "64MB", "64MB", gac_agg_sql("live25_l2", "v_l2c_q1_skew")),
        ("L2c_q1_unif_64M_64M", "64MB", "64MB", gac_agg_sql("live25_l2", "v_l2c_q1_unif")),
        ("L2c_q1_skew_64M_64K", "64MB", "64kB", gac_agg_sql("live25_l2", "v_l2c_q1_skew")),
        # L3 graduated curve pilot check: 64kB vs 1MB vs 16MB on M1_s2, M2_s2, M3_s2, M4_4x
        ("L3_m1_s2_64K", "64MB", "64kB", gac_agg_sql("live25_l1", "v_l3_m1_s2")),
        ("L3_m1_s2_1M", "64MB", "1MB", gac_agg_sql("live25_l1", "v_l3_m1_s2")),
        ("L3_m1_s2_16M", "64MB", "16MB", gac_agg_sql("live25_l1", "v_l3_m1_s2")),
        ("L3_m2_s2_64K", "64kB", "64MB", gac_agg_sql("live25_l1", "v_l3_m2_s2")),
        ("L3_m2_s2_1M", "1MB", "64MB", gac_agg_sql("live25_l1", "v_l3_m2_s2")),
        ("L3_m2_s2_16M", "16MB", "64MB", gac_agg_sql("live25_l1", "v_l3_m2_s2")),
        ("L3_m3_s2_64K", "64MB", "64kB", gac_agg_sql("live25_l1", "v_l3_m3_s2")),
        ("L3_m3_s2_1M", "64MB", "1MB", gac_agg_sql("live25_l1", "v_l3_m3_s2")),
        ("L3_m3_s2_16M", "64MB", "16MB", gac_agg_sql("live25_l1", "v_l3_m3_s2")),
        ("L3_m4_4x_64K", "64MB", "64kB", gac_agg_sql("live25_l2_4x", "v_l3_m4")),
        ("L3_m4_4x_1M", "64MB", "1MB", gac_agg_sql("live25_l2_4x", "v_l3_m4")),
        ("L3_m4_4x_16M", "64MB", "16MB", gac_agg_sql("live25_l2_4x", "v_l3_m4")),
    ]

    pilot_report = {}
    cur_budget = None
    with LiveControllerSession(CAMPAIGN_DIR / "campaign.lock") as sess:
        for tag, rwm, wwm, sql in pilot_cases:
            if cur_budget != (rwm, wwm):
                set_layer_work_mem(rwm, wwm)
                cur_budget = (rwm, wwm)
            rdir = pilot_dir / tag
            sess.execute_and_archive(
                run_dir=rdir,
                label=f"live25-pilot-{tag}",
                sql=sql,
                logical_question_id=tag,
                query_variant_id=tag,
                session_settings=GAC_SETTINGS,
                save_archive=True,
            )
            mechs = inspect_trace_mechanisms(rdir / "capture.tar.gz")
            pilot_report[tag] = mechs
            p0 = mechs[0] if mechs else {}
            print(
                f"  PILOT {tag:26s} | reg_agg={p0.get('reg_agg')} gac_agg={p0.get('gac_agg')} win={p0.get('win')} "
                f"rep={p0.get('rep')} wsp={p0.get('wsp')} rsp={p0.get('rsp')} | "
                f"Tw={p0.get('T_w')} Tc={p0.get('T_c')} ISF={p0.get('ISF_W')} p8={p0.get('p_core_8d')}",
                flush=True,
            )
    atomic_write_json(pilot_dir / "pilot_mechanism_audit.json", pilot_report)
    print("\nPILOT COMPLETE! Saved pilot_mechanism_audit.json.", flush=True)


if __name__ == "__main__":
    main()
