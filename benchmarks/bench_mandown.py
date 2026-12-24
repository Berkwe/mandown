"""Benchmark suite for Mandown-v2: search, chapter fetching, and downloading.

Measures both deterministic local mock downloads and live Webtoons / MangaDex / AniList flows.
"""

from __future__ import annotations

import asyncio
import http.server
import io as pyio
import json
import socketserver
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image

import mandown
from mandown import AniListClient, io
from mandown.catalog_search import mangadex as mangadex_search

WEBTOONS_BATMAN_URL = (
    "https://www.webtoons.com/en/slice-of-life/batman-wayne-family-adventures/list?title_no=3180"
)
WEBTOONS_ORV_URL = "https://www.webtoons.com/en/action/omniscient-reader/list?title_no=2154"
MANGADEX_EMINENCE_URL = "https://mangadex.org/title/77bee52c-d2d6-44ad-a33a-1734c1fe696a"
MANGADEX_BERSERK_URL = "https://mangadex.org/title/801513ba-a712-498c-8f57-cae55b38cc92"


def _make_sample_jpeg(width: int = 800, height: int = 2400) -> bytes:
    buf = pyio.BytesIO()
    img = Image.new("RGB", (width, height), (45, 90, 140))
    # Add some horizontal bands so JPEG compression size is realistic (~80-120KB)
    pixels = img.load()
    for y in range(0, height, 4):
        color = ((y * 7) % 256, (y * 13) % 256, (y * 29) % 256)
        for x in range(width):
            pixels[x, y] = color
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


def bench_local_mock(num_images: int = 30, threads: int = 4) -> dict[str, float]:
    payload = _make_sample_jpeg(800, 2400)
    payload_mb = (len(payload) * num_images) / (1024 * 1024)

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            # Simulate realistic 25ms CDN latency per image
            time.sleep(0.025)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = _ThreadedHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        urls = [f"http://127.0.0.1:{port}/img_{i:04d}.jpg" for i in range(num_images)]

        # 1. Raw image download across 3 chapters (10 imgs each) to capture per-chapter pool overhead
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.perf_counter()
            for ch in range(3):
                ch_dir = Path(tmp) / f"ch_{ch}"
                chunk = urls[ch * 10 : (ch + 1) * 10]
                for _ in io.download_images(chunk, ch_dir, threads=threads):
                    pass
            raw_sec = time.perf_counter() - t0

        # 2. Panel splitting download (2 chapters, 8 imgs each)
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.perf_counter()
            for ch in range(2):
                ch_dir = Path(tmp) / f"panel_ch_{ch}"
                chunk = urls[ch * 8 : (ch + 1) * 8]
                for _ in io.download_images_as_panels(
                    chunk,
                    ch_dir,
                    threads=threads,
                    panel_size=(1280, 800),
                    image_format="jpg",
                ):
                    pass
            panel_sec = time.perf_counter() - t0

        return {
            "mock_3ch_30imgs_raw_sec": round(raw_sec, 3),
            "mock_raw_imgs_per_sec": round(num_images / raw_sec, 2),
            "mock_payload_mb": round(payload_mb, 2),
            "mock_2ch_16imgs_panels_sec": round(panel_sec, 3),
        }
    finally:
        server.shutdown()
        server.server_close()


async def bench_search() -> dict[str, object]:
    results: dict[str, object] = {}

    # AniList search (2 sequential queries over shared client)
    t0 = time.perf_counter()
    async with AniListClient() as client:
        r1 = await client.search_manga("Solo Leveling", include_external_links=True)
        r2 = await client.search_manga("Kaguya", include_external_links=True)
    results["anilist_2_searches_sec"] = round(time.perf_counter() - t0, 3)
    results["anilist_counts"] = [len(r1.items), len(r2.items)]

    # MangaDex catalog search
    t0 = time.perf_counter()
    try:
        md_res = mangadex_search.search("Kaguya")
        results["mangadex_search_sec"] = round(time.perf_counter() - t0, 3)
        results["mangadex_search_count"] = len(md_res)
    except Exception as exc:
        results["mangadex_search_sec"] = round(time.perf_counter() - t0, 3)
        results["mangadex_search_error"] = f"{type(exc).__name__}: {exc}"

    return results


