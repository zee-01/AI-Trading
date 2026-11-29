from pathlib import Path
from collections import Counter
import pandas as pd

ROOT = Path.cwd()
OUT = ROOT / "results/decision_engine"
OUT.mkdir(parents=True, exist_ok=True)

def read(path):
    return pd.read_csv(
        path, dtype=str, keep_default_na=False
    )

technical = read(
    ROOT / "results/full_universe_signals/momentum_shortlist.csv"
)

platform = read(
    ROOT / "results/trading212/screened_candidates.csv"
)

dates = technical["signal_date"].unique()

if len(dates) != 1:
    raise ValueError("Mixed signal dates.")

asof = dates[0]

financial = read(
    ROOT / "results/current_sharia" / asof /
    "current_review_queue.csv"
)

for table in (technical, platform, financial):
    if table.ticker.duplicated().any():
        raise ValueError("Duplicate tickers.")

    if set(table.signal_date) != {asof}:
        raise ValueError("Signal date mismatch.")

if set(technical.ticker) != set(platform.ticker):
    raise ValueError("Platform candidate mismatch.")

technical["momentum60_pct"] = pd.to_numeric(
    technical.momentum60_pct, errors="raise"
)

technical = technical.sort_values(
    "momentum60_pct", ascending=False
)

broker = platform.set_index("ticker").to_dict("index")
sharia = financial.set_index("ticker").to_dict("index")

records = []

for rank, (_, stock) in enumerate(technical.iterrows(), 1):

    ticker = stock["ticker"]
    instrument = broker.get(ticker, {})
    evidence = sharia.get(ticker, {})

    market_open = stock["market_gate"].lower() == "true"

    matched = (
        instrument.get("trading212_status") == "CATALOGUE_MATCH"
        and bool(instrument.get("isin"))
    )

    reasons = ["SHARIA_UNVERIFIED", "IDENTITY_UNVERIFIED"]

    if not market_open:
        reasons.append("MARKET_REGIME_CLOSED")

    if not matched:
        reasons.append("NO_EXACT_PLATFORM_MATCH")

    if not evidence:
        reasons.append("FINANCIAL_SCREENING_REQUIRED")

    records.append({
        "rank": rank,
        "ticker": ticker,
        "signal_date": asof,
        "momentum60_pct": stock["momentum60_pct"],
        "close_usd": stock["close_usd"],
        "volatility20_pct": stock["volatility20_pct"],
        "market_gate": market_open,
        "catalogue_match": matched,
        "instrument_id": instrument.get("instrument_id", ""),
        "instrument_name": instrument.get("instrument_name", ""),
        "isin": instrument.get("isin", ""),
        "financial_review": evidence.get(
            "review_bucket", "NOT_SCREENED"
        ),
        "identity_status": "UNVERIFIED",
        "sharia_status": "UNVERIFIED",
        "trade_permission": "BLOCKED",
        "blocking_reasons": ";".join(reasons)
    })

results = pd.DataFrame(records)

available = results[results.catalogue_match].copy()

priority = available[
    available.financial_review.isin([
        "EVIDENCE_REQUIRED",
        "NOT_SCREENED"
    ])
].head(50)

assert (results.trade_permission == "BLOCKED").all()

results.to_csv(
    OUT / "master_decisions.csv", index=False
)

available.to_csv(
    OUT / "platform_shortlist.csv", index=False
)

priority.to_csv(
    OUT / "priority_review.csv", index=False
)

print("\nDECISION ENGINE COMPLETE")
print("Signal date:", asof)
print("Technical candidates:", len(results))
print("Platform matches:", len(available))
print("Financially screened:", len(financial))
print("Priority review candidates:", len(priority))

print("\nFINANCIAL REVIEW STATUS")

for status, count in Counter(
    available.financial_review
).items():
    print(f"{status}: {count}")

print("\nTOP 20 PRIORITY RESEARCH CANDIDATES")

print(
    priority[[
        "rank",
        "ticker",
        "momentum60_pct",
        "financial_review",
        "trade_permission"
    ]].head(20).round(2).to_string(index=False)
)

print("\nApproved securities: 0")
print("No orders placed.")
print("Results saved:", OUT)
