"""Offline tests for content-only local sticker keys."""
from __future__ import annotations

from io import BytesIO
import unittest

from PIL import Image, ImageDraw

from studio_sticker_keys import frame_keys


def png(color, *, size=(18, 13), text=""):
    image = Image.new("RGBA", size, color)
    if text:
        ImageDraw.Draw(image).text((1, 1), text, fill=(255, 255, 255, 255))
    out = BytesIO()
    image.save(out, format="PNG")
    image.close()
    return out.getvalue()


def gif(colors, *, duration=80):
    frames = [Image.new("RGBA", (18, 13), color) for color in colors]
    out = BytesIO()
    frames[0].save(out, format="GIF", save_all=True, append_images=frames[1:],
                   duration=duration, loop=0)
    for frame in frames:
        frame.close()
    return out.getvalue()


class StickerKeyTests(unittest.TestCase):
    def test_static_key_is_stable_across_png_metadata_and_encoding(self):
        first = png((30, 50, 70, 255))
        second_image = Image.open(BytesIO(first)).convert("RGB")
        out = BytesIO()
        second_image.save(out, format="PNG", pnginfo=None)
        second_image.close()
        self.assertEqual(frame_keys(first), frame_keys(out.getvalue()))
        self.assertEqual(len(frame_keys(first)), 1)
        self.assertTrue(frame_keys(first)[0].startswith("s:"))

    def test_static_key_changes_for_subtitle_or_colour(self):
        base = png((30, 50, 70, 255))
        self.assertNotEqual(frame_keys(base), frame_keys(png((30, 50, 71, 255))))
        self.assertNotEqual(frame_keys(base), frame_keys(png((30, 50, 70, 255), text="hi")))

    def test_animated_key_requires_the_whole_sampled_sequence(self):
        colors = [(20, 30, 40), (50, 60, 70), (80, 90, 100)]
        same = gif(colors)
        different_middle = gif([colors[0], (51, 60, 70), colors[2]])
        different_order = gif([colors[2], colors[1], colors[0]])
        self.assertEqual(len(frame_keys(same)), 1)
        self.assertTrue(frame_keys(same)[0].startswith("a:"))
        self.assertEqual(frame_keys(same), frame_keys(gif(colors, duration=500)))
        self.assertNotEqual(frame_keys(same), frame_keys(different_middle))
        self.assertNotEqual(frame_keys(same), frame_keys(different_order))

    def test_loop_recognizes_a_shifted_starting_frame(self):
        colors = [(20, 30, 40), (50, 60, 70), (80, 90, 100)]
        self.assertEqual(frame_keys(gif(colors)), frame_keys(gif(colors[1:]+colors[:1])))

    def test_animated_key_does_not_match_a_single_shared_frame(self):
        colors = [(20, 30, 40), (50, 60, 70), (80, 90, 100)]
        self.assertNotEqual(frame_keys(gif(colors)), frame_keys(gif([colors[0], (0, 0, 0), colors[2]])))

    def test_invalid_data_is_a_non_blocking_miss(self):
        for value in (b"", b"not an image", None, object()):
            self.assertEqual(frame_keys(value), ())


if __name__ == "__main__":
    unittest.main()
