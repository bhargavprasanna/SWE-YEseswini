"""Merge several benchmark CSVs (e.g. from parallel runs) into one file: python3 scripts/merge_csv.py out.csv a.csv b.csv ..."""
import csv
import sys

out, *ins = sys.argv[1:]
rows = []
for path in ins:
    with open(path, newline="", encoding="utf-8") as fh:
        rows.extend(csv.DictReader(fh))
with open(out, "w", newline="", encoding="utf-8") as fh:
    writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
print(f"merged {len(rows)} rows -> {out}")
