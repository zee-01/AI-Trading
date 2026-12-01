"""Read-only prospective research. No orders, eligibility approvals or model promotion."""
import csv, json, os, math, sqlite3, time, argparse, html
from pathlib import Path
from datetime import datetime, timedelta, time as clock, timezone
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import requests
import autonomous_research_controller as engine
from restore_research_history import get as get_bars

ROOT = Path(__file__).resolve().parent
BASE = ROOT / 'data/continuous_learning'
OUT = ROOT / 'results/continuous_learning'
NY = ZoneInfo('America/New_York')
FIELDS = ['date','ticker','open','high','low','close','volume']
# Frozen challenger configurations; not approved strategies.
CONFIGS = {
    'LGBM5': dict(model='lgbm', h=5, features='momentum', leaves=15, lookback=60, penalty=.05, train_window=504),
    'LGBM20': dict(model='lgbm', h=20, features='momentum', leaves=15, lookback=60, penalty=.05, train_window=504),
    'Momentum40': dict(model='momentum', h=40, features='all', leaves=7, lookback=60, penalty=0., train_window=252),
}

def end_date(now):
    local=now.astimezone(NY)
    d=local.date()
    if local.time()<clock(16,30): d-=timedelta(days=1)
    return d

def download(target, now):
    key=os.environ.get('AI_ALPACA_KEY','').strip(); secret=os.environ.get('AI_ALPACA_SECRET','').strip()
    if not key or not secret: raise RuntimeError('Run through run_continuous_learning.ps1 after configuring credentials.')
    manifest=json.loads((ROOT/'data/alpaca/research_history/manifest.json').read_text(encoding='utf-8'))
    symbols=sorted(set(manifest['symbols'])|{'SPY'})
    end=end_date(now); start=end-timedelta(days=1000)
    # Re-fetch consistently split-adjusted history, rather than splice incompatible split bases.
    tmp=target.with_suffix('.tmp'); covered=set(); spy=set(); count=0
    with requests.Session() as session, tmp.open('w',encoding='utf-8',newline='') as f:
        session.headers.update({'APCA-API-KEY-ID':key,'APCA-API-SECRET-KEY':secret})
        w=csv.writer(f); w.writerow(FIELDS)
        for i in range(0,len(symbols),25):
            batch=symbols[i:i+25]; seen=set(); tokens=set()
            params=dict(symbols=','.join(batch),timeframe='1Day',start=start.isoformat(),end=min(datetime.combine(end,clock(23,59,59),tzinfo=NY),now-timedelta(minutes=20)).isoformat(),feed='sip',adjustment='split',asof='-',limit=10000,sort='asc')
            while True:
                payload=get_bars(session,params)
                for ticker,bars in (payload.get('bars') or {}).items():
                    if ticker not in batch: raise ValueError('Unexpected ticker')
                    for b in bars:
                        d=datetime.fromisoformat(b['t'].replace('Z','+00:00')).astimezone(NY).date()
                        o,h,l,c,v=[b[k] for k in ('o','h','l','c','v')]
                        if not start<=d<=end or not all(math.isfinite(x) for x in (o,h,l,c,v)) or min(o,h,l,c)<=0 or v<0 or h<max(o,l,c) or l>min(o,h,c): raise ValueError('Invalid daily bar')
                        identity=(ticker,d)
                        if identity in seen: raise ValueError('Duplicate daily bar')
                        seen.add(identity); covered.add(ticker); count+=1
                        if ticker=='SPY': spy.add(d)
                        w.writerow([d.isoformat(),ticker,o,h,l,c,v])
                token=payload.get('next_page_token')
                if not token: break
                if token in tokens: raise ValueError('Repeated pagination token')
                tokens.add(token); params['page_token']=token
            if i%250==0 or i+25>=len(symbols): print(f'Data: {min(i+25,len(symbols))}/{len(symbols)} symbols',flush=True)
            time.sleep(.5)
    if len(spy)<620 or len(covered)<.95*len(symbols): raise RuntimeError('Incomplete snapshot; previous snapshot preserved')
    if (end-max(spy)).days>4: raise RuntimeError('Stale benchmark data; snapshot not published')
    tmp.replace(target)
    print(f'Snapshot: {count:,} bars, {len(covered):,} symbols, latest {max(spy)}',flush=True)

