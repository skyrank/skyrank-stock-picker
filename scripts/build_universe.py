"""Build the SkyRank universe (S&P 500 + Nasdaq-100, deduped, common stocks only).

Generalized from build_universe_ndx100_20261113.py: the snapshot date is a
parameter, and the constituent lists are downloaded live from Wikipedia
instead of read from /tmp files.

Sources:
- S&P 500: Wikipedia "List of S&P 500 companies"
- Nasdaq-100: Wikipedia "List of NASDAQ-100 companies"

Same exclusions as the Nov 13 build (no ETFs, preferreds, warrants, rights,
units, notes) — applied to the Nasdaq-100 names as a safety check.
Yahoo ticker mapping: '.' -> '-' (BRK.B -> BRK-B).

Usage:
    python build_universe.py --asof YYYY-MM-DD --out work/list.json
"""
import argparse
import json
import os
import re
from io import StringIO

import pandas as pd
import requests

SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
NDX_URL = "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies"

BAD_NAME = re.compile(
    r"warrant|right|unit|preferred|preference|notes?\s+due|debenture|"
    r"senior\s+notes|subordinated|baby\s+bond|\betf\b|\bfund\b|"
    r"closed.end|%|notes,|notes$",
    re.IGNORECASE,
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/126.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
}


def yahoo_sym(sym):
    return sym.replace(".", "-").replace("/", "-").strip().upper()


def download(url):
    r = requests.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    return r.text


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", required=True, help="snapshot date YYYY-MM-DD")
    ap.add_argument("--out", required=True, help="output list JSON path")
    args = ap.parse_args()

    # ---------------- S&P 500 ----------------
    tables = pd.read_html(StringIO(download(SP500_URL)))
    sp = None
    for t in tables:
        cols = [str(c).lower() for c in t.columns]
        if "symbol" in cols and "security" in cols:
            sp = t
            break
    assert sp is not None, "S&P 500 table not found on Wikipedia page"
    sp500 = {}
    for _, row in sp.iterrows():
        raw_sym = str(row["Symbol"]).strip()
        name = str(row["Security"]).strip()
        if not raw_sym or raw_sym.lower() == "nan":
            continue
        sp500[yahoo_sym(raw_sym)] = {"company": name, "source": "SP500",
                                     "raw_symbol": raw_sym}
    print(f"S&P 500: {len(sp500)} symbols", flush=True)

    # ---------------- Nasdaq-100 ----------------
    ndx_tables = pd.read_html(StringIO(download(NDX_URL)))
    ndx = None
    for t in ndx_tables:
        cols = [str(c).lower() for c in t.columns]
        if "ticker" in cols and "company" in cols:
            ndx = t
            break
    assert ndx is not None, "Nasdaq-100 table not found on Wikipedia page"
    print("NDX table shape:", ndx.shape, "cols:", list(ndx.columns), flush=True)
    ndx100 = {}
    n_bad = 0
    for _, row in ndx.iterrows():
        raw_sym = str(row["Ticker"]).strip()
        name = str(row["Company"]).strip()
        if not raw_sym or raw_sym.lower() == "nan":
            continue
        if BAD_NAME.search(name):
            n_bad += 1
            print("  excluded (name filter):", raw_sym, name, flush=True)
            continue
        ndx100[yahoo_sym(raw_sym)] = {"company": name, "source": "NDX100",
                                      "raw_symbol": raw_sym}
    print(f"Nasdaq-100: {len(ndx100)} symbols (excluded {n_bad})", flush=True)

    # ---------------- merge / dedupe ----------------
    meta = dict(ndx100)
    n_overlap = 0
    for sym, m in sp500.items():
        if sym in meta:
            n_overlap += 1
            meta[sym]["source"] = "SP500+NDX100"
            meta[sym]["sp500_company"] = m["company"]
        else:
            meta[sym] = m
    symbols = sorted(meta.keys())
    print(f"overlap SP500&NDX100: {n_overlap}", flush=True)
    print(f"FINAL universe: {len(symbols)} symbols", flush=True)
    weird = [s for s in symbols if not re.fullmatch(r"[A-Z0-9\-]+", s)]
    print("symbols with unusual chars:", weird[:20], "count:", len(weird), flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump({"asof": args.asof,
               "source": "Wikipedia S&P 500 + Wikipedia Nasdaq-100 list, " + args.asof,
               "n_sp500": len(sp500), "n_ndx100": len(ndx100),
               "n_overlap": n_overlap,
               "symbols": symbols, "meta": meta},
              open(args.out, "w"), indent=1)
    print("wrote", args.out, flush=True)


if __name__ == "__main__":
    main()
