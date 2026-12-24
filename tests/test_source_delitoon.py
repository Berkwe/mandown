"""Offline unit tests for DelitoonDESource, DelitoonFRSource, and AniList extraction."""

from __future__ import annotations

import pytest

from mandown.anilist import AniListExternalLink, extract_supported_sources
from mandown.sources import get_class_for
from mandown.sources import source_delitoon_de
from mandown.sources.source_delitoon_de import DelitoonDESource, DelitoonFRSource


class _FakeResp:
    def __init__(self, payload, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    def json(self):
        return self._payload


def test_delitoon_url_matching_and_anilist_extract() -> None:
    de_url = "https://www.delitoon.de/detail/dad_4100014"
    fr_url = "https://www.delitoon.com/detail/daf_4100080"
    assert get_class_for(de_url) is DelitoonDESource
    assert get_class_for(fr_url) is DelitoonFRSource

    supported = extract_supported_sources(
        (
            AniListExternalLink(site="Lezhin", url=de_url, type="STREAMING", language="German"),
            AniListExternalLink(site="Lezhin", url=fr_url, type="STREAMING", language="French"),
        )
    )
    assert [s.provider for s in supported] == ["delitoon_de", "delitoon_fr"]


def test_delitoon_filters_paid_and_login_episodes_and_fetches_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contents_payload = {
        "result": "SUCCESS",
        "data": {
            "alias": "dad_4100014",
            "title": "Solo Leveling",
            "synopsis": "Dungeon story.",
            "creators": [{"name": "Chugong"}],
            "tags": [{"name": "Action"}],
            "thumbnails": [{"imagePath": "https://image.balcony.studio/cover.webp"}],
            "episodes": [
                {"alias": "p1", "title": "Prolog", "isLogin": False, "rentCoin": 0, "possessionCoin": 0},
                {"alias": "c1", "title": "Paid Buy Only", "isLogin": False, "rentCoin": 0, "possessionCoin": 3},
                {"alias": "c2", "title": "Paid Rent Only", "isLogin": False, "rentCoin": 2, "possessionCoin": 0},
                {"alias": "c3", "title": "Login Only", "isLogin": True, "rentCoin": 0, "possessionCoin": 0},
            ],
        },
    }
    viewer_payload = {
        "result": "SUCCESS",
        "data": {
            "images": [
                {"imagePath": "https://image.balcony.studio/de/1.webp"},
                {"imagePath": "https://image.balcony.studio/de/2.webp"},
            ]
        },
    }
    search_payload = {
        "result": "SUCCESS",
        "data": {
            "contents": [
                {
                    "alias": "dad_4100014",
                    "title": "Solo Leveling",
                    "thumbnails": [{"imagePath": "https://image.balcony.studio/cover.webp"}],
                }
            ]
        },
    }

    def fake_req(url: str, **_kwargs):
        if "/contents/viewer/" in url:
            return _FakeResp(viewer_payload)
        if "/search/all" in url:
            return _FakeResp(search_payload)
        return _FakeResp(contents_payload)

    monkeypatch.setattr(source_delitoon_de, "_request_with_retry", fake_req)

    src = DelitoonDESource("https://www.delitoon.de/detail/dad_4100014")
    meta = src.fetch_metadata()
    assert meta.title == "Solo Leveling"
    assert meta.authors == ["Chugong"]
    assert meta.genres == ["Action"]

    chapters = src.fetch_chapter_list()
    # Only the truly free, no-login episode should be exposed.
    assert len(chapters) == 1
    assert chapters[0].title == "Prolog"

    imgs = src.fetch_chapter_image_list(chapters[0])
    assert imgs == [
        "https://image.balcony.studio/de/1.webp",
        "https://image.balcony.studio/de/2.webp",
    ]

    results = DelitoonDESource.search_catalog("solo")
    assert len(results) == 1
    assert results[0].url == "https://www.delitoon.de/detail/dad_4100014"
