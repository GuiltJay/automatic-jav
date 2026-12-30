from __future__ import annotations

import asyncio
import csv
import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import aiohttp
from bs4 import BeautifulSoup

try:
    from fetch_utils import fetch_with_retries
except ImportError:
    from scripts.fetch_utils import fetch_with_retries

# =========================
# CONFIGURATION
# =========================

BASE_URL = "https://javhd.today"
START_URL = f"{BASE_URL}/jav-sub/?ajax=1"
DEFAULT_MAX_PAGES = 3
MAX_RETRIES = 5
MAX_CONCURRENCY = 2
TIMEOUT = 30

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "results/raw_javhd"
MASTER_CSV = BASE_DIR / "results/processed/javhd.csv"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128 Safari/537.36"
    ),
    "Accept": "application/json, text/javascript, */*; q=0.01",
    "X-Requested-With": "XMLHttpRequest",
    "Referer": f"{BASE_URL}/jav-sub/",
    "Connection": "keep-alive",
}

FIELDNAMES = [
    "code",
    "title",
    "image_url",
    "page_url",
    "actresses",
    "tags",
    "date",
    "views",
    "date_scraped",
]

CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{2,6}-\d{2,5})(?!\d)", re.IGNORECASE)
VIEWS_RE = re.compile(r"\d[\d,]*")
ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
DAYS_AGO_RE = re.compile(r"\b(\d+)\s*(?:day|days|d)\s+ago\b")
WEEKS_AGO_RE = re.compile(r"\b(\d+)\s*(?:week|weeks|w)\s+ago\b")
SUBDAY_AGO_RE = re.compile(
    r"\b\d+\s*(?:hour|hours|hr|hrs|h|minute|minutes|min|mins|second|seconds|sec|secs|s)\s+ago\b"
)
PAGE_NUM_RE = re.compile(r"/jav-sub/recent/(\d+)/?")


# =========================
# DATA MODEL
# =========================

@dataclass
class JavhdVideo:
    code: str
    title: str
    image_url: str
    page_url: str
    actresses: str
    tags: str
    date: str
    views: str
    date_scraped: str


# =========================
# CONFIG HELPERS
# =========================

def get_max_pages(default: int = DEFAULT_MAX_PAGES) -> int:
    """Read JAVHD_MAX_PAGES env var, falling back to default if invalid/nonpositive."""
    raw = os.getenv("JAVHD_MAX_PAGES", "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


# =========================
# PARSERS
# =========================

def extract_code(*candidates: str) -> str:
    """Extract and normalize a video code (e.g. ADN-814) from candidate strings."""
    for text in candidates:
        if not text:
            continue
        match = CODE_RE.search(text)
        if match:
            return match.group(1).upper()
    return ""


def parse_views(text: str) -> str:
    """Extract first integer/comma-formatted view count from badge text."""
    if not text:
        return ""
    match = VIEWS_RE.search(text)
    return match.group(0) if match else ""


def parse_relative_date(text: str, date_scraped: str) -> str:
    """Convert relative date badge text into ISO YYYY-MM-DD, falling back to date_scraped."""
    try:
        base_date = date.fromisoformat(date_scraped)
    except ValueError:
        base_date = datetime.now(timezone.utc).date()
        date_scraped = base_date.isoformat()

    raw = " ".join((text or "").split()).lower()
    if not raw:
        return date_scraped

    iso_match = ISO_DATE_RE.search(raw)
    if iso_match:
        try:
            return date.fromisoformat(iso_match.group(1)).isoformat()
        except ValueError:
            pass

    if "today" in raw or "just now" in raw or SUBDAY_AGO_RE.search(raw):
        return base_date.isoformat()
    if "yesterday" in raw:
        return (base_date - timedelta(days=1)).isoformat()

    days_match = DAYS_AGO_RE.search(raw)
    if days_match:
        return (base_date - timedelta(days=int(days_match.group(1)))).isoformat()

    weeks_match = WEEKS_AGO_RE.search(raw)
    if weeks_match:
        return (base_date - timedelta(weeks=int(weeks_match.group(1)))).isoformat()

    return date_scraped


def ensure_ajax_url(href: str) -> str:
    """Resolve href against BASE_URL and ensure query includes ajax=1."""
    abs_url = urljoin(BASE_URL, href.strip())
    parts = urlsplit(abs_url)
    query_pairs = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "ajax"]
    query_pairs.append(("ajax", "1"))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query_pairs), ""))


def _clean_pagination_href(tag) -> Optional[str]:
    href = str(tag.get("href") or "").strip()
    if not href or href == "#" or href.lower().startswith("javascript:"):
        return None
    return ensure_ajax_url(href)


def _has_class_token(tag, token: str) -> bool:
    if not tag:
        return False
    classes = tag.get("class") or []
    if isinstance(classes, str):
        classes = classes.split()
    return any(token in c.lower() for c in classes)


