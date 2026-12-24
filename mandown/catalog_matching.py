"""Catalog candidate retrieval shared by production and AniList experiments."""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from difflib import SequenceMatcher
from functools import lru_cache
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .anilist import AniListClient, AniListManga
from .search_common import parse_mangadex_id, parse_naver_id, parse_webtoons_id
from .sources.base_source import SourceSearchResult


def _search_mangadex(query: str) -> list[SourceSearchResult]:
    from .catalog_search import mangadex

    return mangadex.search(query)


def _search_naver(query: str) -> list[SourceSearchResult]:
    from .legacy.search import naver

    return naver.search(query)


def _search_webtoons(query: str) -> list[SourceSearchResult]:
    from .legacy.search import webtoons

    return webtoons.search(query)


def _search_tortuga(query: str) -> list[SourceSearchResult]:
    from .catalog_search import tortuga

    return tortuga.search(query)


def _search_mangawow(query: str) -> list[SourceSearchResult]:
    from .catalog_search import mangawow

    return mangawow.search(query)


def _search_merlinscans(query: str) -> list[SourceSearchResult]:
    from .catalog_search import merlinscans

    return merlinscans.search(query)


def _search_mangaokutr(query: str) -> list[SourceSearchResult]:
    from .catalog_search import mangaokutr

    return mangaokutr.search(query)


def _search_uzaymanga(query: str) -> list[SourceSearchResult]:
    from .catalog_search import uzaymanga

    return uzaymanga.search(query)


def _search_trmanga(query: str) -> list[SourceSearchResult]:
    from .catalog_search import trmanga

    return trmanga.search(query)


def _search_tapas(query: str) -> list[SourceSearchResult]:
    from .catalog_search import tapas

    return tapas.search(query)


def _search_delitoon_de(query: str) -> list[SourceSearchResult]:
    from .catalog_search import delitoon

    return delitoon.search_de(query)


def _search_delitoon_fr(query: str) -> list[SourceSearchResult]:
    from .catalog_search import delitoon

    return delitoon.search_fr(query)


TURKISH_PROVIDERS: tuple[str, ...] = (
    "tortuga",
    "mangawow",
    "merlinscans",
    "mangaokutr",
    "uzaymanga",
    "trmanga",
)

# Official platforms that already appear in AniList externalLinks; never text-searched in 3rd-party mode.
ANILIST_CATALOG_PROVIDERS: frozenset[str] = frozenset(
    {"webtoons", "naver", "naver_series", "tapas", "delitoon_de", "delitoon_fr"}
)

# 3rd-party scanlation/aggregator providers searched using AniList title aliases.
THIRD_PARTY_PROVIDERS: tuple[str, ...] = ("mangadex", *TURKISH_PROVIDERS)

PROVIDERS: dict[str, Callable[[str], list[SourceSearchResult]]] = {
    "mangadex": _search_mangadex,
    "naver": _search_naver,
    "webtoons": _search_webtoons,
    "tortuga": _search_tortuga,
    "mangawow": _search_mangawow,
    "merlinscans": _search_merlinscans,
    "mangaokutr": _search_mangaokutr,
    "uzaymanga": _search_uzaymanga,
    "trmanga": _search_trmanga,
    "tapas": _search_tapas,
    "delitoon_de": _search_delitoon_de,
    "delitoon_fr": _search_delitoon_fr,
}


def resolve_provider_names(spec: Sequence[str] | str) -> list[str]:
    """Expand provider names/aliases ('tr', 'all_tr', 'all', comma-separated) into valid keys."""
    tokens: list[str] = []
    raw_items = [spec] if isinstance(spec, str) else list(spec)
    for item in raw_items:
        for part in str(item).split(","):
            key = part.strip().lower()
            if key:
                tokens.append(key)
    resolved: list[str] = []
    for token in tokens:
        if token in {"tr", "all_tr", "turkish"}:
            names = list(TURKISH_PROVIDERS)
        elif token in {"third_party", "3p", "third-party"}:
            names = list(THIRD_PARTY_PROVIDERS)
        elif token == "all":
            names = ["mangadex", "tapas", "delitoon_de", "delitoon_fr", *TURKISH_PROVIDERS]
        elif token in PROVIDERS:
            names = [token]
        else:
            valid = ", ".join(sorted(PROVIDERS))
            raise ValueError(
                f"Unknown search provider {token!r}. Valid providers: {valid}, tr, third_party, all"
            )
        for name in names:
            if name not in resolved:
                resolved.append(name)
    return resolved


