#!/usr/bin/env python3
"""Build a unified, strictly offline, model-free inventory of all retained Citracer traces.

Generates six artifacts in this directory (no model fitting, no feature selection,
no thesis edits, no cloud runs):
  1. execution_inventory.csv  - one row per unique trace execution (deduplicated by trace_sha256)
  2. path_inventory.csv       - one row per uniquely identified regional execution path p in P(e)
  3. regime_coverage.csv      - observed physical mechanism combinations by campaign/schema/topology/family
  4. pair_manifest.csv        - controlled pairs, repetitions, and interventions (including no-op pairs)
  5. feature_contract.md      - formal semantics, denominators, missingness rules, and measured availability
  6. coverage_report.md       - honest audit of coverage, leakage-free splits, and missing live cells
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import itertools
import json
import math
import os
import re
import tarfile
from collections import Counter, defaultdict, deque
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from statistics import mean, median
from typing import Any

if __package__:
    from .corpus_environment import load_corpus_environment
else:
    from corpus_environment import load_corpus_environment

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
ELDIN_ROOT = Path(os.environ.get("CITRACER_ARCHIVE_ROOT", str(REPO_ROOT.parent / "eldin")))
EVIDENCE_ROOT = ELDIN_ROOT / "master-regimes-infra/generated/final-evidence"
THESIS_ART_ROOT = ELDIN_ROOT / "master-regimes-thesis/artifacts"

BASE_SCANS = {
    "Seq Scan",
    "Index Scan",
    "Index Only Scan",
    "Bitmap Heap Scan",
    "Tid Scan",
    "Tid Range Scan",
    "Sample Scan",
}
JOIN_NODES = {"Hash Join", "Merge Join", "Nested Loop"}
FDW_SEMANTICS = (
    "tcp_application_stream_bytes_including_postgresql_protocol_and_"
    "tls_framing_excluding_ip_tcp_headers"
)
OWNERSHIP_EDGES = {
    "dispatches_to",
    "regional_plan",
    "citus_internal_stage_plan",
    "plan_child",
    "citus_task",
    "actual_worker_execution",
    "actual_worker_plan",
    "repartition_stage_worker_execution",
    "nested_worker_execution",
    "coordinator_local_execution",
    "coordinator_task_execution",
    "coordinator_task_plan",
    "equivalent_execution_group_member",
    "group_scoped_worker_execution",
}
UNCERTAIN_EDGES = {"ambiguous_worker_evidence", "unmatched_worker_evidence"}


def is_nonneg_num(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def num_or_none(value: Any) -> float | None:
    if is_nonneg_num(value):
        return float(value)
    if isinstance(value, str):
        try:
            v = float(value)
            if math.isfinite(v) and v >= 0:
                return v
        except ValueError:
            return None
    return None


def safe_ratio(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b <= 0:
        return None
    return a / b


def safe_sum(values: list[float | None]) -> float | None:
    if not values or any(v is None for v in values):
        return None
    return float(sum(v for v in values if v is not None))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            cleaned = {}
            for k in fieldnames:
                v = row.get(k)
                if v is None:
                    cleaned[k] = ""
                elif isinstance(v, bool):
                    cleaned[k] = "true" if v else "false"
                elif isinstance(v, float):
                    cleaned[k] = f"{v:.6f}".rstrip("0").rstrip(".") if v != 0 else "0"
                else:
                    cleaned[k] = str(v)
            writer.writerow(cleaned)


def parse_pg_size_kb(val: Any) -> float | None:
    """Parse PostgreSQL work_mem setting (already kB integer string or with unit) into KiB."""
    if val is None:
        return None
    if isinstance(val, dict):
        val = val.get("value", val.get("setting"))
    if val is None:
        return None
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    s = str(val).strip()
    if not s:
        return None
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)$", s)
    if not m:
        return None
    n = float(m.group(1))
    u = m.group(2).lower()
    if u in ("", "kb", "kib"):
        return n if n > 0 else None
    if u in ("mb", "mib"):
        return n * 1024.0 if n > 0 else None
    if u in ("gb", "gib"):
        return n * 1024.0 * 1024.0 if n > 0 else None
    if u in ("b", "bytes"):
        return n / 1024.0 if n > 0 else None
    return None


def parse_scale_from_text(text: str) -> str:
    if not text:
        return ""
    s = text.lower()
    m = re.search(r"(?:^|[-_:])n([0-9]+)(?:$|[-_:])", s)
    if m:
        return m.group(1)
    for tok in ("xlarge", "large", "medium", "small", "4000000", "1600000", "1000000", "400000", "250000", "200000", "125000", "100000", "4096"):
        if tok in s:
            return tok
    return ""


def parse_delay_from_text(text: str) -> int | None:
    if not text:
        return None
    s = text.lower()
    m = re.search(r"(?:delay|d)([0-9]+)(?:ms)?(?:$|[-_:])", s)
    if m:
        return int(m.group(1))
    return None


def parse_fetch_from_text(text: str) -> int | None:
    if not text:
        return None
    s = text.lower()
    m = re.search(r"(?:fetch[-_]?size[-_]?|f|s)([0-9]+)(?:$|[-_:])", s)
    if m:
        v = int(m.group(1))
        if v in (100, 200, 500, 1000, 2000, 5000, 10000):
            return v
    return None


class TraceGraph:
    def __init__(self, graph: dict[str, Any]):
        self.nodes: dict[str, dict[str, Any]] = {n["id"]: n for n in graph.get("nodes", [])}
        self.out: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.inc: dict[tuple[str, str], list[str]] = defaultdict(list)
        for e in graph.get("edges", []):
            src, tgt, rel = e["source"], e["target"], e["relation"]
            if src in self.nodes and tgt in self.nodes:
                self.out[src, rel].append(tgt)
                self.inc[tgt, rel].append(src)

    def attrs(self, nid: str) -> dict[str, Any]:
        return self.nodes[nid].get("attributes", {})

    def props(self, nid: str) -> dict[str, Any]:
        return self.attrs(nid).get("properties", {})

    def tree(self, root: str) -> list[str]:
        seen: list[str] = []
        visited: set[str] = set()
        stack = [root]
        while stack:
            cur = stack.pop()
            if cur in visited:
                continue
            visited.add(cur)
            seen.append(cur)
            stack.extend(self.out[cur, "plan_child"])
        return seen


def op_executed(props: dict[str, Any]) -> bool:
    """True unless EXPLAIN explicitly recorded Actual Loops == 0 (never executed)."""
    loops = num_or_none(props.get("Actual Loops"))
    return loops is None or loops > 0


def op_emissions(props: dict[str, Any]) -> float | None:
    r = num_or_none(props.get("Actual Rows"))
    l = num_or_none(props.get("Actual Loops"))
    if r is None or l is None:
        return None
    return r * l


def op_has_spill(props: dict[str, Any]) -> bool:
    if not op_executed(props):
        return False
    tw = num_or_none(props.get("Temp Written Blocks"))
    if tw is not None and tw > 0:
        return True
    if props.get("Sort Space Type") == "Disk":
        return True
    du = num_or_none(props.get("Disk Usage"))
    if du is not None and du > 0:
        return True
    hb = num_or_none(props.get("HashAgg Batches")) or num_or_none(props.get("Hash Batches"))
    if hb is not None and hb > 1 and (tw or 0) > 0:
        return True
    return False


_TOPOLOGY_SEMANTIC_MAP: dict[str, str] = {
    "fdw-fetch-small": "topo_events_scan_sort",
    "fdw-fetch-large": "topo_events_scan_sort",
    "negative-control-a": "topo_events_scan_sort",
    "negative-control-b": "topo_events_scan_sort",
    "gac-finalize-low-memory": "topo_events_finalize_agg",
    "gac-finalize-high-memory": "topo_events_finalize_agg",
    "regional-finalize-low-memory": "topo_events_finalize_agg",
    "regional-finalize-high-memory": "topo_events_finalize_agg",
    "remote-path-default": "topo_events_count",
    "remote-path-delay-eu": "topo_events_count",
    "async-fdw-disabled": "topo_events_count",
    "async-fdw-enabled": "topo_events_count",
    "reference-join-gac": "topo_reference_join",
    "reference-join-regional": "topo_reference_join",
    "colocated-join-gac": "topo_colocated_join",
    "colocated-join-regional": "topo_colocated_join",
    "remote-distributed-join": "topo_global_users_join",
    "broadcast-small-side-join": "topo_global_users_join",
    "colocated-mechanism": "topo_joined_events_agg",
    "repartition-mechanism": "topo_joined_events_agg",
    "reshuffle-low-memory": "topo_joined_events_agg",
    "reshuffle-high-memory": "topo_joined_events_agg",
    "apac-repartition-join": "topo_joined_events_agg",
    "hot-shards-dispersed": "topo_hot_shards_agg",
    "hot-shards-concentrated": "topo_hot_shards_agg",
    "hot-worker-low-memory": "topo_hot_worker_agg",
    "hot-worker-high-memory": "topo_hot_worker_agg",
    "quick-three-region-pushdown": "topo_tenants_count",
    "repeated-eu-fdw-branches": "topo_eu_branch_reuse",
    "shared-eu-fdw-branch": "topo_eu_branch_reuse",
}


def resolve_semantic_sql_family(campaign_id: str, schema_name: str, logical_question_id: str) -> str:
    """Map campaign-scoped question/scenario IDs to true semantically independent SQL families."""
    q = logical_question_id
    if campaign_id in ("corpus", "regime_sig_blind"):
        return f"events:corpus:{q}"
    if campaign_id in ("mixture", "diff_loc"):
        return f"events:mixture:{q}"
    if campaign_id == "topology":
        return f"events:topology:{_TOPOLOGY_SEMANTIC_MAP.get(q, q)}"
    if campaign_id == "formula":
        if q in ("formula_raw", "formula_regional"):
            return "events:formula:agg_raw_or_regional"
        return f"events:formula:{q}"
    if campaign_id == "h3_panel":
        if q in ("gac_fanin", "regional_aggregate"):
            return "events:h3_panel:bucket_agg"
        return f"events:h3_panel:{q}"
    if campaign_id == "h1_macro":
        return "events:h1_macro:fdw_line_probe"
    if campaign_id == "h1_physical":
        return f"events:h1_physical:{q}"
    if campaign_id == "logistika":
        return f"logistika:{q}"
    return f"{schema_name}:{campaign_id}:{q}"


def is_branch_drained(g: TraceGraph, scan_id: str) -> bool:
    cur = scan_id
    visited = {cur}
    while g.inc[cur, "plan_child"]:
        parents = g.inc[cur, "plan_child"]
        if len(parents) != 1 or parents[0] in visited:
            return False
        cur = parents[0]
        visited.add(cur)
        p = g.props(cur)
        nt = p.get("Node Type")
        if nt == "Sort" or (nt == "Aggregate" and p.get("Strategy") in ("Hashed", "Plain")):
            return True
        if nt not in ("Append", "Result", "Subquery Scan", "Materialize", "Aggregate", "Group", "Hash", "Hash Join", "Merge Join"):
            return False
    return True


def resolve_block_size(ctx: dict[str, Any], role: str, region: str | None, host: str | None) -> tuple[float, str]:
    pg = ctx.get("postgres_settings_by_scope", {})
    tb = pg.get("target_backends", {})
    # 1. Try target_backends
    entries = []
    if role == "gac":
        g = tb.get("gac")
        if isinstance(g, dict):
            entries = [g]
    elif role == "coordinator":
        entries = [e for e in tb.get("regional", []) if not region or e.get("region") == region]
    elif role == "worker":
        entries = [
            e
            for e in tb.get("workers", [])
            if (not region or e.get("region") == region)
            and (not host or e.get("worker_host") == host or e.get("node_id") == host)
        ]
    for e in entries:
        bs = num_or_none(e.get("effective_settings", {}).get("block_size", {}).get("value"))
        if bs and bs > 0:
            return bs, "backend"
    # 2. Try node_snapshots
    snaps = pg.get("node_snapshots", {})
    cand_host = host
    if not cand_host:
        nodes = ctx.get("topology", {}).get("nodes", [])
        matches = [
            n.get("node_id")
            for n in nodes
            if n.get("node_role") == role and (role == "gac" or n.get("logical_region") == region)
        ]
        if len(matches) == 1:
            cand_host = matches[0]
    if cand_host and cand_host in snaps:
        bs = num_or_none(snaps[cand_host].get("block_size", {}).get("setting"))
        if bs and bs > 0:
            return bs, "node_snapshot"
    return 8192.0, "default_8192"


def extract_work_mem_summary(ctx: dict[str, Any]) -> tuple[str, str, str]:
    pg = ctx.get("postgres_settings_by_scope", {})
    tb = pg.get("target_backends", {})
    gac_wm = parse_pg_size_kb(tb.get("gac", {}).get("effective_settings", {}).get("work_mem"))
    reg_wms = sorted(
        {
            v
            for e in tb.get("regional", [])
            for v in [parse_pg_size_kb(e.get("effective_settings", {}).get("work_mem"))]
            if v is not None
        }
    )
    wrk_wms = sorted(
        {
            v
            for e in tb.get("workers", [])
            for v in [parse_pg_size_kb(e.get("effective_settings", {}).get("work_mem"))]
            if v is not None
        }
    )

    def fmt(vals: list[float]) -> str:
        if not vals:
            return ""
        if len(vals) == 1:
            return f"{vals[0]:g}"
        return ";".join(f"{v:g}" for v in vals)

    return (f"{gac_wm:g}" if gac_wm is not None else ""), fmt(reg_wms), fmt(wrk_wms)


def extract_exchange_by_region(doc: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Compute per-region repartition exchange matrix (D_rep, D_remote, L, N_D_eff) and broadcast regions."""
    graph = doc.get("intermediate_result_graph")
    if graph is None:
        return {}, set()
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in graph.get("nodes", []):
        groups[n["kind"]].append(n.get("attributes", {}))
    broadcast_regions = {
        a.get("region")
        for kind in ("broadcast_result", "broadcast_reader")
        for a in groups.get(kind, [])
        if a.get("region")
    }
    batches = groups["transfer_batch"]
    attempts = {a.get("result_id"): a for a in groups["transfer_attempt"] if a.get("result_id")}
    fragments = {
        f.get("produced_fragment_id"): f
        for f in groups["produced_fragment"]
        if f.get("produced_fragment_id")
    }
    if not batches and not attempts:
        return {}, broadcast_regions

    cells_by_region: dict[str, Counter[tuple[str, str]]] = defaultdict(Counter)
    status_by_region: dict[str, str] = {}
    for batch in batches:
        region = batch.get("region") or "unknown"
        ids = batch.get("result_ids", [])
        tbytes_w = batch.get("transfer_bytes", {})
        tbytes = num_or_none(tbytes_w.get("value")) if tbytes_w.get("availability") == "observed" else None
        if len(ids) != 1 or tbytes is None:
            status_by_region[region] = "missing_batch_granularity"
            continue
        rid = ids[0]
        att = attempts.get(rid, {})
        frag = fragments.get(att.get("produced_fragment_id"), {})
        src = frag.get("source_node_id")
        tgt = batch.get("target_node_id")
        if not src or not tgt:
            status_by_region[region] = "missing_locality_identity"
            continue
        cells_by_region[region][src, tgt] += tbytes

    out: dict[str, dict[str, Any]] = {}
    all_regions = set(cells_by_region) | set(status_by_region)
    for reg in all_regions:
        if reg in status_by_region:
            out[reg] = {
                "repartition_present": True,
                "exchange_status": status_by_region[reg],
                "D_rep_bytes": None,
                "D_remote_bytes": None,
                "L": None,
                "N_D_eff": None,
            }
            continue
        cells = cells_by_region[reg]
        dst_totals: Counter[str] = Counter()
        d_rep = 0.0
        d_remote = 0.0
        for (src, tgt), val in cells.items():
            d_rep += val
            dst_totals[tgt] += val
            if src != tgt:
                d_remote += val
        l_val = safe_ratio(d_remote, d_rep)
        denom_sq = sum((v / d_rep) ** 2 for v in dst_totals.values()) if d_rep > 0 else 0.0
        n_eff = (1.0 / denom_sq) if denom_sq > 0 else None
        out[reg] = {
            "repartition_present": True,
            "exchange_status": "observed" if d_rep > 0 else "zero_bytes",
            "D_rep_bytes": d_rep,
            "D_remote_bytes": d_remote,
            "L": l_val,
            "N_D_eff": n_eff,
        }
    return out, broadcast_regions


