from __future__ import annotations

import asyncio
import csv
import os
import re
import tempfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Optional
from urllib.parse import urljoin, urldefrag, urlparse

import aiohttp
from bs4 import BeautifulSoup, Tag

try:
    from fetch_utils import fetch_with_retries
except ImportError:
    from scripts.fetch_utils import fetch_with_retries

# =========================
# CONFIGURATION
# =========================

BASE_URL = "https://javenglish.cc"
DEFAULT_MAX_PAGES = 3
MAX_RETRIES = 5
MAX_CONCURRENCY = 5
TIMEOUT = 30

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = PROJECT_ROOT / "results" / "raw_javenglish"
MASTER_CSV = PROJECT_ROOT / "results" / "processed" / "javenglish.csv"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128 Safari/537.36"
    ),
    "Accept": "text/html",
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

CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{2,6}-\d{2,5})(?![A-Za-z0-9])", re.IGNORECASE)
DATE_ISO_FULL_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
DATE_TEXT_RE = re.compile(
    r"Date\s*:\s*([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})",
    re.IGNORECASE,
)
VIEWS_RE = re.compile(
    r"(?<![A-Za-z0-9])([\d,]+(?:\.\d+)?\s*[KMB]?)\s+views?\b",
    re.IGNORECASE,
)
DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y", "%Y-%m-%d")
NON_VIDEO_PATH_PARTS = ("/video/actor/", "/video/category/", "/video/tag/", "/video/page/")
TAG_SELECTOR = 'a[href*="/category/"], a[href*="/tag/"], a[rel="tag"], .tags a, .video-tags a'
CONTENT_SELECTORS = ("article", "main", ".video-info", ".video-description", "#video-tabs")


# =========================
# DATA MODEL
# =========================

@dataclass
class JavEnglishVideo:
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
# CONFIG & URL HELPERS
# =========================

def get_max_pages(default: int = DEFAULT_MAX_PAGES) -> int:
    raw = os.getenv("JAVENGLISH_MAX_PAGES")
    if raw is None:
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return value if value > 0 else default


def build_listing_url(page: int) -> str:
    if page <= 1:
        return f"{BASE_URL}/?filter=latest"
    return f"{BASE_URL}/page/{page}/?filter=latest"


def make_absolute_url(raw_url: str, base_url: str = BASE_URL) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned or cleaned.lower().startswith("data:"):
        return ""
    absolute, _ = urldefrag(urljoin(base_url, cleaned))
    return absolute


def _is_video_detail_url(page_url: str) -> bool:
    path = urlparse(page_url).path.lower()
    if "/video/" not in path:
        return False
    return not any(part in path for part in NON_VIDEO_PATH_PARTS)


def _normalize_whitespace(text: str) -> str:
    return " ".join((text or "").split())


def _dedupe_join(values: Iterable[str]) -> str:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        cleaned = _normalize_whitespace(value)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(cleaned)
    return ", ".join(ordered)


# =========================
# EXTRACTION HELPERS
# =========================

def extract_code(*texts: str) -> str:
    """Extract a JAV code like DLDSS-536 or FNS-285 from candidate strings."""
    for text in texts:
        if not text:
            continue
        # Mask full ISO dates (e.g. 2026-12-30) so 2026-12 isn't mistaken for a code.
        sanitized = DATE_ISO_FULL_RE.sub(" ", text)
        matches = CODE_RE.findall(sanitized)
        if not matches:
            continue
        # Prefer codes containing at least one letter over purely numeric tokens.
        for match in matches:
            if any(ch.isalpha() for ch in match):
                return match.upper()
        return matches[0].upper()
    return ""


def parse_date_text(text: str) -> str:
    """Convert 'Date: December 30, 2026' (or ISO) into YYYY-MM-DD, else ''."""
    if not text:
        return ""
    match = DATE_TEXT_RE.search(text)
    if not match:
        return ""
    raw_date = _normalize_whitespace(match.group(1))
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw_date, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return ""


