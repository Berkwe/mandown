"""Source adapter for mangawow.org (MangaWOW)."""

from .base_themes import MadaraSource


class MangaWowSource(MadaraSource):
    name = "MangaWOW"
    domains = ["https://mangawow.org"]
    base_url = "https://mangawow.org"
    headers = {"Referer": "https://mangawow.org/"}


def get_class() -> type[MadaraSource]:
    return MangaWowSource
