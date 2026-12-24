"""Source adapter for merlinscans.org (MerlinScans)."""

from .base_themes import InitMangaSource


class MerlinScansSource(InitMangaSource):
    name = "MerlinScans"
    domains = ["https://merlinscans.org"]
    base_url = "https://merlinscans.org"
    headers = {"Referer": "https://merlinscans.org/"}


def get_class() -> type[InitMangaSource]:
    return MerlinScansSource
