import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import av
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import alignment
import vision


class VisionTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.video = Path(directory) / "画面.mkv"
        engine = self.enterContext(patch("vision._engine"))
        self.pipe = engine.return_value.__enter__.return_value
        self.pipe.runBytes.return_value = {"code": 101}

    def write(self, *images):
        with av.open(str(self.video), "w") as output:
            stream = output.add_stream("ffv1", rate=4)
            stream.codec_context.width, stream.codec_context.height = 320, 180
            stream.codec_context.pix_fmt = "bgr0"
            for image in images:
                for _ in range(4):
                    output.mux(
                        stream.encode(av.VideoFrame.from_ndarray(image, format="bgr24"))
                    )
            output.mux(stream.encode())

    def test_external_cues_keep_opening_gap_and_neighboring_table_frames(self):
        dark = np.zeros((180, 320, 3), np.uint8)
        grid = dark.copy()
        grid[20:150:20, 30:291] = 255
        grid[20:141, 30:291:65] = 255
        self.write(dark, dark, grid, 255 - grid)
        options = {"subtitles": False, "cues": [{"t": 1, "end": 4}]}
        data = vision.scan(self.video, options, Path("ocr"))
        self.assertEqual(data["rows"], [])
        opening, table = data["candidates"]
        self.assertEqual(opening["reason"], "字幕空档")
        self.assertLess(opening["times"][0], 1)
        self.assertEqual(table["reason"], "疑似表格线")
        self.assertEqual([int(t) for t in table["times"]], [2, 3])

    def test_repeated_subtitle_after_silence_starts_a_new_row(self):
        blank = np.zeros((180, 320, 3), np.uint8)
        caption = blank.copy()
        cv2.putText(
            caption, "TEST", (100, 165), cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 255), 2
        )
        self.write(caption, blank, caption)
        line = {
            "text": "TEST",
            "score": 0.95,
            "box": [[98, 5], [185, 5], [185, 33], [98, 33]],
        }
        self.pipe.runBytes.return_value = {"code": 100, "data": [line]}
        options = {"roi": [0, 0.75, 1, 1], "color": "#FFFF00"}
        data = vision.scan(self.video, options, Path("ocr"))
        self.assertEqual([(r["t"], r["end"]) for r in data["rows"]], [(0, 1), (2, 3)])

    def test_continuous_identical_ocr_keeps_both_samples(self):
        caption = np.zeros((180, 320, 3), np.uint8)
        cv2.putText(caption, "TEST", (100, 165), 0, 1, (0, 255, 255), 2)
        self.write(*[caption] * 8)
        line = {"text": "TEST", "score": 0.95, "box": [[98, 5], [185, 33]]}
        self.pipe.runBytes.return_value = {"code": 100, "data": [line]}
        result = vision.scan(
            self.video, {"roi": [0, 0.75, 1, 1], "color": "#FFFF00"}, Path("ocr")
        )
        (first,) = result["rows"]
        self.assertEqual(
            [(x["t"], x["end"]) for x in first["samples"]], [(0, 6), (6, 8)]
        )

    def test_static_scene_covers_each_gap(self):
        blank = np.zeros((180, 320, 3), np.uint8)
        self.write(*[blank] * 5)
        cues = [{"t": 1, "end": 2}, {"t": 3, "end": 4}]
        result = vision.scan(
            self.video, {"subtitles": False, "cues": cues}, Path("ocr")
        )
        self.assertEqual(
            [int(t) for c in result["candidates"] for t in c["times"]], [0, 2, 4]
        )

    def test_persistent_digit_change_splits_one_caption(self):
        images = []
        for year in ("1911", "1912"):
            image = np.zeros((180, 320, 3), np.uint8)
            cv2.putText(image, "YEAR: " + year, (60, 165), 0, 0.8, (0, 255, 255), 2)
            images.append(image)
        self.write(*images)

        def recognize(png):
            image = cv2.imdecode(np.frombuffer(png, np.uint8), 1)
            if image.shape[0] > 50:
                return {"code": 101}
            year = "1911" if np.array_equal(image, images[0][135:]) else "1912"
            return {
                "code": 100,
                "data": [{"text": year, "score": 1, "box": [[50, 0], [250, 44]]}],
            }

        self.pipe.runBytes.side_effect = recognize
        result = vision.scan(
            self.video, {"roi": [0, 0.75, 1, 1], "color": "#FFFF00"}, Path("ocr")
        )
        rows = alignment.compare(result["rows"], [])
        self.assertEqual([r["near"] for r in rows], ["M0001", "M0001"])
        self.assertEqual(
            [(r["t"], r["text"]) for r in result["rows"]], [(0, "1911"), (1, "1912")]
        )
