"""Izvršava se na GAC-u kao citracer_controller. Poziva instaliranu funkciju kontrolera
PsqlQueryExecutor.execute, dakle isti psql, isti sat i istu obradu odgovora.
Jedina razlika: sesija nema oznaku po kojoj ekstenzija snima upit."""
import base64, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, "/opt/citracer-controller/src")
from citracer.control import execution as E
from citracer.control.config import load_controller_config

a = json.loads(base64.b64decode(sys.argv[1]))
izvorni = E.session_sql
def bez_oznake(sql, *, trace_id, **k):
    l = izvorni(sql, trace_id=trace_id, **k).split("\n")
    assert l[0].startswith("SET application_name = 'citracer-trace:") and l[2].startswith("SET citracer.trace_id = '")
    l[0] = "SET application_name = 'bez-snimanja:%s';" % ("0" * 34)
    l[2] = "SET citracer.trace_id = '';"
    return "\n".join(l)
E.session_sql = bez_oznake
cfg = load_controller_config(Path("/etc/citracer-controller/controller.json"))
with tempfile.TemporaryDirectory() as t:
    t = Path(t); (t / "execution").mkdir()
    d = E.PsqlQueryExecutor(max_result_bytes=cfg.max_result_bytes).execute(
        cfg.target("gac"), a["sql"], a["oznaka"], t, timeout_seconds=float(a["rok_s"]))
    d["odgovor"] = (t / "execution/result.csv").read_text()
    d["sesija"] = (t / "execution/session.sql").read_text()
    d["stderr"] = (t / "execution/stderr.log").read_text()[-800:]
print(json.dumps(d))