def search_providers(
    query: str,
    providers: Sequence[str] | str,
    *,
    max_workers: int = 6,
) -> dict[str, list[SourceSearchResult]]:
    """Search one or more catalog providers concurrently and return results keyed by provider."""
    normalized = query.strip()
    if not normalized:
        raise ValueError("Search query cannot be empty.")
    names = resolve_provider_names(providers)
    if not names:
        return {}
    if len(names) == 1:
        name = names[0]
        return {name: PROVIDERS[name](normalized)}

    results: dict[str, list[SourceSearchResult]] = {}
    workers = min(len(names), max_workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(PROVIDERS[name], normalized): name for name in names}
        for future in as_completed(futures):
            name = futures[future]
            results[name] = future.result()
    return {name: results[name] for name in names}

PROVIDER_ID_KEYS = {
    "mangadex": "mangadex_id",
    "naver": "naver_id",
    "webtoons": "webtoons_id",
}


RELATION_MARKERS = (
    "pre serialization",
    "preserialization",
    "pilot",
    "prototype",
    "spin off",
    "side story",
    "gaiden",
    "oejeon",
    "sequel",
    "prequel",
    "doujinshi",
    "fancomic",
    "parody",
)


CREATOR_ROLE_MARKERS = ("story", "art", "original", "creator", "character design")


ALIAS_LIMIT = 12


_WORD_RE = re.compile(r"[^\W_]+", flags=re.UNICODE)
_NAME_SPLIT_RE = re.compile(r"[()/,]")


@lru_cache(maxsize=4096)
def normalize_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(_WORD_RE.findall(normalized))


def title_aliases(manga: AniListManga, limit: int = ALIAS_LIMIT) -> list[str]:
    ordered = [manga.title.english, manga.title.romaji, manga.title.native, *manga.synonyms]
    aliases: list[str] = []
    seen: set[str] = set()
    for value in ordered:
        if not value or not (key := normalize_text(value)) or key in seen:
            continue
        seen.add(key)
        aliases.append(value.strip())
        if len(aliases) == limit:
            break
    return aliases


def creator_names(manga: AniListManga) -> tuple[list[str], list[dict[str, Any]]]:
    creators = [
        creator
        for creator in manga.creators
        if creator.role
        and any(marker in creator.role.casefold() for marker in CREATOR_ROLE_MARKERS)
    ]
    primary = list(
        dict.fromkeys(
            creator.full_name or creator.native_name
            for creator in creators
            if creator.full_name or creator.native_name
        )
    )
    aliases = [
        {"role": creator.role, "names": list(creator.names)}
        for creator in creators
        if creator.names
    ]
    return primary, aliases


def canonical_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    query = sorted(
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if key not in {"sortOrder"}
    )
    hostname = (parsed.hostname or "").casefold()
    netloc = hostname + (f":{parsed.port}" if parsed.port is not None else "")
    return urlunsplit(
        (parsed.scheme.casefold() or "https", netloc, parsed.path.rstrip("/"), urlencode(query), "")
    )


def provider_identifier(provider: str, result: SourceSearchResult | str) -> str | None:
    if isinstance(result, SourceSearchResult):
        value = result.identifiers.get(PROVIDER_ID_KEYS.get(provider, ""))
        if value is not None:
            return str(value)
        url = result.url
    else:
        url = result
    parser = {
        "mangadex": parse_mangadex_id,
        "naver": parse_naver_id,
        "webtoons": parse_webtoons_id,
    }.get(provider)
    if parser is None:
        return None
    value = parser(url)
    return str(value) if value is not None else None


