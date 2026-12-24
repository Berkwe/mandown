"""Reusable high-performance theme base classes for WordPress manga sites.

Supports HTTP/2 connection pooling, retries, lxml.html fast parsing, and
parallel paginated chapter fetching.
"""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
from lxml import html as lxml_html
from natsort import natsorted

from ..base import BaseChapter, BaseMetadata
from ..errors import SourceResponseError
from ..request_utils import USER_AGENT, get_http_client, http_get
from .base_source import SourceSearchResult
from .common_source import CommonSource

_CHAPTER_NUM_RE = re.compile(
    r"(?:b[oö]l[uü]m|chapter|ep(?:isode)?|ch\.?)[\s\-_.:#]*(\d+(?:[.,-]\d+)?)",
    re.IGNORECASE,
)
_TRAILING_NUM_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*$")
_PAGE_NUM_RE = re.compile(r"/page/(\d+)")


def extract_chapter_number(title: str, url: str) -> str:
    """Extract a normalized numeric chapter string (e.g. '12' or '12.5') if present."""
    for text in (title, urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]):
        match = _CHAPTER_NUM_RE.search(text)
        if match:
            return match.group(1).replace(",", ".").replace("-", ".")
    tail = urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]
    match = _TRAILING_NUM_RE.search(tail) or _TRAILING_NUM_RE.search(title.strip())
    if match:
        return match.group(1).replace(",", ".")
    return ""


def _clean_text(value: str) -> str:
    return " ".join(value.split()).strip()


def _img_url(element: lxml_html.HtmlElement, base_url: str) -> str:
    for attr in ("data-src", "data-lazy-src", "data-original", "src"):
        raw = (element.get(attr) or "").strip()
        if raw and not raw.startswith("data:"):
            return urljoin(base_url, raw)
    return ""


def _request_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    method: str = "GET",
    timeout: float = 20.0,
    max_attempts: int = 3,
    source_name: str = "Source",
) -> httpx.Response:
    last_error: Exception | None = None
    for attempt in range(max_attempts):
        try:
            if method == "POST":
                response = get_http_client().post(url, headers=headers, timeout=timeout)
            else:
                response = http_get(url, headers=headers, timeout=timeout)
        except httpx.HTTPError as error:
            last_error = error
            if attempt + 1 < max_attempts:
                time.sleep(0.35 * (2**attempt))
                continue
            raise SourceResponseError(
                f"{source_name} network error: url={url}, error={error}"
            ) from error

        if (response.status_code == 429 or 500 <= response.status_code <= 599) and (
            attempt + 1 < max_attempts
        ):
            retry_after = response.headers.get("Retry-After")
            delay = (
                min(float(retry_after), 5.0)
                if retry_after and retry_after.isdigit()
                else 0.4 * (2**attempt)
            )
            time.sleep(delay)
            continue

        if response.status_code >= 400:
            raise SourceResponseError(
                f"{source_name} HTTP {response.status_code}: url={url}"
            )
        return response

    raise SourceResponseError(
        f"{source_name} request failed: url={url}, error={last_error}"
    )


