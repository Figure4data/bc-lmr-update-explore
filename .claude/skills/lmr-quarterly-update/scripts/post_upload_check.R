## Post-upload check: compare database contents with the file just uploaded
## Usage (from repo root, so .env is found):
##   Rscript .claude/skills/lmr-quarterly-update/scripts/post_upload_check.R [path/to/upload.csv]
## Read-only. Exit code 1 if any uploaded row is missing or values differ.

suppressMessages({
  library(tidyverse); library(glue); library(here); library(RPostgres)
})
options(width = 200, scipen = 999)
suppressMessages(source(here("functions/lmr_db_functions.R")))

args <- commandArgs(trailingOnly = TRUE)
f <- if (length(args) > 0) args[1] else here("lmr-get-update/output/lmr_data_latest.csv")
up <- read_csv(f, show_col_types = FALSE)
keys <- c("fy_qtr", "cat_type", "category", "subcategory")

con <- dbx_get_con()
db <- dbGetQuery(con, glue("SELECT * FROM lmr_data
                            WHERE fy_qtr >= '{min(up$fy_qtr)}' AND fy_qtr <= '{max(up$fy_qtr)}';"))
qtrs <- dbGetQuery(con, "SELECT fy_qtr, end_qtr_dt FROM lmr_quarters ORDER BY fy_qtr DESC LIMIT 1;")
dbDisconnect(con)

cat("Latest quarter in lmr_quarters:", qtrs$fy_qtr, "(", as.character(qtrs$end_qtr_dt), ")\n")
problems <- character()
if (qtrs$fy_qtr != max(up$fy_qtr)) problems <- c(problems, "lmr_quarters not updated to latest quarter")

# 1. every uploaded row present with same values
joined <- up %>% left_join(db, by = keys, suffix = c("_up", "_db"))
missing <- joined %>% filter(is.na(lmr_id))
mismatch <- joined %>% filter(!is.na(lmr_id),
                              abs(litres_up - litres_db) > 0.5 | abs(netsales_up - netsales_db) > 0.5)
dupes <- db %>% count(across(all_of(keys))) %>% filter(n > 1)
cat("Uploaded rows:", nrow(up), "| found in DB:", nrow(up) - nrow(missing),
    "| value mismatches:", nrow(mismatch), "| duplicate keys in DB:", nrow(dupes), "\n")
if (nrow(missing)) { problems <- c(problems, "uploaded rows missing from DB"); print(missing %>% select(all_of(keys))) }
if (nrow(mismatch)) { problems <- c(problems, "DB values differ from upload"); print(mismatch) }
if (nrow(dupes)) { problems <- c(problems, "duplicate keys in DB"); print(dupes) }

# 2. DB rows in these quarters that were NOT in the upload (stale/dropped subcategories)
extra <- db %>% anti_join(up, by = keys)
if (nrow(extra)) {
  cat("\nRows in DB for these quarters that are not in this report (informational):\n")
  print(extra %>% select(all_of(keys), litres, netsales, created_at))
}

# 3. totals by cat_type x quarter from DB
cat("\nDB totals (net sales):\n")
print(db %>% group_by(cat_type, fy_qtr) %>% summarise(v = sum(netsales), .groups = "drop") %>%
        pivot_wider(names_from = fy_qtr, values_from = v) %>% mutate(across(-cat_type, ~ comma(.x))))
cat("\nDB totals (litres):\n")
print(db %>% group_by(cat_type, fy_qtr) %>% summarise(v = sum(litres), .groups = "drop") %>%
        pivot_wider(names_from = fy_qtr, values_from = v) %>% mutate(across(-cat_type, ~ comma(.x))))

if (length(problems)) {
  cat("\nREVIEW NEEDED:\n", paste("-", problems, collapse = "\n"), "\n")
  quit(status = 1)
}
cat("\nPASS: database matches upload\n")
