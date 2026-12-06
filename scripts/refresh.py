"""Weekly refresh orchestrator for the SkyRank Company Ratings data.json.

Runs the four pipeline steps in order for a snapshot date (default: today,
UTC), then writes data.json at the repo root:

  1. build_universe.py  — re-pull S&P 500 + Nasdaq-100 + Russell 1000
     constituents (Wikipedia)
  2. fetch_phase_a.py    — Yahoo data via yfinance (fundamentals + 5y prices)
  3. fetch_netmargin.py  — smoothed YoY net-margin change (yfinance statements)
  4. build_data.py       — score the 8 v2 factors, merge descriptions, write data.json

Intermediate files live in --work (default "work/", not committed). Only
data.json is committed by the workflow. Any step that exits non-zero aborts
the run, so a bad fetch can never publish a partial dataset. build_data.py
additionally refuses to write data.json if fewer than 80% of the universe
scores.

Usage:
    python scripts/refresh.py [--asof YYYY-MM-DD] [--work work] [--data-out data.json]
    python scripts/refresh.py --asof 2026-12-07 --symbols AAPL,MSFT,JPM   # validation only
"""
import argparse
import os
import subprocess
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))


def run(step, cmd):
    print(f"\n=== {step}: {' '.join(cmd)} ===", flush=True)
    r = subprocess.run(cmd)
    if r.returncode != 0:
        print(f"ABORT: {step} failed (exit {r.returncode})", flush=True)
        sys.exit(r.returncode)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--asof", default=date.today().isoformat(),
                    help="snapshot date YYYY-MM-DD (default: today)")
    ap.add_argument("--work", default="work",
                    help="intermediate files dir (default: work/)")
    ap.add_argument("--data-out", default="data.json",
                    help="output data.json path (default: data.json)")
    ap.add_argument("--symbols", default=None,
                    help="comma-separated subset for validation only")
    ap.add_argument("--min-stocks", type=int, default=None,
                    help="override build_data.py's 80%-of-universe sanity floor "
                         "(validation only)")
    args = ap.parse_args()

    os.makedirs(args.work, exist_ok=True)
    list_path = os.path.join(args.work, f"list_{args.asof}.json")
    raw_path = os.path.join(args.work, f"raw_{args.asof}.json")
    nmc_path = os.path.join(args.work, f"netmargin_{args.asof}.json")
    py = sys.executable

    run("1/4 build universe", [py, os.path.join(HERE, "build_universe.py"),
                               "--asof", args.asof, "--out", list_path])

    cmd = [py, os.path.join(HERE, "fetch_phase_a.py"),
           "--asof", args.asof, "--list", list_path, "--out", raw_path]
    if args.symbols:
        cmd += ["--symbols", args.symbols]
    run("2/4 fetch phase A (yfinance)", cmd)

    cmd = [py, os.path.join(HERE, "fetch_netmargin.py"),
           "--asof", args.asof, "--list", list_path, "--out", nmc_path]
    if args.symbols:
        cmd += ["--symbols", args.symbols]
    run("3/4 fetch net margin change", cmd)

    prev = args.data_out if os.path.exists(args.data_out) else None
    cmd = [py, os.path.join(HERE, "build_data.py"),
           "--asof", args.asof, "--raw", raw_path, "--nmc", nmc_path,
           "--list", list_path, "--out", args.data_out]
    if prev:
        cmd += ["--prev", prev]
    if args.min_stocks is not None:
        cmd += ["--min-stocks", str(args.min_stocks)]
    run("4/4 build data.json", cmd)

    print(f"\nDONE: refresh complete for asof {args.asof} -> {args.data_out}",
          flush=True)


if __name__ == "__main__":
    main()
