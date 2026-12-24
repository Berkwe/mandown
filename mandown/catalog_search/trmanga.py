"""Catalog search adapter for TRManga (trmanga.com)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_trmanga import TRMangaSource


def search(query: str) -> list[SourceSearchResult]:
    return TRMangaSource.search_catalog(query)
