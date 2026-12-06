"""Build the SkyRank universe (S&P 500 + Nasdaq-100 + Russell 1000, deduped,
common stocks only).

Generalized from build_universe_ndx100_20261113.py: the snapshot date is a
parameter, and the constituent lists are downloaded live from Wikipedia
instead of read from /tmp files.

Sources:
- S&P 500: Wikipedia "List of S&P 500 companies"
- Nasdaq-100: Wikipedia "List of NASDAQ-100 companies"
- Russell 1000: Wikipedia "List of Russell 1000 companies" (1,021 rows,
  last edited Nov 12, 2026 at build time; reconstituted annually in June)

Same exclusions as the Nov 13 build (no ETFs, preferreds, warrants, rights,
units, notes) — applied to the Nasdaq-100 and Russell 1000 names as a safety
check. Yahoo ticker mapping: '.' -> '-' (BRK.B -> BRK-B).

Each symbol's meta carries "indexes": ["SP500", "NDX100", "R1000"] subset
(plus "source", the "+"-joined form, for readability). The Russell 1000
contains nearly all of the S&P 500 and Nasdaq-100; the 15 names in the old
518-stock universe that are NOT in the Russell 1000 are non-US listings
(ARM, ASML, MELI, PDD, SHOP, NXPI, CCEP, FER, TEL, TRI, STX, NBIS, SKYD,
VYLR) plus ERIE — they stay in the universe via SP500/NDX100.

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
R1000_URL = "https://en.wikipedia.org/wiki/List_of_Russell_1000_companies"

BAD_NAME = re.compile(
    # word-boundary patterns only: bare "unit"/"right" substrings would
    # wrongly exclude "United", "Unity", "Bright", "Wright", "Communities"
    r"\bwarrants?\b|\brights?\b|\bunits?\b|\bpreferred\b|\bpreference\b|"
    r"\bnotes?\s+due\b|\bdebenture\b|\bsenior\s+notes\b|\bsubordinated\b|"
    r"\bbaby\s+bond\b|\betf\b|\bfund\b|\bclosed.end\b|%|\bnotes,|\bnotes$",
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

    # ---------------- Russell 1000 ----------------
    r_tables = pd.read_html(StringIO(download(R1000_URL)))
    r1000_t = None
    for t in r_tables:
        cols = [str(c).lower() for c in t.columns]
        if "symbol" in cols and "company" in cols:
            r1000_t = t
            break
    assert r1000_t is not None, "Russell 1000 table not found on Wikipedia page"
    r1000 = {}
    n_bad = 0
    for _, row in r1000_t.iterrows():
        raw_sym = str(row["Symbol"]).strip()
        name = str(row["Company"]).strip()
        if not raw_sym or raw_sym.lower() == "nan":
            continue
        if BAD_NAME.search(name):
            n_bad += 1
            print("  excluded (name filter):", raw_sym, name, flush=True)
            continue
        r1000[yahoo_sym(raw_sym)] = {"company": name, "source": "R1000",
                                     "raw_symbol": raw_sym}
    print(f"Russell 1000: {len(r1000)} symbols (excluded {n_bad})", flush=True)

    # ---------------- merge / dedupe ----------------
    # meta[sym]["indexes"] is the canonical membership list; "source" is
    # the "+"-joined form in SP500, NDX100, R1000 order.
    ORDER = ["SP500", "NDX100", "R1000"]
    meta = {}
    for sym, m in list(r1000.items()) + list(sp500.items()) + list(ndx100.items()):
        if sym in meta:
            if m["source"] not in meta[sym]["indexes"]:
                meta[sym]["indexes"].append(m["source"])
        else:
            meta[sym] = {"company": m["company"], "indexes": [m["source"]],
                         "raw_symbol": m["raw_symbol"]}
    for sym, m in meta.items():
        m["indexes"] = [i for i in ORDER if i in m["indexes"]]
        m["source"] = "+".join(m["indexes"])
        # keep the S&P 500 company name as an extra where it differs
        if "SP500" in m["indexes"] and sym in sp500:
            m["sp500_company"] = sp500[sym]["company"]
    n_overlap = sum(1 for m in meta.values()
                    if "SP500" in m["indexes"] and "NDX100" in m["indexes"])
    n_r1000_only = sum(1 for m in meta.values() if m["indexes"] == ["R1000"])
    symbols = sorted(meta.keys())
    print(f"overlap SP500&NDX100: {n_overlap}", flush=True)
    print(f"Russell-1000-only names: {n_r1000_only}", flush=True)
    print(f"FINAL universe: {len(symbols)} symbols", flush=True)
    weird = [s for s in symbols if not re.fullmatch(r"[A-Z0-9\-]+", s)]
    print("symbols with unusual chars:", weird[:20], "count:", len(weird), flush=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump({"asof": args.asof,
               "source": "Wikipedia S&P 500 + Wikipedia Nasdaq-100 + Wikipedia "
                         "Russell 1000 lists, " + args.asof,
               "n_sp500": len(sp500), "n_ndx100": len(ndx100),
               "n_r1000": len(r1000),
               "n_overlap": n_overlap, "n_r1000_only": n_r1000_only,
               "symbols": symbols, "meta": meta},
              open(args.out, "w"), indent=1)
    print("wrote", args.out, flush=True)


if __name__ == "__main__":
    main()
