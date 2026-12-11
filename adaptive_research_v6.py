"""V6 short-horizon paper research. Offline only; no broker, orders or approvals."""
import argparse, hashlib, json, math, sqlite3, time
from contextlib import closing
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesRegressor, ExtraTreesClassifier
from sklearn.linear_model import Ridge

ROOT=Path(__file__).resolve().parent
COSTS={'usd_estimate':(.001,.0010206,.000195),'gbp_estimate':(.0025,.0025206,.000195),'legacy_1pct':(.005,.005,0.),'stress_1_5pct':(.0075,.0075,0.),'stress_2pct':(.01,.01,0.)}
H={'weekly':[1,2,3,5],'monthly':[3,5,7,10,15,20,21]}
MODELS=['breakout','volume','compression','reversal','ridge','extra_trees','extreme_classifier']
GROUPS={'all':list(range(15)),'breakout':[0,1,2,3,4,5,6,7,8,9,10,11],'risk':[0,2,4,5,6,7,8,9,12,13,14]}
SCHEMA='''CREATE TABLE IF NOT EXISTS experiments(dataset TEXT, config TEXT, lane TEXT, arm TEXT, status TEXT, objective REAL, metrics TEXT, error TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(dataset,config));'''

def dump(x):return json.dumps(x,sort_keys=True,allow_nan=False,separators=(',',':'))
def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda:f.read(2**20),b''):h.update(chunk)
    return h.hexdigest()
def atomic(path,txt):
    path.parent.mkdir(parents=True,exist_ok=True);tmp=path.with_suffix(path.suffix+'.tmp');tmp.write_text(txt,encoding='utf-8');tmp.replace(path)
def ratio(gross,entry,scenario):
    buy,sell,levy=COSTS[scenario];return np.maximum(0,(gross*(1-sell)-np.where(gross>0,levy/entry,0))/(1+buy))

def prepare(df):
    cols=['open','high','low','close','volume'];px=cols[:4]
    if df.duplicated(['date','ticker']).any() or df[['date','ticker']].isna().any().any() or (df.ticker=='').any():raise ValueError('Invalid or duplicate ticker/date')
    if not np.isfinite(df[cols].to_numpy()).all() or (df[px]<=0).any().any() or (df.volume<0).any() or (df.high<df[['open','close','low']].max(axis=1)).any() or (df.low>df[['open','close','high']].min(axis=1)).any():raise ValueError('Invalid OHLCV')
    dates=pd.DatetimeIndex(sorted(df.loc[df.ticker=='SPY','date'].unique()));names=sorted(set(df.ticker)-{'SPY'})
    if len(dates)<750 or len(names)<10:raise ValueError('Need at least 750 sessions and 10 stocks')
    def wide(k):return df.pivot(index='date',columns='ticker',values=k).reindex(index=dates,columns=names).astype('float32')
    c,o,v,hi,lo=[wide(k) for k in ['close','open','volume','high','low']];r=c/c.shift()-1;gap=o/c.shift()-1
    safe=((r> -1/3)&(r<.5)&(gap> -1/3)&(gap<.5)&(v>0)).rolling(60,min_periods=60).sum().eq(60)
    liq=(c*v).rolling(20).median();vol=r.rolling(20).std(ddof=0)
    # Broader volatility universe than V5; no future data in eligibility. Volatility ceiling is fixed.
    eligible=(safe&(c>=5)&(liq>=1e7)&(vol<=.10)).to_numpy()
    mats=[r,c/c.shift(3)-1,c/c.shift(5)-1,c/c.shift(20)-1,c/c.rolling(20).max()-1,v/v.rolling(20).median(),vol,r.rolling(5).std(ddof=0)/(vol+1e-8),gap,(hi-lo)/c,c/c.rolling(10).mean()-1,c/c.rolling(60).mean()-1,np.log1p(liq),np.log(c),c/c.rolling(60).max()-1]
    X=np.empty((*c.shape,len(mats)),dtype='float32')
    for i,m in enumerate(mats):X[:,:,i]=m.replace([np.inf,-np.inf],np.nan).rank(axis=1,pct=True).to_numpy(dtype='float32')
    spy=df[df.ticker=='SPY'].set_index('date').reindex(dates);sc=spy.close.to_numpy();so=spy.open.to_numpy()
    gate=((spy.close>spy.close.rolling(200).mean())&((spy.close/spy.close.shift()-1).rolling(20).std(ddof=0)<=.025)).to_numpy()
    return dates,names,c.to_numpy(),o.to_numpy(),X,eligible,sc,so,gate

