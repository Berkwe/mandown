"""Catalog search adapters for Delitoon DE and Delitoon FR."""

from ..sources.base_source import SourceSearchResult
from ..sources.source_delitoon_de import DelitoonDESource, DelitoonFRSource


def search_de(query: str) -> list[SourceSearchResult]:
    return DelitoonDESource.search_catalog(query)


def search_fr(query: str) -> list[SourceSearchResult]:
    return DelitoonFRSource.search_catalog(query)