def build_source_manifest() -> list[dict[str, Any]]:
    """Collect all candidate trace entries from all 10 retained campaigns."""
    entries: list[dict[str, Any]] = []

    # Load helper lookup maps for corpus metadata
    corpus_meta_by_cap: dict[str, dict[str, Any]] = {}
    facts_ci_path = EVIDENCE_ROOT / "h1-feature-discovery-v2/facts/capture-index.json"
    if facts_ci_path.exists():
        raw_ci = json.loads(facts_ci_path.read_text(encoding="utf-8"))
        ci_items = raw_ci if isinstance(raw_ci, list) else raw_ci.get("captures", list(raw_ci.values()))
        for item in ci_items:
            if isinstance(item, dict) and isinstance(item.get("metadata"), dict):
                m = item["metadata"]
                if m.get("capture_id"):
                    corpus_meta_by_cap[m["capture_id"]] = m

    all_paths_meta_by_state: dict[str, dict[str, str]] = {}
    ap_csv = EVIDENCE_ROOT / "path-features-freeze-v2/all_paths.csv"
    if ap_csv.exists():
        for r in read_csv_rows(ap_csv):
            all_paths_meta_by_state.setdefault(r["state_id"], r)

    # 1. corpus (1000 traces, 500 states, 14 SQL questions)
    corpus_csv = THESIS_ART_ROOT / "navigation/main-corpus.csv"
    if corpus_csv.exists():
        environments = load_corpus_environment()
        for r in read_csv_rows(corpus_csv):
            sid = r["state_id"]
            cid = r["capture_id"]
            fm = corpus_meta_by_cap.get(cid, {})
            apm = all_paths_meta_by_state.get(sid, {})
            ctx_m = fm.get("context", {}) if isinstance(fm.get("context"), dict) else {}
            environment = environments[sid]
            family = apm.get("family") or fm.get("family") or ""
            q_id = apm.get("logical_question_id") or family
            variant = apm.get("physical_strategy_id") or ctx_m.get("query_variant_id") or ""
            rt_cfg = apm.get("runtime_config_id") or ctx_m.get("required_state") or ""
            entries.append(
                {
                    "campaign_id": "corpus",
                    "dataset_group": "main_corpus",
                    "schema_name": "events",
                    "state_id": sid,
                    "repetition_id": str(r["repetition"]),
                    "logical_question_id": q_id,
                    "sql_family": family,
                    "template_or_variant": f"{variant}|{rt_cfg}".strip("|"),
                    "declared_scale": environment["data_scale"],
                    "declared_wan_ms": environment["wan_delay_ms"],
                    "wan_delay_profile": environment["wan_delay_profile"],
                    "wan_full_profile": environment["wan_full_profile"],
                    "declared_fetch_size": int(environment["fetch_size"]),
                    "declared_topology": "r3w2",
                    "result_sha256_hint": fm.get("result_sha256", ""),
                    "source_kind": "gzip",
                    "source_path": str(ELDIN_ROOT / r["compact_copy"]),
                    "tar_member": "",
                    "expected_trace_sha256": r.get("trace_sha256", ""),
                }
            )

    # 2. h1_physical (h1-physical-transfer-v2 main measured: 108 traces, 36 states, 4 questions)
    h1p_csv = EVIDENCE_ROOT / "h1-physical-transfer-v2/TRACE_INDEX.csv"
    if h1p_csv.exists():
        for r in read_csv_rows(h1p_csv):
            if "main" in r["run"] and r["warmup"] == "False":
                entries.append(
                    {
                        "campaign_id": "h1_physical",
                        "dataset_group": "h1_transfer",
                        "schema_name": "events",
                        "state_id": r["state_id"],
                        "repetition_id": str(r["attempt"]),
                        "logical_question_id": r["question"],
                        "sql_family": r["question"],
                        "template_or_variant": r["arm"],
                        "declared_scale": r["volume"],
                        "declared_wan_ms": 0,
                        "declared_fetch_size": None,
                        "declared_topology": "r3w2",
                        "result_sha256_hint": r.get("result_sha256", ""),
                        "source_kind": "gzip" if r["trace"].endswith(".gz") else "json",
                        "source_path": str(EVIDENCE_ROOT / "h1-physical-transfer-v2" / r["trace"]),
                        "tar_member": "",
                        "expected_trace_sha256": r.get("trace_sha256", ""),
                    }
                )

    # 3. formula (formula-transfer-v1 measured: 108 traces, 36 states)
    form_csv = EVIDENCE_ROOT / "formula-transfer-v1/analysis/captures.csv"
    if form_csv.exists():
        for r in read_csv_rows(form_csv):
            if r["phase"] == "measured":
                entries.append(
                    {
                        "campaign_id": "formula",
                        "dataset_group": "h1_factorial",
                        "schema_name": "events",
                        "state_id": r["state_id"],
                        "repetition_id": str(r["repetition"]),
                        "logical_question_id": f"formula_{r['variant']}",
                        "sql_family": f"formula_{r['variant']}",
                        "template_or_variant": r["variant"],
                        "declared_scale": r["volume"],
                        "declared_wan_ms": int(r["delay_ms"]) if r.get("delay_ms") else 0,
                        "declared_fetch_size": int(r["fetch_size"]) if r.get("fetch_size") else None,
                        "declared_topology": "r3w2",
                        "result_sha256_hint": r.get("result_sha256", ""),
                        "source_kind": "gzip",
                        "source_path": str(
                            EVIDENCE_ROOT / "formula-transfer-v1" / r["source_ref"] / "trace/trace-document.json.gz"
                        ),
                        "tar_member": "",
                        "expected_trace_sha256": "",
                    }
                )

    # 4. h3_panel (h3-controlled-panel-v2 main measured: 105 traces, 21 states, 3 families)
    h3_csv = EVIDENCE_ROOT / "h3-controlled-panel-v2/TRACE_INDEX.csv"
    if h3_csv.exists():
        for r in read_csv_rows(h3_csv):
            if "main" in r["run"] and r["warmup"] == "False" and r.get("sentinel", "False") == "False":
                sid = r["state_id"]
                m = re.match(r"^(.+)-n([0-9]+)-eu([0-9]+)-delay([0-9]+)$", sid)
                fam = m.group(1) if m else sid.split("-")[0]
                vol = m.group(2) if m else parse_scale_from_text(sid)
                eu_sh = m.group(3) if m else ""
                dly = int(m.group(4)) if m else 0
                tpath = EVIDENCE_ROOT / "h3-controlled-panel-v2" / r["trace_path"]
                entries.append(
                    {
                        "campaign_id": "h3_panel",
                        "dataset_group": "h3_controlled",
                        "schema_name": "events",
                        "state_id": sid,
                        "repetition_id": str(r["attempt"]),
                        "logical_question_id": fam,
                        "sql_family": fam,
                        "template_or_variant": f"eu{eu_sh}",
                        "declared_scale": vol,
                        "declared_wan_ms": dly,
                        "declared_fetch_size": None,
                        "declared_topology": "r3w2",
                        "result_sha256_hint": r.get("result_sha256", ""),
                        "source_kind": "gzip" if str(tpath).endswith(".gz") else "json",
                        "source_path": str(tpath),
                        "tar_member": "",
                        "expected_trace_sha256": r.get("trace_sha256", ""),
                    }
                )

    # 5. mixture (reference-mixture-campaign-v1: 240 single-region Citus traces, 8 families)
    mix_csv = EVIDENCE_ROOT / "reference-mixture-campaign-v1/capture-index.csv"
    if mix_csv.exists():
        for r in read_csv_rows(mix_csv):
            tpath = EVIDENCE_ROOT / "reference-mixture-campaign-v1" / r["trace"]
            if not tpath.exists():
                continue
            req_path = EVIDENCE_ROOT / "reference-mixture-campaign-v1" / r["request"]
            dly = 0
            skew_tag = ""
            if req_path.exists():
                try:
                    req = json.loads(req_path.read_text(encoding="utf-8"))
                    dly = int(req.get("network_delay_ms", req.get("wan_delay_ms", 0)) or 0)
                    skew_tag = str(req.get("skew_level", req.get("skew", "")))
                except Exception:
                    pass
            entries.append(
                {
                    "campaign_id": "mixture",
                    "dataset_group": "single_region_mixture",
                    "schema_name": "events",
                    "state_id": r["state_id"],
                    "repetition_id": "1",
                    "logical_question_id": r["family"],
                    "sql_family": r["family"],
                    "template_or_variant": f"{r['phase']}|abc={r['intended_abc']}" + (f"|skew={skew_tag}" if skew_tag else ""),
                    "declared_scale": r.get("volume", ""),
                    "declared_wan_ms": dly,
                    "declared_fetch_size": None,
                    "declared_topology": "r1w2_single_region",
                    "result_sha256_hint": "",
                    "source_kind": "gzip" if str(tpath).endswith(".gz") else "json",
                    "source_path": str(tpath),
                    "tar_member": "",
                    "expected_trace_sha256": "",
                }
            )

    # 6. topology (topology-scaling-v1: 180 attempts, 167 complete across r3w2s32, r3w6s32, r4w2s32)
    topo_csv = EVIDENCE_ROOT / "topology-scaling-v1/topology-captures.csv"
    if topo_csv.exists():
        for r in read_csv_rows(topo_csv):
            tpath = EVIDENCE_ROOT / "topology-scaling-v1" / r["source_trace_ref"]
            if not tpath.exists():
                continue
            eid = r["execution_id"]
            fam = re.sub(r"^[0-9]+-", "", eid)
            entries.append(
                {
                    "campaign_id": "topology",
                    "dataset_group": "topology_scaling",
                    "schema_name": "events",
                    "state_id": f"{r['cell_id']}/{eid}",
                    "repetition_id": str(r["repetition"]),
                    "logical_question_id": fam,
                    "sql_family": fam,
                    "template_or_variant": r["cell_id"],
                    "declared_scale": parse_scale_from_text(r.get("run_id", "")),
                    "declared_wan_ms": parse_delay_from_text(r.get("run_id", "")) or 0,
                    "declared_fetch_size": parse_fetch_from_text(r.get("run_id", "")),
                    "declared_topology": r["cell_id"],
                    "result_sha256_hint": r.get("result_sha256", ""),
                    "source_kind": "gzip" if str(tpath).endswith(".gz") else "json",
                    "source_path": str(tpath),
                    "tar_member": "",
                    "expected_trace_sha256": r.get("trace_sha256", ""),
                }
            )

    # 7. regime_sig_blind (regime-signature-v1 Phase 2 blind run: 96 traces, 48 states x 2 reps)
    rs_sched = EVIDENCE_ROOT / "regime-signature-v1/phase2-plan/schedule.json"
    if rs_sched.exists():
        sched = json.loads(rs_sched.read_text(encoding="utf-8"))
        for item in sched:
            ord_s = f"{int(item['ordinal']):03d}"
            tpath = EVIDENCE_ROOT / f"regime-signature-v1/phase2-runs/captures/{ord_s}/trace/trace-document.json.gz"
            if not tpath.exists():
                continue
            entries.append(
                {
                    "campaign_id": "regime_sig_blind",
                    "dataset_group": "blind_phase2",
                    "schema_name": "events",
                    "state_id": str(item["label"]),
                    "repetition_id": str(item["repetition"]),
                    "logical_question_id": str(item["question"]),
                    "sql_family": str(item["question"]),
                    "template_or_variant": f"{item.get('arm', '')}|lvl={item.get('level', '')}",
                    "declared_scale": f"level_{item.get('level', '')}",
                    "declared_wan_ms": int(item.get("delay_ms", 0) or 0),
                    "declared_fetch_size": int(item["fetch_size"]) if item.get("fetch_size") else None,
                    "declared_topology": "r3w2",
                    "result_sha256_hint": "",
                    "source_kind": "gzip",
                    "source_path": str(tpath),
                    "tar_member": "",
                    "expected_trace_sha256": "",
                }
            )

    # 8. diff_loc (diff-localization-v1 live measured panel: 40 traces, worker-1 vs worker-2 swap)
    dl_caps_dir = EVIDENCE_ROOT / "diff-localization-v1/live-panel/measured/captures"
    if dl_caps_dir.exists():
        for cap_dir in sorted(dl_caps_dir.iterdir()):
            tpath = cap_dir / "trace/trace-document.json.gz"
            if not tpath.exists():
                continue
            m = re.match(r"^b([0-9]+)-(.+)-(S[0-9]+)$", cap_dir.name)
            blk = m.group(1) if m else "1"
            fam = m.group(2) if m else cap_dir.name
            arm = m.group(3) if m else ""
            entries.append(
                {
                    "campaign_id": "diff_loc",
                    "dataset_group": "worker_spill_localization",
                    "schema_name": "events",
                    "state_id": f"{fam}-{arm}",
                    "repetition_id": blk,
                    "logical_question_id": fam,
                    "sql_family": fam,
                    "template_or_variant": arm,
                    "declared_scale": "eu_single_region",
                    "declared_wan_ms": 0,
                    "declared_fetch_size": None,
                    "declared_topology": "r1w2_single_region",
                    "result_sha256_hint": "",
                    "source_kind": "gzip",
                    "source_path": str(tpath),
                    "tar_member": "",
                    "expected_trace_sha256": "",
                }
            )

    # 9. h1_macro (h1-macro-v1 confirmation attempts 03, 05, 06: 34 measured traces)
    for att_dir in (
        "confirmation-v1-attempt-03",
        "confirmation-v1-attempt-05",
        "confirmation-v1-attempt-06",
    ):
        hm_dir = EVIDENCE_ROOT / f"h1-macro-v1/{att_dir}/operations/captures"
        if not hm_dir.exists():
            continue
        for cap_dir in sorted(hm_dir.iterdir()):
            tpath = cap_dir / "trace/trace-document.json.gz"
            if not tpath.exists():
                continue
            name = cap_dir.name
            m = re.match(r"^(.+)-r([0-9]+)$", name)
            sid = m.group(1) if m else name
            rep = m.group(2) if m else "1"
            fam = sid.split("-")[0] + "_" + sid.split("-")[1] if "-" in sid else sid
            entries.append(
                {
                    "campaign_id": "h1_macro",
                    "dataset_group": "h1_micro_probes",
                    "schema_name": "events",
                    "state_id": sid,
                    "repetition_id": rep,
                    "logical_question_id": fam,
                    "sql_family": fam,
                    "template_or_variant": sid,
                    "declared_scale": parse_scale_from_text(sid),
                    "declared_wan_ms": 0,
                    "declared_fetch_size": parse_fetch_from_text(sid),
                    "declared_topology": "r3w2",
                    "result_sha256_hint": "",
                    "source_kind": "gzip",
                    "source_path": str(tpath),
                    "tar_member": "",
                    "expected_trace_sha256": "",
                }
            )

    # 10. logistika (independent logistics schema: 18 pilot @ 4096 + 36 main @ 125000 = 54 traces)
    log_csv = REPO_ROOT / "benchmarks/prenos-logistika-v1/rezultati-r2/snimci.csv"
    log_runs = REPO_ROOT / "local/logistika-prenos-r2/runs"
    if log_csv.exists() and log_runs.exists():
        for r in read_csv_rows(log_csv):
            phase = r["phase"]
            rep = r["rep"]
            state = r["state"]
            tar_p = log_runs / f"{phase}-{rep}-{state}/capture.tar.gz"
            if not tar_p.exists():
                continue
            q_id = state.split("_")[0]
            variant = state[len(q_id) + 1 :] if "_" in state else state
            entries.append(
                {
                    "campaign_id": "logistika",
                    "dataset_group": f"external_logistics_{phase}",
                    "schema_name": "logistika",
                    "state_id": f"{phase}:{state}",
                    "repetition_id": str(rep),
                    "logical_question_id": f"log_{q_id}",
                    "sql_family": f"log_{q_id}",
                    "template_or_variant": variant,
                    "declared_scale": "4096" if phase == "pilot" else "125000",
                    "declared_wan_ms": 0,
                    "declared_fetch_size": None,
                    "declared_topology": "r3w2",
                    "result_sha256_hint": r.get("answer_sha256", ""),
                    "source_kind": "tar",
                    "source_path": str(tar_p),
                    "tar_member": "./trace/trace-document.json",
                    "expected_trace_sha256": r.get("trace_sha256", ""),
                }
            )

    return entries


