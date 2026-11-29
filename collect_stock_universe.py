import csv
import io
import re
import requests
from pathlib import Path
from datetime import date

root = Path.cwd()
out = root / "data/universe"
out.mkdir(parents=True, exist_ok=True)

base = "https://www.nasdaqtrader.com/dynamic/symdir/"

sources = [
    ("nasdaqlisted.txt", "Symbol"),
    ("otherlisted.txt", "ACT Symbol")
]

stocks = {}
ambiguous = []

for filename, symbol_column in sources:

    response = requests.get(base + filename, timeout=60)
    response.raise_for_status()

    reader = csv.DictReader(
        io.StringIO(response.text), delimiter="|"
    )

    required = {
        symbol_column, "Security Name", "ETF", "Test Issue"
    }

    if not required.issubset(reader.fieldnames or []):
        raise ValueError("Unexpected directory format.")

    for row in reader:

        ticker = (row.get(symbol_column) or "").strip()
        name = (row.get("Security Name") or "").strip()

        if not re.fullmatch(r"[A-Z]{1,5}(?:\.[A-Z])?", ticker):
            continue

        if row.get("ETF") != "N":
            continue

        if row.get("Test Issue") != "N":
            continue

        if re.search(
            r"\b(preferred|warrants?|rights?|units?|"
            r"depositary|depository|ADR|ADS|notes?|"
            r"debentures?)\b",
            name, re.I
        ):
            continue

        record = {
            "ticker": ticker,
            "name": name,
            "source": filename,
            "snapshot_date": date.today().isoformat(),
            "identity_status": "UNVERIFIED"
        }

        if re.search(
            r"\b(?:common stock|common shares?|"
            r"ordinary shares?|ordinary stock)\b",
            name, re.I
        ):
            stocks[ticker] = record
        else:
            ambiguous.append(record)

fields = [
    "ticker", "name", "source",
    "snapshot_date", "identity_status"
]

if not stocks:
    raise SystemExit("No candidate stocks recovered.")

with (out / "common_stock_current.csv").open(
    "w", newline="", encoding="utf-8"
) as f:
    writer = csv.DictWriter(f, fieldnames=fields)
    writer.writeheader()
    writer.writerows(stocks[t] for t in sorted(stocks))

with (out / "ambiguous_securities.csv").open(
    "w", newline="", encoding="utf-8"
) as f:
    writer = csv.DictWriter(f, fieldnames=fields)
    writer.writeheader()
    writer.writerows(ambiguous)

print("\nSTOCK UNIVERSE RECOVERY COMPLETE")
print("Candidate ordinary/common shares:", len(stocks))
print("Ambiguous securities excluded:", len(ambiguous))
print("Saved:", out)
print("All securities remain unverified.")
