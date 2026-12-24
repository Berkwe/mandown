"""Live end-to-end verification and download speed benchmark for the 6 Turkish sources."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

import mandown
from mandown import catalog_matching

LIVE_TARGETS = [
    ("tortuga", "one piece", "https://tortugaceviri.com/manga/one-piece/"),
    ("mangawow", "eleceed", "https://mangawow.org/manga/eleceed/"),
    ("merlinscans", "solo", "https://merlinscans.org/manga/gercekten-yenilmez-miyim/"),
    ("mangaokutr", "solo", "https://mangaokutr.com.tr/manga/ben-bir-yetisim-tanrisiyim/"),
    ("uzaymanga", "solo", "https://uzaymanga.com/manga/efsanevi-buyu-imparatoru"),
    ("trmanga", "solo", "https://trmanga.com/webtoon/bite-tear-and-deceive"),
]


def bench_one(provider: str, search_query: str, url: str) -> dict[str, object]:
    row: dict[str, object] = {"provider": provider, "url": url}
    try:
        # 1. Search
        t0 = time.perf_counter()
        search_res = catalog_matching.search_providers(search_query, provider)[provider]
        row["search_sec"] = round(time.perf_counter() - t0, 3)
        row["search_count"] = len(search_res)
        row["search_sample"] = search_res[0].title if search_res else None

        # 2. Query (metadata + full chapter list including pagination)
        t0 = time.perf_counter()
        comic = mandown.query(url)
        row["query_sec"] = round(time.perf_counter() - t0, 3)
        row["title"] = comic.metadata.title
        row["chapter_count"] = len(comic.chapters)

        # 3. Fetch image URLs for 3 chapters in parallel
        sample_chs = comic.chapters[:3]
        t0 = time.perf_counter()
        ch_imgs = comic.get_chapters_image_urls(sample_chs, max_workers=3)
        row["urls_3ch_sec"] = round(time.perf_counter() - t0, 3)
        row["urls_3ch_counts"] = [len(x) for x in ch_imgs]

        # 4. Download 1st non-empty chapter and measure img/s + MB/s
        first_idx = next((i for i, imgs in enumerate(ch_imgs) if imgs), None)
        if first_idx is not None:
            sub = mandown.BaseComic(comic.metadata, [sample_chs[first_idx]], source=comic.source)
            with tempfile.TemporaryDirectory() as tmp:
                t0 = time.perf_counter()
                list(
                    mandown.download_progress(
                        sub,
                        tmp,
                        threads=4,
                        only_download_missing=False,
                        panel_size=None,
                    )
                )
                dl_sec = time.perf_counter() - t0
                files = [
                    p
                    for p in (Path(tmp) / sub.metadata.title_slug / sample_chs[first_idx].slug).iterdir()
                    if p.is_file()
                ]
                total_mb = sum(p.stat().st_size for p in files) / (1024 * 1024)
                row["dl_1ch_sec"] = round(dl_sec, 3)
                row["dl_imgs"] = len(files)
                row["dl_mb"] = round(total_mb, 2)
                row["dl_imgs_per_sec"] = round(len(files) / dl_sec, 2) if dl_sec > 0 else 0
                row["dl_mb_per_sec"] = round(total_mb / dl_sec, 2) if dl_sec > 0 else 0
                row["status"] = "OK"
        else:
            row["status"] = "NO_IMAGES"
    except Exception as exc:
        row["status"] = "ERROR"
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


def main() -> None:
    report = []
    for provider, query, url in LIVE_TARGETS:
        print(f"Testing {provider}...", flush=True)
        row = bench_one(provider, query, url)
        report.append(row)
        print(json.dumps(row, ensure_ascii=False, indent=2), flush=True)

    print("\n=== ALL 6 TURKISH SOURCES SUMMARY ===")
    for r in report:
        if r.get("status") == "OK":
            print(
                f"{r['provider']:12} | search={r['search_sec']}s ({r['search_count']}) | "
                f"query={r['query_sec']}s ({r['chapter_count']} ch) | "
                f"3ch_urls={r['urls_3ch_sec']}s | "
                f"dl={r['dl_1ch_sec']}s ({r['dl_imgs']} imgs, {r['dl_mb']} MB, "
                f"{r['dl_imgs_per_sec']} img/s, {r['dl_mb_per_sec']} MB/s)"
            )
        else:
            print(f"{r['provider']:12} | {r['status']} | {r.get('error')}")


if __name__ == "__main__":
    main()
