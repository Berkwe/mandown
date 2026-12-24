import atexit
import io as pyio
import json
import os
import shutil
import threading
import urllib.parse
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from time import sleep
from typing import Iterator, Sequence

import filetype
import httpx
import requests as RealRequests
from natsort import natsorted

from .base import BaseChapter, BaseMetadata
from .comic import BaseComic
from .request_utils import USER_AGENT, http_get

NUM_LEFT_PAD_DIGITS = 5
FILE_PADDING = f"0{NUM_LEFT_PAD_DIGITS}"
MD_METADATA_FILE = "md-metadata.json"

PanelSize = tuple[int, int]
AsyncDownloadImageInput = tuple[
    str,
    Path | str,
    str | None,
    dict[str, str] | None,
    PanelSize | None,
    str | None,
]
MAX_DOWNLOAD_ATTEMPTS = 3
_ORIG_REQUESTS_GET = RealRequests.get
_IMAGE_TIMEOUT = (5.0, 12.0)

_POOL_LOCK = threading.Lock()
_SHARED_DL_POOL: ThreadPoolExecutor | None = None
_SHARED_DL_POOL_SIZE = 20


def _get_shared_download_pool() -> ThreadPoolExecutor:
    global _SHARED_DL_POOL
    pool = _SHARED_DL_POOL
    if pool is not None:
        return pool
    with _POOL_LOCK:
        if _SHARED_DL_POOL is None:
            _SHARED_DL_POOL = ThreadPoolExecutor(max_workers=_SHARED_DL_POOL_SIZE)
        return _SHARED_DL_POOL


def _shutdown_shared_download_pool() -> None:
    global _SHARED_DL_POOL
    with _POOL_LOCK:
        if _SHARED_DL_POOL is not None:
            _SHARED_DL_POOL.shutdown(wait=False)
            _SHARED_DL_POOL = None


atexit.register(_shutdown_shared_download_pool)


def _download_worker_count(threads: int, total_items: int) -> int:
    if total_items <= 1 or threads <= 1:
        return 1
    # HTTP/2 multiplexed I/O threads are lightweight; scale concurrency safely
    # above the old mp.Pool default (4) while respecting explicit threads=1.
    return min(total_items, max(threads * 3, 12), 20)


def _fetch_bytes_with_retries(
    url: str,
    headers: dict[str, str] | None,
    timeout: float | tuple[float, float] = _IMAGE_TIMEOUT,
) -> tuple[bytes, str | None]:
    """Download image bytes with retries and in-memory magic-byte validation."""
    use_pooled_http2 = RealRequests.get is _ORIG_REQUESTS_GET
    req_headers: dict[str, str] | None = headers
    if use_pooled_http2:
        req_headers = {"User-Agent": USER_AGENT, **(headers or {})}

    last_error = ""
    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        try:
            if use_pooled_http2:
                res = http_get(url, headers=req_headers, timeout=timeout)
                status_code = res.status_code
                content = res.content
                retry_after = res.headers.get("Retry-After")
            else:
                req_timeout = int(timeout[1] if isinstance(timeout, tuple) else timeout)
                res = RealRequests.get(url, headers=headers, timeout=req_timeout)
                status_code = res.status_code
                content = res.content
                res_headers = getattr(res, "headers", None)
                retry_after = res_headers.get("Retry-After") if res_headers else None
        except (httpx.HTTPError, RealRequests.RequestException) as err:
            last_error = str(err)
            if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                sleep(0.5 * (attempt + 1))
            continue

        if status_code == 429:
            delay = (
                min(float(retry_after), 5.0)
                if retry_after and retry_after.isdigit()
                else float(attempt + 1)
            )
            sleep(delay)
            continue
        if status_code >= 400:
            last_error = f"HTTP {status_code}"
            if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                sleep(0.5 * (attempt + 1))
            continue

        kind = filetype.guess(content[:262])
        if kind is None:
            last_error = "downloaded file is not a recognized image"
            if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                sleep(0.5 * (attempt + 1))
            continue

        return content, kind.extension

    raise OSError(f"Failed to download image {url}: {last_error}")