def parse_views_text(text: str) -> str:
    """Extract view count string from text like '1,234 views' -> '1234'."""
    if not text:
        return ""
    match = VIEWS_RE.search(text)
    if not match:
        return ""
    return re.sub(r"[,\s]+", "", match.group(1))


def _extract_image_url(container: Optional[Tag]) -> str:
    if container is None:
        return ""
    img = container.select_one("img")
    if img is None:
        return ""
    for attr in ("data-src", "src"):
        candidate = make_absolute_url(str(img.get(attr, "")))
        if candidate:
            return candidate
    return ""


def _extract_card_title(anchor: Tag, card: Tag) -> str:
    attr_title = _normalize_whitespace(str(anchor.get("title", "")))
    if attr_title:
        return attr_title

    for root in (card, anchor):
        header_el = root.select_one(".entry-header")
        if header_el is not None:
            header_text = _normalize_whitespace(header_el.get_text(" ", strip=True))
            if header_text:
                return header_text

    anchor_text = _normalize_whitespace(anchor.get_text(" ", strip=True))
    if anchor_text:
        return anchor_text

    img = anchor.select_one("img") or card.select_one("img")
    if img is not None:
        return _normalize_whitespace(str(img.get("alt", "")))
    return ""


def _content_scopes(soup: BeautifulSoup) -> list[Tag]:
    scopes: list[Tag] = []
    for selector in CONTENT_SELECTORS:
        for node in soup.select(selector):
            if isinstance(node, Tag) and node not in scopes:
                scopes.append(node)
    return scopes


def _outside_chrome(elements: list[Tag]) -> list[Tag]:
    filtered = [
        el for el in elements
        if el.find_parent(("nav", "footer", "aside")) is None
    ]
    return filtered or elements


# =========================
# PARSERS
# =========================

def parse_listing_page(html: str, date_scraped: Optional[str] = None) -> List[JavEnglishVideo]:
    """Parse listing HTML into unique JavEnglishVideo items keyed by detail URL."""
    soup = BeautifulSoup(html, "html.parser")
    today = date_scraped or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    by_url: dict[str, JavEnglishVideo] = {}

    for anchor in soup.select('a[href*="/video/"]'):
        href = str(anchor.get("href", ""))
        page_url = make_absolute_url(href)
        if not page_url or not _is_video_detail_url(page_url):
            continue

        article = anchor.find_parent("article")
        card = article if isinstance(article, Tag) else anchor

        image_url = _extract_image_url(anchor) or _extract_image_url(card)
        title = _extract_card_title(anchor, card)
        card_text = _normalize_whitespace(card.get_text(" ", strip=True))
        code = extract_code(title, page_url, card_text)

        existing = by_url.get(page_url)
        if existing is None:
            by_url[page_url] = JavEnglishVideo(
                code=code,
                title=title,
                image_url=image_url,
                page_url=page_url,
                actresses="",
                tags="",
                date="",
                views="",
                date_scraped=today,
            )
            continue

        if not existing.title and title:
            existing.title = title
        if not existing.image_url and image_url:
            existing.image_url = image_url
        if not existing.code and code:
            existing.code = code

    return list(by_url.values())


