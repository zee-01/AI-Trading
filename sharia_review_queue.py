"""Offline historical review queue; no compliance approval or trading."""
import argparse
import csv
import json
import math
from pathlib import Path
from datetime import date
from collections import Counter
import recover_sharia_pilot as pilot

ROOT = Path(__file__).resolve().parent
OUT = ROOT/'results'/'sharia_review_queue'
SOURCE = ROOT/'results'/'sharia_recovery'/'sharia_financial_summary.csv'
AUDIT = ROOT/'results'/'sharia_evidence_audit'/'accounting_review.csv'
REVENUE = ('RevenueFromContractWithCustomerExcludingAssessedTax','Revenues','SalesRevenueNet','Revenue')
INTEREST = ('InterestIncomeNonoperating','InterestIncome','InterestRevenue')
MIXED = ('InterestAndInvestmentIncome','InvestmentIncomeInterest')
# Historical research priority only, not a current signal or recommendation.
PRIORITY = 'DELL DDOG OKTA PANW FROG PTRN HNGE XMTR CORT HUM FTNT VRNS CRWD OSCR QLYS SNOW HPE CADL MRVI EXTR FA CBRL TWLO BTSG NTAP LFST REAL'.split()
BUSINESS_REVIEW = {'BAC':'Conventional banking','OWL':'Asset management / finance','ABR':'Mortgage finance','HUM':'Health insurance','OSCR':'Health insurance','CNC':'Managed care / insurance','MOH':'Managed care / insurance','BJRI':'Restaurant revenue mix','CBRL':'Restaurant revenue mix','CHEF':'Food distribution revenue mix'}

def read(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))

def number(x):
    try:
        v=float(x)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):
        return None

def annual(f):
    if not pilot.valid(f) or f['form'] not in pilot.ANNUAL or not f.get('start'):
        return False
    try:
        duration=(date.fromisoformat(f['end'])-date.fromisoformat(f['start'])).days
        age=(date.fromisoformat(pilot.ASOF)-date.fromisoformat(f['end'])).days
        return 330<=duration<=400 and 0<=age<=550
    except ValueError:
        return False

def key(f):
    return tuple(f[k] for k in ('start','end','filed','accn'))

def annual_evidence(gaap):
    # Fix a single annual period AND accession before comparing flows.
    revenue=[f for t in REVENUE for f in pilot.facts(gaap,t) if annual(f) and f['val']>0]
    if not revenue:
        return {'annual_status':'REVENUE_MISSING'}
    anchor=max(revenue,key=lambda f:(f['end'],f['filed'],f['accn'],f['start']))
    k=key(anchor)
    def get(tags):
        found={t:{f['val'] for f in pilot.facts(gaap,t) if annual(f) and key(f)==k} for t in tags}
        found={t:v for t,v in found.items() if v}
        vals=set().union(*found.values()) if found else set()
        if len(vals)!=1:
            return None,';'.join(found), 'CONFLICT' if vals else 'MISSING'
        return next(iter(vals)),';'.join(found),'REPORTED'
    rev,rt,rs=get(REVENUE); inc,it,ins=get(INTEREST); mix,mt,ms=get(MIXED)
    ratio=100*inc/rev if rev is not None and rev>0 and inc is not None and inc>=0 else None
    return dict(annual_status=f'REVENUE_{rs};INTEREST_{ins}',annual_start=k[0],annual_end=k[1],annual_filed=k[2],annual_accession=k[3],annual_revenue_usd=rev,revenue_tags=rt,reported_interest_usd=inc,interest_tags=it,mixed_income_usd=mix,mixed_income_tags=mt,mixed_income_status=ms,reported_interest_revenue_pct=ratio)

def classify(row, ev):
    flags=[]
    for field,limit in [('debt_partial_pct',33.333),('cash_partial_pct',33.333),('cash_receivables_partial_pct',50)]:
        v=number(row.get(field))
        if v is None: flags.append(field+'_UNKNOWN')
        elif v>=limit: flags.append(field+'_THRESHOLD_REVIEW')
        elif v==0 and field=='debt_partial_pct': flags.append('ZERO_PARTIAL_DEBT_VERIFY')
    if row.get('conflicting_tags'): flags.append('ACCOUNTING_CONFLICT')
    if 'STALE_STATEMENT' in row.get('review_flags',''): flags.append('STALE_STATEMENT')
    i=number(ev.get('reported_interest_revenue_pct'))
    if i is None: flags.append('INTEREST_INCOME_UNKNOWN')
    elif i>5: flags.append('INTEREST_THRESHOLD_REVIEW')
    # Combined interest plus prohibited revenue is not inferred from an interest-only tag.
    flags.extend(['FULL_DEBT_AND_INTEREST_BEARING_ASSETS_UNVERIFIED','PROHIBITED_INCOME_UNVERIFIED','BUSINESS_ACTIVITY_UNVERIFIED','SECURITY_IDENTITY_UNVERIFIED','TRADING212_UNVERIFIED'])
    t=row['ticker']
    if t in BUSINESS_REVIEW: flags.append('BUSINESS_SECTOR_REVIEW')
    bucket=('THRESHOLD_REVIEW' if any(x.endswith('_THRESHOLD_REVIEW') for x in flags)
            else 'BUSINESS_REVIEW' if t in BUSINESS_REVIEW else 'EVIDENCE_REQUIRED')
    return bucket,';'.join(flags)

