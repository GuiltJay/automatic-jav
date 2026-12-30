#!/usr/bin/env python3
"""
Build compact, high-performance catalogue JSON feed for the Browse page.
Reduces client payload from ~19MB down to ~650KB.
"""
from __future__ import annotations

import csv
import heapq
import json
import os
import re
from datetime import datetime, timezone

DOCS_DIR = "docs"
RESULTS_DIR = os.path.join("results", "processed")
OUTPUT_FILE = os.path.join(DOCS_DIR, "catalogue.json")
CODE_RE = re.compile(r"\b[a-z]{2,6}-\d{2,5}\b", re.IGNORECASE)


def extract_code(url: str) -> str:
    m = CODE_RE.findall(url or "")
    return m[0].upper() if m else ""


def record_date(row: dict, field: str) -> str:
    date = (row.get(field) or "").strip()
    if date:
        return date[:10]
    match = re.search(r"(\d{4}-\d{2}-\d{2})", row.get("source_file", ""))
    return match.group(1) if match else ""


def build_catalogue():
    os.makedirs(DOCS_DIR, exist_ok=True)
    items: list[dict] = []
    seen_urls: set[str] = set()

    # 1. Load MissAV lookup for streams
    missav_path = os.path.join(DOCS_DIR, "missav.json")
    missav_lookup: dict[str, list[dict]] = {}
    missav_data: list[dict] = []
    if os.path.isfile(missav_path):
        try:
            with open(missav_path, encoding="utf-8") as f:
                missav_data = json.load(f)
            for it in missav_data:
                c = (it.get("code") or "").strip().upper()
                if c and "entries" in it:
                    missav_lookup[c] = it["entries"][:2]
        except Exception:
            pass

    # 2. JAV.guru items (from combined.csv)
    combined_path = os.path.join(RESULTS_DIR, "combined.csv")
    if os.path.isfile(combined_path):
        with open(combined_path, newline="", encoding="utf-8") as f:
            rows = heapq.nlargest(1000, csv.DictReader(f), key=lambda row: record_date(row, "date_added"))
            for row in rows:
                url = (row.get("page_url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                code = extract_code(url)
                streams = missav_lookup.get(code, [])
                items.append({
                    "c": code,
                    "t": code or "JAV.guru Media",
                    "u": url,
                    "i": (row.get("image_url") or "").strip(),
                    "s": "jav.guru",
                    "st": streams,
                    "d": record_date(row, "date_added"),
                })

    # 3. MissAV items (direct video stream entries)
    for it in sorted(missav_data, key=lambda item: item.get("date_added") or "", reverse=True)[:800]:
        code = (it.get("code") or "").strip().upper()
        if not code:
            continue
        page_url = f"https://missav123.com/dm291/en/{code.lower()}"
        if page_url in seen_urls:
            continue
        seen_urls.add(page_url)
        items.append({
            "c": code,
            "t": f"{code} MissAV Stream",
            "u": page_url,
            "i": f"https://fourhoi.com/{code.lower()}/cover-n.jpg",
            "s": "missav",
            "st": it.get("entries", [])[:2],
            "d": (it.get("date_added") or "").strip(),
        })

    # 4. OneJAV items
    onejav_path = os.path.join(RESULTS_DIR, "onejav.csv")
    if os.path.isfile(onejav_path):
        with open(onejav_path, newline="", encoding="utf-8") as f:
            rows = heapq.nlargest(600, csv.DictReader(f), key=lambda row: row.get("date", ""))
            for row in rows:
                url = (row.get("page_url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                code = (row.get("code") or extract_code(url)).strip().upper()
                items.append({
                    "c": code,
                    "t": (row.get("title") or code).strip(),
                    "u": url,
                    "i": (row.get("image_url") or "").strip(),
                    "s": "onejav",
                    "tor": (row.get("torrent_url") or "").strip(),
                    "sz": (row.get("size") or "").strip(),
                    "act": (row.get("actresses") or "").strip(),
                    "st": missav_lookup.get(code, []),
                    "d": (row.get("date") or "").strip(),
                })

    # 5. JavCT items
    javct_path = os.path.join(RESULTS_DIR, "javct.csv")
    if os.path.isfile(javct_path):
        with open(javct_path, newline="", encoding="utf-8") as f:
            rows = sorted(csv.DictReader(f), key=lambda row: row.get("date_scraped", ""), reverse=True)
            for row in rows[:400]:
                url = (row.get("page_url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                code = (row.get("code") or extract_code(url)).strip().upper()
                items.append({
                    "c": code,
                    "t": (row.get("title") or code).strip(),
                    "u": url,
                    "i": (row.get("image_url") or "").strip(),
                    "s": "javct",
                    "v": (row.get("views") or "").strip(),
                    "st": missav_lookup.get(code, []),
                    "d": (row.get("date_scraped") or "").strip(),
                })

    # 6. JAVEnglish items
    javenglish_path = os.path.join(RESULTS_DIR, "javenglish.csv")
    if os.path.isfile(javenglish_path):
        with open(javenglish_path, newline="", encoding="utf-8") as f:
            rows = sorted(
                csv.DictReader(f),
                key=lambda row: (row.get("date") or row.get("date_scraped") or "").strip(),
                reverse=True,
            )
            for row in rows[:400]:
                url = (row.get("page_url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                code = (row.get("code") or extract_code(url)).strip().upper()
                items.append({
                    "c": code,
                    "t": (row.get("title") or code).strip(),
                    "u": url,
                    "i": (row.get("image_url") or "").strip(),
                    "s": "javenglish",
                    "act": (row.get("actresses") or "").strip(),
                    "v": (row.get("views") or "").strip(),
                    "d": (row.get("date") or row.get("date_scraped") or "").strip(),
                })

    # 7. JAVHD items
    javhd_path = os.path.join(RESULTS_DIR, "javhd.csv")
    if os.path.isfile(javhd_path):
        with open(javhd_path, newline="", encoding="utf-8") as f:
            rows = sorted(
                csv.DictReader(f),
                key=lambda row: (row.get("date") or row.get("date_scraped") or "").strip(),
                reverse=True,
            )
            for row in rows[:400]:
                url = (row.get("page_url") or "").strip()
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                code = (row.get("code") or extract_code(url)).strip().upper()
                items.append({
                    "c": code,
                    "t": (row.get("title") or code).strip(),
                    "u": url,
                    "i": (row.get("image_url") or "").strip(),
                    "s": "javhd",
                    "act": (row.get("actresses") or "").strip(),
                    "v": (row.get("views") or "").strip(),
                    "d": (row.get("date") or row.get("date_scraped") or "").strip(),
                })

    items.sort(key=lambda item: item.get("d") or "", reverse=True)

    envelope = {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "total": len(items),
        "items": items,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(envelope, f, separators=(",", ":"))

    size_kb = os.path.getsize(OUTPUT_FILE) / 1024
    print(f"✅ Generated compact catalogue: {OUTPUT_FILE} ({len(items)} items, {size_kb:.1f} KB)")


if __name__ == "__main__":
    build_catalogue()