def extract_next_page_url(
    pagination_html: str,
    current_url: str = START_URL,
    current_page: int = 1,
) -> Optional[str]:
    """Extract the next listing page AJAX URL from the pagination HTML fragment."""
    if not pagination_html:
        return None

    soup = BeautifulSoup(pagination_html, "html.parser")
    anchors = soup.find_all("a", href=True)
    if not anchors:
        return None

    def _valid(candidate: Optional[str]) -> Optional[str]:
        if candidate and candidate != current_url:
            return candidate
        return None

    # 1. Explicit rel="next"
    for a in anchors:
        rel = a.get("rel") or []
        rel_values = [r.lower() for r in (rel if isinstance(rel, list) else [str(rel)])]
        if "next" in rel_values:
            url = _valid(_clean_pagination_href(a))
            if url:
                return url

    # 2. Class containing "next" (without "prev"/"disabled") on anchor or parent <li>
    for a in anchors:
        parent = a.parent if a.parent and a.parent.name == "li" else None
        is_next_cls = (
            (_has_class_token(a, "next") and not _has_class_token(a, "prev"))
            or (_has_class_token(parent, "next") and not _has_class_token(parent, "prev"))
        )
        if is_next_cls and not _has_class_token(a, "disabled") and not _has_class_token(parent, "disabled"):
            url = _valid(_clean_pagination_href(a))
            if url:
                return url

    # 3. Anchor text indicating next page
    for a in anchors:
        text = " ".join(a.get_text(" ", strip=True).split()).lower()
        if text in {"next", "next page", "»", "›", ">"} or text.startswith("next "):
            url = _valid(_clean_pagination_href(a))
            if url:
                return url

    # 4. Numbered link matching current_page + 1
    target_page = current_page + 1
    for a in anchors:
        href = str(a.get("href") or "")
        match = PAGE_NUM_RE.search(href)
        if match and int(match.group(1)) == target_page:
            url = _valid(_clean_pagination_href(a))
            if url:
                return url

    return None


def parse_listing_html(html: str, date_scraped: Optional[str] = None) -> List[JavhdVideo]:
    """Parse video cards from JavHD listing HTML."""
    if not html:
        return []

    today = date_scraped or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    soup = BeautifulSoup(html, "html.parser")
    items: List[JavhdVideo] = []

    for card in soup.select('ul.videos li[id^="video-"]'):
        try:
            thumb_a = card.select_one("a.thumbnail[href]") or card.select_one("a[href]")
            href = str(thumb_a.get("href") or "").strip() if thumb_a else ""
            page_url = urljoin(BASE_URL, href) if href else ""

            title = ""
            if thumb_a and thumb_a.get("title"):
                title = str(thumb_a.get("title"))
            else:
                titled_a = card.select_one("a[title]")
                if titled_a and titled_a.get("title"):
                    title = str(titled_a.get("title"))
                else:
                    title_el = card.select_one(".video-title")
                    if title_el:
                        title = title_el.get_text(" ", strip=True)
            title = " ".join(title.split())

            img_el = (thumb_a.select_one("img") if thumb_a else None) or card.select_one("img")
            raw_img = ""
            if img_el:
                raw_img = str(img_el.get("src") or img_el.get("data-src") or "").strip()
            image_url = urljoin(BASE_URL, raw_img) if raw_img else ""

            ov1_el = card.select_one(".video-overlay1")
            ov1_text = ov1_el.get_text(" ", strip=True) if ov1_el else ""
            code = extract_code(ov1_text, title, page_url)
            if not code:
                continue

            views_el = card.select_one(".badgetime .left")
            views = parse_views(views_el.get_text(" ", strip=True) if views_el else "")

            ov2_el = card.select_one(".video-overlay2")
            ov2_text = ov2_el.get_text(" ", strip=True) if ov2_el else ""
            date_str = parse_relative_date(ov2_text, today)

            items.append(
                JavhdVideo(
                    code=code,
                    title=title,
                    image_url=image_url,
                    page_url=page_url,
                    actresses="",
                    tags="",
                    date=date_str,
                    views=views,
                    date_scraped=today,
                )
            )
        except Exception as exc:
            print(f"[parse error] {type(exc).__name__}: {exc}")
            continue

    return items


def parse_ajax_response(
    raw: str,
    current_url: str = START_URL,
    current_page: int = 1,
    date_scraped: Optional[str] = None,
) -> tuple[List[JavhdVideo], Optional[str], Optional[int]]:
    """Parse AJAX JSON response into (items, next_page_url, total)."""
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        print(f"[!] Failed to decode JSON response from {current_url}")
        return [], None, None

    if not isinstance(payload, dict):
        print(f"[!] Unexpected JSON payload type from {current_url}")
        return [], None, None

    html = payload.get("html")
    pagination = payload.get("pagination")
    total_raw = payload.get("total")
    try:
        total = int(total_raw) if total_raw is not None else None
    except (TypeError, ValueError):
        total = None

    items = parse_listing_html(html if isinstance(html, str) else "", date_scraped=date_scraped)
    next_url = extract_next_page_url(
        pagination if isinstance(pagination, str) else "",
        current_url=current_url,
        current_page=current_page,
    )
    return items, next_url, total


