
from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

load_dotenv(BASE_DIR / ".env")

INPUT_DIR = BASE_DIR / "input"
OUTPUT_DIR = BASE_DIR / "output"

TEMP_DIR = BASE_DIR / "temp"
JSON_DIR = TEMP_DIR / "json"
HTML_DIR = TEMP_DIR / "html"
SCREENSHOT_DIR = TEMP_DIR / "screenshots"

for folder in [
    INPUT_DIR,
    OUTPUT_DIR,
    JSON_DIR,
    HTML_DIR,
    SCREENSHOT_DIR
]:
    folder.mkdir(parents=True, exist_ok=True)

INPUT_FILE = INPUT_DIR / "company_domains.xlsx"

MONGO_URI = os.getenv(
    "MONGO_URI",
    "mongodb://127.0.0.1:27017/"
)

MONGO_DB = os.getenv("MONGO_DB", "TrafficCV")

MONGO_COLLECTION = os.getenv(
    "MONGO_COLLECTION",
    "domain_reports"
)

WEBSITE_URL = "https://traffic.cv/"

HEADLESS = False

WAIT_AFTER_SEARCH = 5

DELAY_BETWEEN_DOMAINS = 3

PAGE_TIMEOUT = 60000
