"""Apply narrow PostgreSQL adaptations and qualify only actual SQL relations."""
import re
from pglast import parse_sql
from pglast.visitors import Visitor
from common import *


def query(q,seed):
    env={**os.environ,'DSS_QUERY':'queries','DSS_CONFIG':str(SOURCE)}
    raw=subprocess.check_output([str(SOURCE/'qgen'),'-r',str(seed),'-s','1',str(q)],cwd=SOURCE,env=env,text=True)
    s=re.sub(r'^--[^\n]*','',raw,flags=re.M)
    limit=re.search(r'^LIMIT\s+(-?\d+)\s*$',s,flags=re.M|re.I)
    if not limit: raise ValueError(('missing limit',q))
    s=s[:limit.start()].strip().rstrip(';')
    s=re.sub(r"(interval\s+'[^']+'\s+\w+)\s*\(\d+\)",r'\1',s,flags=re.I)
    if q==15:
        m=re.fullmatch(r'create view (revenue\d+)\s*(\([^)]*\)) as\s*(select.+?);\s*(select.+?);\s*drop view \1',s,flags=re.I|re.S)
        if not m: raise ValueError(s)
        s=f'WITH {m[1]} {m[2]} AS (\n{m[3]}\n)\n{m[4]}'
    if int(limit[1])>=0: s+='\nLIMIT '+limit[1]
    loc=[]
    class Tables(Visitor):
        def visit_RangeVar(self, ancestors, node):
            if node.relname in KEY: loc.append(node.location)
    tree=parse_sql(s); assert len(tree)==1
    Tables()(tree)
    assert loc
    def qualify(name):
        text=s
        for pos in sorted(set(loc),reverse=True): text=text[:pos]+name+'.'+text[pos:]
        assert len(parse_sql(text))==1
        return text+';\n'
    return {'reference':qualify(ORACLE),'global':qualify(FED),'raw':raw}


if __name__=='__main__':
    import random
    schedule=[]
    rng=random.Random(20261129)
    for phase,seed,qs in [('pilot',1973,[1,9,21]),('main',271828,list(range(1,23)))]:
        for q in qs:
            for kind,txt in query(q,seed).items():
                p=D/'sql'/phase/kind/f'q{q:02}.sql'; p.parent.mkdir(parents=True,exist_ok=True);p.write_text(txt)
        for rep in (range(1,2) if phase=='pilot' else range(1,3)):
            order=qs.copy()
            if phase=='main':rng.shuffle(order)
            for q in order:
                p=D/'sql'/phase/'global'/f'q{q:02}.sql'
                schedule.append(dict(id=f'{phase}-r{rep}-q{q:02}',phase=phase,q=q,rep=rep,seed=seed,sql=str(p.relative_to(D)),sha256=sha(p),oracle_sha256=sha(D/'sql'/phase/'reference'/p.name)))
    write(D/'schedule.json',schedule)