def resize_image_to_panel_size(image_path: Path, panel_size: PanelSize) -> None:
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError(
            "Pillow was not found and is needed for panel_size resizing. Is it installed?"
        ) from err

    height, width = panel_size
    if height <= 0 or width <= 0:
        raise ValueError("panel_size must be a tuple of positive integers: (height, width)")

    target_size = (width, height)
    with Image.open(image_path) as image:
        if image.size == target_size:
            return

        resized = ImageOps.fit(
            image,
            target_size,
            method=Image.Resampling.LANCZOS,
            centering=(0.5, 0.5),
        )
        if image_path.suffix.lower() in {".jpg", ".jpeg"} and resized.mode in {
            "RGBA",
            "LA",
            "P",
        }:
            resized = resized.convert("RGB")
        resized.save(image_path)


def split_image_to_panel_size(
    image_path: Path,
    dest_folder: Path,
    *,
    start_index: int,
    panel_size: PanelSize,
    image_format: str | None = None,
) -> int:
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError(
            "Pillow was not found and is needed for panel_size splitting. Is it installed?"
        ) from err

    height, width = panel_size
    if height <= 0 or width <= 0:
        raise ValueError("panel_size must be a tuple of positive integers: (height, width)")

    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image)
        if image.width != width:
            resized_height = max(1, round(image.height * (width / image.width)))
            image = image.resize((width, resized_height), Image.Resampling.LANCZOS)
        else:
            image = image.copy()

        suffix = _image_suffix(image_format) or image_path.suffix.lower() or ".jpg"
        index = start_index
        for top in range(0, image.height, height):
            panel = image.crop((0, top, width, min(top + height, image.height)))
            if panel.height < height:
                padded = Image.new(panel.mode, (width, height), _image_background(panel.mode))
                padded.paste(panel, (0, 0))
                panel = padded

            _save_panel(
                panel,
                dest_folder / f"{index:{FILE_PADDING}}{suffix}",
                image_format=image_format,
            )
            index += 1
        return index


def split_images_to_panel_size(
    image_paths: Sequence[Path],
    dest_folder: Path,
    *,
    start_index: int,
    panel_size: PanelSize,
    image_format: str | None = None,
) -> int:
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError(
            "Pillow was not found and is needed for panel_size splitting. Is it installed?"
        ) from err

    height, width = panel_size
    if height <= 0 or width <= 0:
        raise ValueError("panel_size must be a tuple of positive integers: (height, width)")

    index = start_index
    pending = None
    suffix = _image_suffix(image_format) or ".jpg"

    for image_path in image_paths:
        if image_format is None:
            suffix = image_path.suffix.lower() or suffix
        with Image.open(image_path) as image:
            image = ImageOps.exif_transpose(image)
            if image.width != width:
                resized_height = max(1, round(image.height * (width / image.width)))
                image = image.resize((width, resized_height), Image.Resampling.LANCZOS)
            else:
                image = image.copy()

        index, pending = _emit_panels_from_image(
            image,
            pending=pending,
            dest_folder=dest_folder,
            index=index,
            width=width,
            height=height,
            suffix=suffix,
            image_format=image_format,
        )

    if pending is not None:
        padded = _pad_panel(pending, width, height)
        _save_panel(
            padded,
            dest_folder / f"{index:{FILE_PADDING}}{suffix}",
            image_format=image_format,
        )
        index += 1

    return index


