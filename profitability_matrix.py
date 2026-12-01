"""Read-only profitability reporting for the autonomous research database."""
import argparse, csv, html, json, math, sqlite3, statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data/autonomous_research'

def compound(folds, key):
    return 100 * (math.prod(1 + float(f[key]) for f in folds) - 1)

def metric(config, objective, m, details, dataset):
    f = m['folds']; trades = int(m['trades']); n = compound(f, 'net'); b = compound(f, 'benchmark')
    returns = [float(t['net_return']) for t in details if t.get('net_return') is not None and math.isfinite(float(t['net_return']))]
    gains = sum(x for x in returns if x > 0); losses = -sum(x for x in returns if x < 0)
    maes = [float(x['mae']) for x in f if x.get('mae') is not None]
    return dict(dataset=dataset, model=config['model'], horizon=config['h'], features=config['features'], leaves=config['leaves'], lookback=config['lookback'], penalty=config['penalty'], train_window=config['train_window'], score=float(objective), net_pct=n, final_gbp_equivalent=1000*(1+n/100), benchmark_pct=b, excess_pp=n-b, max_fold_drawdown_pct=100*float(m['max_drawdown']), trades=trades, severe_loss_pct=100*int(m['severe_losses'])/trades if trades else None, win_pct=100*sum(x>0 for x in returns)/len(returns) if returns and len(returns)==trades else None, trade_profit_factor=gains/losses if losses>0 and len(returns)==trades else None, average_trade_pct=100*statistics.mean(returns) if returns and len(returns)==trades else None, positive_folds=sum(x['net']>0 for x in f), benchmark_beating_folds=sum(x['net']>x['benchmark'] for x in f), folds=len(f), missing_exits=sum(x.get('missing',0) for x in f), mean_fold_mae_pp=100*statistics.mean(maes) if maes else None, promotion='BLOCKED')

def fmt(x):
    if x is None: return 'N/A'
    if isinstance(x,float): return f'{x:,.5f}' if abs(x)<.1 and x!=0 else f'{x:,.2f}'
    return str(x)

COLS=[('model','Model'),('horizon','Days'),('features','Features'),('leaves','Leaves'),('lookback','Lookback'),('penalty','Penalty'),('train_window','Train window'),('net_pct','Net %'),('final_gbp_equivalent','£1k equivalent'),('benchmark_pct','Matched %'),('excess_pp','Excess pp'),('max_fold_drawdown_pct','Max fold DD %'),('trades','Trades'),('win_pct','Win %'),('severe_loss_pct','Severe loss %'),('trade_profit_factor','Trade PF'),('average_trade_pct','Mean trade %'),('positive_folds','Positive folds'),('benchmark_beating_folds','Beat folds'),('folds','Total folds'),('missing_exits','Missing exits'),('mean_fold_mae_pp','Mean fold MAE pp'),('score','Research score')]

def table(rows, cols):
    def cell(r,k):
        v=r.get(k); cls=''
        if k in ('net_pct','excess_pp','score') and isinstance(v,(int,float)): cls=' class="good"' if v>0 else ' class="bad"' if v<0 else ''
        s=f'{v:.5f}' if k=='score' and v is not None else fmt(v)
        return f'<td{cls}>{html.escape(s)}</td>'
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+html.escape(label)+'</th>' for _,label in cols)+'</tr></thead><tbody>'+''.join('<tr>'+''.join(cell(r,k) for k,_ in cols)+'</tr>' for r in rows)+'</tbody></table></div>'

def atomic(path, text):
    temp=path.with_suffix(path.suffix+'.tmp'); temp.write_text(text,encoding='utf-8');temp.replace(path)

