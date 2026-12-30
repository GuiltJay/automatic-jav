import asyncio
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import javenglish


def test_listing_urls_and_max_pages_env(monkeypatch):
    assert javenglish.build_listing_url(1) == "https://javenglish.cc/?filter=latest"
    assert javenglish.build_listing_url(2) == "https://javenglish.cc/page/2/?filter=latest"
    assert javenglish.build_listing_url(3) == "https://javenglish.cc/page/3/?filter=latest"

    monkeypatch.delenv("JAVENGLISH_MAX_PAGES", raising=False)
    assert javenglish.get_max_pages() == 3

    monkeypatch.setenv("JAVENGLISH_MAX_PAGES", "5")
    assert javenglish.get_max_pages() == 5

    for bad in ("0", "-2", "abc", ""):
        monkeypatch.setenv("JAVENGLISH_MAX_PAGES", bad)
        assert javenglish.get_max_pages() == 3


def test_extract_code():
    assert javenglish.extract_code("DLDSS-536 English Subtitle Release") == "DLDSS-536"
    assert javenglish.extract_code("watch fns-285 online") == "FNS-285"
    assert javenglish.extract_code("2026-12-30 Release abcd-12345") == "ABCD-12345"
    assert javenglish.extract_code("no code here", "https://javenglish.cc/video/mium-421-sub/") == "MIUM-421"
    assert javenglish.extract_code("2026-12-30 only date") == ""
    assert javenglish.extract_code("1234-567 Numeric Code") == "1234-567"


def test_parse_listing_page():
    html = """
    <html><body>
      <article class="post">
        <a href="/video/dldss-536-eng-sub/" title="DLDSS-536 Sample Video One">
          <img data-src="/wp-content/uploads/dldss-536.jpg" src="data:image/gif;base64,R0lGODlh" />
        </a>
        <header class="entry-header">
          <a href="/video/dldss-536-eng-sub/">DLDSS-536 Ignored Dup Header</a>
        </header>
      </article>
      <article class="post">
        <a href="/video/fns-285-release/">
          <img src="https://cdn.javenglish.cc/img/fns-285.jpg" />
        </a>
        <div class="entry-header">fns-285 Header Title</div>
      </article>
      <article class="post">
        <a href="/video/actor/yua-mikami/" title="Yua Mikami">Actor Link</a>
      </article>
      <a href="/video/ssni-999-bare/#comments" title="SSNI-999 Bare Link">
        <img data-src="//cdn.javenglish.cc/ssni-999.jpg" />
      </a>
    </body></html>
    """
    items = javenglish.parse_listing_page(html, date_scraped="2026-12-30")
    assert len(items) == 3

    by_code = {item.code: item for item in items}
    assert set(by_code) == {"DLDSS-536", "FNS-285", "SSNI-999"}

    one = by_code["DLDSS-536"]
    assert one.title == "DLDSS-536 Sample Video One"
    assert one.image_url == "https://javenglish.cc/wp-content/uploads/dldss-536.jpg"
    assert one.page_url == "https://javenglish.cc/video/dldss-536-eng-sub/"
    assert one.date_scraped == "2026-12-30"

    two = by_code["FNS-285"]
    assert two.title == "fns-285 Header Title"
    assert two.image_url == "https://cdn.javenglish.cc/img/fns-285.jpg"
    assert two.page_url == "https://javenglish.cc/video/fns-285-release/"

    three = by_code["SSNI-999"]
    assert three.image_url == "https://cdn.javenglish.cc/ssni-999.jpg"
    assert three.page_url == "https://javenglish.cc/video/ssni-999-bare/"


def test_parse_detail_page_and_enrich_fallback():
    detail_html = """
    <html>
      <head>
        <meta property="og:image" content="/covers/dldss-536-full.jpg" />
      </head>
      <body>
        <nav><a href="/category/ignored-nav/">Ignored Nav</a></nav>
        <article>
          <h1>DLDSS-536 Full Enriched Title</h1>
          <p>Date: December 30, 2026</p>
          <p>12,345 views</p>
          <div class="actors">
            <a href="/video/actor/actress-one/">Actress One</a>
            <a href="/video/actor/actress-two/">Actress Two</a>
            <a href="/video/actor/actress-one/">actress one</a>
          </div>
          <div class="tags">
            <a href="/category/drama/">Drama</a>
            <a href="/tag/english-sub/">English Sub</a>
            <a href="/category/drama/">Drama</a>
          </div>
        </article>
        <footer><a href="/category/ignored-footer/">Ignored Footer</a></footer>
      </body>
    </html>
    """
    meta = javenglish.parse_detail_page(detail_html)
    assert meta["code"] == "DLDSS-536"
    assert meta["title"] == "DLDSS-536 Full Enriched Title"
    assert meta["image_url"] == "https://javenglish.cc/covers/dldss-536-full.jpg"
    assert meta["date"] == "2026-12-30"
    assert meta["actresses"] == "Actress One, Actress Two"
    assert meta["tags"] == "Drama, English Sub"
    assert meta["views"] == "12345"

    listing_item = javenglish.JavEnglishVideo(
        code="DLDSS-536",
        title="Fallback Title",
        image_url="https://javenglish.cc/thumb.jpg",
        page_url="https://javenglish.cc/video/dldss-536/",
        actresses="",
        tags="",
        date="",
        views="",
        date_scraped="2026-12-30",
    )

    # Failed detail fetch keeps listing fallback fields.
    assert javenglish.enrich_item(listing_item, None) == listing_item

    # Partial detail HTML keeps fallback values for missing fields.
    partial = javenglish.enrich_item(listing_item, "<html><body><p>42 views</p></body></html>")
    assert partial.title == "Fallback Title"
    assert partial.image_url == "https://javenglish.cc/thumb.jpg"
    assert partial.date == ""
    assert partial.views == "42"

    # Full detail HTML enriches all parsed fields.
    enriched = javenglish.enrich_item(listing_item, detail_html)
    assert enriched.title == "DLDSS-536 Full Enriched Title"
    assert enriched.image_url == "https://javenglish.cc/covers/dldss-536-full.jpg"
    assert enriched.date == "2026-12-30"
    assert enriched.actresses == "Actress One, Actress Two"
    assert enriched.tags == "Drama, English Sub"
    assert enriched.views == "12345"


