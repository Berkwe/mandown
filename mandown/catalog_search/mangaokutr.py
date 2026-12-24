"""Catalog search adapter for MangaOkuTR (mangaokutr.com.tr)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_mangaokutr import MangaOkuTRSource


def search(query: str) -> list[SourceSearchResult]:
    return MangaOkuTRSource.search_catalog(query)
