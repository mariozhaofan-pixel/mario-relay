"""Read-only matching of a chat thumbnail to one local original.

The directory belongs to the specific chat window being handled. This module reads only direct image files from that directory and
never writes, recurses, logs paths, or returns decoded pixels.
"""

from __future__ import annotations

from io import BytesIO
import math
from pathlib import Path
import stat
from typing import Iterable
import warnings

from PIL import Image, ImageChops, ImageOps, ImageStat
from studio_media import photo_dimensions


MAX_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 16_000_000
MAX_FRAMES = 200
MAX_FRAME_PIXELS = 64_000_000
MAX_ANIMATION_SAMPLES = 24
EDGE_TRIM_PIXELS = 3
PREVIEW_SIDE = 96
PREVIEW_MEAN_ERROR = 24.0
PREVIEW_MAX_ERROR = 112
ASPECT_TOLERANCE = 0.025

_MIMES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
}
_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return True
    return path.is_symlink() or bool(
        getattr(info, "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def _safe_directory(directory: Path) -> Path | None:
    """Return a plain directory with no reparse point in its path."""

    try:
        root = Path(directory).absolute()
        if not root.is_dir() or _is_reparse(root):
            return None
        for parent in (root, *root.parents):
            if parent.exists() and _is_reparse(parent):
                return None
        return root
    except (OSError, TypeError, ValueError):
        return None


def _safe_file(path: Path, root: Path | None = None) -> Path | None:
    """Return an ordinary file, optionally constrained to root's direct level."""

    try:
        candidate = Path(path).absolute()
        if root is not None and candidate.parent != Path(root).absolute():
            return None
        if not candidate.is_file() or _is_reparse(candidate):
            return None
        for parent in (candidate.parent, *candidate.parent.parents):
            if parent.exists() and _is_reparse(parent):
                return None
        return candidate
    except (OSError, TypeError, ValueError):
        return None


def _read(path: Path) -> bytes | None:
    try:
        size = path.stat().st_size
        if not 0 < size <= MAX_BYTES:
            return None
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        return data if 0 < len(data) <= MAX_BYTES else None
    except OSError:
        return None


def _sample_indices(frames: int) -> tuple[int, ...]:
    if frames <= MAX_ANIMATION_SAMPLES:
        return tuple(range(frames))
    if MAX_ANIMATION_SAMPLES <= 1:
        return (0,)
    last = frames - 1
    return tuple(
        sorted(
            {
                round(index * last / (MAX_ANIMATION_SAMPLES - 1))
                for index in range(MAX_ANIMATION_SAMPLES)
            }
        )
    )


def _decode(
    data: bytes, *, sample_animation: bool = False
) -> tuple[list[Image.Image], dict[str, object]] | None:
    """Validate every frame and return detached RGB frames for matching."""

    decoded_frames: list[Image.Image] = []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data)) as image:
                mime = _MIMES.get(image.format)
                if mime is None:
                    return None
                width, height = image.size
                frames = int(getattr(image, "n_frames", 1))
                pixels = width * height
                if (
                    width < 1
                    or height < 1
                    or pixels > MAX_PIXELS
                    or frames < 1
                    or frames > MAX_FRAMES
                    or pixels * frames > MAX_FRAME_PIXELS
                ):
                    return None
                image.verify()

            wanted = set(_sample_indices(frames) if sample_animation else (0,))
            # verify() closes structural validation; reopen to force every frame
            # through the decoder. Only sampled frames are retained in memory.
            with Image.open(BytesIO(data)) as image:
                for index in range(frames):
                    image.seek(index)
                    image.load()
                    if index in wanted:
                        decoded_frames.append(ImageOps.exif_transpose(image).convert("RGB"))
    except (
        EOFError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        for frame in decoded_frames:
            frame.close()
        return None

    if not decoded_frames:
        return None
    return decoded_frames, {
        "mime": mime,
        "width": width,
        "height": height,
        "frames": frames,
    }


def _preview(image: Image.Image) -> tuple[Image.Image, float] | None:
    width, height = image.size
    if width < 1 or height < 1:
        return None
    scale = PREVIEW_SIDE / max(width, height)
    size = max(1, round(width * scale)), max(1, round(height * scale))
    try:
        preview = image.resize(size, Image.Resampling.BILINEAR)
    except (MemoryError, ValueError):
        return None
    return preview, width / height


def _similar(
    first: tuple[Image.Image, float], second: tuple[Image.Image, float]
) -> bool:
    image_a, ratio_a = first
    image_b, ratio_b = second
    if abs(ratio_a - ratio_b) / max(ratio_a, ratio_b, 1e-9) > ASPECT_TOLERANCE:
        return False

    cropped_a: Image.Image | None = None
    cropped_b: Image.Image | None = None
    if image_a.size != image_b.size:
        width = min(image_a.width, image_b.width)
        height = min(image_a.height, image_b.height)
        if width < 1 or height < 1:
            return False
        cropped_a = image_a.crop((0, 0, width, height))
        cropped_b = image_b.crop((0, 0, width, height))
        image_a, image_b = cropped_a, cropped_b

    difference = ImageChops.difference(image_a, image_b)
    try:
        mean_error = max(ImageStat.Stat(difference).mean)
        max_error = max(channel_max for _, channel_max in difference.getextrema())
        return mean_error <= PREVIEW_MEAN_ERROR and max_error <= PREVIEW_MAX_ERROR
    finally:
        difference.close()
        if cropped_a is not None:
            cropped_a.close()
        if cropped_b is not None:
            cropped_b.close()


_Thumbnail = tuple[Image.Image, float, tuple[int, int]]


def _thumbnail(data: bytes) -> _Thumbnail | None:
    if not 0 < len(data) <= MAX_BYTES:
        return None
    decoded = _decode(data)
    if decoded is None:
        return None
    frames, _ = decoded
    first = frames[0]
    try:
        sample = _preview(first)
        return (*sample, first.size) if sample else None
    finally:
        for frame in frames:
            frame.close()


def _frame_matches(
    frame: Image.Image, thumbnail: _Thumbnail
) -> bool:
    """Compare full and small edge-trimmed previews without broadening aspect."""

    # The 3-pixel inset is applied to the displayed Weixin tile, before
    # normalizing to 96 px. Recreate that order at the actual display size.
    width, height = thumbnail[2]
    margin = EDGE_TRIM_PIXELS
    full = width + 2 * margin, height + 2 * margin
    if (photo_dimensions(*full)
            and abs((full[0] / full[1]) / (frame.width / frame.height) - 1) <= ASPECT_TOLERANCE):
        with frame.resize(full, Image.Resampling.BILINEAR) as tile:
            with tile.crop((margin, margin, width + margin, height + margin)) as inner:
                sample = _preview(inner)
                if sample:
                    try:
                        if _similar(thumbnail[:2], sample):
                            return True
                    finally:
                        sample[0].close()
    for source_margin in range(EDGE_TRIM_PIXELS + 1):
        cropped: Image.Image | None = None
        source = frame
        if source_margin:
            if (
                frame.width <= source_margin * 2
                or frame.height <= source_margin * 2
            ):
                continue
            cropped = frame.crop(
                (
                    source_margin,
                    source_margin,
                    frame.width - source_margin,
                    frame.height - source_margin,
                )
            )
            source = cropped
        try:
            sample = _preview(source)
            if sample is None:
                continue
            try:
                if _similar(thumbnail[:2], sample):
                    return True
                if source_margin == 0:
                    # VisualInbox can crop the already scaled preview rather
                    # than the source pixels. Check only the documented 3px
                    # inward range, keeping the aspect gate in _similar().
                    preview, _ = sample
                    for display_margin in range(1, EDGE_TRIM_PIXELS + 1):
                        if (
                            preview.width <= display_margin * 2
                            or preview.height <= display_margin * 2
                        ):
                            continue
                        display_crop = preview.crop(
                            (
                                display_margin,
                                display_margin,
                                preview.width - display_margin,
                                preview.height - display_margin,
                            )
                        )
                        try:
                            if _similar(
                                thumbnail[:2],
                                (
                                    display_crop,
                                    display_crop.width / display_crop.height,
                                ),
                            ):
                                return True
                        finally:
                            display_crop.close()
            finally:
                sample[0].close()
        finally:
            if cropped is not None:
                cropped.close()
    return False


def _data_matches(data: bytes, thumbnail: _Thumbnail) -> bool:
    decoded = _decode(data, sample_animation=True)
    if decoded is None:
        return False
    frames, _ = decoded
    try:
        # A single input byte stream is one candidate. A sampled frame match
        # is enough even when an animation repeats a visual frame.
        return any(_frame_matches(frame, thumbnail) for frame in frames)
    finally:
        for frame in frames:
            frame.close()


def _candidate(
    path: Path, thumbnail: _Thumbnail, root: Path | None
) -> bytes | None:
    safe = _safe_file(path, root)
    if safe is None or safe.suffix.casefold() not in _SUFFIXES:
        return None
    data = _read(safe)
    if data is None:
        return None
    return data if _data_matches(data, thumbnail) else None


def _matches(
    paths: Iterable[Path],
    thumbnail: _Thumbnail,
    root: Path | None,
) -> bytes | None:
    found: list[bytes] = []
    for path in paths:
        data = _candidate(path, thumbnail, root)
        if data is not None:
            found.append(data)
            if len(found) > 1:
                return None
    return found[0] if len(found) == 1 else None


def resolve_original(
    directory: str | Path,
    thumbnail: bytes,
    *,
    since: float | None = None,
) -> bytes | None:
    """Resolve one unique direct-child original matching a thumbnail.

    since is an inclusive modification-time lower bound. It is supplied by the
    caller when the selected chat's resource directory has a known recent
    capture window; no implicit newest-file choice is made.
    """

    root = _safe_directory(directory)
    if root is None or not isinstance(thumbnail, (bytes, bytearray)) or not thumbnail:
        return None
    if since is not None:
        if isinstance(since, bool) or not isinstance(since, (int, float)):
            return None

    try:
        since_value = None if since is None else float(since)
    except (OverflowError, ValueError):
        return None
    if since_value is not None and not math.isfinite(since_value):
        return None

    thumbnail_preview = _thumbnail(bytes(thumbnail))
    if thumbnail_preview is None:
        return None

    try:
        paths: list[Path] = []
        for path in root.iterdir():
            if path.suffix.casefold() not in _SUFFIXES or _safe_file(path, root) is None:
                continue
            if since_value is not None:
                try:
                    if path.stat().st_mtime < since_value:
                        continue
                except OSError:
                    continue
            paths.append(path)
        return _matches(paths, thumbnail_preview, root)
    except (OSError, TypeError, ValueError):
        return None
    finally:
        thumbnail_preview[0].close()


def match_original(path: str | Path, thumbnail: bytes) -> bytes | None:
    """Match one caller-selected local image without searching its directory."""

    if not isinstance(thumbnail, (bytes, bytearray)) or not thumbnail:
        return None
    thumbnail_preview = _thumbnail(bytes(thumbnail))
    if thumbnail_preview is None:
        return None
    try:
        return _matches([Path(path)], thumbnail_preview, None)
    finally:
        thumbnail_preview[0].close()


def match_rwtemp(files, thumbnail: bytes) -> bytes | None:
    """RWTemp is shared by chats. Require one recent, detailed photo matching this tile."""
    import cv2
    import numpy as np
    if not files:
        return None
    thumb=_thumbnail(thumbnail)
    if not thumb:
        return None
    try:
        sample=np.asarray(thumb[0])
        found=None
        for path,stamp,size in files:
            if size>MAX_BYTES or not _safe_file(path):
                continue
            data=_read(path)
            if not data or len(data)!=size:
                continue
            try:
                if path.stat().st_mtime_ns!=stamp:
                    continue
            except OSError:
                continue
            decoded=_decode(data)
            if not decoded:
                continue
            frames,info=decoded
            image=frames[0]
            try:
                w,h=thumb[2]
                if info["frames"]!=1 or image.width<w or image.height<h or not _frame_matches(image,thumb):
                    continue
                # Reproduce the inbox's inset before comparing layout. Similar
                # colours alone cannot attribute a shared file to this chat.
                m=EDGE_TRIM_PIXELS
                with image.resize((w+2*m,h+2*m),Image.Resampling.BILINEAR) as tile:
                    with tile.crop((m,m,w+m,h+m)) as inner:
                        with inner.resize(thumb[0].size,Image.Resampling.BILINEAR) as preview:
                            score=cv2.matchTemplate(np.asarray(preview),sample,cv2.TM_CCOEFF_NORMED)[0,0]
                if score<.94:
                    continue
                if found is not None:
                    return None
                found=data
            finally:
                for frame in frames:
                    frame.close()
        return found
    finally:
        thumb[0].close()


def match_bytes(data: bytes, thumbnail: bytes) -> bool:
    """Match an in-memory original against a captured thumbnail."""

    if (
        not isinstance(data, (bytes, bytearray))
        or not data
        or len(data) > MAX_BYTES
        or not isinstance(thumbnail, (bytes, bytearray))
        or not thumbnail
    ):
        return False
    thumbnail_preview = _thumbnail(bytes(thumbnail))
    if thumbnail_preview is None:
        return False
    try:
        return _data_matches(bytes(data), thumbnail_preview)
    finally:
        thumbnail_preview[0].close()
