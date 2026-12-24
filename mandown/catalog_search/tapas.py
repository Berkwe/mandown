"""Catalog search adapter for Tapas (tapas.io)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_tapas import TapasSource


def search(query: str) -> list[SourceSearchResult]:
    return TapasSource.search_catalog(query)