def extract_one_trace(entry: dict[str, Any]) -> dict[str, Any]:
    """Read one trace document and extract execution-level and regional-path-level facts."""
    src_path = Path(entry["source_path"])
    try:
        if entry["source_kind"] == "tar":
            with tarfile.open(src_path, "r:gz") as tar:
                raw = tar.extractfile(entry["tar_member"]).read()
        elif entry["source_kind"] == "gzip":
            raw = gzip.decompress(src_path.read_bytes())
        else:
            raw = src_path.read_bytes()
        trace_sha = sha256_bytes(raw)
        doc = json.loads(raw)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}", "entry": entry}

    ctx = doc.get("context_snapshot", {}).get("content", {})
    val = doc.get("validation", {})
    es = doc.get("execution_state", {})
    outcomes = es.get("outcomes", {}) if isinstance(es, dict) else {}
    graph_raw = doc.get("operator_execution_graph", {})
    g = TraceGraph(graph_raw)

    # Topology & settings from actual trace
    topo_nodes = ctx.get("topology", {}).get("nodes", [])
    regions_in_topo = sorted({n.get("logical_region") for n in topo_nodes if n.get("node_role") == "coordinator" and n.get("logical_region")})
    workers_by_region: dict[str, set[str]] = defaultdict(set)
    for n in topo_nodes:
        if n.get("node_role") == "worker" and n.get("logical_region") and n.get("node_id"):
            workers_by_region[n["logical_region"]].add(n["node_id"])
    # Fallback to node_identity if topology.nodes missing
    if not workers_by_region:
        for nid, info in ctx.get("node_identity", {}).items():
            if isinstance(info, dict) and info.get("node_role") == "worker" and info.get("logical_region"):
                workers_by_region[info["logical_region"]].add(nid)
        regions_in_topo = sorted(
            {
                info.get("logical_region")
                for info in ctx.get("node_identity", {}).values()
                if isinstance(info, dict) and info.get("node_role") == "coordinator" and info.get("logical_region")
            }
        )

    w_counts = sorted({len(v) for v in workers_by_region.values()})
    workers_per_region = w_counts[0] if len(w_counts) == 1 else (max(w_counts) if w_counts else 0)
    region_count = len(regions_in_topo)
    gac_wm, reg_wm, wrk_wm = extract_work_mem_summary(ctx)

    # Fetch size from fdw_options if not declared
    fdw_fetch_sizes = sorted(
        {
            int(s.get("options", {}).get("fetch_size"))
            for s in ctx.get("fdw_options", {}).get("servers", [])
            if str(s.get("options", {}).get("fetch_size", "")).isdigit()
        }
    )
    fetch_size = entry.get("declared_fetch_size") or (fdw_fetch_sizes[0] if len(fdw_fetch_sizes) == 1 else None)

    # Categorize graph nodes
    by_kind: dict[str, list[str]] = defaultdict(list)
    for nid, node in g.nodes.items():
        by_kind[node.get("kind", "")].append(nid)

    # GAC envelope metrics
    gac_duration_ms = num_or_none(outcomes.get("duration_ms"))
    gac_roots = [n for n in by_kind["gac_operator"] if g.attrs(n).get("plan_path") == []]
    gac_bs, gac_bs_src = resolve_block_size(ctx, "gac", None, None)
    gac_temp_bytes: float | None = None
    gac_input_rows: float | None = None
    gac_output_rows: float | None = None
    gac_spill_present = False
    gac_agg_present = False
    gac_window_present = False
    if len(gac_roots) == 1:
        gr = gac_roots[0]
        grp = g.props(gr)
        gtw = num_or_none(grp.get("Temp Written Blocks"))
        gac_temp_bytes = (gtw * gac_bs) if gtw is not None else None
        gac_output_rows = op_emissions(grp)
        gac_children = g.out[gr, "plan_child"]
        if len(gac_children) == 1:
            gac_input_rows = op_emissions(g.props(gac_children[0]))
        for gn in g.tree(gr):
            gp = g.props(gn)
            if not op_executed(gp):
                continue
            if op_has_spill(gp):
                gac_spill_present = True
            if gp.get("Node Type") in ("Aggregate", "Group"):
                gac_agg_present = True
            if gp.get("Node Type") == "WindowAgg":
                gac_window_present = True

    # Exchange per region + broadcast regions + true repartition stages from distributed_stage_view
    exchange_map, broadcast_regions = extract_exchange_by_region(doc)
    repart_stage_regions = {
        s.get("region")
        for s in doc.get("distributed_stage_view", {}).get("stages", [])
        if s.get("region") and "repartition" in str(s.get("kind", "")).lower()
    }

    # Conservative path ownership propagation (identical principle to regional-paths-v1/paths.py)
    dispatches = sorted(by_kind["fdw_dispatch"])
    path_rows: list[dict[str, Any]] = []
    all_fdw_bytes: list[float | None] = []
    all_fdw_rows: list[float | None] = []

    # Determine whether this trace is global (FDW-dispatched) or direct single-region Citus
    if dispatches:
        owners: dict[str, set[str]] = defaultdict(set)
        tainted: set[str] = set()
        queue: deque[str] = deque()
        regional_links: dict[str, list[str]] = {}
        for d in dispatches:
            owners[d].add(d)
            queue.append(d)
            links = g.out[d, "dispatches_to"]
            regional_links[d] = links
            if len(links) != 1:
                tainted.update(links)
        while queue:
            cur = queue.popleft()
            for rel in OWNERSHIP_EDGES | UNCERTAIN_EDGES:
                for tgt in g.out[cur, rel]:
                    old = (len(owners[tgt]), tgt in tainted)
                    owners[tgt].update(owners[cur])
                    if cur in tainted or rel in UNCERTAIN_EDGES or rel == "group_scoped_worker_execution":
                        tainted.add(tgt)
                    if old != (len(owners[tgt]), tgt in tainted):
                        queue.append(tgt)

        buckets: dict[str, list[str]] = {d: [] for d in dispatches}
        shared_nodes: set[str] = set()
        for nid in g.nodes:
            if g.nodes[nid].get("kind") in {"trace", "gac_operator", "fdw_network_observation"}:
                continue
            cands = owners[nid]
            if len(cands) == 1 and nid not in tainted:
                buckets[next(iter(cands))].append(nid)
            elif cands:
                shared_nodes.add(nid)

        # Count branches per region in this execution
        reg_branch_counts: Counter[str] = Counter()
        branch_regions: dict[str, str] = {}
        for d in dispatches:
            da = g.attrs(d)
            reg_ids = regional_links[d]
            reg_name = da.get("region") or (g.attrs(reg_ids[0]).get("region") if len(reg_ids) == 1 else "") or "unknown"
            branch_regions[d] = reg_name
            reg_branch_counts[reg_name] += 1

        for d in dispatches:
            da = g.attrs(d)
            reg_name = branch_regions[d]
            reg_ids = regional_links[d]
            exc_ids = buckets[d]
            related_shared = [nid for nid in shared_nodes if d in owners[nid]]
            rel_worker_problem = any(g.nodes[nid].get("kind") == "worker_execution" for nid in related_shared)
            reg_exec_id = reg_ids[0] if len(reg_ids) == 1 and reg_ids[0] in exc_ids else ""
            attr_status = (
                "proven"
                if (reg_exec_id and not rel_worker_problem)
                else ("ambiguous" if reg_ids else "missing")
            )

            # FDW branch measurements
            f_scans = g.inc[d, "fdw_dispatch"]
            scan_id = f_scans[0] if len(f_scans) == 1 else None
            scan_props = g.props(scan_id) if scan_id else {}
            net_ids = da.get("network_observation_ids", [])
            net_attrs = g.attrs(net_ids[0]) if len(net_ids) == 1 and net_ids[0] in g.nodes else {}
            b_wrap = net_attrs.get("bytes_received", {}) if net_attrs else da.get("region_to_gac_payload_bytes", {})
            b_val = num_or_none(b_wrap.get("value")) if b_wrap.get("availability") == "observed" else None
            net_cov_ok = (
                net_attrs.get("coverage", {}).get("status") == "complete"
                and net_attrs.get("coverage", {}).get("sample_error_count", 0) == 0
                and net_attrs.get("rescan_count", 0) == 0
                and net_attrs.get("async_handoff_count", 0) == 0
            ) if net_attrs else False
            if not net_cov_ok:
                # Keep observed bytes only when semantics & coverage valid
                if b_wrap.get("byte_semantics") != FDW_SEMANTICS:
                    b_val = None

            e_rows = op_emissions(scan_props) if scan_id else None
            loops = num_or_none(scan_props.get("Actual Loops")) if scan_id else None
            rf_rows: float | None = None
            if scan_id and loops == 1:
                if scan_props.get("Filter"):
                    rem = num_or_none(scan_props.get("Rows Removed by Filter"))
                    rf_rows = rem * loops if rem is not None else None
                else:
                    rf_rows = 0.0
            c_rows = (e_rows + rf_rows) if (e_rows is not None and rf_rows is not None) else None
            drained = bool(scan_id and is_branch_drained(g, scan_id))
            k_fetch = num_or_none(net_attrs.get("fetch_batch_count")) if net_attrs else None
            s_fetch = num_or_none(net_attrs.get("fetch_size")) if net_attrs else (float(fetch_size) if fetch_size else None)
            fdw_elapsed_ms = num_or_none(scan_props.get("Actual Total Time")) if (scan_id and loops == 1) else None

            all_fdw_bytes.append(b_val)
            all_fdw_rows.append(e_rows)

            prow = _build_path_row(
                entry=entry,
                trace_sha=trace_sha,
                g=g,
                ctx=ctx,
                path_kind="fdw_regional_path",
                path_id=d,
                fdw_branch_id=str(da.get("fdw_branch_id", "")),
                reg_exec_id=reg_exec_id,
                region=reg_name,
                branches_in_same_region=reg_branch_counts[reg_name],
                attr_status=attr_status,
                exclusive_node_ids=exc_ids,
                expected_workers=workers_by_region.get(reg_name, set()),
                exchange_info=exchange_map.get(reg_name),
                repart_stage_in_region=(reg_name in repart_stage_regions),
                broadcast_in_region=(reg_name in broadcast_regions),
                gac_spill_present=gac_spill_present,
                gac_agg_present=gac_agg_present,
                fdw_metrics={
                    "B": b_val,
                    "E": e_rows,
                    "R_f": rf_rows,
                    "C": c_rows,
                    "C_drained": drained,
                    "K_fetch": k_fetch,
                    "S_fetch": s_fetch,
                    "fdw_elapsed_ms": fdw_elapsed_ms,
                },
                topology_id=entry["declared_topology"],
                region_count=region_count,
                workers_per_region=workers_per_region,
            )
            path_rows.append(prow)
    else:
        # Direct single-region Citus traces (e.g., mixture, diff_loc) — each regional_execution is a path
        reg_execs = sorted(by_kind["regional_execution"])
        reg_counts: Counter[str] = Counter(g.attrs(re_id).get("region") or "unknown" for re_id in reg_execs)
        for re_id in reg_execs:
            reg_name = g.attrs(re_id).get("region") or "unknown"
            # Collect all descendants of this regional execution
            exc_ids: list[str] = []
            visited = {re_id}
            q = deque([re_id])
            while q:
                cur = q.popleft()
                exc_ids.append(cur)
                for rel in OWNERSHIP_EDGES:
                    for tgt in g.out[cur, rel]:
                        if tgt not in visited:
                            visited.add(tgt)
                            q.append(tgt)
            prow = _build_path_row(
                entry=entry,
                trace_sha=trace_sha,
                g=g,
                ctx=ctx,
                path_kind="direct_regional_statement",
                path_id=re_id,
                fdw_branch_id="",
                reg_exec_id=re_id,
                region=reg_name,
                branches_in_same_region=reg_counts[reg_name],
                attr_status="proven",
                exclusive_node_ids=exc_ids,
                expected_workers=workers_by_region.get(reg_name, set()),
                exchange_info=exchange_map.get(reg_name),
                repart_stage_in_region=(reg_name in repart_stage_regions),
                broadcast_in_region=(reg_name in broadcast_regions),
                gac_spill_present=False,
                gac_agg_present=False,
                fdw_metrics=None,
                topology_id=entry["declared_topology"],
                region_count=region_count,
                workers_per_region=workers_per_region,
            )
            path_rows.append(prow)

    # Extract actual result_sha256 if stored in outcomes
    res_sha = outcomes.get("result_sha256") or entry.get("result_sha256_hint") or ""
    all_paths_proven = bool(path_rows) and all(p["path_attribution_status"] == "proven" for p in path_rows)

    exec_row = {
        "execution_id": f"{entry['campaign_id']}:{entry['state_id']}:r{entry['repetition_id']}",
        "trace_sha256": trace_sha,
        "campaign_id": entry["campaign_id"],
        "dataset_group": entry["dataset_group"],
        "schema_name": entry["schema_name"],
        "state_id": entry["state_id"],
        "repetition_id": entry["repetition_id"],
        "logical_question_id": entry["logical_question_id"],
        "sql_family": entry["sql_family"],
        "semantic_sql_family": resolve_semantic_sql_family(
            entry["campaign_id"], entry["schema_name"], entry["logical_question_id"]
        ),
        "template_or_variant": entry["template_or_variant"],
        "data_scale": entry["declared_scale"],
        "wan_delay_ms": entry["declared_wan_ms"] if entry["declared_wan_ms"] is not None else "",
        "fetch_size": fetch_size if fetch_size is not None else "",
        "wan_delay_profile": entry.get("wan_delay_profile", ""),
        "wan_full_profile": entry.get("wan_full_profile", ""),
        "gac_work_mem_kb": gac_wm,
        "regional_work_mem_kb": reg_wm,
        "worker_work_mem_kb": wrk_wm,
        "topology_id": entry["declared_topology"],
        "region_count": region_count,
        "workers_per_region": workers_per_region,
        "collector_schema_version": doc.get("schema_version", ""),
        "trace_valid": bool(val.get("valid", False)),
        "trace_complete": bool(val.get("complete", False)),
        "attribution_complete": all_paths_proven,
        "path_count": len(path_rows),
        "max_branches_per_region": max((p["branches_in_same_region"] for p in path_rows), default=0),
        "gac_duration_ms": gac_duration_ms,
        "gac_temp_bytes": gac_temp_bytes,
        "gac_input_rows": gac_input_rows,
        "gac_output_rows": gac_output_rows,
        "fdw_total_bytes": safe_sum(all_fdw_bytes) if dispatches else None,
        "fdw_total_rows": safe_sum(all_fdw_rows) if dispatches else None,
        "gac_spill_present": gac_spill_present,
        "gac_agg_present": gac_agg_present,
        "gac_window_present": gac_window_present,
        "gac_block_size_source": gac_bs_src,
        "result_sha256": res_sha,
        "source_relpath": os.path.relpath(entry["source_path"], str(ELDIN_ROOT.parent)),
    }
    return {"exec": exec_row, "paths": path_rows}