class InitMangaSource(CommonSource):
    """Base adapter for WordPress `init-manga` theme sites (e.g. MangaOkuTR, MerlinScans, RagnarScans)."""

    base_url: str = ""
    series_prefix: str = "/manga/"
    max_chapter_pages_workers: int = 8

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._series_url = self._normalize_series_url(url)
        self._series_html: str | None = None

    @classmethod
    def _normalize_series_url(cls, url: str) -> str:
        parsed = urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == cls.series_prefix.strip("/"):
            return f"{cls.base_url.rstrip('/')}/{parts[0]}/{parts[1]}/"
        return url.rstrip("/") + "/"

    @classmethod
    def _request_headers(cls) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Referer": cls.base_url.rstrip("/") + "/",
            **cls.headers,
        }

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
        title = _clean_text(h1_nodes[0].text_content()) if h1_nodes else ""
        if not title:
            og = doc.xpath('//meta[@property="og:title"]/@content')
            title = _clean_text(str(og[0]).split(" - ")[0]) if og else self._series_url

        authors = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath(
                    '//a[contains(@href,"/author/") or contains(@href,"/yazar/") '
                    'or contains(@href,"/manga-author/")]'
                )
                if _clean_text(a.text_content())
            )
        )
        genres = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath(
                    '//a[contains(@href,"/genre/") or contains(@href,"/tur/") '
                    'or contains(@href,"/manga-genre/")]'
                )
                if _clean_text(a.text_content())
            )
        )

        desc_nodes = doc.xpath(
            '//div[contains(@class,"manga-description") or contains(@class,"synopsis") '
            'or contains(@class,"summary")]'
        )
        description = _clean_text(desc_nodes[0].text_content()) if desc_nodes else ""
        if not description:
            meta_desc = doc.xpath('//meta[@name="description"]/@content')
            description = _clean_text(str(meta_desc[0])) if meta_desc else ""

        cover_art = ""
        og_img = doc.xpath('//meta[@property="og:image"]/@content')
        if og_img:
            cover_art = urljoin(self._series_url, str(og_img[0]).strip())
        if not cover_art:
            for img in doc.xpath('//img[contains(@class,"image-3-4")]'):
                cls_attr = img.get("class") or ""
                if "fallback-cover" in cls_attr or "logo" in cls_attr.lower():
                    continue
                candidate = _img_url(img, self._series_url)
                if candidate:
                    cover_art = candidate
                    break

        return BaseMetadata(
            title=title,
            authors=authors,
            url=self._series_url,
            genres=genres,
            description=description,
            cover_art=cover_art,
        )

    def _parse_chapters_from_doc(self, doc: lxml_html.HtmlElement) -> list[tuple[str, str]]:
        series_prefix = self._series_url.rstrip("/") + "/"
        container = doc.xpath('//*[@id="chapter-list"]')
        scope = container[0] if container else doc
        found: list[tuple[str, str]] = []
        for anchor in scope.xpath(".//a[@href]"):
            href = (anchor.get("href") or "").strip()
            if not href or href.startswith("#") or "/page/" in href or "?rev=" in href:
                continue
            full_url = urljoin(self._series_url, href).split("#", 1)[0]
            if not full_url.startswith(series_prefix):
                continue
            remainder = full_url[len(series_prefix) :].strip("/")
            if not remainder or "/" in remainder:
                continue
            raw_title = _clean_text(anchor.text_content())
            found.append((full_url, raw_title))
        return found

    @staticmethod
    def _clean_chapter_title(raw_title: str, chapter_num: str) -> str:
        # Strip noisy shortcut labels ("Başla", "Oku", "Okuyun") and trailing date/view metadata.
        lower = raw_title.casefold()
        if not raw_title or lower in {"oku", "okuyun", "başla", "basla", "ilk bölüm", "son bölüm"}:
            return f"Bölüm {chapter_num}" if chapter_num else "Bölüm"
        if chapter_num:
            return f"Bölüm {chapter_num}"
        return raw_title

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        first_doc = lxml_html.fromstring(self._get_series_html())
        raw_items = list(self._parse_chapters_from_doc(first_doc))

        # Detect paginated chapter list (/bolum/page/2/ .. /bolum/page/N/)
        page_urls = first_doc.xpath('//*[@id="chapter-list"]//a[contains(@href,"/page/")]/@href')
        page_nums: list[int] = []
        template_base: str | None = None
        for href in page_urls:
            full = urljoin(self._series_url, str(href)).split("#", 1)[0]
            m = _PAGE_NUM_RE.search(full)
            if m:
                page_nums.append(int(m.group(1)))
                if template_base is None:
                    template_base = _PAGE_NUM_RE.sub("/page/{page}", full)

        max_page = max(page_nums) if page_nums else 1
        if max_page > 1 and template_base is not None:
            headers = self._request_headers()

            def _fetch_page(page_no: int) -> list[tuple[str, str]]:
                page_url = template_base.format(page=page_no)
                resp = _request_with_retry(page_url, headers=headers, source_name=self.name)
                return self._parse_chapters_from_doc(lxml_html.fromstring(resp.text))

            remaining = list(range(2, max_page + 1))
            workers = min(self.max_chapter_pages_workers, len(remaining))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for page_items in pool.map(_fetch_page, remaining):
                    raw_items.extend(page_items)

        # Deduplicate by canonical URL, preferring descriptive titles over shortcut labels.
        by_url: dict[str, str] = {}
        shortcut_labels = {"oku", "okuyun", "başla", "basla", "ilk bölüm", "son bölüm"}
        for ch_url, ch_title in raw_items:
            norm_url = ch_url.rstrip("/") + "/"
            existing = by_url.get(norm_url)
            if existing is None or (
                existing.casefold() in shortcut_labels and ch_title.casefold() not in shortcut_labels
            ):
                by_url[norm_url] = ch_title

        chapters: list[BaseChapter] = []
        for ch_url, raw_title in by_url.items():
            num = extract_chapter_number(raw_title, ch_url)
            clean_title = self._clean_chapter_title(raw_title, num)
            chapters.append(BaseChapter(clean_title, ch_url, chapter_number=num))

        return natsorted(
            chapters,
            key=lambda c: (c.chapter_number or "", c.url),
        )

    def _fetch_chapter_image_list(self, chapter: BaseChapter) -> list[str]:
        resp = _request_with_retry(
            chapter.url,
            headers=self._request_headers(),
            source_name=self.name,
        )
        doc = lxml_html.fromstring(resp.text)
        imgs: list[str] = []
        for img in doc.xpath('//div[@id="chapter-content"]//img'):
            url = _img_url(img, chapter.url)
            if url and "logo" not in url.lower() and "avatar" not in url.lower():
                imgs.append(url)
        return imgs

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        search_url = f"{cls.base_url.rstrip('/')}/?s={quote_plus(query.strip())}"
        resp = _request_with_retry(
            search_url,
            headers=cls._request_headers(),
            source_name=cls.name,
        )
        doc = lxml_html.fromstring(resp.text)
        host = urlparse(cls.base_url).netloc.casefold()
        prefix = cls.series_prefix.strip("/")
        seen: set[str] = set()
        results: list[SourceSearchResult] = []

        scope_nodes = doc.xpath("//main")
        scope = scope_nodes[0] if scope_nodes else doc
        for anchor in scope.xpath(f'.//a[contains(@href, "/{prefix}/")]'):
            href = (anchor.get("href") or "").strip()
            if not href or "#" in href:
                continue
            full = urljoin(cls.base_url, href)
            parsed = urlparse(full)
            if parsed.netloc.casefold() != host:
                continue
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) != 2 or parts[0] != prefix:
                continue
            canon = f"{cls.base_url.rstrip('/')}/{parts[0]}/{parts[1]}/"
            title = _clean_text(anchor.text_content()) or _clean_text(anchor.get("title") or "")
            if not title or canon in seen:
                continue
            seen.add(canon)
            cover = ""
            parent_imgs = anchor.xpath("./ancestor::*[self::article or self::div][1]//img")
            for im in parent_imgs:
                cand = _img_url(im, cls.base_url)
                if cand and "logo" not in cand.lower():
                    cover = cand
                    break
            results.append(SourceSearchResult(title=title, url=canon, cover_art=cover))
        return results

    @classmethod
    def check_url(cls, url: str) -> bool:
        host = re.escape(urlparse(cls.base_url).netloc)
        prefix = re.escape(cls.series_prefix.strip("/"))
        return bool(re.match(rf"^https?://(?:www\.)?{host}/{prefix}/[^/?#]+", url, re.IGNORECASE))


