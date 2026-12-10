"""V5: autonomous, offline development research and prospective shadow forecasts.
No broker orders, approvals, credential storage or portfolio writes. Requires V4 modules.
"""
import argparse, hashlib, json, math, sqlite3, time, os
from collections import OrderedDict, defaultdict
from contextlib import closing
from pathlib import Path
from datetime import datetime, timedelta, timezone, time as clock
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd
import adaptive_technical_research as v4
import adaptive_exit_research as v3
import adaptive_research as v2
import autonomous_research_controller as base

ROOT=Path(__file__).resolve().parent
ARMS=('refine','features','model','risk','explore')
# Buy/sell proportional friction; USD per share levy on sale, illustrative, not a verified tariff.
COSTS={'usd_estimate':(.001,.0010206,.000195), 'gbp_estimate':(.0025,.0025206,.000195),
       'legacy_1pct':(.005,.005,0.),'stress_1_5pct':(.0075,.0075,0.),'stress_2pct':(.01,.01,0.)}
LEADER=v4.canonical(v3.canonical(v3.LEADER,0.,0.,'fixed'))
NY=ZoneInfo('America/New_York')

def dump(x):return json.dumps(x,sort_keys=True,allow_nan=False,separators=(',',':'))
def key(p):return v2.key(v4.canonical(p))
def ident(p):return hashlib.sha256(key(p).encode()).hexdigest()[:20]
def ro(path):return sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=10)
def atomic(path,text):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(text,encoding='utf-8');tmp.replace(path)

def load(source):
    before=source.stat();df=pd.read_csv(source,parse_dates=['date'],dtype={'ticker':str},keep_default_na=False)
    after=source.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise RuntimeError('Price file changed during read')
    data=base.prepare(df); dates,names=data[:2]
    def wide(col):return df.pivot(index='date',columns='ticker',values=col).reindex(index=dates,columns=names).to_numpy(dtype='float32')
    return data,wide('high'),wide('low'),wide('volume')

def cost_ratio(gross,entry,scenario):
    buy,sell,per_share=COSTS[scenario]
    # Gross is exit price / entry price. Costs charged only on actual allocated cash.
    # Missing/zero exit is total-loss stress, with no fictitious sale fee.
    return np.maximum(0.,(gross*(1-sell)-np.where(gross>0,per_share/entry,0.))/(1+buy))

def replay(details,data,folds,p,scenario,indices=None):
    dates,names,c,o,X,elig,sc,so,gate=data;h=p['h']
    di,ni=indices if indices is not None else ({str(x.date()):i for i,x in enumerate(dates)},{x:i for i,x in enumerate(names)})
    grouped=defaultdict(list)
    for r in details:grouped[di[r['signal_date']]].append(r)
    nav=bench=1.;path=[1.];foldout=[];n=bad=missing=0
    for start,end in folds:
        initial=nav;b0=bench;cnt=0
        for t in range(start,end-h+1,h):
            d=grouped.get(t,[])
            if not d:continue
            j=np.array([ni[r['ticker']] for r in d]);off=np.array([r['holding_days'] for r in d]);entry=o[t+1,j].astype('float64')
            # Invert V4's exact legacy fee factor; exit decisions and selected stocks are held fixed.
            gross=np.array([1+r['net_return'] for r in d])*(1+base.COST/2)/(1-base.COST/2)
            terminal=cost_ratio(gross,entry,scenario);buy=COSTS[scenario][0];exposure=len(d)*base.ALLOC
            if len(d)>base.N_POS or exposure>.2500001:raise ValueError('Exposure limit')
            a,b=nav,bench
            for k in range(1,h+1):
                val=np.where(off<=k,terminal,c[t+k,j]/entry/(1+buy))
                if not np.isfinite(val).all():raise ValueError('Invalid marks')
                nav=a*(1-exposure+base.ALLOC*float(val.sum()))
                bval=sc[t+k]/so[t+1]/(1+buy) if k<h else float(cost_ratio(sc[t+k]/so[t+1],so[t+1],scenario))
                bench=b*(1-exposure+exposure*bval);path.append(nav)
            n+=len(d);cnt+=len(d);bad+=int((terminal<=.9).sum());missing+=sum(r['exit_missing'] for r in d)
        foldout.append({'net':nav/initial-1,'benchmark':bench/b0-1,'trades':cnt})
    a=np.asarray(path);dd=float(np.max(1-a/np.maximum.accumulate(a)))
    growth=math.log(max(nav,1e-12))/len(folds)
    return dict(net=nav-1,benchmark=bench-1,drawdown=dd,trades=n,severe=bad,missing=missing,folds=foldout,
                objective=growth-.5*dd-.05*bad/max(n,1) if n else -1.)

