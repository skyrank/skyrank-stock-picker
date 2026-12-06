"""Phase A fetch for the SkyRank universe (S&P 500 + Nasdaq-100), via yfinance.

Generalized from fetch_sp500_ndx100_20261113.py, which used raw Yahoo
quoteSummary requests with a hand-fetched crumb. Raw quoteSummary now 401s
without a crumb (Dec 1, 2026) and crumb fetching is unreliable from
datacenter IPs, so this version uses yfinance, which manages the session
itself. Output schema is identical to the Nov 13 raw file so the downstream
scoring/build steps work unchanged.

Per symbol:
- yfinance Ticker.info -> trailingPegRatio (NOT pegRatio: Yahoo redefined
  pegRatio in late Nov 2026 and the Dec 1 tracker switch established
  trailing PEG as the continuous series), margins, FCF, revenue, debt,
  cash, EBITDA, market cap, longName, industry, country, forward
  revenue/EPS growth (financialData revenueGrowth / earningsGrowth)
- Ticker.history(period="5y", auto_adjust=True) -> adjusted closes ->
  mom12, ret1y, ret3y, ret5y (price returns from adjusted closes)

epsRevUp30d/epsRevDown30d are not exposed by yfinance info and are left
None — they feed epsRevNorm, one of the 9 factors not in this refresh.

Checkpoints every 50 symbols; resumes on restart (re-run skips symbols
already in the checkpoint file without an _error).

Usage:
    python fetch_phase_a.py --asof YYYY-MM-DD --list work/list.json --out work/raw.json
    python fetch_phase_a.py --asof YYYY-MM-DD --list work/list.json --out work/raw.json --symbols AAPL,MSFT,JPM
"""
import argparse
import json
import os
import random
import time
from datetime import datetime, timezone

import yfinance as yf


def _ret(pairs, last_t, last_c, days):
    """% return from first close at/after (last_t - days) to last close."""
    if not pairs:
        return None, None
    target = last_t - days * 86400
    base = next(((t, c) for t, c in pairs if t >= target), None)
    if not base:
        return None, None
    return round((last_c / base[1] - 1) * 100, 2), datetime.fromtimestamp(
        base[0], tz=timezone.utc).date().isoformat()


