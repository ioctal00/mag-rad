"""Jedno izvršenje: bez snimanja ili sa snimanjem."""
import base64, gzip, io, re, tarfile
from pomoc import *
SQLD = D / 'sql'
UPITI = {1: '1-regionalno-brojanje.sql', 2: '2-fdw-tok.sql', 3: '3-gac-obrada.sql', 4: '4-nekolocirano-spajanje.sql'}
ROK_S = 300
POLJA = ('started_at_unix', 'finished_at_unix', 'duration_ms', 'result_sha256', 'result_row_count')
tekst = lambda u: (SQLD / UPITI[u]).read_text()

def bez(u, oznaka):
    arg = base64.b64encode(json.dumps(dict(sql=tekst(u), oznaka=oznaka, rok_s=ROK_S)).encode()).decode()
    src = (HERE / 'bez_snimanja.py').read_text()
    inside = 'set -a; . /etc/citracer-controller/controller.env; set +a; exec python3 -c ' + shlex.quote(src) + ' ' + arg
    d = json.loads(remote(GAC, 'cd /tmp && sudo -u citracer_controller sh -c ' + shlex.quote(inside), timeout=ROK_S + 60))
    r = {k: d[k] for k in POLJA}; r.update(status=d['status'], odgovor=d['odgovor'], sesija=d['sesija'], stderr=d['stderr'])
    r['ispravno'] = d['status'] == 'complete'
    return r

def sa(api, u, oznaka, snapshot):
    t0 = time.monotonic()
    s = api('/v1/runs', dict(target_id='gac', label=oznaka, sql=tekst(u), timeout_seconds=ROK_S, dataset_snapshot_id=snapshot))
    rid = s['run_id']; gresaka = 0
    while s['status'] not in ('complete', 'failed', 'aborted'):
        try:
            s = api(f"/v1/runs/{rid}/wait?after_revision={s.get('revision', 0)}&timeout_seconds=20"); gresaka = 0
        except OSError:
            gresaka += 1
            if gresaka > 10: raise
            time.sleep(2)
    ex = s.get('execution') or {}
    r = {k: ex.get(k) for k in POLJA}
    r.update(run_id=rid, status=s['status'], greska=s.get('error'), upozorenja=s.get('warnings'), dokaz=s.get('evidence_status'),
             zahtjev_do_traga_ms=(time.monotonic() - t0) * 1000)
    return r

def preuzmi(r, folder):
    """Preuzima cijeli trag i provjerava ga (izvan mjerenja)."""
    rid = r['run_id']; assert re.fullmatch(r'[A-Za-z0-9_.-]+', rid)
    folder.mkdir(parents=True, exist_ok=True)
    tar = folder / (rid + '.tar.gz')
    raw = remote_bytes(GAC, f'tar -C /var/lib/citracer-controller/runs/{rid} -czf - .', timeout=600)
    (folder / 'djelimicno').write_bytes(raw); os.replace(folder / 'djelimicno', tar)
    def citaj(ar, ime):
        for x, f in (('./' + ime + '.gz', gzip.decompress), ('./' + ime, bytes)):
            if x in ar.getnames(): return f(ar.extractfile(x).read())
    with tarfile.open(tar) as ar:
        tr, bu = citaj(ar, 'trace/trace-document.json'), citaj(ar, 'source/collector-bundle.json')
        od = citaj(ar, 'execution/result.csv')
    r.update(arhiva=tar.name, arhiva_sha256=sha(tar), arhiva_B=tar.stat().st_size, odgovor=od.decode() if od is not None else None)
    if tr and bu:
        v = json.loads(tr).get('validation', {}); b = json.loads(bu)
        q = [e.get('queue_status_delta', {}) for g in b['capture_diagnostics'].values() if isinstance(g, list) for e in g]
        r.update(valid=v.get('valid'), complete=v.get('complete'), problemi=v.get('issue_count'), kvalitet=b['instrumentation']['capture_quality']['status'],
                 redova_dijagnostike=len(q), gubitak=any(x.get('loss_observed') for x in q), odbaceno=sum(int(x.get('dropped', 0) or 0) for x in q))
    r['ispravno'] = bool(r['status'] == 'complete' and r.get('valid') and r.get('complete') and r['dokaz'] == 'complete' and r['kvalitet'] == 'complete'
                         and r['redova_dijagnostike'] == 7 and not r['gubitak'] and r['odbaceno'] == 0)
    return r
