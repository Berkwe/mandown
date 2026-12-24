"""Comprehensive deterministic benchmark covering ALL Mandown core functions.

Run individual rounds with `--only t1,t2,...` or all rounds with no arguments.
"""

from __future__ import annotations

import argparse
import http.server
import io as pyio
import json
import os
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from PIL import Image


def _make_jpeg_bytes(width: int, height: int, *, border: int = 0) -> bytes:
    buf = pyio.BytesIO()
    img = Image.new("RGB", (width, height), (255, 255, 255))
    if border > 0:
        inner = Image.new("RGB", (width - 2 * border, height - 2 * border), (40, 80, 130))
        img.paste(inner, (border, border))
    else:
        img = Image.new("RGB", (width, height), (55, 95, 145))
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def bench_t1_processor() -> dict[str, float]:
    """T1: process_progress() + Processor (trim_borders + split_double_pages + resize)."""
    import mandown
    from mandown import BaseChapter, BaseComic, BaseMetadata, ProcessConfig, ProcessOps

    single_bytes = _make_jpeg_bytes(900, 1400, border=40)
    double_bytes = _make_jpeg_bytes(1800, 1400, border=40)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "sample-comic"
        root.mkdir()
        chapters = []
        for ch_idx in range(1, 4):
            slug = f"{ch_idx:05d}. ch-{ch_idx}"
            ch_dir = root / slug
            ch_dir.mkdir()
            chapters.append(BaseChapter(f"Chapter {ch_idx}", "", slug))
            for img_idx in range(1, 11):
                data = double_bytes if img_idx % 3 == 0 else single_bytes
                (ch_dir / f"{img_idx:05d}.jpg").write_bytes(data)

        comic = BaseComic(BaseMetadata("Sample Comic", ["A"], "", ["G"], "D", ""), chapters)
        mandown.save_metadata(comic, root)

        ops = [ProcessOps.TRIM_BORDERS, ProcessOps.SPLIT_DOUBLE_PAGES, ProcessOps.RESIZE]
        config = ProcessConfig(target_size=(800, 1200))

        t0 = time.perf_counter()
        list(mandown.process_progress(root, ops, config))
        elapsed = time.perf_counter() - t0
    return {"t1_process_30imgs_sec": round(elapsed, 4)}


def bench_t2_convert_and_discover() -> dict[str, float]:
    """T2: convert_progress(split_by_chapters=True) to CBZ + discover_local_images()."""
    import mandown
    from mandown import BaseChapter, BaseComic, BaseMetadata, ConvertFormats, io

    page_bytes = _make_jpeg_bytes(800, 1200)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "conv-comic"
        out = Path(tmp) / "out"
        root.mkdir()
        out.mkdir()
        chapters = []
        for ch_idx in range(1, 13):
            slug = f"{ch_idx:05d}. ch-{ch_idx}"
            ch_dir = root / slug
            ch_dir.mkdir()
            chapters.append(BaseChapter(f"Chapter {ch_idx}", "", slug))
            for img_idx in range(1, 6):
                (ch_dir / f"{img_idx:05d}.jpg").write_bytes(page_bytes)

        comic = BaseComic(BaseMetadata("Conv Comic", ["A"], "", ["G"], "D", ""), chapters)
        mandown.save_metadata(comic, root)

        t0 = time.perf_counter()
        for _ in range(200):
            io.discover_local_images(root)
        discover_sec = time.perf_counter() - t0

        t1 = time.perf_counter()
        list(
            mandown.convert_progress(
                root,
                ConvertFormats.CBZ,
                dest_folder=out,
                split_by_chapters=True,
            )
        )
        convert_sec = time.perf_counter() - t1

    return {
        "t2_discover_200x_sec": round(discover_sec, 4),
        "t2_convert_12ch_cbz_sec": round(convert_sec, 4),
    }