def evaluate(p,data,hi,lo,folds,bank,cache,indices=None):
    if base.COST!=.01 or v3.COST!=.01 or base.ALLOC!=.025 or base.N_POS!=10:raise RuntimeError('Unexpected V4 safety settings')
    legacy,details=v4.evaluate(p,data,hi,lo,folds,cache,bank)
    metrics={s:replay(details,data,folds,p,s,indices) for s in COSTS}
    if not math.isclose(metrics['legacy_1pct']['net'],v2.compound(legacy['folds'],'net'),abs_tol=1e-8):raise RuntimeError('Legacy return parity failed')
    # Fixed, cost-robust development objective; not allowed to optimise fee assumptions.
    objective=.5*metrics['gbp_estimate']['objective']+.3*metrics['legacy_1pct']['objective']+.2*metrics['stress_2pct']['objective']
    diag=v4.diagnose(p,details,bank)
    return objective,metrics,details,diag

SCHEMA='''CREATE TABLE IF NOT EXISTS experiments(dataset TEXT,config TEXT,arm TEXT,parent TEXT,parent_score REAL,status TEXT,objective REAL,metrics TEXT,trades TEXT,diagnostics TEXT,reward REAL,error TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(dataset,config));
CREATE TABLE IF NOT EXISTS validation(dataset TEXT PRIMARY KEY,configs TEXT NOT NULL,status TEXT NOT NULL,results TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS forecasts(config_id TEXT,config TEXT,signal TEXT,ticker TEXT,created_utc TEXT,score REAL,prediction REAL,top_pick INTEGER,gate INTEGER,status TEXT DEFAULT 'PENDING',actual REAL,benchmark REAL,exit_date TEXT,PRIMARY KEY(config_id,signal,ticker));'''

def historical_priors(source_hash,root=ROOT):
    found=[];seen=set()
    for folder in ('adaptive_technical_research','adaptive_exit_research','adaptive_research','autonomous_research'):
        path=root/'data'/folder/'experiments.sqlite3'
        if not path.exists():continue
        with closing(ro(path)) as db:
            rows=db.execute("SELECT config,objective FROM experiments WHERE status='COMPLETE' AND dataset LIKE ? ORDER BY objective DESC LIMIT 10",('%:'+source_hash,)).fetchall()
        for raw,score in rows:
            try:p=v4.canonical(json.loads(raw));k=key(p)
            except (ValueError,TypeError,KeyError):continue
            if k not in seen:found.append(p);seen.add(k)
    return found

def previous_keys(source_hash,root=ROOT):
    """Avoid accidental repeats from previous generations on the same price dataset."""
    used=set()
    for folder in ('adaptive_technical_research','adaptive_exit_research','adaptive_research','autonomous_research'):
        path=root/'data'/folder/'experiments.sqlite3'
        if not path.exists():continue
        with closing(ro(path)) as db:
            for raw, in db.execute("SELECT config FROM experiments WHERE status IN ('COMPLETE','FAILED') AND dataset LIKE ?",('%:'+source_hash,)):
                try:used.add(key(json.loads(raw)))
                except (ValueError,TypeError,KeyError):continue
    return used

