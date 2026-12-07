"""Fresh operational snapshot. All recorded configuration omits credentials."""

from concurrent.futures import ThreadPoolExecutor
import json
import shlex
import sys
from common import (
    D,
    GAC,
    TAG,
    assert_lock,
    config,
    controller,
    mark,
    read,
    remote,
    sha,
    sql,
    write,
)


def capture():
    _, _, hosts = config()

    def node(name):
        peers = sorted(
            {i["private_ip"] for i in hosts.values()} - {hosts[name]["private_ip"]}
        )
        route_cmd = "; ".join("ip -j route get " + shlex.quote(p) for p in peers)
        routes = [
            json.loads(line)[0]
            for line in remote(name, route_cmd).decode().splitlines()
        ]
        devs = sorted({r["dev"] for r in routes})
        net = {}
        for dev in devs:
            out = (
                remote(
                    name,
                    "set -e; "
                    + "; ".join(
                        f"tc -d {typ} show dev {shlex.quote(dev)} {suffix}"
                        for typ, suffix in [
                            ("qdisc", ""),
                            ("class", ""),
                            ("filter", "root"),
                            ("filter", "ingress"),
                            ("filter", "egress"),
                        ]
                    ),
                )
                .decode()
                .splitlines()
            )
            net[dev] = out
            if any("netem" in json.dumps(v) for v in net[dev]):
                raise RuntimeError(f"Unexpected netem on {name}")
        db = json.loads(
            sql(
                name,
                """SELECT json_build_object('db',current_database(),'user',current_user,'extensions',(SELECT json_object_agg(extname,extversion) FROM pg_extension),'settings',(SELECT json_object_agg(name,setting) FROM pg_settings WHERE name IN ('server_version','work_mem','jit','hash_mem_multiplier','max_parallel_workers_per_gather','shared_preload_libraries','enable_partitionwise_join','enable_partitionwise_aggregate','citus.shard_count','track_io_timing','citracer.enabled','citracer.queue_slots','citracer.capture_buffers','citracer.capture_timing','citracer.capture_tcp_info')),'overrides',(SELECT coalesce(json_agg(md5(s::text) ORDER BY setdatabase,setrole),'[]') FROM pg_db_role_setting s),'namespaces',(SELECT json_agg(nspname ORDER BY nspname) FROM pg_namespace WHERE nspname NOT LIKE 'pg_temp_%' AND nspname NOT LIKE 'pg_toast_temp_%'),'fdw',(SELECT coalesce(json_agg(srvname ORDER BY srvname),'[]') FROM pg_foreign_server),'maps',(SELECT coalesce(json_agg(md5(m::text) ORDER BY umserver,umuser),'[]') FROM pg_user_mapping m),'other_active',(SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND state='active' AND pid<>pg_backend_pid()))""",
            )
        )
        mem = (
            remote(
                name,
                "df -Pm /var/lib/postgresql | tail -1; sha256sum /usr/lib/postgresql/18/lib/citracer_pg.so",
            )
            .decode()
            .splitlines()
        )
        return name, {
            "db": db,
            "routes": [
                {k: r.get(k) for k in ("dst", "dev", "gateway", "prefsrc")}
                for r in routes
            ],
            "net": net,
            "free_mb": int(mem[0].split()[3]),
            "extension_sha": mem[1].split()[0],
        }

    with ThreadPoolExecutor(max_workers=10) as ex:
        return dict(ex.map(node, sorted(hosts)))


def stable(allnodes, include_campaign=True):
    obj = json.loads(json.dumps(allnodes))
    for n in obj.values():
        n.pop("free_mb")
        n["db"].pop("other_active")
        if not include_campaign:
            n["db"]["namespaces"] = [
                s for s in n["db"]["namespaces"] if not s.startswith(TAG)
            ]
    return obj


if __name__ == "__main__":
    phase = sys.argv[1]
    assert_lock()
    out = D / (phase + ".json")
    actual = capture()
    if phase == "initial" and out.exists():
        raise RuntimeError("Original checkpoint already exists")
    write(out, actual)
    if phase == "initial":
        assert all(
            not any(v.startswith(TAG) for v in x["db"]["namespaces"])
            and not x["db"]["other_active"]
            for x in actual.values()
        )
        k, t, h = config()
        with controller(k, h[GAC], t) as api:
            system = api("/v1/system?targets=true")
            queue = api("/v1/runs?limit=500")["runs"]
            write(
                D / "controller-initial.json",
                {
                    "server_id": system["server_id"],
                    "targets": system["targets"],
                    "active": [
                        r["run_id"]
                        for r in queue
                        if r["status"] in ("running", "queued")
                    ],
                },
            )
        assert not read(D / "controller-initial.json")["active"]
    else:
        expected = stable(read(D / "initial.json"), phase == "restored")
        observed = stable(actual, phase == "restored")
        if observed != expected:
            raise RuntimeError("Snapshot drift, inspect " + str(out))
    mark(phase, {"nodes": len(actual), "file": out.name, "sha256": sha(out)})
    print(phase, len(actual), flush=True)
