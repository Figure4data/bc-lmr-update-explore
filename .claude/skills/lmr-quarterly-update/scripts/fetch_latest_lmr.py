#!/usr/bin/env python3
"""
Find the newest Liquor Market Review PDF on the BC LDB publications page and
download it to lmr-get-update/input/ (unless already present).

Saved name is standardized, dropping BC LDB suffixes like '_updated (1)_0':
    Liquor_Market_Review_F{yy}_{yy}_Q{n}_{Month}_{Year}.pdf

Usage (from repo root):
    uv run --project lmr-get-update python -I .claude/skills/lmr-quarterly-update/scripts/fetch_latest_lmr.py [--force] [--dry-run]

Last line of output is machine-readable:
    STATUS=downloaded FILE=<name>   new report saved
    STATUS=exists FILE=<name>       latest report already in input/ (nothing new)
Exit code 1 on errors (page unreachable, no PDF links, download not a PDF).
"""

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urljoin

import requests

PAGE_URL = "https://www.bcldb.com/publications/liquor-market-review"
REPO_ROOT = Path(__file__).resolve().parents[4]
INPUT_DIR = REPO_ROOT / "lmr-get-update" / "input"
HEADERS = {"User-Agent": "Mozilla/5.0 (lmr-update script)"}

MONTHS = {"March": 3, "June": 6, "September": 9, "December": 12}
QTR_BY_MONTH = {6: 1, 9: 2, 12: 3, 3: 4}


def parse_period(name: str):
    """Return (year, month_name) from a decoded PDF filename, or None."""
    m = re.search(r"(March|June|September|December)[\s_\-]+(\d{4})", name)
    return (int(m.group(2)), m.group(1)) if m else None


def standard_name(year: int, month: str) -> str:
    mnum = MONTHS[month]
    q = QTR_BY_MONTH[mnum]
    # BC fiscal year runs Apr-Mar: Jun/Sep/Dec of Y are in FY Y/Y+1; Mar of Y is in FY Y-1/Y
    fy_start = year if mnum != 3 else year - 1
    return (f"Liquor_Market_Review_F{fy_start % 100:02d}_{(fy_start + 1) % 100:02d}"
            f"_Q{q}_{month}_{year}.pdf")


def already_have(year: int, month: str) -> Path | None:
    """Match any naming convention used in input/ over the years."""
    mm = f"{MONTHS[month]:02d}"
    for f in INPUT_DIR.glob("*.pdf"):
        norm = f.name.replace("_", " ")
        if re.search(rf"{month}\s+{year}", norm) or f.name.startswith(f"LMR_{year}_{mm}_"):
            return f
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="download even if already present")
    ap.add_argument("--dry-run", action="store_true", help="report only, don't download")
    args = ap.parse_args()

    resp = requests.get(PAGE_URL, headers=HEADERS, timeout=60)
    resp.raise_for_status()
    hrefs = set(re.findall(r'href="([^"]+\.pdf)"', resp.text, flags=re.I))

    candidates = []
    for h in hrefs:
        decoded = unquote(h)
        if "market review" not in decoded.replace("_", " ").lower():
            continue
        period = parse_period(decoded)
        if period:
            candidates.append((period[0], MONTHS[period[1]], period[1], urljoin(PAGE_URL, h)))

    if not candidates:
        print(f"ERROR: no Liquor Market Review PDF links found on {PAGE_URL}")
        return 1

    candidates.sort(reverse=True)
    year, _, month, url = candidates[0]
    target = standard_name(year, month)
    print(f"Latest report on site: {month} {year}")
    print(f"URL: {url}")

    existing = already_have(year, month)
    if existing and not args.force:
        print(f"Already in input/: {existing.name}")
        print(f"STATUS=exists FILE={existing.name}")
        return 0

    if args.dry_run:
        print(f"Would download to input/{target}")
        print(f"STATUS=new FILE={target}")
        return 0

    pdf = requests.get(url, headers=HEADERS, timeout=120)
    pdf.raise_for_status()
    if not pdf.content.startswith(b"%PDF"):
        print("ERROR: downloaded content is not a PDF")
        return 1
    (INPUT_DIR / target).write_bytes(pdf.content)
    print(f"Saved {len(pdf.content) / 1024:.0f} KB to lmr-get-update/input/{target}")
    print(f"STATUS=downloaded FILE={target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
