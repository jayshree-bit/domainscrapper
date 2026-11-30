"""
Web UI for the Traffic.cv scraper.

Put this file (and the templates/ folder) next to main.py, config.py,
database.py, excel_import.py, traffic_scraper.py and excel_export.py,
then run:

    pip install flask
    python app.py

and open http://127.0.0.1:7000
"""

import asyncio
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request, send_file
from playwright.async_api import async_playwright

from config import INPUT_FILE, HEADLESS
from database import get_domain_statuses, get_history, get_history_item
from excel_import import import_domains
from excel_export import export_reports, export_history, parse_overview
import traffic_scraper
from traffic_scraper import (
    scrape_domain,
    launch_context,
    next_delay,
    BlockedError
)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB upload limit

lock = threading.Lock()

job = {
    "running": False,
    "stop": False,
    "filename": "",
    "items": [],        # [{"domain": ..., "status": pending|running|completed|failed}]
    "done": 0,
    "total": 0,
    "log": [],
    "message": "",
    "export_file": "",
}


# ----------------------------------------------------------------------
# Logging: everything the scraper prints is mirrored into the UI log.
# ----------------------------------------------------------------------

def log(text):
    stamp = datetime.now().strftime("%H:%M:%S")
    job["log"].append(f"[{stamp}] {text}")
    del job["log"][:-500]


class LogTee:
    def __init__(self, original):
        self.original = original

    def write(self, text):
        self.original.write(text)
        for line in text.splitlines():
            if line.strip():
                log(line.strip())

    def flush(self):
        self.original.flush()


# ----------------------------------------------------------------------
# Scraping job (runs in a background thread)
# ----------------------------------------------------------------------

async def scrape_all(targets, headless, delay, force=False):

    async with async_playwright() as playwright:

        context = await launch_context(playwright, headless)

        try:
            for index, item in enumerate(targets, start=1):

                if job["stop"]:
                    log("Stopped. Remaining domains were not scraped.")
                    break

                item["status"] = "running"

                try:
                    result = await scrape_domain(
                        context,
                        item["domain"],
                        headless=headless,
                        force=force
                    )

                except BlockedError as error:

                    # Leave it (and the rest) pending so a later run retries.
                    item["status"] = "pending"

                    job["message"] = (
                        f"Stopped: {error} Wait a while, "
                        "then start again."
                    )

                    log(job["message"])
                    break

                item["status"] = "completed" if result else "failed"
                job["done"] = index

                skipped = bool(result and result.get("skipped"))

                # No waiting after a skipped (already scraped) domain.
                if delay and not skipped and index < len(targets) and not job["stop"]:
                    await asyncio.sleep(next_delay(index, delay))

        finally:
            await context.close()


def run_job(targets, headless, delay, force=False):

    original_stdout = sys.stdout
    sys.stdout = LogTee(original_stdout)

    try:
        asyncio.run(scrape_all(targets, headless, delay, force))

        output = export_reports()

        if output:
            job["export_file"] = str(output)
            if not job["message"]:
                job["message"] = f"Finished. Excel saved to {output}"
        elif not job["message"]:
            job["message"] = "Finished, but no data was saved to export."

    except Exception as error:
        log(f"ERROR: {error}")
        job["message"] = f"Stopped by an error: {error}"

    finally:
        sys.stdout = original_stdout

        for item in targets:
            if item["status"] == "running":
                item["status"] = "failed"

        job["running"] = False
        job["stop"] = False


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------

@app.get("/")
def index():
    return render_template("index.html", headless_default=bool(HEADLESS))


@app.post("/api/upload")
def upload():

    if job["running"]:
        return jsonify(error="A scrape is running. Stop it before importing a new file."), 409

    file = request.files.get("file")

    if not file or not file.filename:
        return jsonify(error="Choose an Excel file to import."), 400

    if not file.filename.lower().endswith((".xlsx", ".xls")):
        return jsonify(error="Only .xlsx or .xls files can be imported."), 400

    Path(INPUT_FILE).parent.mkdir(parents=True, exist_ok=True)
    file.save(INPUT_FILE)

    try:
        domains = import_domains()
    except ValueError as error:
        return jsonify(error=str(error)), 400
    except Exception as error:
        return jsonify(error=f"Could not read the Excel file: {error}"), 400

    if not domains:
        return jsonify(error="No valid domains found in the file."), 400

    statuses = get_domain_statuses(domains)

    items = [
        {
            "domain": domain,
            "status": (
                statuses.get(domain)
                if statuses.get(domain) in ("completed", "failed")
                else "pending"
            )
        }
        for domain in domains
    ]

    with lock:
        job["items"] = items
        job["filename"] = file.filename
        job["done"] = 0
        job["total"] = 0
        job["log"] = []
        job["message"] = ""
        job["export_file"] = ""

    log(f"Imported {len(items)} domains from {file.filename}")

    return jsonify(ok=True, count=len(items))


