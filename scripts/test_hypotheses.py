#!/usr/bin/env python3
"""Test hypothesis 1 (universe too narrow) and hypothesis 2 (signal doesn't
fit US growth stocks) on the widened 400-symbol US universe."""
import json, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screen import series_map, fy_metrics
from backtest import simulate, fye_avail_month

CACHE = Path("/home/user/tool-results/data-analysis/quality-screener")
EXTRA = CACHE / "us_extra"
rf, fx = 0.0529, {"USD": 10.245, "SEK": 1.0}

sample = json.loads((EXTRA / "us_sample400.json").read_text())
shares = json.loads((EXTRA / "__shares.json").read_text())

names, metrics, closes = {}, {}, {}

def read_sym(u):
    sym = u["symbol"]
    res = None
    for f in [CACHE / "us_ts" / f"{sym}_f.json", EXTRA / f"{sym}_f.json"]:
        if f.exists():
            res = json.loads(f.read_text())
            break
    if not res:
        return
    d = series_map(res)
    for fye in (d.get("annualTotalRevenue") or {}):
        m = fy_metrics(d, fye, rf, fx, "US")
        if m:
            metrics.setdefault(sym, {})[fye] = m
    for f in [CACHE / "us_ts" / f"{sym}_p.json", EXTRA / f"{sym}_p.json"]:
        if f.exists():
            dd = json.loads(f.read_text())
            if isinstance(dd, dict) and dd:
                closes[sym] = dd   # already {YYYY-MM: close}
                break

with ThreadPoolExecutor(max_workers=16) as ex:
    list(ex.map(read_sym, sample))

for u in sample:
    sym = u["symbol"]
    names[sym] = shares.get(sym, {}).get("name") or u.get("name", sym)
    sh = shares.get(sym, {}).get("shares")
    if sh:
        shares[sym] = sh
print("400-universe: metrics for", len(metrics), "symbols, closes for", len(closes))

sp = json.loads((EXTRA / "us_pool.json").read_text()) if False else None
idx = json.loads((CACHE / "us_ts" / "spx.json").read_text())
idx = {__import__("datetime").datetime.fromtimestamp(t).strftime("%Y-%m"): c
       for t, c in zip(idx["timestamp"], idx["indicators"]["quote"][0]["close"]) if c}

md = simulate("US", names, shares, closes, idx, metrics, rf)
print("\n=== Hypothes 1: wider universe (400) monthly rotation, top-n ===")
print(f"{'n':>3} {'total%':>8} {'cagr%':>7} {'hit%':>5} {'maxdd%':>7}")
for n in [2, 3, 4, 5, 6, 8, 10, 12, 15, 20]:
    s = md["results"][str(n)]["stats"]
    print(f"{n:>3} {s['total']:>8} {s['cagr']:>7} {s['hit']:>5} {s['maxdd']:>7}")
print("universe:", md["universe"]["total"], "index:", md["index"]["total"],
      "months:", len(md["months"]))

# ---- quintile test (hypothesis 2): predictive power of the combined rank ----
months = sorted(set().union(*[set(c) for c in closes.values()]) | set(idx))
rot = [m for m in months if "2024-04" <= m < "2026-11"]
q_rets = {i: [] for i in range(1, 6)}
q_by_month = []
for m in rot:
    mi = months.index(m)
    nxt = months[mi + 1] if mi + 1 < len(months) else None
    if not nxt:
        break
    exp_fy = int(m[:4]) - 1 if int(m[5:7]) >= 4 else int(m[:4]) - 2
    mi_now = int(m[:4]) * 100 + int(m[5:7])
    rows = []
    for sym, per in metrics.items():
        mfy = None
        for fye in sorted(per, reverse=True):
            if fye[:4] == str(exp_fy) and fye_avail_month(fye) <= mi_now:
                mfy = per[fye]; break
        if not mfy or sym not in closes:
            continue
        p0, p1 = closes[sym].get(m), closes[sym].get(nxt)
        sh = shares.get(sym)
        if not p0 or not p1 or not sh:
            continue
        mcap = sh * p0
        rows.append(dict(sym=sym, spread=(mfy["roic"] - rf) * mfy["g"],
                         qev=mfy["g"] * mfy["gm"] * mfy["rev"] / mcap,
                         ret=p1 / p0 - 1))
    if len(rows) < 50:
        continue
    rs = {r["sym"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["spread"]), 1)}
    rq = {r["sym"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["qev"]), 1)}
    for r in rows:
        r["rank"] = rs[r["sym"]] + rq[r["sym"]]
    rows.sort(key=lambda r: r["rank"])
    k = len(rows) // 5
    means = [sum(x["ret"] for x in rows[i*k:(i+1)*k]) / k for i in range(5)]
    q_by_month.append(means)
    for i in range(5):
        q_rets[i + 1].append(means[i])

def total(v):
    x = 1.0
    for r in v:
        x *= (1 + r)
    return round((x - 1) * 100, 1)

print("\n=== Hypothes 2: kvintiler av kombinerad rankning, framåtblickande månadsavkastning ===")
print("Q1 = basta rankade 20%, Q5 = samsta")
for i in range(1, 6):
    print(f"Q{i}: total {total(q_rets[i]):>7}%  medel/man {sum(q_rets[i])/len(q_rets[i])*100:>5.2f}%")
print("antal månader i kvintiltestet:", len(q_rets[1]))

out = {n: md["results"][str(n)]["stats"]["total"] for n in range(2, 21)}
(Path(__file__).resolve().parent.parent / "us400_test.json").write_text(json.dumps({
    "ns": out, "universe": md["universe"]["total"], "index": md["index"]["total"],
    "months": len(md["months"]), "n_filtered": len(metrics)}))
print("\nwrote us400_test.json")
