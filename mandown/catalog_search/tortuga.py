"""Catalog search adapter for Tortuga Çeviri (tortugaceviri.com)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_tortuga import TortugaCeviriSource


def search(query: str) -> list[SourceSearchResult]:
    return TortugaCeviriSource.search_catalog(query)
