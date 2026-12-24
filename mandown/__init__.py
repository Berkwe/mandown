"""Mandown public package API with PEP 562 lazy imports for fast cold startup."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

# Keep `mandown.search` bound as the deprecated callable (not shadowed by the `mandown.search` submodule).
from .search import search

__version__ = (1, 12, 2)
__version_str__ = ".".join(map(str, __version__))

if TYPE_CHECKING:
    from .anilist import (
        ANILIST_ENDPOINT,
        ANILIST_MAX_PER_PAGE,
        DEFAULT_PER_PAGE,
        MANDOWN_PER_PAGE_LIMIT,
        AniListClient,
        AniListCoverImage,
        AniListCreator,
        AniListExternalLink,
        AniListField,
        AniListFieldSet,
        AniListGraphQLError,
        AniListManga,
        AniListMangaSummary,
        AniListPageInfo,
        AniListSearchResponse,
        AniListSupportedSource,
        AniListTitle,
        extract_supported_sources,
    )
    from .api import (
        ConvertFormats,
        convert,
        convert_progress,
        download,
        download_progress,
        init_parse_comic,
        load,
        process,
        process_progress,
        query,
        save_metadata,
        search,
    )
    from .base import BaseChapter, BaseMetadata
    from .comic import BaseComic
    from .errors import (
        AniListError,
        AniListGraphQLResponseError,
        AniListHTTPError,
        AniListNetworkError,
        AniListRateLimitError,
        AniListResponseError,
        AniListTimeoutError,
        SourceResponseError,
    )
    from .io import MD_METADATA_FILE
    from .jev_cache import JevCache
    from .llm_matcher import OpenAICompatConfig, call_openai_matcher
    from .processor import (
        ProcessConfig,
        ProcessOps,
        ProcessOptionMismatchError,
        Processor,
    )
    from .processor.profiles import SupportedProfiles, all_profiles
    from .search import SearchItem, SearchResults, search_all
    from .source_search import (
        ProviderResolution,
        SourceLink,
        SourceSearchResponse,
        discover_third_party_sources,
        search_sources,
    )

_LAZY_EXPORTS: dict[str, tuple[str, str | None]] = {
    # anilist
    "ANILIST_ENDPOINT": (".anilist", "ANILIST_ENDPOINT"),
    "ANILIST_MAX_PER_PAGE": (".anilist", "ANILIST_MAX_PER_PAGE"),
    "DEFAULT_PER_PAGE": (".anilist", "DEFAULT_PER_PAGE"),
    "MANDOWN_PER_PAGE_LIMIT": (".anilist", "MANDOWN_PER_PAGE_LIMIT"),
    "AniListClient": (".anilist", "AniListClient"),
    "AniListCoverImage": (".anilist", "AniListCoverImage"),
    "AniListCreator": (".anilist", "AniListCreator"),
    "AniListExternalLink": (".anilist", "AniListExternalLink"),
    "AniListField": (".anilist", "AniListField"),
    "AniListFieldSet": (".anilist", "AniListFieldSet"),
    "AniListGraphQLError": (".anilist", "AniListGraphQLError"),
    "AniListManga": (".anilist", "AniListManga"),
    "AniListMangaSummary": (".anilist", "AniListMangaSummary"),
    "AniListPageInfo": (".anilist", "AniListPageInfo"),
    "AniListSearchResponse": (".anilist", "AniListSearchResponse"),
    "AniListSupportedSource": (".anilist", "AniListSupportedSource"),
    "AniListTitle": (".anilist", "AniListTitle"),
    "extract_supported_sources": (".anilist", "extract_supported_sources"),
    # api
    "ConvertFormats": (".convert_utils", "ConvertFormats"),
    "convert": (".api", "convert"),
    "convert_progress": (".api", "convert_progress"),
    "download": (".api", "download"),
    "download_progress": (".api", "download_progress"),
    "init_parse_comic": (".api", "init_parse_comic"),
    "load": (".api", "load"),
    "process": (".api", "process"),
    "process_progress": (".api", "process_progress"),
    "query": (".api", "query"),
    "save_metadata": (".api", "save_metadata"),
    # base / comic / errors / io
    "BaseChapter": (".base", "BaseChapter"),
    "BaseMetadata": (".base", "BaseMetadata"),
    "BaseComic": (".comic", "BaseComic"),
    "AniListError": (".errors", "AniListError"),
    "AniListGraphQLResponseError": (".errors", "AniListGraphQLResponseError"),
    "AniListHTTPError": (".errors", "AniListHTTPError"),
    "AniListNetworkError": (".errors", "AniListNetworkError"),
    "AniListRateLimitError": (".errors", "AniListRateLimitError"),
    "AniListResponseError": (".errors", "AniListResponseError"),
    "AniListTimeoutError": (".errors", "AniListTimeoutError"),
    "SourceResponseError": (".errors", "SourceResponseError"),
    "MD_METADATA_FILE": (".io", "MD_METADATA_FILE"),
    # jev / llm / processor / search / source_search
    "JevCache": (".jev_cache", "JevCache"),
    "OpenAICompatConfig": (".llm_matcher", "OpenAICompatConfig"),
    "call_openai_matcher": (".llm_matcher", "call_openai_matcher"),
    "ProcessConfig": (".processor", "ProcessConfig"),
    "ProcessOps": (".processor", "ProcessOps"),
    "ProcessOptionMismatchError": (".processor", "ProcessOptionMismatchError"),
    "Processor": (".processor", "Processor"),
    "SupportedProfiles": (".processor.profiles", "SupportedProfiles"),
    "all_profiles": (".processor.profiles", "all_profiles"),
    "SearchItem": (".search", "SearchItem"),
    "SearchResults": (".search", "SearchResults"),
    "search_all": (".search", "search_all"),
    "ProviderResolution": (".source_search", "ProviderResolution"),
    "SourceLink": (".source_search", "SourceLink"),
    "SourceSearchResponse": (".source_search", "SourceSearchResponse"),
    "discover_third_party_sources": (".source_search", "discover_third_party_sources"),
    "search_sources": (".source_search", "search_sources"),
    # submodules commonly imported via `from mandown import cli, api, io, sources, ...`
    "api": (".api", None),
    "cli": (".cli", None),
    "io": (".io", None),
    "jev": (".jev", None),
    "llm_matcher": (".llm_matcher", None),
    "sources": (".sources", None),
    "catalog_matching": (".catalog_matching", None),
    "source_search": (".source_search", None),
}


def __getattr__(name: str) -> Any:
    spec = _LAZY_EXPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    module = importlib.import_module(module_name, __name__)
    value = module if attr_name is None else getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_EXPORTS))
