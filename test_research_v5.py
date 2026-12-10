"""Synthetic V5 tests only; never touches real experiment DBs or the network."""
import sqlite3, tempfile, json
from pathlib import Path
from datetime import datetime, timezone, timedelta
import numpy as np
import adaptive_research_v5 as v
from test_technical_research import fixture

def main():
    assert abs(float(v.cost_ratio(1.,100.,'legacy_1pct'))-(1-.005)/(1+.005))<1e-12
    assert v.cost_ratio(0.,100.,'gbp_estimate')==0
    assert v.prospective_window('2026-12-09',datetime(2026,12,10,1,0,tzinfo=timezone.utc))
    assert not v.prospective_window('2026-12-09',datetime(2026,12,10,15,0,tzinfo=timezone.utc))
    used={v.key(v.LEADER)};rng=np.random.default_rng(12)
    for arm in v.ARMS:
        for _ in range(10):
            p,parent=v.propose(arm,rng,[v.LEADER],used,['r60'],{});assert p is not None;assert v.key(p) not in used;used.add(v.key(p))
    with tempfile.TemporaryDirectory() as td:
        root=Path(td);src=root/'prices.csv';fixture()[0].to_csv(src,index=False)
        db=sqlite3.connect(root/'test.sqlite3');db.executescript(v.SCHEMA)
        ds=v.run(src,db,root/'reports',2,5,30)
        assert db.execute("SELECT COUNT(*) FROM experiments WHERE status='COMPLETE'").fetchone()[0]==2
        for raw, in db.execute('SELECT metrics FROM experiments'):
            m=json.loads(raw);assert m['usd_estimate']['net']>=m['gbp_estimate']['net']>=m['legacy_1pct']['net']>=m['stress_2pct']['net']
        assert v.run(src,db,root/'reports',1,5,30)==ds
        assert db.execute('SELECT COUNT(*) FROM experiments').fetchone()[0]==3
        data,hi,lo,vol=v.load(src);dates,names=data[:2];v.holdout(db,ds,data,hi,lo,vol,(680,799),None,2)
        frozen=db.execute('SELECT configs,results FROM validation').fetchone();v.holdout(db,ds,data,hi,lo,vol,(680,799),None,2);assert db.execute('SELECT configs,results FROM validation').fetchone()==frozen
        p=v.LEADER;day=str(dates[700].date());cid=v.ident(p);entry=dates[701].date();early=datetime.combine(entry,v.clock(8),v.NY).isoformat();late=datetime.combine(entry,v.clock(10),v.NY).isoformat()
        for ticker,created in [(names[0],early),(names[1],late)]:
            db.execute('INSERT INTO forecasts(config_id,config,signal,ticker,created_utc,score,prediction,top_pick,gate) VALUES(?,?,?,?,?,?,?,?,?)',(cid,v.key(p),day,ticker,created,.05,.05,1,1))
        db.commit();v.settle(db,data,hi,lo);status=dict(db.execute('SELECT ticker,status FROM forecasts'));assert status[names[0]]=='MATURED' and status[names[1]]=='LATE',status
        assert v.feedback(db)=={};db.close()
    print('V5 SELF TEST PASSED: costs, legacy parity, unique proposals, resume, frozen holdout, forecast timing and maturity.')
if __name__=='__main__':main()
