"""Local paper portfolio scaffold. No brokerage, network or real order code.
Only the isolated in-memory synthetic test can create simulated fills.
The persistent ledger is deliberately read-only for fills until a verified
current signal, compliance and pricing adapter is implemented.
"""
import argparse
import csv
import sqlite3
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QUEUE = ROOT / 'results' / 'sharia_review_queue' / 'historical_review_queue.csv'
DB = ROOT / 'data' / 'paper' / 'portfolio.sqlite3'
PORTFOLIOS = ('Momentum', 'MediumAI', 'Benchmark')
CAPITAL = 100_000  # GBP pennies
MAX_POSITIONS = 10
FEE_RATE = Decimal('0.005')  # each side, research assumption

SCHEMA = '''
CREATE TABLE IF NOT EXISTS portfolio (
 name TEXT PRIMARY KEY, cash_pence INTEGER NOT NULL CHECK(cash_pence >= 0));
CREATE TABLE IF NOT EXISTS position (
 portfolio TEXT NOT NULL REFERENCES portfolio(name), symbol TEXT NOT NULL,
 quantity TEXT NOT NULL, cost_pence INTEGER NOT NULL CHECK(cost_pence > 0),
 PRIMARY KEY(portfolio,symbol));
CREATE TABLE IF NOT EXISTS fill (
 id TEXT PRIMARY KEY, portfolio TEXT NOT NULL REFERENCES portfolio(name),
 symbol TEXT NOT NULL, side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
 quantity TEXT NOT NULL, price_gbp TEXT NOT NULL, gross_pence INTEGER NOT NULL,
 fee_pence INTEGER NOT NULL, cash_delta_pence INTEGER NOT NULL);
'''

def setup(conn):
    conn.execute('PRAGMA foreign_keys = ON')
    with conn:
        conn.executescript(SCHEMA)
        conn.executemany('INSERT OR IGNORE INTO portfolio VALUES (?,?)',
                         [(n,CAPITAL) for n in PORTFOLIOS])

def gbp(pence):
    return f'GBP {Decimal(pence)/100:,.2f}'

def pence(amount):
    return int((amount*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))

def amount(value):
    value = Decimal(str(value))
    if not value.is_finite() or value <= 0:
        raise ValueError('Amount must be positive and finite')
    return value

class Ledger:
    def __init__(self, conn):
        self.conn = conn
        setup(conn)
        # Only a transient in-memory database may execute test fills.
        self.synthetic = not conn.execute('PRAGMA database_list').fetchone()[2]

    def cash(self, name):
        row = self.conn.execute('SELECT cash_pence FROM portfolio WHERE name=?',(name,)).fetchone()
        if row is None: raise ValueError('Unknown portfolio')
        return row[0]

    def fill(self, event, name, symbol, side, qty, price, *, eligible=False):
        if not self.synthetic:
            raise PermissionError('Persistent ledger fills are disabled')
        if not eligible or not symbol.startswith('TEST_'):
            raise PermissionError('Unverified security or non-fictional instrument')
        if name not in ('Momentum','MediumAI'):
            raise PermissionError('Benchmark is a reference, not a trade account')
        q, px = amount(qty), amount(price)
        gross = pence(q*px)
        if gross <= 0: raise ValueError('Trade rounds to zero')
        fee = pence(Decimal(gross)/100*FEE_RATE)
        with self.conn:
            self.conn.execute('BEGIN IMMEDIATE')
            if self.conn.execute('SELECT 1 FROM fill WHERE id=?',(event,)).fetchone():
                raise ValueError('Duplicate event')
            cash = self.cash(name)
            pos = self.conn.execute('SELECT quantity,cost_pence FROM position WHERE portfolio=? AND symbol=?',(name,symbol)).fetchone()
            if side == 'BUY':
                if pos: raise ValueError('Duplicate position')
                count, invested = self.conn.execute('SELECT COUNT(*),COALESCE(SUM(cost_pence),0) FROM position WHERE portfolio=?',(name,)).fetchone()
                # Initial-cycle limits only; no subsequent rebalancing implemented.
                cost = gross + fee
                if count >= MAX_POSITIONS or cost > CAPITAL//40 or invested+cost > CAPITAL//4 or cost > cash:
                    raise ValueError('Position, exposure or cash limit')
                self.conn.execute('INSERT INTO position VALUES (?,?,?,?)',(name,symbol,str(q),cost))
                delta = -cost
            elif side == 'SELL':
                if not pos or Decimal(pos[0]) != q:
                    raise ValueError('Full exit of existing position required; no shorting')
                self.conn.execute('DELETE FROM position WHERE portfolio=? AND symbol=?',(name,symbol))
                delta = gross-fee
            else:
                raise ValueError('Unknown side')
            self.conn.execute('UPDATE portfolio SET cash_pence=? WHERE name=?',(cash+delta,name))
            self.conn.execute('INSERT INTO fill VALUES (?,?,?,?,?,?,?,?,?)',(event,name,symbol,side,str(q),str(px),gross,fee,delta))

    def status(self):
        print('PORTFOLIO | CASH | POSITIONS | OPEN COST BASIS')
        for name in PORTFOLIOS:
            count,cost=self.conn.execute('SELECT COUNT(*),COALESCE(SUM(cost_pence),0) FROM position WHERE portfolio=?',(name,)).fetchone()
            print(f'{name} | {gbp(self.cash(name))} | {count} | {gbp(cost)}')
        print('Recorded fills:',self.conn.execute('SELECT COUNT(*) FROM fill').fetchone()[0])