class MadaraSource(CommonSource):
    """Base adapter for WordPress `Madara` theme sites (e.g. Tortuga Çeviri, MangaWOW)."""

    base_url: str = ""
    series_prefix: str = "/manga/"

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._series_url = self._normalize_series_url(url)
        self._series_html: str | None = None

    @classmethod
    def _normalize_series_url(cls, url: str) -> str:
        parsed = urlparse(url)
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] == cls.series_prefix.strip("/"):
            return f"{cls.base_url.rstrip('/')}/{parts[0]}/{parts[1]}/"
        return url.rstrip("/") + "/"

    @classmethod
    def _request_headers(cls) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Referer": cls.base_url.rstrip("/") + "/",
            **cls.headers,
        }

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
        title_nodes = doc.xpath('//div[contains(@class,"post-title")]//h1 | //h1')
        title = ""
        if title_nodes:
            # Remove badge spans like HOT/NEW without mutating anything shared
            h1 = title_nodes[0]
            badge_texts = {_clean_text(s.text_content()) for s in h1.xpath(".//span")}
            full_text = _clean_text(h1.text_content())
            for badge in badge_texts:
                if badge and full_text.startswith(badge + " "):
                    full_text = full_text[len(badge) :].strip()
            title = full_text
        if not title:
            title = self._series_url

        authors = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath(
                    '//div[contains(@class,"author-content")]//a | '
                    '//div[contains(@class,"artist-content")]//a'
                )
                if _clean_text(a.text_content())
            )
        )
        genres = list(
            dict.fromkeys(
                _clean_text(a.text_content())
                for a in doc.xpath('//div[contains(@class,"genres-content")]//a')
                if _clean_text(a.text_content())
            )
        )
        desc_nodes = doc.xpath('//div[contains(@class,"summary__content")]')
        description = _clean_text(desc_nodes[0].text_content()) if desc_nodes else ""
        if not description:
            meta_desc = doc.xpath('//meta[@name="description"]/@content')
            description = _clean_text(str(meta_desc[0])) if meta_desc else ""

        cover_art = ""
        og_img = doc.xpath('//meta[@property="og:image"]/@content')
        if og_img:
            cover_art = urljoin(self._series_url, str(og_img[0]).strip())
        if not cover_art:
            for img in doc.xpath('//div[contains(@class,"summary_image")]//img'):
                cand = _img_url(img, self._series_url)
                if cand:
                    cover_art = cand
                    break

        return BaseMetadata(
            title=title,
            authors=authors,
            url=self._series_url,
            genres=genres,
            description=description,
            cover_art=cover_art,
        )

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        doc = lxml_html.fromstring(self._get_series_html())
        anchors = doc.xpath('//li[contains(@class,"wp-manga-chapter")]//a[@href]')
        if not anchors:
            ajax_url = self._series_url.rstrip("/") + "/ajax/chapters/"
            ajax_headers = {**self._request_headers(), "X-Requested-With": "XMLHttpRequest"}
            resp = _request_with_retry(
                ajax_url,
                headers=ajax_headers,
                method="POST",
                source_name=self.name,
            )
            if resp.text.strip():
                anchors = lxml_html.fromstring(resp.text).xpath(
                    '//li[contains(@class,"wp-manga-chapter")]//a[@href]'
                )

        seen: set[str] = set()
        chapters: list[BaseChapter] = []
        for anchor in anchors:
            href = (anchor.get("href") or "").strip()
            if not href or href.startswith("#"):
                continue
            ch_url = urljoin(self._series_url, href).split("#", 1)[0]
            if ch_url in seen:
                continue
            seen.add(ch_url)
            ch_title = _clean_text(anchor.text_content()) or ch_url.rstrip("/").rsplit("/", 1)[-1]
            ch_num = extract_chapter_number(ch_title, ch_url)
            chapters.append(BaseChapter(ch_title, ch_url, chapter_number=ch_num))

        chapters.reverse()
        return chapters

    def _fetch_chapter_image_list(self, chapter: BaseChapter) -> list[str]:
        resp = _request_with_retry(
            chapter.url,
            headers=self._request_headers(),
            source_name=self.name,
        )
        doc = lxml_html.fromstring(resp.text)
        imgs: list[str] = []
        for img in doc.xpath('//div[contains(@class,"reading-content")]//img'):
            url = _img_url(img, chapter.url)
            if url and "logo" not in url.lower():
                imgs.append(url)
        return imgs

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        search_url = (
            f"{cls.base_url.rstrip('/')}/?s={quote_plus(query.strip())}&post_type=wp-manga"
        )
        resp = _request_with_retry(
            search_url,
            headers=cls._request_headers(),
            source_name=cls.name,
        )
        doc = lxml_html.fromstring(resp.text)
        seen: set[str] = set()
        results: list[SourceSearchResult] = []
        for card in doc.xpath('//div[contains(@class,"c-tabs-item__content")]'):
            title_links = card.xpath('.//div[contains(@class,"post-title")]//a[@href]')
            if not title_links:
                continue
            href = urljoin(cls.base_url, (title_links[0].get("href") or "").strip())
            title = _clean_text(title_links[0].text_content())
            if not href or not title or href in seen:
                continue
            seen.add(href)
            authors = tuple(
                dict.fromkeys(
                    _clean_text(a.text_content())
                    for a in card.xpath('.//div[contains(@class,"mg_author")]//a')
                    if _clean_text(a.text_content())
                )
            )
            cover = ""
            thumb_imgs = card.xpath('.//div[contains(@class,"tab-thumb")]//img')
            if thumb_imgs:
                cover = _img_url(thumb_imgs[0], cls.base_url)
            results.append(
                SourceSearchResult(title=title, url=href, authors=authors, cover_art=cover)
            )
        return results

    @classmethod
    def check_url(cls, url: str) -> bool:
        host = re.escape(urlparse(cls.base_url).netloc)
        prefix = re.escape(cls.series_prefix.strip("/"))
        return bool(re.match(rf"^https?://(?:www\.)?{host}/{prefix}/[^/?#]+", url, re.IGNORECASE))