def fetch_symbol(sym, asof):
    out = {"symbol": sym, "asof": asof}
    tk = yf.Ticker(sym)
    info = None
    last_exc = None
    for attempt in range(3):
        try:
            info = tk.info
            if info:
                break
        except Exception as e:
            last_exc = e
            time.sleep(5 * (attempt + 1))
    if not info:
        return {"symbol": sym,
                "_error": f"info failed: {type(last_exc).__name__}: {str(last_exc)[:120]}"
                          if last_exc else "info empty"}
    # yfinance 1.8 overwrites trailingPegRatio from a timeseries call; when
    # that call returns empty (transient, e.g. during a proxy slowdown),
    # info carries None even for stocks that have one — observed Dec 6,
    # 2026: AAPL/NVDA/UNH/AFRM all came back None while the rest of info
    # was intact. A stock with trailing P/E and positive trailing EPS
    # should have a trailing PEG, so retry those with a fresh Ticker;
    # accept None otherwise (pre-revenue / negative-earnings names).
    if info.get("trailingPegRatio") is None:
        tep, teps = info.get("trailingPE"), info.get("trailingEps")
        if tep is not None and teps is not None and teps > 0:
            for _ in range(2):
                time.sleep(5)
                try:
                    info2 = yf.Ticker(sym).info
                except Exception:
                    continue
                if info2:
                    info = info2
                    if info.get("trailingPegRatio") is not None:
                        break
    out["trailingPegRatio"] = info.get("trailingPegRatio")
    out["grossMargin"] = info.get("grossMargins")
    out["opMargin"] = info.get("operatingMargins")
    out["netMargin"] = info.get("profitMargins")
    out["fcf"] = info.get("freeCashflow")
    out["totalRevenue"] = info.get("totalRevenue")
    out["totalDebt"] = info.get("totalDebt")
    out["totalCash"] = info.get("totalCash")
    out["ebitda"] = info.get("ebitda")
    out["marketCap"] = info.get("marketCap")
    out["longName"] = info.get("longName") or info.get("shortName")
    out["industry"] = info.get("industry")
    out["country"] = info.get("country")
    # financialData forward growth estimates (same source the Nov 13 raw
    # pull read from earningsTrend +1y)
    out["fwdRevGrowth"] = info.get("revenueGrowth")
    out["fwdEpsGrowth"] = info.get("earningsGrowth")
    out["epsRevUp30d"] = None
    out["epsRevDown30d"] = None

    # --- 5y daily adjusted closes: mom12 + 1/3/5y price returns ---
    out["mom12"] = out["ret1y"] = out["ret3y"] = out["ret5y"] = None
    out["ret_base_dates"] = {}
    chart_err = None
    for attempt in range(2):
        try:
            hist = tk.history(period="5y", auto_adjust=True)
            if hist is None or hist.empty:
                chart_err = "empty history"
                break
            closes = hist["Close"].dropna()
            if len(closes) < 5:
                chart_err = f"only {len(closes)} closes"
                break
            pairs = [(int(ts.timestamp()), float(c))
                     for ts, c in closes.items()]
            last_t, last_c = pairs[-1]
            out["last_date"] = datetime.fromtimestamp(
                last_t, tz=timezone.utc).date().isoformat()
            out["last_close"] = last_c
            out["mom12"], d1 = _ret(pairs, last_t, last_c, 365)
            out["ret1y"] = out["mom12"]
            out["ret3y"], d3 = _ret(pairs, last_t, last_c, 3 * 365)
            first_t, first_c = pairs[0]
            out["ret5y"] = round((last_c / first_c - 1) * 100, 2)
            out["ret_base_dates"] = {
                "1y": d1, "3y": d3,
                "5y": datetime.fromtimestamp(first_t, tz=timezone.utc)
                      .date().isoformat(),
            }
            chart_err = None
            break
        except Exception as e:
            chart_err = f"{type(e).__name__}: {str(e)[:120]}"
            time.sleep(5 * (attempt + 1))
    if chart_err:
        out["_chart_error"] = chart_err
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", required=True)
    ap.add_argument("--list", required=True, help="universe list JSON")
    ap.add_argument("--out", required=True, help="output raw JSON (checkpoint)")
    ap.add_argument("--symbols", default=None,
                    help="comma-separated subset to fetch (validation only)")
    args = ap.parse_args()

    symbols = json.load(open(args.list))["symbols"]
    if args.symbols:
        want = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        symbols = [s for s in symbols if s in want]
        missing = [s for s in want if s not in symbols]
        if missing:
            print(f"WARNING: not in universe list, skipped: {missing}", flush=True)
    print(f"fetching {len(symbols)} symbols, asof {args.asof}", flush=True)

    done = {}
    if os.path.exists(args.out):
        done = json.load(open(args.out)).get("values", {})
        done = {k: v for k, v in done.items() if not v.get("_error")}
        print(f"resuming: {len(done)} already done", flush=True)
    try:
        for sym in symbols:
            if sym in done:
                continue
            for attempt in range(4):
                try:
                    done[sym] = fetch_symbol(sym, args.asof)
                    break
                except Exception as e:
                    if attempt < 3:
                        time.sleep(5 * (attempt + 1))
                        continue
                    done[sym] = {"symbol": sym, "_error": str(e)[:200]}
                    break
            if len(done) % 50 == 0 or len(done) == len(symbols):
                json.dump({"asof": args.asof, "source": "yfinance",
                           "values": done}, open(args.out, "w"))
                print(f"checkpoint: {len(done)}/{len(symbols)}", flush=True)
            time.sleep(random.uniform(0.4, 0.9))
    finally:
        json.dump({"asof": args.asof, "source": "yfinance",
                   "values": done}, open(args.out, "w"))
        n_err = sum(1 for v in done.values() if v.get("_error"))
        n_chart = sum(1 for v in done.values() if v.get("_chart_error"))
        print(f"FINAL: {len(done)}/{len(symbols)} "
              f"(fetch errors: {n_err}, chart errors: {n_chart})", flush=True)


if __name__ == "__main__":
    main()