def parse_detail_page(html: str) -> dict[str, str]:
    """Parse detail page metadata fields from HTML."""
    soup = BeautifulSoup(html, "html.parser")
    scopes = _content_scopes(soup)

    title = ""
    for root in [*scopes, soup]:
        h1 = root.select_one("h1")
        if h1 is not None:
            candidate = _normalize_whitespace(h1.get_text(" ", strip=True))
            if candidate:
                title = candidate
                break

    image_url = ""
    og_image = soup.select_one('meta[property="og:image"], meta[name="og:image"]')
    if og_image is not None:
        image_url = make_absolute_url(str(og_image.get("content", "")))

    full_text = _normalize_whitespace(soup.get_text(" ", strip=True))
    date = ""
    for root in [*scopes, soup]:
        date = parse_date_text(_normalize_whitespace(root.get_text(" ", strip=True)))
        if date:
            break

    actor_links: list[Tag] = []
    for root in scopes:
        actor_links.extend(root.select('a[href*="/video/actor/"]'))
    if not actor_links:
        actor_links = _outside_chrome(soup.select('a[href*="/video/actor/"]'))
    actresses = _dedupe_join(el.get_text(" ", strip=True) for el in actor_links)

    tag_links: list[Tag] = []
    for root in scopes:
        tag_links.extend(root.select(TAG_SELECTOR))
    if not tag_links:
        tag_links = _outside_chrome(soup.select(TAG_SELECTOR))
    tags = _dedupe_join(el.get_text(" ", strip=True) for el in tag_links)

    views = ""
    for root in scopes:
        views = parse_views_text(_normalize_whitespace(root.get_text(" ", strip=True)))
        if views:
            break
    if not views:
        views = parse_views_text(full_text)

    code = extract_code(title)

    return {
        "code": code,
        "title": title,
        "image_url": image_url,
        "date": date,
        "actresses": actresses,
        "tags": tags,
        "views": views,
    }


def enrich_item(item: JavEnglishVideo, detail_html: Optional[str]) -> JavEnglishVideo:
    """Enrich a listing item with parsed detail metadata, keeping fallbacks."""
    if not detail_html:
        return item
    try:
        meta = parse_detail_page(detail_html)
    except Exception as exc:
        print(f"[detail parse error] {item.page_url}: {type(exc).__name__}")
        return item

    return JavEnglishVideo(
        code=item.code or meta["code"],
        title=meta["title"] or item.title,
        image_url=meta["image_url"] or item.image_url,
        page_url=item.page_url,
        actresses=meta["actresses"] or item.actresses,
        tags=meta["tags"] or item.tags,
        date=meta["date"] or item.date,
        views=meta["views"] or item.views,
        date_scraped=item.date_scraped,
    )


# =========================
# STORAGE & MERGE
# =========================