def test_parse_detail_date_and_views_edge_cases():
    assert javenglish.parse_date_text("Date: Dec 5, 2026") == "2026-12-05"
    assert javenglish.parse_date_text("Date: 2026-01-15") == "2026-01-15"
    assert javenglish.parse_date_text("Date: Not a date") == ""
    assert javenglish.parse_date_text("Released December 30, 2026") == ""

    assert javenglish.parse_views_text("1 view") == "1"
    assert javenglish.parse_views_text("1.5K views") == "1.5K"
    assert javenglish.parse_views_text("no counts here") == ""


def test_save_snapshot_and_merge_newest_first_dedupe(tmp_path):
    raw_dir = tmp_path / "raw_javenglish"
    master_csv = tmp_path / "processed" / "javenglish.csv"

    older_items = [
        javenglish.JavEnglishVideo(
            code="DLDSS-536",
            title="Old Title",
            image_url="https://javenglish.cc/old.jpg",
            page_url="https://javenglish.cc/video/dldss-536/",
            actresses="Old Actress",
            tags="Old Tag",
            date="2026-12-28",
            views="100",
            date_scraped="2026-12-29",
        ),
        javenglish.JavEnglishVideo(
            code="FNS-285",
            title="FNS Title",
            image_url="https://javenglish.cc/fns.jpg",
            page_url="https://javenglish.cc/video/fns-285/",
            actresses="",
            tags="",
            date="2026-12-27",
            views="50",
            date_scraped="2026-12-29",
        ),
    ]
    newer_items = [
        javenglish.JavEnglishVideo(
            code="dldss-536",
            title="New Title",
            image_url="https://javenglish.cc/new.jpg",
            page_url="https://javenglish.cc/video/dldss-536/",
            actresses="New Actress",
            tags="New Tag",
            date="2026-12-30",
            views="250",
            date_scraped="2026-12-30",
        ),
    ]

    snap_old = javenglish.save_snapshot(older_items, date_scraped="2026-12-29", raw_dir=raw_dir)
    snap_new = javenglish.save_snapshot(newer_items, date_scraped="2026-12-30", raw_dir=raw_dir)
    assert snap_old == raw_dir / "javenglish_2026-12-29.csv"
    assert snap_new == raw_dir / "javenglish_2026-12-30.csv"

    merged_count = javenglish.merge_all_csvs(raw_dir=raw_dir, master_csv=master_csv)
    assert merged_count == 2

    with master_csv.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        assert reader.fieldnames == [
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
        rows = list(reader)

    assert len(rows) == 2
    assert rows[0]["code"] == "dldss-536"
    assert rows[0]["title"] == "New Title"
    assert rows[0]["views"] == "250"
    assert rows[1]["code"] == "FNS-285"
    assert rows[1]["title"] == "FNS Title"


def test_zero_items_preserves_existing_processed_csv(tmp_path, monkeypatch):
    raw_dir = tmp_path / "raw_javenglish"
    master_csv = tmp_path / "processed" / "javenglish.csv"
    master_csv.parent.mkdir(parents=True, exist_ok=True)
    original_content = "code,title,image_url,page_url,actresses,tags,date,views,date_scraped\nKEEP-001,Keep,,,,,,,2026-12-29\n"
    master_csv.write_text(original_content, encoding="utf-8")

    monkeypatch.setattr(javenglish, "RAW_DIR", raw_dir)
    monkeypatch.setattr(javenglish, "MASTER_CSV", master_csv)

    async def fake_fetch(session, url, max_retries=5, sem=None):
        return None

    monkeypatch.setattr(javenglish, "fetch_with_retries", fake_fetch)

    asyncio.run(javenglish.main())
    assert master_csv.read_text(encoding="utf-8") == original_content
    assert not raw_dir.exists()