def arm_choice(rows,rng,feedback=None):
    stats={a:[] for a in ARMS}
    for a,r in rows:
        if a in stats and r is not None:stats[a].append(r)
    # Keep a permanent exploration floor, regardless of earlier failures.
    if rng.random()<.20:return ARMS[int(rng.integers(len(ARMS)))]
    total=sum(map(len,stats.values()))
    if any(not x for x in stats.values()):return next(a for a,x in stats.items() if not x)
    return max(ARMS,key=lambda a:float(np.mean(stats[a]))+.35*math.sqrt(math.log(total+1)/len(stats[a])))

def propose(arm,rng,parents,used,weak,feedback):
    pick=lambda s:s[int(rng.integers(len(s)))]
    for _ in range(400):
        p=dict(pick(parents[:8]) if parents else LEADER);parent=key(p)
        p['indicators']=list(p['indicators']);p['formulas']=list(p['formulas']);p['extra']=list(p['extra'])
        if arm=='explore':
            q=v4.propose(rng,[],used,True,feedback,weak)
            if q is not None:return q,None
        elif arm=='features':
            action=pick(['add','remove','formula','group','base_interaction'])
            if p['model'] in ('momentum','reversal'):p['model']='extra_trees'
            if action=='add':p['indicators']=(p['indicators']+[pick(v4.LIB)])[-4:]
            elif action=='remove':
                pool=[k for k in ('indicators','formulas','extra') if p[k]]
                if pool:
                    k=pick(pool);p[k].remove(pick(p[k]))
            elif action=='formula':
                pool=list(base.FEATURES)+p['indicators'];a=pick([x for x in weak if x in pool] or pool);b=pick([x for x in pool if x!=a]);p['formulas']=(p['formulas']+['|'.join([pick(v2.OPS),*sorted([a,b])])])[-3:]
            elif action=='base_interaction':p['extra']=(p['extra']+[pick(v2.EXPRESSIONS)])[-3:]
            else:p['features']=pick(list(base.GROUPS))
        elif arm=='model':
            p['model']=pick(['extra_trees','ridge','lgbm','momentum','reversal']);p['features']=pick(list(base.GROUPS))
        elif arm=='risk':
            k=pick(['sl','tp','penalty','h','training']);options={'sl':v3.STOPS,'tp':v3.TARGETS,'penalty':[0.,.025,.05,.075,.1,.15,.2,.3],'h':v4.HORIZONS,'training':['fixed','exit']};p[k]=pick(options[k])
            if k=='h' and feedback and rng.random()<.4:p[k]=max(feedback,key=lambda h:feedback[h]['mae'])
        else:
            k=pick(['h','train_window','leaves','trees','alpha','lookback']);p[k]=pick({'h':v4.HORIZONS,'train_window':[252,378,504,630,756,1008],'leaves':[7,15,23,31,47,63],'trees':[80,100,150,200],'alpha':[10.,30.,100.,300.,1000.],'lookback':[5,20,60,120]}[k])
        p=v4.canonical(p)
        if key(p) not in used:return p,parent
    return None,None

def feedback(db):
    # Aggregate by distinct signal cohorts, not thousands of correlated stocks.
    rows=db.execute("SELECT config,signal,AVG(ABS(prediction-actual)) FROM forecasts WHERE status='MATURED' AND prediction IS NOT NULL GROUP BY config,signal").fetchall()
    groups=defaultdict(dict)
    for cfg,day,mae in rows:
        p=json.loads(cfg);h=p['h']
        if p['training']=='fixed' and (p['sl'] or p['tp']):continue
        groups[h].setdefault(day,[]).append(mae)
    return {h:{'mae':float(np.mean([np.mean(v) for v in days.values()])), 'cohorts':len(days)} for h,days in groups.items() if len(days)>=5}

