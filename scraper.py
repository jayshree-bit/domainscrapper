
import os
import re
import json
import asyncio
import hashlib
from pathlib import Path
from datetime import datetime, timezone

import pandas as pd
from bs4 import BeautifulSoup
from pymongo import MongoClient, UpdateOne
from dotenv import load_dotenv
from playwright.async_api import async_playwright

load_dotenv()

BASE_DIR = Path(__file__).parent
INPUT_FILE = BASE_DIR / "input" / "company_domains.xlsx"
TEMP_JSON = BASE_DIR / "temp" / "json"
TEMP_HTML = BASE_DIR / "temp" / "html"
OUTPUT_DIR = BASE_DIR / "output"

for folder in [TEMP_JSON, TEMP_HTML, OUTPUT_DIR]:
    folder.mkdir(parents=True, exist_ok=True)

MONGO = MongoClient(os.getenv("MONGO_URI"))
DB = MONGO[os.getenv("MONGO_DB", "CompanyTrafficDB")]
COLLECTION = DB[os.getenv("MONGO_COLLECTION", "traffic_reports")]

BASE_URL = "https://traffic.cv"


def clean_domain(value):
    value = str(value).strip().lower()

    if not value or value == "nan":
        return None

    value = re.sub(r"^https?://", "", value)
    value = value.split("/")[0].split("?")[0]
    value = value.removeprefix("www.")

    if not re.fullmatch(
        r"(?=.{1,253}$)[a-z0-9-]+(?:\.[a-z0-9-]+)+",
        value
    ):
        return None

    return value


def load_domains():
    df = pd.read_excel(INPUT_FILE)

    # Change "domain" if your Excel column has another name.
    column = next(
        (c for c in df.columns if str(c).strip().lower()
         in ["domain", "website", "company domain"]),
        None
    )

    if column is None:
        raise ValueError("Excel must contain a Domain column")

    domains = []

    for value in df[column]:
        domain = clean_domain(value)

        if domain and domain not in domains:
            domains.append(domain)

    return domains


def extract_report(html, domain):
    soup = BeautifulSoup(html, "html.parser")

    # Remove scripts and styling from text extraction.
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    report_text = soup.get_text("\n", strip=True)

    tables = []

    for table_index, table in enumerate(soup.find_all("table")):
        rows = []

        for tr in table.find_all("tr"):
            cells = [
                cell.get_text(" ", strip=True)
                for cell in tr.find_all(["th", "td"])
            ]

            if cells:
                rows.append(cells)

        if rows:
            tables.append({
                "table_number": table_index + 1,
                "rows": rows
            })

    headings = [
        h.get_text(" ", strip=True)
        for h in soup.find_all(["h1", "h2", "h3", "h4"])
    ]

    return {
        "domain": domain,
        "page_title": (
            soup.title.get_text(strip=True)
            if soup.title else ""
        ),
        "description": (
            soup.find("meta", attrs={"name": "description"})
            .get("content", "")
            if soup.find("meta", attrs={"name": "description"})
            else ""
        ),
        "headings": headings,
        "tables": tables,
        "full_report_text": report_text,
        "report_html": html
    }


