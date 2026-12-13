"""Fetch smoothed YoY change in net margin (pp) for the SkyRank universe.

Generalized from fetch_netmargin_chg_ndx100_20261113.py: the snapshot date
and the input/output paths are parameters. Logic is unchanged.

  netMarginChg = 100 * ((NI0+NI1)/(Rev0+Rev1) - (NI4+NI5)/(Rev4+Rev5)),
  i.e. aggregate up to the 2 most recent complete YoY quarter pairs;
  falls back to a single complete pair when only one exists.
Sanity guard: the factor is skipped (null) when either margin print falls
outside [-50%, +75%] as likely bad vendor data.
Null also when no complete YoY quarter pair exists or revenue is
missing/non-positive/below $5M.

Checkpoints every 50 symbols; resumes on restart. Polite delays between symbols.

Usage:
    python fetch_netmargin.py --asof YYYY-MM-DD --list work/list.json --out work/netmargin.json
"""
import argparse
import json
import os
import random
import time

DEF = ("12-factor model. YoY change in net margin, pp, smoothed: aggregate up to the 2 most "
       "recent complete YoY quarter pairs: 100*((NI0+NI1)/(Rev0+Rev1) - (NI4+NI5)/(Rev4+Rev5)); "
       "falls back to a single complete pair when only one exists. Sanity guard: factor skipped "
       "when either margin print is outside [-50%,+75%] as likely bad vendor data.")


def rev_row(idx):
    # yfinance 1.8 / Yahoo renamed the revenue row to OperatingRevenue
    # (Dec 2026); the old names are kept for older statement formats.
    # Missing this rename is what zeroed netMarginChg coverage in the
    # Dec 8, 2026 snapshot (0/1,038).
    for cand in ("OperatingRevenue", "Total Revenue", "TotalRevenue"):
        if cand in idx:
            return cand
    return None


def ni_row(idx):
    for cand in ("Net Income", "NetIncome"):
        if cand in idx:
            return cand
    return None


def _bad(v):
    try:
        import pandas as pd
        return v is None or (isinstance(v, float) and pd.isna(v))
    except Exception:
        return v is None


def fetch_one(ticker_factory, sym):
    """Returns dict for the symbol."""
    q = ticker_factory(sym).get_income_stmt(freq="quarterly")
    rr, nr = rev_row(q.index), ni_row(q.index)
    if not rr or not nr or q.shape[1] < 5:
        return {"chg_pp": None, "eps_growth_pct": None, "note": "insufficient quarterly data"}
    pairs = []
    for i in range(q.shape[1] - 4):
        c_now, c_ago = q.columns[i], q.columns[i + 4]
        vals = [q.loc[rr, c_now], q.loc[nr, c_now], q.loc[rr, c_ago], q.loc[nr, c_ago]]
        if any(_bad(v) for v in vals):
            continue
        rev_now, ni_now, rev_ago, ni_ago = vals
        if rev_now <= 0 or rev_ago <= 0 or abs(rev_now) < 5e6 or abs(rev_ago) < 5e6:
            continue
        pairs.append((c_now, c_ago, rev_now, ni_now, rev_ago, ni_ago))
        if len(pairs) == 2:
            break
    if not pairs:
        return {"chg_pp": None, "eps_growth_pct": None, "note": "no complete YoY quarter pair"}
    rev_n = sum(p[2] for p in pairs); ni_n = sum(p[3] for p in pairs)
    rev_a = sum(p[4] for p in pairs); ni_a = sum(p[5] for p in pairs)
    m_now, m_ago = ni_n / rev_n, ni_a / rev_a
    # Smoothed YoY net-income growth (%), same quarter pairs — the
    # earnings-growth input for the in-house trailing PEG (build_data.py).
    # Yahoo no longer serves trailingPegRatio or EPS history, so PEG is
    # computed as trailing P/E / this growth rate. Growth from a
    # non-positive base is meaningless -> None.
    eps_growth_pct = None
    if ni_a > 0 and ni_n > 0:
        eps_growth_pct = round(100.0 * (ni_n / ni_a - 1), 2)
    if not (-0.50 <= m_now <= 0.75) or not (-0.50 <= m_ago <= 0.75):
        return {"chg_pp": None, "eps_growth_pct": eps_growth_pct,
                "note": (f"margin outside sane range (now {100*m_now:.1f}%, "
                         f"ago {100*m_ago:.1f}%) — factor skipped")}
    chg_pp = 100.0 * (m_now - m_ago)
    return {
        "chg_pp": round(chg_pp, 2),
        "eps_growth_pct": eps_growth_pct,
        "pairs_used": len(pairs),
        "q_now": f"{str(pairs[-1][0])[:10]}..{str(pairs[0][0])[:10]}",
        "q_ago": f"{str(pairs[-1][1])[:10]}..{str(pairs[0][1])[:10]}",
        "margin_now_pct": round(100.0 * m_now, 2),
        "margin_ago_pct": round(100.0 * m_ago, 2),
    }


def main():
    import yfinance as yf
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", required=True)
    ap.add_argument("--list", required=True, help="universe list JSON")
    ap.add_argument("--out", required=True, help="output netmargin JSON (checkpoint)")
    ap.add_argument("--symbols", default=None,
                    help="comma-separated subset to fetch (validation only)")
    args = ap.parse_args()

    symbols = json.load(open(args.list))["symbols"]
    if args.symbols:
        want = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        symbols = [s for s in symbols if s in want]
    print(f"fetching netMarginChg for {len(symbols)} symbols, asof {args.asof}",
          flush=True)
    done = {}
    if os.path.exists(args.out):
        done = json.load(open(args.out)).get("values", {})
        print(f"resuming: {len(done)} already done", flush=True)
    try:
        for i, sym in enumerate(symbols):
            if sym in done:
                continue
            for attempt in range(3):
                try:
                    done[sym] = fetch_one(yf.Ticker, sym)
                    break
                except Exception as e:
                    if attempt < 2:
                        time.sleep(5 * (attempt + 1))
                        continue
                    done[sym] = {"chg_pp": None, "eps_growth_pct": None,
                                 "note": f"error: {type(e).__name__}: {str(e)[:120]}"}
                    break
            if len(done) % 50 == 0 or len(done) == len(symbols):
                json.dump({"asof": args.asof, "def": DEF, "values": done},
                          open(args.out, "w"))
                print(f"checkpoint: {len(done)}/{len(symbols)}", flush=True)
            time.sleep(random.uniform(0.4, 0.9))
    finally:
        json.dump({"asof": args.asof, "def": DEF, "values": done},
                  open(args.out, "w"))
        print(f"FINAL: {len(done)}/{len(symbols)}", flush=True)


if __name__ == "__main__":
    main()