def report(db,ds,out):
    rows=[]
    for cfg,arm,status,obj,raw,reward,created in db.execute('SELECT config,arm,status,objective,metrics,reward,created FROM experiments WHERE dataset=? ORDER BY rowid',(ds,)):
        p=json.loads(cfg);r=dict(config_id=ident(p),arm=arm,status=status,objective=obj,reward=reward,model=p['model'],horizon=p['h'],created=created,config=cfg)
        if status=='COMPLETE':
            for s,m in json.loads(raw).items():
                for k in ('net','benchmark','drawdown','trades','severe','missing'):r[s+'_'+k]=m[k]*(100 if k in ('net','benchmark','drawdown') else 1)
        rows.append(r)
    frame=pd.DataFrame(rows);done=frame[frame.status=='COMPLETE'].sort_values('objective',ascending=False) if len(frame) else frame
    val=db.execute('SELECT status FROM validation WHERE dataset=?',(ds,)).fetchone()
    summary=dict(dataset=ds,completed=len(done),failed=sum(r['status']=='FAILED' for r in rows),best=None if done.empty else done.iloc[0].config_id,holdout_status=val[0] if val else 'RESERVED',promotion='BLOCKED',fees='Estimated USD price returns; FX conversion fee modelled, FX rates/dividends/rounding omitted')
    atomic(out/'experiment_progress.csv',frame.to_csv(index=False));atomic(out/'profitability_matrix_v5.csv',done.to_csv(index=False));atomic(out/'summary.json',dump(summary))
    atomic(out/'profitability_matrix_v5.html','<!doctype html><meta charset="utf-8"><h1>V5 development only - no promotion</h1><p>Cost estimates, not actual broker fills. USD price returns.</p>'+done.to_html(index=False,escape=True))
    print('V5 REPORT',summary,flush=True)

def holdout(db,ds,data,hi,lo,vol,fold,indices,threshold):
    record=db.execute('SELECT configs,status FROM validation WHERE dataset=?',(ds,)).fetchone()
    if record and record[1]=='COMPLETE':return
    if not record:
        # Do not re-open a holdout merely because the implementation version changed.
        if db.execute('SELECT 1 FROM validation WHERE dataset<>? LIMIT 1',(ds,)).fetchone():
            print('Holdout already reserved or used by another dataset/version',flush=True);return
        rows=db.execute("SELECT config FROM experiments WHERE dataset=? AND status='COMPLETE' ORDER BY objective DESC",(ds,)).fetchall()
        if len(rows)<threshold:return
        frozen=list(dict.fromkeys([key(LEADER),rows[0][0]]))
        db.execute('INSERT INTO validation(dataset,configs,status) VALUES(?,?,?)',(ds,dump(frozen),'FROZEN'));db.commit()
    else:frozen=json.loads(record[0])
    # Freeze candidates before reading holdout outcomes. Never feed these outcomes into search.
    bank=v4.Bank(data,hi,lo,vol,max(120,fold[0]-1008),fold[1]+1,limit=3);results=[]
    for cfg in frozen:
        p=json.loads(cfg);obj,m,d,diag=evaluate(p,data,hi,lo,[fold],bank,OrderedDict(),indices)
        results.append(dict(config_id=ident(p),config=p,metrics=m))
    db.execute("UPDATE validation SET status='COMPLETE',results=? WHERE dataset=?",(dump(results),ds));db.commit()
    print('V5 FROZEN HOLDOUT COMPLETE - research only',flush=True)