def dedupe_key(provider: str, result: SourceSearchResult) -> str:
    identifier = provider_identifier(provider, result)
    return f"id:{identifier}" if identifier else f"url:{canonical_url(result.url)}"


@lru_cache(maxsize=2048)
def _name_variants(value: str) -> frozenset[str]:
    variants = {normalize_text(value)}
    variants.update(normalize_text(part) for part in _NAME_SPLIT_RE.split(value))
    return frozenset(item for item in variants if item)


def local_candidate_score(
    aliases: list[str],
    creator_aliases: list[str],
    start_year: int | None,
    candidate_titles: list[str],
    candidate_authors: list[str],
    candidate_year: int | None,
) -> dict[str, float]:
    normalized_aliases = [norm for alias in aliases if (norm := normalize_text(alias))]
    normalized_titles = [norm for title in candidate_titles if (norm := normalize_text(title))]
    alias_set = set(normalized_aliases)
    exact = any(title in alias_set for title in normalized_titles)
    if exact:
        title_score = 100.0
    else:
        matcher = SequenceMatcher(None)
        similarity = 0.0
        for alias in normalized_aliases:
            matcher.set_seq2(alias)
            for title in normalized_titles:
                matcher.set_seq1(title)
                if matcher.quick_ratio() > similarity:
                    ratio = matcher.ratio()
                    if ratio > similarity:
                        similarity = ratio

        alias_token_sets = [frozenset(alias.split()) for alias in normalized_aliases]
        title_token_sets = [frozenset(title.split()) for title in normalized_titles]
        token_overlap = 0.0
        for t_set in title_token_sets:
            if not t_set:
                continue
            for a_set in alias_token_sets:
                if not a_set:
                    continue
                inter = len(t_set & a_set)
                if inter:
                    overlap = inter / (len(t_set) + len(a_set) - inter)
                    if overlap > token_overlap:
                        token_overlap = overlap
        title_score = similarity * 70 + token_overlap * 20

    anchor_names: set[str] = set()
    for name in creator_aliases:
        anchor_names.update(_name_variants(name))
    candidate_names: set[str] = set()
    for name in candidate_authors:
        candidate_names.update(_name_variants(name))
    overlaps = {
        (left, right)
        for left in anchor_names
        for right in candidate_names
        if left == right or (min(len(left), len(right)) >= 4 and (left in right or right in left))
    }
    creator_score = 20.0 if overlaps else 0.0
    if len(overlaps) >= 2:
        creator_score += 5.0

    year_score = 0.0
    if start_year is not None and candidate_year is not None:
        difference = abs(start_year - candidate_year)
        year_score = 10.0 if difference == 0 else (5.0 if difference == 1 else -10.0)

    anchor_markers = {
        marker
        for marker in RELATION_MARKERS
        if any(marker in alias for alias in normalized_aliases)
    }
    candidate_markers = {
        marker for marker in RELATION_MARKERS if any(marker in title for title in normalized_titles)
    }
    relation_penalty = -25.0 if candidate_markers - anchor_markers else 0.0
    return {
        "total": round(title_score + creator_score + year_score + relation_penalty, 6),
        "title": round(title_score, 6),
        "creator": creator_score,
        "year": year_score,
        "relation": relation_penalty,
    }


def deterministic_identifier_decision(
    anchor_identifiers: dict[str, int | str | None],
    candidate_identifiers: dict[str, int | str | None],
) -> tuple[str | None, list[str]]:
    evidence: list[str] = []
    same = False
    different = False
    for key in ("anilist_id", "mal_id"):
        anchor_value = anchor_identifiers.get(key)
        candidate_value = candidate_identifiers.get(key)
        if anchor_value is None or candidate_value is None:
            continue
        if str(anchor_value) == str(candidate_value):
            same = True
            evidence.append(f"same {key}={anchor_value}")
        else:
            different = True
            evidence.append(f"different {key}: {anchor_value} != {candidate_value}")
    if same and different:
        return "IDENTIFIER_CONFLICT", evidence
    if different:
        return "DIFFERENT_IDENTIFIER", evidence
    if same:
        return "SAME_IDENTIFIER", evidence
    return None, evidence