def labels(c,o,h):
    y=np.full(c.shape,np.nan,dtype='float32');a=o[1:len(c)-h+1];b=c[h:];ok=np.isfinite(a)&(a>0)
    y[:-h]=np.where(ok,np.where(np.isfinite(b),ratio(b/a,a,'gbp_estimate')-1,-1),np.nan);return y

def canonical(p):
    p=dict(p)
    if p['model'] not in ('ridge','extra_trees','extreme_classifier'):p.update(group='all',window=252,event=.1)
    elif p['model']!='extreme_classifier':p['event']=.1
    return p

def config(lane,model,h,**kw):return canonical(dict(lane=lane,model=model,h=h,group='all',window=504,event=.1,positions=10,gate=True,**{} )|kw)
def propose(lane,rows,rng):
    used={r[0] for r in rows};pick=lambda a:a[int(rng.integers(len(a)))];n=len(rows)
    seed_specs=([('breakout',5,True),('volume',3,False),('compression',5,True),('extreme_classifier',3,True),('extra_trees',5,True),('ridge',5,True),('reversal',3,True)] if lane=='weekly' else [('breakout',10,True),('volume',7,False),('compression',15,True),('extreme_classifier',10,True),('extra_trees',20,True),('ridge',21,True),('reversal',7,True)])
    seeds=[config(lane,m,h,gate=g) for m,h,g in seed_specs]
    for p in seeds:
        if dump(p) not in used:return p,'seed'
    leaders=[json.loads(r[0]) for r in sorted((r for r in rows if r[1]=='COMPLETE'),key=lambda r:r[2],reverse=True)[:8]]
    choices=dict(model=MODELS,h=H[lane],group=list(GROUPS),window=[252,378,504,630],event=[.05,.1,.2],positions=[4,6,8,10],gate=[True,False])
    # Each fourth post-seed trial explores, even if exploitation is succeeding.
    explore=(n-len(seeds))%4==0 or not leaders
    for _ in range(500):
        if explore:p={'lane':lane}|{k:pick(v) for k,v in choices.items()}
        else:
            p=dict(pick(leaders));k=pick(list(choices));p[k]=pick(choices[k])
        p=canonical(p)
        if dump(p) not in used:return p,'explore' if explore else 'refine'
    return None,None

