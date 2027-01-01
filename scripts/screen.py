#!/usr/bin/env python3
"""Quality screener: rank Swedish (NASDAQ Stockholm) and US mid-cap equities by
two signals built from Yahoo Finance fundamentals:
    spread = (ROIC - rf) * g          quality x growth
    q_ev   = g * GM * revenue / EV    growth x margin per enterprise value
Usage:
    python screen.py                 # fresh fetch from Yahoo, writes ../data.json
    python screen.py --from-cache DIR # build from a cache dir (raw/ ts/ px/ layout)
Stdlib only. Data source: Yahoo Finance (unofficial API).
"""
import json, sys, time, os, argparse
import urllib.request, http.cookiejar
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data.json"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"

TS_TYPES = ["annualOperatingIncome", "annualPretaxIncome", "annualTaxProvision",
            "annualGrossProfit", "annualTotalRevenue", "annualTotalDebt",
            "annualStockholdersEquity", "annualMinorityInterest",
            "annualCashAndCashEquivalents", "annualEBIT"]

# ---------------------------------------------------------------- fetch layer
class Yahoo:
    def __init__(self):
        cj = http.cookiejar.CookieJar()
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
        self.op.addheaders = [("User-Agent", UA)]
        try:
            self.op.open("https://fc.yahoo.com", timeout=15).read()
        except Exception:
            pass
        self.crumb = ""
        for _pass in range(2):
            for host in ("query1", "query2"):
                try:
                    c = self.op.open(f"https://{host}.finance.yahoo.com/v1/test/getcrumb",
                                     timeout=15).read().decode().strip()
                    if c and "<" not in c and len(c) < 64:
                        self.crumb = c
                        break
                except Exception:
                    continue
            if self.crumb:
                break
            # refresh cookies once, then retry
            for u in ("https://finance.yahoo.com", "https://fc.yahoo.com"):
                try:
                    self.op.open(u, timeout=15).read()
                except Exception:
                    pass

    def get(self, url, data=None, tries=3):
        urls = [url]
        if "query1.finance.yahoo.com" in url:
            urls.append(url.replace("query1.finance.yahoo.com", "query2.finance.yahoo.com"))
        for u in urls:
            for i in range(tries):
                try:
                    req = urllib.request.Request(u, data=data,
                        headers={"Content-Type": "application/json"} if data else {})
                    with self.op.open(req, timeout=25) as r:
                        return json.loads(r.read().decode())
                except Exception:
                    if i == tries - 1:
                        break
                    time.sleep(2 * (i + 1))
        return None

    def screener(self, body):
        if not self.crumb:
            return None
        url = (f"https://query1.finance.yahoo.com/v1/finance/screener"
               f"?crumb={self.crumb}&start=0&count=100")
        return self.get(url, data=json.dumps(body).encode())

    def chart(self, sym, rng="1mo"):
        return self.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
                        f"?range={rng}&interval=1d")

    def chart_monthly(self, sym, rng="6y"):
        """Month-end closes as {YYYY-MM: close}."""
        d = self.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}"
                     f"?range={rng}&interval=1mo")
        out = {}
        try:
            r = d["chart"]["result"][0]
            for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]):
                if c:
                    out[datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m")] = c
        except Exception:
            pass
        return out

    def timeseries(self, sym):
        url = ("https://query1.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/"
               f"timeseries/{sym}?symbol={sym}&type={','.join(TS_TYPES)}"
               "&merge=false&period1=1500000000&period2=1900000000")
        return self.get(url)

    def quote_summary(self, sym):
        mods = "price,defaultKeyStatistics"
        return self.get(f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{sym}"
                        f"?modules={mods}" + (f"&crumb={self.crumb}" if self.crumb else ""))

# ------------------------------------------------------------- universe fetch
def se_universe(y):
    out = []
    for start in range(0, 1500, 250):
        body = {"size": 250, "offset": start, "sortField": "intradaymarketcap",
                "sortType": "desc", "quoteType": "equity",
                "query": {"operator": "and", "operands": [
                    {"operator": "eq", "operands": ["region", "se"]},
                    {"operator": "eq", "operands": ["exchange", "STO"]},
                    {"operator": "gt", "operands": ["marketcap", 1000000000]}]},
                "userId": "", "userIdType": "guid"}
        url = (f"https://query1.finance.yahoo.com/v1/finance/screener"
               f"?crumb={y.crumb}&start={start}&count=250")
        d = y.get(url, data=json.dumps(body).encode()) or {}
        res = d.get("finance", {}).get("result")
        if not res:
            break
        quotes = res[0].get("quotes", [])
        out += [{"symbol": q["symbol"], "name": q.get("shortName", q["symbol"])} for q in quotes]
        if len(quotes) < 250:
            break
    seen = {}
    for u in out:
        seen[u["symbol"]] = u
    return list(seen.values())

def us_universe(y):
    out = []
    start = 0
    while start < 6000:
        body = {"size": 250, "offset": start, "sortField": "intradaymarketcap",
                "sortType": "desc", "quoteType": "equity",
                "query": {"operator": "and", "operands": [
                    {"operator": "eq", "operands": ["region", "us"]},
                    {"operator": "gt", "operands": ["marketcap", 2000000000]}]},
                "userId": "", "userIdType": "guid"}
        url = (f"https://query1.finance.yahoo.com/v1/finance/screener"
               f"?crumb={y.crumb}&start={start}&count=250")
        d = y.get(url, data=json.dumps(body).encode()) or {}
        res = d.get("finance", {}).get("result")
        if not res:
            break
        quotes = res[0].get("quotes", [])
        if not quotes:
            break
        out += [{"symbol": q["symbol"], "name": q.get("shortName", ""), "mcap": q.get("marketCap"),
                 "exch": q.get("exchange")} for q in quotes]
        start += 250
    pool = [u for u in out if u.get("mcap") and 2e9 <= u["mcap"] <= 50e9
            and "." not in u["symbol"] and "-" not in u["symbol"]
            and u.get("exch") in ("NMS", "NYQ")]
    pool = sorted({u["symbol"]: u for u in pool}.values(), key=lambda x: -x["mcap"])
    # full pool, no sampling (~1500 qualifying symbols)
    return pool

# ------------------------------------------------------------------ compute
def series_map(res):
    """timeseries result blocks -> {type: {asOfDate: (raw, ccy)}}"""
    out = {}
    for blk in res or []:
        arrs = [k for k in blk if isinstance(blk.get(k), list) and k != "meta"]
        for name in arrs:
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

def metrics_for(d, rf, fx, market):
    """Latest reported fiscal year."""
    rev_map = d.get("annualTotalRevenue") or {}
    if not rev_map:
        return None
    return fy_metrics(d, max(rev_map), rf, fx, market)

def fy_metrics(d, key, rf, fx, market):
    """Metrics for one fiscal-year asOfDate key ('YYYY-12-31')."""
    rev_map = d.get("annualTotalRevenue") or {}
    if key not in rev_map:
        return None
    rev, ccy = rev_map[key]
    rate = fx.get(ccy, 1.0)
    if not rev or rev <= 0:
        return None
    def val(name):
        t = d.get(name) or {}
        return t.get(key, (None, None))[0]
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
    # growth: CAGR over up to 3 prior reported years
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
    if market == "SE" and rev_local < 100e6:  # min 100 MSEK revenue
        return None
    return dict(fy=key[:4], roic=roic, g=g, gm=gm, rev=rev_local)

def rank(rows, key):
    s = sorted(rows, key=lambda r: -r[key])
    for i, r in enumerate(s, 1):
        r[key.replace("_", "") + "Rank"] = i
    return s

# ---------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-cache", default=None, help="cache dir with raw/ ts/ px/ subdirs")
    args = ap.parse_args()

    cache = Path(args.from_cache) if args.from_cache else None
    y = None
    if not cache:
        y = Yahoo()
        if not y.crumb:
            print("WARN: no crumb; quote summary may fail")

    # risk-free: US 30y yield (^TYX), fallback 5.29%
    rf = 0.0529
    if cache:
        f = cache / "riskfree.json"
        if f.exists():
            try:
                rf = json.loads(f.read_text())["rf"]
            except Exception:
                pass
    elif y:
        c = y.chart("^TYX", "5d")
        try:
            v = c["chart"]["result"][0]["meta"]["regularMarketPrice"]
            if v and 0 < v < 20:
                rf = v / 100
        except Exception:
            pass

    # FX to SEK (for Swedish companies reporting in foreign currency)
    fx = {"SEK": 1.0}
    if cache:
        fx.update({"USD": 10.245, "EUR": 11.2132, "GBP": 13.428, "NOK": 1.0481,
                   "DKK": 1.4977, "CHF": 12.2498})
    elif y:
        for ccy in ["USD", "EUR", "GBP", "NOK", "DKK", "CHF"]:
            c = y.chart(f"{ccy}SEK=X", "5d")
            try:
                fx[ccy] = c["chart"]["result"][0]["meta"]["regularMarketPrice"]
            except Exception:
                pass

    markets = {}
    for market in ("SE", "US"):
        if cache:
            uni = []
            for fname in ("universe.json", "se_universe.json", "us_universe.json"):
                if market == "SE" and fname == "us_universe.json":
                    continue
                if market == "US" and fname != "us_universe.json":
                    continue
                f = cache / fname
                if f.exists():
                    uni = json.loads(f.read_text())
                    break
            if not uni:
                print(f"no cached universe for {market}")
                continue
        elif market == "SE":
            uni = se_universe(y)
        else:
            uni = us_universe(y)
        print(f"{market} universe: {len(uni)}")
        if not cache:
            floor = 300 if market == "SE" else 500
            if len(uni) < floor:
                raise RuntimeError(
                    f"{market}: universe fetch returned only {len(uni)} stocks "
                    f"(floor {floor}); probably a broken fetch - aborting "
                    f"instead of committing an empty screening")

        rows, fails = [], 0
        us_shares = {}
        if cache and (cache / "us_ts" / "__shares.json").exists():
            us_shares = json.loads((cache / "us_ts" / "__shares.json").read_text())
        for u in uni:
            sym = u["symbol"]
            name = u.get("name") or (us_shares.get(sym, {}).get("name") if market == "US" else sym) or sym
            # fundamentals
            res = None
            if cache:
                for f in [cache / "ts" / (sym.replace("/", "_") + ".json"),
                          cache / "us_ts" / (sym + "_f.json")]:
                    if f.exists():
                        res = json.loads(f.read_text())
                        break
                if res is None:
                    continue
            else:
                res = (y.timeseries(sym) or {}).get("timeseries", {}).get("result")
                time.sleep(0.35)
            d = series_map(res)
            m = metrics_for(d, rf, fx, market)
            if not m:
                fails += 1
                continue
            # price + shares
            mcap = None
            if cache:
                px = None
                for f in [cache / "px" / (sym.replace("/", "_") + ".json"),
                          cache / "us_ts" / (sym + "_p.json")]:
                    if f.exists():
                        try:
                            pl = json.loads(f.read_text())["indicators"]["quote"][0]["close"]
                            px = next((c for c in reversed(pl) if c), None)
                        except Exception:
                            pass
                        break
                if market == "US":
                    so = us_shares.get(sym, {}).get("shares")
                else:
                    f = cache / "raw" / (sym.replace("/", "_") + ".json")
                    so = None
                    if f.exists():
                        try:
                            ks = json.loads(f.read_text()).get("defaultKeyStatistics", {})
                            so = ks.get("sharesOutstanding", {}).get("raw")
                        except Exception:
                            pass
                if so and px:
                    mcap = so * px
            elif y:
                qs = (y.quote_summary(sym) or {}).get("quoteSummary", {}).get("result") or [{}]
                qs = qs[0] if qs else {}
                so = (qs.get("defaultKeyStatistics", {}).get("sharesOutstanding") or {}).get("raw")
                px = (qs.get("price", {}).get("regularMarketPrice") or {}).get("raw") \
                    if isinstance(qs.get("price", {}).get("regularMarketPrice"), dict) \
                    else qs.get("price", {}).get("regularMarketPrice")
                mcap = so * px if so and px else u.get("mcap")
                time.sleep(0.25)
            m.update(symbol=sym, name=name, mcap=mcap)
            rows.append(m)

        # signals; EV approximated with market cap (debt data not always reported)
        rows = [r for r in rows if r["mcap"] and r["mcap"] > 0]
        for r in rows:
            r["spread"] = (r["roic"] - rf) * r["g"]
            r["qev"] = r["g"] * r["gm"] * r["rev"] / r["mcap"]

        def topn(key, n=20):
            return sorted(rows, key=lambda r: -r[key])[:n]

        # rank-sum combined
        sr = {r["symbol"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["spread"]), 1)}
        qr = {r["symbol"]: i for i, r in enumerate(sorted(rows, key=lambda r: -r["qev"]), 1)}
        for r in rows:
            r["rank_spread"] = sr[r["symbol"]]
            r["rank_qev"] = qr[r["symbol"]]
            r["rank_combined"] = sr[r["symbol"]] + qr[r["symbol"]]

        def clean(rs):
            return [{"symbol": r["symbol"], "name": r["name"], "fy": r["fy"],
                     "roic": round(r["roic"] * 100, 1), "g": round(r["g"] * 100, 1),
                     "gm": round(r["gm"] * 100, 1),
                     "mcap_bn": round(r["mcap"] / 1e9, 2) if r["mcap"] else None,
                     "spread": round(r["spread"], 4), "qev": round(r["qev"], 4)}
                    for r in rs]

        markets[market] = {
            "universe": len(uni),
            "filtered": len(rows),
            "top_spread": clean(sorted(rows, key=lambda r: r["rank_spread"])[:20]),
            "top_qev": clean(sorted(rows, key=lambda r: r["rank_qev"])[:20]),
            "top_combined": clean(sorted(rows, key=lambda r: r["rank_combined"])[:20]),
        }

    data = {
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "riskfree": round(rf * 100, 2),
        "signals": {
            "spread": "(ROIC - rf) x growth",
            "qev": "growth x gross margin x revenue / EV (EV approximated with market cap)",
            "combined": "rank(spread) + rank(qev), lower is better",
        },
        "markets": markets,
        "disclaimer": ("Educational use. Unofficial Yahoo Finance data, no survivorship handling, "
                       "no transaction costs. Not investment advice."),
    }
    OUT.write_text(json.dumps(data, indent=1))
    print(f"wrote {OUT} (SE {markets['SE']['filtered']}/{markets['SE']['universe']} rows, "
          f"US {markets['US']['filtered']}/{markets['US']['universe']} rows)")

if __name__ == "__main__":
    main()