# =========================
# STORAGE & MERGE
# =========================

def save_snapshot(
    items: List[JavhdVideo],
    date_scraped: str,
    raw_dir: Optional[Path] = None,
) -> Optional[Path]:
    """Save a daily raw CSV snapshot deduped by lowercased code."""
    if not items:
        print("[!] No items to save for snapshot.")
        return None

    out_dir = raw_dir or RAW_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"javhd_{date_scraped}.csv"

    seen: set[str] = set()
    unique: List[JavhdVideo] = []
    for item in items:
        key = item.code.strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        unique.append(item)

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(asdict(it) for it in unique)

    print(f"[+] Saved {len(unique)} items to {csv_path}")
    return csv_path


def merge_all_csvs(
    raw_dir: Optional[Path] = None,
    master_csv: Optional[Path] = None,
) -> int:
    """Merge all raw snapshot CSVs newest-first into processed javhd.csv (newest wins)."""
    in_dir = raw_dir or RAW_DIR
    out_csv = master_csv or MASTER_CSV

    if not in_dir.exists():
        print(f"[!] Raw directory does not exist, preserving existing CSV: {in_dir}")
        return 0

    csv_files = sorted(in_dir.glob("*.csv"), key=lambda p: p.name, reverse=True)
    if not csv_files:
        print(f"[!] No raw CSV snapshots found in {in_dir}; preserving existing CSV.")
        return 0

    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for csv_file in csv_files:
        with csv_file.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                code = (row.get("code") or "").strip().lower()
                if not code or code in seen:
                    continue
                seen.add(code)
                rows.append({field: (row.get(field) or "") for field in FIELDNAMES})

    if not rows:
        print(f"[!] Merge yielded 0 rows from {len(csv_files)} snapshots; preserving existing CSV.")
        return 0

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)

    print(f"[+] Master CSV: {out_csv} ({len(rows)} unique rows from {len(csv_files)} snapshots)")
    return len(rows)


# =========================
# ASYNC SCRAPING
# =========================

async def scrape_latest(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    *,
    max_pages: Optional[int] = None,
    date_scraped: Optional[str] = None,
) -> tuple[List[JavhdVideo], int]:
    """Fetch up to max_pages of latest JavHD listings sequentially via AJAX JSON."""
    limit = max_pages if (max_pages is not None and max_pages > 0) else get_max_pages()
    today = date_scraped or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    url: Optional[str] = START_URL
    visited: set[str] = set()
    seen_codes: set[str] = set()
    collected: List[JavhdVideo] = []

    for page_num in range(1, limit + 1):
        if not url or url in visited:
            break
        visited.add(url)
        print(f"[*] Fetching page {page_num}/{limit}: {url}")

        raw = await fetch_with_retries(session, url, max_retries=MAX_RETRIES, sem=sem)
        if not raw:
            print(f"[!] Failed to fetch page {page_num}: {url}")
            break

        items, next_url, total = parse_ajax_response(
            raw,
            current_url=url,
            current_page=page_num,
            date_scraped=today,
        )
        added = 0
        for item in items:
            key = item.code.strip().lower()
            if not key or key in seen_codes:
                continue
            seen_codes.add(key)
            collected.append(item)
            added += 1

        total_info = f", reported total={total}" if total is not None else ""
        print(f"[+] Page {page_num}: parsed={len(items)}, new={added}, cumulative={len(collected)}{total_info}")

        if not items:
            break
        url = next_url

    return collected, len(visited)


# =========================
# MAIN
# =========================

async def main() -> None:
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    max_pages = get_max_pages()
    timeout = aiohttp.ClientTimeout(total=TIMEOUT)
    connector = aiohttp.TCPConnector(
        limit=10,
        limit_per_host=MAX_CONCURRENCY,
        ttl_dns_cache=300,
    )
    sem = asyncio.Semaphore(MAX_CONCURRENCY)

    print(f"--- Scraping JavHD (max_pages={max_pages}, date={today}) ---")
    async with aiohttp.ClientSession(
        headers=HEADERS,
        timeout=timeout,
        connector=connector,
    ) as session:
        items, pages_fetched = await scrape_latest(
            session,
            sem,
            max_pages=max_pages,
            date_scraped=today,
        )

    if not items:
        print(
            f"[!] Warning: JavHD scrape yielded 0 items across {pages_fetched} page(s); "
            f"preserving existing processed CSV ({MASTER_CSV})."
        )
        return

    save_snapshot(items, today)
    merged_count = merge_all_csvs()
    print(
        f"[=] JavHD summary: pages_fetched={pages_fetched}, "
        f"scraped_unique={len(items)}, master_unique={merged_count}"
    )


if __name__ == "__main__":
    asyncio.run(main())
