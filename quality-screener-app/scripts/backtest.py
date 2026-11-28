#!/usr/bin/env python3
"""Monthly-rotation backtest for the quality screener signals.

At each month-end t: rank the filtered universe by spread and qEV (rank-sum
combined), hold the top-n stocks for one month, rotate. n runs 2..20.
Prices: month-end closes. Fundamentals: latest fiscal year available at t
(FY y counts as available from April y+1).

Usage:
    python backtest.py                 # fresh fetch, writes ../backtest.json
    python backtest.py --market SE    # one market only, merges into backtest.json
    python backtest.py --pack pack.json
Stdlib only. Data source: Yahoo Finance (unofficial).
"""
import json, time, argparse, sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from screen import Yahoo, se_universe, us_universe, series_map, fy_metrics

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "backtest.json"
NS = list(range(2, 21))


def stats(rets):
    eq, cur = [], 1.0
    for r in rets:
        cur *= (1 + r)
        eq.append(round(cur, 4))
    yrs = len(rets) / 12
    total = cur - 1
    cagr = cur ** (1 / yrs) - 1 if yrs > 0 and cur > 0 else None
    peak, mdd = 1.0, 0.0
    for e in eq:
        peak = max(peak, e)
        mdd = min(mdd, e / peak - 1)
    return {"total": round(total * 100, 1), "cagr": round(cagr * 100, 1) if cagr is not None else None,
            "hit": round(sum(1 for r in rets if r > 0) / len(rets) * 100) if rets else None,
            "maxdd": round(mdd * 100, 1), "months": len(rets), "equity": eq}


def fye_avail_month(fye):
    """Fiscal year-end 'YYYY-MM-DD' -> first month the report counts as available."""
    y, mo = int(fye[:4]), int(fye[5:7])
    tot = y * 12 + (mo - 1) + 4
    return tot // 12 * 100 + (tot % 12) + 1  # YYYYMM as comparable int


def simulate(market, names, shares, closes, idx, metrics, rf, log=print):
    """metrics: {sym: {fye_date: {roic,g,gm,rev}}}. Returns market dict."""
    months = sorted(set().union(*[set(c) for c in closes.values()]) | set(idx))
    rot = [m for m in months if m >= "2022-04" and m < "2026-11"]
    if not rot:
        raise RuntimeError("no rotation months: price data missing?")
    log(f"{market}: {len(rot)} candidate months {rot[0]}..{rot[-1]}")
    res_n = {n: [] for n in NS}
    univ_rets, idx_rets = [], []
    holds = {n: {} for n in NS}
    months_used = []
    for m in rot:
        mi = months.index(m)
        nxt = months[mi + 1] if mi + 1 < len(months) else None
        if not nxt:
            break
        mi_now = int(m[:4]) * 100 + int(m[5:7])
        exp_fy = int(m[:4]) - 1 if int(m[5:7]) >= 4 else int(m[:4]) - 2
        rows = []
        for sym, per_fy in metrics.items():
            # strict: company must have reported the expected fiscal year by now
            mfy = None
            for fye in sorted(per_fy, reverse=True):
                if fye[:4] == str(exp_fy) and fye_avail_month(fye) <= mi_now:
                    mfy = per_fy[fye]
                    break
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
        if len(rows) < 25:
            continue
        months_used.append(m)
        rs = {r["sym"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["spread"]), 1)}
        rq = {r["sym"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["qev"]), 1)}
        for r in rows:
            r["rank"] = rs[r["sym"]] + rq[r["sym"]]
        ranked = sorted(rows, key=lambda r: r["rank"])
        for n in NS:
            top = ranked[:n]
            res_n[n].append(round(sum(r["ret"] for r in top) / n, 6))
            holds[n][m] = [r["sym"] for r in top]
        univ_rets.append(round(sum(r["ret"] for r in rows) / len(rows), 6))
        if idx.get(m) and idx.get(nxt):
            idx_rets.append(round(idx[nxt] / idx[m] - 1, 6))
    if not months_used:
        raise RuntimeError(f"{market}: no month had >=25 tradable filtered stocks")
    md = {"months": months_used, "universe": stats(univ_rets),
          "index": stats(idx_rets), "results": {}, "holdings": {}, "names": names}
    md["universe_ret"] = univ_rets
    for n in NS:
        if not res_n[n]:
            continue
        md["results"][str(n)] = {"stats": stats(res_n[n]), "monthly": res_n[n]}
        md["holdings"][str(n)] = holds[n]
    return md