async def scrape_domain(browser, domain):
    print(f"\nProcessing: {domain}")

    page = await browser.new_page(
        viewport={"width": 1440, "height": 1000}
    )

    try:
        await page.goto(
            BASE_URL,
            wait_until="domcontentloaded",
            timeout=60000
        )

        await page.locator("input").first.wait_for(
            state="visible",
            timeout=20000
        )

        # The homepage has an Analyze action.
        search_input = page.locator("input").first
        await search_input.fill(domain)

        analyze_button = page.get_by_role(
            "button",
            name=re.compile("Analyze", re.I)
        )

        await analyze_button.click()

        # Wait for the report navigation/render.
        await page.wait_for_load_state(
            "domcontentloaded",
            timeout=30000
        )

        await page.wait_for_timeout(4000)

        # Capture the complete rendered page.
        html = await page.content()
        result = extract_report(html, domain)

        result["source"] = BASE_URL
        result["scraped_at"] = datetime.now(
            timezone.utc
        ).isoformat()

        result["status"] = (
            "completed"
            if domain.lower() in result["full_report_text"].lower()
            else "review_required"
        )

        # Keep an independent copy of each report.
        filename = re.sub(r"[^a-zA-Z0-9.-]", "_", domain)

        json_path = TEMP_JSON / f"{filename}.json"
        html_path = TEMP_HTML / f"{filename}.html"

        with open(json_path, "w", encoding="utf-8") as file:
            json.dump(result, file, indent=2, ensure_ascii=False)

        html_path.write_text(html, encoding="utf-8")

        # Upsert: one latest report per domain.
        COLLECTION.update_one(
            {"domain": domain},
            {
                "$set": {
                    **result,
                    "temp_json": str(json_path),
                    "temp_html": str(html_path)
                },
                "$setOnInsert": {
                    "created_at": datetime.now(timezone.utc)
                }
            },
            upsert=True
        )

        print(f"Saved: {domain} [{result['status']}]")

        return result

    except Exception as error:
        print(f"Failed: {domain}: {error}")

        COLLECTION.update_one(
            {"domain": domain},
            {
                "$set": {
                    "status": "failed",
                    "error": str(error),
                    "last_attempt": datetime.now(timezone.utc)
                }
            },
            upsert=True
        )

        return None

    finally:
        await page.close()


def export_excel():
    documents = list(
        COLLECTION.find(
            {"status": {"$in": ["completed", "review_required"]}},
            {"_id": 0}
        )
    )

    if not documents:
        print("No reports available for export")
        return

    overview = []
    history = []
    sources = []
    regions = []
    keywords = []
    raw_tables = []

    for doc in documents:
        overview.append({
            "Domain": doc.get("domain"),
            "Page Title": doc.get("page_title"),
            "Description": doc.get("description"),
            "Status": doc.get("status"),
            "Scraped At": doc.get("scraped_at")
        })

        # Preserve extracted tables even before exact
        # section-specific selectors are configured.
        for table in doc.get("tables", []):
            for row in table["rows"]:
                raw_tables.append({
                    "Domain": doc.get("domain"),
                    "Table Number": table["table_number"],
                    "Row Data": " | ".join(row)
                })

    output_file = OUTPUT_DIR / "traffic_reports.xlsx"

    with pd.ExcelWriter(
        output_file,
        engine="openpyxl"
    ) as writer:

        pd.DataFrame(overview).to_excel(
            writer, sheet_name="Overview", index=False
        )

        pd.DataFrame(history).to_excel(
            writer, sheet_name="Traffic History", index=False
        )

        pd.DataFrame(sources).to_excel(
            writer, sheet_name="Traffic Sources", index=False
        )

        pd.DataFrame(regions).to_excel(
            writer, sheet_name="Top Regions", index=False
        )

        pd.DataFrame(keywords).to_excel(
            writer, sheet_name="Top Keywords", index=False
        )

        pd.DataFrame(raw_tables).to_excel(
            writer, sheet_name="Extracted Tables", index=False
        )

        raw_text = [
            {
                "Domain": doc.get("domain"),
                "Full Report": doc.get("full_report_text", "")
            }
            for doc in documents
        ]

        pd.DataFrame(raw_text).to_excel(
            writer, sheet_name="Full Report Text", index=False
        )

    print(f"\nExcel exported: {output_file}")


async def main():
    domains = load_domains()

    print(f"Total domains: {len(domains)}")

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            headless=False
        )

        for index, domain in enumerate(domains, start=1):
            print(f"\n[{index}/{len(domains)}]")

            await scrape_domain(browser, domain)

            # Avoid sending rapid repeated requests.
            await asyncio.sleep(3)

        await browser.close()

    export_excel()


if __name__ == "__main__":
    asyncio.run(main())
