"""Catalog search adapter for MangaWOW (mangawow.org)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_mangawow import MangaWowSource


def search(query: str) -> list[SourceSearchResult]:
    return MangaWowSource.search_catalog(query)
