"""Build the SkyRank Company Ratings dataset (data.json) for the app.

Generalized from build_picker_data.py (Nov 13, 2026): the snapshot date and
all input/output paths are parameters. Scores the same 8 of 17 v2 factors
that are computable from the Yahoo pull, using the v2 anchors from
score_v2.py verbatim:

  peg, opMargin, netMarginChg, fwdRevGrowth, fcfMargin, fcfYield, mom12, ndEbitda
NOT computable (arrive with a future refresh that stores estimate data):
  roic, cashConversion, grossMarginChg, revGrowthAccel, epsRevNorm,
  earnSurprise, estDispersion, intCoverage, mom12_1

Guards follow score_v2.py: FCF factors N/A for banks, fcfYield also N/A for
TSM, ndEbitda N/A for banks, opMargin N/A when totalRevenue is None
(pre-revenue).

Company descriptions: reused from the previous data.json (--prev) for
symbols that already have one; fetched via yfinance (longBusinessSummary,
truncated to ~600 chars) only for new symbols. This keeps the refresh from
re-fetching 518 descriptions every week.

Sanity guard: the run fails (exit 1, no output written) if fewer than 80%
of the universe scores, so a bad Yahoo day cannot publish a near-empty
dataset. (--min-stocks overrides the floor, for small validation runs.)

Usage:
    python build_data.py --asof YYYY-MM-DD --raw work/raw.json \\
        --nmc work/netmargin.json --list work/list.json \\
        --prev data.json --out data.json
"""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

# v2 anchors, copied verbatim from score_v2.py (2026-11-20)
ANCHORS = {
    'peg':          [(0.5, 0), (1.0, 1), (2.0, 3), (3.0, 5)],
    'opMargin':     [(0, 5), (15, 3), (25, 1.5), (40, 0)],
    'netMarginChg': [(-10, 5), (-5, 4), (0, 2.5), (5, 1), (10, 0)],
    'fwdRevGrowth': [(-10, 5), (0, 4), (10, 2.5), (20, 1), (30, 0)],
    'fcfMargin':    [(0, 5), (10, 3), (20, 1.5), (30, 0)],
    'fcfYield':     [(0, 5), (1, 4.5), (3, 3), (5, 1.5), (8, 0)],
    'mom12':        [(-60, 5), (-30, 4.5), (0, 3), (30, 1.5), (60, 0)],
    'ndEbitda':     [(0, 0), (1, 1.5), (2, 3), (3, 4), (4, 5)],
}

FACTOR_META = {
    'opMargin':     {"label": "Operating margin", "pillar": "Quality", "units": "%",
                     "def": "Operating income / revenue, trailing 12 months. Higher is better."},
    'fcfMargin':    {"label": "Free cash flow margin", "pillar": "Quality", "units": "%",
                     "def": "Free cash flow / revenue, trailing 12 months. Higher is better."},
    'netMarginChg': {"label": "Net margin change (YoY)", "pillar": "Quality", "units": "pp",
                     "def": "Net margin this quarter minus net margin a year ago, in percentage points."},
    'fwdRevGrowth': {"label": "Forward revenue growth", "pillar": "Growth", "units": "%",
                     "def": "Analysts' expected revenue growth for the coming year. Higher is better."},
    'peg':          {"label": "PEG ratio", "pillar": "Valuation", "units": "x",
                     "def": "Trailing price/earnings divided by trailing earnings growth (smoothed year-over-year net income growth), computed by SkyRank. Lower is better."},
    'fcfYield':     {"label": "Free cash flow yield", "pillar": "Valuation", "units": "%",
                     "def": "Free cash flow / market value. Higher is better."},
    'ndEbitda':     {"label": "Net debt / EBITDA", "pillar": "Balance sheet", "units": "x",
                     "def": "(Total debt minus cash) / EBITDA. Lower is better."},
    'mom12':        {"label": "12-month price momentum", "pillar": "Price momentum", "units": "%",
                     "def": "Share price change over the last 12 months. Higher is better."},
}

PILLAR_WEIGHTS = {"Quality": 0.20, "Growth": 0.20, "Estimate momentum": 0.20,
                  "Valuation": 0.15, "Balance sheet": 0.10, "Price momentum": 0.15}

MIN_FRACTION = 0.80
MAXLEN = 600


def score(x, anchors):
    if x is None:
        return None
    if x <= anchors[0][0]:
        return anchors[0][1]
    if x >= anchors[-1][0]:
        return anchors[-1][1]
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return anchors[-1][1]


def pct(d):
    return None if d is None else d * 100


def is_bank(industry):
    return bool(industry) and "bank" in industry.lower()


def fmt_date(iso):
    y, m, d = iso.split("-")
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{months[int(m) - 1]} {int(d)}, {y}"


