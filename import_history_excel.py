"""
Import a Traffic_CV_History Excel file straight into MongoDB.

Run it from the project folder (next to config.py and database.py):

    .\\.venv\\Scripts\\python.exe import_history_excel.py "C:\\path\\Traffic_CV_History.xlsx"

Add --dry-run to see what would happen without writing anything.

It writes to whatever your .env says, for example:

    MONGO_DB=CompanyTrafficDB
    MONGO_COLLECTION=traffic_reports

* MONGO_COLLECTION (traffic_reports): one document per domain (the latest
  snapshot), marked status "completed" so the scraper skips these domains.
* scraping_history (same database): one document per Excel row, so the
  History panel in the UI shows the old snapshots.

Safe to run more than once. Domains that already hold real scraped data
(full report text, tables, charts) are never overwritten.
"""

import re
import sys
import argparse
from datetime import datetime, timezone

import pandas as pd
from pymongo import UpdateOne

from config import WEBSITE_URL, MONGO_DB, MONGO_COLLECTION
from database import reports, history


# Excel column -> label used in the scraped report text. The app's export
# and History panel read these labels, so imported rows show up everywhere.
OVERVIEW_LINES = [
    ("Report Month", "Traffic report"),
    ("Global Rank", "Global rank"),
    ("Country Rank", "Country rank"),
    ("Total Visits", "Total Visits"),
    ("Avg Duration", "Avg. Duration"),
    ("Pages Per Visit", "Pages per Visit"),
    ("Bounce Rate", "Bounce Rate"),
    ("Created", "Created"),
    ("Expires", "Expires"),
    ("Updated", "Updated"),
    ("Domain Age", "Domain Age"),
]

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
AGE_RE = re.compile(r"^[\d.]+\s*(years?|months?|days?)", re.IGNORECASE)

BATCH_SIZE = 500


def clean(value):

    if value is None:
        return ""

    if isinstance(value, float) and pd.isna(value):
        return ""

    return str(value).strip()


def fix_artifacts(overview):
    """
    The old text parser sometimes captured the wrong text: Country Rank
    became the next label ("TOTAL VISITS") and some dates became website
    prose. Blank those out so bad values do not enter the database.
    """

    if overview["Country Rank"].upper() == "TOTAL VISITS":
        overview["Country Rank"] = ""

    for column in ("Created", "Expires", "Updated"):
        if not DATE_RE.match(overview[column]):
            overview[column] = ""

    if not AGE_RE.match(overview["Domain Age"]):
        overview["Domain Age"] = ""

    return overview


def load_documents(path, raw=False):
    """Read the workbook and return (documents, ignored_row_count)."""

    sheets = pd.read_excel(path, sheet_name=None, dtype=str)

    if "History" not in sheets:
        raise SystemExit(
            'The Excel file needs a "History" sheet '
            "(the file made by Download Excel in the History panel)."
        )

    sources = {}

    traffic = sheets.get("Traffic Sources")

    if traffic is not None:

        for row in traffic.fillna("").to_dict("records"):

            key = (
                clean(row.get("Domain")).lower(),
                clean(row.get("Scraped At"))
            )

            sources.setdefault(key, []).append({
                "source": clean(row.get("Source")),
                "percentage": clean(row.get("Traffic Percentage"))
            })

    documents = []
    ignored = 0

    for row in sheets["History"].fillna("").to_dict("records"):

        domain = clean(row.get("Domain")).lower()
        status = clean(row.get("Status")) or "completed"

        if not domain or status != "completed":
            ignored += 1
            continue

        scraped_text = clean(row.get("Scraped At"))
        scraped_at = pd.to_datetime(scraped_text, errors="coerce")

        if pd.isna(scraped_at):
            scraped_at = datetime.now(timezone.utc).replace(tzinfo=None)
        else:
            scraped_at = scraped_at.to_pydatetime()

        overview = {
            column: clean(row.get(column))
            for column, _ in OVERVIEW_LINES
        }

        if not raw:
            overview = fix_artifacts(overview)

        source_list = [
            item
            for item in sources.get((domain, scraped_text), [])
            if item["source"] and item["percentage"]
        ]

        # Same "Label: value" text the scraper stores, so the existing
        # export and History panel can read imported rows too.
        lines = [
            f"{label}: {overview[column]}"
            for column, label in OVERVIEW_LINES
            if overview[column]
        ]

        lines += [
            f"{item['source']} {item['percentage']}"
            for item in source_list
        ]

        documents.append({
            "domain": domain,
            "report_url": (
                clean(row.get("Report URL"))
                or f"https://traffic.cv/{domain}"
            ),
            "status": "completed",
            "scraped_at": scraped_at,
            "overview": overview,
            "traffic_sources": source_list,
            "full_report_text": "\n".join(lines),
            "source": WEBSITE_URL,
            "imported_from_excel": True
        })

    return documents, ignored


