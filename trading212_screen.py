import csv
import json
import requests
import tkinter as tk
from tkinter import ttk, messagebox
from pathlib import Path
from collections import defaultdict, Counter
from datetime import datetime, timezone

ROOT = Path.cwd()
OUT = ROOT / "results/trading212"
OUT.mkdir(parents=True, exist_ok=True)

def login():
    window = tk.Tk()
    window.title("AI Trading - Trading 212")
    window.geometry("520x320")
    window.resizable(False, False)
    window.attributes("-topmost", True)

    result = []

    ttk.Label(
        window,
        text="Trading 212 - Practice Account",
        font=("Segoe UI", 16, "bold")
    ).pack(pady=15)

    ttk.Label(window, text="API Key").pack()
    key = ttk.Entry(window, width=55, show="*")
    key.pack(pady=5)

    ttk.Label(window, text="API Secret").pack()
    secret = ttk.Entry(window, width=55, show="*")
    secret.pack(pady=5)

    visible = tk.BooleanVar(value=False)

    def toggle():
        mask = "" if visible.get() else "*"
        key.configure(show=mask)
        secret.configure(show=mask)

    ttk.Checkbutton(
        window,
        text="Show credentials",
        variable=visible,
        command=toggle
    ).pack(pady=5)

    def connect():
        k = key.get().strip()
        s = secret.get().strip()

        if not k or not s:
            messagebox.showerror(
                "Missing credentials",
                "Enter both credentials."
            )
            return

        result.extend([k, s])
        window.destroy()

    ttk.Button(
        window,
        text="Retrieve Instrument Catalogue",
        command=connect
    ).pack(pady=12)

    ttk.Label(
        window,
        text="Read-only. No orders. Credentials not saved."
    ).pack()

    key.focus_set()
    window.mainloop()

    if len(result) != 2:
        raise SystemExit("Login cancelled.")

    return result

key, secret = login()

url = (
    "https://demo.trading212.com"
    "/api/v0/equity/metadata/instruments"
)

response = requests.get(
    url,
    auth=(key, secret),
    timeout=60,
    allow_redirects=False
)

del key, secret

if response.status_code != 200:
    raise SystemExit(
        f"Trading 212 HTTP {response.status_code}"
    )

instruments = response.json()

if not isinstance(instruments, list) or not instruments:
    raise SystemExit("Unexpected instrument catalogue.")

retrieved = datetime.now(timezone.utc).isoformat()

lookup = defaultdict(list)

for instrument in instruments:
    if (
        instrument.get("type") == "STOCK"
        and instrument.get("currencyCode") == "USD"
    ):
        lookup[instrument.get("ticker", "")].append(
            instrument
        )

source = (
    ROOT / "results/full_universe_signals"
    / "momentum_shortlist.csv"
)

with source.open(encoding="utf-8-sig") as f:
    candidates = list(csv.DictReader(f))

results = []

for candidate in candidates:

    ticker = candidate["ticker"]
    matches = lookup.get(ticker + "_US_EQ", [])

    row = dict(candidate)

    row.update({
        "trading212_status": "UNVERIFIED",
        "instrument_id": "",
        "instrument_name": "",
        "isin": "",
        "catalogue_environment": "DEMO",
        "catalogue_retrieved_utc": retrieved,
        "trade_permission": "BLOCKED"
    })

    if len(matches) == 1 and matches[0].get("isin"):
        instrument = matches[0]

        row.update({
            "trading212_status": "CATALOGUE_MATCH",
            "instrument_id": instrument["ticker"],
            "instrument_name": instrument.get("name", ""),
            "isin": instrument.get("isin", "")
        })

    elif matches:
        row["trading212_status"] = "IDENTITY_REVIEW"

    else:
        row["trading212_status"] = "NO_EXACT_MATCH"

    results.append(row)

if not results:
    raise SystemExit("No momentum candidates.")

with (OUT / "instrument_catalogue.json").open(
    "w", encoding="utf-8"
) as f:
    json.dump(instruments, f)

with (OUT / "screened_candidates.csv").open(
    "w", newline="", encoding="utf-8"
) as f:
    writer = csv.DictWriter(
        f, fieldnames=list(results[0])
    )
    writer.writeheader()
    writer.writerows(results)

print("\nTRADING 212 SCREENING COMPLETE")
print("Catalogue instruments:", len(instruments))
print("Technical candidates:", len(results))

for status, count in Counter(
    r["trading212_status"] for r in results
).items():
    print(f"{status}: {count}")

print("\nTOP 20 CATALOGUE MATCHES")

matched = [
    r for r in results
    if r["trading212_status"] == "CATALOGUE_MATCH"
]

for r in matched[:20]:
    print(
        r["ticker"],
        r["momentum60_pct"],
        r["instrument_id"],
        r["isin"]
    )

print("\nApproved securities: 0")
print("All trade permissions blocked.")
print("No orders placed.")
print("Results saved:", OUT)