def deterministic_platform_decision(
    provider: str, result: SourceSearchResult
) -> tuple[str | None, list[str]]:
    if provider == "webtoons" and "/canvas/" in urlsplit(result.url).path.casefold():
        return "DIFFERENT_COMMUNITY_WORK", ["WEBTOON Canvas/community search result"]
    return None, []


def search_one(
    provider: str, alias: str, *, searcher: Callable[[str], list[SourceSearchResult]] | None = None
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        matches = (searcher or PROVIDERS[provider])(alias)
        return {
            "provider": provider,
            "alias": alias,
            "status": "ok",
            "elapsed_seconds": round(time.perf_counter() - started, 6),
            "result_count": len(matches),
            "error": None,
            "matches": matches,
        }
    except Exception as error:
        return {
            "provider": provider,
            "alias": alias,
            "status": "error",
            "elapsed_seconds": round(time.perf_counter() - started, 6),
            "result_count": 0,
            "error": f"{type(error).__name__}: {error}",
            "matches": [],
        }


def search_aliases(
    provider: str, aliases: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=min(6, len(aliases))) as executor:
        futures = [executor.submit(search_one, provider, alias) for alias in aliases]
        for future in as_completed(futures):
            events.append(future.result())
    return merge_alias_results(events, aliases, provider)


def merge_alias_results(
    events: list[dict[str, Any]], aliases: list[str], provider: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    events.sort(key=lambda item: aliases.index(item["alias"]))

    merged: dict[str, dict[str, Any]] = {}
    for alias_index, event in enumerate(events):
        for rank, result in enumerate(event["matches"], 1):
            key = dedupe_key(provider, result)
            item = merged.setdefault(
                key,
                {
                    "provider": provider,
                    "result": result,
                    "titles": [],
                    "authors": [],
                    "matched_aliases": [],
                    "best_search_rank": rank,
                    "first_alias_index": alias_index,
                },
            )
            item["titles"] = list(dict.fromkeys([*item["titles"], result.title]))
            item["authors"] = list(dict.fromkeys([*item["authors"], *result.authors]))
            item["matched_aliases"] = list(
                dict.fromkeys([*item["matched_aliases"], event["alias"]])
            )
            item["best_search_rank"] = min(item["best_search_rank"], rank)
    for event in events:
        event.pop("matches", None)
    return events, list(merged.values())


def direct_sources(manga: AniListManga, client: AniListClient) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for source in client.extract_supported_sources(manga.external_links):
        provider = "naver" if source.provider == "naver_series" else source.provider
        grouped.setdefault(provider, []).append({**asdict(source), "provider_group": provider})
    return grouped


def anchor_candidate(manga: AniListManga, url: str) -> dict[str, Any]:
    aliases = title_aliases(manga)
    creators, creator_details = creator_names(manga)
    description = BeautifulSoup(manga.description or "", "lxml").get_text(" ", strip=True)
    return {
        "source": "anilist",
        "search_title": aliases[0] if aliases else f"AniList #{manga.id}",
        "url": url,
        "identifiers": {"anilist_id": manga.id, "mal_id": manga.id_mal},
        "extra": {},
        "status": "ok",
        "error": None,
        "metadata": {
            "title": aliases[0] if aliases else f"AniList #{manga.id}",
            "alternative_titles": aliases[1:],
            "authors": creators,
            "creator_aliases": creator_details,
            "genres": list(manga.genres),
            "description": description,
            "url": url,
            "start_year": manga.start_year,
            "format": manga.format,
        },
    }
