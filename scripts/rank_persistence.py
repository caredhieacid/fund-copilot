#!/usr/bin/env python3
"""Descriptive sanity check: did a past report's scores carry any information?

Usage (weeks or months after saving a report's JSON):

    .venv/bin/python scripts/rank_persistence.py /tmp/alipay_fund_report.json

Fetches current NAV for the old report's funds and prints the Spearman rank
correlation between the old final_score and each fund's realized return since
the old report's data_as_of. This is a smoke test of the scoring's rank
persistence, NOT an optimization target — never tune weights against it
(n is tiny, windows overlap, and doing so would be textbook overfitting).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fund_picker import load_adjusted_nav  # noqa: E402


def realized_return(code: str, since: str, ttl_hours: float) -> float | None:
    try:
        nav, _ = load_adjusted_nav(code, ttl_hours)
    except Exception:
        return None
    nav = nav.copy()
    nav["date"] = pd.to_datetime(nav["date"])
    nav = nav.sort_values("date")
    base = nav[nav["date"] >= pd.Timestamp(since)]
    if base.empty or len(base) < 2:
        return None
    return float(base["nav"].iloc[-1] / base["nav"].iloc[0] - 1.0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="JSON report produced by fund_picker.py")
    parser.add_argument("--cache-ttl-hours", type=float, default=8.0)
    args = parser.parse_args()

    payload = json.loads(args.report.read_text(encoding="utf-8"))
    since = payload.get("data_as_of")
    if not since:
        raise SystemExit("Report JSON lacks data_as_of; regenerate with a current version.")
    rows = []
    for item in payload.get("results", []):
        realized = realized_return(item["code"], since, args.cache_ttl_hours)
        if realized is not None:
            rows.append({"code": item["code"], "name": item.get("name", ""), "score": item["final_score"], "realized": realized})
    if len(rows) < 5:
        raise SystemExit(f"Only {len(rows)} funds evaluable — too few for even a descriptive check.")

    frame = pd.DataFrame(rows).sort_values("score", ascending=False)
    spearman = float(frame["score"].corr(frame["realized"], method="spearman"))
    print(frame.to_string(index=False, formatters={"realized": "{:+.2%}".format, "score": "{:.1f}".format}))
    print(f"\nSince {since}: Spearman(score, realized return) = {spearman:.3f}  (n={len(frame)})")
    print("Descriptive only — small n, overlapping windows. Never tune weights against this number.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