def _build_path_row(
    *,
    entry: dict[str, Any],
    trace_sha: str,
    g: TraceGraph,
    ctx: dict[str, Any],
    path_kind: str,
    path_id: str,
    fdw_branch_id: str,
    reg_exec_id: str,
    region: str,
    branches_in_same_region: int,
    attr_status: str,
    exclusive_node_ids: list[str],
    expected_workers: set[str],
    exchange_info: dict[str, Any] | None,
    repart_stage_in_region: bool,
    broadcast_in_region: bool,
    gac_spill_present: bool,
    gac_agg_present: bool,
    fdw_metrics: dict[str, Any] | None,
    topology_id: str,
    region_count: int,
    workers_per_region: int,
) -> dict[str, Any]:
    missing_fields: list[str] = []
    not_applicable_fields: list[str] = []
    undefined_fields: list[str] = []

    # Regional coordinator plan
    reg_root_id = ""
    reg_bs, reg_bs_src = resolve_block_size(ctx, "coordinator", region, None)
    r_g: float | None = None
    t_c_outer_bytes: float | None = None
    t_c_internal_bytes: float | None = None
    t_c_bytes: float | None = None
    reg_spill_present = False
    reg_agg_present = False
    reg_window_present = False
    reg_elapsed_ms: float | None = None
    planned_tasks: int | None = None
    multiphase = False
    local_coord_tasks = 0
    matched_worker_execs: list[str] = []
    task_closure_ok = False
    task_output_rows: list[float | None] = []
    task_base_rows: list[float | None] = []
    internal_roots: list[str] = []
    stage_repart_cue = False
    stage_broadcast_cue = False
    stage_local_mat_cue = False

    if reg_exec_id:
        internal_roots = g.out[reg_exec_id, "citus_internal_stage_plan"]
        for ir in internal_roots:
            ia = g.attrs(ir)
            role = str(ia.get("citus_stage_role") or "")
            dest = str(ia.get("result_destination") or "")
            if role == "repartition_materialization":
                stage_repart_cue = True
            if dest.startswith("Send to"):
                stage_broadcast_cue = True
            if dest == "Write locally":
                stage_local_mat_cue = True

    read_interm_cue = any(
        "read_intermediate_results" in str(g.props(nid).get("Function Call", ""))
        for nid in exclusive_node_ids
    )
    broadcast_present = bool(broadcast_in_region or stage_broadcast_cue)
    if exchange_info is not None:
        repart_present = True
        exch_status = exchange_info["exchange_status"]
        d_rep = exchange_info["D_rep_bytes"]
        d_remote = exchange_info["D_remote_bytes"]
        l_val = exchange_info["L"]
        n_eff = exchange_info["N_D_eff"]
    elif repart_stage_in_region or stage_repart_cue:
        repart_present = True
        exch_status = "missing_intermediate_graph"
        d_rep = d_remote = l_val = n_eff = None
    else:
        repart_present = False
        exch_status = "not_applicable"
        d_rep = 0.0  # Physically confirmed 0 repartition bytes when repartition is absent
        d_remote = None
        l_val = None
        n_eff = None

    intermediate_exchange_present = bool(repart_present or broadcast_present or read_interm_cue)
    exchange_type_unknown = bool(
        intermediate_exchange_present and not (repart_present or broadcast_present or stage_local_mat_cue)
    )

    if reg_exec_id:
        ra = g.attrs(reg_exec_id)
        reg_elapsed_ms = num_or_none(ra.get("duration_ms"))
        planned_tasks = int(ra["planned_task_count"]) if is_nonneg_num(ra.get("planned_task_count")) else None
        multiphase = repart_present or (len(internal_roots) >= 2)
        r_roots = g.out[reg_exec_id, "regional_plan"]
        if len(r_roots) == 1:
            reg_root_id = r_roots[0]
            rrp = g.props(reg_root_id)
            r_g = op_emissions(rrp)
            r_tree = g.tree(reg_root_id)
            outer_bl = num_or_none(rrp.get("Temp Written Blocks"))
            t_c_outer_bytes = (outer_bl * reg_bs) if outer_bl is not None else None
            int_bls = [num_or_none(g.props(ir).get("Temp Written Blocks")) for ir in internal_roots]
            int_bl_sum = safe_sum(int_bls) if int_bls else 0.0
            t_c_internal_bytes = (int_bl_sum * reg_bs) if int_bl_sum is not None else None
            if t_c_outer_bytes is not None and t_c_internal_bytes is not None:
                t_c_bytes = t_c_outer_bytes + t_c_internal_bytes
            all_reg_nodes = list(r_tree)
            for ir in internal_roots:
                all_reg_nodes.extend(g.tree(ir))
            for rn in dict.fromkeys(all_reg_nodes):
                rp = g.props(rn)
                if not op_executed(rp):
                    continue
                if op_has_spill(rp):
                    reg_spill_present = True
                if rp.get("Node Type") in ("Aggregate", "Group"):
                    reg_agg_present = True
                if rp.get("Node Type") == "WindowAgg":
                    reg_window_present = True
            # Collect citus tasks attached to regional plan (or single-stage internal subplan)
            tasks = [t for rn in dict.fromkeys(all_reg_nodes) for t in g.out[rn, "citus_task"]]
            unique_tasks = list(dict.fromkeys(tasks))
            worker_tasks = []
            for t in unique_tasks:
                site = g.attrs(t).get("execution_site")
                if site in ("coordinator", "local", "regional_coordinator"):
                    local_coord_tasks += 1
                else:
                    worker_tasks.append(t)
                    we = g.out[t, "actual_worker_execution"]
                    if len(we) == 1:
                        matched_worker_execs.append(we[0])
            direct_single_stage = (
                local_coord_tasks == 0
                and len(internal_roots) == 0
                and bool(worker_tasks)
                and (planned_tasks is None or len(unique_tasks) == planned_tasks)
            )
            wrapped_single_stage = (
                local_coord_tasks == 1
                and len(internal_roots) == 1
                and planned_tasks == 1
                and bool(worker_tasks)
            )
            if (
                not multiphase
                and (direct_single_stage or wrapped_single_stage)
                and len(matched_worker_execs) == len(worker_tasks)
                and len(matched_worker_execs) == len(set(matched_worker_execs))
            ):
                task_closure_ok = True

    # Inspect all worker executions exclusively attributed to this path
    exc_worker_execs = [nid for nid in exclusive_node_ids if g.nodes[nid].get("kind") == "worker_execution"]
    # If multiphase or closure failed, still inspect exc_worker_execs for base scans & spill annotations
    worker_execs_to_scan = matched_worker_execs if task_closure_ok else exc_worker_execs

    w_by_host: Counter[str] = Counter()
    tw_by_host: Counter[str] = Counter()
    worker_join_present = False
    worker_agg_present = False
    worker_window_present = False
    worker_spill_present = False
    worker_scan_totals: list[float | None] = []
    worker_temp_totals: list[float | None] = []
    block_sources = {reg_bs_src}

    for we in worker_execs_to_scan:
        wa = g.attrs(we)
        host = wa.get("worker_host") or wa.get("worker_endpoint") or "unknown"
        w_bs, w_bs_src = resolve_block_size(ctx, "worker", region, wa.get("worker_host"))
        block_sources.add(w_bs_src)
        w_roots = g.out[we, "actual_worker_plan"]
        if len(w_roots) != 1:
            worker_scan_totals.append(None)
            worker_temp_totals.append(None)
            task_output_rows.append(None)
            task_base_rows.append(None)
            continue
        wr = w_roots[0]
        wrp = g.props(wr)
        task_output_rows.append(op_emissions(wrp))
        tw_bl = num_or_none(wrp.get("Temp Written Blocks"))
        tw_b = (tw_bl * w_bs) if tw_bl is not None else None
        worker_temp_totals.append(tw_b)
        if tw_b is not None:
            tw_by_host[host] += tw_b

        scan_rows: list[float | None] = []
        for wn in g.tree(wr):
            wp = g.props(wn)
            if not op_executed(wp):
                continue
            nt = wp.get("Node Type")
            if nt in BASE_SCANS and wp.get("Relation Name"):
                scan_rows.append(op_emissions(wp))
            if nt in JOIN_NODES:
                worker_join_present = True
            if nt in ("Aggregate", "Group"):
                worker_agg_present = True
            if nt == "WindowAgg":
                worker_window_present = True
            if op_has_spill(wp):
                worker_spill_present = True
        w_task_rows = safe_sum(scan_rows) if scan_rows else 0.0
        worker_scan_totals.append(w_task_rows)
        task_base_rows.append(w_task_rows)
        if w_task_rows is not None:
            w_by_host[host] += w_task_rows

    w_total = safe_sum(worker_scan_totals) if worker_scan_totals else None
    tw_total = safe_sum(worker_temp_totals) if worker_temp_totals else None
    i_c = safe_sum(task_output_rows) if (task_closure_ok and task_output_rows) else None

    # Worker distribution & per-worker maxima (plus topologically compatible absolute spread for H1a-1)
    observed_workers = {h for h in w_by_host if h != "unknown"}
    all_expected_present = bool(expected_workers) and observed_workers.issubset(expected_workers)
    n_expected = len(expected_workers) if expected_workers else len(observed_workers)
    isf_w: float | None = None
    w_max_worker_rows: float | None = None
    w_spread_abs: float | None = None
    w_isf_denom_abs: float | None = None
    max_worker_host = ""
    if w_total is not None and n_expected >= 2 and all_expected_present:
        full_counts = {h: w_by_host.get(h, 0.0) for h in expected_workers}
        avg_w = sum(full_counts.values()) / n_expected
        max_worker_host = max(full_counts, key=lambda h: (full_counts[h], h))
        w_max_worker_rows = full_counts[max_worker_host]
        w_spread_abs = w_max_worker_rows - avg_w
        w_isf_denom_abs = (n_expected - 1) * avg_w
        if w_total > 0 and w_isf_denom_abs > 0:
            isf_w = w_spread_abs / w_isf_denom_abs
    elif w_by_host:
        max_worker_host = max(w_by_host, key=lambda h: (w_by_host[h], h))
        w_max_worker_rows = w_by_host[max_worker_host]

    # Task uniformity U_T (Jain's fairness index across task base scan sizes)
    u_t: float | None = None
    if task_closure_ok and task_base_rows and None not in task_base_rows:
        vals = [v for v in task_base_rows if v is not None]
        s1 = sum(vals)
        s2 = sum(v * v for v in vals)
        if s1 > 0 and s2 > 0:
            u_t = (s1 * s1) / (len(vals) * s2)

    # Max worker temp bytes, safe global-normalized peak (Tw_max / W), and diagnostic per-host ratio
    tw_max_bytes: float | None = None
    tw_max_over_w: float | None = None
    tw_max_ratio: float | None = None
    host_zero_w_spill = False
    max_spill_host = ""
    if tw_by_host:
        max_spill_host = max(tw_by_host, key=lambda h: (tw_by_host[h], h))
        tw_max_bytes = tw_by_host[max_spill_host]
        tw_max_over_w = safe_ratio(tw_max_bytes, w_total)
        if any(tw_by_host[h] > 0 and w_by_host.get(h, 0.0) <= 0 for h in tw_by_host):
            host_zero_w_spill = True
            tw_max_ratio = None  # Explicitly undefined_zero_denominator — NEVER silently drop hot host!
        else:
            ratios = [
                tw_by_host[h] / w_by_host[h]
                for h in tw_by_host
                if w_by_host.get(h, 0.0) > 0
            ]
            tw_max_ratio = max(ratios) if ratios else (0.0 if tw_max_bytes == 0 else None)

    # FDW derived indicators
    if fdw_metrics is not None:
        b_val = fdw_metrics["B"]
        e_rows = fdw_metrics["E"]
        rf_rows = fdw_metrics["R_f"]
        c_rows = fdw_metrics["C"]
        c_drained = fdw_metrics["C_drained"]
        k_fetch = fdw_metrics["K_fetch"]
        s_fetch = fdw_metrics["S_fetch"]
        k_times_s = (k_fetch * s_fetch) if (k_fetch is not None and s_fetch is not None) else None
        fdw_elapsed_ms = fdw_metrics["fdw_elapsed_ms"]
        b_over_c = safe_ratio(b_val, c_rows) if c_drained else None
        b_over_w = safe_ratio(b_val, w_total)
        fdw_visit_cap = (
            safe_ratio(c_rows, k_times_s)
            if (c_rows is not None and k_times_s is not None and k_times_s > 0)
            else None
        )
        fdw_local_rej = safe_ratio(rf_rows, c_rows)
        fdw_status = "observed" if (b_val is not None and c_rows is not None) else "partial_or_missing"
    else:
        b_val = e_rows = rf_rows = c_rows = k_fetch = s_fetch = k_times_s = fdw_elapsed_ms = None
        c_drained = False
        b_over_c = b_over_w = fdw_visit_cap = fdw_local_rej = None
        fdw_status = "not_applicable"

    # Derived ratios
    drf = safe_ratio(w_total, r_g)
    tw_over_w = safe_ratio(tw_total, w_total)
    tc_over_w = safe_ratio(t_c_bytes, w_total)
    tc_over_ic = safe_ratio(t_c_bytes, i_c)
    tr_over_rg = safe_ratio(t_c_bytes, r_g)
    d_rep_over_w = safe_ratio(d_rep, w_total)

    # Aggregation properties: strict 2x2 (regional_agg x gac_agg) + separate WindowAgg + 3-way agg_locus
    regional_agg_present = reg_agg_present or worker_agg_present
    window_present = reg_window_present or worker_window_present
    if regional_agg_present and gac_agg_present:
        agg_loc = "regional_and_gac"
        agg_locus = "regional"
    elif regional_agg_present:
        agg_loc = "regional_only"
        agg_locus = "regional"
    elif gac_agg_present:
        agg_loc = "gac_only"
        agg_locus = "gac_only"
    else:
        agg_loc = "none"
        agg_locus = "none"

    # Skew descriptive bin (purely factual for coverage matrix)
    if isf_w is None:
        skew_bin = "undefined_zero_W" if w_total == 0 else "missing"
    elif isf_w < 0.10:
        skew_bin = "low"
    elif isf_w < 0.35:
        skew_bin = "moderate"
    else:
        skew_bin = "high"

    # Strict 4-way availability classification: observed / not_applicable / undefined_zero_denominator / missing
    if w_total is None:
        missing_fields.append("W")
    elif w_total == 0:
        undefined_fields.extend(["Tw_over_W", "Tw_max_over_W", "Tc_over_W", "D_rep_over_W", "ISF_W"])
        if fdw_metrics is not None:
            undefined_fields.append("B_over_W")
    if r_g is None:
        missing_fields.append("R_g")
    elif r_g == 0:
        undefined_fields.extend(["DRF", "Tr_over_Rg"])
    if t_c_bytes is None:
        missing_fields.append("T_c")
    if tw_total is None:
        missing_fields.append("T_w")
    if host_zero_w_spill:
        undefined_fields.append("Tw_max_ratio")
    if isf_w is None and w_total not in (None, 0):
        missing_fields.append("ISF_W")
    # Single-stage coordinator boundary (I_c, Tc_over_Ic, U_T)
    if multiphase:
        not_applicable_fields.extend(["I_c", "Tc_over_Ic", "U_T"])
    else:
        if i_c is None:
            missing_fields.append("I_c")
        elif i_c == 0:
            undefined_fields.append("Tc_over_Ic")
        if u_t is None:
            if w_total == 0:
                undefined_fields.append("U_T")
            else:
                missing_fields.append("U_T")
    # FDW boundary
    if fdw_metrics is None:
        not_applicable_fields.extend(["B", "C", "B_over_C", "B_over_W", "fdw_visit_cap", "fdw_local_rej"])
    else:
        if b_val is None:
            missing_fields.append("B")
        if c_rows is None:
            missing_fields.append("C")
        elif c_rows == 0:
            undefined_fields.extend(["fdw_local_rej", "B_over_C"])
        elif not c_drained:
            not_applicable_fields.append("B_over_C")
    # Repartition exchange
    if not repart_present:
        not_applicable_fields.extend(["L", "N_D_eff"])
    elif l_val is None:
        missing_fields.extend(["D_rep", "L", "N_D_eff"])

    # Joint completeness status for P_core 8D (DRF, Tw/W, Tw_max/W, Tc/W, ISF_W, fdw_visit_cap, fdw_local_rej, D_rep/W) and 9D (+B/W)
    p8_vals = [drf, tw_over_w, tw_max_over_w, tc_over_w, isf_w, fdw_visit_cap, fdw_local_rej, d_rep_over_w]
    p9_vals = p8_vals + [b_over_w]
    if all(v is not None for v in p8_vals):
        p_core_8d_status = "observed"
    elif (w_total == 0 or r_g == 0 or c_rows == 0) and not any(f in missing_fields for f in ("W", "R_g", "T_c", "T_w", "B", "C", "D_rep")):
        p_core_8d_status = "undefined_zero_denominator"
    else:
        p_core_8d_status = "missing"
    if all(v is not None for v in p9_vals):
        p_core_9d_status = "observed"
    elif p_core_8d_status == "undefined_zero_denominator" and b_val is not None:
        p_core_9d_status = "undefined_zero_denominator"
    else:
        p_core_9d_status = "missing"

    # Regional path regime signature (explicitly excludes GAC spill, which lives in g(e)!)
    regime_sig = (
        f"ragg={int(regional_agg_present)}|gagg={int(gac_agg_present)}|win={int(window_present)}"
        f"|rep={int(repart_present)}|bcast={int(broadcast_present)}|wj={int(worker_join_present)}"
        f"|wsp={int(worker_spill_present)}|rsp={int(reg_spill_present)}|skew={skew_bin}"
    )

    return {
        "execution_id": f"{entry['campaign_id']}:{entry['state_id']}:r{entry['repetition_id']}",
        "trace_sha256": trace_sha,
        "campaign_id": entry["campaign_id"],
        "schema_name": entry["schema_name"],
        "state_id": entry["state_id"],
        "repetition_id": entry["repetition_id"],
        "logical_question_id": entry["logical_question_id"],
        "sql_family": entry["sql_family"],
        "semantic_sql_family": resolve_semantic_sql_family(
            entry["campaign_id"], entry["schema_name"], entry["logical_question_id"]
        ),
        "topology_id": topology_id,
        "region_count": region_count,
        "workers_per_region": workers_per_region,
        "path_kind": path_kind,
        "path_id": path_id,
        "fdw_branch_id": fdw_branch_id,
        "regional_statement_id": reg_exec_id,
        "region": region,
        "branches_in_same_region": branches_in_same_region,
        "path_attribution_status": attr_status,
        "task_closure_ok": task_closure_ok,
        "multiphase_pipeline": multiphase,
        "internal_stage_count": len(internal_roots),
        "local_coord_tasks": local_coord_tasks,
        "planned_task_count": planned_tasks if planned_tasks is not None else "",
        "matched_worker_executions": len(worker_execs_to_scan),
        "workers_expected": n_expected,
        "workers_observed": len(observed_workers),
        "fdw_status": fdw_status,
        "exchange_status": exch_status,
        "p_core_8d_status": p_core_8d_status,
        "p_core_9d_status": p_core_9d_status,
        "block_size_sources": ";".join(sorted(block_sources)),
        # Raw physical operands (incl. H1a-1 matched absolute operands & T_c decomposition)
        "B": b_val,
        "E": e_rows,
        "R_f": rf_rows,
        "C": c_rows,
        "C_drained": c_drained if fdw_metrics is not None else "",
        "K_fetch": k_fetch,
        "S_fetch": s_fetch,
        "K_times_S": k_times_s,
        "W": w_total,
        "W_max_worker_rows": w_max_worker_rows,
        "W_spread_abs": w_spread_abs,
        "W_isf_denom_abs": w_isf_denom_abs,
        "R_g": r_g,
        "I_c": i_c,
        "T_c_outer_bytes": t_c_outer_bytes,
        "T_c_internal_bytes": t_c_internal_bytes,
        "T_c_bytes": t_c_bytes,
        "T_w_bytes": tw_total,
        "T_w_max_worker_bytes": tw_max_bytes,
        "D_rep_bytes": d_rep,
        "D_remote_bytes": d_remote,
        "fdw_elapsed_ms": fdw_elapsed_ms,
        "reg_elapsed_ms": reg_elapsed_ms,
        # Derived candidate indicators
        "DRF": drf,
        "Tw_over_W": tw_over_w,
        "Tw_max_over_W": tw_max_over_w,
        "Tw_max_ratio": tw_max_ratio,
        "Tc_over_W": tc_over_w,
        "Tc_over_Ic": tc_over_ic,
        "Tr_over_Rg": tr_over_rg,
        "D_rep_over_W": d_rep_over_w,
        "B_over_W": b_over_w,
        "B_over_C": b_over_c,
        "fdw_visit_cap": fdw_visit_cap,
        "fdw_local_rej": fdw_local_rej,
        "ISF_W": isf_w,
        "U_T": u_t,
        "L": l_val,
        "N_D_eff": n_eff,
        # Independent observed physical mechanism properties (regional path S(p); GAC spill stays in g(e))
        "regional_agg_present": regional_agg_present,
        "gac_agg_present": gac_agg_present,
        "window_present": window_present,
        "agg_locus": agg_locus,
        "aggregation_location": agg_loc,
        "regional_coord_aggregate_present": reg_agg_present,
        "worker_aggregate_present": worker_agg_present,
        "worker_join_present": worker_join_present,
        "intermediate_exchange_present": intermediate_exchange_present,
        "repartition_present": repart_present,
        "broadcast_present": broadcast_present,
        "exchange_type_unknown": exchange_type_unknown,
        "worker_spill_present": worker_spill_present,
        "regional_spill_present": reg_spill_present,
        "worker_skew_bin": skew_bin,
        "regime_signature": regime_sig,
        # Locality pointers (explicitly separated from numerical profile)
        "max_worker_host": max_worker_host,
        "max_spill_host": max_spill_host if (tw_max_bytes or 0) > 0 else "",
        "not_applicable_fields": ";".join(dict.fromkeys(not_applicable_fields)),
        "undefined_fields": ";".join(dict.fromkeys(undefined_fields)),
        "missing_fields": ";".join(dict.fromkeys(missing_fields)),
    }