def run(source,db,out,trials,minutes,threshold):
    start=time.monotonic();source_hash=base.digest(source)
    dep=':'.join(base.digest(Path(x.__file__)) for x in (v4,v3,v2,base))
    ds='v5:'+hashlib.sha256((base.digest(Path(__file__))+dep+source_hash+str(threshold)).encode()).hexdigest()+':'+source_hash
    data,hi,lo,vol=load(source)
    if base.digest(source)!=source_hash:raise RuntimeError('Research source changed')
    dates,names=data[:2];n=len(dates)
    if n<750:raise ValueError('Need multi-year research history')
    end=n-121;folds=[(end-359+i*120,end-240+i*120) for i in range(3)]
    indices=({str(x.date()):i for i,x in enumerate(dates)},{x:i for i,x in enumerate(names)})
    bank=v4.Bank(data,hi,lo,vol,max(120,folds[0][0]-1008),end+1,limit=3);cache=OrderedDict()
    priors=historical_priors(source_hash);old_keys=previous_keys(source_hash);seeds=list(dict.fromkeys([key(LEADER),key(v4.canonical(v2.BASELINE))]+[key(p) for p in priors[:6]]))
    db.execute("UPDATE experiments SET status='FAILED',error='Interrupted before completion',reward=-1 WHERE dataset=? AND status='RUNNING'",(ds,));db.commit()
    print('V5 DEVELOPMENT |',len(priors),'historical leaders recovered |',len(old_keys),'previous configurations remembered |',n,'sessions | holdout reserved',flush=True)
    for i in range(trials):
        if i and time.monotonic()-start>minutes*60:break
        rows=db.execute('SELECT config,arm,status,objective,diagnostics,reward FROM experiments WHERE dataset=? ORDER BY rowid',(ds,)).fetchall();used={r[0] for r in rows};completed=sorted([r for r in rows if r[2]=='COMPLETE'],key=lambda r:r[3],reverse=True)
        parents=[json.loads(r[0]) for r in completed[:8]] or [LEADER]+priors[:7];weak=[a for r in completed[:5] for a,_ in json.loads(r[4] or '[]')];rng=np.random.default_rng(51023+len(rows)*97)
        seed=next((x for x in seeds if x not in used),None)
        if seed:p=json.loads(seed);arm='seed';parent=None
        else:
            arm=arm_choice([(r[1],r[5]) for r in rows],rng);p,parent=propose(arm,rng,parents,used|old_keys,weak,feedback(db))
        if p is None:break
        cfg=key(p);scores={r[0]:r[3] for r in completed};baseline=scores.get(parent,scores.get(key(LEADER),0.))
        db.execute('INSERT INTO experiments(dataset,config,arm,parent,parent_score,status) VALUES(?,?,?,?,?,?)',(ds,cfg,arm,parent,baseline,'RUNNING'));db.commit()
        try:
            obj,m,d,diag=evaluate(p,data,hi,lo,folds,bank,cache,indices);reward=float(np.clip((obj-baseline)*10,-1,1))
            db.execute("UPDATE experiments SET status='COMPLETE',objective=?,metrics=?,trades=?,diagnostics=?,reward=? WHERE dataset=? AND config=?",(obj,dump(m),dump(d),dump(diag),reward,ds,cfg));db.commit()
            print('V5 COMPLETE',arm,p['model'],p['h'],'GBP-estimate net %',round(100*m['gbp_estimate']['net'],3),'robust score',round(obj,5),flush=True)
        except Exception as e:
            db.execute("UPDATE experiments SET status='FAILED',error=?,reward=-1 WHERE dataset=? AND config=?",(type(e).__name__+': '+str(e),ds,cfg));db.commit();print('V5 FAILED',type(e).__name__,str(e),flush=True)
        report(db,ds,out)
    # Release cached feature/label arrays before holdout.
    del bank,cache
    holdout(db,ds,data,hi,lo,vol,(n-120,n-1),indices,threshold)
    v=db.execute('SELECT results FROM validation WHERE dataset=? AND status="COMPLETE"',(ds,)).fetchone()
    if v:atomic(out/'frozen_holdout.json',v[0])
    report(db,ds,out)
    return ds

