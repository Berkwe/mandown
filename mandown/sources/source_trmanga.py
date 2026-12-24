"""Source adapter for trmanga.com (TRManga)."""

from __future__ import annotations

import re
from urllib.parse import quote_plus, urljoin, urlparse

from lxml import html as lxml_html
from natsort import natsorted

from ..base import BaseChapter, BaseMetadata
from ..request_utils import USER_AGENT
from .base_source import SourceSearchResult
from .base_themes import _clean_text, _img_url, _request_with_retry, extract_chapter_number
from .common_source import CommonSource


class TRMangaSource(CommonSource):
    name = "TRManga"
    domains = ["https://trmanga.com"]
    base_url = "https://trmanga.com"
    headers = {"Referer": "https://trmanga.com/"}

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._slug = self._slug_from_url(url)
        self._series_url = f"{self.base_url}/webtoon/{self._slug}"
        self._series_html: str | None = None

    @staticmethod
    def _slug_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "webtoon":
            return parts[1]
        raise ValueError(f"Invalid TRManga URL: {url}")

    @classmethod
    def _request_headers(cls) -> dict[str, str]:
        return {"User-Agent": USER_AGENT, **cls.headers}

    def _get_series_html(self) -> str:
        if self._series_html is None:
            resp = _request_with_retry(
                self._series_url,
                headers=self._request_headers(),
                source_name=self.name,
            )
            self._series_html = resp.text
        return self._series_html

    def _fetch_metadata(self) -> BaseMetadata:
        doc = lxml_html.fromstring(self._get_series_html())
        h1_nodes = doc.xpath("//h1")
        title = _clean_text(h1_nodes[0].text_content()) if h1_nodes else self._slug

        og_desc = doc.xpath(
            '//meta[@property="og:description"]/@content | //meta[@name="description"]/@content'
        )
        description = _clean_text(str(og_desc[0])) if og_desc else ""

        og_img = doc.xpath('//meta[@property="og:image"]/@content')
        cover_art = urljoin(self._series_url, str(og_img[0]).strip()) if og_img else ""

        genres = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath('//main//a[contains(@href,"tur=") or contains(@href,"/tur/")]')
                if _clean_text(a.text_content())
                and _clean_text(a.text_content()).casefold() != "tüm türler"
            )
        )

        return BaseMetadata(
            title=title,
            authors=[],
            url=self._series_url,
            genres=genres,
            description=description,
            cover_art=cover_art,
        )

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        doc = lxml_html.fromstring(self._get_series_html())
        prefix = f"/webtoon/{self._slug}/"
        shortcut_prefixes = ("okumaya başla", "ilk bölüm", "son bölüm")
        by_url: dict[str, str] = {}

        for anchor in doc.xpath(f'//a[starts-with(@href, "{prefix}")]'):
            href = (anchor.get("href") or "").strip().split("#", 1)[0].split("?", 1)[0]
            tail = href[len(prefix) :].strip("/")
            if not tail or "/" in tail:
                continue
            full_url = urljoin(self.base_url, href)
            raw_title = _clean_text(anchor.text_content())
            is_shortcut = raw_title.casefold().startswith(shortcut_prefixes)
            existing = by_url.get(full_url)
            if existing is None or (
                existing.casefold().startswith(shortcut_prefixes) and not is_shortcut
            ):
                by_url[full_url] = raw_title

        chapters: list[BaseChapter] = []
        for ch_url, raw_title in by_url.items():
            tail = ch_url.rstrip("/").rsplit("/", 1)[-1]
            ch_num = tail if re.fullmatch(r"\d+(?:\.\d+)?", tail) else extract_chapter_number(raw_title, ch_url)
            title = raw_title
            if not title or title.casefold().startswith(shortcut_prefixes):
                title = f"Bölüm {ch_num}" if ch_num else tail
            chapters.append(BaseChapter(title, ch_url, chapter_number=ch_num))

        return natsorted(chapters, key=lambda c: (c.chapter_number or "", c.url))

    def _fetch_chapter_image_list(self, chapter: BaseChapter) -> list[str]:
        resp = _request_with_retry(
            chapter.url,
            headers=self._request_headers(),
            source_name=self.name,
        )
        doc = lxml_html.fromstring(resp.text)
        imgs: list[str] = []
        seen: set[str] = set()
        for img in doc.xpath("//img"):
            url = _img_url(img, chapter.url)
            if not url or url in seen:
                continue
            lower = url.lower()
            if ("cdn.trmanga.com/images/" in lower or f"/images/{self._slug}/" in lower) and (
                "cover" not in lower and "avatar" not in lower
            ):
                seen.add(url)
                imgs.append(url)
        return imgs

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        search_url = f"{cls.base_url}/webtoon-listesi?q={quote_plus(query.strip())}"
        resp = _request_with_retry(
            search_url,
            headers=cls._request_headers(),
            source_name=cls.name,
        )
        doc = lxml_html.fromstring(resp.text)
        seen: set[str] = set()
        results: list[SourceSearchResult] = []
        for anchor in doc.xpath('//a[starts-with(@href, "/webtoon/")]'):
            href = (anchor.get("href") or "").strip().split("#", 1)[0].split("?", 1)[0]
            if href.rstrip("/").count("/") != 2:
                continue
            full_url = urljoin(cls.base_url, href.rstrip("/"))
            if full_url in seen:
                continue
            title_nodes = anchor.xpath(".//h3/text() | .//h2/text() | @title")
            title = _clean_text(str(title_nodes[0])) if title_nodes else _clean_text(anchor.text_content())
            if not title:
                continue
            seen.add(full_url)
            cover = ""
            imgs = anchor.xpath(".//img")
            if imgs:
                cover = _img_url(imgs[0], cls.base_url)
            results.append(SourceSearchResult(title=title, url=full_url, cover_art=cover))
        return results

    @staticmethod
    def check_url(url: str) -> bool:
        return bool(re.match(r"^https?://(?:www\.)?trmanga\.com/webtoon/[^/?#]+", url, re.IGNORECASE))


def get_class() -> type[CommonSource]:
    return TRMangaSource
