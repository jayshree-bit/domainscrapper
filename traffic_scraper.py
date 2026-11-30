import re
import json
import time
import random
import asyncio
from datetime import datetime, timezone

from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from config import (
    WEBSITE_URL,
    HEADLESS,
    WAIT_AFTER_SEARCH,
    PAGE_TIMEOUT,
    TEMP_DIR,
    JSON_DIR,
    HTML_DIR,
    SCREENSHOT_DIR
)

from database import save_report, update_status, is_completed


# ----------------------------------------------------------------------
# Pacing settings (tune these if captchas keep appearing)
# ----------------------------------------------------------------------

PROFILE_DIR = TEMP_DIR / "browser_profile"   # keeps cookies between runs

PAGE_ZOOM = 0.8            # 0.8 = browser zoom 80%
AVERAGE_DELAY = 8          # average seconds between domains
BREAK_EVERY = 8            # take a longer break after this many domains
BREAK_MIN = 40             # break length in seconds (min)
BREAK_MAX = 90             # break length in seconds (max)
CAPTCHA_WAIT_SECONDS = 600 # how long to wait for you to solve a captcha

CHALLENGE_WORDS = (
    "captcha",
    "verify you are human",
    "verify you are a human",
    "are you a robot",
    "unusual traffic",
    "checking your browser",
    "just a moment",
    "security check",
    "access denied",
    "too many requests",
)

# Read by the web UI to show a "solve the captcha" banner.
challenge = {"waiting": False, "domain": ""}


class BlockedError(Exception):
    """The site is blocking us (captcha or block page)."""


def safe_filename(domain):
    return re.sub(r"[^a-zA-Z0-9.-]", "_", domain)


# ----------------------------------------------------------------------
# Human-like behaviour
# ----------------------------------------------------------------------

async def human_pause(low, high):
    await asyncio.sleep(random.uniform(low, high))


async def human_mouse(page):

    width, height = await page.evaluate(
        "[window.innerWidth, window.innerHeight]"
    )

    for _ in range(random.randint(2, 4)):

        await page.mouse.move(
            random.randint(50, max(60, width - 50)),
            random.randint(50, max(60, height - 50)),
            steps=random.randint(8, 25)
        )

        await human_pause(0.2, 0.7)


async def human_scroll(page):
    """Scroll down in uneven steps, like a person reading the report."""

    for _ in range(40):

        y, height, view = await page.evaluate(
            "[window.scrollY, document.body.scrollHeight, window.innerHeight]"
        )

        if y + view >= height - 5:
            break

        await page.mouse.wheel(0, random.randint(350, 800))
        await human_pause(0.5, 1.4)

        # Occasionally scroll back up a little.
        if random.random() < 0.12:
            await page.mouse.wheel(0, -random.randint(100, 250))
            await human_pause(0.4, 0.9)

    await page.evaluate("window.scrollTo(0, 0)")
    await human_pause(0.4, 0.9)


def next_delay(index, average=AVERAGE_DELAY):
    """Random wait between domains, plus a longer break every few domains."""

    delay = random.uniform(average * 0.6, average * 1.6)

    if index % BREAK_EVERY == 0:
        delay += random.uniform(BREAK_MIN, BREAK_MAX)
        print(f"Taking a short break ({int(delay)}s) to look less like a bot")

    return delay


# ----------------------------------------------------------------------
# Browser with a saved profile
# ----------------------------------------------------------------------

async def launch_context(playwright, headless):
    """
    Persistent profile: cookies (including a solved captcha) are kept for
    the next domain and the next run. Uses installed Google Chrome when
    available, otherwise Playwright's Chromium.

    Do not run main.py and app.py at the same time: the profile is locked
    by whichever starts first.
    """

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    # Zoom: this flag makes pages render like browser zoom at PAGE_ZOOM.
    args = [f"--force-device-scale-factor={PAGE_ZOOM}"]

    options = dict(
        user_data_dir=str(PROFILE_DIR),
        headless=headless,
        locale="en-US",
        args=args
    )

    if headless:
        options["viewport"] = {"width": 1440, "height": 900}
    else:
        # Open the Chrome window maximized.
        options["no_viewport"] = True
        args.append("--start-maximized")

    try:
        return await playwright.chromium.launch_persistent_context(
            channel="chrome",
            **options
        )
    except Exception:
        return await playwright.chromium.launch_persistent_context(
            **options
        )