def prospective_window(day,now):
    d=datetime.fromisoformat(day).date();local=now.astimezone(NY);next_day=d+timedelta(days=1)
    while next_day.weekday()>=5:next_day+=timedelta(days=1)
    return datetime.combine(d,clock(16,30),NY)<=local<datetime.combine(next_day,clock(9,30),NY)

def settle(db,data,hi,lo):
    dates,names,c,o,X,elig,sc,so,gate=data;di={str(d.date()):i for i,d in enumerate(dates)};ni={s:i for i,s in enumerate(names)}
    groups=defaultdict(list)
    for row in db.execute("SELECT config_id,config,signal,ticker,created_utc FROM forecasts WHERE status='PENDING'"):groups[(row[0],row[1],row[2])].append(row)
    updates=[]
    for (cid,cfg,day),rows in groups.items():
        p=json.loads(cfg);h=p['h'];t=di.get(day)
        if t is None:
            if day<str(dates[0].date()):
                updates.extend(('UNRESOLVED',None,None,None,cid,day,r[3]) for r in rows)
            continue
        if t+h>=len(dates):continue
        exitday=str(dates[t+h].date());cut=datetime.combine(dates[t+1].date(),clock(9,30),NY)
        valid=[]
        for _,_,_,ticker,created in rows:
            if datetime.fromisoformat(created)>=cut:status='LATE'
            elif ticker not in ni:status='UNRESOLVED'
            else:
                j=ni[ticker];prev=c[t:t+h,j];r=c[t+1:t+h+1,j]/prev-1;ov=o[t+1:t+h+1,j]/prev-1
                status='MATURED' if np.isfinite(r).all() and np.isfinite(ov).all() and ((r>-1/3)&(r<.5)&(ov>-1/3)&(ov<.5)).all() else 'UNRESOLVED'
            if status=='MATURED':valid.append(ticker)
            else:updates.append((status,None,None,exitday,cid,day,ticker))
        if valid:
            j=np.array([ni[x] for x in valid]);ret,px,reason,offset,gap=v3.exits(c,o,hi,lo,np.full(len(j),t),j,h,p['sl'],p['tp']);entry=o[t+1,j]
            # Reference cost matches the prediction training label; cost scenarios reported separately in development.
            b=float(cost_ratio(sc[t+h]/so[t+1],so[t+1],'legacy_1pct')-1)
            for i,ticker in enumerate(valid):
                status='MATURED' if reason[i]!=3 and np.isfinite(ret[i]) else 'UNRESOLVED'
                updates.append((status,float(ret[i]) if status=='MATURED' else None,b if status=='MATURED' else None,str(dates[t+int(offset[i])].date()) if status=='MATURED' else exitday,cid,day,ticker))
    db.executemany('UPDATE forecasts SET status=?,actual=?,benchmark=?,exit_date=? WHERE config_id=? AND signal=? AND ticker=?',updates);db.commit()
    print('V5 resolved forecasts',len(updates),flush=True)

