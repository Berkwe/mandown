"""Source adapter for delitoon.com (Lezhin FR / Delitoon FR)."""

from .common_source import CommonSource
from .source_delitoon_de import DelitoonFRSource


def get_class() -> type[CommonSource]:
    return DelitoonFRSource