# ----------------------------------------------------------------------
# Captcha / block detection
# ----------------------------------------------------------------------

async def is_challenge(page, response=None):

    if response is not None and response.status in (403, 429):
        return True

    try:
        title = (await page.title()).lower()

        text = (
            await page.locator("body").inner_text(timeout=5000)
        ).lower()[:1500]

        frame_visible = await page.locator(
            "iframe[src*='hcaptcha.com'], "
            "iframe[src*='challenges.cloudflare.com'], "
            "iframe[src*='recaptcha/api2/bframe']"
        ).first.is_visible()

    except Exception:
        return False

    if frame_visible:
        return True

    return any(
        word in title or word in text
        for word in CHALLENGE_WORDS
    )


async def clear_challenge(page, response, domain, headless):
    """
    If a captcha/block page is showing, wait for the person to solve it in
    the visible browser window. In headless mode there is nobody to solve
    it, so stop instead of hammering the site.
    """

    if not await is_challenge(page, response):
        return

    if headless:
        raise BlockedError(
            "The site is showing a captcha or block page. Turn on "
            "'Show the browser window' so you can solve it."
        )

    challenge.update(waiting=True, domain=domain)

    print(
        f"CAPTCHA: solve it in the browser window for {domain} "
        f"(waiting up to {CAPTCHA_WAIT_SECONDS // 60} minutes)"
    )

    deadline = time.monotonic() + CAPTCHA_WAIT_SECONDS

    try:
        while time.monotonic() < deadline:

            await asyncio.sleep(3)

            if not await is_challenge(page, None):
                print("CAPTCHA solved, continuing after a short pause")
                await human_pause(15, 30)
                return

    finally:
        challenge.update(waiting=False, domain="")

    raise BlockedError("The captcha was not solved in time.")


async def save_error_screenshot(page, domain):

    try:
        await page.screenshot(
            path=str(
                SCREENSHOT_DIR / (safe_filename(domain) + "_error.png")
            ),
            full_page=True
        )
    except Exception:
        pass


# ----------------------------------------------------------------------
# Extraction
# ----------------------------------------------------------------------

async def extract_tables(page):

    return await page.locator("table").evaluate_all("""
        tables => tables.map((table, index) => ({
            table_number: index + 1,
            headers: Array.from(table.querySelectorAll("thead th"))
                .map(el => el.innerText.trim()),
            rows: Array.from(table.querySelectorAll("tr")).map(row =>
                Array.from(row.querySelectorAll("th, td"))
                    .map(cell => cell.innerText.trim())
            )
        }))
    """)


async def extract_charts(page):

    return await page.locator("svg").evaluate_all("""
        svgs => svgs.map((svg, index) => ({
            chart_number: index + 1,
            title: svg.getAttribute("aria-label") || "",
            text: svg.innerText || "",
            labels: Array.from(
                svg.querySelectorAll("text")
            ).map(el => el.textContent.trim()).filter(Boolean),
            html: svg.outerHTML
        }))
    """)


