"""Re-read content checksums and partition counts after all captures, before cleanup."""

import json
from concurrent.futures import ThreadPoolExecutor
from common import (
    COORDS,
    CUT,
    D,
    FED,
    REGIONS,
    SETTINGS,
    GAC,
    ORACLE,
    TAG,
    assert_lock,
    mark,
    read,
    sha,
    sql,
    write,
)
from load import audit_table


def main():
    assert_lock()
    assert (D / "checkpoint/main.json").is_file()

    def node(n):
        schema = ORACLE if n == GAC else TAG
        return n, {t: audit_table(n, schema, t) for t in CUT}

    with ThreadPoolExecutor(max_workers=4) as ex:
        observed = dict(ex.map(node, (GAC, *COORDS)))
    path = D / "population-after.json"
    write(path, observed)
    partitions = int(
        sql(
            GAC,
            f"SELECT count(*) FROM pg_inherits JOIN pg_class ON inhparent=oid WHERE relnamespace='{FED}'::regnamespace",
        )
    )
    if observed != read(D / "population.json") or partitions != 24:
        raise RuntimeError("Data or routing drift before restoration")
    grids = {}
    for n in COORDS:
        rows = json.loads(
            sql(
                n,
                f"""SELECT json_object_agg(t,stats) FROM (SELECT c.relname t,
          json_build_object('shards',count(DISTINCT s.shardid),'placements',count(p.placementid),
                            'worker_groups',count(DISTINCT p.groupid),'colocation_id',d.colocationid) stats
          FROM pg_dist_partition d JOIN pg_class c ON c.oid=d.logicalrelid
          JOIN pg_dist_shard s ON s.logicalrelid=c.oid JOIN pg_dist_placement p USING(shardid)
          WHERE c.relnamespace='{TAG}'::regnamespace GROUP BY c.relname,d.colocationid) per_table""",
            )
        )
        assert set(rows) == set(CUT)
        assert all(r["shards"] == 16 and r["worker_groups"] == 2 for r in rows.values())
        assert rows["lineitem"]["colocation_id"] == rows["orders"]["colocation_id"]
        assert rows["part"]["colocation_id"] == rows["partsupp"]["colocation_id"]
        grids[n] = rows
    write(D / "placements.json", grids)
    memory = {}
    for region, n in zip(REGIONS, COORDS):
        got = sql(
            GAC,
            f"""BEGIN; CREATE FOREIGN TABLE {FED}.postflight_mem_{region} (name text,setting text,unit text,source text) SERVER {region}_citus OPTIONS(schema_name 'pg_catalog',table_name 'pg_settings'); SELECT json_build_object('setting',setting,'unit',unit,'source',source) FROM {FED}.postflight_mem_{region} WHERE name='work_mem'; ROLLBACK;""",
        )
        vals = sql(
            n,
            """SELECT json_agg(json_build_object('success',success,'work_mem',result)) FROM run_command_on_workers($$SELECT current_setting('work_mem')$$)""",
        )
        memory[region] = {
            "postgres_fdw_login": json.loads(got),
            "worker_logins_from_citus": json.loads(vals),
        }
    mem = sql(
        GAC,
        f"BEGIN READ ONLY; SET LOCAL work_mem='{SETTINGS['work_mem']}'; SELECT current_setting('work_mem'); ROLLBACK;",
    )
    write(D / "work-mem-probes.json", {"gac_recreated_session": mem, "regions": memory})

    mark(
        "population-after",
        {
            "population_sha256": sha(path),
            "foreign_partitions": partitions,
            "all_table_digests_match": True,
        },
    )


if __name__ == "__main__":
    main()
