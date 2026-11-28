#!/usr/bin/env python3
"""Build a compact data pack from the quality-screener cache dir (or fresh from
Yahoo) so the backtest can run in seconds instead of re-reading thousands of
JSON files. Writes pack.json next to this script's parent root.

    python build_pack.py --from-cache /path/to/quality-screener
"""
import json, argparse, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
import backtest as B

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "pack.json"
rf = 0.0529
FX = {"SEK": 1.0, "USD": 10.245, "EUR": 11.2132, "GBP": 13.428,
      "NOK": 1.0481, "DKK": 1.4977, "CHF": 12.2498}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-cache", required=True)
    cache = Path(ap.parse_args().from_cache)
    out = {"updated": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "markets": {}}

    for market in ("SE", "US"):
        uni = []
        for fn in ("universe.json", "us_universe.json"):
            f = cache / fn
            if f.exists() and (market == "SE") == (fn == "universe.json"):
                uni = json.loads(f.read_text())
                break
        names, shares, metrics, closes = {}, {}, {}, {}
        us_shares = {}
        if market == "US" and (cache / "us_ts" / "__shares.json").exists():
            us_shares = json.loads((cache / "us_ts" / "__shares.json").read_text())
        for u in uni:
            sym = u["symbol"]
            names[sym] = u.get("name", sym)
        def read_ts(u):
            sym = u["symbol"]
            for f in [cache / "ts" / (sym.replace("/", "_") + ".json"),
                      cache / "us_ts" / (sym + "_f.json")]:
                if f.exists():
                    try:
                        return sym, json.loads(f.read_text())
                    except Exception:
                        return sym, None
            return sym, None
        with ThreadPoolExecutor(max_workers=16) as ex:
            for i, (sym, res) in enumerate(ex.map(read_ts, uni), 1):
                if not res:
                    continue
                if i % 200 == 0:
                    print(f"{market}: {i} ts read", flush=True)
                d = B.series_map(res)
                for fye in (d.get("annualTotalRevenue") or {}):
                    m = B.fy_metrics(d, fye, rf, FX, market)
                    if m:
                        metrics.setdefault(sym, {})[fye] = m
        for sym in list(metrics):
            if market == "US":
                shares[sym] = us_shares.get(sym, {}).get("shares")
            else:
                f = cache / "raw" / (sym.replace("/", "_") + ".json")
                if f.exists():
                    try:
                        shares[sym] = json.loads(f.read_text()).get(
                            "defaultKeyStatistics", {}).get("sharesOutstanding", {}).get("raw")
                    except Exception:
                        pass
            for f in [cache / "px" / (sym.replace("/", "_") + ".json"),
                      cache / "us_ts" / (sym + "_p.json")]:
                if f.exists():
                    dd = json.loads(f.read_text())
                    try:
                        closes[sym] = {datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m"): c
                                       for t, c in zip(dd["timestamp"],
                                                       dd["indicators"]["quote"][0]["close"]) if c}
                    except Exception:
                        pass
                    break
        idx = {}
        f = cache / ("px/^OMXSPI.json" if market == "SE" else "us_ts/spx.json")
        if f.exists():
            dd = json.loads(f.read_text())
            idx = {datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m"): c
                   for t, c in zip(dd["timestamp"], dd["indicators"]["quote"][0]["close"]) if c}
        out["markets"][market] = {"universe": len(uni), "names": names,
                                  "shares": shares, "metrics": metrics,
                                  "closes": closes, "index": idx}
        print(f"{market}: {len(metrics)} stocks with metrics", flush=True)

    OUT.write_text(json.dumps(out))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
