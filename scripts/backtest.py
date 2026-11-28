#!/usr/bin/env python3
"""Monthly-rotation backtest for the quality screener signals.

At each month-end t: rank the filtered universe by spread and qEV (rank-sum
combined), hold the top-n stocks for one month, rotate. n runs 2..20.
Prices: month-end closes. Fundamentals: latest fiscal year available at t
(FY y counts as available from April y+1).

Usage:
    python backtest.py                 # fresh fetch, writes ../backtest.json
    python backtest.py --from-cache DIR
Stdlib only. Data source: Yahoo Finance (unofficial).
"""
import json, time, argparse, glob, os
import urllib.request, http.cookiejar
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "backtest.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
TS_TYPES = ["annualOperatingIncome", "annualPretaxIncome", "annualTaxProvision",
            "annualGrossProfit", "annualTotalRevenue", "annualTotalDebt",
            "annualStockholdersEquity", "annualMinorityInterest",
            "annualCashAndCashEquivalents", "annualEBIT"]
NS = list(range(2, 21))


def http_layer():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    op.addheaders = [("User-Agent", UA)]
    try:
        op.open("https://fc.yahoo.com", timeout=15).read()
    except Exception:
        pass
    return op


def get(op, url, tries=3):
    for i in range(tries):
        try:
            with op.open(url, timeout=25) as r:
                return json.loads(r.read().decode())
        except Exception:
            if i == tries - 1:
                return None
            time.sleep(2 * (i + 1))
    return None


