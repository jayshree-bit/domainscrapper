import re
from datetime import datetime, timezone

from bson import ObjectId
from pymongo import MongoClient

from config import (
    MONGO_URI,
    MONGO_DB,
    MONGO_COLLECTION
)

client = MongoClient(MONGO_URI)

db = client[MONGO_DB]

reports = db[MONGO_COLLECTION]

history = db["scraping_history"]

reports.create_index(
    "domain",
    unique=True
)

history.create_index([
    ("domain", 1),
    ("scraped_at", -1)
])


def get_report(domain):

    return reports.find_one({
        "domain": domain
    })


def save_report(data):

    domain = data["domain"]

    reports.update_one(
        {"domain": domain},
        {
            "$set": data,
            "$setOnInsert": {
                "created_at": datetime.now(timezone.utc)
            }
        },
        upsert=True
    )

    history.insert_one(data.copy())


def update_status(domain, status, error=None):

    reports.update_one(
        {"domain": domain},
        {
            "$set": {
                "domain": domain,
                "status": status,
                "error": error,
                "updated_at": datetime.now(timezone.utc)
            }
        },
        upsert=True
    )


def get_domain_statuses(domains):
    """{domain: status} for the given domains, in one light query."""

    cursor = reports.find(
        {"domain": {"$in": list(domains)}},
        {"domain": 1, "status": 1}
    )

    return {doc["domain"]: doc.get("status") for doc in cursor}


def is_completed(domain):
    """True when this domain has already been scraped successfully."""

    return reports.count_documents(
        {"domain": domain, "status": "completed"},
        limit=1
    ) > 0


def get_all_reports():

    return list(
        reports.find({}, {"_id": 0})
    )


# Large fields the history list and Excel export do not need.
HISTORY_LIGHT = {
    "tables": 0,
    "charts": 0,
    "links": 0,
    "images": 0,
    "headings": 0
}


def get_history(domain=None, limit=500):
    """
    Every stored snapshot, newest first. `domain` is a case-insensitive
    "contains" search. limit=0 returns everything.
    """

    query = {}

    if domain:
        query["domain"] = {
            "$regex": re.escape(domain),
            "$options": "i"
        }

    cursor = history.find(
        query,
        HISTORY_LIGHT
    ).sort("scraped_at", -1)

    if limit:
        cursor = cursor.limit(limit)

    return list(cursor)


def get_history_item(item_id):
    """One full snapshot (including tables and charts) by its id."""

    try:
        return history.find_one({"_id": ObjectId(item_id)})
    except Exception:
        return None