SCHEMA='''CREATE TABLE IF NOT EXISTS forecasts(
 model TEXT NOT NULL, signal TEXT NOT NULL, ticker TEXT NOT NULL, horizon INTEGER NOT NULL,
 created_utc TEXT NOT NULL, score REAL NOT NULL, predicted REAL, top_pick INTEGER NOT NULL,
 gate INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PENDING', entry_date TEXT, exit_date TEXT,
 actual REAL, benchmark REAL, PRIMARY KEY(model,signal,ticker));'''

def settle(db,data):
    dates,names,c,o,X,elig,sc,so,gate=data
    di={str(d.date()):i for i,d in enumerate(dates)}; ni={t:i for i,t in enumerate(names)}
    rows=db.execute("SELECT model,signal,ticker,horizon,created_utc FROM forecasts WHERE status='PENDING'").fetchall()
    updates=[]
    for model,signal,ticker,h,created in rows:
        t=di.get(signal); j=ni.get(ticker)
        if t is None:
            if signal<str(dates[0].date()): updates.append(('UNRESOLVED',None,None,None,None,model,signal,ticker))
            continue
        if t+h>=len(dates): continue
        entry=dates[t+1].date(); exit=dates[t+h].date()
        entry_time=datetime.combine(entry,clock(9,30),tzinfo=NY)
        if datetime.fromisoformat(created)>=entry_time:
            status='LATE'; actual=benchmark=None
        elif j is None or not np.isfinite(o[t+1,j]) or not np.isfinite(c[t+h,j]) or o[t+1,j]<=0:
            status='UNRESOLVED'; actual=benchmark=None
        else:
            # Do not silently treat discontinuities as profits or losses.
            prev=c[t:t+h,j]; closes=c[t+1:t+h+1,j]; opens=o[t+1:t+h+1,j]
            r=closes/prev-1; ov=opens/prev-1
            if not (np.isfinite(r).all() and np.isfinite(ov).all() and ((r>-1/3)&(r<.5)&(ov>-1/3)&(ov<.5)).all()):
                status='UNRESOLVED'; actual=benchmark=None
            else:
                status='MATURED'; actual=float(c[t+h,j]/o[t+1,j]*(1-engine.COST/2)/(1+engine.COST/2)-1)
                benchmark=float(sc[t+h]/so[t+1]*(1-engine.COST/2)/(1+engine.COST/2)-1)
        updates.append((status,str(entry),str(exit),actual,benchmark,model,signal,ticker))
    db.executemany('UPDATE forecasts SET status=?,entry_date=?,exit_date=?,actual=?,benchmark=? WHERE model=? AND signal=? AND ticker=?',updates); db.commit()
    print('Newly resolved forecast records:',len(updates),flush=True)

