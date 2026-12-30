from __future__ import annotations

import asyncio
import json
import os
import random
import time
from typing import Optional
from urllib.parse import urlparse

import aiohttp

JINA_READER_URL = "https://r.jina.ai/"
JINA_HEADERS = {
    "X-Return-Format": "html",
    "X-Timeout": "45",
}
# Anonymous r.jina.ai allows 20 requests/minute.
JINA_MIN_INTERVAL = 3.1

_jina_lock = asyncio.Lock()
_jina_last_call = 0.0

CRAWL4AI_URL = "https://api.crawl4ai.com/tools/scrape"
CRAWL4AI_DEFAULT_MAX_REQUESTS = 2
# Free plan allows 10 requests/minute; pace fallback calls conservatively.
CRAWL4AI_MIN_INTERVAL = 6.5

_c4_lock = asyncio.Lock()
_c4_last_call = 0.0
_c4_used = 0
_c4_key_index = 0
_c4_blocked_hosts: set[str] = set()
_c4_disabled = False
_c4_cache: dict[str, Optional[str]] = {}


def is_cf_challenge(text: str) -> bool:
    low = text.lower()
    return (
        "cf-browser-verification" in low
        or "<title>just a moment..." in low
        or "enable javascript and cookies to continue" in low
    )


async def fetch_aiohttp(
    session: aiohttp.ClientSession,
    url: str,
) -> Optional[str]:
    try:
        async with session.get(url) as r:
            if r.status != 200:
                return None
            text = await r.text(errors="ignore")
            return None if is_cf_challenge(text) else text
    except asyncio.CancelledError:
        raise
    except Exception:
        return None


async def fetch_jina(url: str) -> Optional[str]:
    global _jina_last_call
    async with _jina_lock:
        wait = JINA_MIN_INTERVAL - (time.monotonic() - _jina_last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        timeout = aiohttp.ClientTimeout(total=90)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"{JINA_READER_URL}{url}",
                    headers=JINA_HEADERS,
                ) as r:
                    if r.status != 200:
                        return None
                    text = await r.text(errors="ignore")
                    return None if is_cf_challenge(text) else text
        except asyncio.CancelledError:
            raise
        except Exception:
            return None
        finally:
            _jina_last_call = time.monotonic()


async def fetch_with_retries(
    session: aiohttp.ClientSession,
    url: str,
    *,
    max_retries: int = 5,
    sem: Optional[asyncio.Semaphore] = None,
) -> Optional[str]:
    for attempt in range(max_retries):
        if sem is None:
            html = await fetch_aiohttp(session, url)
        else:
            async with sem:
                html = await fetch_aiohttp(session, url)
        if html:
            return html

        if attempt == max_retries - 1:
            break

        wait = min(8, 1.0 * (2 ** attempt)) * random.uniform(0.8, 1.2)
        print(f"  -> Retry {attempt + 1}/{max_retries} for {url} (wait {wait:.1f}s)")
        await asyncio.sleep(wait)

    print(f"🛡️  Fallback r.jina.ai: {url}")
    html = await fetch_jina(url)
    if html:
        return html
    return await fetch_crawl4ai(url)


def _crawl4ai_max_requests() -> int:
    raw = os.getenv("CRAWL4AI_MAX_REQUESTS", str(CRAWL4AI_DEFAULT_MAX_REQUESTS))
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


def _crawl4ai_keys() -> list[str]:
    keys = []
    for name in ("CRAWL4AI_API_KEY", "CRAWL4AI_API_KEY_2"):
        value = os.getenv(name, "").strip()
        if value:
            keys.extend(k.strip() for k in value.split(",") if k.strip())
    return list(dict.fromkeys(keys))


async def fetch_crawl4ai(url: str) -> Optional[str]:
    """Last-resort fallback via Crawl4AI Cloud, capped per process to protect quota."""
    global _c4_last_call, _c4_used, _c4_key_index, _c4_disabled
    keys = _crawl4ai_keys()
    if not keys or _c4_disabled or _c4_key_index >= len(keys):
        return None
    api_key = keys[_c4_key_index]
    max_requests = _crawl4ai_max_requests()
    host = urlparse(url).netloc.lower()
    if max_requests == 0 or host in _c4_blocked_hosts or url in _c4_cache:
        return _c4_cache.get(url)

    async with _c4_lock:
        if _c4_disabled or host in _c4_blocked_hosts or url in _c4_cache:
            return _c4_cache.get(url)
        if _c4_used >= max_requests:
            return None

        wait = CRAWL4AI_MIN_INTERVAL - (time.monotonic() - _c4_last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        _c4_used += 1
        print(f"🛡️  Fallback Crawl4AI Cloud ({_c4_used}/{max_requests}): {url}")

        payload = {
            "url": url,
            "format": "html",
            "engine": "auto",
            "timeout": 60,
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        timeout = aiohttp.ClientTimeout(total=120)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    CRAWL4AI_URL,
                    json=payload,
                    headers=headers,
                ) as r:
                    if r.status in {401, 402}:
                        _c4_key_index += 1
                        if _c4_key_index >= len(keys):
                            _c4_disabled = True
                            print("⚠️  Crawl4AI disabled for this run (all keys unavailable)")
                        else:
                            print(f"⚠️  Crawl4AI key unavailable (HTTP {r.status}); using backup key")
                        return None
                    if r.status in {403, 429}:
                        _c4_disabled = True
                        print(f"⚠️  Crawl4AI disabled for this run (HTTP {r.status})")
                        return None
                    if r.status != 200:
                        text = await r.text(errors="ignore")
                        try:
                            body = json.loads(text)
                            failure = body.get("failure") or {}
                            reason = failure.get("reason") or body.get("error") or f"HTTP {r.status}"
                        except Exception:
                            reason = f"HTTP {r.status}"
                        if r.status == 424 or "block" in str(reason).lower():
                            _c4_blocked_hosts.add(host)
                        print(f"⚠️  Crawl4AI fallback failed for {url}: {reason}")
                        _c4_cache[url] = None
                        return None

                    body = await r.json(content_type=None)
                    data = body.get("data") or {}
                    html = data.get("html") or ""
                    if not html:
                        failure = body.get("failure") or {}
                        reason = body.get("error") or failure.get("reason") or "empty HTML"
                        if "block" in str(reason).lower() or "challenge" in str(reason).lower():
                            _c4_blocked_hosts.add(host)
                        print(f"⚠️  Crawl4AI fallback failed for {url}: {reason}")
                        _c4_cache[url] = None
                        return None
                    if is_cf_challenge(html):
                        _c4_blocked_hosts.add(host)
                        print(f"⚠️  Crawl4AI fallback hit Cloudflare challenge for {url}")
                        _c4_cache[url] = None
                        return None
                    _c4_cache[url] = html
                    return html
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"⚠️  Crawl4AI fallback error for {url}: {type(exc).__name__}")
            _c4_cache[url] = None
            return None
        finally:
            _c4_last_call = time.monotonic()