def write_in_batches(collection, operations):

    inserted = 0
    updated = 0

    for start in range(0, len(operations), BATCH_SIZE):

        result = collection.bulk_write(
            operations[start:start + BATCH_SIZE],
            ordered=False
        )

        inserted += result.upserted_count
        updated += result.modified_count

    return inserted, updated


def import_documents(documents, reports_collection, history_collection, dry_run=False):

    # Newest snapshot per domain goes into the main collection.
    latest = {}

    for doc in documents:

        current = latest.get(doc["domain"])

        if current is None or doc["scraped_at"] > current["scraped_at"]:
            latest[doc["domain"]] = doc

    existing = {
        doc["domain"]: doc
        for doc in reports_collection.find(
            {"domain": {"$in": list(latest)}},
            {"domain": 1, "status": 1, "imported_from_excel": 1}
        )
    }

    now = datetime.now(timezone.utc).replace(tzinfo=None)

    report_ops = []
    kept = 0

    for domain, doc in latest.items():

        old = existing.get(domain)

        # Real scraped data always wins over an import.
        if (
            old
            and old.get("status") == "completed"
            and not old.get("imported_from_excel")
        ):
            kept += 1
            continue

        report_ops.append(UpdateOne(
            {"domain": domain},
            {
                "$set": {**doc, "imported_at": now},
                "$setOnInsert": {"created_at": now}
            },
            upsert=True
        ))

    # One history row per Excel row; existing rows are never changed.
    history_ops = [
        UpdateOne(
            {"domain": doc["domain"], "scraped_at": doc["scraped_at"]},
            {"$setOnInsert": {**doc, "imported_at": now}},
            upsert=True
        )
        for doc in documents
    ]

    summary = {
        "domains": len(latest),
        "kept_real_data": kept,
        "history_rows": len(history_ops)
    }

    if dry_run:
        summary["report_writes"] = len(report_ops)
        return summary

    summary["reports_inserted"], summary["reports_updated"] = (
        write_in_batches(reports_collection, report_ops)
    )

    summary["history_inserted"], _ = (
        write_in_batches(history_collection, history_ops)
    )

    return summary


def main():

    parser = argparse.ArgumentParser(
        description="Import a Traffic_CV_History Excel file into MongoDB."
    )
    parser.add_argument("file", help="Path to the Excel file")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be imported without writing anything"
    )
    parser.add_argument(
        "--raw",
        action="store_true",
        help="Import values exactly as in the Excel (no clean-up of parser artifacts)"
    )
    args = parser.parse_args()

    print(f"Database:   {MONGO_DB}")
    print(f"Collection: {MONGO_COLLECTION}  (+ scraping_history)")
    print(f"File:       {args.file}\n")

    documents, ignored = load_documents(args.file, raw=args.raw)

    print(f"Rows read from the History sheet: {len(documents) + ignored}")
    print(f"Rows ignored (no domain or not completed): {ignored}")

    summary = import_documents(
        documents,
        reports,
        history,
        dry_run=args.dry_run
    )

    print("\n" + ("DRY RUN, nothing written" if args.dry_run else "DONE"))

    for key, value in summary.items():
        print(f"  {key}: {value}")


if __name__ == "__main__":
    sys.exit(main())