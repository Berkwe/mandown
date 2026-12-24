"""Offline unit tests for the 6 Turkish source adapters and flag-gated search."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from mandown import catalog_matching as catalogs
from mandown import source_search
from mandown.base import BaseChapter
from mandown.sources import get_class_for
from mandown.sources import base_themes
from mandown.sources.source_mangaokutr import MangaOkuTRSource
from mandown.sources.source_mangawow import MangaWowSource
from mandown.sources.source_merlinscans import MerlinScansSource
from mandown.sources.source_uzaymanga import UzayMangaSource
from mandown.sources.source_tortuga import TortugaCeviriSource
from mandown.sources.source_trmanga import TRMangaSource


class _FakeResp:
    def __init__(self, text: str, status_code: int = 200) -> None:
        self.text = text
        self.status_code = status_code
        self.headers: dict[str, str] = {}


@pytest.mark.parametrize(
    ("url", "expected_cls"),
    [
        ("https://tortugaceviri.com/manga/one-piece/", TortugaCeviriSource),
        ("https://mangawow.org/manga/eleceed/", MangaWowSource),
        ("https://merlinscans.org/manga/gercekten-yenilmez-miyim/", MerlinScansSource),
        ("https://mangaokutr.com.tr/manga/ben-bir-yetisim-tanrisiyim/", MangaOkuTRSource),
        ("https://uzaymanga.com/manga/efsanevi-buyu-imparatoru", UzayMangaSource),
        ("https://trmanga.com/webtoon/bite-tear-and-deceive", TRMangaSource),
    ],
)
def test_check_url_matches_all_six_turkish_sources(url: str, expected_cls) -> None:
    assert get_class_for(url) is expected_cls


def test_init_manga_metadata_paginated_chapters_images_and_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    series_page_1 = """
    <html><head>
      <meta name="description" content="Örnek açıklama">
    </head><body>
      <h1>Örnek Seri</h1>
      <img class="image-3-4" data-src="https://cdn.example.com/cover.webp">
      <div id="chapter-list">
        <a href="https://mangaokutr.com.tr/manga/ornek/bolum-1/">Başla</a>
        <a href="https://mangaokutr.com.tr/manga/ornek/bolum-3/">Örnek – Bölüm 3</a>
        <a href="https://mangaokutr.com.tr/manga/ornek/bolum-2/">Örnek – Bölüm 2</a>
        <a href="https://mangaokutr.com.tr/manga/ornek/bolum/page/2/#chapter-list">2</a>
      </div>
    </body></html>
    """
    series_page_2 = """
    <html><body>
      <div id="chapter-list">
        <a href="https://mangaokutr.com.tr/manga/ornek/bolum-1/">Örnek – Bölüm 1</a>
      </div>
    </body></html>
    """
    chapter_html = """
    <html><body>
      <div id="chapter-content">
        <img src="data:image/svg+xml;base64,AAA" data-src="https://cdn.example.com/1.jpg">
        <img data-src="https://cdn.example.com/2.webp">
      </div>
    </body></html>
    """
    search_html = """
    <html><body><main>
      <article>
        <img data-src="https://cdn.example.com/solo.webp">
        <a href="https://mangaokutr.com.tr/manga/solo-leveling-ragnarok/">Solo Leveling: Ragnarok</a>
        <a href="https://mangaokutr.com.tr/manga/solo-leveling-ragnarok/bolum-1/#comment-1">Yorum</a>
      </article>
    </main></body></html>
    """

    def fake_req(url: str, **_kwargs):
        if "/page/2" in url:
            return _FakeResp(series_page_2)
        if "/bolum-1/" in url:
            return _FakeResp(chapter_html)
        if "?s=" in url:
            return _FakeResp(search_html)
        return _FakeResp(series_page_1)

    monkeypatch.setattr(base_themes, "_request_with_retry", fake_req)

    src = MangaOkuTRSource("https://mangaokutr.com.tr/manga/ornek/")
    meta = src.fetch_metadata()
    assert meta.title == "Örnek Seri"
    assert meta.description == "Örnek açıklama"
    assert meta.cover_art == "https://cdn.example.com/cover.webp"

    chapters = src.fetch_chapter_list()
    assert [c.chapter_number for c in chapters] == ["1", "2", "3"]

    imgs = src.fetch_chapter_image_list(chapters[0])
    assert imgs == ["https://cdn.example.com/1.jpg", "https://cdn.example.com/2.webp"]

    results = MangaOkuTRSource.search_catalog("solo")
    assert len(results) == 1
    assert results[0].title == "Solo Leveling: Ragnarok"
    assert results[0].url == "https://mangaokutr.com.tr/manga/solo-leveling-ragnarok/"


def test_madara_metadata_chapters_images_and_search(monkeypatch: pytest.MonkeyPatch) -> None:
    series_html = """
    <html><head>
      <meta property="og:image" content="https://tortugaceviri.com/cover.webp">
    </head><body>
      <div class="post-title"><h1><span>HOT</span> One Piece</h1></div>
      <div class="author-content"><a href="/author/oda">Eiichiro Oda</a></div>
      <div class="genres-content"><a href="/genre/aksiyon">Aksiyon</a></div>
      <div class="summary__content"><p>Korsanlar kralı hikayesi.</p></div>
      <ul>
        <li class="wp-manga-chapter"><a href="https://tortugaceviri.com/manga/one-piece/bolum-2/">Bölüm 2</a></li>
        <li class="wp-manga-chapter"><a href="https://tortugaceviri.com/manga/one-piece/bolum-1/">Bölüm 1</a></li>
      </ul>
    </body></html>
    """
    chapter_html = """
    <html><body>
      <div class="reading-content">
        <img data-src="https://c.mng1.lol/01.jpg">
        <img src="https://c.mng1.lol/02.jpg">
      </div>
    </body></html>
    """
    search_html = """
    <html><body>
      <div class="c-tabs-item__content">
        <div class="tab-thumb"><img data-src="https://tortugaceviri.com/thumb.webp"></div>
        <div class="post-title"><a href="https://tortugaceviri.com/manga/one-piece/">One Piece</a></div>
        <div class="mg_author"><a href="/author/oda">Eiichiro Oda</a></div>
      </div>
    </body></html>
    """

    def fake_req(url: str, **_kwargs):
        if "bolum-1" in url:
            return _FakeResp(chapter_html)
        if "?s=" in url:
            return _FakeResp(search_html)
        return _FakeResp(series_html)

    monkeypatch.setattr(base_themes, "_request_with_retry", fake_req)

    src = TortugaCeviriSource("https://tortugaceviri.com/manga/one-piece/")
    meta = src.fetch_metadata()
    assert meta.title == "One Piece"
    assert meta.authors == ["Eiichiro Oda"]
    assert meta.genres == ["Aksiyon"]

    chapters = src.fetch_chapter_list()
    assert [c.chapter_number for c in chapters] == ["1", "2"]

    imgs = src.fetch_chapter_image_list(chapters[0])
    assert imgs == ["https://c.mng1.lol/01.jpg", "https://c.mng1.lol/02.jpg"]

    results = TortugaCeviriSource.search_catalog("one piece")
    assert len(results) == 1
    assert results[0].authors == ("Eiichiro Oda",)


def test_trmanga_metadata_chapters_images_and_search(monkeypatch: pytest.MonkeyPatch) -> None:
    series_html = """
    <html><head>
      <meta property="og:description" content="TRManga açıklama">
      <meta property="og:image" content="https://cdn.trmanga.com/webtoon/cover/test.jpg">
    </head><body>
      <h1>Test Webtoon</h1>
      <a href="/webtoon/test-wt/1">Okumaya Başla · Bölüm 1</a>
      <a href="/webtoon/test-wt/2">#2 Bölüm İki</a>
      <a href="/webtoon/test-wt/1">#1 Bölüm Bir</a>
    </body></html>
    """
    chapter_html = """
    <html><body>
      <img src="https://cdn.trmanga.com/webtoon/cover/test.jpg">
      <img data-src="https://cdn.trmanga.com/images/test-wt/1/01.webp">
      <img src="https://cdn.trmanga.com/images/test-wt/1/02.webp">
    </body></html>
    """
    search_html = """
    <html><body>
      <a href="/webtoon/solo-leveling"><h3>Solo Leveling</h3><img src="https://cdn.trmanga.com/cover.jpg"></a>
    </body></html>
    """

    def fake_req(url: str, **_kwargs):
        if "/webtoon/test-wt/1" in url:
            return _FakeResp(chapter_html)
        if "webtoon-listesi" in url:
            return _FakeResp(search_html)
        return _FakeResp(series_html)

    monkeypatch.setattr("mandown.sources.source_trmanga._request_with_retry", fake_req)

    src = TRMangaSource("https://trmanga.com/webtoon/test-wt")
    meta = src.fetch_metadata()
    assert meta.title == "Test Webtoon"
    assert meta.description == "TRManga açıklama"

    chapters = src.fetch_chapter_list()
    assert [c.chapter_number for c in chapters] == ["1", "2"]
    assert chapters[0].title == "#1 Bölüm Bir"

    imgs = src.fetch_chapter_image_list(chapters[0])
    assert imgs == [
        "https://cdn.trmanga.com/images/test-wt/1/01.webp",
        "https://cdn.trmanga.com/images/test-wt/1/02.webp",
    ]

    results = TRMangaSource.search_catalog("solo")
    assert len(results) == 1
    assert results[0].title == "Solo Leveling"


def test_flag_gated_provider_policies_preserve_default_anilist_mangadex() -> None:
    default_policies = source_search._active_policies(None)
    assert list(default_policies.keys()) == ["mangadex", "naver", "webtoons"]

    with_tr = source_search._active_policies("tr")
    for name in catalogs.TURKISH_PROVIDERS:
        assert name in with_tr
        assert with_tr[name].mode == "search_missing"

    assert catalogs.resolve_provider_names("mangaokutr,trmanga") == ["mangaokutr", "trmanga"]
