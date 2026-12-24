"""Offline unit tests for OpenAI-compatible matcher, SQLite cache, and 3rd-party-only discovery."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import mandown
from mandown import catalog_matching as catalogs
from mandown import jev, llm_matcher
from mandown.anilist import (
    AniListClient,
    AniListManga,
    AniListMangaSummary,
    AniListPageInfo,
    AniListSearchResponse,
    AniListTitle,
)
from mandown.jev_cache import JevCache
from mandown.llm_matcher import OpenAICompatConfig, call_openai_matcher
from mandown.sources.base_source import SourceSearchResult


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.headers: dict[str, str] = {}
        self.text = json.dumps(payload)

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def post(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def _sample_records():
    left = {
        "source": "anilist",
        "search_title": "Solo Leveling",
        "url": "https://anilist.co/manga/105398",
        "identifiers": {"anilist_id": 105398},
        "metadata": {
            "title": "Solo Leveling",
            "authors": ["Chugong"],
            "genres": ["Action"],
            "description": "Weakest hunter Jinwoo gains a system.",
            "url": "https://anilist.co/manga/105398",
        },
    }
    right = {
        "source": "trmanga",
        "search_title": "Solo Leveling",
        "url": "https://trmanga.com/webtoon/solo-leveling",
        "identifiers": {},
        "metadata": {
            "title": "Solo Leveling",
            "authors": ["Chugong"],
            "genres": ["Aksiyon"],
            "description": "En zayıf avcı Jinwoo bir sistem kazanır.",
            "url": "https://trmanga.com/webtoon/solo-leveling",
        },
    }
    return left, right


def test_openai_matcher_parses_json_and_reuses_persistent_sqlite_cache(tmp_path: Path) -> None:
    left, right = _sample_records()
    cache = JevCache(tmp_path / "ai.sqlite3")
    config = OpenAICompatConfig(
        base_url="https://api.groq.com/openai/v1",
        api_key="sk-secret-test-key",
        model="llama-3.3-70b-versatile",
    )
    fake = _FakeClient(
        [
            _FakeResponse(
                {
                    "model": "llama-3.3-70b-versatile",
                    "choices": [
                        {
                            "message": {
                                "content": '```json\n{"probability": 0.92, "same": true, "reason": "Same title, author, plot"}\n```'
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 25},
                }
            )
        ]
    )

    first = call_openai_matcher(left, right, config, threshold=54.0, client=fake, cache=cache)
    assert first["status"] == "ok"
    assert first["cache_hit"] is False
    assert first["decision"] == "SAME"
    assert first["percentage"] == 92.0
    assert len(fake.calls) == 1
    assert fake.calls[0][0] == "https://api.groq.com/openai/v1/chat/completions"

    # Second call with same records must hit SQLite cache with ZERO AI HTTP calls
    # and dynamically re-evaluate a stricter threshold (95% -> DIFFERENT).
    second = call_openai_matcher(left, right, config, threshold=95.0, client=fake, cache=cache)
    assert second["status"] == "ok"
    assert second["cache_hit"] is True
    assert second["percentage"] == 92.0
    assert second["decision"] == "DIFFERENT"
    assert len(fake.calls) == 1


def test_discover_third_party_excludes_anilist_catalogs_and_merges_via_openai(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    searched_providers: list[tuple[str, str]] = []
    ai_calls: list[str] = []

    manga = AniListManga(
        id=105398,
        id_mal=121496,
        title=AniListTitle(
            english="Solo Leveling",
            romaji="Na Honjaman Level Up",
            native="나 혼자만 레벨업",
        ),
        synonyms=("I Level Up Alone",),
        description="E-rank hunter Jinwoo awakens as a Player.",
    )

    async def fake_search_manga(self, query: str, **_kwargs):
        return AniListSearchResponse(
            items=(AniListMangaSummary(id=105398, title=manga.title),),
            page_info=AniListPageInfo(current_page=1),
        )

    async def fake_get_manga(self, ident: int, **_kwargs):
        assert ident == 105398
        return manga

    monkeypatch.setattr(AniListClient, "search_manga", fake_search_manga)
    monkeypatch.setattr(AniListClient, "get_manga", fake_get_manga)

    for provider in list(catalogs.PROVIDERS):
        def _make_search(p=provider):
            def _search(alias: str):
                searched_providers.append((p, alias))
                if p in catalogs.ANILIST_CATALOG_PROVIDERS:
                    pytest.fail(f"AniList catalog provider {p!r} must NOT be text-searched!")
                if p == "trmanga":
                    return [
                        SourceSearchResult("Solo Leveling", "https://trmanga.com/webtoon/solo-leveling"),
                        SourceSearchResult("Solo Unrelated", "https://trmanga.com/webtoon/unrelated"),
                    ]
                if p == "mangaokutr":
                    return [
                        SourceSearchResult(
                            "Solo Leveling", "https://mangaokutr.com.tr/manga/solo-leveling/"
                        )
                    ]
                return []
            return _search

        monkeypatch.setitem(catalogs.PROVIDERS, provider, _make_search())

    def fake_hydrate(provider: str, result: SourceSearchResult):
        return {
            "status": "ok",
            "error": None,
            "metadata": {
                "title": result.title,
                "authors": ["Chugong"] if "Unrelated" not in result.title else ["Other"],
                "genres": ["Action"],
                "description": "Jinwoo awakens" if "Unrelated" not in result.title else "Cooking slice of life",
                "url": result.url,
            },
            "source": provider,
            "search_title": result.title,
            "url": result.url,
            "identifiers": dict(result.identifiers),
        }

    def fake_openai(left, right, config, threshold, **_kwargs):
        ai_calls.append(right["url"])
        is_match = "unrelated" not in right["url"]
        prob = 0.94 if is_match else 0.08
        return {
            "status": "ok",
            "probability": prob,
            "percentage": prob * 100.0,
            "decision": "SAME" if prob * 100.0 >= threshold else "DIFFERENT",
            "error": None,
            "model": config.model,
            "cache_hit": False,
        }

    monkeypatch.setattr(jev, "hydrate_candidate", fake_hydrate)
    monkeypatch.setattr(llm_matcher, "call_openai_matcher", fake_openai)
    log_path = tmp_path / "search.jsonl"
    monkeypatch.setenv("MANDOWN_SEARCH_LOG", str(log_path))

    cfg = OpenAICompatConfig(
        base_url="http://localhost:11434/v1",
        api_key="sk-must-be-redacted-999",
        model="qwen2.5:14b",
    )
    # Even when passing "all", AniList-native sites (webtoons, naver, tapas, delitoon_*) must be excluded!
    result = asyncio.run(
        mandown.discover_third_party_sources(
            "Solo Leveling",
            providers="all",
            matcher="openai",
            openai_config=cfg,
            threshold=54.0,
        )
    )

    searched_names = {p for p, _ in searched_providers}
    assert searched_names.isdisjoint(catalogs.ANILIST_CATALOG_PROVIDERS)
    assert {"trmanga", "mangaokutr"}.issubset(searched_names)

    merged_urls = {link.url for link in result.links}
    assert "https://trmanga.com/webtoon/solo-leveling" in merged_urls
    assert "https://mangaokutr.com.tr/manga/solo-leveling/" in merged_urls
    assert "https://trmanga.com/webtoon/unrelated" not in merged_urls
    assert all(link.method == "SAME_OPENAI" for link in result.links)

    # Ensure secret key is never written to logs
    assert "sk-must-be-redacted-999" not in log_path.read_text(encoding="utf-8")


def test_venice_preset_reads_env_and_redacts_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VENICE_API_KEY", "venice-secret-123")
    monkeypatch.delenv("MANDOWN_VENICE_MODEL", raising=False)
    monkeypatch.delenv("VENICE_MODEL", raising=False)

    cfg = OpenAICompatConfig.for_venice()
    assert cfg.completions_url == "https://api.venice.ai/api/v1/chat/completions"
    assert cfg.api_key == "venice-secret-123"
    assert cfg.model == llm_matcher.DEFAULT_VENICE_MODEL
    assert "venice-secret-123" in llm_matcher.openai_api_keys(cfg)

    from mandown.source_search import _resolve_matcher

    matcher_name, resolved_cfg = _resolve_matcher("venice", None)
    assert matcher_name == "openai"
    assert resolved_cfg is not None
    assert resolved_cfg.completions_url == "https://api.venice.ai/api/v1/chat/completions"
    assert resolved_cfg.api_key == "venice-secret-123"
