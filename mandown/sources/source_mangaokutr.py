"""Source adapter for mangaokutr.com.tr (Manga Oku TR)."""

from .base_themes import InitMangaSource


class MangaOkuTRSource(InitMangaSource):
    name = "MangaOkuTR"
    domains = ["https://mangaokutr.com.tr"]
    base_url = "https://mangaokutr.com.tr"
    headers = {"Referer": "https://mangaokutr.com.tr/"}


def get_class() -> type[InitMangaSource]:
    return MangaOkuTRSource