def _emit_panels_from_image(
    image,
    *,
    pending,
    dest_folder: Path,
    index: int,
    width: int,
    height: int,
    suffix: str,
    image_format: str | None,
    save_executor: ThreadPoolExecutor | None = None,
    save_futures: list[Future[None]] | None = None,
) -> tuple[int, object | None]:
    def _dispatch_save(panel_img, out_path: Path) -> None:
        if save_executor is not None and save_futures is not None:
            save_futures.append(
                save_executor.submit(_save_panel, panel_img, out_path, image_format=image_format)
            )
        else:
            _save_panel(panel_img, out_path, image_format=image_format)

    if pending is not None:
        needed = height - pending.height
        top_slice = image.crop((0, 0, width, min(needed, image.height)))
        pending = _stack_images(pending, top_slice)
        image = image.crop((0, top_slice.height, width, image.height))
        if pending.height == height:
            _dispatch_save(pending, dest_folder / f"{index:{FILE_PADDING}}{suffix}")
            index += 1
            pending = None

    full_end = image.height - (image.height % height)
    for top in range(0, full_end, height):
        panel = image.crop((0, top, width, top + height))
        _dispatch_save(panel, dest_folder / f"{index:{FILE_PADDING}}{suffix}")
        index += 1

    remainder_height = image.height % height
    if remainder_height:
        pending = image.crop((0, image.height - remainder_height, width, image.height))

    return index, pending


def _stack_images(top_image, bottom_image):
    from PIL import Image

    stacked = Image.new(
        top_image.mode,
        (top_image.width, top_image.height + bottom_image.height),
        _image_background(top_image.mode),
    )
    stacked.paste(top_image, (0, 0))
    stacked.paste(bottom_image, (0, top_image.height))
    return stacked


def _pad_panel(panel, width: int, height: int):
    from PIL import Image

    if panel.height == height:
        return panel
    padded = Image.new(panel.mode, (width, height), _image_background(panel.mode))
    padded.paste(panel, (0, 0))
    return padded


def _save_panel(panel, path: Path, *, image_format: str | None = None) -> None:
    image_format = normalize_image_format(image_format)
    if image_format is not None:
        panel = _prepare_image_for_format(panel, image_format)
        panel.save(path, format=_pil_format(image_format))
        return

    if path.suffix.lower() in {".jpg", ".jpeg"} and panel.mode in {"RGBA", "LA", "P"}:
        panel = _prepare_image_for_format(panel, "jpg")
    panel.save(path)


def normalize_image_format(image_format: str | None) -> str | None:
    if image_format is None:
        return None

    normalized = image_format.lower().lstrip(".")
    if normalized == "jpeg":
        normalized = "jpg"
    if normalized not in {"jpg", "png"}:
        raise ValueError("image_format must be one of: jpg, jpeg, png")
    return normalized


def _image_suffix(image_format: str | None) -> str | None:
    normalized = normalize_image_format(image_format)
    return f".{normalized}" if normalized else None


def _pil_format(image_format: str) -> str | None:
    normalized = normalize_image_format(image_format)
    if normalized == "jpg":
        return "JPEG"
    if normalized == "png":
        return "PNG"
    return None


def _prepare_image_for_format(image, image_format: str):
    normalized = normalize_image_format(image_format)
    if normalized != "jpg" or image.mode not in {"RGBA", "LA", "P"}:
        return image

    from PIL import Image

    rgba = image.convert("RGBA")
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    background.alpha_composite(rgba)
    return background.convert("RGB")


def _image_background(mode: str) -> int | tuple[int, ...]:
    if mode == "RGBA":
        return (255, 255, 255, 0)
    if mode == "LA":
        return (255, 0)
    if mode == "L":
        return 255
    return (255, 255, 255)


def async_download_image(data: AsyncDownloadImageInput) -> None:
    """
    Download an image from a URL to a destination folder, validating and
    converting/resizing in memory before a single atomic write to disk.

    :param `data`: A tuple of the url, destination folder, filename, headers,
    panel_size, and image_format.
    """
    url, dest_folder, filename, headers, panel_size, image_format = data
    dest_folder = Path(dest_folder)
    image_format = normalize_image_format(image_format)

    name = filename or url.split("/")[-1]
    dest_file = dest_folder / name

    last_error = ""
    for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
        content, detected_ext = _fetch_bytes_with_retries(url, headers=headers, timeout=_IMAGE_TIMEOUT)
        try:
            _write_verified_image_bytes(
                content,
                dest_file=dest_file,
                detected_ext=detected_ext,
                panel_size=panel_size,
                image_format=image_format,
            )
            return
        except OSError as err:
            last_error = str(err)
            if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                sleep(0.5 * (attempt + 1))

    raise OSError(f"Failed to download image {url}: {last_error}")


