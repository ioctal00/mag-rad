"""Opt in with the original SF1 inputs. Exercise FDW, without Citus or a WAN."""

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import uuid

import pytest

from tests.test_transport_native import drained, events, server  # noqa: F401

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux") or os.getenv("CITRACER_NATIVE_TRANSPORT") != "1"
    or not os.getenv("CITRACER_TPCH_SF1_ROOT"),
    reason="requires the local transport fixture and the SF1 input directory",
)

ROOT = Path(__file__).resolve().parents[2]
FED = "ct_tpch_sf1_v1_global"
REGIONS = ("eu", "us", "apac")
SETTINGS = """
SET enable_partitionwise_aggregate=on;
SET enable_partitionwise_join=on;
SET jit=off;
SET max_parallel_workers_per_gather=0;
SET work_mem='64MB';
"""
TABLES = {
    # Key, region boundaries, total rows and optional lookup index for Q17.
    "customer": ("c_custkey", 50001, 100001, 150000, None),
    "orders": ("o_orderkey", 2000001, 4000001, 1500000, None),
    "part": ("p_partkey", 66667, 133334, 200000, "p_partkey"),
    "lineitem": ("l_orderkey", 2000001, 4000001, 6001215, "l_partkey,l_suppkey"),
}


def verified_file(path, digest):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            pytest.fail(f"unexpected SF1 input: {path.name}")
    return path


@pytest.fixture(scope="module")
def sf1(server):
    _, spool, execute = server
    base = Path(os.environ["CITRACER_TPCH_SF1_ROOT"]).resolve()
    source = verified_file(
        base / "src/pg_tpch/TPC-H-V3.0.1/dbgen/dss.ddl",
        "632f9ff0d01b41b3ebc94a263558811d083bc6b873c4490db1f0a47179b2781d",
    )
    ddl = {name.lower(): cols for name, cols in re.findall(
        r"CREATE TABLE\s+(\w+)\s*\((.*?)\)\s*;", source.read_text(), re.I | re.S
    )}
    hashes = json.loads((ROOT / "dokazi/09-tpch-prenos/source-tables.json").read_text())
    port = int(execute("SHOW port;"))
    password = secrets.token_hex(24)
    execute(f"CREATE SCHEMA {FED}; CREATE SCHEMA ref; ALTER ROLE ct_reader PASSWORD '{password}';")
    for region in REGIONS:
        execute(f"""
            CREATE SCHEMA {region};
            GRANT USAGE ON SCHEMA {region} TO ct_reader;
            CREATE SERVER {region}_sf FOREIGN DATA WRAPPER postgres_fdw
              OPTIONS (host '127.0.0.1',port '{port}',dbname 'postgres',sslmode 'disable');
            CREATE USER MAPPING FOR ct_test SERVER {region}_sf
              OPTIONS (user 'ct_reader', password '{password}');
        """)
    for name, (col, a, b, count, index) in TABLES.items():
        data = verified_file(base / "tables" / f"{name}.tbl", hashes[f"{name}.tbl"])
        file_sql = str(data).replace("'", "''")
        lookup = f"CREATE INDEX ON ref.{name} ({index});" if index else ""
        execute(f"""
            CREATE TABLE ref.{name} ({ddl[name]}, trailing_field text);
            COPY ref.{name} FROM '{file_sql}' WITH (FORMAT text, DELIMITER '|');
            ALTER TABLE ref.{name} DROP COLUMN trailing_field;
            {lookup} ANALYZE ref.{name};
            CREATE TABLE {FED}.{name} ({ddl[name]}) PARTITION BY RANGE ({col});
        """, timeout=600)
        assert int(execute(f"SELECT count(*) FROM ref.{name};")) == count
        for reg, (lo, hi) in zip(REGIONS, [("MINVALUE", a), (a, b), (b, "MAXVALUE")]):
            conditions = []
            if isinstance(lo, int):
                conditions.append(f"{col} >= {lo}")
            if isinstance(hi, int):
                conditions.append(f"{col} < {hi}")
            lookup = f"CREATE INDEX ON {reg}.{name} ({index});" if index else ""
            execute(f"""
                CREATE TABLE {reg}.{name} AS SELECT * FROM ref.{name} WHERE {' AND '.join(conditions)};
                {lookup} ANALYZE {reg}.{name};
                GRANT SELECT ON {reg}.{name} TO ct_reader;
                CREATE FOREIGN TABLE {FED}.{name}_{reg} PARTITION OF {FED}.{name}
                  FOR VALUES FROM ({lo}) TO ({hi}) SERVER {reg}_sf
                  OPTIONS (schema_name '{reg}',table_name '{name}',fetch_size '10000');
            """, timeout=600)
        execute(f"ANALYZE {FED}.{name};", timeout=600)
    return base, spool, execute


@pytest.mark.parametrize("query,repeat,rows,digest", [
    ("q22", 3, 7, "92d0e3781ea77a86edb3553ac13dc3eb21b6989d6ad9506f23eeb750fda41cef"),
    ("q17", 2, 1, "c98fb608a9b4f1716482221f16650d789dd58a627dd8e7c5658e71badd36d17f"),
])
def test_three_connections(sf1, query, repeat, rows, digest):
    base, spool, execute = sf1
    sql = verified_file(base / "sql/main/global" / f"{query}.sql", digest).read_text()
    reference = execute(SETTINGS + sql.replace(FED + ".", "ref."), timeout=600)
    assert len(reference.splitlines()) == rows
    for iteration in range(repeat):
        token = "citracer-trace:" + uuid.uuid4().hex
        result = execute(SETTINGS + f"SET citracer.trace_id='{token}';" + sql, timeout=600)
        assert result == reference
        drained(spool)
        net, = [e["network_observation"] for e in events(spool, token) if "network_observation" in e]
        endpoints, branches = net["endpoints"], net["fdw_branches"]
        assert net["coverage"]["status"] == "complete"
        assert len(endpoints) == 3 and len(branches) == 9
        assert len({e["socket_cookie"] for e in endpoints}) == 3
        assert net["total_bytes_received"] == sum(e["bytes_received"] for e in endpoints)
        if query == "q17":
            assert sum(b["rescan_count"] for b in branches) > 0
        for endpoint in sorted(endpoints, key=lambda e: e["bytes_received"]):
            cookie = endpoint["socket_cookie"]
            assert cookie is not None
            group = [b for b in branches if b["socket_cookie"] == cookie]
            assert len(group) == 3 and all(b["coverage"]["status"] == "complete" for b in group)
            amounts = sorted(b["bytes_received"] for b in group)
            print(query, iteration + 1, endpoint["bytes_received"], *amounts)
            assert min(amounts) > 0 and sum(amounts) == endpoint["bytes_received"]
