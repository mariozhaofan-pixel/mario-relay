"""Small, content-only keys for reusing local visual understanding.

The key is deliberately derived from decoded pixels, never from a Weixin
message id, sender, file name, or path.  The module keeps no image data after
``frame_keys`` returns.  A static image produces one exact-content key.  An
animated image produces one sequence key containing all sampled frames, so a
single shared frame cannot make two animations look like the same asset.
"""
from __future__ import annotations

from hashlib import sha256
from io import BytesIO

from PIL import Image, ImageOps


_VERSION = b"mario-sticker-key-v1\0"


def _digest(image: Image.Image) -> bytes:
    """Return an exact digest of a normalized RGBA image and its dimensions."""
    normalized = ImageOps.exif_transpose(image).convert("RGBA")
    try:
        width, height = normalized.size
        header = width.to_bytes(4, "big") + height.to_bytes(4, "big")
        return sha256(header + normalized.tobytes()).digest()
    finally:
        normalized.close()


def frame_keys(data: bytes) -> tuple[str, ...]:
    """Return a stable local key for one PNG/JPEG/GIF visual.

    Static visuals use exact decoded RGBA pixels.  Animated visuals are
    represented by at most three evenly spaced frames and their original
    frame count.  The sequence digest is the only animated key returned, so a
    caller can reuse it only when every sampled frame matches.  Invalid or
    unsupported data returns an empty tuple and never interrupts monitoring.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)) or not data:
        return ()
    try:
        with Image.open(BytesIO(bytes(data))) as image:
            if image.width * image.height > 16_000_000:
                return ()
            count = int(getattr(image, "n_frames", 1) or 1)
            if count <= 1:
                digest = _digest(image)
                return ("s:" + digest.hex(),)

            positions = sorted({0, round((count - 1) / 2), count - 1})
            frame_digests: list[bytes] = []
            for position in positions:
                image.seek(position)
                frame_digests.append(_digest(image))
            # The capture inbox samples a rolling window of a loop. Its start
            # phase can differ even when every frame and their order match.
            if image.info.get("loop") == 0 and count <= 3:
                frame_digests = min(frame_digests[i:] + frame_digests[:i] for i in range(count))
            sequence = sha256(_VERSION + count.to_bytes(8, "big") + b"".join(frame_digests)).hexdigest()
            return ("a:" + sequence,)
    except (OSError, ValueError, TypeError, EOFError, AttributeError, OverflowError, Image.DecompressionBombError):
        return ()
