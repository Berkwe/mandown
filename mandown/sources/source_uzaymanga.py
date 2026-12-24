"""Source adapter for uzaymanga.com (UzayManga)."""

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


class UzayMangaSource(CommonSource):
    name = "UzayManga"
    domains = ["https://uzaymanga.com"]
    base_url = "https://uzaymanga.com"
    headers = {"Referer": "https://uzaymanga.com/"}

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._slug = self._slug_from_url(url)
        self._series_url = f"{self.base_url}/manga/{self._slug}"
        self._series_html: str | None = None

    @staticmethod
    def _slug_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "manga":
            return parts[1]
        raise ValueError(f"Invalid UzayManga URL: {url}")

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

        meta_desc = doc.xpath('//meta[@name="description"]/@content')
        description = _clean_text(str(meta_desc[0])) if meta_desc else ""

        cover_art = ""
        for img in doc.xpath('//img[contains(@src,"/upload/thumbnail/") or contains(@data-src,"/upload/thumbnail/")]'):
            cand = _img_url(img, self._series_url)
            if cand:
                cover_art = cand
                break
        if not cover_art:
            og_img = doc.xpath('//meta[@property="og:image"]/@content')
            if og_img:
                raw_og = str(og_img[0]).strip().replace("uzaymanga.comthumbnail/", "uzaymanga.com/upload/thumbnail/")
                cover_art = urljoin(self._series_url, raw_og)

        return BaseMetadata(
            title=title,
            authors=[],
            url=self._series_url,
            genres=[],
            description=description,
            cover_art=cover_art,
        )

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        doc = lxml_html.fromstring(self._get_series_html())
        prefix = f"/manga/{self._slug}/"
        shortcut_prefixes = ("ilk bölüm", "en son bölüm", "okumaya başla")
        by_url: dict[str, str] = {}

        for anchor in doc.xpath(f'//a[contains(@href, "{prefix}")]'):
            href = (anchor.get("href") or "").strip().split("#", 1)[0].split("?", 1)[0]
            parsed = urlparse(urljoin(self.base_url, href))
            if parsed.netloc.casefold() != "uzaymanga.com":
                continue
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) != 3 or parts[0] != "manga" or parts[1] != self._slug:
                continue
            full_url = f"{self.base_url}/manga/{self._slug}/{parts[2]}"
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
            m = re.match(r"^(\d+(?:\.\d+)?)", tail)
            ch_num = m.group(1) if m else extract_chapter_number(raw_title, ch_url)
            title = f"Bölüm {ch_num}" if ch_num else (raw_title or tail)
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
        for img in doc.xpath("//main//img"):
            url = _img_url(img, chapter.url)
            if not url or url in seen:
                continue
            lower = url.lower()
            if "/_manga/" in lower or ("cdn-" in lower and "thumbnail" not in lower and "logo" not in lower):
                seen.add(url)
                imgs.append(url)
        return imgs

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        search_url = f"{cls.base_url}/manga?search={quote_plus(query.strip())}"
        resp = _request_with_retry(
            search_url,
            headers=cls._request_headers(),
            source_name=cls.name,
        )
        doc = lxml_html.fromstring(resp.text)
        seen: set[str] = set()
        results: list[SourceSearchResult] = []
        for anchor in doc.xpath('//a[starts-with(@href, "/manga/")]'):
            href = (anchor.get("href") or "").strip().split("#", 1)[0].split("?", 1)[0]
            if href.rstrip("/").count("/") != 2:
                continue
            full_url = urljoin(cls.base_url, href.rstrip("/"))
            if full_url in seen:
                continue
            title = _clean_text(anchor.text_content()) or _clean_text(anchor.get("title") or "")
            if not title:
                continue
            seen.add(full_url)
            cover = ""
            imgs = anchor.xpath(".//img") or anchor.xpath("./ancestor::*[self::div or self::article][1]//img")
            for im in imgs:
                cand = _img_url(im, cls.base_url)
                if cand and "logo" not in cand.lower():
                    cover = cand
                    break
            results.append(SourceSearchResult(title=title, url=full_url, cover_art=cover))
        return results

    @staticmethod
    def check_url(url: str) -> bool:
        return bool(re.match(r"^https?://(?:www\.)?uzaymanga\.com/manga/[^/?#]+", url, re.IGNORECASE))


def get_class() -> type[CommonSource]:
    return UzayMangaSource
