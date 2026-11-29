"""Reconstructed historical eligibility pilot. Research only; no orders."""
from pathlib import Path
import csv, gzip, json, math, re, time, argparse
from datetime import date, datetime, timezone
import requests

ROOT = Path(__file__).resolve().parent
ASOF = '2026-07-14'
OUT = ROOT / 'results' / 'sharia_recovery'
CACHE = ROOT / 'data' / 'sec' / 'companyfacts'
# Candidate ticker/CIK pairs transcribed from the completed eligibility rehearsal.
# These are candidate issuer mappings, NOT verified historical security identities.
SHORTLIST = '''AA 1675149
AAPL 320193
ABR 1253986
ADSK 769397
ASTH 1083446
AVAH 1832332
BAC 70858
BJRI 1013488
BLLN 2070849
BRKR 1109354
BTSG 1865782
CADL 1841387
CBRL 1067294
CHEF 1517175
CLS 1030894
CNC 1071739
CORT 1088856
CRWD 1535527
CVLT 1169561
CXW 1070985
DAN 26780
DDOG 1561550
DELL 1571996
DVA 927066
ESTA 1688757
EXTR 1078271
FA 1210677
FDX 1048911
FIVN 1288847
FROG 1800667
FTNT 1262039
FTRE 1965040
GOOGL 1652044
GTX 1735707
HNGE 1673743
HPE 1645590
HUM 49071
IART 917520
INTU 896878
JNJ 200406
LFST 1845257
LTH 1869198
MEC 1766368
MOH 1179929
MRVI 1823239
NSIT 932696
NTAP 1002047
NWPX 1001385
OKTA 1660134
OMDA 1611115
OSCR 1568651
OWL 1823945
PANW 1327567
PD 1568100
PGNY 1551306
PLNT 1637207
PTRN 1811935
QLYS 1107843
RBRK 1943896
RDVT 1720116
REAL 1573221
SM 893538
SNOW 1640147
SUPN 1356576
TDOC 1477449
TGTX 1001316
TWLO 1447669
URGN 1668243
UTHR 1082554
VCYT 1384101
VRNS 1361113
VSTS 1967649
XERS 1867096
XMTR 1657573'''
PAIRS = [(t, c.zfill(10)) for t, c in (line.split() for line in SHORTLIST.splitlines())]
FORMS = {'10-K','10-K/A','10-Q','10-Q/A','20-F','20-F/A','40-F','40-F/A'}
ANNUAL = {'10-K','10-K/A','20-F','20-F/A','40-F','40-F/A'}
TAGS = {
    'assets': ['Assets'],
    'cash': ['CashAndCashEquivalentsAtCarryingValue','CashAndCashEquivalents'],
    'receivables': ['AccountsReceivableNetCurrent','TradeReceivables'],
    'current_debt': ['DebtCurrent','CurrentBorrowings'],
    'long_term_debt': ['LongTermDebtNoncurrent','NoncurrentBorrowings'],
    'short_term_borrowings': ['ShortTermBorrowings'],
    'current_long_term_debt': ['LongTermDebtCurrent'],
    'finance_lease_current': ['FinanceLeaseLiabilityCurrent'],
    'finance_lease_noncurrent': ['FinanceLeaseLiabilityNoncurrent'],
    'short_term_investments': ['ShortTermInvestments'],
    'long_term_investments': ['LongTermInvestments'],
}
PATTERN = re.compile(r'debt|borrow|receivab|interestincome|interestrevenue|investment|cashandcash|financelease|commercialpaper|marketable|notespayable|revenue|interestand|interestearn|assets', re.I)

def valid(f):
    try:
        return (f.get('form') in FORMS and bool(f.get('accn'))
                and date.fromisoformat(f['end']) <= date.fromisoformat(f['filed']) < date.fromisoformat(ASOF)
                and isinstance(f.get('val'), (int,float)) and not isinstance(f['val'],bool)
                and math.isfinite(f['val']))
    except (KeyError, ValueError, TypeError):
        return False

def facts(gaap, tag):
    return gaap.get(tag, {}).get('units', {}).get('USD', [])

def anchor(gaap):
    rows = [f for f in facts(gaap,'Assets') if valid(f) and not f.get('start') and f['val']>0]
    if not rows: return None
    latest = max(rows, key=lambda f:(f['end'],f['filed'],f['accn']))
    return latest