def chart_monthly(op, sym, rng="6y"):
    d = get(op, f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval=1mo")
    out = {}
    try:
        ts = d["chart"]["result"][0]["timestamp"]
        cl = d["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        for t, c in zip(ts, cl):
            if c:
                out[datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")] = c
    except Exception:
        pass
    return out


def series_map(res):
    out = {}
    for blk in res or []:
        for name in [k for k in blk if isinstance(blk.get(k), list) and k != "meta"]:
            m = {}
            for v in blk.get(name) or []:
                if not isinstance(v, dict):
                    continue
                rv = (v.get("reportedValue") or {}).get("raw")
                if rv is not None:
                    m[v.get("asOfDate")] = (rv, v.get("currencyCode"))
            if m:
                out.setdefault(name, {}).update(m)
    return out


def fy_metrics(d, fy, rf, fx, market):
    """Metrics for one fiscal year key f'{fy}-12-31' from series map d."""
    key = f"{fy}-12-31"
    rev_map = d.get("annualTotalRevenue") or {}
    if key not in rev_map:
        return None
    rev, ccy = rev_map[key]
    rate = fx.get(ccy, 1.0)
    if not rev or rev <= 0:
        return None
    def val(name):
        return (d.get(name) or {}).get(key, (None, None))[0]
    ebit = val("annualEBIT")
    if ebit is None:
        ebit = val("annualOperatingIncome")
    gp, pre, tax = val("annualGrossProfit"), val("annualPretaxIncome"), val("annualTaxProvision")
    eq = val("annualStockholdersEquity")
    debt = val("annualTotalDebt") or 0
    mino = val("annualMinorityInterest") or 0
    cash = val("annualCashAndCashEquivalents") or 0
    if ebit is None or eq is None or eq <= 0:
        return None
    ic = eq + debt + mino - cash
    if ic <= 0:
        return None
    years = sorted(k2[:4] for k2 in rev_map if k2 <= key)
    g = None
    for n in (3, 2, 1):
        if len(years) > n:
            cand = [k2 for k2 in rev_map if k2.startswith(years[-1 - n])]
            if cand:
                b = rev_map[cand[0]][0]
                if b and b > 0:
                    g = (rev / b) ** (1 / n) - 1
                    break
    if g is None or g <= 0:
        return None
    t = tax / pre if (tax and pre and 0 < tax / pre <= 0.5) else 0.206
    roic = ebit * (1 - t) / ic
    gm = gp / rev if gp else None
    if gm is None or roic <= rf:
        return None
    rev_local = rev * rate
    if market == "SE" and rev_local < 100e6:
        return None
    return dict(roic=roic, g=g, gm=gm, rev=rev_local)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-cache", default=None)
    ap.add_argument("--market", default=None, help="SE or US only; merges into backtest.json")
    ap.add_argument("--pack", default=None, help="load precomputed data pack instead of fetching")
    args = ap.parse_args()
    cache = Path(args.from_cache) if args.from_cache else None
    op = None if cache else http_layer()

    rf = 0.0529
    fx = {"SEK": 1.0, "USD": 10.245, "EUR": 11.2132, "GBP": 13.428,
          "NOK": 1.0481, "DKK": 1.4977, "CHF": 12.2498}

    out = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
           "method": ("Monthly rotation at month-end close, top-n of combined rank "
                      "(rank(spread)+rank(qev)). FY available from April y+1. "
                      "Survivorship-biased universe. Not investment advice."),
           "markets": {}}

    mkts = [args.market] if args.market else ["SE", "US"]
    pack = json.loads(Path(args.pack).read_text()) if args.pack else None
    for market in mkts:
        if pack:
            _run_packed(market, pack, out, rf, fx)
            continue
        # ---------------- universe, shares, fundamentals
        if cache:
            uni = []
            for fn in ("universe.json", "us_universe.json"):
                f = cache / fn
                if f.exists() and (market == "SE") == (fn == "universe.json"):
                    uni = json.loads(f.read_text())
                    break
            us_shares = {}
            if market == "US" and (cache / "us_ts" / "__shares.json").exists():
                us_shares = json.loads((cache / "us_ts" / "__shares.json").read_text())
        else:
            # reuse screener universe approach: fetch via screener API
            crumb = (get(op, "https://query1.finance.yahoo.com/v1/test/getcrumb") or "")
            uni = []
            if market == "SE":
                for start in range(0, 1500, 250):
                    body = json.dumps({"size": 250, "offset": start, "sortField": "intradaymarketcap",
                                       "sortType": "desc", "quoteType": "equity",
                                       "query": {"operator": "and", "operands": [
                                           {"operator": "eq", "operands": ["region", "se"]},
                                           {"operator": "eq", "operands": ["exchange", "STO"]},
                                           {"operator": "gt", "operands": ["marketcap", 1000000000]}]},
                                       "userId": "", "userIdType": "guid"}).encode()
                    url = (f"https://query1.finance.yahoo.com/v1/finance/screener?crumb={crumb}&start={start}&count=250")
                    d = get(op, url) if False else None
                    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                    try:
                        d = json.loads(op.open(req, timeout=25).read())
                    except Exception:
                        d = {}
                    res = (d.get("finance") or {}).get("result")
                    if not res:
                        break
                    qs = res[0].get("quotes", [])
                    uni += [{"symbol": q["symbol"], "name": q.get("shortName", q["symbol"])} for q in qs]
                    if len(qs) < 250:
                        break
            else:
                uni = []
                for start in range(0, 6000, 250):
                    body = json.dumps({"size": 250, "offset": start, "sortField": "intradaymarketcap",
                                       "sortType": "desc", "quoteType": "equity",
                                       "query": {"operator": "and", "operands": [
                                           {"operator": "eq", "operands": ["region", "us"]},
                                           {"operator": "gt", "operands": ["marketcap", 2000000000]}]},
                                       "userId": "", "userIdType": "guid"}).encode()
                    url = (f"https://query1.finance.yahoo.com/v1/finance/screener?crumb={crumb}&start={start}&count=250")
                    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
                    try:
                        d = json.loads(op.open(req, timeout=25).read())
                    except Exception:
                        d = {}
                    res = (d.get("finance") or {}).get("result")
                    if not res:
                        break
                    qs = res[0].get("quotes", [])
                    uni += [{"symbol": q["symbol"], "name": q.get("shortName", ""), "mcap": q.get("marketCap"),
                             "exch": q.get("exchange")} for q in qs]
                    if not qs:
                        break
                pool = [u for u in uni if u.get("mcap") and 2e9 <= u["mcap"] <= 50e9
                        and "." not in u["symbol"] and "-" not in u["symbol"]
                        and u.get("exch") in ("NMS", "NYQ")]
                pool = sorted({u["symbol"]: u for u in pool}.values(), key=lambda x: -x["mcap"])
                step = max(len(pool) // 150, 1)
                uni = pool[::step][:150]
            us_shares = {}
            print(f"{market} universe: {len(uni)}")

        names, shares, metrics = {}, {}, {}
        for u in uni:
            names[u["symbol"]] = u.get("name", u["symbol"])

        for u in uni:
            sym = u["symbol"]
            res = None
            if cache:
                for f in [cache / "ts" / (sym.replace("/", "_") + ".json"),
                          cache / "us_ts" / (sym + "_f.json")]:
                    if f.exists():
                        res = json.loads(f.read_text())
                        break
            else:
                url = ("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/"
                       f"{sym}?symbol={sym}&type={','.join(TS_TYPES)}&merge=false&period1=1500000000&period2=1900000000")
                res = (get(op, url) or {}).get("timeseries", {}).get("result")
                time.sleep(0.35)
            if not res:
                continue
            d = series_map(res)
            for fy in range(2016, 2026):
                m = fy_metrics(d, fy, rf, fx, market)
                if m:
                    metrics.setdefault(sym, {})[fy] = m

        # shares for metric stocks only (cache mode)
        if cache:
            for sym in metrics:
                if market == "US":
                    shares[sym] = us_shares.get(sym, {}).get("shares")
                else:
                    f = cache / "raw" / (sym.replace("/", "_") + ".json")
                    if f.exists():
                        try:
                            ks = json.loads(f.read_text()).get("defaultKeyStatistics", {})
                            shares[sym] = ks.get("sharesOutstanding", {}).get("raw")
                        except Exception:
                            pass
        else:
            for sym in metrics:
                time.sleep(0.1)
                qs = get(op, f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{sym}?modules=defaultKeyStatistics,price")
                try:
                    r = qs["quoteSummary"]["result"][0]
                    shares[sym] = r.get("defaultKeyStatistics", {}).get("sharesOutstanding", {}).get("raw")
                except Exception:
                    pass

        # ---------------- month-end closes
        closes = {}
        for sym in metrics:
            if cache:
                for f in [cache / "px" / (sym.replace("/", "_") + ".json"),
                          cache / "us_ts" / (sym + "_p.json")]:
                    if f.exists():
                        dd = json.loads(f.read_text())
                        try:
                            ts = dd["timestamp"]
                            cl = dd["indicators"]["quote"][0]["close"]
                            closes[sym] = {datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m"): c
                                           for t, c in zip(ts, cl) if c}
                        except Exception:
                            pass
                        break
            else:
                closes[sym] = chart_monthly(op, sym)
                time.sleep(0.2)
        # universe member count for metadata

        idx_sym = "^OMXSPI" if market == "SE" else "^GSPC"
        idx = {}
        if cache:
            f = cache / ("px/^OMXSPI.json" if market == "SE" else "us_ts/spx.json")
            if f.exists():
                dd = json.loads(f.read_text())
                idx = {datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m"): c
                       for t, c in zip(dd["timestamp"], dd["indicators"]["quote"][0]["close"]) if c}
        else:
            idx = chart_monthly(op, idx_sym, "6y")

        months = sorted(set().union(*[set(c) for c in closes.values()]) | set(idx))
        # rotation months: need close at t and t+1
        rot = [m for m in months if m >= "2022-04" and m < "2026-11"]
        print(f"{market}: {len(rot)} rotation months {rot[0]}..{rot[-1]}")

        # ---------------- simulate
        res_n = {n: [] for n in NS}      # monthly portfolio returns per n
        univ_rets, idx_rets = [], []
        months_used = []
        holds = {n: {} for n in NS}      # holdings per month per n
        prev = None
        for m in rot:
            nxt = None
            mi = months.index(m)
            nxt = months[mi + 1] if mi + 1 < len(months) else None
            if not nxt:
                break
            fy_avail = int(m[:4]) - 1 if int(m[5:7]) >= 4 else int(m[:4]) - 2
            rows = []
            for sym, per_fy in metrics.items():
                mfy = per_fy.get(fy_avail)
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
            by_s = sorted(rows, key=lambda r: -r["spread"])
            by_q = sorted(rows, key=lambda r: -r["qev"])
            rs = {r["sym"]: i for i, r in enumerate(by_s, 1)}
            rq = {r["sym"]: i for i, r in enumerate(by_q, 1)}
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

        # ---------------- package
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

        md = {"months": months_used, "universe": stats(univ_rets),
              "index": stats(idx_rets), "results": {}, "holdings": {}}
        md["universe_ret"] = univ_rets
        for n in NS:
            if not res_n[n]:
                continue
            md["results"][str(n)] = {"stats": stats(res_n[n]), "monthly": res_n[n]}
            md["holdings"][str(n)] = holds[n]
        md["names"] = names
        out["markets"][market] = md
        print(f"{market} done: n2 total {md['results']['2']['stats']['total']}% "
              f"univ {md['universe']['total']}% idx {md['index']['total']}%")

    if args.market and OUT.exists():
        old = json.loads(OUT.read_text())
        old["markets"].update(out["markets"])
        out = old
    OUT.write_text(json.dumps(out))
    print(f"wrote {OUT}")


def _run_packed(market, pack, out, rf, fx):
    """Run the simulation from a precomputed pack.json."""
    p = pack["markets"][market]
    names = p["names"]; shares = p["shares"]; closes = p["closes"]; idx = p["index"]
    metrics = {sym: {int(fy): m for fy, m in per.items()} for sym, per in p["metrics"].items()}
    months = sorted(set().union(*[set(c) for c in closes.values()]) | set(idx))
    rot = [m for m in months if m >= "2022-04" and m < "2026-11"]
    print(f"{market}: {len(rot)} rotation months {rot[0]}..{rot[-1]}")
    res_n = {n: [] for n in NS}
    univ_rets, idx_rets = [], []
    holds = {n: {} for n in NS}
    months_used = []
    for m in rot:
        mi = months.index(m)
        nxt = months[mi + 1] if mi + 1 < len(months) else None
        if not nxt:
            break
        fy_avail = int(m[:4]) - 1 if int(m[5:7]) >= 4 else int(m[:4]) - 2
        rows = []
        for sym, per_fy in metrics.items():
            mfy = per_fy.get(fy_avail)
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
        by_s = sorted(rows, key=lambda r: -r["spread"])
        by_q = sorted(rows, key=lambda r: -r["qev"])
        rs = {r["sym"]: i for i, r in enumerate(by_s, 1)}
        rq = {r["sym"]: i for i, r in enumerate(by_q, 1)}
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

    md = {"months": months_used, "universe": stats(univ_rets),
          "index": stats(idx_rets), "results": {}, "holdings": {}, "names": names}
    md["universe_ret"] = univ_rets
    for n in NS:
        if not res_n[n]:
            continue
        md["results"][str(n)] = {"stats": stats(res_n[n]), "monthly": res_n[n]}
        md["holdings"][str(n)] = holds[n]
    out["markets"][market] = md
    print(f"{market} done: n2 total {md['results']['2']['stats']['total']}% "
          f"univ {md['universe']['total']}% idx {md['index']['total']}%")


if __name__ == "__main__":
    main()
