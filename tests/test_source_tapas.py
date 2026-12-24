"""Offline unit tests for TapasSource and AniList Tapas link extraction."""

from __future__ import annotations

import pytest

from mandown.anilist import AniListExternalLink, extract_supported_sources
from mandown.sources import get_class_for
from mandown.sources import source_tapas
from mandown.sources.source_tapas import TapasSource


class _FakeResp:
    def __init__(self, text: str = "", data=None, status_code: int = 200) -> None:
        self.text = text
        self._data = data
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    def json(self):
        return self._data


def test_tapas_url_matching_and_anilist_extract() -> None:
    url = "https://tapas.io/series/solo-leveling-comic/info"
    assert get_class_for(url) is TapasSource

    supported = extract_supported_sources(
        (AniListExternalLink(site="Tapas", url=url, type="STREAMING", language="English"),)
    )
    assert len(supported) == 1
    assert supported[0].provider == "tapas"
    assert supported[0].url == url


def test_tapas_metadata_unlocked_chapters_images_and_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    info_html = """
    <html><head>
      <meta property="og:title" content="Read Solo Leveling | Tapas Web Comics">
      <meta property="og:description" content="Official Solo Leveling comic.">
      <meta property="og:image" content="https://us-a.tapas.io/cover.jpg">
      <meta property="al:ios:url" content="tapastic://series/202473">
    </head><body>
      <a class="name" href="/creator/chugong">Chugong</a>
      <a class="genre-btn" href="/comics?b=ALL&g=2">Action Fantasy</a>
    </body></html>
    """
    episodes_payload = {
        "data": {
            "pagination": {"has_next": False, "total": 2, "limit": 20},
            "body": """
            <li class="episode-list__item">
              <a href="/episode/101" data-scene-number="1" data-id="101">
                <div class="thumb"><img alt="Episode 1"/></div>
                <p class="scene">Episode 1</p>
              </a>
            </li>
            <li class="episode-list__item">
              <a href="/episode/102" data-scene-number="2" data-id="102">
                <div class="thumb-overlay thumb-overlay--locked"><i class="sp-ico-lock-wht-s"></i></div>
                <p class="scene">Episode 2</p>
              </a>
            </li>
            """,
        }
    }
    ep_html = """
    <html><body>
      <img class="content__img" data-src="https://us-a.tapas.io/pc/1.jpg">
      <img class="content__img" src="https://us-a.tapas.io/pc/2.jpg">
    </body></html>
    """
    search_html = """
    <html><body>
      <li>
        <img src="https://us-a.tapas.io/thumb.jpg">
        <a href="/series/solo-leveling-comic">Solo Leveling</a>
      </li>
    </body></html>
    """

    def fake_req(url: str, **_kwargs):
        if "/episodes?" in url:
            return _FakeResp(data=episodes_payload)
        if "/episode/101" in url:
            return _FakeResp(text=ep_html)
        if "/search?" in url:
            return _FakeResp(text=search_html)
        return _FakeResp(text=info_html)

    monkeypatch.setattr(source_tapas, "_request_with_retry", fake_req)

    src = TapasSource("https://tapas.io/series/solo-leveling-comic/info")
    meta = src.fetch_metadata()
    assert meta.title == "Solo Leveling"
    assert meta.authors == ["Chugong"]
    assert meta.genres == ["Action Fantasy"]
    assert meta.cover_art == "https://us-a.tapas.io/cover.jpg"

    chapters = src.fetch_chapter_list()
    # Only the unlocked episode 1 should be returned; locked episode 2 is skipped.
    assert len(chapters) == 1
    assert chapters[0].chapter_number == "1"
    assert chapters[0].url == "https://tapas.io/episode/101"

    imgs = src.fetch_chapter_image_list(chapters[0])
    assert imgs == ["https://us-a.tapas.io/pc/1.jpg", "https://us-a.tapas.io/pc/2.jpg"]

    results = TapasSource.search_catalog("solo leveling")
    assert len(results) == 1
    assert results[0].title == "Solo Leveling"
    assert results[0].url == "https://tapas.io/series/solo-leveling-comic/info"