def _atomic_write_csv(path: Path, rows: List[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
            writer.writeheader()
            for row in rows:
                writer.writerow({field: row.get(field, "") for field in FIELDNAMES})
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def save_snapshot(
    items: List[JavEnglishVideo],
    date_scraped: Optional[str] = None,
    raw_dir: Path = RAW_DIR,
) -> Optional[Path]:
    """Save daily raw snapshot CSV, deduped by lowercased code (or URL if codeless)."""
    if not items:
        return None

    day = date_scraped or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    snapshot_path = raw_dir / f"javenglish_{day}.csv"

    seen: set[str] = set()
    rows: list[dict[str, str]] = []
    for item in items:
        code = item.code.strip()
        if not code:
            continue
        key = code.lower()
        if key in seen:
            continue
        seen.add(key)
        rows.append(asdict(item))

    if not rows:
        return None

    _atomic_write_csv(snapshot_path, rows)
    print(f"[+] Saved {len(rows)} items to {snapshot_path}")
    return snapshot_path


def merge_all_csvs(
    raw_dir: Path = RAW_DIR,
    master_csv: Path = MASTER_CSV,
) -> int:
    """Merge ALL raw_javenglish/*.csv newest-first into processed/javenglish.csv."""
    if not raw_dir.exists():
        print(f"⚠️  Raw directory not found ({raw_dir}); preserving existing {master_csv}")
        return 0

    csv_files = sorted(raw_dir.glob("*.csv"), key=lambda p: p.name, reverse=True)
    if not csv_files:
        print(f"⚠️  No raw CSV files in {raw_dir}; preserving existing {master_csv}")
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
        print(f"⚠️  Merged 0 rows from {len(csv_files)} raw CSV(s); preserving existing {master_csv}")
        return 0

    _atomic_write_csv(master_csv, rows)
    print(f"[+] Merged {len(csv_files)} file(s) -> {master_csv} ({len(rows)} unique rows)")
    return len(rows)


# =========================
# ASYNC SCRAPING
# =========================

async def fetch_with_retries_compat(
    session: aiohttp.ClientSession,
    url: str,
    sem: asyncio.Semaphore,
) -> Optional[str]:
    return await fetch_with_retries(session, url, max_retries=MAX_RETRIES, sem=sem)


async def scrape_listings(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    max_pages: int,
    date_scraped: str,
) -> tuple[List[JavEnglishVideo], int]:
    """Fetch up to max_pages listing pages and return unique items + pages fetched."""
    urls = [build_listing_url(page) for page in range(1, max_pages + 1)]

    async def _fetch_one(url: str) -> Optional[str]:
        return await fetch_with_retries_compat(session, url, sem)

    html_pages = await asyncio.gather(*[_fetch_one(url) for url in urls])

    fetched = 0
    by_url: dict[str, JavEnglishVideo] = {}
    for url, html in zip(urls, html_pages):
        if not html:
            print(f"[!] Listing fetch failed: {url}")
            continue
        fetched += 1
        page_items = parse_listing_page(html, date_scraped=date_scraped)
        print(f"[*] Listing {url} -> {len(page_items)} card(s)")
        for item in page_items:
            if item.page_url not in by_url:
                by_url[item.page_url] = item

    return list(by_url.values()), fetched


async def enrich_details(
    session: aiohttp.ClientSession,
    sem: asyncio.Semaphore,
    items: List[JavEnglishVideo],
) -> tuple[List[JavEnglishVideo], int, int]:
    """Fetch each unique detail page with bounded concurrency and enrich items."""
    succeeded = 0
    failed = 0

    async def _fetch_and_enrich(item: JavEnglishVideo) -> JavEnglishVideo:
        nonlocal succeeded, failed
        try:
            detail_html = await fetch_with_retries_compat(session, item.page_url, sem)
        except Exception as exc:
            print(f"[!] Detail fetch error for {item.page_url}: {type(exc).__name__}")
            failed += 1
            return item
        if not detail_html:
            failed += 1
            return item
        succeeded += 1
        return enrich_item(item, detail_html)

    enriched = await asyncio.gather(*[_fetch_and_enrich(item) for item in items])
    return list(enriched), succeeded, failed


async def main() -> None:
    max_pages = get_max_pages()
    date_scraped = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    concurrency = min(MAX_CONCURRENCY, 5)

    print(
        f"[*] Starting javenglish scraper: max_pages={max_pages}, "
        f"concurrency={concurrency}, date={date_scraped}"
    )

    timeout = aiohttp.ClientTimeout(total=TIMEOUT)
    connector = aiohttp.TCPConnector(
        limit=concurrency * 2,
        limit_per_host=concurrency,
        ttl_dns_cache=300,
    )
    sem = asyncio.Semaphore(concurrency)

    async with aiohttp.ClientSession(
        headers=HEADERS,
        timeout=timeout,
        connector=connector,
    ) as session:
        listing_items, pages_fetched = await scrape_listings(
            session, sem, max_pages=max_pages, date_scraped=date_scraped
        )

        if not listing_items:
            print(
                f"⚠️  Zero items scraped ({pages_fetched}/{max_pages} listing pages fetched); "
                f"preserving existing {MASTER_CSV}"
            )
            return

        enriched_items, detail_ok, detail_failed = await enrich_details(
            session, sem, listing_items
        )

    snapshot_path = save_snapshot(enriched_items, date_scraped=date_scraped, raw_dir=RAW_DIR)
    if snapshot_path is None:
        print(
            f"⚠️  Zero items with valid codes after enrichment; "
            f"preserving existing {MASTER_CSV}"
        )
        return

    merged_count = merge_all_csvs(raw_dir=RAW_DIR, master_csv=MASTER_CSV)
    print(
        f"[summary] pages_fetched={pages_fetched}/{max_pages} "
        f"listing_unique={len(listing_items)} "
        f"detail_ok={detail_ok} detail_failed={detail_failed} "
        f"merged_unique={merged_count}"
    )


if __name__ == "__main__":
    asyncio.run(main())