def forward(db,ds,source,out):
    if not source.exists():print('V5 forward skipped: rolling price snapshot missing',flush=True);return
    data,hi,lo,vol=load(source);dates,names,c,o,X,elig,sc,so,gate=data;t=len(dates)-1;day=str(dates[t].date());now=datetime.now(timezone.utc)
    settle(db,data,hi,lo)
    configs=[LEADER]
    if ds:
        row=db.execute('SELECT configs FROM validation WHERE dataset=?',(ds,)).fetchone()
        if row:configs=[json.loads(x) for x in json.loads(row[0])]
    # Only prospective signals after installation; stale prices never get backfilled as predictions.
    if prospective_window(day,now):
        bank=v4.Bank(data,hi,lo,vol,max(120,t-1008),t+1,limit=3)
        for p in configs:
            cid=ident(p)
            if db.execute('SELECT 1 FROM forecasts WHERE config_id=? AND signal=? LIMIT 1',(cid,day)).fetchone():continue
            token=(p['h'],p['sl'],p['tp']) if p['training']=='exit' else (p['h'],0.,0.)
            y=v3.labels(data,hi,lo,*token,[(t,t)])
            score,pred=v4.predict(p,X,elig,y,t,np.array([t]),np.random.default_rng(42),bank)
            pool=np.flatnonzero(elig[t]&np.isfinite(score[0]));top=set(pool[np.argsort(-score[0,pool],kind='stable')[:10]].tolist());created=datetime.now(timezone.utc)
            if not prospective_window(day,created):print('Prediction missed entry window; discarded',flush=True);continue
            rows=[(cid,key(p),day,names[j],created.isoformat(),float(score[0,j]),float(pred[0,j]) if pred is not None and np.isfinite(pred[0,j]) and not (p['training']=='fixed' and (p['sl'] or p['tp'])) else None,int(j in top),int(gate[t])) for j in pool]
            db.executemany('INSERT INTO forecasts(config_id,config,signal,ticker,created_utc,score,prediction,top_pick,gate) VALUES(?,?,?,?,?,?,?,?,?)',rows);db.commit();print('V5 shadow predictions',cid,day,len(rows),flush=True)
            del y,score,pred
    else:print('V5 no fresh prospective entry window for',day,flush=True)
    rows=db.execute("SELECT config_id,COUNT(*),COUNT(DISTINCT signal),SUM(status='MATURED'),SUM(status='PENDING'),SUM(status='LATE'),SUM(status='UNRESOLVED'),AVG(CASE WHEN status='MATURED' AND top_pick=1 AND gate=1 THEN actual END),AVG(CASE WHEN status='MATURED' THEN ABS(prediction-actual) END) FROM forecasts GROUP BY config_id").fetchall()
    frame=pd.DataFrame(rows,columns=['config_id','forecasts','signal_cohorts','matured','pending','late','unresolved','mean_gated_top_pick_net','mae']);atomic(out/'forward_profitability_v5.csv',frame.to_csv(index=False));print(frame.to_string(index=False),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,default=ROOT/'data/alpaca/research_history/daily_prices.csv');p.add_argument('--rolling',type=Path,default=ROOT/'data/continuous_learning/rolling_prices.csv');p.add_argument('--db',type=Path,default=ROOT/'data/adaptive_research_v5/experiments.sqlite3');p.add_argument('--out',type=Path,default=ROOT/'results/adaptive_research_v5');p.add_argument('--trials',type=int,default=5);p.add_argument('--minutes',type=float,default=25);p.add_argument('--freeze-after',type=int,default=30);p.add_argument('--forward-only',action='store_true');p.add_argument('--research-only',action='store_true');a=p.parse_args()
    if a.trials<1 or a.minutes<=0 or a.freeze_after<30:p.error('Positive limits and at least 30 trials before freeze required')
    if a.forward_only and a.research_only:p.error('Choose one mode')
    a.db.parent.mkdir(parents=True,exist_ok=True);a.out.mkdir(parents=True,exist_ok=True)
    # OS releases advisory SQLite lock on process termination. Separate lock DB prevents concurrent V5 workers.
    with closing(sqlite3.connect(a.db.with_name('worker_lock.sqlite3'),timeout=0)) as lock:
        lock.execute('BEGIN EXCLUSIVE')
        with closing(sqlite3.connect(a.db,timeout=15)) as db:
            db.executescript(SCHEMA);db.commit();ds=None
            if not a.forward_only:ds=run(a.source,db,a.out,a.trials,a.minutes,a.freeze_after)
            else:
                r=db.execute('SELECT dataset FROM experiments ORDER BY rowid DESC LIMIT 1').fetchone();ds=r[0] if r else None
            if not a.research_only:forward(db,ds,a.rolling,a.out)
    print('V5 CYCLE COMPLETE | research only | all trade permissions BLOCKED',flush=True)

if __name__=='__main__':main()
