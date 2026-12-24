"""Source adapter for tapas.io (Tapas Web Comics — public/free episodes)."""

from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus, urljoin, urlparse

from lxml import html as lxml_html

from ..base import BaseChapter, BaseMetadata
from ..errors import SourceResponseError
from ..request_utils import USER_AGENT
from .base_source import SourceSearchResult
from .base_themes import _clean_text, _img_url, _request_with_retry
from .common_source import CommonSource

_SERIES_ID_RE = re.compile(r'tapastic://series/(\d+)|series_id["\']?\s*[:=]\s*["\']?(\d+)')


class TapasSource(CommonSource):
    name = "Tapas"
    domains = ["https://tapas.io"]
    base_url = "https://tapas.io"
    headers = {"Referer": "https://tapas.io/"}
    max_page_workers = 8

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._series_url = self._normalize_series_url(url)
        self._series_html: str | None = None
        self._series_id: str | None = None

    @classmethod
    def _normalize_series_url(cls, url: str) -> str:
        parsed = urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "series":
            return f"{cls.base_url}/series/{parts[1]}/info"
        return url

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

    def _get_series_id(self) -> str:
        if self._series_id is None:
            html_text = self._get_series_html()
            match = _SERIES_ID_RE.search(html_text)
            if not match:
                raise SourceResponseError(
                    f"Tapas response error: url={self._series_url}, reason=missing series_id"
                )
            self._series_id = match.group(1) or match.group(2)
        return self._series_id

    def _fetch_metadata(self) -> BaseMetadata:
        doc = lxml_html.fromstring(self._get_series_html())
        title_nodes = doc.xpath('//div[contains(@class,"info__header")]//a[contains(@class,"title")]')
        title = _clean_text(title_nodes[0].text_content()) if title_nodes else ""
        if not title:
            og_title = doc.xpath('//meta[@property="og:title"]/@content')
            if og_title:
                raw = _clean_text(str(og_title[0]))
                raw = re.sub(r"^Read\s+", "", raw)
                raw = re.sub(r"\s*\|\s*Tapas.*$", "", raw)
                title = raw
        if not title:
            title = self._series_url

        authors = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath('//a[contains(@class,"name") and contains(@href,"/")]')
                if _clean_text(a.text_content())
            )
        )
        genres = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath('//a[contains(@class,"genre-btn")]')
                if _clean_text(a.text_content())
            )
        )
        desc_nodes = doc.xpath('//span[contains(@class,"description__body")]')
        description = _clean_text(desc_nodes[0].text_content()) if desc_nodes else ""
        if not description:
            og_desc = doc.xpath('//meta[@property="og:description"]/@content')
            description = _clean_text(str(og_desc[0])) if og_desc else ""

        og_img = doc.xpath('//meta[@property="og:image"]/@content')
        cover_art = urljoin(self.base_url, str(og_img[0]).strip()) if og_img else ""

        return BaseMetadata(
            title=title,
            authors=authors,
            url=self._series_url,
            genres=genres,
            description=description,
            cover_art=cover_art,
        )

    def _fetch_episodes_page(self, series_id: str, page: int) -> tuple[list[BaseChapter], dict]:
        api_url = f"{self.base_url}/series/{series_id}/episodes?page={page}&sort=OLDEST&large=true"
        resp = _request_with_retry(
            api_url,
            headers={**self._request_headers(), "Accept": "application/json"},
            source_name=self.name,
        )
        try:
            payload = resp.json()
        except ValueError as err:
            raise SourceResponseError(
                f"Tapas response error: url={api_url}, reason=invalid JSON: {err}"
            ) from err

        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict):
            raise SourceResponseError(
                f"Tapas response error: url={api_url}, reason=missing data object"
            )
        body = data.get("body") or ""
        pagination = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
        if not body.strip():
            return [], pagination

        doc = lxml_html.fromstring(body)
        unlocked: list[BaseChapter] = []
        for item in doc.xpath('//li[contains(@class,"episode-list__item")]'):
            # Skip paywalled/locked episodes cleanly; only expose publicly accessible free chapters.
            if item.xpath('.//*[contains(@class,"thumb-overlay--locked") or contains(@class,"sp-ico-lock")]'):
                continue
            links = item.xpath(".//a[@href]")
            if not links:
                continue
            anchor = links[0]
            href = (anchor.get("href") or "").strip()
            if not href:
                continue
            ep_url = urljoin(self.base_url, href)
            scene = (anchor.get("data-scene-number") or "").strip()
            title_parts = [
                _clean_text(x.text_content())
                for x in item.xpath('.//p[contains(@class,"scene")] | .//a[contains(@class,"info__title")] | .//span[contains(@class,"title__body")]')
                if _clean_text(x.text_content())
            ]
            if not title_parts:
                img_alt = item.xpath(".//img/@alt")
                title = _clean_text(str(img_alt[0])) if img_alt else (f"Episode {scene}" if scene else ep_url)
            else:
                title = " - ".join(dict.fromkeys(title_parts))
            unlocked.append(BaseChapter(title, ep_url, chapter_number=scene))
        return unlocked, pagination

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        series_id = self._get_series_id()
        first_chapters, pagination = self._fetch_episodes_page(series_id, 1)
        chapters = list(first_chapters)

        has_next = bool(pagination.get("has_next"))
        total = pagination.get("total")
        limit = pagination.get("limit") or 20
        if has_next and isinstance(total, int) and isinstance(limit, int) and limit > 0:
            total_pages = math.ceil(total / limit)
            # If page 1 already contained locked episodes, free episodes are finished on early pages;
            # still check remaining pages in parallel when all page-1 items were unlocked.
            if len(first_chapters) >= limit and total_pages > 1:
                pages = list(range(2, total_pages + 1))
                workers = min(self.max_page_workers, len(pages))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    for page_chaps, _ in pool.map(
                        lambda p: self._fetch_episodes_page(series_id, p), pages
                    ):
                        chapters.extend(page_chaps)
        return chapters

    def _fetch_chapter_image_list(self, chapter: BaseChapter) -> list[str]:
        resp = _request_with_retry(
            chapter.url,
            headers=self._request_headers(),
            source_name=self.name,
        )
        doc = lxml_html.fromstring(resp.text)
        imgs: list[str] = []
        for img in doc.xpath('//img[contains(@class,"content__img")]'):
            url = _img_url(img, chapter.url)
            if url:
                imgs.append(url)
        return imgs

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        search_url = f"{cls.base_url}/search?q={quote_plus(query.strip())}&t=COMICS"
        resp = _request_with_retry(
            search_url,
            headers=cls._request_headers(),
            source_name=cls.name,
        )
        doc = lxml_html.fromstring(resp.text)
        seen: set[str] = set()
        results: list[SourceSearchResult] = []
        for anchor in doc.xpath('//a[contains(@href,"/series/")]'):
            href = (anchor.get("href") or "").strip().split("?", 1)[0].split("#", 1)[0]
            parts = [p for p in urlparse(urljoin(cls.base_url, href)).path.split("/") if p]
            if len(parts) < 2 or parts[0] != "series":
                continue
            canon = f"{cls.base_url}/series/{parts[1]}/info"
            title = _clean_text(anchor.text_content())
            if not title or canon in seen:
                continue
            seen.add(canon)
            cover = ""
            parent_imgs = anchor.xpath("./ancestor::*[self::li or self::div][1]//img")
            for im in parent_imgs:
                cand = _img_url(im, cls.base_url)
                if cand:
                    cover = cand
                    break
            results.append(SourceSearchResult(title=title, url=canon, cover_art=cover))
        return results

    @staticmethod
    def check_url(url: str) -> bool:
        return bool(re.match(r"^https?://(?:www\.|m\.)?tapas\.io/series/[^/?#]+", url, re.IGNORECASE))


def get_class() -> type[CommonSource]:
    return TapasSource