async def extract_report(page, domain):

    await page.locator("body").wait_for(
        state="visible",
        timeout=PAGE_TIMEOUT
    )

    # Let dynamic sections render, then read the page like a person would.
    await human_pause(
        WAIT_AFTER_SEARCH * 0.7,
        WAIT_AFTER_SEARCH * 1.4
    )

    await human_mouse(page)
    await human_scroll(page)
    await human_pause(0.5, 1.2)

    body_text = await page.locator("body").inner_text()

    html = await page.content()

    tables = await extract_tables(page)

    charts = await extract_charts(page)

    headings = await page.locator(
        "h1, h2, h3, h4"
    ).all_text_contents()

    links = await page.locator("a").evaluate_all("""
        elements => elements.map(a => ({
            text: a.innerText.trim(),
            href: a.href
        })).filter(a => a.text || a.href)
    """)

    images = await page.locator("img").evaluate_all("""
        elements => elements.map(img => ({
            alt: img.alt,
            src: img.src
        }))
    """)

    report = {
        "domain": domain,
        "report_url": page.url,
        "page_title": await page.title(),
        "headings": headings,
        "full_report_text": body_text,
        "tables": tables,
        "charts": charts,
        "links": links,
        "images": images,
        "raw_html": html,
        "source": WEBSITE_URL,
        "scraped_at": datetime.now(
            timezone.utc
        ),
        "status": "completed"
    }

    # Save separate raw HTML and JSON files.
    filename = safe_filename(domain)

    json_path = JSON_DIR / f"{filename}.json"
    html_path = HTML_DIR / f"{filename}.html"
    screenshot_path = SCREENSHOT_DIR / f"{filename}.png"

    with open(json_path, "w", encoding="utf-8") as file:

        json.dump(
            report,
            file,
            indent=2,
            ensure_ascii=False,
            default=str
        )

    html_path.write_text(
        html,
        encoding="utf-8"
    )

    await page.screenshot(
        path=str(screenshot_path),
        full_page=True
    )

    # Keep file paths in MongoDB, not duplicate raw HTML.
    db_report = {
        key: value
        for key, value in report.items()
        if key != "raw_html"
    }

    db_report["json_file"] = str(json_path)
    db_report["html_file"] = str(html_path)
    db_report["screenshot_file"] = str(screenshot_path)

    save_report(db_report)

    return report


# ----------------------------------------------------------------------
# Scraping
# ----------------------------------------------------------------------

async def open_report(page, domain, headless):

    response = await page.goto(
        f"https://traffic.cv/{domain}",
        wait_until="domcontentloaded",
        timeout=PAGE_TIMEOUT
    )

    await human_pause(2, 4)

    for attempt in range(2):

        # Raises BlockedError if a captcha cannot be cleared.
        await clear_challenge(page, response, domain, headless)

        try:
            await page.wait_for_function(
                """d => document.body &&
                        document.body.innerText.toLowerCase().includes(d)""",
                arg=domain.lower(),
                timeout=30000
            )
            return

        except PlaywrightTimeoutError:

            if attempt == 1:

                body = (await page.locator("body").inner_text())[:500]

                raise Exception(
                    f"Report not shown. status="
                    f"{response.status if response else 'n/a'} "
                    f"url={page.url} title={await page.title()!r} "
                    f"body={body!r}"
                )


async def scrape_domain(context, domain, headless=HEADLESS, force=False):

    # Already scraped: skip it (no browser page, no waiting).
    if not force and is_completed(domain):

        print(f"SKIPPED: {domain} already scraped")

        return {"domain": domain, "skipped": True}

    print(f"\nScraping domain: {domain}")

    page = await context.new_page()

    try:
        await open_report(page, domain, headless)

        report = await extract_report(page, domain)

        print(f"SUCCESS: {domain}")

        return report

    except BlockedError as error:

        # Not marked as failed in MongoDB, so a later run retries it.
        print(f"BLOCKED: {domain}: {error}")

        await save_error_screenshot(page, domain)

        raise

    except Exception as error:

        print(f"FAILED: {domain}: {error}")

        update_status(domain, "failed", str(error))

        await save_error_screenshot(page, domain)

        return None

    finally:

        await page.close()


async def run_browser_scraper(domains):

    from playwright.async_api import async_playwright

    async with async_playwright() as playwright:

        context = await launch_context(playwright, HEADLESS)

        results = []

        try:

            for index, domain in enumerate(domains, start=1):

                print(f"\nDomain {index}/{len(domains)}: {domain}")

                try:
                    result = await scrape_domain(
                        context,
                        domain,
                        headless=HEADLESS
                    )

                except BlockedError as error:

                    print(
                        f"STOPPED: {error} "
                        "Wait a while, then run again."
                    )

                    break

                skipped = bool(result and result.get("skipped"))

                if result and not skipped:
                    results.append(result)

                if index < len(domains) and not skipped:
                    await asyncio.sleep(next_delay(index))

        finally:

            await context.close()

        return results