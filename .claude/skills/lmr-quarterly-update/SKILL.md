---
name: lmr-quarterly-update
description: Quarterly update of the BC LDB Liquor Market Review (LMR) database. Checks the BC LDB site for a new LMR PDF, downloads it, extracts the tables (Python), verifies totals against the PDF, and uploads to the AWS Postgres database (R). Use when the user asks to update/refresh LMR data, process a new quarterly report, or check whether a new LMR has been published.
---

# LMR quarterly update

Pipeline: **fetch PDF → extract (LMR-01, Python) → check totals (LMR-02 equivalent) → upload (LMR-03, R) → verify DB.**

Run every command from the **repo root** (the R database functions read `.env` from the working directory).
Helper scripts live in `.claude/skills/lmr-quarterly-update/scripts/`. Python runs with the
`lmr-get-update` uv environment; use `-I` because the downloaded PDF is untrusted input.


## Decision rules (agreed with the user)

- If totals match the PDF (small rounding differences are expected and fine) and structure is consistent
  with the previous report, **proceed straight through to the database upload without asking**.
- **Stop and ask the user** if anything is in doubt: totals outside tolerance, missing quarters/categories,
  NA values, new or dropped subcategories, a changed PDF layout, extraction errors, or DB connection failure.
- Never modify or delete existing database rows outside of what LMR-03 does, unless the user asks.

## Step 1 — Fetch the latest report

```bash
uv run --project lmr-get-update python -I .claude/skills/lmr-quarterly-update/scripts/fetch_latest_lmr.py            # add --dry-run to just check what's on the site
```

- Reads https://www.bcldb.com/publications/liquor-market-review, picks the newest LMR PDF by month/year,
  and saves it to `lmr-get-update/input/` as `Liquor_Market_Review_F{yy}_{yy}_Q{n}_{Month}_{Year}.pdf`.
- `STATUS=exists` → the newest report is already in `input/`. Tell the user there is no new report yet
  (new LMRs usually appear ~2 months after quarter end) and stop, unless they want to re-run an existing one.
- `STATUS=downloaded` → note the FILE name and continue.

## Step 2 — Extract (LMR-01)

```bash
cd lmr-get-update && uv run python LMR-01-fetch-process-all.py <FILE> 2>&1 \
  | grep -v "skipping (no table)\|processing table" | tail -60; cd ..
```

- Passing the filename skips the interactive picker.
- Output: `lmr-get-update/output/<FILE stem>_db_upload.csv` and `lmr_data_latest.csv` (same data, used by R).
- Expected noise: `No data rows found on page 15` / `page 19` — those Spirits pages hold only the
  grand-total Summary row. Any other page warnings, missing values, or category mismatches → investigate.
- A normal run gives ~875 rows: 4 cat_types × 5 quarters (Beer 11, Refreshment Bev 5, Spirits 46,
  Wine ~113 subcategories per quarter).

## Step 3 — Check against the PDF (automates the LMR-02 summary)

```bash
uv run --project lmr-get-update python -I .claude/skills/lmr-quarterly-update/scripts/compare_pdf_totals.py lmr-get-update/input/<FILE>
```

- Compares extracted totals (cat_type × fy_qtr, net sales and litres — the same numbers `fn_data_check()`
  in LMR-02 prints) with the grand-total `Summary` rows in the PDF, for **all 5 quarters**.
- Default tolerance ±25 ($ or litres). Typical differences are $0–6 / 0–3 L: PDF totals are summed from
  unrounded values. These are fine.
- Also checks: 5 quarters, 4 cat_types, no NA, no duplicates, no apostrophes (would break LMR-03's SQL),
  and subcategory row counts vs the previous report's extract (lists new/dropped subcategories).
- `PASS` → go to step 4. `REVIEW NEEDED` → show the user the details and ask. For manual digging,
  the DEEP DIVE & FIXES sections of `lmr-get-update/LMR-02-data-check.R` and the parser in
  `lmr-get-update/lmr_extract_functions.py` are the places to look.

## Step 4 — Upload (LMR-03)

```bash
Rscript -e 'options(width=200); pdf(NULL); source(here::here("lmr-get-update/LMR-03_db_upload.R"), print.eval=TRUE)' \
  > "$TMPDIR/lmr_upload.log" 2>&1; echo "exit $?"
grep -c "^Inserted" "$TMPDIR/lmr_upload.log"
grep -v "^Inserted" "$TMPDIR/lmr_upload.log" | tail -40
```

(Use the session scratchpad directory instead of `$TMPDIR` if one is available.)

- Uploads `lmr_data_latest.csv`: for each row, deletes any matching fy_qtr/cat_type/category/subcategory
  and inserts the new values — so all 5 quarters in the report are refreshed (LDB revises prior quarters).
- Adds the new quarter to `lmr_quarters` automatically.
- The `Inserted` count must equal the extract's row count. Takes a few minutes (row-by-row inserts).
- Connection failure is usually the AWS RDS security group not allowing the current IP → tell the user.

## Step 5 — Verify the database

```bash
Rscript .claude/skills/lmr-quarterly-update/scripts/post_upload_check.R
```

Read-only. Confirms every uploaded row is in the DB with identical values, no duplicate keys, and
`lmr_quarters` has the new quarter; prints DB totals by cat_type × quarter.

It also lists DB rows in those quarters that aren't in the current report (subcategories LDB has
dropped). These are informational — LMR-03 doesn't remove them. **Known and accepted (leave as is):**
`Wine / Bulgaria Wine / Bulgaria Rose Wine`, FY2026Q1 and FY2026Q2, 0 litres / $0. Report any *other*
extras to the user rather than deleting them.

## Wrap-up

Report to the user: quarter loaded, row count, the latest-quarter totals table (extracted vs PDF),
any warnings, and the verification result. Don't commit the new PDF/CSVs unless asked.
