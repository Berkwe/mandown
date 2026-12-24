from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

import mandown
from mandown import io
from mandown import BaseChapter, BaseComic, BaseMetadata


def test_load_save(tmp_path: Path) -> None:
    comic = BaseComic(
        BaseMetadata(
            title="Test Comic",
            authors=["Test Author"],
            url="",
            genres=["Test", "Genres"],
            description="Test Description",
            cover_art="https://example.com/cover.jpg",
        ),
        [
            BaseChapter("Test Chapter", "https://example.com/chapter"),
        ],
    )
    mandown.save_metadata(comic, tmp_path)
    loaded = mandown.load(tmp_path)
    assert comic.asdict() == loaded.asdict()


def test_resize_images_to_panel_size_uses_height_width(tmp_path: Path) -> None:
    image_path = tmp_path / "panel.jpg"
    Image.new("RGB", (400, 200), "red").save(image_path)

    io.resize_image_to_panel_size(image_path, (120, 80))

    with Image.open(image_path) as image:
        assert image.size == (80, 120)


def test_split_image_to_panel_size_keeps_all_vertical_content(tmp_path: Path) -> None:
    image_path = tmp_path / "long-page.jpg"
    dest_path = tmp_path / "panels"
    dest_path.mkdir()
    Image.new("RGB", (690, 5000), "white").save(image_path)

    next_index = io.split_image_to_panel_size(
        image_path,
        dest_path,
        start_index=1,
        panel_size=(1200, 800),
    )

    panels = sorted(dest_path.iterdir())
    assert next_index == 6
    assert [panel.name for panel in panels] == [
        "00001.jpg",
        "00002.jpg",
        "00003.jpg",
        "00004.jpg",
        "00005.jpg",
    ]
    for panel in panels:
        with Image.open(panel) as image:
            assert image.size == (800, 1200)


def test_split_images_to_panel_size_carries_remainder_between_images(tmp_path: Path) -> None:
    first_image = tmp_path / "first.jpg"
    second_image = tmp_path / "second.jpg"
    dest_path = tmp_path / "panels"
    dest_path.mkdir()
    Image.new("RGB", (800, 700), "red").save(first_image)
    Image.new("RGB", (800, 700), "blue").save(second_image)

    next_index = io.split_images_to_panel_size(
        [first_image, second_image],
        dest_path,
        start_index=1,
        panel_size=(1200, 800),
    )

    panels = sorted(dest_path.iterdir())
    assert next_index == 3
    assert [panel.name for panel in panels] == ["00001.jpg", "00002.jpg"]

    with Image.open(panels[0]) as image:
        assert image.size == (800, 1200)
        assert image.getpixel((10, 10)) == (254, 0, 0)
        assert image.getpixel((10, 1190)) == (0, 0, 254)

    with Image.open(panels[1]) as image:
        assert image.size == (800, 1200)
        assert image.getpixel((10, 10)) == (0, 0, 254)


def test_async_download_image_resizes_before_download_job_finishes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_image = tmp_path / "source.jpg"
    Image.new("RGB", (400, 200), "red").save(source_image)

    def fake_get(url: str, headers: dict[str, str] | None, timeout: int) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, content=source_image.read_bytes())

    monkeypatch.setattr(io.RealRequests, "get", fake_get)

    io.async_download_image(
        ("https://example.com/panel.jpg", tmp_path, "00001.jpg", None, (120, 80), None)
    )

    with Image.open(tmp_path / "00001.jpg") as image:
        assert image.size == (80, 120)


def test_async_download_image_converts_webp_to_jpg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_image = tmp_path / "source.webp"
    Image.new("RGB", (80, 120), "red").save(source_image)

    def fake_get(url: str, headers: dict[str, str] | None, timeout: int) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, content=source_image.read_bytes())

    monkeypatch.setattr(io.RealRequests, "get", fake_get)

    io.async_download_image(
        ("https://example.com/panel.webp", tmp_path, "00001.jpg", None, None, "jpg")
    )

    with Image.open(tmp_path / "00001.jpg") as image:
        assert image.format == "JPEG"
        assert image.size == (80, 120)


def test_chapter_number_range_does_not_use_list_index() -> None:
    comic = BaseComic(
        BaseMetadata("Test Comic", [], "", [], "", ""),
        [
            BaseChapter("Chapter 29", "https://example.com/29", chapter_number="29"),
            BaseChapter("Chapter 30", "https://example.com/30", chapter_number="30"),
            BaseChapter("Chapter 160", "https://example.com/160", chapter_number="160"),
        ],
    )

    with pytest.raises(ValueError, match="Chapter 1 was not found"):
        comic.set_chapter_range(start=1, end=2, by_chapter_number=True)

    comic.set_chapter_range(start=29, end=30, by_chapter_number=True)
    assert [chapter.chapter_number for chapter in comic.chapters] == ["29", "30"]


def test_download_images_as_panels_in_memory_carries_remainder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_src = tmp_path / "src1.jpg"
    second_src = tmp_path / "src2.jpg"
    Image.new("RGB", (800, 700), "red").save(first_src)
    Image.new("RGB", (800, 700), "blue").save(second_src)
    payloads = {
        "https://example.com/1.jpg": first_src.read_bytes(),
        "https://example.com/2.jpg": second_src.read_bytes(),
    }

    def fake_get(url: str, headers: dict[str, str] | None, timeout: int) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, content=payloads[url])

    monkeypatch.setattr(io.RealRequests, "get", fake_get)

    dest = tmp_path / "panels"
    progress_ticks = list(
        io.download_images_as_panels(
            list(payloads.keys()),
            dest,
            threads=4,
            panel_size=(1200, 800),
            image_format="jpg",
        )
    )
    assert len(progress_ticks) == 2

    panels = sorted(dest.iterdir())
    assert [p.name for p in panels] == ["00001.jpg", "00002.jpg"]
    with Image.open(panels[0]) as img:
        assert img.size == (800, 1200)
        assert img.getpixel((10, 10))[0] > 240
        assert img.getpixel((10, 1190))[2] > 240


def test_get_chapters_image_urls_preserves_order() -> None:
    comic = BaseComic(
        BaseMetadata("Test Comic", [], "", [], "", ""),
        [
            BaseChapter("Ch 1", "https://example.com/1"),
            BaseChapter("Ch 2", "https://example.com/2"),
            BaseChapter("Ch 3", "https://example.com/3"),
        ],
    )
    comic.source.fetch_chapter_image_list = lambda ch: [f"{ch.url}/p1.jpg"]  # type: ignore[method-assign]

    results = comic.get_chapters_image_urls(comic.chapters, max_workers=3)
    assert results == [
        ["https://example.com/1/p1.jpg"],
        ["https://example.com/2/p1.jpg"],
        ["https://example.com/3/p1.jpg"],
    ]
