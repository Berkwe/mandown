"""Catalog search adapter for UzayManga (uzaymanga.com)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_uzaymanga import UzayMangaSource


def search(query: str) -> list[SourceSearchResult]:
    return UzayMangaSource.search_catalog(query)
