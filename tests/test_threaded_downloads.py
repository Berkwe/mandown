import asyncio
import multiprocessing
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

import mandown
from mandown import io


def test_download_from_threaded_service(tmp_path: Path) -> None:
    pid = os.getpid()
    rendezvous = threading.Barrier(2)
    workers: set[int] = set()

    def download(task: io.AsyncDownloadImageInput) -> None:
        assert os.getpid() == pid
        assert task[2] is not None
        workers.add(threading.get_ident())
        if "page" in task[0]:
            rendezvous.wait(timeout=3)
        (Path(task[1]) / task[2]).write_bytes(b"fixture")

    def get_images() -> None:
        assert list(io.download_images(["https://example.test/cover.png"], tmp_path)) == [None]
        urls = ["https://example.test/page1.png", "https://example.test/page2.png"]
        assert list(io.download_images(urls, tmp_path, threads=2)) == [None, None]

    with (
        patch.object(
            multiprocessing, "Pool", side_effect=AssertionError("unexpected process pool")
        ),
        patch.object(io, "async_download_image", download),
    ):
        asyncio.run(asyncio.to_thread(get_images))
    assert len(workers) == 3
    assert (tmp_path / "00002.png").is_file()


def test_download_failure_propagates(tmp_path: Path) -> None:
    with (
        patch.object(io, "async_download_image", side_effect=OSError("interrupted page")),
        pytest.raises(OSError, match="interrupted page"),
    ):
        list(io.download_images(["a.jpg", "b.jpg"], tmp_path, threads=2))
    with pytest.raises(ValueError, match="positive"):
        list(io.download_images([], tmp_path, threads=0))


@pytest.mark.parametrize("cover", [False, True])
def test_cover_is_optional(tmp_path: Path, cover: bool) -> None:
    book = mandown.BaseComic(
        mandown.BaseMetadata("Example", [], "", [], "", "https://example.test/cover.jpg"),
        [],
    )
    with patch.object(io, "download_images", return_value=[]) as downloads:
        list(mandown.download_progress(book, tmp_path, download_cover=cover))
    assert downloads.call_count == int(cover)