def _write_verified_image_bytes(
    content: bytes,
    *,
    dest_file: Path,
    detected_ext: str | None,
    panel_size: PanelSize | None,
    image_format: str | None,
) -> Path:
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError("Pillow was not found and is needed for image processing.") from err

    if image_format is None and panel_size is None:
        # Verify integrity completely in memory, then perform a single atomic write.
        with Image.open(pyio.BytesIO(content)) as image:
            image.verify()
        final_file = dest_file.with_suffix(f".{detected_ext}") if detected_ext else dest_file
        part_file = final_file.with_name(f"{final_file.name}.part")
        with open(part_file, "wb") as file:
            file.write(content)
        part_file.replace(final_file)
        return final_file

    # Decode once in memory, apply format/resize, and save once atomically.
    if image_format is not None:
        final_file = dest_file.with_suffix(f".{image_format}")
    elif detected_ext:
        final_file = dest_file.with_suffix(f".{detected_ext}")
    else:
        final_file = dest_file

    part_file = final_file.with_name(f"{final_file.name}.part")
    with Image.open(pyio.BytesIO(content)) as opened:
        image = ImageOps.exif_transpose(opened) if image_format is not None else opened.copy()
        if panel_size is not None:
            height, width = panel_size
            if height <= 0 or width <= 0:
                raise ValueError("panel_size must be a tuple of positive integers: (height, width)")
            target_size = (width, height)
            if image.size != target_size:
                image = ImageOps.fit(
                    image,
                    target_size,
                    method=Image.Resampling.LANCZOS,
                    centering=(0.5, 0.5),
                )

        if image_format is not None:
            image = _prepare_image_for_format(image, image_format)
            image.save(part_file, format=_pil_format(image_format))
        else:
            save_fmt = opened.format
            if final_file.suffix.lower() in {".jpg", ".jpeg"} and image.mode in {"RGBA", "LA", "P"}:
                image = image.convert("RGB")
            image.save(part_file, format=save_fmt)

    part_file.replace(final_file)
    return final_file


def convert_image_file(image_path: Path, image_format: str) -> Path:
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError(
            "Pillow was not found and is needed for image format conversion."
        ) from err

    image_format = normalize_image_format(image_format)
    converted_file = image_path.with_suffix(f".{image_format}")
    temp_file = converted_file.with_name(f"{converted_file.name}.part")

    with Image.open(image_path) as image:
        image = ImageOps.exif_transpose(image)
        image = _prepare_image_for_format(image, image_format)
        image.save(temp_file, format=_pil_format(image_format))

    temp_file.replace(converted_file)
    return converted_file


def _verify_image_file(path: Path) -> None:
    try:
        from PIL import Image
    except ImportError as err:
        raise ImportError("Pillow was not found and is needed for image validation.") from err

    if filetype.guess(path) is None:
        raise OSError("downloaded file is not a recognized image")

    with Image.open(path) as image:
        image.verify()