def predict(p,data,y,first,rows):
    X,elig=data[4:6];m=p['model'];q=X[rows]
    if m=='breakout':return .45*q[:,:,4]+.35*q[:,:,5]+.20*q[:,:,2]
    if m=='volume':return .6*q[:,:,5]+.4*q[:,:,0]
    if m=='compression':return .4*q[:,:,4]+.35*(1-q[:,:,7])+.25*q[:,:,5]
    if m=='reversal':return 1-q[:,:,2]
    start=max(120,first-p['window']);stop=first-p['h'] # label exit strictly before first signal
    if stop<=start:raise ValueError('Insufficient purged training')
    idx=GROUPS[p['group']];features=X[start:stop][:,:,idx];target=y[start:stop];ok=elig[start:stop]&np.isfinite(target)&np.isfinite(features).all(axis=2);a,b=np.where(ok)
    if len(a)<100:raise ValueError('Insufficient training observations')
    rng=np.random.default_rng(42)
    if len(a)>40000:
        take=rng.choice(len(a),40000,replace=False);a,b=a[take],b[take]
    train=features[a,b];actual=target[a,b];flat=q[:,:,idx].reshape(-1,len(idx));mask=np.isfinite(flat).all(axis=1);pred=np.full(len(flat),np.nan,dtype='float32')
    if not mask.any():return pred.reshape(q.shape[:2])
    if m=='extreme_classifier':
        event=actual>=p['event']
        if event.sum()<10 or (~event).sum()<10:raise ValueError('Too few positive/negative extreme events')
        est=ExtraTreesClassifier(n_estimators=64,min_samples_leaf=20,max_depth=12,n_jobs=3,random_state=42).fit(train,event);pred[mask]=est.predict_proba(flat[mask])[:,1]
    else:
        est=Ridge(alpha=100) if m=='ridge' else ExtraTreesRegressor(n_estimators=64,min_samples_leaf=20,max_depth=12,n_jobs=3,random_state=42)
        est.fit(train,np.clip(actual,-1,2));pred[mask]=est.predict(flat[mask])
    return pred.reshape(q.shape[:2])

def periods(nav,k):
    starts=np.arange(0,len(nav)-k,k);ret=nav[starts+k]/nav[starts]-1
    return dict(count=len(ret),mean=float(ret.mean()),median=float(np.median(ret)),worst=float(ret.min()),best=float(ret.max()),hit20=float(np.mean(ret>=.2-1e-12)),geometric=float(np.exp(np.mean(np.log(np.maximum(1+ret,1e-12))))-1))

def evaluate(p,data,folds):
    dates,names,c,o,X,elig,sc,so,gate=data;h=p['h'];y=labels(c,o,h);paths={s:[1.] for s in COSTS};benches={s:[1.] for s in COSTS};trades=bad=missing=0;alloc=.025
    for start,end in folds:
        # Each fold starts flat; signal before entry; trailing remainder stays cash.
        rows=np.arange(start-1,end-h+1,h);first=start-1;score=predict(p,data,y,first,rows)
        for i,t in enumerate(rows):
            pool=np.flatnonzero(elig[t]&np.isfinite(score[i])) if not p['gate'] or gate[t] else np.array([],dtype=int)
            sel=pool[np.argsort(-score[i,pool],kind='stable')[:p['positions']]]
            sel=sel[np.isfinite(o[t+1,sel])&(o[t+1,sel]>0)] # missing fills remain cash
            entry=o[t+1,sel].astype(float);exposure=len(sel)*alloc
            assert exposure<=.2500001
            initial={s:paths[s][-1] for s in COSTS};b0={s:benches[s][-1] for s in COSTS};prev=entry.copy()
            for k in range(1,h+1):
                marks=c[t+k,sel];prev=np.where(np.isfinite(marks),marks,prev);gross=prev/entry
                if k==h:gross=np.where(np.isfinite(marks),gross,0.)
                for s,(buy,sell,levy) in COSTS.items():
                    val=ratio(gross,entry,s) if k==h else gross/(1+buy)
                    paths[s].append(initial[s]*(1-exposure+alloc*float(val.sum())))
                    bval=ratio(sc[t+k]/so[t+1],so[t+1],s) if k==h else sc[t+k]/so[t+1]/(1+buy)
                    benches[s].append(b0[s]*(1-exposure+exposure*float(bval)))
            trades+=len(sel);missing+=int((~np.isfinite(c[t+h,sel])).sum());bad+=int((ratio(gross,entry,'gbp_estimate')<=.9).sum())
        remainder=end-start+1-len(rows)*h
        for s in COSTS:paths[s].extend([paths[s][-1]]*remainder);benches[s].extend([benches[s][-1]]*remainder)
    expected=sum(b-a+1 for a,b in folds)+1;metrics={}
    for s in COSTS:
        nav=np.array(paths[s]);bench=np.array(benches[s]);assert len(nav)==expected and len(bench)==expected
        if not np.isfinite(nav).all() or (nav<=0).any():raise ValueError('Invalid NAV')
        dd=float(np.max(1-nav/np.maximum.accumulate(nav)));w=periods(nav,5);m=periods(nav,21);target=w if p['lane']=='weekly' else m
        # Reward repeatable growth and target attainment; penalise downside, never reward maximum single period alone.
        obj=target['geometric']+.10*target['hit20']-.4*dd-.05*bad/max(trades,1)
        metrics[s]=dict(net=float(nav[-1]-1),benchmark=float(bench[-1]-1),drawdown=dd,weekly=w,monthly=m,trades=trades,severe=bad,missing=missing,score=obj if trades else -1.)
    objective=.5*metrics['gbp_estimate']['score']+.3*metrics['legacy_1pct']['score']+.2*metrics['stress_2pct']['score']
    return objective,metrics

