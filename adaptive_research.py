"""Offline adaptive research V2. Does not place orders or approve securities."""
import argparse, csv, html, json, math, sqlite3, time, hashlib
from collections import defaultdict
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.ensemble import ExtraTreesRegressor
from sklearn.preprocessing import StandardScaler
from lightgbm import LGBMRegressor, LGBMClassifier
import autonomous_research_controller as base

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data/adaptive_research'
OUT=ROOT/'results/adaptive_research'
F=base.FEATURES
BASELINE=dict(model='momentum',h=40,features='all',lookback=60,leaves=7,penalty=0.,train_window=252,extra=[],alpha=100.,trees=100)

def key(p): return json.dumps(p,sort_keys=True,separators=(',',':'))
def normalize(p):
    p=dict(BASELINE,**p)
    if p['model'] in ('momentum','reversal'):
        p.update(features='all',leaves=7,penalty=0.,train_window=252,extra=[],alpha=100.,trees=100)
    else:
        p['lookback']=60
        p['extra']=sorted(set(p['extra']))[:3]
        if p['model']=='ridge': p.update(leaves=7,trees=100)
        else: p['alpha']=100.
    return p

# Expressions operate on point-in-time cross-sectional feature ranks only.
OPS=('diff','product','absdiff')
EXPRESSIONS=[f'{op}:{a}:{b}' for op in OPS for a in range(len(F)) for b in range(a+1,len(F))]

def design(x,p):
    out=[x[...,i] for i in base.GROUPS[p['features']]]
    for expr in p['extra']:
        op,a,b=expr.split(':'); a=int(a);b=int(b)
        v,w=x[...,a],x[...,b]
        out.append(v-w if op=='diff' else v*w if op=='product' else np.abs(v-w))
    return np.stack(out,axis=-1).astype('float32',copy=False)

def predict(p,X,elig,y,first,rows,rng):
    if p['model'] in ('momentum','reversal'):
        return ORIGINAL(p,X,elig,y,first,rows,rng)
    start=max(120,first-p['train_window']); stop=first-p['h']
    if stop<=start: raise ValueError('Insufficient purged training history')
    # Chunk validity masks instead of copying the full training feature tensor.
    indices=sorted(set(base.GROUPS[p['features']])|{int(i) for e in p['extra'] for i in e.split(':')[1:]})
    mask=elig[start:stop]&np.isfinite(y[start:stop])
    for i in indices: mask &= np.isfinite(X[start:stop,:,i])
    a,b=np.where(mask)
    if len(a)<100: raise ValueError('Insufficient training observations')
    if len(a)>100000:
        q=rng.choice(len(a),100000,replace=False);a,b=a[q],b[q]
    train=design(X[start+a,b],p); actual=y[start+a,b]
    q=design(X[rows],p); flat=q.reshape(-1,q.shape[-1]); valid=np.isfinite(flat).all(axis=1)
    result=np.full(len(flat),np.nan,dtype='float32'); scores=result.copy()
    if not valid.any(): return scores.reshape(q.shape[:2]),result.reshape(q.shape[:2])
    target=np.clip(actual,-1,2)
    if p['model']=='ridge':
        scale=StandardScaler().fit(train); model=Ridge(alpha=p['alpha']).fit(scale.transform(train),target)
        result[valid]=model.predict(scale.transform(flat[valid]))
    elif p['model']=='extra_trees':
        model=ExtraTreesRegressor(n_estimators=p['trees'],max_leaf_nodes=p['leaves'],min_samples_leaf=150,n_jobs=2,random_state=42).fit(train,target)
        result[valid]=model.predict(flat[valid])
    elif p['model']=='lgbm':
        opts=dict(n_estimators=p['trees'],learning_rate=.035,num_leaves=p['leaves'],min_child_samples=150,n_jobs=3,random_state=42,verbosity=-1)
        model=LGBMRegressor(**opts).fit(train,target);result[valid]=model.predict(flat[valid])
    else: raise ValueError('Unknown model')
    scores[:]=result
    down=actual<=-.10
    if p['penalty'] and len(np.unique(down))==2:
        risk=LGBMClassifier(n_estimators=80,num_leaves=7,learning_rate=.04,min_child_samples=150,n_jobs=3,random_state=43,verbosity=-1).fit(train,down)
        scores[valid]-=p['penalty']*risk.predict_proba(flat[valid])[:,1]
    return scores.reshape(q.shape[:2]),result.reshape(q.shape[:2])

