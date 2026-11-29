from pathlib import Path
from collections import defaultdict, Counter
import csv
import requests
import re
import time

import recover_sharia_pilot as pilot
import sharia_evidence_audit as audit
import sharia_review_queue as review

ROOT = Path.cwd()

source = ROOT / "results/full_universe_signals/momentum_shortlist.csv"

with source.open(encoding="utf-8-sig") as f:
    candidates = list(csv.DictReader(f))[:50]

if not candidates:
    raise SystemExit("No technical candidates found.")

dates = {r["signal_date"] for r in candidates}

if len(dates) != 1:
    raise SystemExit("Mixed signal dates.")

pilot.ASOF = dates.pop()

pilot.CACHE = (
    ROOT / "data/sec/current_companyfacts" / pilot.ASOF
)

pilot.CACHE.mkdir(parents=True, exist_ok=True)

out = ROOT / "results/current_sharia" / pilot.ASOF
out.mkdir(parents=True, exist_ok=True)

contact = input("SEC contact email: ").strip()

if "@" not in contact or any(c.isspace() for c in contact):
    raise SystemExit("Valid contact email required.")

results = []
raw = []

with requests.Session() as session:

    session.headers.update({
        "User-Agent": f"Personal Financial Research {contact}",
        "Accept": "application/json"
    })

    response = session.get(
        "https://www.sec.gov/files/company_tickers.json",
        timeout=60,
        allow_redirects=False
    )

    response.raise_for_status()

    mapping = defaultdict(set)

    for item in response.json().values():
        ticker = item["ticker"].upper()
        cik = str(item["cik_str"]).zfill(10)
        mapping[ticker].add(cik)

    for rank, candidate in enumerate(candidates, 1):

        ticker = candidate["ticker"]

        row = dict(
            ticker=ticker,
            rank=rank,
            signal_date=pilot.ASOF,
            momentum60_pct=candidate["momentum60_pct"],
            market_gate=candidate["market_gate"],
            identity_status="UNVERIFIED",
            ordinary_share_status="UNVERIFIED",
            financial_status="UNVERIFIED",
            business_status="UNVERIFIED",
            trading212_status="UNVERIFIED",
            trade_permission="BLOCKED"
        )

        matches = mapping.get(ticker.upper(), set())

        if len(matches) != 1:

            row["review_bucket"] = "IDENTITY_REVIEW"

        else:

            cik = next(iter(matches))
            row["cik"] = cik

            data = pilot.fetch(cik, session)

            if data is None:

                row["review_bucket"] = "SEC_DATA_MISSING"

            else:

                summary, evidence = pilot.extract(
                    ticker, cik, data
                )

                row.update(summary)
                raw.extend(evidence)

                if summary.get("data_status") != "RETRIEVED":

                    row["review_bucket"] = "EVIDENCE_REQUIRED"

                else:

                    accounting, extra = audit.audit(
                        summary, data
                    )

                    row.update(accounting)

                    gaap = data.get("facts", {}).get(
                        summary["taxonomy"], {}
                    )

                    annual = review.annual_evidence(gaap)

                    row.update(annual)

                    bucket, flags = review.classify(
                        accounting, annual
                    )

                    row["review_bucket"] = bucket
                    row["review_flags"] = flags

                    row["annual_filing_url"] = review.filing_url(
                        cik, annual.get("annual_accession", "")
                    )

        row["trade_permission"] = "BLOCKED"

        results.append(row)

        print(
            f"[{rank}/{len(candidates)}] "
            f"{ticker}: {row['review_bucket']}",
            flush=True
        )

assert all(
    r["trade_permission"] == "BLOCKED"
    for r in results
)

pilot.write_csv(
    out / "current_review_queue.csv", results
)

pilot.write_csv(
    out / "financial_evidence.csv.gz", raw, True
)

print("\nCURRENT SHARIA SCREENING COMPLETE")
print("Signal date:", pilot.ASOF)
print("Candidates reviewed:", len(results))
print("Financial facts:", len(raw))

for bucket, count in Counter(
    r["review_bucket"] for r in results
).items():
    print(f"{bucket}: {count}")

print("Approved securities: 0")
print("No orders placed.")
print("Results saved:", out)
