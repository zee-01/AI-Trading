"""Offline accounting evidence audit. No certification or order execution."""
import csv
import json
import math
import re
from pathlib import Path
import recover_sharia_pilot as pilot

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT/'results'/'sharia_recovery'/'sharia_financial_summary.csv'
OUT = ROOT/'results'/'sharia_evidence_audit'

# These are separate evidence groups, not interchangeable accounting totals.
GROUPS = {
    'cash': ('CashAndCashEquivalentsAtCarryingValue','CashAndCashEquivalents'),
    'current_debt': ('DebtCurrent','LongTermDebtCurrent','ShortTermBorrowings',
                     'LongTermDebtAndFinanceLeaseObligationsCurrent','CurrentBorrowings',
                     'CommercialPaper','NotesPayableCurrent','FinanceLeaseLiabilityCurrent'),
    'noncurrent_debt': ('LongTermDebtNoncurrent','LongTermDebtAndFinanceLeaseObligationsNoncurrent',
                        'NoncurrentBorrowings','NotesPayableNoncurrent','FinanceLeaseLiabilityNoncurrent'),
    'whole_debt': ('LongTermDebt','LongTermDebtAndFinanceLeaseObligations'),
    'receivables': ('AccountsReceivableNetCurrent','AccountsReceivableNetNoncurrent',
                    'TradeReceivables','ReceivablesNetCurrent','ReceivablesNetNoncurrent'),
}
SEARCH = re.compile(r'debt|borrow|receivab|investment|interest|cash|lease|marketable|commercialpaper|notespayable|revenue|sales', re.I)

def evidence(gaap, anchor):
    values, conflicts, rows = {}, [], []
    for tag, concept in gaap.items():
        if not SEARCH.search(tag) and tag != 'Assets':
            continue
        facts = [f for f in pilot.facts(gaap, tag) if pilot.valid(f)]
        balances = {f['val'] for f in facts if not f.get('start') and
                    all(f.get(k)==anchor.get(k) for k in ('end','filed','accn'))}
        if len(balances)>1:
            conflicts.append(tag)
        elif balances:
            value = next(iter(balances))
            if value >= 0:
                values[tag] = value
        for f in facts:
            same = all(f.get(k)==anchor.get(k) for k in ('end','filed','accn'))
            annual = False
            if f.get('start') and f['form'] in pilot.ANNUAL:
                duration = (pilot.date.fromisoformat(f['end'])-pilot.date.fromisoformat(f['start'])).days
                age = (pilot.date.fromisoformat(pilot.ASOF)-pilot.date.fromisoformat(f['end'])).days
                annual = 330<=duration<=400 and 0<=age<=550
            if same or annual:
                rows.append(dict(tag=tag,label=concept.get('label',''),period_start=f.get('start',''),
                                 period_end=f['end'],filed=f['filed'],accession=f['accn'],
                                 value_usd=f['val'],anchor_match=same))
    return values, conflicts, rows

def bounds(values):
    def best(group):
        pairs = [(values[t],t) for t in GROUPS[group] if t in values]
        return max(pairs) if pairs else (None,'')
    parts = {g:best(g) for g in GROUPS}
    # Max within each group prevents summing potentially overlapping tags.
    # Current and noncurrent balance-sheet categories are disjoint.
    cur, non, whole = (parts[g][0] for g in ('current_debt','noncurrent_debt','whole_debt'))
    candidates = [v for v in (cur,non,whole) if v is not None]
    if cur is not None and non is not None:
        candidates.append(cur+non)
    debt = max(candidates) if candidates else None
    return parts,debt

