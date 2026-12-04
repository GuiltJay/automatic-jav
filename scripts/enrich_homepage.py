#!/usr/bin/env python3
"""Add matching covers and metadata to the small recent-post homepage feed."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = ROOT / "docs/catalogue.json"
OUTPUT = ROOT / "docs/homepage_metadata.json"
JAVLIBRARY_RELEASES = "https://www.javlibrary.com/en/vl_newrelease.php?mode=&page=3"
JAVDB_SEARCH = "https://javdb582.com/search?q={}"
JAVDATABASE_MOVIE = "https://www.javdatabase.com/movies/{}/"
CODE_RE = re.compile(r"^[A-Z0-9]+(?:-[A-Z0-9]+)*$", re.I)


def fetch(url: str) -> BeautifulSoup | None:
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (compatible; ArchiveCatalogue/1.0)",
        "Accept-Language": "en-US,en;q=0.8",
    })
    try:
        with urlopen(request, timeout=8) as response:
            return BeautifulSoup(response.read(), "html.parser")
    except (HTTPError, URLError, TimeoutError, OSError):
        return None


def code_key(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper())


def image_from(element) -> str:
    image = element.select_one("img")
    return image.get("data-src") or image.get("src") or "" if image else ""


def javlibrary_items(soup: BeautifulSoup) -> dict[str, dict]:
    found = {}
    for card in soup.select(".video, .videothum"):
        code_el = card.select_one(".id")
        code = code_el.get_text(" ", strip=True) if code_el else ""
        if not code or not CODE_RE.fullmatch(code):
            continue
        title_el = card.select_one(".title")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        found[code_key(code)] = {
            "title": title,
            "image": image_from(card),
            "source": "JAVLibrary",
        }
    return found


def javdb_item(soup: BeautifulSoup, code: str) -> dict:
    for card in soup.select(".movie-list .item a.box"):
        code_el = card.select_one(".video-title strong")
        if not code_el or code_key(code_el.get_text(strip=True)) != code_key(code):
            continue
        title_el = card.select_one(".video-title")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if code_el and title.startswith(code_el.get_text(strip=True)):
            title = title[len(code_el.get_text(strip=True)):].strip(" -:：")
        meta = card.select_one(".meta")
        image = image_from(card)
        if image and image.startswith("/"):
            image = urljoin("https://javdb582.com", image)
        return {
            "title": title,
            "image": image,
            "releaseDate": meta.get_text(" ", strip=True) if meta else "",
            "source": "JAVDB",
        }
    return {}


def javdatabase_item(soup: BeautifulSoup, code: str) -> dict:
    heading = soup.select_one("h1")
    image = soup.select_one('img[alt*="JAV Movie Cover"]')
    heading_text = heading.get_text(" ", strip=True) if heading else ""
    if not re.match(rf"^{re.escape(code)}(?=$|[\s:–—-])", heading_text, re.I):
        return {}
    title = re.sub(rf"^{re.escape(code)}\s*[-:–—]\s*", "", heading_text, flags=re.I)
    cast = ""
    for row in soup.select("p, li, tr"):
        label = row.find(["b", "strong"])
        if label and re.search(r"\b(actress|actors|cast)\b", label.get_text(" ", strip=True), re.I):
            names = [name.get_text(" ", strip=True) for name in row.select("a")]
            cast = ", ".join(names) or row.get_text(" ", strip=True).replace(label.get_text(" ", strip=True), "").strip(" :")
            break
    return {
        "title": title,
        "image": image.get("src", "") if image else "",
        "cast": cast,
        "source": "JAVDatabase",
    }


def enrich(items: list[dict]) -> dict[str, dict]:
    javlibrary = fetch(JAVLIBRARY_RELEASES)
    matches = javlibrary_items(javlibrary) if javlibrary else {}
    result = {}

    for item in items:
        code = str(item.get("c") or "").strip()
        if not CODE_RE.fullmatch(code):
            continue
        match = matches.get(code_key(code), {})
        if not match.get("title") or not match.get("image"):
            javdb = fetch(JAVDB_SEARCH.format(quote(code)))
            if javdb:
                details = javdb_item(javdb, code)
                for key, value in details.items():
                    if value and not match.get(key):
                        match[key] = value
            time.sleep(0.2)
        if not match.get("title") or not match.get("image"):
            database = fetch(JAVDATABASE_MOVIE.format(quote(code.lower())))
            if database:
                details = javdatabase_item(database, code)
                for key, value in details.items():
                    if value and not match.get(key):
                        match[key] = value
            time.sleep(0.2)
        if match:
            result[code_key(code)] = match
    return result


def main() -> None:
    data = json.loads(CATALOGUE.read_text(encoding="utf-8"))
    items = data if isinstance(data, list) else data.get("items", [])
    recent = []
    for source in ("jav.guru", "missav", "onejav", "javct"):
        source_items = sorted(
            (item for item in items if item.get("s") == source),
            key=lambda item: item.get("d") or "",
            reverse=True,
        )
        recent.extend(source_items[:6])
    OUTPUT.write_text(json.dumps(enrich(recent), ensure_ascii=False), encoding="utf-8")
    print(f"Generated homepage metadata for {len(recent)} recent posts")


if __name__ == "__main__":
    main()
