import asyncio
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import javhd


EXPECTED_SCHEMA = [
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


def test_csv_schema_exact():
    assert javhd.FIELDNAMES == EXPECTED_SCHEMA


def test_get_max_pages_env(monkeypatch):
    monkeypatch.delenv("JAVHD_MAX_PAGES", raising=False)
    assert javhd.get_max_pages() == 3

    monkeypatch.setenv("JAVHD_MAX_PAGES", "5")
    assert javhd.get_max_pages() == 5

    for invalid in ("0", "-2", "abc", ""):
        monkeypatch.setenv("JAVHD_MAX_PAGES", invalid)
        assert javhd.get_max_pages() == 3


def test_parse_ajax_response_cards():
    html = """
    <ul class="videos">
      <li id="video-101">
        <a class="thumbnail" href="/adn-814-engsub-demo/" title="ADN-814  Demo   Title">
          <img src="/uploads/adn-814.jpg" alt="ADN-814" />
          <div class="video-overlay1">ADN-814-engsub</div>
          <div class="video-overlay2">today</div>
        </a>
        <div class="badgetime"><span class="left"><i class="fa fa-eye"></i> 12,345</span></div>
      </li>
      <li id="video-102">
        <a class="thumbnail" href="https://javhd.today/watch/ssis-002/">
          <img src="https://cdn.javhd.today/ssis-002.webp" />
          <div class="video-overlay1">HD SUB</div>
          <div class="video-overlay2">yesterday</div>
        </a>
        <div class="video-title">Fallback Title ssis-002 Full</div>
        <div class="badgetime"><span class="left"><i class="fa fa-eye"></i> 980 views</span></div>
      </li>
      <li id="video-103">
        <a class="thumbnail" href="/movie/stars-1234-engsub/" title="No Code In Title Or Overlay">
          <img src="//cdn.javhd.today/stars-1234.jpg" />
          <div class="video-overlay1">RAW</div>
          <div class="video-overlay2">3 days ago</div>
        </a>
        <div class="badgetime"><span class="left"><i class="fa fa-eye"></i> 42</span></div>
      </li>
      <li id="video-104">
        <a class="thumbnail" href="/no-code-here/" title="Missing Code Entry">
          <img src="/uploads/missing.jpg" />
          <div class="video-overlay1">HD</div>
          <div class="video-overlay2">unknown badge</div>
        </a>
      </li>
    </ul>
    """
    payload = json.dumps(
        {
            "html": html,
            "pagination": '<a href="/jav-sub/recent/2/" rel="next">Next</a>',
            "total": 120,
        }
    )

    items, next_url, total = javhd.parse_ajax_response(
        payload,
        current_url=javhd.START_URL,
        current_page=1,
        date_scraped="2026-12-30",
    )

    assert total == 120
    assert next_url == "https://javhd.today/jav-sub/recent/2/?ajax=1"
    assert len(items) == 3

    first, second, third = items
    assert first.code == "ADN-814"
    assert first.title == "ADN-814 Demo Title"
    assert first.image_url == "https://javhd.today/uploads/adn-814.jpg"
    assert first.page_url == "https://javhd.today/adn-814-engsub-demo/"
    assert first.views == "12,345"
    assert first.date == "2026-12-30"
    assert first.actresses == ""
    assert first.tags == ""
    assert first.date_scraped == "2026-12-30"

    assert second.code == "SSIS-002"
    assert second.title == "Fallback Title ssis-002 Full"
    assert second.image_url == "https://cdn.javhd.today/ssis-002.webp"
    assert second.page_url == "https://javhd.today/watch/ssis-002/"
    assert second.views == "980"
    assert second.date == "2026-12-29"

    assert third.code == "STARS-1234"
    assert third.image_url == "https://cdn.javhd.today/stars-1234.jpg"
    assert third.date == "2026-12-27"
    assert third.views == "42"


def test_parse_relative_date_fallbacks():
    assert javhd.parse_relative_date("Today", "2026-12-30") == "2026-12-30"
    assert javhd.parse_relative_date("Yesterday", "2026-12-30") == "2026-12-29"
    assert javhd.parse_relative_date("1 day ago", "2026-12-30") == "2026-12-29"
    assert javhd.parse_relative_date("5 days ago", "2026-12-30") == "2026-12-25"
    assert javhd.parse_relative_date("2 weeks ago", "2026-12-30") == "2026-12-16"
    assert javhd.parse_relative_date("3 hours ago", "2026-12-30") == "2026-12-30"
    assert javhd.parse_relative_date("not a date", "2026-12-30") == "2026-12-30"
    assert javhd.parse_relative_date("", "2026-12-30") == "2026-12-30"


def test_extract_next_page_url_variants():
    assert (
        javhd.extract_next_page_url(
            '<ul class="pagination"><li class="next"><a href="/jav-sub/recent/2/">»</a></li></ul>',
            current_url=javhd.START_URL,
            current_page=1,
        )
        == "https://javhd.today/jav-sub/recent/2/?ajax=1"
    )
    assert (
        javhd.extract_next_page_url(
            '<a class="prevnext" href="/jav-sub/recent/1/">Prev</a>'
            '<a class="prevnext" href="/jav-sub/recent/3/">Next</a>',
            current_url="https://javhd.today/jav-sub/recent/2/?ajax=1",
            current_page=2,
        )
        == "https://javhd.today/jav-sub/recent/3/?ajax=1"
    )
    assert (
        javhd.extract_next_page_url(
            '<a href="/jav-sub/recent/1/">1</a><a href="/jav-sub/recent/2/?ajax=1">2</a>',
            current_url=javhd.START_URL,
            current_page=1,
        )
        == "https://javhd.today/jav-sub/recent/2/?ajax=1"
    )
    assert (
        javhd.extract_next_page_url(
            '<a href="javascript:void(0)" class="next">Next</a>',
            current_url=javhd.START_URL,
            current_page=1,
        )
        is None
    )
    assert javhd.extract_next_page_url("", current_url=javhd.START_URL, current_page=1) is None


def test_parse_ajax_invalid_json():
    items, next_url, total = javhd.parse_ajax_response("not json")
    assert items == []
    assert next_url is None
    assert total is None


def test_scrape_latest_sequential_respects_max_pages(monkeypatch):
    pages = {
        "https://javhd.today/jav-sub/?ajax=1": json.dumps(
            {
                "html": """
                <ul class="videos">
                  <li id="video-1">
                    <a class="thumbnail" href="/adn-814/" title="Page 1 Item">
                      <img src="/1.jpg" /><div class="video-overlay1">ADN-814-engsub</div>
                      <div class="video-overlay2">today</div>
                    </a>
                    <div class="badgetime"><span class="left">100</span></div>
                  </li>
                </ul>
                """,
                "pagination": '<a href="/jav-sub/recent/2/" rel="next">Next</a>',
                "total": 2,
            }
        ),
        "https://javhd.today/jav-sub/recent/2/?ajax=1": json.dumps(
            {
                "html": """
                <ul class="videos">
                  <li id="video-2">
                    <a class="thumbnail" href="/ssis-002/" title="Page 2 Item">
                      <img src="/2.jpg" /><div class="video-overlay1">SSIS-002-engsub</div>
                      <div class="video-overlay2">yesterday</div>
                    </a>
                    <div class="badgetime"><span class="left">200</span></div>
                  </li>
                </ul>
                """,
                "pagination": '<a href="/jav-sub/recent/3/" rel="next">Next</a>',
                "total": 2,
            }
        ),
        "https://javhd.today/jav-sub/recent/3/?ajax=1": json.dumps(
            {
                "html": """
                <ul class="videos">
                  <li id="video-3">
                    <a class="thumbnail" href="/mide-003/" title="Page 3 Item">
                      <img src="/3.jpg" /><div class="video-overlay1">MIDE-003-engsub</div>
                      <div class="video-overlay2">2 days ago</div>
                    </a>
                    <div class="badgetime"><span class="left">300</span></div>
                  </li>
                </ul>
                """,
                "pagination": "",
                "total": 2,
            }
        ),
    }
    requested = []

    async def fake_fetch(session, url, *, max_retries=5, sem=None):
        requested.append(url)
        return pages.get(url)

    monkeypatch.setattr(javhd, "fetch_with_retries", fake_fetch)

    items, fetched = asyncio.run(
        javhd.scrape_latest(None, asyncio.Semaphore(2), max_pages=2, date_scraped="2026-12-30")
    )

    assert fetched == 2
    assert requested == [
        "https://javhd.today/jav-sub/?ajax=1",
        "https://javhd.today/jav-sub/recent/2/?ajax=1",
    ]
    assert [it.code for it in items] == ["ADN-814", "SSIS-002"]


def test_merge_all_csvs_newest_wins_and_preserves_on_empty(tmp_path):
    raw_dir = tmp_path / "raw_javhd"
    master_csv = tmp_path / "processed" / "javhd.csv"

    older = [
        javhd.JavhdVideo(
            code="ADN-814",
            title="Old Title",
            image_url="https://javhd.today/old.jpg",
            page_url="https://javhd.today/old/",
            actresses="",
            tags="",
            date="2026-12-28",
            views="10",
            date_scraped="2026-12-28",
        ),
        javhd.JavhdVideo(
            code="OLD-001",
            title="Keep Old",
            image_url="https://javhd.today/keep.jpg",
            page_url="https://javhd.today/keep/",
            actresses="",
            tags="",
            date="2026-12-28",
            views="5",
            date_scraped="2026-12-28",
        ),
    ]
    newer = [
        javhd.JavhdVideo(
            code="adn-814",
            title="New Title",
            image_url="https://javhd.today/new.jpg",
            page_url="https://javhd.today/new/",
            actresses="",
            tags="",
            date="2026-12-30",
            views="1,200",
            date_scraped="2026-12-30",
        ),
    ]

    javhd.save_snapshot(older, "2026-12-28", raw_dir=raw_dir)
    javhd.save_snapshot(newer, "2026-12-30", raw_dir=raw_dir)

    count = javhd.merge_all_csvs(raw_dir=raw_dir, master_csv=master_csv)
    assert count == 2

    with master_csv.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == EXPECTED_SCHEMA
        rows = list(reader)

    by_code = {r["code"].lower(): r for r in rows}
    assert by_code["adn-814"]["title"] == "New Title"
    assert by_code["adn-814"]["views"] == "1,200"
    assert by_code["adn-814"]["date_scraped"] == "2026-12-30"
    assert by_code["old-001"]["title"] == "Keep Old"

    # Empty raw dir must preserve existing processed CSV
    existing_content = master_csv.read_text(encoding="utf-8")
    empty_dir = tmp_path / "empty_raw"
    empty_dir.mkdir()
    assert javhd.merge_all_csvs(raw_dir=empty_dir, master_csv=master_csv) == 0
    assert master_csv.read_text(encoding="utf-8") == existing_content


def test_main_preserves_existing_processed_csv_when_scrape_empty(tmp_path, monkeypatch, capsys):
    raw_dir = tmp_path / "raw_javhd"
    master_csv = tmp_path / "processed" / "javhd.csv"
    master_csv.parent.mkdir(parents=True, exist_ok=True)
    sentinel = (
        ",".join(EXPECTED_SCHEMA)
        + "\nADN-814,Existing,img,url,,,2026-12-29,99,2026-12-29\n"
    )
    master_csv.write_text(sentinel, encoding="utf-8")

    monkeypatch.setattr(javhd, "RAW_DIR", raw_dir)
    monkeypatch.setattr(javhd, "MASTER_CSV", master_csv)

    async def empty_fetch(session, url, *, max_retries=5, sem=None):
        return None

    monkeypatch.setattr(javhd, "fetch_with_retries", empty_fetch)

    asyncio.run(javhd.main())

    assert master_csv.read_text(encoding="utf-8") == sentinel
    assert not raw_dir.exists()
    out = capsys.readouterr().out
    assert "0 items" in out
    assert "preserving existing" in out.lower()
