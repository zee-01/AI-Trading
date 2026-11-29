import csv
import math
import getpass
import requests
from pathlib import Path
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo

root = Path.cwd()

queue = root / "results/sharia_review_queue/historical_review_queue.csv"

with queue.open(encoding="utf-8-sig") as f:
    symbols = sorted({r["ticker"] for r in csv.DictReader(f)} | {"SPY"})

out = root / "data/alpaca/recovery"
out.mkdir(parents=True, exist_ok=True)

def alpaca_login():
    import tkinter as tk
    from tkinter import ttk, messagebox

    window = tk.Tk()
    window.title("AI Trading - Alpaca Login")
    window.geometry("520x320")
    window.resizable(False, False)
    window.attributes("-topmost", True)

    result = []

    ttk.Label(
        window,
        text="Alpaca Paper Trading",
        font=("Segoe UI", 18, "bold")
    ).pack(pady=15)

    ttk.Label(window, text="API Key ID").pack()

    key_entry = ttk.Entry(window, width=55, show="*")
    key_entry.pack(pady=5)

    ttk.Label(window, text="Secret Key").pack()

    secret_entry = ttk.Entry(window, width=55, show="*")
    secret_entry.pack(pady=5)

    visible = tk.BooleanVar(value=False)

    def toggle_visibility():
        mask = "" if visible.get() else "*"
        key_entry.configure(show=mask)
        secret_entry.configure(show=mask)

    ttk.Checkbutton(
        window,
        text="Show credentials",
        variable=visible,
        command=toggle_visibility
    ).pack(pady=5)

    def connect():
        k = key_entry.get().strip()
        s = secret_entry.get().strip()

        if not k or not s:
            messagebox.showerror(
                "Missing credentials",
                "Enter both API credentials."
            )
            return

        result.extend([k, s])
        window.destroy()

    ttk.Button(
        window,
        text="Connect & Retrieve Market Data",
        command=connect
    ).pack(pady=12)

    ttk.Label(
        window,
        text="Credentials are not saved. Market data only."
    ).pack()

    key_entry.focus_set()
    window.bind("<Return>", lambda event: connect())
    window.mainloop()

    if len(result) != 2:
        raise SystemExit("Login cancelled.")

    return result[0], result[1]

key, secret = alpaca_login()

if not key or not secret:
    raise SystemExit("Credentials required.")

ny = ZoneInfo("America/New_York")
end_day = datetime.now(ny).date() - timedelta(days=1)
start_day = end_day - timedelta(days=400)

end = datetime.combine(end_day, time(23,59,59), tzinfo=ny)

url = "https://data.alpaca.markets/v2/stocks/bars"

headers = {
    "APCA-API-KEY-ID": key,
    "APCA-API-SECRET-KEY": secret
}

rows = []
seen = set()

with requests.Session() as session:
    for offset in range(0, len(symbols), 25):
        batch = symbols[offset:offset+25]

        params = {
            "symbols": ",".join(batch),
            "timeframe": "1Day",
            "start": start_day.isoformat(),
            "end": end.isoformat(),
            "feed": "sip",
            "adjustment": "split",
            "asof": "-",
            "limit": 10000,
            "sort": "asc"
        }

        tokens = set()

        while True:
            response = session.get(
                url, headers=headers, params=params,
                timeout=60, allow_redirects=False
            )

            if response.status_code != 200:
                raise SystemExit(
                    f"Alpaca request failed: HTTP {response.status_code}"
                )

            payload = response.json()

            for symbol, bars in (payload.get("bars") or {}).items():
                for b in bars:
                    date = datetime.fromisoformat(
                        b["t"].replace("Z", "+00:00")
                    ).astimezone(ny).date().isoformat()

                    values = [b[k] for k in ("o","h","l","c","v")]

                    if not all(math.isfinite(x) for x in values):
                        raise ValueError("Non-finite market data")

                    o,h,l,c,v = values

                    if min(o,h,l,c) <= 0 or v < 0:
                        raise ValueError("Invalid market data")

                    identity = (symbol, date)

                    if identity in seen:
                        raise ValueError("Duplicate daily bar")

                    seen.add(identity)
                    rows.append([date,symbol,o,h,l,c,v])

            token = payload.get("next_page_token")

            if not token:
                break

            if token in tokens:
                raise ValueError("Repeated pagination token")

            tokens.add(token)
            params["page_token"] = token

        print(f"Batch completed: {min(offset+25,len(symbols))}/{len(symbols)}")

if not rows:
    raise SystemExit("No market data received.")

target = out / "daily_prices.csv"
temporary = out / "daily_prices.tmp"

with temporary.open("w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["date","ticker","open","high","low","close","volume"])
    writer.writerows(sorted(rows))

temporary.replace(target)

covered = {r[1] for r in rows}

print("\nMARKET DATA RECOVERY COMPLETE")
print("Symbols requested:", len(symbols))
print("Symbols retrieved:", len(covered))
print("Daily observations:", len(rows))
print("First date:", min(r[0] for r in rows))
print("Latest date:", max(r[0] for r in rows))
print("Missing symbols:", sorted(set(symbols)-covered))
print("Feed: SIP")
print("Currency: USD")
print("Saved:", target)
print("No orders placed.")
