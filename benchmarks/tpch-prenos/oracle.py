"""Reference SQL runs on a single PostgreSQL instance, outside all trace windows."""

import json
import shlex
from common import D, GAC, assert_lock, mark, read, remote, sha, write
from heartbeat import heartbeat

REMOTE = """import json,sys,subprocess,time,tempfile
from pathlib import Path
sys.path.insert(0,'/opt/citracer-controller/src')
from citracer.control.execution import stream_query_result,canonical_result_evidence
import os
p=json.load(sys.stdin)
sql=p['sql'].strip().rstrip(';')
null='__tpch_ref_null__'
script="BEGIN READ ONLY; SET LOCAL statement_timeout='180s'; SET LOCAL work_mem='64MB'; SET LOCAL jit=off; SET LOCAL max_parallel_workers_per_gather=0; "+sql+'; COMMIT;'
cmd=['psql','-X','-w','-q','--csv','-v','ON_ERROR_STOP=1','-P','null='+null,'-d','analytics','-h','127.0.0.1','-U','postgres','-c',script]
with tempfile.TemporaryDirectory() as d:
 start=time.time()
 if os.environ.get('CITRACER_STREAM_RESULTS')=='1':
  path=Path(d)/'stderr'
  res=stream_query_result(cmd,stderr_path=path,started_at=start,timeout_seconds=190,trace_id='tpch-ref',sql=sql,declared_semantics='unordered_multiset',null_marker=null,result_description={'availability':'missing'})
  if res['status']!='complete': raise RuntimeError(path.read_text()[-800:])
 else:
  a=subprocess.run(cmd,capture_output=True,check=True,timeout=190)
  res=canonical_result_evidence(a.stdout,sql=sql,declared_semantics='unordered_multiset',null_marker=null,result_description={'availability':'missing'})
 print(json.dumps({**{k:res[k] for k in ('result_sha256','result_semantics','result_row_count','canonicalization_version')},'duration_s':time.time()-start}))
"""


def main():
    assert_lock()
    assert (D / "population.json").exists()
    requested = set()
    with heartbeat(D / "oracle") as beat:
        for step in read(D / "schedule.json"):
            tag = (step["phase"], step["q"])
            if tag in requested:
                continue
            requested.add(tag)
            p = D / "sql" / step["phase"] / "reference" / f"q{step['q']:02}.sql"
            assert sha(p) == step["oracle_sha256"]
            dest = D / "oracle" / step["phase"] / (p.stem + ".json")
            if dest.exists() and read(dest)["sql_sha256"] == sha(p):
                continue
            beat(operation="reference_query", step=step["id"], node=GAC)
            inside = (
                "set -a; . /etc/citracer-controller/controller.env; set +a; exec python3 -c "
                + shlex.quote(REMOTE)
            )
            out = json.loads(
                remote(
                    GAC,
                    "sudo -u citracer_controller sh -c " + shlex.quote(inside),
                    json.dumps({"sql": p.read_text()}).encode(),
                    timeout=220,
                )
            )
            write(dest, dict(**out, sql_sha256=sha(p)))
            print(tag, round(out["duration_s"], 2), out["result_row_count"], flush=True)
    mark("oracle", {"questions": len(requested)})


if __name__ == "__main__":
    (D / "oracle").mkdir(exist_ok=True)
    main()
