import sys
from pathlib import Path

from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from enrich_homepage import javdatabase_item, javdb_item, javlibrary_items


def test_javlibrary_release_cards_match_by_code():
    soup = BeautifulSoup(
        '<div class="video"><div class="id">ABP-123</div>'
        '<div class="title">Release title</div><img src="https://img.test/cover.jpg"></div>',
        "html.parser",
    )
    assert javlibrary_items(soup)["ABP123"] == {
        "title": "Release title",
        "image": "https://img.test/cover.jpg",
        "source": "JAVLibrary",
    }


def test_javdb_result_requires_exact_code():
    soup = BeautifulSoup(
        '<div class="movie-list"><div class="item"><a class="box" href="/v/abc">'
        '<img src="https://img.test/cover.jpg"><div class="video-title">'
        '<strong>ABP-123</strong> Release title</div><div class="meta">01/02/2026</div>'
        '</a></div></div>',
        "html.parser",
    )
    assert javdb_item(soup, "ABP-123") == {
        "title": "Release title",
        "image": "https://img.test/cover.jpg",
        "releaseDate": "01/02/2026",
        "source": "JAVDB",
    }
    assert javdb_item(soup, "ABP-1234") == {}


def test_javdatabase_result_extracts_title_and_cover():
    soup = BeautifulSoup(
        '<h1>ABP-123 - Database title</h1>'
        '<img alt="ABP-123 JAV Movie Cover" src="https://img.test/cover.webp">',
        "html.parser",
    )
    assert javdatabase_item(soup, "ABP-123") == {
        "title": "Database title",
        "image": "https://img.test/cover.webp",
        "cast": "",
        "source": "JAVDatabase",
    }
    assert javdatabase_item(soup, "ABP-12") == {}