def report(db,ds,out,dates,folds):
    rows=[]
    for cfg,lane,arm,status,obj,raw,error,created in db.execute('SELECT config,lane,arm,status,objective,metrics,error,created FROM experiments WHERE dataset=?',(ds,)):
        p=json.loads(cfg);r=dict(config_id=hashlib.sha256(cfg.encode()).hexdigest()[:20],lane=lane,arm=arm,status=status,objective=obj,model=p['model'],horizon=p['h'],positions=p['positions'],created=created,error=error,config=cfg)
        if raw:
            for s,m in json.loads(raw).items():
                for k in ['net','benchmark','drawdown']:r[s+'_'+k+'_pct']=100*m[k]
                for k in ['trades','severe','missing']:r[s+'_'+k]=m[k]
                for period in ['weekly','monthly']:
                    for k,val in m[period].items():r[s+'_'+period+'_'+k+('' if k=='count' else '_pct')]=val if k=='count' else 100*val
        rows.append(r)
    df=pd.DataFrame(rows);done=df[df.status=='COMPLETE'].sort_values('objective',ascending=False) if len(df) else df
    summary=dict(dataset=ds,completed=len(done),failed=sum(r['status']=='FAILED' for r in rows),development_sessions=sum(b-a+1 for a,b in folds),development_start=str(dates[folds[0][0]].date()),development_end=str(dates[folds[-1][1]].date()),holdout='NOT ACCESSED BY V6; MAY HAVE BEEN USED BY V5',promotion='BLOCKED',forward='NOT IMPLEMENTED IN V6',leaders={})
    for lane in H:
        d=done[done.lane==lane] if len(done) else done
        if len(d):
            x=d.iloc[0];summary['leaders'][lane]={'completed':len(d),'config_id':x.config_id,'model':x.model,'horizon':int(x.horizon),'net_pct':float(x.gbp_estimate_net_pct),'weekly_geometric_pct':float(x.gbp_estimate_weekly_geometric_pct),'monthly_geometric_pct':float(x.gbp_estimate_monthly_geometric_pct),'weekly_target_hit_pct':float(x.gbp_estimate_weekly_hit20_pct),'monthly_target_hit_pct':float(x.gbp_estimate_monthly_hit20_pct),'drawdown_pct':float(x.gbp_estimate_drawdown_pct)}
    atomic(out/'experiment_progress.csv',df.to_csv(index=False));atomic(out/'profitability_matrix_v6.csv',done.to_csv(index=False));atomic(out/'summary.json',dump(summary))
    visible=['lane','model','horizon','positions','objective','gbp_estimate_net_pct','gbp_estimate_weekly_geometric_pct','gbp_estimate_monthly_geometric_pct','gbp_estimate_weekly_hit20_pct','gbp_estimate_monthly_hit20_pct','gbp_estimate_drawdown_pct','stress_2pct_net_pct','config_id']
    html='<!doctype html><meta charset="utf-8"><title>V6 research</title><style>body{font:15px system-ui;margin:32px;color:#17283b}table{border-collapse:collapse;font-size:12px}th,td{padding:9px;border:1px solid #d9e2ea;text-align:right}th{background:#e7eff7}h2{margin-top:32px}</style><h1>V6 | 20% weekly and monthly research targets</h1><p>Development only. Full portfolio, cash included; USD-price returns with estimated fees, no FX-rate changes. No trade approval. Targets not forecasts.</p>'
    for lane in H:
        html+='<h2>'+lane.title()+'</h2>'+ (done[done.lane==lane][visible].round(3).to_html(index=False) if len(done) else '<p>No completed experiments</p>')
    atomic(out/'profitability_matrix_v6.html',html);print('V6 REPORT',dump(summary),flush=True)