def build_pair_manifest(
    exec_rows: list[dict[str, Any]],
    path_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Construct outcome-independent catalog of repetitions, controlled env shifts, and interventions."""
    pairs: list[dict[str, Any]] = []

    # Group paths by execution_id and by (campaign_id, state_id)
    paths_by_exec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in path_rows:
        paths_by_exec[p["execution_id"]].append(p)

    execs_by_state: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for e in exec_rows:
        execs_by_state[e["campaign_id"], e["state_id"]].append(e)

    def state_summary(campaign: str, sid: str) -> dict[str, Any] | None:
        exs = sorted(execs_by_state.get((campaign, sid), []), key=lambda x: str(x["repetition_id"]))
        if not exs:
            return None
        # Aggregate observed mechanisms across repetitions using majority/any consistency
        rep_type_sigs = []
        rep_loc_sigs = []
        for ex in exs:
            ps = sorted(paths_by_exec.get(ex["execution_id"], []), key=lambda x: (x["region"], x["path_id"]))
            # Type signature: sorted multiset of path mechanism tuples + separate GAC spill envelope
            tsig = (
                bool(ex["gac_spill_present"]),
                tuple(
                    sorted(
                        (
                            p["regional_agg_present"],
                            p["gac_agg_present"],
                            p["window_present"],
                            p["repartition_present"],
                            p["broadcast_present"],
                            p["worker_join_present"],
                            p["worker_spill_present"],
                            p["regional_spill_present"],
                            p["worker_skew_bin"],
                        )
                        for p in ps
                    )
                ),
            )
            # Locality signature: keyed by actual region & dominant/spill worker hosts
            lsig = tuple(
                (
                    p["region"],
                    p["regional_agg_present"],
                    p["repartition_present"],
                    p["broadcast_present"],
                    p["worker_spill_present"],
                    p["regional_spill_present"],
                    p["max_spill_host"],
                    p["max_worker_host"] if p["worker_skew_bin"] in ("moderate", "high") else "",
                )
                for p in ps
            )
            rep_type_sigs.append(tsig)
            rep_loc_sigs.append(lsig)
        e0 = exs[0]
        return {
            "execs": exs,
            "rep_count": len(exs),
            "family": e0["sql_family"],
            "question": e0["logical_question_id"],
            "schema": e0["schema_name"],
            "topology": e0["topology_id"],
            "scale": e0["data_scale"],
            "wan": e0["wan_delay_ms"],
            "fetch": e0["fetch_size"],
            "gac_wm": e0["gac_work_mem_kb"],
            "reg_wm": e0["regional_work_mem_kb"],
            "wrk_wm": e0["worker_work_mem_kb"],
            "result_sha256": e0["result_sha256"],
            "type_sig": Counter(rep_type_sigs).most_common(1)[0][0] if rep_type_sigs else (),
            "loc_sig": Counter(rep_loc_sigs).most_common(1)[0][0] if rep_loc_sigs else (),
            "type_consistent_across_reps": len(set(rep_type_sigs)) == 1,
        }

    def add_pair(
        *,
        pair_id: str,
        campaign_id: str,
        schema_name: str,
        sql_family: str,
        pair_kind: str,
        changed_factor: str,
        step_detail: str,
        before_id: str,
        after_id: str,
        s_before: dict[str, Any],
        s_after: dict[str, Any],
        design_verified: str = "",
    ) -> None:
        same_type = s_before["type_sig"] == s_after["type_sig"]
        same_loc = s_before["loc_sig"] == s_after["loc_sig"]
        same_res = (
            bool(s_before["result_sha256"])
            and bool(s_after["result_sha256"])
            and s_before["result_sha256"] == s_after["result_sha256"]
        )
        pairs.append(
            {
                "pair_id": pair_id,
                "campaign_id": campaign_id,
                "schema_name": schema_name,
                "sql_family": sql_family,
                "pair_kind": pair_kind,
                "changed_factor": changed_factor,
                "step_detail": step_detail,
                "before_state_id": before_id,
                "after_state_id": after_id,
                "before_reps": s_before["rep_count"],
                "after_reps": s_after["rep_count"],
                "before_gac_wm_kb": s_before["gac_wm"],
                "after_gac_wm_kb": s_after["gac_wm"],
                "before_reg_wm_kb": s_before["reg_wm"],
                "after_reg_wm_kb": s_after["reg_wm"],
                "before_wrk_wm_kb": s_before["wrk_wm"],
                "after_wrk_wm_kb": s_after["wrk_wm"],
                "same_observed_regime_type": same_type,
                "same_observed_locality": same_loc,
                "same_result_sha256": same_res if (s_before["result_sha256"] and s_after["result_sha256"]) else "",
                "design_verified": design_verified,
            }
        )

    # A. Repetition summary pairs (first vs second rep per state for all multi-rep states)
    for (camp, sid), exs in sorted(execs_by_state.items()):
        if len(exs) >= 2:
            exs_s = sorted(exs, key=lambda x: str(x["repetition_id"]))
            e1, e2 = exs_s[0], exs_s[1]
            # Build single-exec micro-summaries
            p1 = sorted(paths_by_exec.get(e1["execution_id"], []), key=lambda x: (x["region"], x["path_id"]))
            p2 = sorted(paths_by_exec.get(e2["execution_id"], []), key=lambda x: (x["region"], x["path_id"]))
            t1 = (bool(e1["gac_spill_present"]), tuple(sorted((p["regional_agg_present"], p["gac_agg_present"], p["window_present"], p["repartition_present"], p["broadcast_present"], p["worker_join_present"], p["worker_spill_present"], p["regional_spill_present"], p["worker_skew_bin"]) for p in p1)))
            t2 = (bool(e2["gac_spill_present"]), tuple(sorted((p["regional_agg_present"], p["gac_agg_present"], p["window_present"], p["repartition_present"], p["broadcast_present"], p["worker_join_present"], p["worker_spill_present"], p["regional_spill_present"], p["worker_skew_bin"]) for p in p2)))
            l1 = tuple((p["region"], p["regional_agg_present"], p["repartition_present"], p["broadcast_present"], p["worker_spill_present"], p["regional_spill_present"], p["max_spill_host"], p["max_worker_host"] if p["worker_skew_bin"] in ("moderate", "high") else "") for p in p1)
            l2 = tuple((p["region"], p["regional_agg_present"], p["repartition_present"], p["broadcast_present"], p["worker_spill_present"], p["regional_spill_present"], p["max_spill_host"], p["max_worker_host"] if p["worker_skew_bin"] in ("moderate", "high") else "") for p in p2)
            same_res = bool(e1["result_sha256"]) and e1["result_sha256"] == e2["result_sha256"]
            pairs.append(
                {
                    "pair_id": f"rep:{camp}:{sid}",
                    "campaign_id": camp,
                    "schema_name": e1["schema_name"],
                    "sql_family": e1["sql_family"],
                    "pair_kind": "repetition",
                    "changed_factor": "none",
                    "step_detail": f"r{e1['repetition_id']}->r{e2['repetition_id']} (of {len(exs_s)})",
                    "before_state_id": e1["execution_id"],
                    "after_state_id": e2["execution_id"],
                    "before_reps": 1,
                    "after_reps": 1,
                    "before_gac_wm_kb": e1["gac_work_mem_kb"],
                    "after_gac_wm_kb": e2["gac_work_mem_kb"],
                    "before_reg_wm_kb": e1["regional_work_mem_kb"],
                    "after_reg_wm_kb": e2["regional_work_mem_kb"],
                    "before_wrk_wm_kb": e1["worker_work_mem_kb"],
                    "after_wrk_wm_kb": e2["worker_work_mem_kb"],
                    "same_observed_regime_type": t1 == t2,
                    "same_observed_locality": l1 == l2,
                    "same_result_sha256": same_res if (e1["result_sha256"] and e2["result_sha256"]) else "",
                    "design_verified": "true",
                }
            )

    # B. Corpus 126 pre-registered physical contrast pairs (all 126, verified and unverified!)
    pc_path = EVIDENCE_ROOT / "h1-feature-discovery-v2/analysis/physical-contrasts.json"
    if pc_path.exists():
        contrasts = json.loads(pc_path.read_text(encoding="utf-8"))
        for c in contrasts:
            sb = state_summary("corpus", c["before"])
            sa = state_summary("corpus", c["after"])
            if not sb or not sa:
                continue
            act = c.get("action", "")
            kind = "locality_shift" if "shard" in act else ("env_change" if "wan" in act or "fetch" in act else "intervention")
            add_pair(
                pair_id=f"corpus:{c['pair_id']}",
                campaign_id="corpus",
                schema_name="events",
                sql_family=c.get("family", sb["family"]),
                pair_kind=kind,
                changed_factor=act,
                step_detail=f"reason={c.get('reason', '')}",
                before_id=c["before"],
                after_id=c["after"],
                s_before=sb,
                s_after=sa,
                design_verified=str(c.get("verified", "")).lower(),
            )

    # C. h1_physical controlled pairs (scale 250k->1M->4M; arm regional vs gac_high vs gac_low)
    h1_states = [sid for camp, sid in execs_by_state if camp == "h1_physical"]
    h1_parsed = {}
    for sid in h1_states:
        m = re.match(r"^(.+)-(regional|gac_high|gac_low)-([0-9]+)$", sid)
        if m:
            h1_parsed[m.group(1), m.group(2), int(m.group(3))] = sid
    for q in sorted({k[0] for k in h1_parsed}):
        for arm in ("regional", "gac_high", "gac_low"):
            for v1, v2 in ((250000, 1000000), (1000000, 4000000), (250000, 4000000)):
                if (q, arm, v1) in h1_parsed and (q, arm, v2) in h1_parsed:
                    s1, s2 = h1_parsed[q, arm, v1], h1_parsed[q, arm, v2]
                    add_pair(
                        pair_id=f"h1p:scale:{q}:{arm}:{v1}->{v2}",
                        campaign_id="h1_physical",
                        schema_name="events",
                        sql_family=q,
                        pair_kind="env_change",
                        changed_factor="data_scale",
                        step_detail=f"{v1}->{v2}",
                        before_id=s1,
                        after_id=s2,
                        s_before=state_summary("h1_physical", s1),
                        s_after=state_summary("h1_physical", s2),
                        design_verified="true",
                    )
        for v in (250000, 1000000, 4000000):
            if (q, "regional", v) in h1_parsed and (q, "gac_high", v) in h1_parsed:
                s1, s2 = h1_parsed[q, "regional", v], h1_parsed[q, "gac_high", v]
                add_pair(
                    pair_id=f"h1p:agg:{q}:{v}",
                    campaign_id="h1_physical",
                    schema_name="events",
                    sql_family=q,
                    pair_kind="intervention",
                    changed_factor="aggregation_location",
                    step_detail="regional->gac_high",
                    before_id=s1,
                    after_id=s2,
                    s_before=state_summary("h1_physical", s1),
                    s_after=state_summary("h1_physical", s2),
                    design_verified="true",
                )
            if (q, "gac_high", v) in h1_parsed and (q, "gac_low", v) in h1_parsed:
                s1, s2 = h1_parsed[q, "gac_high", v], h1_parsed[q, "gac_low", v]
                add_pair(
                    pair_id=f"h1p:gac_wm:{q}:{v}",
                    campaign_id="h1_physical",
                    schema_name="events",
                    sql_family=q,
                    pair_kind="intervention",
                    changed_factor="gac_work_mem",
                    step_detail="gac_high(64MB)->gac_low(64kB)",
                    before_id=s1,
                    after_id=s2,
                    s_before=state_summary("h1_physical", s1),
                    s_after=state_summary("h1_physical", s2),
                    design_verified="true",
                )

    # D. formula factorial single-factor pairs (scale, fetch_size, wan_delay, variant)
    f_parsed = {}
    for camp, sid in execs_by_state:
        if camp != "formula":
            continue
        m = re.match(r"^(.+)-n([0-9]+)-f([0-9]+)-d([0-9]+)$", sid)
        if m:
            f_parsed[m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))] = sid
    for var in sorted({k[0] for k in f_parsed}):
        vols = sorted({k[1] for k in f_parsed if k[0] == var})
        fetches = sorted({k[2] for k in f_parsed if k[0] == var})
        delays = sorted({k[3] for k in f_parsed if k[0] == var})
        # Scale pairs
        for fsz in fetches:
            for dly in delays:
                for v1, v2 in itertools.combinations(vols, 2):
                    if (var, v1, fsz, dly) in f_parsed and (var, v2, fsz, dly) in f_parsed:
                        s1, s2 = f_parsed[var, v1, fsz, dly], f_parsed[var, v2, fsz, dly]
                        add_pair(
                            pair_id=f"formula:scale:{var}:f{fsz}:d{dly}:{v1}->{v2}",
                            campaign_id="formula",
                            schema_name="events",
                            sql_family=f"formula_{var}",
                            pair_kind="env_change",
                            changed_factor="data_scale",
                            step_detail=f"{v1}->{v2}",
                            before_id=s1,
                            after_id=s2,
                            s_before=state_summary("formula", s1),
                            s_after=state_summary("formula", s2),
                            design_verified="true",
                        )
        # WAN pairs
        for vol in vols:
            for fsz in fetches:
                for d1, d2 in itertools.combinations(delays, 2):
                    if (var, vol, fsz, d1) in f_parsed and (var, vol, fsz, d2) in f_parsed:
                        s1, s2 = f_parsed[var, vol, fsz, d1], f_parsed[var, vol, fsz, d2]
                        add_pair(
                            pair_id=f"formula:wan:{var}:n{vol}:f{fsz}:{d1}->{d2}",
                            campaign_id="formula",
                            schema_name="events",
                            sql_family=f"formula_{var}",
                            pair_kind="env_change",
                            changed_factor="wan_delay_ms",
                            step_detail=f"{d1}ms->{d2}ms",
                            before_id=s1,
                            after_id=s2,
                            s_before=state_summary("formula", s1),
                            s_after=state_summary("formula", s2),
                            design_verified="true",
                        )
        # Fetch pairs
        for vol in vols:
            for dly in delays:
                for f1, f2 in itertools.combinations(fetches, 2):
                    if (var, vol, f1, dly) in f_parsed and (var, vol, f2, dly) in f_parsed:
                        s1, s2 = f_parsed[var, vol, f1, dly], f_parsed[var, vol, f2, dly]
                        add_pair(
                            pair_id=f"formula:fetch:{var}:n{vol}:d{dly}:{f1}->{f2}",
                            campaign_id="formula",
                            schema_name="events",
                            sql_family=f"formula_{var}",
                            pair_kind="env_change",
                            changed_factor="fetch_size",
                            step_detail=f"{f1}->{f2}",
                            before_id=s1,
                            after_id=s2,
                            s_before=state_summary("formula", s1),
                            s_after=state_summary("formula", s2),
                            design_verified="true",
                        )

    # E. h3_panel 18 controlled pairs (base vs 2 scales, 2 WAN, 2 EU/US shifts per family)
    h3_parsed = {}
    for camp, sid in execs_by_state:
        if camp != "h3_panel":
            continue
        m = re.match(r"^(.+)-n([0-9]+)-eu([0-9]+)-delay([0-9]+)$", sid)
        if m:
            h3_parsed[m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))] = sid
    for fam in sorted({k[0] for k in h3_parsed}):
        base_sid = h3_parsed.get((fam, 200000, 50, 0))
        if not base_sid:
            continue
        sb = state_summary("h3_panel", base_sid)
        for (f2, n2, eu2, d2), sid2 in sorted(h3_parsed.items()):
            if f2 != fam or sid2 == base_sid:
                continue
            sa = state_summary("h3_panel", sid2)
            if n2 != 200000:
                pk, cf, sd = "env_change", "data_scale", f"200000->{n2}"
            elif d2 != 0:
                pk, cf, sd = "env_change", "wan_delay_ms", f"0ms->{d2}ms"
            else:
                pk, cf, sd = "locality_shift", "regional_eu_share", f"50/50->{eu2}/{100 - eu2}"
            add_pair(
                pair_id=f"h3:{fam}:{cf}:{sd}",
                campaign_id="h3_panel",
                schema_name="events",
                sql_family=fam,
                pair_kind=pk,
                changed_factor=cf,
                step_detail=sd,
                before_id=base_sid,
                after_id=sid2,
                s_before=sb,
                s_after=sa,
                design_verified="true",
            )

    # F. diff_loc live worker-1 vs worker-2 swap pairs (S0->S1, S0->S2, S1->S2, S0->S12)
    dl_by_fam: dict[str, dict[str, str]] = defaultdict(dict)
    for camp, sid in execs_by_state:
        if camp != "diff_loc":
            continue
        m = re.match(r"^(.+)-(S[0-9]+)$", sid)
        if m:
            dl_by_fam[m.group(1)][m.group(2)] = sid
    for fam, arms in sorted(dl_by_fam.items()):
        for a1, a2, pk in (
            ("S0", "S1", "intervention"),
            ("S0", "S2", "intervention"),
            ("S1", "S2", "locality_shift"),
            ("S0", "S12", "intervention"),
        ):
            if a1 in arms and a2 in arms:
                add_pair(
                    pair_id=f"diffloc:{fam}:{a1}->{a2}",
                    campaign_id="diff_loc",
                    schema_name="events",
                    sql_family=fam,
                    pair_kind=pk,
                    changed_factor="worker_work_mem_swap" if pk == "locality_shift" else "worker_work_mem",
                    step_detail=f"{a1}->{a2}",
                    before_id=arms[a1],
                    after_id=arms[a2],
                    s_before=state_summary("diff_loc", arms[a1]),
                    s_after=state_summary("diff_loc", arms[a2]),
                    design_verified="true",
                )

    # G. topology pairs (r3w2s32 -> r3w6s32 and r3w2s32 -> r4w2s32 for matched execution_id)
    topo_by_eid: dict[str, dict[str, str]] = defaultdict(dict)
    for camp, sid in execs_by_state:
        if camp != "topology":
            continue
        cell, eid = sid.split("/", 1)
        topo_by_eid[eid][cell] = sid
    for eid, cells in sorted(topo_by_eid.items()):
        for c1, c2, cf in (
            ("r3w2s32", "r3w6s32", "topology_workers_2_to_6"),
            ("r3w2s32", "r4w2s32", "topology_regions_3_to_4"),
        ):
            if c1 in cells and c2 in cells:
                sb = state_summary("topology", cells[c1])
                sa = state_summary("topology", cells[c2])
                add_pair(
                    pair_id=f"topo:{eid}:{c1}->{c2}",
                    campaign_id="topology",
                    schema_name="events",
                    sql_family=sb["family"],
                    pair_kind="env_change",
                    changed_factor=cf,
                    step_detail=f"{c1}->{c2}",
                    before_id=cells[c1],
                    after_id=cells[c2],
                    s_before=sb,
                    s_after=sa,
                    design_verified="true",
                )

    # H. logistika pairs (detail vs pushdown/regional_agg on main 125k, plus pilot 4k -> main 125k scale)
    log_states = {sid for camp, sid in execs_by_state if camp == "logistika"}
    for phase in ("pilot", "main"):
        by_q: dict[str, dict[str, str]] = defaultdict(dict)
        for sid in log_states:
            if not sid.startswith(f"{phase}:"):
                continue
            rest = sid.split(":", 1)[1]
            q, var = rest.split("_", 1)
            by_q[q][var] = sid
        for q, vars_map in sorted(by_q.items()):
            if "detail" in vars_map:
                for other_v, other_sid in sorted(vars_map.items()):
                    if other_v == "detail":
                        continue
                    add_pair(
                        pair_id=f"log:{phase}:{q}:detail->{other_v}",
                        campaign_id="logistika",
                        schema_name="logistika",
                        sql_family=f"log_{q}",
                        pair_kind="intervention",
                        changed_factor="aggregation_location",
                        step_detail=f"detail->{other_v}",
                        before_id=vars_map["detail"],
                        after_id=other_sid,
                        s_before=state_summary("logistika", vars_map["detail"]),
                        s_after=state_summary("logistika", other_sid),
                        design_verified="true",
                    )
    # Pilot (4k) -> Main (125k) scale pairs for same state
    for sid in sorted(log_states):
        if sid.startswith("pilot:"):
            main_sid = "main:" + sid.split(":", 1)[1]
            if main_sid in log_states:
                sb = state_summary("logistika", sid)
                sa = state_summary("logistika", main_sid)
                add_pair(
                    pair_id=f"log:scale:{sid.split(':', 1)[1]}",
                    campaign_id="logistika",
                    schema_name="logistika",
                    sql_family=sb["family"],
                    pair_kind="env_change",
                    changed_factor="data_scale",
                    step_detail="4096->125000",
                    before_id=sid,
                    after_id=main_sid,
                    s_before=sb,
                    s_after=sa,
                    design_verified="true",
                )

    # I. regime_sig_blind single-factor pairs (extract from state_id / schedule metadata)
    rs_sched_p = EVIDENCE_ROOT / "regime-signature-v1/phase2-plan/schedule.json"
    if rs_sched_p.exists():
        sched = json.loads(rs_sched_p.read_text(encoding="utf-8"))
        # Deduplicate states
        rs_meta: dict[str, dict[str, Any]] = {}
        for item in sched:
            rs_meta[str(item["label"])] = item
        rs_by_q: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in rs_meta.values():
            rs_by_q[str(item["question"])].append(item)
        for q, items in sorted(rs_by_q.items()):
            for a, b in itertools.combinations(sorted(items, key=lambda x: str(x["label"])), 2):
                la, lb = str(a["label"]), str(b["label"])
                sa_m, sb_m = state_summary("regime_sig_blind", la), state_summary("regime_sig_blind", lb)
                if not sa_m or not sb_m:
                    continue
                diffs = []
                if a.get("level") != b.get("level"):
                    diffs.append(("data_scale", f"lvl{a.get('level')}->lvl{b.get('level')}", "env_change"))
                if a.get("delay_ms") != b.get("delay_ms"):
                    diffs.append(("wan_delay_ms", f"{a.get('delay_ms')}ms->{b.get('delay_ms')}ms", "env_change"))
                if a.get("fetch_size") != b.get("fetch_size"):
                    diffs.append(("fetch_size", f"{a.get('fetch_size')}->{b.get('fetch_size')}", "env_change"))
                if sa_m["reg_wm"] != sb_m["reg_wm"] or sa_m["wrk_wm"] != sb_m["wrk_wm"] or sa_m["gac_wm"] != sb_m["gac_wm"]:
                    diffs.append(("work_mem", f"gac:{sa_m['gac_wm']}->{sb_m['gac_wm']},reg:{sa_m['reg_wm']}->{sb_m['reg_wm']},wrk:{sa_m['wrk_wm']}->{sb_m['wrk_wm']}", "intervention"))
                if len(diffs) == 1:
                    cf, sd, pk = diffs[0]
                    add_pair(
                        pair_id=f"rs2:{q}:{cf}:{la}->{lb}",
                        campaign_id="regime_sig_blind",
                        schema_name="events",
                        sql_family=q,
                        pair_kind=pk,
                        changed_factor=cf,
                        step_detail=sd,
                        before_id=la,
                        after_id=lb,
                        s_before=sa_m,
                        s_after=sb_m,
                        design_verified="true",
                    )

    # J. mixture single-factor work_mem / scale / delay / skew pairs (within same family & phase)
    mix_states: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for camp, sid in sorted(execs_by_state):
        if camp != "mixture":
            continue
        sm = state_summary("mixture", sid)
        if sm:
            tv = sm["execs"][0]["template_or_variant"]
            phase = tv.split("|")[0]
            # Keep h2 separate from h3-* to avoid pairing across distinct phases
            phase_grp = "h2" if phase == "h2" else "h3"
            mix_states[sm["family"], phase_grp].append({"sid": sid, **sm})
    for (fam, pgrp), items in sorted(mix_states.items()):
        # Deduplicate identical config tuples within (fam, pgrp)
        seen_cfg: dict[tuple[Any, ...], dict[str, Any]] = {}
        for item in items:
            tv = item["execs"][0]["template_or_variant"]
            m_abc = re.search(r"abc=([01]{3})", tv)
            skew_bit = m_abc.group(1)[0] if m_abc else ""
            cfg = (item["scale"], item["wan"], item["reg_wm"], item["wrk_wm"], skew_bit)
            seen_cfg.setdefault(cfg, {**item, "_skew_bit": skew_bit})
        uniq_items = list(seen_cfg.values())
        for a, b in itertools.combinations(uniq_items, 2):
            diffs = []
            if a["scale"] != b["scale"]:
                diffs.append(("data_scale", f"{a['scale']}->{b['scale']}", "env_change"))
            if a["wan"] != b["wan"]:
                diffs.append(("wan_delay_ms", f"{a['wan']}ms->{b['wan']}ms", "env_change"))
            if a["reg_wm"] != b["reg_wm"]:
                diffs.append(("regional_work_mem", f"{a['reg_wm']}kB->{b['reg_wm']}kB", "intervention"))
            if a["wrk_wm"] != b["wrk_wm"]:
                diffs.append(("worker_work_mem", f"{a['wrk_wm']}kB->{b['wrk_wm']}kB", "intervention"))
            if a["_skew_bit"] != b["_skew_bit"]:
                diffs.append(("worker_skew", f"skew={a['_skew_bit']}->{b['_skew_bit']}", "locality_shift"))
            if len(diffs) == 1:
                cf, sd, pk = diffs[0]
                add_pair(
                    pair_id=f"mix:{pgrp}:{fam}:{cf}:{a['sid']}->{b['sid']}",
                    campaign_id="mixture",
                    schema_name="events",
                    sql_family=fam,
                    pair_kind=pk,
                    changed_factor=cf,
                    step_detail=sd,
                    before_id=a["sid"],
                    after_id=b["sid"],
                    s_before=a,
                    s_after=b,
                    design_verified="true",
                )

    return pairs


def build_regime_coverage(
    exec_rows: list[dict[str, Any]],
    path_rows: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Aggregate observed physical mechanism combinations by campaign, schema, topology, family."""
    exec_by_id = {e["execution_id"]: e for e in exec_rows}
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    for p in path_rows:
        key = (
            p["campaign_id"],
            p["schema_name"],
            p["topology_id"],
            p["semantic_sql_family"],
            p["logical_question_id"],
            p["path_kind"],
            "1" if p["regional_agg_present"] else "0",
            "1" if p["gac_agg_present"] else "0",
            "1" if p["window_present"] else "0",
            p["agg_locus"],
            "1" if p["repartition_present"] else "0",
            "1" if p["broadcast_present"] else "0",
            "1" if p["worker_join_present"] else "0",
            "1" if p["worker_spill_present"] else "0",
            "1" if p["regional_spill_present"] else "0",
            p["worker_skew_bin"],
        )
        g = groups.setdefault(
            key,
            {
                "exec_ids": set(),
                "state_ids": set(),
                "path_count": 0,
                "state_paths": set(),
                "regions": set(),
            },
        )
        g["exec_ids"].add(p["execution_id"])
        g["state_ids"].add(p["state_id"])
        g["path_count"] += 1
        g["state_paths"].add((p["state_id"], p["region"], p["fdw_branch_id"] or p["path_kind"]))
        g["regions"].add(p["region"])

    out: list[dict[str, Any]] = []
    for key, g in sorted(groups.items()):
        (
            camp,
            schema,
            topo,
            sem_fam,
            qid,
            pkind,
            ragg,
            gagg,
            win,
            agg_loc,
            rep,
            bcast,
            wj,
            wsp,
            rsp,
            skew,
        ) = key
        out.append(
            {
                "campaign_id": camp,
                "schema_name": schema,
                "topology_id": topo,
                "semantic_sql_family": sem_fam,
                "logical_question_id": qid,
                "path_kind": pkind,
                "regional_agg_present": ragg,
                "gac_agg_present": gagg,
                "window_present": win,
                "agg_locus": agg_loc,
                "repartition_present": rep,
                "broadcast_present": bcast,
                "worker_join_present": wj,
                "worker_spill_present": wsp,
                "regional_spill_present": rsp,
                "worker_skew_bin": skew,
                "n_executions": len(g["exec_ids"]),
                "n_unique_states": len(g["state_ids"]),
                "n_paths": g["path_count"],
                "n_unique_state_paths": len(g["state_paths"]),
                "regions_observed": ";".join(sorted(g["regions"])),
            }
        )
    return out


def write_feature_contract(
    path: Path,
    exec_rows: list[dict[str, Any]],
    path_rows: list[dict[str, Any]],
) -> None:
    campaigns = sorted({p["campaign_id"] for p in path_rows})
    metrics = [
        ("B", "FDW prijemni TCP bajtovi grane", "B", "fdw_network_observation.bytes_received (complete coverage, rescan=0)", "not_applicable bez FDW; missing ako nedostaje mjerenje"),
        ("E", "Emitovani redovi Foreign Scan operatora", "redovi", "Actual Rows * Actual Loops na Foreign Scan", "not_applicable bez FDW; missing ako nedostaje Actual Rows/Loops"),
        ("R_f", "Redovi odbačeni lokalnim filterom na GAC-u", "redovi", "Rows Removed by Filter * Actual Loops (0 samo bez Filter klauzule)", "not_applicable bez FDW; missing ako postoji Filter bez brojača ili loops != 1"),
        ("C", "Ukupno posjećeni FDW redovi (E + R_f)", "redovi", "E + R_f na jedno-prolaznom Foreign Scan (Actual Loops = 1)", "not_applicable bez FDW; B/C zahtijeva i dokazan potpuni prolaz bez ranog LIMIT prekida"),
        ("B_over_W", "Relativni obim FDW prenosa (B / W)", "B/red", "B / W uz W > 0 (9. kandidat u H1a ablaciji)", "not_applicable bez FDW; undefined_zero_denominator ako W = 0"),
        ("B_over_C", "Gustoća FDW toka (B / C)", "B/red", "B / C uz C > 0 i dokazan potpuni prolaz (C_drained = true)", "not_applicable bez FDW ili pri ranom LIMIT prekidu (C_drained=false); undefined_zero_denominator ako C = 0"),
        ("fdw_visit_cap", "Iskorištenost FDW kapaciteta (C / (K * S))", "omjer", "C / (fetch_batch_count * fetch_size)", "not_applicable bez FDW; undefined_zero_denominator ako K*S = 0"),
        ("fdw_local_rej", "Udio lokalnog odbacivanja na GAC-u (R_f / C)", "[0,1]", "R_f / C uz C > 0", "not_applicable bez FDW; undefined_zero_denominator ako C = 0"),
        ("W", "Osnovne emisije skeniranja workera", "redovi", "Zbir Actual Rows * Actual Loops preko 7 baznih sken operatora s Relation Name (Actual Loops > 0)", "missing ako worker plan nedostaje ili nije uparen"),
        ("R_g", "Izlazni redovi regionalnog koordinatora", "redovi", "Actual Rows * Actual Loops korijena regional_plan", "missing ako regional_plan korijen nedostaje"),
        ("DRF", "Faktor redukcije podataka (W / R_g)", "omjer", "W / R_g uz R_g > 0", "undefined_zero_denominator ako R_g = 0 (nikad beskonačna redukcija niti missing)"),
        ("I_c", "Ulazni redovi regionalnog koordinatora s workera", "redovi", "Zbir emisija E(root_w,t) zatvorenih worker zadataka (direktna faza ili jednofazni citus_internal_stage_plan)", "not_applicable kod repartitiona i višestrukih internih podplanova; missing kod nepotpunog zatvaranja"),
        ("T_c_bytes", "Ukupni privremeni upis korijena koordinatora", "B", "T_c_outer_bytes + T_c_internal_bytes (regional_plan + zasebni citus_internal_stage_plan korijeni) * block_size", "missing ako brojač bloka nedostaje; 0 je stvarna izmjerena nula (čuvaju se i outer/internal zasebno)"),
        ("Tc_over_W", "Koordinatorov spill po baznoj emisiji (T_c / W)", "B/red", "T_c_bytes / W uz W > 0 (primarni kandidat u P_core)", "undefined_zero_denominator ako W = 0; stabilan i pri malom/fiksnom R_g"),
        ("Tc_over_Ic", "Koordinatorov spill po stvarnom ulazu (T_c / I_c)", "B/red", "T_c_bytes / I_c uz I_c > 0 (uslovni Blok A)", "not_applicable kod višefaznih planova; undefined_zero_denominator ako I_c = 0"),
        ("Tr_over_Rg", "Koordinatorov spill po izlaznom redu (T_c / R_g)", "B/red", "T_c_bytes / R_g uz R_g > 0 (historijska kontrola za H1a)", "undefined_zero_denominator ako R_g = 0; osjetljiv na fiksno R_g pri rastu skale"),
        ("T_w_bytes", "Zbir kumulativnih privremenih upisa workera", "B", "Sum_i Temp Written Blocks(root_w,i) * block_size", "missing ako ijedan pripisani worker plan nema brojač"),
        ("Tw_over_W", "Zbirni worker spill po baznoj emisiji (T_w / W)", "B/red", "T_w_bytes / W uz W > 0", "undefined_zero_denominator ako W = 0"),
        ("Tw_max_over_W", "Vršni lokalni worker spill (max_i T_w,i / W)", "B/red", "max_i (T_w,i) / W (permutacijski invarijantno; sigurno i pri W_i = 0 u repartition fazama)", "undefined_zero_denominator ako W = 0; zamjenjuje nesigurno max_i(T_w,i/W_i)"),
        ("ISF_W", "Faktor neravnomjernosti osnovnih skenova workera", "[0,1]", "(N * max_i p_i - 1) / (N - 1) nad svim očekivanim workerima regiona", "undefined_zero_denominator ako W = 0; topološki kompatibilan, ali topološka invarijantnost se testira"),
        ("U_T", "Jainov indeks ujednačenosti Citus zadataka", "(0,1]", "(sum x_t)^2 / (M * sum x_t^2) nad baznim emisijama zatvorenih zadataka (Blok A)", "not_applicable kod višefaznog plana; undefined_zero_denominator ako W = 0"),
        ("D_rep_bytes", "Materijalizovani bajtovi repartition razmjene", "B", "Zbir transfer_bytes repartition faze iz intermediate_result_graph (0 B pri potvrđenom odsustvu repartitiona)", "razlikuje se od TCP bajtova na mreži; missing ako repartition postoji bez transfer_batch evidencije"),
        ("D_rep_over_W", "Relativni obim repartition razmjene (D_rep / W)", "B/red", "D_rep_bytes / W uz W > 0 (0 pri potvrđenom odsustvu repartitiona; 8. koordinata P_core)", "undefined_zero_denominator ako W = 0; missing samo ako repartition postoji bez D_rep"),
        ("L", "Udaljeni udio repartition razmjene", "[0,1]", "D_remote / D_rep (source_node_id != target_node_id; uslovni Blok C)", "not_applicable bez repartitiona; undefined_zero_denominator ako D_rep = 0"),
        ("N_D_eff", "Efektivni broj odredišta repartition razmjene", ">= 1", "1 / sum_j p_j^2 po odredišnim čvorovima regiona (uslovni Blok C)", "not_applicable bez repartitiona; zavisi od broja čvorova regiona"),
    ]

    # Compute measured availability per campaign + joint completeness
    n_p8_obs = sum(1 for p in path_rows if p["p_core_8d_status"] == "observed")
    n_p8_und = sum(1 for p in path_rows if p["p_core_8d_status"] == "undefined_zero_denominator")
    n_p8_mis = sum(1 for p in path_rows if p["p_core_8d_status"] == "missing")
    n_p9_obs = sum(1 for p in path_rows if p["p_core_9d_status"] == "observed")
    tot_p = len(path_rows)

    lines = [
        "# Ugovor fizičkih pokazatelja (Feature Contract)",
        "",
        "Ovaj dokument definiše tačnu semantiku, izvore u `trace-document.json`, nazivnike i četverostupanjska pravila dostupnosti za sve kandidate izvornih mjera i izvedenih pokazatelja u kompozicionom okviru:",
        "",
        "- **Jedinica analize:** jednoznačno identifikovana **regionalna izvršna putanja** $p \\in P(e)$ (ne samo naziv regiona, jer jedan globalni upit može imati više FDW grana prema istom regionu), uz odvojeni **GAC omotač** $g(e)$ i eksplicitne pokazivače lokalnosti $\\ell(p)$ (`region`, `max_worker_host`, `max_spill_host`).",
        "- **Četverostupanjska semantika dostupnosti:** svaka mjera strogo razdvaja (1) **`observed`** (stvarna izmjerena nenegativna vrijednost, uklj. potvrđenu nulu `0`), (2) **`not_applicable`** (strukturno neprimjenjiv sloj/mehanizam, npr. `L`/`N_D_eff` bez repartitiona, `I_c`/`U_T` u višefaznim planovima, `B/C` pri ranom `LIMIT` prekidu `C_drained = false`), (3) **`undefined_zero_denominator`** (potvrđeno izmjerena nula u nazivniku, npr. `W = 0`, `R_g = 0` ili `C = 0` — nije izgubljen podatak nego matematički nedefinisan omjer), i (4) **`missing`** (stvarno nedostajuća ili nepotpuna telemetrija).",
        f"- **Zajednička pokrivenost kompletnog vektora `P_core`:** **8D** (`DRF`, `Tw/W`, `Tw_max/W`, `Tc/W`, `ISF_W`, `C/(K·S)`, `Rf/C`, `D_rep/W`): **`{n_p8_obs}/{tot_p}` ({100.0*n_p8_obs/max(tot_p,1):.2f}%)** potpuno opaženo, `{n_p8_und}` `undefined_zero_denominator`, `{n_p8_mis}` `missing`; **9D** (`+ B/W`): **`{n_p9_obs}/{tot_p}` ({100.0*n_p9_obs/max(tot_p,1):.2f}%)**.",
        "- **Vrijeme izvršavanja:** klijentsko trajanje (`gac_duration_ms`), trajanje `Foreign Scan` (`fdw_elapsed_ms`) i regionalno trajanje (`reg_elapsed_ms`) drže se **odvojeno kao vremenski kontekst** (za baseline `B0`, WAN ablacije i nezavisnu operativnu evaluaciju).",
        "- **Topološka kompatibilnost naspram invarijantnosti:** sve regionalne mjere imaju fiksnu dimenziju nezavisno od broja workera $N_w \\ge 2$ i permutacijski su invarijantne na preimenovanje workera, dok njihova *topološka invarijantnost* (`2 -> 6` workera, `3 -> 4` regiona) ostaje empirijska hipoteza za H1 i H3.",
        "",
        "## 1. Katalog izvornih mjera i kandidata pokazatelja",
        "",
        "| Oznaka | Naziv | Jedinica | Tačan izvor i formula | Pravilo nedostupnosti i napomena |",
        "|---|---|---|---|---|",
    ]
    for sym, name, unit, formula, rule in metrics:
        lines.append(f"| `{sym}` | {name} | {unit} | {formula} | {rule} |")

    # Availability table per campaign (% observed among all paths)
    lines.extend(
        [
            "",
            "## 2. Izmjerena dostupnost po kampanjama (% opaženih putanja)",
            "",
            "Sve kampanje (uključujući jednoregionalne `mixture` i `diff_loc`) izvršene su kroz GAC/FDW sloj, pa su `B`, `B_over_W` i `fdw_visit_cap` mjerljivi svugdje; kod `B_over_C` vrijednost je `not_applicable` na `LIMIT`/top-k upitima bez dokazanog potpunog prolaza (`C_drained = false`). Za `L` prikazan je broj opaženih u odnosu na putanje sa stvarno opaženim repartitionom (`op./rep.`).",
            "",
        ]
    )
    cols_show = ["DRF", "Tw_over_W", "Tw_max_over_W", "Tc_over_W", "D_rep_over_W", "B_over_W", "ISF_W", "Tc_over_Ic", "U_T", "B_over_C", "L"]
    hdr = "| Kampanja | Putanje | `P_core 8D/9D` | " + " | ".join(f"`{c}`" for c in cols_show) + " |"
    sep = "|---|---:|---:|" + "---:|" * len(cols_show)
    lines.extend([hdr, sep])
    by_camp: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in path_rows:
        by_camp[p["campaign_id"]].append(p)
    for camp in campaigns:
        ps = by_camp[camp]
        n = len(ps)
        p8 = sum(1 for p in ps if p["p_core_8d_status"] == "observed")
        cells = [f"{100.0*p8/n:.0f}%"]
        for c in cols_show:
            if c == "L":
                n_rep = sum(1 for p in ps if p["repartition_present"])
                n_obs = sum(1 for p in ps if p["L"] is not None)
                cells.append(f"{n_obs}/{n_rep}" if n_rep else "0/0")
                continue
            n_obs = sum(1 for p in ps if p.get(c) is not None)
            pct = 100.0 * n_obs / n if n else 0.0
            cells.append(f"{pct:.0f}%")
        lines.append(f"| `{camp}` | {n} | " + " | ".join(cells) + " |")

    # Also note GAC envelope & block_size fallback audit
    bs_counts = Counter(p["block_size_sources"] for p in path_rows)
    schema_counts = Counter(e["collector_schema_version"] for e in exec_rows)
    lines.extend(
        [
            "",
            "## 3. Revizija izvora `block_size` i verzija šeme kolektora",
            "",
            "- **Verzije šeme `trace-document`:** " + ", ".join(f"`{k}`: {v}" for k, v in schema_counts.most_common()),
            "- **Izvor veličine bloka (`block_size`) po putanjama:** " + ", ".join(f"`{k}`: {v}" for k, v in bs_counts.most_common()),
            "- **Napomena o `work_mem` na kampanji `logistika`:** u svih 54 snimka `target_backends` je zabilježio `'0'` (što PostgreSQL ne dopušta, pa je označeno kao nedostajuće u `execution_inventory.csv`), dok stvarna klaster konfiguracija u `local/logistika-prenos-r2/guc.json` iznosi `64MB` (`65536` KiB).",
            "- **GAC omotač (`g(e)`):** u svim globalnim (FDW) kampanjama `gac_temp_bytes`, `gac_output_rows`, `fdw_total_bytes` i `gac_spill_present` čuvaju se odvojeno u `execution_inventory.csv` kako se GAC režim ne bi miješao s regionalnim putanjama.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def write_coverage_report(
    path: Path,
    exec_rows: list[dict[str, Any]],
    path_rows: list[dict[str, Any]],
    regime_rows: list[dict[str, Any]],
    pair_rows: list[dict[str, Any]],
    dups_dropped: list[tuple[str, str, str]],
    errors: list[dict[str, Any]],
) -> None:
    by_camp_exec: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_camp_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in exec_rows:
        by_camp_exec[e["campaign_id"]].append(e)
    for p in path_rows:
        by_camp_path[p["campaign_id"]].append(p)

    lines = [
        "# Izvještaj inventara postojećih tragova i pokrivenosti režima",
        "",
        "Ovaj izvještaj predstavlja strogo offline inventar svih postojećih Citracer tragova na disku (bez treniranja modela, bez izbora konačnih pokazatelja, bez izmjene `teorija/` i bez pokretanja infrastrukture). Svi podaci generisani su reproduktivno skriptom `build_inventory.py` direktno iz izvornih `trace-document.json(.gz)` arhiva.",
        "",
        "## 1. Sažetak obuhvata: izvršenja, jedinstvena stanja, ponavljanja i semantičke SQL familije",
        "",
        "Strogo razdvajanje ponavljanja istog stanja od stvarno nezavisnih semantičkih SQL familija sprječava prividno napuhavanje uzorka.",
        "",
        "| Kampanja | Shema | Topologija | Izvršenja | Jedinstvena stanja | Medijan pon. | Sirovih `question_id` | Semantičkih SQL familija | Putanje | Putanje s >1 granom u istom regionu | Potpuni tragovi |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    tot_ex = tot_st = tot_p = tot_multi_br = tot_comp = 0
    for camp in sorted(by_camp_exec):
        exs = by_camp_exec[camp]
        ps = by_camp_path[camp]
        schemas = sorted({e["schema_name"] for e in exs})
        topos = sorted({e["topology_id"] for e in exs})
        states = Counter(e["state_id"] for e in exs)
        raw_qs = {e["logical_question_id"] for e in exs}
        sem_fams = {e["semantic_sql_family"] for e in exs}
        med_rep = median(states.values()) if states else 0
        multi_br = sum(1 for p in ps if p["branches_in_same_region"] > 1)
        n_comp = sum(1 for e in exs if e["trace_complete"] and e["attribution_complete"])
        tot_ex += len(exs)
        tot_st += len(states)
        tot_p += len(ps)
        tot_multi_br += multi_br
        tot_comp += n_comp
        lines.append(
            f"| `{camp}` | `{','.join(schemas)}` | `{','.join(topos)}` | {len(exs)} | {len(states)} | {med_rep:g} | {len(raw_qs)} | {len(sem_fams)} | {len(ps)} | {multi_br} | {n_comp}/{len(exs)} |"
        )
    tot_raw_qs = len({(e["campaign_id"], e["logical_question_id"]) for e in exec_rows})
    tot_sem_fams = len({e["semantic_sql_family"] for e in exec_rows})
    lines.append(
        f"| **UKUPNO (deduplicirano)** | **2 sheme** | **4 topologije** | **{tot_ex}** | **{tot_st}** | — | **{tot_raw_qs}** | **{tot_sem_fams}** | **{tot_p}** | **{tot_multi_br}** | **{tot_comp}/{tot_ex}** |"
    )
    lines.append("")
    if dups_dropped:
        lines.append(f"- **Deduplikacija po `trace_sha256`:** uklonjeno {len(dups_dropped)} duplih referenci istog identičnog traga između kampanja.")
    if errors:
        lines.append(f"- **Greške čitanja:** {len(errors)} (detalji u logu).")
    else:
        lines.append("- **Greške čitanja / parsiranja:** 0 (svi pronađeni tragovi uspješno su pročitani).")
    lines.append(
        f"- **Regionalna putanja != region:** čak **{tot_multi_br} od {tot_p} putanja ({100.0*tot_multi_br/max(tot_p,1):.1f}%)** pripada globalnim upitima koji otvaraju **više od jedne FDW grane prema istom regionu**, što direktno potvrđuje da jedinica analize mora biti regionalna izvršna putanja $p \\in P(e)$, a ne region."
    )

    # 2. Observed physical mechanism combination matrix (Core 2x2x2 + skew + reg_spill)
    lines.extend(
        [
            "",
            "## 2. Matrica pokrivenosti opaženih kombinacija fizičkih mehanizama",
            "",
            "Svaka oznaka je izvedena isključivo iz stvarno izvršenih planova i faza (nikad iz imena scenarija). Prikazane su (a) osnovne 4-bitne kombinacije **(repartition, worker_join, worker_spill, regional_spill)** po shemi i (b) pokrivenost `2 × 2 × 2` matrice **(repartition × mjesto agregacije × worker_spill)** koju traži predloženi faktorijalni okvir.",
            "",
            "### 2.1. Sve opažene kombinacije `(repartition, worker_join, worker_spill, regional_spill)`",
            "",
            "| Shema | Repartition | Worker JOIN | Worker spill | Reg. spill | Putanje | Jedinstv. stanja | Nezavisnih SQL pitanja | Kampanje |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )
    combo4: dict[tuple[str, int, int, int, int], dict[str, Any]] = {}
    for p in path_rows:
        k = (
            p["schema_name"],
            int(p["repartition_present"]),
            int(p["worker_join_present"]),
            int(p["worker_spill_present"]),
            int(p["regional_spill_present"]),
        )
        g = combo4.setdefault(k, {"paths": 0, "states": set(), "qs": set(), "camps": set()})
        g["paths"] += 1
        g["states"].add((p["campaign_id"], p["state_id"]))
        g["qs"].add((p["schema_name"], p["logical_question_id"]))
        g["camps"].add(p["campaign_id"])
    for k, g in sorted(combo4.items(), key=lambda kv: (kv[0][0], -kv[1]["paths"])):
        sch, rep, wj, wsp, rsp = k
        lines.append(
            f"| `{sch}` | {rep} | {wj} | {wsp} | {rsp} | {g['paths']} | {len(g['states'])} | {len(g['qs'])} | {', '.join(sorted(g['camps']))} |"
        )

    # Additive 2 x 3 x 2 matrix by unique state-path: (repartition in {0,1}) x (agg_locus in {regional, gac_only, none}) x (worker_spill in {0,1})
    by_er: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for p in path_rows:
        by_er[p["execution_id"], p["region"]].append(p)
    state_paths: dict[tuple[str, str, str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for (eid, reg), ps in by_er.items():
        for idx, p in enumerate(sorted(ps, key=lambda x: x["path_id"])):
            state_paths[p["schema_name"], p["campaign_id"], p["state_id"], reg, idx].append(p)

    sp_cell_counts: Counter[tuple[str, int, str, int]] = Counter()
    sp_cell_states: dict[tuple[str, int, str, int], set[tuple[str, str]]] = defaultdict(set)
    sp_cell_fams: dict[tuple[str, int, str, int], set[str]] = defaultdict(set)
    for (sch, camp, sid, reg, idx), ps in state_paths.items():
        maj = Counter((int(p["repartition_present"]), p["agg_locus"], int(p["worker_spill_present"])) for p in ps).most_common(1)[0][0]
        sp_cell_counts[sch, maj[0], maj[1], maj[2]] += 1
        sp_cell_states[sch, maj[0], maj[1], maj[2]].add((camp, sid))
        sp_cell_fams[sch, maj[0], maj[1], maj[2]].add(ps[0]["semantic_sql_family"])

    lines.extend(
        [
            "",
            "### 2.2. Aditivna `2 × 3 × 2` matrica po `state-path` jedinicama (`repartition × agg_locus × worker_spill`)",
            "",
            "Zbir `state-path` jedinica je strogo aditivan; u zagradi su broj globalnih stanja (neaditivan jer heterogena stanja mogu doprinositi dvjema ćelijama) i broj semantičkih SQL familija. `WindowAgg` je odvojen od `Aggregate`/`Group` i ne ulazi u `regional`.",
            "",
            "| Repartition | `agg_locus` | Worker spill | `events`: `state-path` (stanja / sem. fam.) | `logistika`: `state-path` (stanja / sem. fam.) | Status pokrivenosti |",
            "|---|---|---|---:|---:|---|",
        ]
    )
    for rep in (0, 1):
        for agg_bucket in ("regional", "gac_only", "none"):
            for wsp in (0, 1):
                ev_sp = sp_cell_counts["events", rep, agg_bucket, wsp]
                ev_st = len(sp_cell_states["events", rep, agg_bucket, wsp])
                ev_f = len(sp_cell_fams["events", rep, agg_bucket, wsp])
                lg_sp = sp_cell_counts["logistika", rep, agg_bucket, wsp]
                lg_st = len(sp_cell_states["logistika", rep, agg_bucket, wsp])
                lg_f = len(sp_cell_fams["logistika", rep, agg_bucket, wsp])
                status = (
                    "obje sheme pokrivene"
                    if (ev_sp and lg_sp)
                    else ("samo events (FALI logistika)" if ev_sp else ("samo logistika" if lg_sp else "PRAZNA ĆELIJA (nema nigdje!)"))
                )
                lines.append(
                    f"| {rep} | `{agg_bucket}` | {wsp} | {ev_sp} ({ev_st} / {ev_f}) | {lg_sp} ({lg_st} / {lg_f}) | {status} |"
                )

    # Check skew, WindowAgg, broadcast & multi-mechanism coexistence (regional mechanisms only — GAC spill stays in g(e))
    lines.extend(
        [
            "",
            "### 2.3. Pokrivenost neravnomjernosti (`ISF_W`), `WindowAgg`, `broadcast` i koegzistencije regionalnih mehanizama",
            "",
            "| Shema | `ISF_W < 0,10` (low) | `0,10–0,35` (mod.) | `>= 0,35` (high) | `undef/miss` | `window_present` | `broadcast_present` | Putanje s >=2 reg. mehanizma |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for sch in ("events", "logistika"):
        ps = [p for p in path_rows if p["schema_name"] == sch]
        c_sk = Counter(p["worker_skew_bin"] for p in ps)
        n_win = sum(1 for p in ps if p["window_present"])
        n_bc = sum(1 for p in ps if p["broadcast_present"])
        coex = sum(
            1
            for p in ps
            if (
                int(p["repartition_present"])
                + int(p["broadcast_present"])
                + int(p["worker_spill_present"])
                + int(p["regional_spill_present"])
                + int(p["worker_skew_bin"] == "high")
            )
            >= 2
        )
        lines.append(
            f"| `{sch}` | {c_sk['low']} | {c_sk['moderate']} | {c_sk['high']} | {c_sk['undefined_zero_W'] + c_sk['missing']} | {n_win} | {n_bc} | {coex} |"
        )

    # 3. Pair manifest summary & work_mem step audit (crucial for Section 8 memory response curve!)
    lines.extend(
        [
            "",
            "## 3. Pregled kontrolisanih parova, ponavljanja i intervencija (`pair_manifest.csv`)",
            "",
            "| Kampanja | Vrsta para | Promijenjeni faktor | Broj parova | Isti tip režima | Ista lokalnost | Isti `result_sha256` |",
            "|---|---|---|---:|---:|---:|---:|",
        ]
    )
    pg: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for pr in pair_rows:
        pg[pr["campaign_id"], pr["pair_kind"], pr["changed_factor"]].append(pr)
    for (camp, pk, cf), items in sorted(pg.items()):
        n = len(items)
        st = sum(1 for x in items if x["same_observed_regime_type"])
        sl = sum(1 for x in items if x["same_observed_locality"])
        sr = sum(1 for x in items if x["same_result_sha256"] is True)
        lines.append(f"| `{camp}` | `{pk}` | `{cf}` | {n} | {st}/{n} | {sl}/{n} | {sr}/{n} |")

    # Audit distinct work_mem values across the ENTIRE archive!
    wm_gac = Counter(e["gac_work_mem_kb"] for e in exec_rows if e["gac_work_mem_kb"])
    wm_reg = Counter(e["regional_work_mem_kb"] for e in exec_rows if e["regional_work_mem_kb"])
    wm_wrk = Counter(e["worker_work_mem_kb"] for e in exec_rows if e["worker_work_mem_kb"])
    lines.extend(
        [
            "",
            "### 3.1. Revizija memorijskih koraka (`work_mem`) za operativni test krive odziva",
            "",
            f"- **Jedinstvene vrijednosti `gac_work_mem_kb` (svih {len(exec_rows)} snimaka):** " + ", ".join(f"`{k}` KiB ({v})" for k, v in wm_gac.most_common(12)),
            f"- **Jedinstvene vrijednosti `regional_work_mem_kb`:** " + ", ".join(f"`{k}` KiB ({v})" for k, v in wm_reg.most_common(12)),
            f"- **Jedinstvene vrijednosti `worker_work_mem_kb`:** " + ", ".join(f"`{k}` KiB ({v})" for k, v in wm_wrk.most_common(12)),
        ]
    )
    # Check work_mem step transitions in pair_manifest
    wm_steps = Counter(
        (p["campaign_id"], p["changed_factor"], f"gac:{p['before_gac_wm_kb']}->{p['after_gac_wm_kb']}|reg:{p['before_reg_wm_kb']}->{p['after_reg_wm_kb']}|wrk:{p['before_wrk_wm_kb']}->{p['after_wrk_wm_kb']}")
        for p in pair_rows
        if "work_mem" in p["changed_factor"]
    )
    lines.append("- **Opaženi `work_mem` prelazi u parovima:**")
    for (camp, cf, step), cnt in wm_steps.most_common(15):
        lines.append(f"  - `{camp}` / `{cf}`: `{step}` ({cnt} parova)")

    # 4. Leakage-free grouped split feasibility
    lines.extend(
        [
            "",
            "## 4. Izvodljivost grupisanog razdvajanja bez curenja informacija (Dev / Test / Vanjski skup)",
            "",
            "Da bi H1, H2 i H3 bili potpuno slobodni od curenja (isti SQL predložak, isto stanje ili ponavljanje nikada ne smiju biti i u treningu i u testu), dostupni skupovi prirodno se grupišu po **`(schema_name, logical_question_id)`** i kampanji:",
            "",
            "1. **Razvojni skup `D1` (grupirana CV po SQL pitanju na `events` shemi, `r3w2`):**",
            "   - `corpus` sadrži 14 logičkih SQL pitanja (500 stanja, 1.000 snimaka), ali su pitanja izrazito neujednačena (od 4 do 120 stanja po pitanju) i neka nemaju sve mehanizme.",
            "   - `h1_physical` (4 nezavisna pitanja, 36 stanja, 108 snimaka) + `formula` (3 varijante, 36 stanja, 108 snimaka) daju čiste kontrolisane parove skale (`16x`), WAN-a (`0/40 ms`), `fetch_size` i mjesta agregacije.",
            "   - **Upozorenje na preklapanje SQL pitanja:** `regime_sig_blind` dijeli 4 imena pitanja s `corpus`-om (`joined_event_sample`, `user_value_topk`, itd.), pa **nije** nezavisna SQL familija u odnosu na `corpus` — jeste test nove kombinacije parametara/nivoa, ali ne novog SQL-a!",
            "2. **Kontrolisani H3 testovi na `events` shemi (potpuno zamrznut model):**",
            "   - **WAN + skala + EU/US lokalnost:** `h3_panel` (3 izolovane familije `regional_aggregate`, `gac_fanin`, `repartition_join`, 21 stanje, 105 snimaka, 5 ponavljanja) — zasebne SQL definicije od `corpus`-a!",
            "   - **Topološka generalizacija (`2 -> 6` workera i `3 -> 4` regiona):** `topology` (`r3w2s32`, `r3w6s32`, `r4w2s32`, 167 kompletnih tragova, 30 izvršenja × 2 ponavljanja po ćeliji) — omogućava neposredan test topološke invarijantnosti za `ISF_W`, `U_T`, `DRF`, `Tw_over_W`, `Tc_over_Ic`!",
            "   - **Lokalizacija worker spilla (`W1 <-> W2`) i jednoregionalne mješavine:** `diff_loc` (40 tragova, 2 familije, `S0/S1/S2/S12`) i `mixture` (240 tragova, 8 familija) izvršeni su kroz GAC/FDW nad jednim regionom (`r1w2_single_region`), pa su `B` i `B_over_C` dostupni 100%, uz napomenu da ne sadrže međuregionalnu EU/US/APAC asimetriju.",
            "3. **Vanjski domenski test (`D3` — `logistika` shema):**",
            "   - Trenutno postoji 54 traga (18 pilot @ 4k + 36 main @ 125k, 12 poslovnih pitanja, 0 preklapanja sa `events` shemom).",
            "   - **Kritična praznina:** u postojećoj logističkoj kampanji pri `work_mem = 64MB` i kolociranim tabelama ima **0 repartition slučajeva, 0 worker spilla, 0 regionalnog spilla, 0 GAC spilla, 0 WAN kašnjenja i 0 visokog worker skewa (`ISF_W >= 0,35`)**!",
            "",
            "## 5. Šta se MOŽE uraditi offline, a koje tačno nove live ćelije nedostaju",
            "",
            "### 5.1. Šta već možemo rigorozno provesti offline nad postojećim podacima (nulti cloud trošak)",
            "- **H1a (normalizacija na istim putanjama: `B0`–`B4`):** kompletno mjerljivo na `corpus` + `h1_physical` + `formula` + `h3_panel` + `topology` (ukupno >1.500 globalnih tragova / >3.500 regionalnih putanja) za skalu (`16x`), WAN (`0–60 ms`), `fetch_size`, mjesto agregacije, kolokaciju vs repartition, i topološki prelaz `2 -> 6` workera i `3 -> 4` regiona.",
            "- **H1b (izvršni opseg: globalni sažetak naspram regionalne putanje):** kompletno mjerljivo na istim globalnim tragovima, uključujući `h3_panel` EU/US pomak (50/50 -> 90/10) i `corpus` rebalans shardova.",
            "- **H2 (čista `2 × 2` ablacija `KM-hard`, `KM-soft`, `FCM-hard`, `FCM-soft` kroz `K ∈ {2, 4, 6, 8, 12, 16}`):** kompletno izvodivo na istom H1 vektoru uz istu FCM funkciju pripadnosti, uz direktno mjerenje udaljenosti centara (provjera hipoteze o *center shrinkage* efektu) i stabilnosti po SQL familijama.",
            "- **H3 (djelimično offline):** zamrznuti prenos na `h3_panel` (WAN + skala + EU/US lokalnost), `topology` (`2 -> 6` workera i `3 -> 4` regiona), `regime_sig_blind` (48 slijepih stanja) i `logistika` (samo za mjesto agregacije i skalu `4k -> 125k`).",
            "",
            "### 5.2. Koje tačno nove live eksperimentalne ćelije stvarno nedostaju",
            "1. **Proširena vanjska logistička kampanja (`D3`, NAJVEĆI PRIORITET):** dodati ciljane scenarije na `logistika` shemi koji stvarno aktiviraju **worker spill** (nizak `work_mem`), **regionalni spill**, **repartition spajanje** (nekolocirani join), **visoki worker skew** (`ISF_W >= 0,35`), **EU/US asimetriju** i **WAN kašnjenje** (npr. 0 i 40 ms) kroz 3–4 nezavisne logističke SQL familije (~72–144 izvršenja). Bez ovoga H3 vanjski test na logističkoj shemi ne može pošteno provjeriti koegzistenciju mehanizama ni prenos H2 modela.",
            "2. **Djelimična memorijska kriva odziva (operativna validacija preko Citracer diffa, §5):** revizija `work_mem` koraka iznad jasno pokazuje da u postojećoj arhivi dominiraju **veliki binarni skokovi** (`64 KiB` <-> `4 MiB / 16 MiB / 64 MiB / 256 MiB`) — nema sistematskog višestepenskog niza (`64 KiB -> 256 KiB -> 1 MiB -> 4 MiB -> 16 MiB`) nad istim upitima. Za netrivijalan operativni test sličnosti odziva zaista je potreban mali ciljani live panel (~4 familije × 2 obima × 5 budžeta × 3 ponavljanja = 120 izvršenja).",
            "3. **Popuna praznih ćelija `2 × 2 × 2` matrice na `events` shemi:** provjeriti u Tabeli 2.2 gore koje od 8 kombinacija `(repartition × agregacija × worker_spill)` imaju malo nezavisnih SQL familija (npr. repartition + GAC-only agregacija + worker spill), i po potrebi dodati samo te prazne ćelije umjesto ponavljanja već bogato pokrivenih kombinacija.",
            "",
        ]
    )
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    entries = build_source_manifest()
    print(f"Discovered {len(entries)} candidate trace entries across campaigns.")

    results = []
    with ProcessPoolExecutor(max_workers=6) as pool:
        for res in pool.map(extract_one_trace, entries, chunksize=8):
            results.append(res)

    errors = [r for r in results if "error" in r]
    ok = [r for r in results if "error" not in r]
    print(f"Parsed OK: {len(ok)}, Errors: {len(errors)}")
    if errors:
        for e in errors[:5]:
            print("  ERR:", e["entry"]["campaign_id"], e["entry"]["source_path"], e["error"])

    # Deduplicate executions by trace_sha256 (keep first canonical campaign occurrence)
    seen_sha: dict[str, str] = {}
    exec_rows: list[dict[str, Any]] = []
    path_rows: list[dict[str, Any]] = []
    dups_dropped: list[tuple[str, str, str]] = []
    for r in ok:
        ex = r["exec"]
        sha = ex["trace_sha256"]
        if sha in seen_sha:
            dups_dropped.append((ex["campaign_id"], ex["execution_id"], seen_sha[sha]))
            continue
        seen_sha[sha] = ex["execution_id"]
        exec_rows.append(ex)
        path_rows.extend(r["paths"])

    print(f"Unique executions: {len(exec_rows)} (dups dropped: {len(dups_dropped)}), total regional paths: {len(path_rows)}")

    regime_rows = build_regime_coverage(exec_rows, path_rows)
    pair_rows = build_pair_manifest(exec_rows, path_rows)
    print(f"Regime coverage rows: {len(regime_rows)}, Pair manifest rows: {len(pair_rows)}")

    exec_fields = list(exec_rows[0].keys()) if exec_rows else []
    path_fields = list(path_rows[0].keys()) if path_rows else []
    regime_fields = list(regime_rows[0].keys()) if regime_rows else []
    pair_fields = list(pair_rows[0].keys()) if pair_rows else []

    write_csv(HERE / "execution_inventory.csv", exec_fields, exec_rows)
    write_csv(HERE / "path_inventory.csv", path_fields, path_rows)
    write_csv(HERE / "regime_coverage.csv", regime_fields, regime_rows)
    write_csv(HERE / "pair_manifest.csv", pair_fields, pair_rows)
    write_feature_contract(HERE / "feature_contract.md", exec_rows, path_rows)
    write_coverage_report(HERE / "coverage_report.md", exec_rows, path_rows, regime_rows, pair_rows, dups_dropped, errors)
    print("Wrote all 6 inventory artifacts cleanly to:", HERE)


if __name__ == "__main__":
    main()
