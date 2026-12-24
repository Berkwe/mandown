# pylint: disable=invalid-name

"""
This module contains all the source modules with lazy domain-based loading.

`get_class_for(url)` imports only the matching source module instead of eagerly
loading all 16 source modules and their parser dependencies at startup.
"""

from __future__ import annotations

import importlib
from urllib.parse import urlparse

from .common_source import CommonSource

# (module_basename, tuple of host suffixes that route directly to that module)
_SOURCE_SPECS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("source_batoto", ("bato.to", "battwo.com", "dto.to", "mto.to", "wto.to")),
    ("source_delitoon_de", ("delitoon.de",)),
    ("source_delitoon_fr", ("delitoon.com",)),
    ("source_kuaikanmanhua", ("kuaikanmanhua.com",)),
    ("source_mangadex", ("mangadex.org",)),
    ("source_manganato", ("manganato.com", "chapmanganato.com", "chapmanganato.to", "readmanganato.com")),
    ("source_mangaokutr", ("mangaokutr.com.tr",)),
    ("source_mangawow", ("mangawow.org",)),
    ("source_manhwaz", ("manhwaz.com",)),
    ("source_merlinscans", ("merlinscans.org",)),
    ("source_naver", ("comic.naver.com", "m.comic.naver.com")),
    ("source_naver_series", ("series.naver.com", "m.series.naver.com")),
    ("source_readcomiconline", ("readcomiconline.li",)),
    ("source_tapas", ("tapas.io",)),
    ("source_thecomicseries", ("thecomicseries.com", "comicfury.com")),
    ("source_tortuga", ("tortugaceviri.com",)),
    ("source_trmanga", ("trmanga.com",)),
    ("source_uzaymanga", ("uzaymanga.com",)),
    ("source_webtoons", ("webtoons.com",)),
)

_LOADED_CLASSES: dict[str, type[CommonSource]] = {}
__class_list: list[type[CommonSource]] = []


def _load_source_class(module_name: str) -> type[CommonSource]:
    cls = _LOADED_CLASSES.get(module_name)
    if cls is None:
        mod = importlib.import_module(f".{module_name}", __name__)
        cls = mod.get_class()
        _LOADED_CLASSES[module_name] = cls
        if cls not in __class_list:
            __class_list.append(cls)
    return cls


def get_class_for(url: str) -> type[CommonSource]:
    """
    Return a source that matches the URL, lazily importing only the matching adapter.

    :raises ValueError: If no source matches the URL.
    """
    host = (urlparse(url).hostname or "").casefold()
    if host:
        for mod_name, domains in _SOURCE_SPECS:
            if any(host == d or host.endswith(f".{d}") for d in domains):
                cls = _load_source_class(mod_name)
                if cls.check_url(url):
                    return cls

    # Fallback: check any already-loaded classes, then remaining modules for non-standard patterns.
    for cls in __class_list:
        if cls.check_url(url):
            return cls
    for mod_name, _ in _SOURCE_SPECS:
        if mod_name not in _LOADED_CLASSES:
            cls = _load_source_class(mod_name)
            if cls.check_url(url):
                return cls
    raise ValueError("No sources found matched the URL query.")


def get_all_classes() -> list[type[CommonSource]]:
    """
    Return all source module classes, loading any not yet imported.
    """
    for mod_name, _ in _SOURCE_SPECS:
        _load_source_class(mod_name)
    return list(__class_list)