ORIGINAL=base.fit_predict

def forward_feedback(path):
    # Read actual prospective errors, never use them as validation for these proposals.
    out={}
    if not path.exists(): return out
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=5) as db:
        for h,n,mae,bad in db.execute("SELECT horizon,COUNT(*),AVG(ABS(predicted-actual)),AVG(CASE WHEN actual<=-.10 THEN 1.0 ELSE 0.0 END) FROM forecasts WHERE status='MATURED' AND predicted IS NOT NULL AND actual IS NOT NULL GROUP BY horizon"):
            if n>=100: out[int(h)]={'n':n,'mae':mae,'severe_rate':bad}
    return out

def diagnostics(details,data):
    dates,names,c,o,X,*_=data
    di={str(d.date()):i for i,d in enumerate(dates)}; ni={s:i for i,s in enumerate(names)}
    bad=[];other=[]
    for r in details:
        if r['exit_missing']: continue
        v=X[di[r['signal_date']],ni[r['ticker']]]
        (bad if r['net_return']<=-.1 else other).append(v)
    if len(bad)<5 or len(other)<10: return []
    with np.errstate(invalid='ignore'):
        b=np.array(bad);g=np.array(other)
        delta=[]
        for i in range(len(F)):
            u=b[:,i];v=g[:,i];u=u[np.isfinite(u)];v=v[np.isfinite(v)]
            if len(u)>=5 and len(v)>=10: delta.append((F[i],float(u.mean()-v.mean())))
    return sorted(delta,key=lambda x:abs(x[1]),reverse=True)[:3]

def proposal(rng,parents,used,stagnant,feedback,weak):
    choices={'model':['momentum','reversal','ridge','lgbm','extra_trees'],'h':[5,10,20,40,60],'features':list(base.GROUPS),'lookback':[5,20,60,120],'leaves':[7,15,23,31,47,63],'penalty':[0.,.025,.05,.075,.1,.15,.2,.3],'train_window':[252,378,504,630,756,1008],'alpha':[10.,30.,100.,300.,1000.],'trees':[80,100,150,200]}
    def expr():
        # Focus some feature interactions on variables associated with past losses.
        if weak and rng.random()<.6:
            a=F.index(weak[int(rng.integers(len(weak)))]); pool=[x for x in EXPRESSIONS if a in map(int,x.split(':')[1:])];return pool[int(rng.integers(len(pool)))]
        return EXPRESSIONS[int(rng.integers(len(EXPRESSIONS))) ]
    for _ in range(2000):
        mutate=parents and rng.random()<(0.30 if stagnant else .70)
        p=dict(parents[int(rng.integers(len(parents)))]) if mutate else dict(BASELINE)
        knobs=list(choices)+['extra']
        keys=[knobs[int(rng.integers(len(knobs)))] for _ in range(2 if stagnant else 1)] if mutate else knobs
        for k in keys:
            if k=='extra': p[k]=[expr() for _ in range(int(rng.integers(0,4)))]
            elif k=='h' and feedback and rng.random()<.35:
                # Investigate high-error horizons more often, not promote them.
                p[k]=max(feedback,key=lambda h:feedback[h]['mae'])
            else: p[k]=choices[k][int(rng.integers(len(choices[k])))]
        p=normalize(p)
        if key(p) not in used:return p
    return None

def read_priors(path):
    if not path.exists():return []
    with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
        rows=db.execute("SELECT config,objective FROM experiments WHERE status='COMPLETE' AND dataset LIKE 'research-v1:%' ORDER BY objective DESC LIMIT 40").fetchall()
    return [normalize(json.loads(c)) for c,_ in rows]

def compound(folds,k):return math.prod(1+float(f[k]) for f in folds)-1