def report(dbpath, summary, out):
    meta=json.loads(summary.read_text(encoding='utf-8-sig')); dataset=meta['dataset']
    with sqlite3.connect(dbpath.resolve().as_uri()+'?mode=ro',uri=True,timeout=30) as db:
        db.execute('BEGIN')
        counts=dict(db.execute('SELECT status, count(*) FROM experiments WHERE dataset=? GROUP BY status',(dataset,)))
        rows=[]
        for c,o,m,t in db.execute("SELECT config,objective,metrics,trades FROM experiments WHERE dataset=? AND status='COMPLETE'",(dataset,)):
            rows.append(metric(json.loads(c),o,json.loads(m),json.loads(t or '[]'),dataset))
    if not rows: raise ValueError('No completed experiments for current dataset')
    rows.sort(key=lambda r:(r['net_pct'],r['score']),reverse=True)
    out.mkdir(parents=True,exist_ok=True)
    target=out/'profitability_matrix.csv'; temp=target.with_suffix('.tmp')
    with temp.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    temp.replace(target)
    groups=defaultdict(list)
    for r in rows: groups[(r['model'],r['horizon'])].append(r)
    grouped=[]
    for (model,h), rr in sorted(groups.items()):
        grouped.append(dict(model=model,horizon=h,experiments=len(rr),profitable=sum(x['net_pct']>0 for x in rr),beat_benchmark=sum(x['excess_pp']>0 for x in rr),median_net_pct=statistics.median(x['net_pct'] for x in rr),best_net_pct=max(x['net_pct'] for x in rr),best_score=max(x['score'] for x in rr)))
    gcols=[('model','Model'),('horizon','Days'),('experiments','Experiments'),('profitable','Net positive'),('beat_benchmark','Beat matched'),('median_net_pct','Median net %'),('best_net_pct','Best net %'),('best_score','Best score')]
    best=rows[0]; scorebest=max(rows,key=lambda r:r['score']); positive=sum(r['net_pct']>0 for r in rows)
    stamp=datetime.now(timezone.utc).isoformat(timespec='seconds')
    head='''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AI Trading profitability matrix</title><style>body{font:15px system-ui,sans-serif;background:#111827;color:#e5e7eb;margin:32px}h1,h2{color:#fff}p{max-width:1000px;line-height:1.5}.cards{display:flex;flex-wrap:wrap;gap:12px}.card{background:#1f2937;padding:18px;border-radius:10px;min-width:175px}.card strong{display:block;font-size:24px;margin-top:8px}.scroll{overflow:auto;border:1px solid #374151;border-radius:8px}table{border-collapse:collapse;width:100%;white-space:nowrap}td,th{text-align:right;padding:8px 12px;border-bottom:1px solid #374151}td:first-child,th:first-child{text-align:left}th{background:#1f2937}.good{color:#86efac}.bad{color:#fca5a5}small{overflow-wrap:anywhere}</style>'''
    cards=[('Completed',len(rows)),('Net positive',f'{positive}/{len(rows)}'),('Best compounded net',f"{best['net_pct']:+.2f}%"),('Best score',f"{scorebest['score']:.5f}"),('Promotion','BLOCKED')]
    body='<h1>AI Trading | Profitability matrix</h1><p>Generated '+html.escape(stamp)+' · '+html.escape(str(meta.get('mode','UNKNOWN')))+'</p><div class="cards">'+''.join('<div class="card">'+html.escape(k)+'<strong>'+html.escape(str(v))+'</strong></div>' for k,v in cards)+'</div>'
    body+='<p>Current dataset only; completed simulations, not actual fills. £ figures are illustrative USD-return equivalents without FX or dividends. Fold returns are compounded assuming reinvestment; maximum fold drawdown is not continuous drawdown. The controller assumes 0.5% each side, maximum 25% exposure. Win rate and profit factor use unweighted individual net trade returns, not cash P&amp;L. N/A includes undefined profit factors. Severe losses are returns at or below -10%. Mean fold MAE is unweighted across available folds. Research score is not a percentage return. Repeated development tests are not independent; no Sharia or identity approval is implied.</p>'
    body+='<p>Experiment status: '+html.escape(str(counts))+'</p><h2>Model and holding-period comparison</h2>'+table(grouped,gcols)+'<h2>All completed experiments — ranked by net return</h2>'+table(rows,COLS)+'<p><small>Dataset: '+html.escape(dataset)+'</small></p></html>'
    atomic(out/'profitability_matrix.html',head+body)
    print('PROFITABILITY MATRIX UPDATED');print('Completed:',len(rows),'Net positive:',positive,'Best simulated net %:',round(best['net_pct'],2)); print('Report:',out/'profitability_matrix.html');print('Promotion: BLOCKED')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--db',type=Path,default=DATA/'experiments.sqlite3');p.add_argument('--summary',type=Path,default=DATA/'research_summary.json');p.add_argument('--out',type=Path,default=ROOT/'results/profitability');a=p.parse_args();report(a.db,a.summary,a.out)
