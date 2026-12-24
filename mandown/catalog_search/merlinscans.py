"""Catalog search adapter for MerlinScans (merlinscans.org)."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_merlinscans import MerlinScansSource


def search(query: str) -> list[SourceSearchResult]:
    return MerlinScansSource.search_catalog(query)