def report(db,dataset,feedback,out):
    rows=[]
    for token,objective,metrics,detail,diag,stamp in db.execute("SELECT config,objective,metrics,trades,diagnostics,created FROM experiments WHERE dataset=? AND status='COMPLETE' ORDER BY rowid",(dataset,)):
        p=json.loads(token);m=json.loads(metrics);d=json.loads(detail);rs=[x['net_return'] for x in d];n=compound(m['folds'],'net');b=compound(m['folds'],'benchmark');loss=-sum(x for x in rs if x<0);gain=sum(x for x in rs if x>0)
        rows.append(dict(trial=len(rows)+1,model=p['model'],days=p['h'],features=p['features'],interactions=';'.join(p['extra']),leaves=p['leaves'],trees=p['trees'],alpha=p['alpha'],lookback=p['lookback'],train_window=p['train_window'],penalty=p['penalty'],net_pct=100*n,virtual_value=1000*(1+n),benchmark_pct=100*b,excess_pp=100*(n-b),max_fold_dd_pct=100*m['max_drawdown'],trades=m['trades'],win_pct=100*sum(x>0 for x in rs)/len(rs) if rs else None,profit_factor=gain/loss if loss else None,severe_loss_pct=100*m['severe_losses']/m['trades'] if m['trades'] else None,missing_exits=sum(f['missing'] for f in m['folds']),score=objective,loss_associations=diag,created=stamp))
    out.mkdir(parents=True,exist_ok=True)
    counts=dict(db.execute('SELECT status,count(*) FROM experiments WHERE dataset=? GROUP BY status',(dataset,)))
    if not rows: raise RuntimeError('No completed V2 experiments; inspect console and experiment database.')
    frame=pd.DataFrame(rows);frame['best_score_so_far']=frame.score.cummax();frame['best_net_so_far']=frame.net_pct.cummax()
    frame.to_csv(out/'experiment_progress.csv',index=False)
    ranked=frame.sort_values('net_pct',ascending=False);ranked.to_csv(out/'profitability_matrix_v2.csv',index=False)
    summary={'dataset':dataset,'counts':counts,'best_net_pct':float(frame.net_pct.max()),'best_score':float(frame.score.max()),'positive_net':int((frame.net_pct>0).sum()),'forward_feedback':feedback,'promotion':'BLOCKED'}
    (out/'summary.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    css='body{font:15px system-ui;background:#101827;color:#e5e7eb;padding:24px}table{border-collapse:collapse;white-space:nowrap}td,th{padding:7px;border-bottom:1px solid #475569;text-align:right}th{background:#243447}.scroll{overflow:auto}p{max-width:1000px}svg{max-width:100%}'
    vals=frame.best_net_so_far.tolist();lo=min(0,min(vals));hi=max(1,max(vals));points=' '.join(f'{25+700*i/max(1,len(vals)-1):.1f},{180-145*(v-lo)/(hi-lo):.1f}' for i,v in enumerate(vals))
    graph=f'<svg viewBox="0 0 750 210" width="750"><path d="M25 15 V180 H725" stroke="#9ca3af" fill="none"/><polyline points="{points}" stroke="#4ade80" stroke-width="2" fill="none"/><text x="25" y="205" fill="white">First trial</text><text x="725" y="205" text-anchor="end" fill="white">Trial {len(rows)}</text></svg>'
    body=f'<h1>Adaptive research V2 | Profitability</h1><p>Completed: {len(rows)} | Net positive: {summary["positive_net"]} | Best compounded development return: {summary["best_net_pct"]:.2f}% | Best score: {summary["best_score"]:.5f} | Promotion: BLOCKED</p><p>Research simulations only. Repeated development tests are not independent. GBP-equivalent figures omit FX/dividends; profit factor uses unweighted trade returns; maximum fold drawdown is not continuous portfolio drawdown. Best-so-far necessarily cannot fall: it is not realised performance.</p><h2>Best development return discovered so far</h2>{graph}<h2>Prospective feedback (research priorities only)</h2><pre>{html.escape(json.dumps(feedback,indent=2))}</pre><h2>All completed configurations ranked by net return</h2><div class="scroll">{ranked.to_html(index=False,escape=True,float_format=lambda x:f"{x:.4f}")}</div><p>{html.escape(str(counts))}</p>'
    tmp=out/'profitability_matrix_v2.tmp';tmp.write_text('<!doctype html><meta charset="utf-8"><title>Adaptive research</title><style>'+css+'</style>'+body,encoding='utf-8');tmp.replace(out/'profitability_matrix_v2.html')
    print('V2 REPORT UPDATED',summary,flush=True)

def run(source,dbpath,out,trials,minutes):
    started=time.monotonic();fingerprint=base.digest(source);dataset='adaptive-v2:'+base.digest(Path(__file__))[:16]+':'+base.digest(Path(base.__file__))[:16]+':'+fingerprint
    df=pd.read_csv(source,keep_default_na=False,dtype={'ticker':str},parse_dates=['date']);data=base.prepare(df);del df
    dates=data[0];n=len(dates)
    if n<750: raise ValueError('V2 requires multi-year data')
    end=n-121;folds=[(end-359+i*120,end-240+i*120) for i in range(3)]
    print('DEVELOPMENT ONLY; final 120 sessions reserved. No promotion.',flush=True)
    feedback=forward_feedback(ROOT/'data/continuous_learning/forecasts.sqlite3');print('Prospective feedback:',feedback or 'No sufficiently mature feedback yet',flush=True)
    priors=read_priors(ROOT/'data/autonomous_research/experiments.sqlite3');dbpath.parent.mkdir(parents=True,exist_ok=True)
    base.fit_predict=predict
    with sqlite3.connect(dbpath,timeout=10) as db:
        db.execute('CREATE TABLE IF NOT EXISTS experiments(dataset TEXT,config TEXT,status TEXT,objective REAL,metrics TEXT,trades TEXT,diagnostics TEXT,created TEXT DEFAULT CURRENT_TIMESTAMP,PRIMARY KEY(dataset,config))');db.commit()
        for _ in range(trials):
            if time.monotonic()-started>minutes*60:break
            history=db.execute('SELECT config,status,objective,diagnostics FROM experiments WHERE dataset=? ORDER BY rowid',(dataset,)).fetchall();used={r[0] for r in history};completed=[r for r in history if r[1]=='COMPLETE'];best=sorted(completed,key=lambda r:r[2],reverse=True)
            stagnant=len(completed)>=20 and max(r[2] for r in completed[-20:])<=max(r[2] for r in completed[:-20] or completed[-20:]) + 1e-6
            parents=[json.loads(r[0]) for r in best[:5]] or priors[:5];weak=[a for r in best[:5] for a,_ in json.loads(r[3] or '[]')]
            rng=np.random.default_rng(39117+len(used)*73)
            seed_configs=[BASELINE]+priors[:5]
            p=next((x for x in seed_configs if key(x) not in used),None)
            if p is None:p=proposal(rng,parents,used,stagnant,feedback,weak)
            if p is None:print('SEARCH SATURATED',flush=True);break
            token=key(p);db.execute('INSERT INTO experiments(dataset,config,status) VALUES(?,?,?)',(dataset,token,'RUNNING'));db.commit()
            try:
                m,d=base.evaluate(p,data,folds,42);diag=diagnostics(d,data)
                db.execute('UPDATE experiments SET status=?,objective=?,metrics=?,trades=?,diagnostics=? WHERE dataset=? AND config=?',('COMPLETE',m['objective'],json.dumps(m,allow_nan=False),json.dumps(d,allow_nan=False),json.dumps(diag,allow_nan=False),dataset,token));db.commit()
                print('COMPLETE',p,'net %',round(100*compound(m['folds'],'net'),3),'score',round(m['objective'],5),'stagnant',stagnant,flush=True)
            except Exception as e:
                db.execute('UPDATE experiments SET status=?,metrics=? WHERE dataset=? AND config=?',('FAILED',json.dumps({'error':str(e)}),dataset,token));db.commit();print('FAILED',type(e).__name__,str(e),flush=True)
        report(db,dataset,feedback,out)
    print('ADAPTIVE RESEARCH CYCLE COMPLETE. Promotion BLOCKED. No orders.',flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,default=ROOT/'data/alpaca/research_history/daily_prices.csv');p.add_argument('--db',type=Path,default=DATA/'experiments.sqlite3');p.add_argument('--out',type=Path,default=OUT);p.add_argument('--trials',type=int,default=10);p.add_argument('--minutes',type=float,default=30);a=p.parse_args()
    if a.trials<1 or a.minutes<=0:p.error('Positive limits required')
    run(a.source,a.db,a.out,a.trials,a.minutes)