def bench_live_webtoons() -> dict[str, object]:
    results: dict[str, object] = {}
    t0 = time.perf_counter()
    comic = mandown.query(WEBTOONS_BATMAN_URL)
    results["webtoons_query_sec"] = round(time.perf_counter() - t0, 3)
    results["webtoons_chapter_count"] = len(comic.chapters)

    # Fetch image URLs for first 5 chapters (sequential vs parallel)
    t0 = time.perf_counter()
    img_counts = []
    for ch in comic.chapters[:5]:
        imgs = comic.get_chapter_image_urls(ch)
        img_counts.append(len(imgs))
    results["webtoons_5ch_urls_seq_sec"] = round(time.perf_counter() - t0, 3)
    results["webtoons_5ch_img_counts"] = img_counts

    t0 = time.perf_counter()
    par_imgs = comic.get_chapters_image_urls(comic.chapters[:5], max_workers=5)
    results["webtoons_5ch_urls_parallel_sec"] = round(time.perf_counter() - t0, 3)
    assert [len(x) for x in par_imgs] == img_counts

    # Download first 2 chapters (raw)
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.perf_counter()
        for _ in mandown.download_progress(
            comic,
            tmp,
            start=1,
            end=2,
            threads=4,
            only_download_missing=False,
            panel_size=None,
        ):
            pass
        dl_sec = time.perf_counter() - t0
        total_imgs = sum(img_counts[:2])
        results["webtoons_2ch_download_raw_sec"] = round(dl_sec, 3)
        results["webtoons_2ch_imgs_per_sec"] = round(total_imgs / dl_sec, 2) if dl_sec > 0 else 0

    # Download 1 chapter with panel_size + jpg
    with tempfile.TemporaryDirectory() as tmp:
        t0 = time.perf_counter()
        for _ in mandown.download_progress(
            comic,
            tmp,
            start=1,
            end=1,
            threads=4,
            only_download_missing=False,
            panel_size=(1280, 800),
            image_format="jpg",
        ):
            pass
        results["webtoons_1ch_download_panels_sec"] = round(time.perf_counter() - t0, 3)

    return results


def bench_live_mangadex() -> dict[str, object]:
    results: dict[str, object] = {}
    t0 = time.perf_counter()
    try:
        comic = mandown.query(MANGADEX_EMINENCE_URL)
        results["mangadex_query_sec"] = round(time.perf_counter() - t0, 3)
        results["mangadex_chapter_count"] = len(comic.chapters)

        # Fetch image URLs for 5 chapters (sequential vs parallel)
        t0 = time.perf_counter()
        valid_chapters = []
        img_counts = []
        for ch in comic.chapters[:5]:
            imgs = comic.get_chapter_image_urls(ch)
            img_counts.append(len(imgs))
            if imgs:
                valid_chapters.append(ch)
        results["mangadex_5ch_urls_seq_sec"] = round(time.perf_counter() - t0, 3)
        results["mangadex_5ch_img_counts"] = img_counts

        t0 = time.perf_counter()
        par_md = comic.get_chapters_image_urls(comic.chapters[:5], max_workers=5)
        results["mangadex_5ch_urls_parallel_sec"] = round(time.perf_counter() - t0, 3)
        assert [len(x) for x in par_md] == img_counts

        if valid_chapters:
            comic_subset = mandown.BaseComic(comic.metadata, valid_chapters[:2])
            with tempfile.TemporaryDirectory() as tmp:
                t0 = time.perf_counter()
                for _ in mandown.download_progress(
                    comic_subset,
                    tmp,
                    threads=4,
                    only_download_missing=False,
                    panel_size=None,
                ):
                    pass
                dl_sec = time.perf_counter() - t0
                total_imgs = sum(c for c in img_counts if c > 0)[:2] if False else sum(
                    [c for c in img_counts if c > 0][:2]
                )
                results["mangadex_2ch_download_raw_sec"] = round(dl_sec, 3)
                results["mangadex_2ch_imgs_per_sec"] = (
                    round(total_imgs / dl_sec, 2) if dl_sec > 0 else 0
                )
    except Exception as exc:
        results["mangadex_elapsed_sec"] = round(time.perf_counter() - t0, 3)
        results["mangadex_error"] = f"{type(exc).__name__}: {exc}"

    return results


def main() -> None:
    report: dict[str, object] = {}
    print("Running local mock benchmark...", flush=True)
    report["local_mock"] = bench_local_mock()
    print(json.dumps(report["local_mock"], indent=2), flush=True)

    print("\nRunning live search benchmark...", flush=True)
    report["search"] = asyncio.run(bench_search())
    print(json.dumps(report["search"], indent=2), flush=True)

    print("\nRunning live Webtoons benchmark...", flush=True)
    report["webtoons"] = bench_live_webtoons()
    print(json.dumps(report["webtoons"], indent=2), flush=True)

    print("\nRunning live MangaDex benchmark...", flush=True)
    report["mangadex"] = bench_live_mangadex()
    print(json.dumps(report["mangadex"], indent=2), flush=True)

    print("\nRunning live Naver Webtoon query benchmark...", flush=True)
    t0 = time.perf_counter()
    naver_comic = mandown.query(
        "https://m.comic.naver.com/webtoon/list?titleId=746857&sortOrder=ASC"
    )
    report["naver"] = {
        "naver_query_300plus_ch_sec": round(time.perf_counter() - t0, 3),
        "naver_chapter_count": len(naver_comic.chapters),
    }
    print(json.dumps(report["naver"], indent=2), flush=True)

    print("\n=== FULL SUMMARY ===")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
