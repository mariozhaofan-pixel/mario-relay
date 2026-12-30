"""Standalone dark-theme bubble geometry helpers.

The historical module name is retained for callers that already import it.
Only frame geometry is exposed. No account, title, grant or runtime state is
bundled in the public repository.
"""
from __future__ import annotations

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = None
    np = None


def _need_image():
    if cv2 is None or np is None:
        raise RuntimeError("install numpy and opencv-python for frame inspection")


def red(block):
    """Return whether a small crop contains the red title marker."""
    _need_image()
    b, g, r = cv2.split(block)
    return int(np.count_nonzero((r > 179) & (g < 122) & (b < 122))) > 40


def boxes(frame, right):
    """Find dark-theme message bubbles on one side of a 362x912 frame."""
    _need_image()
    b, g, r = cv2.split(frame[80:770].astype(np.int16))
    if right:
        mask = (g - r > 70) & (g - b > 23) & (g > 135)
    else:
        mask = ((g >= 39) & (g <= 89) & (abs(g - b) <= 7) & (abs(g - r) <= 7))
    parts = cv2.connectedComponentsWithStats(mask.astype("uint8"))[2][1:]
    result = []
    for x, y, w, h, area in parts:
        x, y, w, h, area = map(int, (x, y + 80, w, h, area))
        if not (30 <= w <= 242 and 31 <= h <= 180 and area >= w * h * .64 and
                81 < y and y + h < 769):
            continue
        if abs(x + w - 294) <= 4 if right else abs(x - 66) <= 3:
            result.append((x, y, w, h))
    return result