def audit(row, data):
    ticker,cik = row['ticker'],row['cik']
    out = dict(ticker=ticker,cik=cik,period_end=row.get('period_end',''),
               filing_date=row.get('filing_date',''),accession=row.get('accession',''),
               financial_status='UNVERIFIED',business_status='UNVERIFIED',
               identity_status='UNVERIFIED',ordinary_share_status='UNVERIFIED',
               trading212_status='UNVERIFIED',trade_permission='BLOCKED')
    if str(data.get('cik','')).zfill(10)!=cik:
        out['data_status']='CIK_MISMATCH'; return out,[]
    gaap=data.get('facts',{}).get(row.get('taxonomy',''),{})
    a=dict(end=row.get('period_end',''),filed=row.get('filing_date',''),accn=row.get('accession',''))
    if not a['filed'] or a['filed']>=pilot.ASOF:
        out['data_status']='INVALID_ANCHOR'; return out,[]
    values,conflicts,raw=evidence(gaap,a)
    assets=values.get('Assets')
    if not assets or assets<=0:
        out['data_status']='ASSETS_MISSING_OR_CONFLICT'; return out,[]
    parts,debt=bounds(values)
    cash,receivables=parts['cash'][0],parts['receivables'][0]
    out['assets']=assets
    for group,(value,tag) in parts.items():
        out[group+'_evidence_usd']=value
        out[group+'_tag']=tag
    out['debt_partial_pct']=pilot.ratio([debt],assets)
    out['cash_partial_pct']=pilot.ratio([cash],assets)
    out['cash_receivables_partial_pct']=pilot.ratio([cash,receivables],assets)
    flags=[]
    if conflicts: flags.append('CONFLICTING_TAGS')
    if (pilot.date.fromisoformat(pilot.ASOF)-pilot.date.fromisoformat(a['end'])).days>180:
        flags.append('STALE_STATEMENT')
    for key,limit in [('debt_partial_pct',100/3),('cash_partial_pct',100/3),('cash_receivables_partial_pct',50)]:
        v=out[key]
        if v is None: flags.append(key.upper()+'_MISSING')
        elif v>=limit: flags.append(key.upper()+'_REVIEW')
    out['conflicting_tags']=';'.join(conflicts)
    out['review_flags']=';'.join(flags)
    out['data_status']='RETRIEVED'
    return out,[dict(ticker=ticker,cik=cik,**r) for r in raw]

def main():
    with SOURCE.open(encoding='utf-8-sig',newline='') as f:
        source=list(csv.DictReader(f))
    assert len(source)==74 and len({r['ticker'] for r in source})==74
    assert all(r['signal_date']==pilot.ASOF and r['trade_permission']=='BLOCKED' for r in source)
    report,raw=[],[]
    for r in source:
        path=pilot.CACHE/f"CIK{r['cik']}.json"
        if not path.is_file(): raise SystemExit(f'Missing cached SEC file: {path.name}')
        result,evidence_rows=audit(r,json.loads(path.read_text(encoding='utf-8')))
        report.append(result); raw.extend(evidence_rows)
    assert all(r['trade_permission']=='BLOCKED' for r in report)
    assert all(r['filed']<pilot.ASOF for r in raw)
    raw=list({tuple(r.items()):r for r in raw}.values())
    OUT.mkdir(parents=True,exist_ok=True)
    pilot.write_csv(OUT/'accounting_review.csv',report)
    pilot.write_csv(OUT/'expanded_evidence.csv.gz',raw,True)
    print('\nSHARIA EVIDENCE AUDIT COMPLETE')
    print('Companies:',len(report))
    print('Valid balance-sheet anchors:',sum(r['data_status']=='RETRIEVED' for r in report))
    print('Expanded evidence facts:',len(raw))
    for key in ('current_debt_evidence_usd','noncurrent_debt_evidence_usd','whole_debt_evidence_usd','debt_partial_pct','cash_partial_pct','cash_receivables_partial_pct'):
        print(f'{key}: {sum(r.get(key) is not None for r in report)}/74')
    print('\nTICKER | PARTIAL DEBT % | CASH % | CASH + RECEIVABLES % | FLAGS')
    def fmt(v): return 'UNKNOWN' if v is None else f'{v:.2f}'
    for r in report:
        print(' | '.join([r['ticker'],fmt(r.get('debt_partial_pct')),fmt(r.get('cash_partial_pct')),fmt(r.get('cash_receivables_partial_pct')),r.get('review_flags',r['data_status'])]))
    print('Approved securities: 0; all trade permissions blocked.')
    print('Partial debt estimates are not complete debt totals or compliance certificates.')
    print('No network or trading endpoints used.')
    print(f'Results saved: {OUT}')

if __name__=='__main__': main()