def self_test():
    with closing(sqlite3.connect(':memory:')) as conn:
        l=Ledger(conn)
        def rejected(fn, exc):
            try: fn()
            except exc: return
            raise AssertionError('Expected rejection')
        rejected(lambda:l.fill('bad','Momentum','TEST_A','BUY',1,20),PermissionError)
        rejected(lambda:l.fill('bad2','Momentum','AAPL','BUY',1,20,eligible=True),PermissionError)
        rejected(lambda:l.fill('bad3','Momentum','TEST_A','BUY',1,25,eligible=True),ValueError)
        rejected(lambda:l.fill('bad4','Benchmark','TEST_A','BUY',1,20,eligible=True),PermissionError)
        l.fill('buy1','Momentum','TEST_A','BUY',1,20,eligible=True)
        assert l.cash('Momentum')==97990
        rejected(lambda:l.fill('buy1','Momentum','TEST_B','BUY',1,20,eligible=True),ValueError)
        rejected(lambda:l.fill('bad5','Momentum','TEST_A','BUY',1,20,eligible=True),ValueError)
        rejected(lambda:l.fill('bad6','Momentum','TEST_B','SELL',1,20,eligible=True),ValueError)
        for i in range(9): l.fill(f'b{i}','Momentum',f'TEST_{i}','BUY',1,20,eligible=True)
        rejected(lambda:l.fill('extra','Momentum','TEST_X','BUY',1,20,eligible=True),ValueError)
        assert l.cash('Momentum')==79900
        l.fill('sell1','Momentum','TEST_A','SELL',1,22,eligible=True)
        assert l.cash('Momentum')==82089
        assert l.cash('MediumAI')==CAPITAL and l.cash('Benchmark')==CAPITAL
        assert conn.execute('SELECT COUNT(*) FROM fill').fetchone()[0]==11
        assert conn.execute('SELECT SUM(cash_delta_pence) FROM fill').fetchone()[0]==l.cash('Momentum')-CAPITAL
        print('SELF TEST PASSED: fees, cash reconciliation, position limits, duplicate events, no shorting, eligibility rejection and separate portfolios.')


def review_status():
    if not QUEUE.is_file():
        print('Historical review queue missing; all securities remain blocked.')
        print('Run sharia_review_queue.py separately to recover the review list.')
        return
    with QUEUE.open(encoding='utf-8-sig',newline='') as f:
        rows=list(csv.DictReader(f))
    if not rows or any(r.get('trade_permission')!='BLOCKED' for r in rows):
        print('Review queue missing expected blocked status; not used for approval.')
        return
    print(f'Historical review queue: {len(rows)} records; all blocked.')
    print('Historical reviews cannot authorise current paper positions.')


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--self-test',action='store_true')
    args=p.parse_args()
    self_test()
    if args.self_test: return
    review_status()
    DB.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(DB)) as conn:
        ledger=Ledger(conn)
        ledger.status()
        try:
            ledger.fill('blocked','Momentum','TEST_A','BUY',1,20,eligible=True)
        except PermissionError:
            print('Persistent fill lock: PASS')
        else:
            raise AssertionError('Persistent ledger must reject fills')
    print('PAPER PORTFOLIO INITIALISED')
    print('No market data, broker connection or orders. Benchmark not started.')
    print('GBP ledger:',DB)

if __name__=='__main__': main()
