import asyncio
import sys
from pathlib import Path

import aiohttp
from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_utils


def test_detects_cloudflare_challenge():
    assert fetch_utils.is_cf_challenge("<title>Just a moment...</title>")
    assert fetch_utils.is_cf_challenge("<html>Enable JavaScript and cookies to continue</html>")
    assert not fetch_utils.is_cf_challenge("<html><title>Jav Guru</title></html>")


async def _serve(routes):
    app = web.Application()
    for path, handler in routes.items():
        app.router.add_get(path, handler)
        app.router.add_post(path, handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"http://127.0.0.1:{port}"


def test_aiohttp_fetch_rejects_challenge_and_accepts_html():
    async def check():
        async def ok(request):
            return web.Response(text="<html>listing</html>", content_type="text/html")

        async def challenge(request):
            return web.Response(text="<title>Just a moment...</title>", content_type="text/html")

        runner, base = await _serve({"/ok": ok, "/challenge": challenge})
        try:
            async with aiohttp.ClientSession() as session:
                assert await fetch_utils.fetch_aiohttp(session, f"{base}/ok") == "<html>listing</html>"
                assert await fetch_utils.fetch_aiohttp(session, f"{base}/challenge") is None
        finally:
            await runner.cleanup()

    asyncio.run(check())


def test_jina_fetch_returns_html_and_rejects_challenge_or_rate_limit(monkeypatch):
    async def check():
        async def handler(request):
            if "good" in request.path:
                return web.Response(text="<html>jina page</html>", content_type="text/plain")
            if "rate-limit" in request.path:
                return web.Response(status=429, text="slow down")
            return web.Response(text="<title>Just a moment...</title>", content_type="text/plain")

        runner, base = await _serve({"/{tail:.*}": handler})
        monkeypatch.setattr(fetch_utils, "JINA_READER_URL", base + "/")
        monkeypatch.setattr(fetch_utils, "JINA_MIN_INTERVAL", 0)
        fetch_utils._jina_last_call = 0.0
        try:
            assert await fetch_utils.fetch_jina("https://site.test/good") == "<html>jina page</html>"
            assert await fetch_utils.fetch_jina("https://site.test/blocked") is None
            assert await fetch_utils.fetch_jina("https://site.test/rate-limit") is None
        finally:
            await runner.cleanup()

    asyncio.run(check())


def test_falls_back_to_jina_reader(monkeypatch):
    async def blocked_aiohttp(session, url):
        return None

    async def working_jina(url):
        assert url == "https://jav.guru/page/15/"
        return "<html>page content</html>"

    monkeypatch.setattr(fetch_utils, "fetch_aiohttp", blocked_aiohttp)
    monkeypatch.setattr(fetch_utils, "fetch_jina", working_jina)

    html = asyncio.run(fetch_utils.fetch_with_retries(None, "https://jav.guru/page/15/", max_retries=1))
    assert html == "<html>page content</html>"


import pytest


@pytest.fixture(autouse=True)
def reset_crawl4ai_state(monkeypatch):
    monkeypatch.setattr(fetch_utils, "CRAWL4AI_MIN_INTERVAL", 0)
    fetch_utils._c4_used = 0
    fetch_utils._c4_key_index = 0
    fetch_utils._c4_last_call = 0.0
    fetch_utils._c4_blocked_hosts = set()
    fetch_utils._c4_disabled = False
    fetch_utils._c4_cache = {}
    yield
    fetch_utils._c4_used = 0
    fetch_utils._c4_key_index = 0
    fetch_utils._c4_last_call = 0.0
    fetch_utils._c4_blocked_hosts = set()
    fetch_utils._c4_disabled = False
    fetch_utils._c4_cache = {}


def test_crawl4ai_requires_key_and_runs_only_after_jina(monkeypatch):
    calls = []

    async def fake_jina(url):
        return None

    async def fake_crawl(url):
        calls.append(url)
        return "<html>cloud</html>"

    async def blocked_aiohttp(session, url):
        return None

    monkeypatch.setattr(fetch_utils, "fetch_aiohttp", blocked_aiohttp)
    monkeypatch.setattr(fetch_utils, "fetch_jina", fake_jina)
    monkeypatch.setattr(fetch_utils, "fetch_crawl4ai", fake_crawl)

    html = asyncio.run(fetch_utils.fetch_with_retries(None, "https://site.test/x", max_retries=1))
    assert html == "<html>cloud</html>"
    assert calls == ["https://site.test/x"]

    # Jina success means Crawl4AI is never called.
    async def working_jina(url):
        return "<html>jina</html>"

    calls.clear()
    monkeypatch.setattr(fetch_utils, "fetch_jina", working_jina)
    html = asyncio.run(fetch_utils.fetch_with_retries(None, "https://site.test/x", max_retries=1))
    assert html == "<html>jina</html>"
    assert calls == []


def test_crawl4ai_disabled_without_key(monkeypatch):
    async def check():
        async def handler(request):
            return web.json_response({"data": {"html": "<html>ok</html>"}})

        runner, base = await _serve({"/tools/scrape": handler})
        try:
            monkeypatch.setattr(fetch_utils, "CRAWL4AI_URL", base + "/tools/scrape")
            monkeypatch.delenv("CRAWL4AI_API_KEY", raising=False)
            monkeypatch.delenv("CRAWL4AI_API_KEY_2", raising=False)
            monkeypatch.delenv("CRAWL4AI_MAX_REQUESTS", raising=False)
            assert await fetch_utils.fetch_crawl4ai("https://site.test/page") is None
        finally:
            await runner.cleanup()

    asyncio.run(check())


def test_crawl4ai_success_budget_cache_and_breaker(monkeypatch, capsys):
    async def check():
        counts = {"total": 0, "by_host": {}}

        async def handler(request):
            body = await request.json()
            host = body["url"].split("/")[2]
            counts["total"] += 1
            counts["by_host"][host] = counts["by_host"].get(host, 0) + 1
            if host == "blocked.test":
                return web.json_response(
                    {"error": "upstream_error", "failure": {"reason": "target_blocked"}},
                    status=424,
                )
            if host == "rate.test":
                return web.json_response({"error": "rate_limited"}, status=429)
            if host == "cf.test":
                return web.json_response(
                    {"data": {"html": "<title>Just a moment...</title>"}},
                    status=200,
                )
            return web.json_response(
                {"data": {"html": f"<html>{body['url']}</html>"}, "usage": {"credits": 0.1}},
                status=200,
            )

        runner, base = await _serve({"/tools/scrape": handler})
        try:
            monkeypatch.setattr(fetch_utils, "CRAWL4AI_URL", base + "/tools/scrape")
            monkeypatch.setenv("CRAWL4AI_API_KEY", "test-secret-value")
            monkeypatch.setenv("CRAWL4AI_MAX_REQUESTS", "2")

            # Success + in-run cache avoids a second credit.
            first = await fetch_utils.fetch_crawl4ai("https://good.test/a")
            second = await fetch_utils.fetch_crawl4ai("https://good.test/a")
            assert first == "<html>https://good.test/a</html>"
            assert second == first
            assert counts["by_host"]["good.test"] == 1

            # Second URL consumes the 2/2 budget; third is skipped.
            assert await fetch_utils.fetch_crawl4ai("https://good.test/b") == "<html>https://good.test/b</html>"
            assert await fetch_utils.fetch_crawl4ai("https://good.test/c") is None
            assert counts["by_host"]["good.test"] == 2

            # A target-blocked host is tripped after one call.
            fetch_utils._c4_used = 0
            fetch_utils._c4_cache = {}
            assert await fetch_utils.fetch_crawl4ai("https://blocked.test/a") is None
            assert await fetch_utils.fetch_crawl4ai("https://blocked.test/b") is None
            assert counts["by_host"]["blocked.test"] == 1

            # Challenge HTML also trips the host breaker.
            assert await fetch_utils.fetch_crawl4ai("https://cf.test/a") is None
            assert await fetch_utils.fetch_crawl4ai("https://cf.test/b") is None
            assert counts["by_host"]["cf.test"] == 1

            # Auth/quota/rate-limit globally disables for this process.
            fetch_utils._c4_used = 0
            assert await fetch_utils.fetch_crawl4ai("https://rate.test/a") is None
            assert fetch_utils._c4_disabled is True
            assert await fetch_utils.fetch_crawl4ai("https://good.test/c") is None
            assert counts["by_host"].get("good.test", 0) == 2
        finally:
            await runner.cleanup()

        out = capsys.readouterr().out
        assert "test-secret-value" not in out

    asyncio.run(check())


def test_crawl4ai_rotates_to_backup_key_on_no_credit(monkeypatch):
    async def check():
        seen_auth = []

        async def handler(request):
            auth = request.headers.get("Authorization", "")
            seen_auth.append(auth)
            if auth.endswith("primary-key"):
                return web.json_response({"error": "no_credit"}, status=402)
            return web.json_response({"data": {"html": "<html>backup</html>"}}, status=200)

        runner, base = await _serve({"/tools/scrape": handler})
        try:
            monkeypatch.setattr(fetch_utils, "CRAWL4AI_URL", base + "/tools/scrape")
            monkeypatch.setenv("CRAWL4AI_API_KEY", "primary-key")
            monkeypatch.setenv("CRAWL4AI_API_KEY_2", "backup-key")
            monkeypatch.setenv("CRAWL4AI_MAX_REQUESTS", "2")

            assert await fetch_utils.fetch_crawl4ai("https://site.test/a") is None
            assert await fetch_utils.fetch_crawl4ai("https://site.test/b") == "<html>backup</html>"
            assert fetch_utils._c4_key_index == 1
            assert seen_auth[0].endswith("primary-key")
            assert seen_auth[1].endswith("backup-key")
        finally:
            await runner.cleanup()

    asyncio.run(check())
