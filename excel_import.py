
import re
import pandas as pd
from config import INPUT_FILE


def clean_domain(value):

    if pd.isna(value):
        return None

    domain = str(value).strip().lower()

    domain = re.sub(
        r"^https?://",
        "",
        domain
    )

    domain = domain.split("/")[0]
    domain = domain.split("?")[0]
    domain = domain.removeprefix("www.")

    if not re.fullmatch(
        r"(?=.{1,253}$)[a-z0-9-]+(?:\.[a-z0-9-]+)+",
        domain
    ):
        return None

    return domain


def import_domains():

    if not INPUT_FILE.exists():
        raise FileNotFoundError(
            f"Input Excel not found: {INPUT_FILE}"
        )

    df = pd.read_excel(INPUT_FILE)

    domain_column = next(
        (
            col for col in df.columns
            if str(col).strip().lower()
            in ["domain", "website", "company domain"]
        ),
        None
    )

    if domain_column is None:
        raise ValueError(
            "Please add a Domain column to Excel"
        )

    domains = []

    for value in df[domain_column]:

        domain = clean_domain(value)

        if domain and domain not in domains:
            domains.append(domain)

    print(f"Imported domains: {len(domains)}")

    return domains
