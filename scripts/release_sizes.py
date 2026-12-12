# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""adsb.lol's prod and staging releases side by side, with sizes, to spot a day that was cut short.

Usage:
    uv run scripts/release_sizes.py                          # the week to yesterday (UTC)
    uv run scripts/release_sizes.py --days 2026-12-01..2026-12-11

For each UTC day: prod and staging sizes (with their part counts), the usual size (median prod of the week
before, releases.typical_size), and the verdict: which release the pipeline would stream, or REFUSED when that
release is under releases.MIN_SHARE of the usual size (the converter then treats the day as not published;
traces_to_parquet.py --allow-small overrides). Probes the download links, as the pipeline does, so it needs
no GitHub token.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone

import releases


def default_days(today: date) -> str:
    return f"{today - timedelta(days=7)}..{today - timedelta(days=1)}"


def _gb(size: int, parts: int) -> str:
    return f"{size / 1e9:.2f} GB ({parts})" if size else "-"


def main(argv=None, probe=releases.probe) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", help="UTC days, YYYY-MM-DD or A..B (default: the week to yesterday)")
    opts = ap.parse_args(argv)
    days = releases.parse_days(opts.days or default_days(datetime.now(timezone.utc).date()))
    probe = releases._memo(probe)  # neighbouring days share their week of history
    print(f"{'day':<12}{'prod':<16}{'staging':<16}{'usual':<10}verdict")
    for d in days:
        r = releases.report(d, probe=probe)
        usual = f"{r['typical'] / 1e9:.2f} GB" if r["typical"] else "-"
        if r["refused"]:
            verdict = f"REFUSED: {r['size'] / r['typical']:.0%} of usual"
        elif r["chosen"]:
            verdict = "staging" if "-staging-" in r["chosen"] else "prod"
        else:
            verdict = "not published"
        print(f"{d!s:<12}{_gb(r['prod'], r['prod_parts']):<16}{_gb(r['staging'], r['staging_parts']):<16}"
              f"{usual:<10}{verdict}")


if __name__ == "__main__":
    main()