def download_images(
    urls: Sequence[str],
    dest_folder: Path | str,
    *,
    filestems: Sequence[str] | None = None,
    headers: dict[str, str] | None = None,
    threads: int = 1,
    panel_size: PanelSize | None = None,
    image_format: str | None = None,
) -> Iterator[None]:
    """
    Download one or multiple URLs to a destination folder using pooled HTTP/2 threads.
    """
    dest_folder = Path(dest_folder)
    dest_folder.mkdir(exist_ok=True)

    map_pool: list[AsyncDownloadImageInput] = []
    image_format = normalize_image_format(image_format)

    if filestems is None:
        filestems = [f"{i + 1:{FILE_PADDING}}" for i in range(len(urls))]

    for url, stem in zip(urls, filestems, strict=True):
        if image_format is not None:
            ext = f".{image_format}"
        else:
            _, ext = os.path.splitext(urllib.parse.urlparse(url).path)
        map_pool.append((url, dest_folder, f"{stem}{ext}", headers, panel_size, image_format))

    if not map_pool:
        return

    workers = _download_worker_count(threads, len(map_pool))
    if workers == 1:
        for item in map_pool:
            async_download_image(item)
            yield None
        return

    pool = _get_shared_download_pool()
    semaphore = threading.Semaphore(workers)

    def _bounded(item: AsyncDownloadImageInput) -> None:
        with semaphore:
            async_download_image(item)

    futures = [pool.submit(_bounded, item) for item in map_pool]
    for future in as_completed(futures):
        future.result()
        yield None