@app.post("/api/start")
def start():

    data = request.get_json(silent=True) or {}

    force = bool(data.get("force", False))
    headless = bool(data.get("headless", HEADLESS))

    try:
        delay = max(0.0, float(data.get("delay", 3)))
    except (TypeError, ValueError):
        delay = 3.0

    with lock:

        if job["running"]:
            return jsonify(error="A scrape is already running."), 409

        if not job["items"]:
            return jsonify(error="Import an Excel file first."), 400

        # Re-check the database: domains scraped since the import are skipped.
        if not force:
            statuses = get_domain_statuses(
                [item["domain"] for item in job["items"]]
            )
            for item in job["items"]:
                if statuses.get(item["domain"]) == "completed":
                    item["status"] = "completed"

        targets = [
            item for item in job["items"]
            if force or item["status"] != "completed"
        ]

        if not targets:
            return jsonify(
                error="All domains are already completed. "
                      "Tick 'Re-scrape completed domains' to run them again."
            ), 400

        for item in targets:
            item["status"] = "pending"

        job.update(
            running=True,
            stop=False,
            done=0,
            total=len(targets),
            message="",
            export_file=""
        )

    log(f"Starting {len(targets)} domains (browser {'hidden' if headless else 'visible'})")

    threading.Thread(
        target=run_job,
        args=(targets, headless, delay, force),
        daemon=True
    ).start()

    return jsonify(ok=True, total=len(targets))


@app.post("/api/stop")
def stop():

    if job["running"]:
        job["stop"] = True
        log("Stop requested. Finishing the current domain first.")

    return jsonify(ok=True)


@app.get("/api/status")
def status():

    return jsonify(
        running=job["running"],
        stopping=job["running"] and job["stop"],
        filename=job["filename"],
        items=job["items"],
        done=job["done"],
        total=job["total"],
        log=job["log"][-200:],
        message=job["message"],
        captcha=traffic_scraper.challenge["waiting"],
        captcha_domain=traffic_scraper.challenge["domain"]
    )


@app.get("/api/download")
def download():

    try:
        output = export_reports()
    except Exception as error:
        return jsonify(error=f"Could not create the Excel file: {error}"), 500

    if not output:
        return jsonify(error="No scraped data yet. Run a scrape first."), 404

    return send_file(
        output,
        as_attachment=True,
        download_name=Path(output).name
    )


# ----------------------------------------------------------------------
# History (everything stored in MongoDB)
# ----------------------------------------------------------------------

def format_time(value):
    return str(value)[:19].replace("T", " ") if value else ""


@app.get("/api/history")
def history_list():

    search = request.args.get("domain", "").strip().lower() or None

    # Fetch ALL matching history records without any limit
    docs = get_history(search, limit=0)

    rows = []

    for doc in docs:

        overview = parse_overview(doc)

        rows.append({
            "id": str(doc["_id"]),
            "domain": doc.get("domain", ""),
            "scraped_at": format_time(doc.get("scraped_at")),
            "report_month": overview["Report Month"],
            "global_rank": overview["Global Rank"],
            "total_visits": overview["Total Visits"],
            "bounce_rate": overview["Bounce Rate"],
            "domain_age": overview["Domain Age"]
        })

    return jsonify(
        rows=rows,
        count=len(rows),
        limited=False
    )

@app.get("/api/history/download")
def history_download():

    search = request.args.get("domain", "").strip().lower() or None

    try:
        output = export_history(search)
    except Exception as error:
        return jsonify(error=f"Could not create the history file: {error}"), 500

    if not output:
        return jsonify(error="No history stored yet."), 404

    return send_file(
        output,
        as_attachment=True,
        download_name=Path(output).name
    )


@app.get("/api/history/<item_id>/json")
def history_json(item_id):

    doc = get_history_item(item_id)

    if not doc:
        return jsonify(error="Snapshot not found."), 404

    doc.pop("_id", None)

    stamp = format_time(doc.get("scraped_at")).replace(" ", "_").replace(":", "-")
    name = f"{doc.get('domain', 'report')}_{stamp}.json"

    return Response(
        json.dumps(doc, indent=2, ensure_ascii=False, default=str),
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


if __name__ == "__main__":
    # use_reloader=False keeps the background scrape thread from being killed.
    app.run(host="0.0.0.0", port=7000, debug=False, threaded=True, use_reloader=False)