def run(source,db,out,trials,minutes):
    begin=time.monotonic();finger=digest(source);ds='v6:'+digest(Path(__file__))[:16]+':'+finger
    df=pd.read_csv(source,parse_dates=['date'],dtype={'ticker':str},keep_default_na=False);data=prepare(df);del df
    if digest(source)!=finger:raise RuntimeError('Source changed during load')
    dates=data[0];end=len(dates)-121;folds=[(end-359+i*120,end-240+i*120) for i in range(3)]
    db.execute("UPDATE experiments SET status='FAILED',error='Interrupted' WHERE dataset=? AND status='RUNNING'",(ds,));db.commit()
    for i in range(trials):
        if i and time.monotonic()-begin>=minutes*60:break
        counts=dict(db.execute('SELECT lane,COUNT(*) FROM experiments WHERE dataset=? GROUP BY lane',(ds,)));lane=min(H,key=lambda k:counts.get(k,0));rows=db.execute('SELECT config,status,objective FROM experiments WHERE dataset=? AND lane=? ORDER BY rowid',(ds,lane)).fetchall();rng=np.random.default_rng(9834+sum(counts.values())*79)
        p,arm=propose(lane,rows,rng)
        if p is None:break
        cfg=dump(p);db.execute("INSERT INTO experiments(dataset,config,lane,arm,status) VALUES(?,?,?,?,'RUNNING')",(ds,cfg,lane,arm));db.commit()
        try:
            obj,m=evaluate(p,data,folds);db.execute("UPDATE experiments SET status='COMPLETE',objective=?,metrics=? WHERE dataset=? AND config=?",(obj,dump(m),ds,cfg));print('V6 COMPLETE',lane,p['model'],p['h'],'weekly %',round(m['gbp_estimate']['weekly']['geometric']*100,3),'monthly %',round(m['gbp_estimate']['monthly']['geometric']*100,3),flush=True)
        except Exception as e:
            db.execute("UPDATE experiments SET status='FAILED',error=? WHERE dataset=? AND config=?",(type(e).__name__+': '+str(e),ds,cfg));print('V6 FAILED',type(e).__name__,str(e),flush=True)
        db.commit();report(db,ds,out,dates,folds)
    report(db,ds,out,dates,folds)
    return ds

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--source',type=Path,default=ROOT/'data/alpaca/research_history/daily_prices.csv');p.add_argument('--db',type=Path,default=ROOT/'data/adaptive_research_v6/experiments.sqlite3');p.add_argument('--out',type=Path,default=ROOT/'results/adaptive_research_v6');p.add_argument('--trials',type=int,default=5);p.add_argument('--minutes',type=float,default=25);a=p.parse_args()
    if a.trials<1 or a.minutes<=0:p.error('positive limits required')
    a.db.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(a.db.with_name('v6_worker_lock.sqlite3'),timeout=0)) as lock:
        lock.execute('BEGIN EXCLUSIVE')
        with closing(sqlite3.connect(a.db,timeout=15)) as db:
            db.executescript(SCHEMA);run(a.source,db,a.out,a.trials,a.minutes)
    print('V6 CYCLE COMPLETE | PAPER RESEARCH ONLY | PROMOTION BLOCKED',flush=True)
if __name__=='__main__':main()
