"""Source adapter for tortugaceviri.com (Tortuga Çeviri)."""

from .base_themes import MadaraSource


class TortugaCeviriSource(MadaraSource):
    name = "Tortuga Çeviri"
    domains = ["https://tortugaceviri.com"]
    base_url = "https://tortugaceviri.com"
    headers = {"Referer": "https://tortugaceviri.com/"}


def get_class() -> type[MadaraSource]:
    return TortugaCeviriSource
