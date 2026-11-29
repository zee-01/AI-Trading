from pathlib import Path
import numpy as np
import pandas as pd

ROOT = Path.cwd()
SOURCE = ROOT / "data/alpaca/full_universe/daily_prices.csv"
OUT = ROOT / "results/full_universe_signals"
OUT.mkdir(parents=True, exist_ok=True)

df = pd.read_csv(SOURCE, parse_dates=["date"])

if df.duplicated(["date", "ticker"]).any():
    raise ValueError("Duplicate price records detected.")

cols = ["open", "high", "low", "close", "volume"]

if not np.isfinite(df[cols].to_numpy()).all():
    raise ValueError("Invalid market observations.")

if (df[cols[:4]] <= 0).any().any() or (df.volume < 0).any():
    raise ValueError("Invalid prices or volume.")

spy = df[df.ticker == "SPY"].sort_values("date")
sessions = pd.DatetimeIndex(spy.date)

if len(sessions) < 200:
    raise ValueError("Insufficient SPY market history.")

asof = sessions[-1]

spy_close = spy.close
spy_ma200 = spy_close.tail(200).mean()
spy_vol20 = spy_close.pct_change().tail(20).std(ddof=0)

market_gate = bool(
    spy_close.iloc[-1] > spy_ma200
    and spy_vol20 <= 0.025
)

records = []

for ticker, group in df.groupby("ticker"):

    if ticker == "SPY":
        continue

    g = group.set_index("date").sort_index().reindex(sessions)

    close = g.close
    previous = close.shift(1)

    returns = close / previous - 1
    overnight = g.open / previous - 1

    momentum = close.iloc[-1] / close.iloc[-61] - 1
    volatility = returns.tail(20).std(ddof=0)
    liquidity = (close * g.volume).tail(20).median()

    recent = g.tail(61)

    integrity = bool(
        recent[cols].notna().all().all()
        and (recent.volume > 0).all()
        and returns.tail(60).between(
            -1/3, 0.5, inclusive="neither"
        ).all()
        and overnight.tail(60).between(
            -1/3, 0.5, inclusive="neither"
        ).all()
    )

    flags = []

    if not np.isfinite(momentum):
        flags.append("MOMENTUM_MISSING")

    if not integrity:
        flags.append("INTEGRITY_FAILURE")

    if not np.isfinite(close.iloc[-1]) or close.iloc[-1] < 5:
        flags.append("PRICE_FILTER")

    if not np.isfinite(liquidity) or liquidity < 10_000_000:
        flags.append("LIQUIDITY_FILTER")

    if not np.isfinite(volatility) or volatility > 0.04:
        flags.append("VOLATILITY_FILTER")

    records.append({
        "ticker": ticker,
        "signal_date": asof.date().isoformat(),
        "close_usd": close.iloc[-1],
        "momentum60_pct": momentum * 100,
        "volatility20_pct": volatility * 100,
        "median_dollar_volume20": liquidity,
        "integrity_pass": integrity,
        "technical_pass": not flags,
        "technical_flags": ";".join(flags),
        "market_gate": market_gate,
        "identity_status": "UNVERIFIED",
        "sharia_status": "UNVERIFIED",
        "trading212_status": "UNVERIFIED",
        "trade_permission": "BLOCKED"
    })

results = pd.DataFrame(records)

results = results.sort_values(
    "momentum60_pct", ascending=False
)

candidates = results[
    results.technical_pass
].copy()

results.to_csv(
    OUT / "all_securities.csv", index=False
)

candidates.to_csv(
    OUT / "momentum_shortlist.csv", index=False
)

print("\nMOMENTUM SIGNAL GENERATION COMPLETE")
print("Signal date:", asof.date())
print("Companies analysed:", len(results))
print("Trading sessions:", len(sessions))
print("SPY close:", round(spy_close.iloc[-1], 2))
print("SPY MA200:", round(spy_ma200, 2))
print("SPY volatility:", round(spy_vol20 * 100, 2), "%")
print("Market regime:", "OPEN" if market_gate else "CLOSED")
print("Integrity passed:", int(results.integrity_pass.sum()))
print("Technical filters passed:", len(candidates))

print("\nTOP 15 TECHNICAL RESEARCH CANDIDATES")

display = [
    "ticker",
    "close_usd",
    "momentum60_pct",
    "volatility20_pct",
    "trade_permission"
]

print(
    candidates[display].head(15).round(2).to_string(index=False)
)

print("\nApproved securities: 0")
print("No orders placed.")
print("Results saved:", OUT)
