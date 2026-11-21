#!/usr/bin/env python3
"""
Automated version of the LMR-02 summary check: compare extracted data totals
(by cat_type x fy_qtr, net sales and litres) with the grand-total 'Summary' rows
printed in the PDF, and check structure against the previous quarter's extract.

Usage (from repo root):
    uv run --project lmr-get-update python -I .claude/skills/lmr-quarterly-update/scripts/compare_pdf_totals.py \
        lmr-get-update/input/<report>.pdf [--csv lmr-get-update/output/lmr_data_latest.csv] [--tol 25]

How PDF totals are found: each table page starts with a title like
'Wine Sales (Net $)' / 'Wine Sales (Litres)', then a header line with
'Fiscal 2025/26 Q2 ...' periods. The LAST line starting with 'Summary' across all
pages of a table is that category's grand total.

Exit code 0 = totals within tolerance and structure OK; 1 = something needs review.
"""

import argparse
import re
import sys
from pathlib import Path

import pandas as pd
import pdfplumber

REPO_ROOT = Path(__file__).resolve().parents[4]
OUTPUT_DIR = REPO_ROOT / "lmr-get-update" / "output"
TITLE_RE = re.compile(r"^(Beer|Refreshment Beverages|Spirits|Wine) Sales \((Net \$|Litres)\)")
PERIOD_RE = re.compile(r"Fiscal (\d{4})/(\d{2}) (Q\d)")


def to_num(s: str) -> float:
    s = s.replace("$", "").replace(",", "")
    neg = s.startswith("(") and s.endswith(")")
    v = float(s.strip("()"))
    return -v if neg else v


def pdf_totals(pdf_path: str) -> pd.DataFrame:
    grand = {}  # (cat_type, metric) -> (periods, values) from last Summary line seen
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            lines = (page.extract_text() or "").split("\n")
            if not lines or not (m := TITLE_RE.match(lines[0].strip())):
                continue
            cat_type = m.group(1)
            metric = "netsales" if m.group(2) == "Net $" else "litres"
            periods = None
            for ln in lines[1:4]:
                found = PERIOD_RE.findall(ln)
                if found:
                    # 'Fiscal 2025/26 Q2' -> FY2026Q2 (fiscal year named by end year)
                    periods = [f"FY{y[:2]}{yy}{q}" for y, yy, q in found]
                    break
            if not periods:
                continue
            for ln in lines:
                if ln.startswith("Summary"):
                    nums = re.findall(r"\(?-?\$?[\d,]+\)?", ln[len("Summary"):])
                    if len(nums) == len(periods):
                        grand[(cat_type, metric)] = (periods, [to_num(n) for n in nums])
    rows = [
        {"cat_type": c, "metric": met, "fy_qtr": p, "pdf": v}
        for (c, met), (ps, vs) in grand.items() for p, v in zip(ps, vs)
    ]
    return pd.DataFrame(rows)


def previous_extract(current_csv: Path, pdf_stem: str) -> Path | None:
    files = [f for f in OUTPUT_DIR.glob("*_db_upload.csv")
             if not f.name.startswith(pdf_stem) and f.resolve() != current_csv.resolve()]
    return max(files, key=lambda f: f.stat().st_mtime) if files else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--csv", default=str(OUTPUT_DIR / "lmr_data_latest.csv"))
    ap.add_argument("--tol", type=float, default=25,
                    help="max abs difference treated as rounding (default 25 $ / litres)")
    args = ap.parse_args()
    problems = []

    data = pd.read_csv(args.csv)
    pdf_df = pdf_totals(args.pdf)
    if pdf_df.empty:
        print("ERROR: no Summary total rows found in PDF - report layout may have changed")
        return 1

    # --- 1. totals vs PDF ---
    ext = (data.groupby(["cat_type", "fy_qtr"])[["netsales", "litres"]].sum()
           .reset_index().melt(id_vars=["cat_type", "fy_qtr"], var_name="metric", value_name="extracted"))
    cmp = pdf_df.merge(ext, on=["cat_type", "metric", "fy_qtr"], how="outer")
    cmp["diff"] = cmp["extracted"] - cmp["pdf"]
    cmp["ok"] = cmp["diff"].abs() <= args.tol

    print("=== 1. EXTRACTED vs PDF GRAND TOTALS ===")
    for metric in ["netsales", "litres"]:
        sub = cmp[cmp.metric == metric]
        piv = sub.pivot(index="cat_type", columns="fy_qtr", values="diff")
        print(f"\n{metric}: difference (extracted - PDF), tolerance +/-{args.tol:g}")
        print(piv.to_string(float_format=lambda v: f"{v:,.0f}"))
    print("\nMost recent quarter totals:")
    latest = cmp.fy_qtr.max()
    print(cmp[cmp.fy_qtr == latest][["cat_type", "metric", "pdf", "extracted", "diff"]]
          .to_string(index=False, float_format=lambda v: f"{v:,.0f}"))

    bad = cmp[~cmp.ok]
    if not bad.empty:
        problems.append(f"{len(bad)} total(s) outside tolerance or missing:\n"
                        + bad.to_string(index=False, float_format=lambda v: f"{v:,.0f}"))

    # --- 2. structure ---
    print("\n=== 2. STRUCTURE ===")
    qtrs = sorted(data.fy_qtr.unique())
    cats = sorted(data.cat_type.unique())
    print(f"Rows: {len(data)} | quarters: {qtrs} | cat_types: {cats}")
    if len(qtrs) != 5:
        problems.append(f"expected 5 quarters, found {len(qtrs)}")
    if len(cats) != 4:
        problems.append(f"expected 4 cat_types, found {len(cats)}")
    na = data[data.netsales.isna() | data.litres.isna()]
    if not na.empty:
        problems.append(f"{len(na)} rows with missing netsales/litres")
    dupes = data.duplicated(["cat_type", "category", "subcategory", "fy_qtr"]).sum()
    if dupes:
        problems.append(f"{dupes} duplicate cat/subcat/quarter rows")
    if data.astype(str).apply(lambda c: c.str.contains("'")).any().any():
        problems.append("apostrophe found in data - LMR-03 SQL insert would break")

    counts = data[data.fy_qtr == latest].groupby("cat_type").size()
    prev = previous_extract(Path(args.csv), Path(args.pdf).stem)
    if prev is not None:
        pdata = pd.read_csv(prev)
        pcounts = pdata[pdata.fy_qtr == pdata.fy_qtr.max()].groupby("cat_type").size()
        comp = pd.DataFrame({"this_report": counts, f"previous ({prev.name})": pcounts})
        print("\nSubcategory rows per cat_type, latest quarter of each report:")
        print(comp.to_string())
        if not counts.equals(pcounts):
            # not automatically a failure: LDB occasionally adds/drops subcategories
            ckey = ["cat_type", "category", "subcategory"]
            new = data[ckey].drop_duplicates().merge(pdata[ckey].drop_duplicates(), how="left", indicator=True)
            gone = pdata[ckey].drop_duplicates().merge(data[ckey].drop_duplicates(), how="left", indicator=True)
            print("\nWARNING: row counts differ from previous report")
            print("New subcategories:", new[new._merge == "left_only"][ckey].values.tolist())
            print("Dropped subcategories:", gone[gone._merge == "left_only"][ckey].values.tolist())
    else:
        print("\n(no previous extract found for structure comparison)")
        print(counts.to_string())

    print("\n=== RESULT ===")
    if problems:
        print("REVIEW NEEDED:")
        for p in problems:
            print(" -", p)
        return 1
    print("PASS: all totals within tolerance, structure OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