def download_images_as_panels(
    urls: Sequence[str],
    dest_folder: Path | str,
    *,
    headers: dict[str, str] | None = None,
    threads: int = 1,
    panel_size: PanelSize,
    image_format: str | None = None,
) -> Iterator[None]:
    """
    Download images and split vertically into fixed-size panels completely in memory.

    Downloads and resizes images in parallel, streams completed prefix images
    through panel stitching to keep memory bounded, and saves panels concurrently.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError as err:
        raise ImportError(
            "Pillow was not found and is needed for panel_size splitting. Is it installed?"
        ) from err

    height, width = panel_size
    if height <= 0 or width <= 0:
        raise ValueError("panel_size must be a tuple of positive integers: (height, width)")

    dest_folder = Path(dest_folder)
    dest_folder.mkdir(exist_ok=True)
    image_format = normalize_image_format(image_format)

    if not urls:
        return

    def _download_and_prepare(idx: int, url: str) -> tuple[int, object, str]:
        last_error = ""
        for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
            content, detected_ext = _fetch_bytes_with_retries(url, headers=headers, timeout=20.0)
            try:
                with Image.open(pyio.BytesIO(content)) as opened:
                    image = ImageOps.exif_transpose(opened)
                    if image.width != width:
                        resized_height = max(1, round(image.height * (width / image.width)))
                        image = image.resize((width, resized_height), Image.Resampling.LANCZOS)
                    else:
                        image = image.copy()
                ext = f".{detected_ext}" if detected_ext else ".jpg"
                return idx, image, ext
            except OSError as err:
                last_error = str(err)
                if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                    sleep(0.5 * (attempt + 1))
        raise OSError(f"Failed to download image {url}: {last_error}")

    dl_workers = _download_worker_count(threads, len(urls))
    save_workers = min(max(threads, 4), 8)
    fixed_suffix = _image_suffix(image_format)
    suffix = fixed_suffix or ".jpg"
    index = 1
    pending = None
    ready: dict[int, tuple[object, str]] = {}
    next_idx = 0
    save_futures: list[Future[None]] = []

    with (
        ThreadPoolExecutor(max_workers=dl_workers) as dl_pool,
        ThreadPoolExecutor(max_workers=save_workers) as save_pool,
    ):
        futures = [dl_pool.submit(_download_and_prepare, i, url) for i, url in enumerate(urls)]
        for future in as_completed(futures):
            idx, prepared_img, ext = future.result()
            ready[idx] = (prepared_img, ext)
            yield None

            # Stream any contiguous prefix into panel slices immediately to bound RAM.
            while next_idx in ready:
                img_obj, img_ext = ready.pop(next_idx)
                next_idx += 1
                if fixed_suffix is None:
                    suffix = img_ext or suffix
                index, pending = _emit_panels_from_image(
                    img_obj,
                    pending=pending,
                    dest_folder=dest_folder,
                    index=index,
                    width=width,
                    height=height,
                    suffix=suffix,
                    image_format=image_format,
                    save_executor=save_pool,
                    save_futures=save_futures,
                )

        if pending is not None:
            padded = _pad_panel(pending, width, height)
            save_futures.append(
                save_pool.submit(
                    _save_panel,
                    padded,
                    dest_folder / f"{index:{FILE_PADDING}}{suffix}",
                    image_format=image_format,
                )
            )

        for save_future in save_futures:
            save_future.result()


def clear_numbered_images(path: Path | str) -> None:
    path = Path(path)
    for file in path.iterdir():
        if file.is_file() and file.stem == file.stem.rjust(NUM_LEFT_PAD_DIGITS, "0"):
            file.unlink()
        elif file.is_dir() and file.name.startswith(".mandown-"):
            shutil.rmtree(file)


def read_comic(path: Path | str) -> BaseComic:
    """
    Open a comic from a folder path.

    :param `path`: A folder containing `md-metadata.json`
    :returns A comic with metadata and chapter data of that folder
    :raises `FileNotFoundError` if `md-metadata.json` is not found.
    :raises `IOError` if the path does not exist.
    """
    path = Path(path)
    json_path = path / MD_METADATA_FILE

    if not path.exists():
        raise IOError(f"Path {path} does not exist")

    with open(json_path, "r", encoding="utf-8") as file:
        data = json.load(file)

    return BaseComic(
        BaseMetadata(**data["metadata"]),
        [BaseChapter(**c) for c in data["chapters"]],
    )


def parse_comic(path: Path | str, donor_comic: BaseComic | None = None) -> BaseComic:
    """
    Attempt to construct a Mandown comic from a folder from the filesystem (without most metadata).
    This function is non-destructive and does not modify the filesystem. If you want to save the
    comic, call `save_comic` on the returned `BaseComic`.

    :param `path`: A folder containing images
    :param `donor_comic`: A comic to fill metadata from
    :returns A `BaseComic` with metadata and chapter data of that folder
    """
    path = Path(path)

    title = path.stem
    authors: list[str] = []
    url = ""
    genres: list[str] = []
    description = ""
    cover_art = ""
    metadata = BaseMetadata(title, authors, url, genres, description, cover_art)

    chapters = [
        BaseChapter(inode.stem, "", inode.stem)
        for inode in natsorted(path.iterdir(), key=lambda i: i.stem)
        if inode.is_dir()
    ]

    if donor_comic:
        metadata = donor_comic.metadata
        for local, remote in zip(chapters, donor_comic.chapters):
            local.title = remote.title
            local.url = remote.url

    return BaseComic(metadata, chapters)


def save_comic(comic: BaseComic, path: Path | str) -> None:
    """
    Save an `md-metadata.json` from `comic` into `path`. If `path` does not exist, it will
    be created. THIS FUNCTION IS DESTRUCTIVE AND WILL OVERWRITE ANY EXISTING `md-metadata.json`.

    :param `comic`: A comic to save
    :param `path`: A folder to save `md-metadata.json` into
    """
    path = Path(path)
    path.mkdir(exist_ok=True)

    json_path = path / MD_METADATA_FILE

    with open(json_path, "w", encoding="utf-8") as file:
        json.dump(comic.asdict(), file)


def discover_local_images(path: Path | str) -> dict[str, list[Path]]:
    """
    Given a comic path, return a dictionary of chapter_slugs OR cover: images.
    Uses single-pass os.scandir to avoid redundant stat syscalls.
    """
    path = Path(path)
    dirs: list[tuple[str, str]] = []
    covers: list[Path] = []

    with os.scandir(path) as entries:
        for entry in entries:
            if entry.is_dir():
                dirs.append((entry.name, entry.path))
            elif entry.is_file():
                stem, _ = os.path.splitext(entry.name)
                if stem == "cover":
                    covers.append(Path(entry.path))

    dirs.sort(key=lambda item: item[0])
    result: dict[str, list[Path]] = {}
    for name, dir_path in dirs:
        with os.scandir(dir_path) as sub_entries:
            files = sorted((sub.name, sub.path) for sub in sub_entries)
        result[name] = [Path(p) for _, p in files]
    result["cover"] = covers
    return result