def bench_t3_startup() -> dict[str, float]:
    """T3: Cold import time (`import mandown`) and CLI `--version` startup."""
    import_times = []
    cli_times = []
    for _ in range(3):
        t0 = time.perf_counter()
        subprocess.run(
            [sys.executable, "-c", "import mandown"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        import_times.append(time.perf_counter() - t0)

        t1 = time.perf_counter()
        subprocess.run(
            [sys.executable, "-m", "mandown.cli", "--version"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        cli_times.append(time.perf_counter() - t1)

    return {
        "t3_import_mandown_sec": round(sum(import_times) / len(import_times), 4),
        "t3_cli_version_sec": round(sum(cli_times) / len(cli_times), 4),
    }


class _ThreadedHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


def bench_t4_jev_and_cache() -> dict[str, float]:
    """T4: JevCache (200 puts + 200 gets) and call_jev HTTP/2 keep-alive (40 calls)."""
    import hashlib
    from mandown import jev
    from mandown.jev_cache import JevCache

    # 1. SQLite JevCache throughput
    with tempfile.TemporaryDirectory() as tmp:
        cache = JevCache(Path(tmp) / "jev.sqlite3")
        keys = [hashlib.sha256(f"k-{i}".encode()).hexdigest() for i in range(200)]
        t0 = time.perf_counter()
        for k in keys:
            cache.put(k, {"status": "ok", "probability": 0.82, "model": "jev-latest"})
        put_sec = time.perf_counter() - t0

        t1 = time.perf_counter()
        for k in keys:
            assert cache.get(k) is not None
        get_sec = time.perf_counter() - t1

    # 2. Local mock JEV server to test HTTP connection reuse & build_state cost
    body = json.dumps(
        {
            "model": "jev-latest",
            "answers": {"same_original_work": {"noul": 0.91}},
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }
    ).encode()

    class JevHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            return

    server = _ThreadedHTTPServer(("127.0.0.1", 0), JevHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    orig_url = jev.JEV_URL
    jev.JEV_URL = f"http://127.0.0.1:{port}/v1/systemone"
    try:
        left = {
            "source": "anilist",
            "search_title": "Solo Leveling",
            "url": "https://anilist.co/manga/105398",
            "identifiers": {"anilist_id": 105398},
            "metadata": {
                "title": "Solo Leveling",
                "authors": ["Chugong"],
                "genres": ["Action"],
                "description": "A weak hunter rises." * 40,
                "url": "https://anilist.co/manga/105398",
            },
        }
        right = {
            "source": "mangadex",
            "search_title": "Solo Leveling",
            "url": "https://mangadex.org/title/32d76d19",
            "identifiers": {},
            "metadata": {
                "title": "Solo Leveling",
                "authors": ["Chugong"],
                "genres": ["Action"],
                "description": "A weak hunter rises." * 40,
                "url": "https://mangadex.org/title/32d76d19",
            },
        }
        t2 = time.perf_counter()
        for _ in range(40):
            res = jev.call_jev(left, right, "test-key", 54.0, cache=False)
            assert res["status"] == "ok"
        jev_http_sec = time.perf_counter() - t2
    finally:
        jev.JEV_URL = orig_url
        server.shutdown()
        server.server_close()

    return {
        "t4_jevcache_200put_sec": round(put_sec, 4),
        "t4_jevcache_200get_sec": round(get_sec, 4),
        "t4_jev_40post_sec": round(jev_http_sec, 4),
    }


def bench_t5_download_engine() -> dict[str, float]:
    """T5: download_images across 4 chapters (48 images, 15ms mock latency)."""
    from mandown import io

    payload = _make_jpeg_bytes(800, 1600)

    class ImgHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:
            time.sleep(0.015)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: object) -> None:
            return

    server = _ThreadedHTTPServer(("127.0.0.1", 0), ImgHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        urls = [f"http://127.0.0.1:{port}/p_{i:04d}.jpg" for i in range(48)]
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.perf_counter()
            for ch in range(4):
                list(io.download_images(urls[ch * 12 : (ch + 1) * 12], Path(tmp) / f"c{ch}", threads=4))
            dl_sec = time.perf_counter() - t0
    finally:
        server.shutdown()
        server.server_close()

    return {"t5_download_4ch_48imgs_sec": round(dl_sec, 4)}


def bench_t6_matching_and_logging() -> dict[str, float]:
    """T6: catalog_matching.local_candidate_score (500x) + write_search_log (100x)."""
    from mandown import catalog_matching, source_search

    aliases = [
        "Omniscient Reader's Viewpoint",
        "Jeonjijeok Dokja Sijeom",
        "전지적 독자 시점",
        "ORV",
        "Omniscient Reader",
    ]
    creators = ["singNsong", "Sleepy-C", "UMI"]
    cand_titles = ["Omniscient Reader", "Omniscient Reader's Viewpoint (Official)"]
    cand_authors = ["Sleepy-C (Redice Studio)", "singNsong"]

    t0 = time.perf_counter()
    for _ in range(500):
        catalog_matching.local_candidate_score(
            aliases, creators, 2020, cand_titles, cand_authors, 2020
        )
    score_sec = time.perf_counter() - t0

    with tempfile.TemporaryDirectory() as tmp:
        orig_env = os.environ.get("MANDOWN_SEARCH_LOG")
        os.environ["MANDOWN_SEARCH_LOG"] = str(Path(tmp) / "search.jsonl")
        sample_row = {
            "event_type": "source_resolution",
            "anilist_id": 119257,
            "events": [
                {"provider": "mangadex", "decision": "SEARCH_OK", "message": f"Event {i}", "url": f"https://ex/{i}"}
                for i in range(40)
            ],
            "links": [{"provider": "webtoons", "url": "https://webtoons.com/x"}],
        }
        try:
            t1 = time.perf_counter()
            for _ in range(100):
                source_search.write_search_log(sample_row)
            log_sec = time.perf_counter() - t1
        finally:
            if orig_env is None:
                os.environ.pop("MANDOWN_SEARCH_LOG", None)
            else:
                os.environ["MANDOWN_SEARCH_LOG"] = orig_env

    return {
        "t6_local_score_500x_sec": round(score_sec, 4),
        "t6_write_log_100x_sec": round(log_sec, 4),
    }


def bench_t7_base_and_comic() -> dict[str, float]:
    """T7: Creating 1,500 BaseChapters + BaseChapter.sync_slug_order (sorted & unsorted)."""
    from mandown.base import BaseChapter

    t0 = time.perf_counter()
    chapters = [
        BaseChapter(f"Chapter {i:04d}: The Great Adventure Part {i}", f"https://ex.com/{i}", chapter_number=str(i))
        for i in range(1, 1501)
    ]
    create_sec = time.perf_counter() - t0

    t1 = time.perf_counter()
    for _ in range(20):
        BaseChapter.sync_slug_order(chapters)
    sync_sorted_sec = time.perf_counter() - t1

    return {
        "t7_create_1500_chapters_sec": round(create_sec, 4),
        "t7_sync_slug_20x_sec": round(sync_sorted_sec, 4),
    }


BENCHMARKS = {
    "t1": bench_t1_processor,
    "t2": bench_t2_convert_and_discover,
    "t3": bench_t3_startup,
    "t4": bench_t4_jev_and_cache,
    "t5": bench_t5_download_engine,
    "t6": bench_t6_matching_and_logging,
    "t7": bench_t7_base_and_comic,
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="Comma-separated list of tasks: t1,t2,t3,t4,t5,t6,t7")
    args = parser.parse_args()
    selected = [k.strip().lower() for k in args.only.split(",")] if args.only else list(BENCHMARKS)

    results: dict[str, float] = {}
    for key in selected:
        results.update(BENCHMARKS[key]())
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
