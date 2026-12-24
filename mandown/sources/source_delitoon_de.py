"""Source adapters for Lezhin/Balcony-powered Delitoon sites (delitoon.de, delitoon.com)."""

from __future__ import annotations

import re
from urllib.parse import quote_plus, urlparse

from ..base import BaseChapter, BaseMetadata
from ..errors import SourceResponseError
from ..request_utils import USER_AGENT
from .base_source import SourceSearchResult
from .base_themes import _request_with_retry
from .common_source import CommonSource


class BalconySource(CommonSource):
    base_url: str = ""
    balcony_id: str = ""

    def __init__(self, url: str) -> None:
        super().__init__(url)
        self._alias = self._alias_from_url(url)
        self._series_url = f"{self.base_url.rstrip('/')}/detail/{self._alias}"
        self._content_data: dict | None = None

    @staticmethod
    def _alias_from_url(url: str) -> str:
        parts = [p for p in urlparse(url).path.split("/") if p]
        if len(parts) >= 2 and parts[0] == "detail":
            return parts[1]
        raise ValueError(f"Invalid Delitoon URL: {url}")

    @classmethod
    def _api_headers(cls) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Referer": cls.base_url.rstrip("/") + "/",
            "X-Balcony-Id": cls.balcony_id,
            "Accept": "application/json",
        }

    def _get_content_data(self) -> dict:
        if self._content_data is None:
            api_url = f"{self.base_url.rstrip('/')}/api/balcony-api-v2/contents/{self._alias}"
            resp = _request_with_retry(
                api_url,
                headers=self._api_headers(),
                source_name=self.name,
            )
            payload = resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise SourceResponseError(
                    f"{self.name} response error: url={api_url}, reason=missing data object"
                )
            self._content_data = data
        return self._content_data

    def _fetch_metadata(self) -> BaseMetadata:
        data = self._get_content_data()
        title = str(data.get("title") or self._alias)
        description = str(data.get("synopsis") or "").strip()
        creators = [
            str(c.get("name")).strip()
            for c in (data.get("creators") or [])
            if isinstance(c, dict) and c.get("name")
        ]
        genres = [
            str(g.get("name") if isinstance(g, dict) else g).strip()
            for g in (data.get("genres") or data.get("tags") or [])
            if (g.get("name") if isinstance(g, dict) else g)
        ]
        cover_art = ""
        thumbs = data.get("thumbnails")
        if isinstance(thumbs, list) and thumbs:
            first = thumbs[0]
            cover_art = str(first.get("imagePath") if isinstance(first, dict) else first)
        elif isinstance(data.get("thumbnail"), str):
            cover_art = data["thumbnail"]

        return BaseMetadata(
            title=title,
            authors=list(dict.fromkeys(creators)),
            url=self._series_url,
            genres=list(dict.fromkeys(genres)),
            description=description,
            cover_art=cover_art,
        )

    def _fetch_chapter_list(self) -> list[BaseChapter]:
        data = self._get_content_data()
        episodes = data.get("episodes") or []
        chapters: list[BaseChapter] = []
        for idx, ep in enumerate(episodes, start=1):
            if not isinstance(ep, dict):
                continue
            # Only include publicly accessible free episodes (no login/coin paywall).
            if ep.get("isLogin") is True:
                continue
            rent_coin = ep.get("rentCoin", 0) or 0
            poss_coin = ep.get("possessionCoin", 0) or 0
            if rent_coin > 0 or poss_coin > 0:
                continue
            alias = ep.get("alias")
            if not alias:
                continue
            title = str(ep.get("title") or f"Episode {idx}").strip()
            sub = str(ep.get("subTitle") or "").strip()
            if sub:
                title = f"{title} - {sub}"
            ep_url = f"{self.base_url.rstrip('/')}/detail/{self._alias}/{alias}"
            chapters.append(BaseChapter(title, ep_url, chapter_number=str(idx)))
        return chapters

    def _fetch_chapter_image_list(self, chapter: BaseChapter) -> list[str]:
        ep_alias = urlparse(chapter.url).path.rstrip("/").rsplit("/", 1)[-1]
        api_url = (
            f"{self.base_url.rstrip('/')}/api/balcony-api-v2/contents/viewer/"
            f"{self._alias}/{ep_alias}"
        )
        resp = _request_with_retry(
            api_url,
            headers=self._api_headers(),
            source_name=self.name,
        )
        payload = resp.json()
        vdata = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(vdata, dict):
            return []
        images = vdata.get("images") or []
        urls: list[str] = []
        for item in images:
            if isinstance(item, dict) and item.get("imagePath"):
                urls.append(str(item["imagePath"]))
            elif isinstance(item, str):
                urls.append(item)
        return urls

    @classmethod
    def search_catalog(cls, query: str) -> list[SourceSearchResult]:
        api_url = (
            f"{cls.base_url.rstrip('/')}/api/balcony-api-v2/search/all"
            f"?searchText={quote_plus(query.strip())}&isCheckDevice=true"
        )
        resp = _request_with_retry(
            api_url,
            headers=cls._api_headers(),
            source_name=cls.name,
        )
        payload = resp.json()
        contents = (
            payload.get("data", {}).get("contents", [])
            if isinstance(payload, dict) and isinstance(payload.get("data"), dict)
            else []
        )
        results: list[SourceSearchResult] = []
        for item in contents:
            if not isinstance(item, dict) or not item.get("alias"):
                continue
            alias = str(item["alias"])
            title = str(item.get("title") or alias).strip()
            cover = ""
            thumbs = item.get("thumbnails")
            if isinstance(thumbs, list) and thumbs:
                first = thumbs[0]
                cover = str(first.get("imagePath") if isinstance(first, dict) else first)
            results.append(
                SourceSearchResult(
                    title=title,
                    url=f"{cls.base_url.rstrip('/')}/detail/{alias}",
                    cover_art=cover,
                )
            )
        return results

    @classmethod
    def check_url(cls, url: str) -> bool:
        host = re.escape(urlparse(cls.base_url).netloc.removeprefix("www."))
        return bool(re.match(rf"^https?://(?:www\.)?{host}/detail/[^/?#]+", url, re.IGNORECASE))


class DelitoonDESource(BalconySource):
    name = "Delitoon DE"
    domains = ["https://www.delitoon.de"]
    base_url = "https://www.delitoon.de"
    balcony_id = "DELITOON_DE"
    headers = {"Referer": "https://www.delitoon.de/"}


class DelitoonFRSource(BalconySource):
    name = "Delitoon FR"
    domains = ["https://www.delitoon.com"]
    base_url = "https://www.delitoon.com"
    balcony_id = "DELITOON_COM"
    headers = {"Referer": "https://www.delitoon.com/"}


def get_class() -> type[CommonSource]:
    return DelitoonDESource
