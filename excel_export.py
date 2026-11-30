import re
import pandas as pd

from config import OUTPUT_DIR
from database import get_all_reports, get_history


def extract_metric(text, label):

    pattern = (
        rf"{re.escape(label)}\s*:?\s*"
        r"([^\n]+)"
    )

    match = re.search(
        pattern,
        text,
        re.IGNORECASE
    )

    return match.group(1).strip() if match else ""


def parse_overview(doc):

    text = doc.get("full_report_text", "")

    return {
        "Domain": doc.get("domain"),
        "Report URL": doc.get("report_url"),
        "Report Month": extract_metric(
            text, "Traffic report"
        ),
        "Global Rank": extract_metric(
            text, "Global rank"
        ),
        "Country Rank": extract_metric(
            text, "Country rank"
        ),
        "Total Visits": extract_metric(
            text, "Total Visits"
        ),
        "Avg Duration": extract_metric(
            text, "Avg. Duration"
        ),
        "Pages Per Visit": extract_metric(
            text, "Pages per Visit"
        ),
        "Bounce Rate": extract_metric(
            text, "Bounce Rate"
        ),
        "Created": extract_metric(
            text, "Created"
        ),
        "Expires": extract_metric(
            text, "Expires"
        ),
        "Updated": extract_metric(
            text, "Updated"
        ),
        "Domain Age": extract_metric(
            text, "Domain Age"
        ),
        "Status": doc.get("status"),
        "Scraped At": doc.get("scraped_at")
    }


def export_reports():

    reports = get_all_reports()

    if not reports:
        print("No data found in MongoDB")
        return

    overview = []
    traffic_sources = []
    regions = []
    keywords = []
    history = []
    whois = []
    tables_data = []
    charts_data = []
    full_text = []

    for doc in reports:

        domain = doc.get("domain", "")

        overview.append(
            parse_overview(doc)
        )

        full_text.append({
            "Domain": domain,
            "Full Report": doc.get(
                "full_report_text", ""
            )
        })

        # Export all HTML tables.
        for table in doc.get("tables", []):

            for row in table.get("rows", []):

                tables_data.append({
                    "Domain": domain,
                    "Table Number": table.get(
                        "table_number"
                    ),
                    "Row Data": " | ".join(row)
                })

        # Preserve chart labels and SVG source.
        for chart in doc.get("charts", []):

            charts_data.append({
                "Domain": domain,
                "Chart Number": chart.get(
                    "chart_number"
                ),
                "Chart Title": chart.get("title"),
                "Chart Labels": ", ".join(
                    chart.get("labels", [])
                ),
                "Chart HTML": chart.get("html")
            })

        # Extract traffic source percentages.
        source_names = [
            "Direct",
            "Referrals",
            "Search",
            "Mail",
            "Social",
            "Display Ads",
            "Other"
        ]

        text = doc.get("full_report_text", "")

        for source in source_names:

            match = re.search(
                rf"{re.escape(source)}\s+([\d.]+%)",
                text,
                re.IGNORECASE
            )

            if match:
                traffic_sources.append({
                    "Domain": domain,
                    "Source": source,
                    "Traffic Percentage": match.group(1)
                })

        # Preserve raw report sections for accurate
        # subsequent parsing of geography and keywords.
        regions.append({
            "Domain": domain,
            "Report Section": "Top Regions",
            "Raw Data": text
        })

        keywords.append({
            "Domain": domain,
            "Report Section": "Top Keywords",
            "Raw Data": text
        })

        whois.append({
            "Domain": domain,
            "WHOIS Information": text
        })

    output_file = OUTPUT_DIR / "Traffic_CV_Reports.xlsx"

    sheets = {
        "Overview": overview,
        "Traffic Sources": traffic_sources,
        "Top Regions": regions,
        "Top Keywords": keywords,
        "Traffic History": history,
        "WHOIS": whois,
        "Extracted Tables": tables_data,
        "Charts": charts_data,
        "Full Report": full_text
    }

    with pd.ExcelWriter(
        output_file,
        engine="openpyxl"
    ) as writer:

        for sheet_name, rows in sheets.items():

            pd.DataFrame(rows).to_excel(
                writer,
                sheet_name=sheet_name,
                index=False
            )

        # Format every worksheet.
        for worksheet in writer.book.worksheets:

            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = (
                worksheet.dimensions
            )

            for column in worksheet.columns:

                max_length = max(
                    len(str(cell.value or ""))
                    for cell in column
                )

                worksheet.column_dimensions[
                    column[0].column_letter
                ].width = min(max_length + 3, 55)

    print(f"\nExcel created: {output_file}")

    return output_file


# ----------------------------------------------------------------------
# History export: every stored snapshot, old and new
# ----------------------------------------------------------------------

TRAFFIC_SOURCE_NAMES = [
    "Direct",
    "Referrals",
    "Search",
    "Mail",
    "Social",
    "Display Ads",
    "Other"
]


def export_history(domain=None):
    """
    Excel file with every stored snapshot, newest first.
    `domain` filters by a "contains" search; None exports everything.
    """

    docs = get_history(domain, limit=0)

    if not docs:
        return None

    overview = []
    sources = []
    full_text = []

    for doc in docs:

        name = doc.get("domain", "")
        scraped = str(doc.get("scraped_at") or "")[:19].replace("T", " ")
        text = doc.get("full_report_text", "")

        row = parse_overview(doc)
        row["Scraped At"] = scraped
        overview.append(row)

        for source in TRAFFIC_SOURCE_NAMES:

            match = re.search(
                rf"{re.escape(source)}\s+([\d.]+%)",
                text,
                re.IGNORECASE
            )

            if match:
                sources.append({
                    "Domain": name,
                    "Scraped At": scraped,
                    "Source": source,
                    "Traffic Percentage": match.group(1)
                })

        # Excel cells are limited to 32,767 characters.
        full_text.append({
            "Domain": name,
            "Scraped At": scraped,
            "Full Report": text[:32000]
        })

    safe = re.sub(r"[^a-zA-Z0-9.-]", "_", domain) if domain else ""

    output_file = OUTPUT_DIR / (
        f"Traffic_CV_History_{safe}.xlsx" if safe else "Traffic_CV_History.xlsx"
    )

    sheets = {
        "History": overview,
        "Traffic Sources": sources,
        "Full Report": full_text
    }

    with pd.ExcelWriter(output_file, engine="openpyxl") as writer:

        for sheet_name, rows in sheets.items():

            pd.DataFrame(rows).to_excel(
                writer,
                sheet_name=sheet_name,
                index=False
            )

        for worksheet in writer.book.worksheets:

            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions

            for column in worksheet.columns:

                max_length = max(
                    len(str(cell.value or ""))
                    for cell in column
                )

                worksheet.column_dimensions[
                    column[0].column_letter
                ].width = min(max_length + 3, 55)

    return output_file