def predict(db,data):
    dates,names,c,o,X,elig,sc,so,gate=data
    t=len(dates)-1; signal=str(dates[t].date())
    # Never create historical pseudo-forecasts on startup.
    if signal<'2026-12-01':
        print('Latest session predates prospective start; no new predictions.'); return
    for model,p in CONFIGS.items():
        if db.execute('SELECT 1 FROM forecasts WHERE model=? AND signal=? LIMIT 1',(model,signal)).fetchone():
            print(model,signal,'already recorded'); continue
        y=engine.labels(c,o,p['h'])
        scores,preds=engine.fit_predict(p,X,elig,y,t,np.array([t]),np.random.default_rng(42))
        pool=np.flatnonzero(elig[t]&np.isfinite(scores[0]))
        if not len(pool): print(model,'no eligible research candidates'); continue
        top=set(pool[np.argsort(-scores[0,pool],kind='stable')[:10]].tolist())
        created=datetime.now(timezone.utc).isoformat()
        records=[(model,signal,names[j],p['h'],created,float(scores[0,j]),None if preds is None else float(preds[0,j]),int(j in top),int(gate[t])) for j in pool]
        with db:
            db.executemany('INSERT INTO forecasts(model,signal,ticker,horizon,created_utc,score,predicted,top_pick,gate) VALUES(?,?,?,?,?,?,?,?,?)',records)
        print(model,signal,'forecasts:',len(records),'market gate:',bool(gate[t]),flush=True)
        del y,scores,preds

def report(db):
    frame=pd.read_sql_query('SELECT * FROM forecasts',db)
    rows=[]
    for model in CONFIGS:
        f=frame[frame.model==model]; m=f[f.status=='MATURED']; selected=m[(m.top_pick==1)&(m.gate==1)]; picks=m[m.top_pick==1]
        a=selected.actual; neg=-a[a<0].sum(); pos=a[a>0].sum()
        error=m.dropna(subset=['predicted','actual'])
        rows.append(dict(model=model,forecasts=len(f),matured=len(m),pending=int((f.status=='PENDING').sum()),late=int((f.status=='LATE').sum()),unresolved=int((f.status=='UNRESOLVED').sum()),matured_top_picks=len(picks),gated_top_picks=len(a),mean_net_trade_pct=100*a.mean() if len(a) else None,win_rate_pct=100*(a>0).mean() if len(a) else None,profit_factor=pos/neg if len(a) and neg>0 else None,severe_loss_pct=100*(a<=-.1).mean() if len(a) else None,mean_excess_pp=100*(a-selected.benchmark).mean() if len(a) else None,all_candidate_mae_pp=100*(error.predicted-error.actual).abs().mean() if len(error) else None))
    table=pd.DataFrame(rows); OUT.mkdir(parents=True,exist_ok=True)
    table.to_csv(OUT/'forward_profitability.csv',index=False)
    heading='Prospective research — not a portfolio or Sharia approval'
    body=table.to_html(index=False,na_rep='Pending / N/A',float_format=lambda v:f'{v:.3f}',escape=True)
    (OUT/'forward_profitability.html').write_text('<!doctype html><meta charset="utf-8"><title>'+heading+'</title><style>body{font:16px system-ui;margin:32px;color:#172b40}table{border-collapse:collapse;font-size:13px}th,td{border:1px solid #cbd5e1;padding:8px}th{background:#e5edf5}</style><h1>'+heading+'</h1><p>Updated '+html.escape(datetime.now(timezone.utc).isoformat())+'</p><p>Per-trade returns after assumed 1% round-trip cost. Overlapping forecasts are not compounded into a portfolio. Missing or late outcomes excluded and counted. USD price returns; no FX or dividends. All trade permissions blocked.</p>'+body,encoding='utf-8')
    print(table.to_string(index=False),flush=True)

def main():
    p=argparse.ArgumentParser();p.add_argument('--offline',action='store_true');p.add_argument('--report-only',action='store_true');a=p.parse_args()
    BASE.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(BASE/'forecasts.sqlite3',timeout=30) as db:
        db.execute(SCHEMA); db.commit()
        if not a.report_only:
            target=BASE/'rolling_prices.csv'
            if not a.offline: download(target,datetime.now(timezone.utc))
            df=pd.read_csv(target,parse_dates=['date'],dtype={'ticker':str},keep_default_na=False)
            data=engine.prepare(df); del df
            settle(db,data);predict(db,data)
        report(db)
    print('CONTINUOUS LEARNING CYCLE COMPLETE — research only; no fills or promotion.',flush=True)

if __name__=='__main__': main()
