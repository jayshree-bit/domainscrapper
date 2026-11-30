
import asyncio

from excel_import import import_domains
from traffic_scraper import run_browser_scraper
from excel_export import export_reports
from database import get_report


def get_pending_domains(domains):

    pending = []

    for domain in domains:

        existing = get_report(domain)

        if existing and existing.get("status") == "completed":
            print(f"SKIPPED: {domain} already completed")
            continue

        pending.append(domain)

    return pending


async def main():

    print("=" * 60)
    print("TRAFFIC.CV DOMAIN SCRAPER")
    print("=" * 60)

    # STEP 1: Import Excel domains.
    domains = import_domains()

    if not domains:
        print("No valid domains found")
        return

    # STEP 2: Skip completed domains.
    pending = get_pending_domains(domains)

    print(f"\nTotal domains: {len(domains)}")
    print(f"Pending domains: {len(pending)}")

    # STEP 3: Launch Chrome and scrape domains.
    if pending:

        await run_browser_scraper(pending)

    else:

        print("All domains already completed")

    # STEP 4: Export MongoDB reports.
    export_reports()

    print("\n" + "=" * 60)
    print("SCRAPING PROCESS COMPLETED")
    print("=" * 60)


if __name__ == "__main__":

    asyncio.run(main())
