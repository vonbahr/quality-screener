#!/usr/bin/env python3
"""Fetch full US pool (2-50bn USD) and extend cached sample to 400 symbols.
Saves new per-symbol data into us_extra/ beside the screener cache.
"""
import json, time, sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

CACHE = Path("/home/user/tool-results/data-analysis/quality-screener")
EXTRA = CACHE / "us_extra"
EXTRA.mkdir(exist_ok=True)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from screen import Yahoo

y = Yahoo()
assert y.crumb, "no crumb"

pool = []
start = 0
while start < 8000:
    body = json.dumps({"size": 250, "offset": start, "sortField": "intradaymarketcap",
                       "sortType": "desc", "quoteType": "equity",
                       "query": {"operator": "and", "operands": [
                           {"operator": "eq", "operands": ["region", "us"]},
                           {"operator": "gt", "operands": ["marketcap", 2000000000]}]},
                       "userId": "", "userIdType": "guid"}).encode()
    url = (f"https://query1.finance.yahoo.com/v1/finance/screener?crumb={y.crumb}&start={start}&count=250")
    d = y.get(url, data=body) or {}
    res = d.get("finance", {}).get("result")
    if not res:
        break
    quotes = res[0].get("quotes", [])
    if not quotes:
        break
    pool += [{"symbol": q["symbol"], "name": q.get("shortName", ""), "mcap": q.get("marketCap"),
              "exch": q.get("exchange")} for q in quotes]
    start += 250
pool = [u for u in pool if u.get("mcap") and 2e9 <= u["mcap"] <= 50e9
        and "." not in u["symbol"] and "-" not in u["symbol"]
        and u.get("exch") in ("NMS", "NYQ")]
pool = sorted({u["symbol"]: u for u in pool}.values(), key=lambda x: -x["mcap"])
(EXTRA / "us_pool.json").write_text(json.dumps(pool))
print("full pool:", len(pool))

# full pool: every qualifying symbol (pool is ~1000, no sampling)
sample = pool
names = {u["symbol"]: u["name"] for u in sample}
(EXTRA / "us_sample400.json").write_text(json.dumps(sample))

cached = {f.stem[:-2] for f in (CACHE / "us_ts").glob("*_f.json")}
cached_shares = json.loads((CACHE / "us_ts" / "__shares.json").read_text()) if (CACHE / "us_ts" / "__shares.json").exists() else {}
todo = [u["symbol"] for u in sample if u["symbol"] not in cached]
print("to fetch:", len(todo), "cached:", len(sample) - len(todo))

def fetch(sym):
    out = {"sym": sym, "ok": []}
    # fundamentals
    if not (EXTRA / f"{sym}_f.json").exists():
        res = (y.timeseries(sym) or {}).get("timeseries", {}).get("result")
        if res:
            (EXTRA / f"{sym}_f.json").write_text(json.dumps(res))
            out["ok"].append("f")
    # monthly prices
    if not (EXTRA / f"{sym}_p.json").exists():
        d = y.chart_monthly(sym, "6y")
        if d:
            (EXTRA / f"{sym}_p.json").write_text(json.dumps(d))
            out["ok"].append("p")
    # shares + name
    qs = (y.quote_summary(sym) or {}).get("quoteSummary", {}).get("result") or [{}]
    qs = qs[0] if qs else {}
    so = (qs.get("defaultKeyStatistics", {}).get("sharesOutstanding") or {}).get("raw")
    nm = qs.get("price", {}).get("longName") or qs.get("price", {}).get("shortName") or names.get(sym, sym)
    px = qs.get("price", {}).get("regularMarketPrice")
    px = px.get("raw") if isinstance(px, dict) else px
    return sym, so, nm, px, out["ok"]

shares = dict(cached_shares)
done = 0
with ThreadPoolExecutor(max_workers=8) as ex:
    futs = {ex.submit(fetch, s): s for s in todo}
    for f in as_completed(futs):
        sym, so, nm, px, ok = f.result()
        if so:
            shares[sym] = {"shares": so, "name": nm}
        if px:
            shares.setdefault(sym, {}).setdefault("px", px)
        done += 1
        if done % 50 == 0:
            print("fetched", done, "/", len(todo), flush=True)
        time.sleep(0.05)

# fill names for cached syms missing name
for u in sample:
    if u["symbol"] in shares and not shares[u["symbol"]].get("name"):
        shares[u["symbol"]]["name"] = u["name"] or u["symbol"]
(EXTRA / "__shares.json").write_text(json.dumps(shares))
print("done. shares known for", sum(1 for u in sample if u["symbol"] in shares), "of", len(sample))