def filing_url(cik,acc):
    return f'https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace("-", "")}/' if acc else ''

def main():
    src=read(SOURCE); audit=read(AUDIT)
    expected=set(pilot.PAIRS)
    for rows in (src,audit):
        assert len(rows)==len(expected) and {(r['ticker'],r['cik']) for r in rows}==expected
        assert all(r['trade_permission']=='BLOCKED' for r in rows)
    by={r['ticker']:r for r in audit}; out=[]
    for s in src:
        r=by[s['ticker']]; t,cik=s['ticker'],s['cik']
        assert s['signal_date']==pilot.ASOF
        assert s['filing_date']<pilot.ASOF and s['filing_date']==r['filing_date']
        assert s['accession']==r['accession'] and s['period_end']==r['period_end']
        data=json.loads((pilot.CACHE/f'CIK{cik}.json').read_text(encoding='utf-8'))
        assert str(data.get('cik','')).zfill(10)==cik
        gaap=data.get('facts',{}).get(s['taxonomy'],{})
        ev=annual_evidence(gaap)
        bucket,flags=classify(r,ev)
        out.append(dict(ticker=t,cik=cik,company_name=s.get('company_name',''),asof=pilot.ASOF,
            review_priority=PRIORITY.index(t)+1 if t in PRIORITY else 999,
            review_bucket=bucket,review_flags=flags,business_review_hint=BUSINESS_REVIEW.get(t,''),
            balance_sheet_end=s['period_end'],balance_sheet_filed=s['filing_date'],balance_sheet_url=filing_url(cik,s['accession']),
            debt_partial_pct=r.get('debt_partial_pct',''),cash_partial_pct=r.get('cash_partial_pct',''),
            cash_receivables_partial_pct=r.get('cash_receivables_partial_pct',''),**ev,
            annual_filing_url=filing_url(cik,ev.get('annual_accession','')),
            verified_total_debt_usd='',verified_cash_interest_assets_usd='',verified_cash_receivables_usd='',
            verified_interest_prohibited_income_usd='',verified_prohibited_business_revenue_pct='',
            verification_source='',verification_notes='',financial_status='UNVERIFIED',business_status='UNVERIFIED',identity_status='UNVERIFIED',ordinary_share_status='UNVERIFIED',trading212_status='UNVERIFIED',trade_permission='BLOCKED'))
    out.sort(key=lambda r:(r['review_bucket']!='EVIDENCE_REQUIRED',r['review_priority'],r['ticker']))
    OUT.mkdir(parents=True,exist_ok=True)
    pilot.write_csv(OUT/'historical_review_queue.csv',out)
    print('SHARIA REVIEW QUEUE COMPLETE')
    print('Companies:',len(out))
    for k,v in Counter(r['review_bucket'] for r in out).items(): print(f'{k}: {v}')
    print('Annual revenue evidence:',sum(r.get('annual_revenue_usd') is not None for r in out))
    print('Matching interest ratio evidence:',sum(r.get('reported_interest_revenue_pct') is not None for r in out))
    print('Zero partial debt estimates:',sum(number(r['debt_partial_pct'])==0 for r in out))
    print('Priority evidence review (not approved):')
    for r in out[:15]: print(r['ticker'],r['review_bucket'],r['annual_status'])
    print('Approved securities: 0; all blocked. No network or orders.')
    print('Results:',OUT/'historical_review_queue.csv')

def self_test():
    def f(v,acc='1',filed='2026-02-01'):
        return dict(val=v,start='2025-01-01',end='2025-12-31',filed=filed,accn=acc,form='10-K')
    g={t:{'units':{'USD':fs}} for t,fs in {'Revenues':[f(100)],'InterestIncome':[f(4),f(99,'2'),f(100,'1','2026-07-14')]}.items()}
    e=annual_evidence(g); assert e['reported_interest_revenue_pct']==4
    g['InterestIncome']['units']['USD'].append(f(7)); assert annual_evidence(g)['reported_interest_revenue_pct'] is None
    bucket,flags=classify({'ticker':'TEST','debt_partial_pct':'0','cash_partial_pct':'10','cash_receivables_partial_pct':'20'},e)
    assert 'ZERO_PARTIAL_DEBT_VERIFY' in flags and bucket=='EVIDENCE_REQUIRED'
    assert classify({'ticker':'TEST','debt_partial_pct':'33.333'},e)[0]=='THRESHOLD_REVIEW'
    print('SELF TEST PASSED: matching filing, cutoff, conflict, zero debt and threshold checks.')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--self-test',action='store_true');args=p.parse_args()
    self_test()
    if not args.self_test: main()