def load_fresh(market, y, rf, fx, log=print):
    uni = se_universe(y) if market == "SE" else us_universe(y)
    log(f"{market} universe: {len(uni)}")
    names, shares, metrics, closes = {}, {}, {}, {}
    for i, u in enumerate(uni, 1):
        sym = u["symbol"]
        names[sym] = u.get("name", sym)
        res = (y.timeseries(sym) or {}).get("timeseries", {}).get("result")
        if res:
            d = series_map(res)
            for fye in (d.get("annualTotalRevenue") or {}):
                m = fy_metrics(d, fye, rf, fx, market)
                if m:
                    metrics.setdefault(sym, {})[fye] = m
        if sym in metrics:
            qs = (y.quote_summary(sym) or {}).get("quoteSummary", {}).get("result") or [{}]
            qs = qs[0] if qs else {}
            so = (qs.get("defaultKeyStatistics", {}).get("sharesOutstanding") or {}).get("raw")
            if so:
                shares[sym] = so
            cm = y.chart_monthly(sym)
            if cm:
                closes[sym] = cm
        if i % 100 == 0:
            log(f"{market}: {i}/{len(uni)} fetched")
        time.sleep(0.3)
    idx = y.chart_monthly("^OMXSPI" if market == "SE" else "^GSPC", "6y")
    return uni, names, shares, metrics, closes, idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-cache", default=None, help="cache dir with raw/ ts/ px/ layout")
    ap.add_argument("--market", default=None, help="SE or US only; merges into backtest.json")
    ap.add_argument("--pack", default=None, help="precomputed pack.json")
    args = ap.parse_args()

    rf = 0.0529
    fx = {"SEK": 1.0, "USD": 10.245, "EUR": 11.2132, "GBP": 13.428,
          "NOK": 1.0481, "DKK": 1.4977, "CHF": 12.2498}

    out = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
           "method": ("Monthly rotation at month-end close, top-n of combined rank "
                      "(rank(spread)+rank(qev)). FY available from April y+1. "
                      "Survivorship-biased universe. Not investment advice."),
           "markets": {}}

    pack = json.loads(Path(args.pack).read_text()) if args.pack else None
    mkts = [args.market] if args.market else ["SE", "US"]
    y = None

    for market in mkts:
        if pack:
            p = pack["markets"][market]
            names = p["names"]
            shares = p["shares"]
            closes = p["closes"]
            metrics = p["metrics"]
            idx = p["index"]
        else:
            if y is None:
                y = Yahoo()
            if not y.crumb:
                print("WARN: no crumb; universe fetch will fail")
            uni, names, shares, metrics, closes, idx = load_fresh(market, y, rf, fx)
            if len(metrics) < 25:
                raise RuntimeError(f"{market}: only {len(metrics)} stocks with metrics, aborting")
        out["markets"][market] = simulate(market, names, shares, closes, idx, metrics, rf)
        md = out["markets"][market]
        print(f"{market} done: n2 total {md['results']['2']['stats']['total']}% "
              f"univ {md['universe']['total']}% idx {md['index']['total']}%")

    if args.market and OUT.exists():
        old = json.loads(OUT.read_text())
        old["markets"].update(out["markets"])
        old["updated"] = out["updated"]
        out = old
    OUT.write_text(json.dumps(out))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