def fetch_desc(sym):
    try:
        import yfinance as yf
        desc = yf.Ticker(sym).info.get("longBusinessSummary")
        if not desc:
            return None
        desc = " ".join(desc.split())
        return desc[:MAXLEN].rsplit(" ", 1)[0] + "…" if len(desc) > MAXLEN else desc
    except Exception as e:
        print(f"  FAIL desc {sym}: {e}", flush=True)
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", required=True)
    ap.add_argument("--raw", required=True)
    ap.add_argument("--nmc", required=True)
    ap.add_argument("--list", required=True)
    ap.add_argument("--prev", default=None,
                    help="previous data.json (descriptions are reused from it)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-stocks", type=int, default=None,
                    help="override the 80%-of-universe sanity floor "
                         "(validation only)")
    args = ap.parse_args()

    raw = json.load(open(args.raw))["values"]
    nmc = json.load(open(args.nmc))["values"]
    lst = json.load(open(args.list))
    print(f"raw names: {len(raw)}", flush=True)

    # sanity: mom12 units — v2 anchors are in percent (-60..60)
    sample = {s: raw[s].get("mom12") for s in ("NVDA", "AAPL", "MSFT", "TSLA") if s in raw}
    print("mom12 samples (expect percent-scale, e.g. tens):", sample, flush=True)

    stocks, missing_industry = [], 0
    for sym, r in raw.items():
        if r.get("_error") or not r:
            continue
        bank = is_bank(r.get("industry"))
        f = {}

        def put(name, x, rnd=2):
            y = score(x, ANCHORS[name])
            if y is not None:
                f[name] = {"raw": round(x, rnd), "score": round(y, 3)}

        # In-house trailing PEG (Dec 13, 2026): trailing P/E divided by
        # smoothed YoY net-income growth % (fetch_netmargin.py). Yahoo
        # stopped serving trailingPegRatio and redefined pegRatio, so
        # neither field is used. Guards: positive P/E and trailing EPS;
        # growth below 2% (incl. negative) -> PEG missing (tiny/negative
        # denominator); raw PEG capped at 10 (anchors already score
        # >=3.0 as 5, so the cap only bounds the displayed raw value).
        peg = None
        tpe, teps = r.get("trailingPE"), r.get("trailingEps")
        growth = (nmc.get(sym) or {}).get("eps_growth_pct")
        if tpe and tpe > 0 and teps and teps > 0 and growth is not None and growth >= 2:
            peg = min(tpe / growth, 10.0)
        put("peg", peg)
        put("opMargin", pct(r.get("opMargin")) if r.get("totalRevenue") is not None else None, 1)
        put("netMarginChg", (nmc.get(sym) or {}).get("chg_pp"))
        put("fwdRevGrowth", pct(r.get("fwdRevGrowth")), 1)
        if not bank and r.get("fcf") is not None and r.get("totalRevenue"):
            put("fcfMargin", r["fcf"] / r["totalRevenue"] * 100, 1)
        if not bank and sym != "TSM" and r.get("fcf") is not None and r.get("marketCap"):
            put("fcfYield", r["fcf"] / r["marketCap"] * 100)
        put("mom12", r.get("mom12"), 1)
        if not bank and r.get("ebitda") and r["ebitda"] > 0 \
                and r.get("totalDebt") is not None and r.get("totalCash") is not None:
            put("ndEbitda", (r["totalDebt"] - r["totalCash"]) / r["ebitda"])

        if not r.get("industry"):
            missing_industry += 1
        # index membership from the universe list meta (indexes list;
        # falls back to parsing the legacy "+"-joined source string)
        m = lst.get("meta", {}).get(sym) or {}
        indexes = list(m.get("indexes") or [])
        if not indexes and m.get("source"):
            indexes = [p for p in m["source"].split("+") if p]
        stocks.append({"sym": sym, "name": r.get("longName") or sym,
                       "industry": r.get("industry") or "Unknown",
                       "sector": r.get("sector") or None,
                       "factors": f, "indexes": indexes})

    print(f"stocks kept: {len(stocks)} (missing industry: {missing_industry})", flush=True)
    for k in ANCHORS:
        cov = sum(1 for s in stocks if k in s["factors"])
        print(f"  coverage {k}: {cov}/{len(stocks)}", flush=True)

    # sanity floor: 80% of the universe must score (an absolute 480 made
    # sense for 518 names, not for ~1,000); --min-stocks overrides it
    n_universe = len(lst.get("symbols", [])) or len(stocks)
    floor = args.min_stocks if args.min_stocks is not None \
        else int(MIN_FRACTION * n_universe)
    if len(stocks) < floor:
        print(f"ABORT: only {len(stocks)} stocks (minimum {floor}, "
              f"{int(MIN_FRACTION * 100)}% of {n_universe}-name universe) — "
              f"not writing {args.out}", flush=True)
        sys.exit(1)

    # --- descriptions: reuse from previous data.json, fetch only new ones ---
    prev_desc = {}
    prev_sector = {}
    if args.prev and os.path.exists(args.prev):
        prev = json.load(open(args.prev))
        prev_desc = {s["sym"]: s.get("description")
                     for s in prev.get("stocks", []) if s.get("description")}
        prev_sector = {s["sym"]: s.get("sector")
                       for s in prev.get("stocks", []) if s.get("sector")}
        print(f"reusing {len(prev_desc)} descriptions from {args.prev}", flush=True)
    # sector: Yahoo primary sector (v1.10 filter); fall back to the
    # previous snapshot's sector when Yahoo returns none this week
    for s in stocks:
        if not s.get("sector"):
            s["sector"] = prev_sector.get(s["sym"])
    n_sector = sum(1 for s in stocks if s.get("sector"))
    print(f"sector coverage: {n_sector}/{len(stocks)}", flush=True)
    todo = [s["sym"] for s in stocks if not prev_desc.get(s["sym"])]
    if todo:
        print(f"fetching {len(todo)} new descriptions", flush=True)
        with ThreadPoolExecutor(max_workers=8) as ex:
            for sym, desc in zip(todo, ex.map(fetch_desc, todo)):
                if desc:
                    prev_desc[sym] = desc
        print(f"descriptions now: "
              f"{sum(1 for s in stocks if prev_desc.get(s['sym']))}/{len(stocks)}",
              flush=True)
    for s in stocks:
        s["description"] = prev_desc.get(s["sym"])

    n_overlap = lst.get("n_overlap")
    n_r1000 = lst.get("n_r1000")
    n_r1000_only = lst.get("n_r1000_only")
    date_str = fmt_date(args.asof)
    data = {
        "asof": args.asof,
        "universe": f"S&P 500 + Nasdaq 100 + Russell 1000 "
                    f"({len(stocks)} names, deduplicated)",
        "method": "SkyRank v2 (US 7,536,333): each factor scored 0-5 by piecewise-linear "
                  "anchors (0 = most attractive). Composite = average of the selected "
                  "factors' scores — equal weight, or pillar-weighted (Quality 20 / Growth 20 / "
                  "Estimate momentum 20 / Valuation 15 / Balance sheet 10 / Price momentum 15; "
                  "a pillar's weight is split equally among its selected factors, then "
                  "renormalized). Stocks missing a selected factor are scored on the selected "
                  "factors they have, with the missing ones named. Letter grades: A 0-1, "
                  "B >1-2, C >2-3, D >3-4, E >4-5.",
        "factors_available": list(ANCHORS.keys()),
        "factors_coming_next_version": ["roic", "cashConversion", "grossMarginChg",
                                        "revGrowthAccel", "epsRevNorm", "earnSurprise",
                                        "estDispersion", "intCoverage", "mom12_1"],
        "factor_meta": FACTOR_META,
        "pillar_weights": PILLAR_WEIGHTS,
        "notes": [
            f"Snapshot as of {date_str} — prices and fundamentals are as of the "
            f"latest available close, not live.",
            "PEG is computed by SkyRank as trailing P/E divided by smoothed "
            "year-over-year net income growth (up to the 2 most recent "
            "complete YoY quarter pairs). Yahoo stopped publishing its "
            "trailing PEG in Dec 2026, so PEG values from Dec 2026 onward "
            "are not directly comparable with earlier snapshots. PEG is "
            "shown only when earnings growth is at least 2%; raw values "
            "are capped at 10.",
            "FCF-based factors and net debt/EBITDA are not computed for banks (free cash flow "
            "is not meaningful for them); FCF yield is also not computed for TSM.",
            "Sector percentile ranks a stock's composite against peers in the same industry.",
            "Each stock carries its Yahoo Finance primary sector (Technology, "
            "Healthcare, Financial Services, Consumer Cyclical, Communication "
            "Services, Industrials, Consumer Defensive, Energy, Basic Materials, "
            "Real Estate, Utilities); index rankings can be filtered to any "
            "combination of sectors.",
            f"Index membership (S&P 500 / Nasdaq 100 / Russell 1000) is as of the same "
            f"{date_str} snapshot; {n_overlap} stocks are in both the S&P 500 and "
            f"the Nasdaq 100, and {n_r1000_only} are in the Russell 1000 only.",
        ],
        "stocks": stocks,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    json.dump(data, open(args.out, "w"), indent=1)
    print(f"wrote {args.out} ({os.path.getsize(args.out)/1024:.0f} KB, "
          f"{len(stocks)} stocks)", flush=True)


if __name__ == "__main__":
    main()
