"""Synthetic tests only; temporary files, no project writes or network."""
import tempfile, sqlite3, json
from contextlib import closing
from pathlib import Path
import numpy as np
import pandas as pd
import adaptive_research_v6 as v

def fixture():
    rng=np.random.default_rng(19);n=800;k=24;dates=pd.bdate_range('2018-01-01',periods=n);names=['SPY']+[f'T{i:02}' for i in range(k)]
    c=50*np.exp(np.cumsum(rng.normal(.001,.025,(n,len(names))),axis=0));o=c*np.exp(rng.normal(0,.003,c.shape));hi=np.maximum(c,o)*1.01;lo=np.minimum(c,o)*.99
    return pd.DataFrame(dict(date=np.repeat(dates,len(names)),ticker=np.tile(names,n),open=o.ravel(),high=hi.ravel(),low=lo.ravel(),close=c.ravel(),volume=rng.integers(1_000_000,2_000_000,c.size)))

def main():
    assert np.isclose(v.ratio(1.,100.,'legacy_1pct'),.995/1.005)
    assert v.ratio(0.,100.,'stress_2pct')==0
    nav=1.2**(np.arange(361)/5);w=v.periods(nav,5);assert w['count']==72 and np.isclose(w['geometric'],.2)
    assert v.periods(np.ones(361),21)['count']==17
    df=fixture();data=v.prepare(df);cut=data[0][749];short=v.prepare(df[df.date<=cut]);assert np.allclose(data[4][:750],short[4],equal_nan=True);assert np.array_equal(data[5][:750],short[5])
    folds=[(320,439),(440,559),(560,679)]
    for model in ['breakout','ridge','extra_trees','extreme_classifier']:
        p=v.config('weekly',model,3,gate=False,event=.05);obj,m=v.evaluate(p,data,folds);assert m['gbp_estimate']['trades']>0 and m['gbp_estimate']['weekly']['count']==72 and m['gbp_estimate']['monthly']['count']==17
        assert m['usd_estimate']['net']>=m['gbp_estimate']['net']>=m['legacy_1pct']['net']>=m['stress_2pct']['net']
    # Cash-only case is flat; no future bars used for ranking.
    d=list(data);d[5]=np.zeros_like(d[5]);_,m=v.evaluate(v.config('weekly','breakout',5),d,folds);assert m['gbp_estimate']['net']==0 and m['gbp_estimate']['trades']==0
    rows=[];rng=np.random.default_rng(1)
    for i in range(30):
        p,arm=v.propose('weekly',rows,rng);assert p['h'] in v.H['weekly'] and p['positions']<=10;assert v.dump(p) not in {r[0] for r in rows};rows.append((v.dump(p),'COMPLETE',float(i)))
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);src=root/'prices.csv';df.to_csv(src,index=False)
        with closing(sqlite3.connect(root/'test.db')) as db:
            db.executescript(v.SCHEMA);ds=v.run(src,db,root/'reports',2,5);assert v.run(src,db,root/'reports',2,5)==ds
            assert db.execute('SELECT COUNT(*) FROM experiments').fetchone()[0]==4
            s=json.loads((root/'reports'/'summary.json').read_text());assert s['completed']==4 and s['promotion']=='BLOCKED' and len(s['leaders'])==2
    print('V6 SELF TEST PASSED: causal features, period counts, fee ordering, cash accounting, ML, unique proposals, persistence and reports.')
if __name__=='__main__':main()