def metric(gaap, tags, a):
    matches = []
    for tag in tags:
        values = {f['val'] for f in facts(gaap,tag) if valid(f) and not f.get('start')
                  and all(f.get(k)==a.get(k) for k in ('end','filed','accn'))}
        if len(values)>1: return None,'CONFLICT'
        if values: matches.append((next(iter(values)),tag))
    if not matches: return None,'MISSING'
    if len({v for v,t in matches})>1: return None,'CONFLICT'
    return matches[0]

def ratio(values, assets):
    if assets is None or assets<=0 or any(v is None or v<0 for v in values): return None
    return 100*sum(values)/assets

def extract(ticker,cik,data):
    row = dict(ticker=ticker,cik=cik,signal_date=ASOF,financial_status='UNVERIFIED',business_status='UNVERIFIED',identity_status='UNVERIFIED',ordinary_share_status='UNVERIFIED',trading212_status='UNVERIFIED',trade_permission='BLOCKED')
    if str(data.get('cik','')).zfill(10)!=cik:
        row['data_status']='CIK_IDENTITY_MISMATCH'; return row,[]
    row['company_name']=data.get('entityName','')
    options=[]
    for taxonomy in ('us-gaap','ifrs-full'):
        gaap=data.get('facts',{}).get(taxonomy,{})
        a=anchor(gaap)
        if a: options.append((taxonomy,gaap,a))
    if not options:
        row['data_status']='NO_ELIGIBLE_USD_BALANCE_SHEET'; return row,[]
    taxonomy,gaap,a=max(options,key=lambda x:(x[2]['end'],x[2]['filed']))
    age=(date.fromisoformat(ASOF)-date.fromisoformat(a['end'])).days
    row.update(taxonomy=taxonomy,period_end=a['end'],filing_date=a['filed'],accession=a['accn'],form=a['form'],statement_age_days=age,filing_url=f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{a['accn'].replace('-','')}/",data_status='RETRIEVED')
    for name,tags in TAGS.items():
        row[name],row[name+'_source']=metric(gaap,tags,a)
    row['cash_assets_pct']=ratio([row['cash']],row['assets'])
    row['receivables_cash_partial_pct']=ratio([row['cash'],row['receivables']],row['assets'])
    row['reported_debt_partial_pct']=ratio([row['current_debt'],row['long_term_debt']],row['assets'])
    flags=['STALE_BALANCE_SHEET'] if age>180 else []
    for key,limit in [('cash_assets_pct',33.333),('receivables_cash_partial_pct',50),('reported_debt_partial_pct',33.333)]:
        v=row[key]
        if v is None: flags.append(key.upper()+'_MISSING')
        elif v>=limit: flags.append(key.upper()+'_REVIEW')
    row['preliminary_flags']=';'.join(flags)
    raw=[]
    for tag,concept in gaap.items():
        if not PATTERN.search(tag): continue
        for f in facts(gaap,tag):
            if not valid(f): continue
            same=f['accn']==a['accn'] and f['end']==a['end']
            annual=False
            if f.get('start') and f['form'] in ANNUAL:
                try:
                    duration=(date.fromisoformat(f['end'])-date.fromisoformat(f['start'])).days
                    annual_age=(date.fromisoformat(ASOF)-date.fromisoformat(f['end'])).days
                    annual=330<=duration<=400 and 0<=annual_age<=550
                except ValueError: pass
            if same or annual:
                raw.append(dict(ticker=ticker,cik=cik,taxonomy=taxonomy,tag=tag,label=concept.get('label',''),period_start=f.get('start',''),period_end=f['end'],filed=f['filed'],accession=f['accn'],form=f['form'],value_usd=f['val']))
    return row,raw

def fetch(cik,session):
    path=CACHE/f'CIK{cik}.json'
    if path.exists(): return json.loads(path.read_text(encoding='utf-8'))
    for attempt in range(4):
        time.sleep(1)
        try:
            r=session.get(f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json',timeout=(15,90),allow_redirects=False)
        except (requests.Timeout,requests.ConnectionError):
            if attempt==3: raise
            time.sleep(10*(attempt+1)); continue
        if r.status_code==404: return None
        if r.status_code==403: raise SystemExit('SEC denied access (403). Stop; check fair-access requirements before retrying.')
        if r.status_code in (429,500,502,503,504):
            if attempt==3: raise SystemExit(f'SEC HTTP {r.status_code}; retry later. Cache retained.')
            time.sleep(max(30*(attempt+1),int(r.headers.get('Retry-After','0')) if r.headers.get('Retry-After','').isdigit() else 0)); continue
        if r.status_code!=200: raise SystemExit(f'Unexpected SEC HTTP {r.status_code}.')
        data=r.json()
        if str(data.get('cik','')).zfill(10)!=cik: return data
        tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(data),encoding='utf-8'); tmp.replace(path)
        return data

def write_csv(path,rows,compressed=False):
    fields=list(dict.fromkeys(k for row in rows for k in row))
    tmp=path.with_suffix(path.suffix+'.tmp')
    opener=gzip.open if compressed else open
    with opener(tmp,'wt',encoding='utf-8',newline='') as h:
        if fields:
            w=csv.DictWriter(h,fieldnames=fields); w.writeheader(); w.writerows(rows)
    tmp.replace(path)

def self_test():
    assert len(PAIRS)==74 and len({t for t,c in PAIRS})==74
    def f(v, filed='2026-05-01', end='2026-03-31'):
        return dict(val=v,filed=filed,end=end,accn='0000000001-26-000001',form='10-Q')
    g={tag:{'units':{'USD':rows}} for tag,rows in {'Assets':[f(100),f(1000,'2026-07-14','2026-06-30')], 'CashAndCashEquivalentsAtCarryingValue':[f(20)],'AccountsReceivableNetCurrent':[f(10)],'LongTermDebtNoncurrent':[f(9)]}.items()}
    r,raw=extract('TEST','0000000001',{'cik':1,'facts':{'us-gaap':g}})
    assert r['assets']==100 and r['cash_assets_pct']==20 and r['receivables_cash_partial_pct']==30
    assert r['reported_debt_partial_pct'] is None and r['trade_permission']=='BLOCKED'
    assert all(x['filed']<ASOF for x in raw)
    r,_=extract('TEST','0000000002',{'cik':1}); assert r['data_status']=='CIK_IDENTITY_MISMATCH'
    g['Assets']['units']['USD'].append(f(200)); r,_=extract('TEST','0000000001',{'cik':1,'facts':{'us-gaap':g}}); assert r['assets'] is None
    print('SELF TEST PASSED: 74 unique candidates, cutoff, missing debt, conflict and identity checks.')

def main():
    p=argparse.ArgumentParser(); p.add_argument('--self-test',action='store_true'); args=p.parse_args()
    self_test()
    if args.self_test: return
    OUT.mkdir(parents=True,exist_ok=True); CACHE.mkdir(parents=True,exist_ok=True)
    contact=input('Enter contact email for SEC fair access (not saved): ').strip()
    if '@' not in contact or any(c.isspace() for c in contact): raise SystemExit('Valid contact email required.')
    summary=[]; evidence=[]
    with requests.Session() as session:
        session.headers.update({'User-Agent':f'Personal Financial Research {contact}','Accept':'application/json'})
        for i,(ticker,cik) in enumerate(PAIRS,1):
            data=fetch(cik,session)
            if data is None:
                r=dict(ticker=ticker,cik=cik,signal_date=ASOF,data_status='NOT_FOUND',financial_status='UNVERIFIED',business_status='UNVERIFIED',identity_status='UNVERIFIED',ordinary_share_status='UNVERIFIED',trading212_status='UNVERIFIED',trade_permission='BLOCKED'); raw=[]
            else: r,raw=extract(ticker,cik,data)
            summary.append(r); evidence.extend(raw)
            print(f'[{i}/74] {ticker}: {r["data_status"]} | {r.get("period_end", "-")}',flush=True)
    assert len(summary)==74 and all(r['trade_permission']=='BLOCKED' for r in summary)
    assert all(r['filed']<ASOF for r in evidence)
    evidence=list({tuple(r.items()):r for r in evidence}.values())
    write_csv(OUT/'sharia_financial_summary.csv',summary)
    write_csv(OUT/'sharia_raw_financial_evidence.csv.gz',evidence,True)
    (OUT/'recovery_metadata.json').write_text(json.dumps(dict(asof=ASOF,retrieved_utc=datetime.now(timezone.utc).isoformat(),source='SEC current companyfacts API; historical filing cutoff',historical_identity_verified=False,real_orders_allowed=False,approved_securities=0),indent=2),encoding='utf-8')
    print('\nSHARIA RECOVERY PILOT COMPLETE')
    print(f'Companies reviewed: {len(summary)}')
    print(f'Balance sheets retrieved: {sum(r["data_status"]=="RETRIEVED" for r in summary)}')
    print(f'Raw financial facts: {len(evidence):,}')
    for k in ('cash','receivables','current_debt','long_term_debt','short_term_investments','long_term_investments'):
        print(f'{k}: {sum(r.get(k) is not None for r in summary)}/74')
    print('Approved securities: 0; all trade permissions blocked.')
    print(f'Results saved: {OUT}')

if __name__=='__main__': main()
