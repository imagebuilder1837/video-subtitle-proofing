import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import alignment
import checks
import media
import proof

TOOLS = media.tools(ROOT)


def run(article, command, *options):
    args = proof.parser().parse_args([command, "20261216_讲座", "001", *options])
    return proof.run_one(article, args, TOOLS)


class TranscriptTest(unittest.TestCase):
    def test_three_sources_keep_unsubtitled_speech_and_filter_machine_doubts(self):
        screen = [{"t": 0, "end": 1, "text": "甲"}, {"t": 2, "end": 3, "text": "丙"}]
        audio = [
            screen[0],
            {"t": 1, "end": 2, "text": "乙"},
            dict(screen[1], text="丁"),
            {"t": 3, "end": 4, "text": "范围外"},
        ]
        rows = alignment.compare(screen, audio, "甲乙丙")
        a = SimpleNamespace(comparison=lambda: rows, pending=list)
        first, second = run(
            a, "compare", "--range", "--ids", "M0001", "M0003", "--doubts"
        )
        self.assertEqual(
            (first["id"], first["screen"], first["voice"]), ("M0002", "", "乙")
        )
        self.assertEqual(
            (second["screen"], second["voice"], second["draft"]), ("丙", "丁", "丙")
        )
        self.assertIn("声画待辨", second["flags"])
        self.assertEqual(run(a, "compare", "--start", "1", "--end", "2"), [first])

    def test_whisper_overrun_keeps_original_boundaries_and_isolates_outside(self):
        outside = {"t": 10, "end": 13, "text": "片外"}
        result = {"rows": [{"t": 9, "end": 11, "text": "结尾"}, outside]}
        media.bound_transcript(result, 10)
        self.assertEqual(
            result["rows"], [{"t": 9, "end": 10, "original_end": 11, "text": "结尾"}]
        )
        self.assertEqual(result["outside"], [outside])


class ToolPathsTest(unittest.TestCase):
    def test_path_for_media_and_local_config_for_recognition(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, PATH=str(root), MODELS="模型"))
        for name in ("ffmpeg.exe", "ffprobe.exe", "PaddleOCR-json.exe"):
            (root / name).touch()
        config = {
            "ffmpeg": "old.exe",
            "ffprobe": "old.exe",
            "whisper": "ASR/Whisper.dll",
            "model": "$MODELS/voice.bin",
        }
        (root / "tools.local.json").write_text(json.dumps(config), encoding="utf8")
        tools = media.tools(root)
        self.assertEqual(tools["ffmpeg"], root / "ffmpeg.exe")
        self.assertEqual(tools["ffprobe"], root / "ffprobe.exe")
        self.assertEqual(tools["whisper"], root / "ASR/Whisper.dll")
        self.assertEqual(tools["model"], root / "模型/voice.bin")
        self.assertIsNone(tools["ocr"])


@unittest.skipUnless(TOOLS["ffmpeg"], "需要 FFmpeg")
class MediaTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.sub = self.directory / "外挂 字幕.srt"
        self.sub.write_text(
            "1\n00:00:00,125 --> 00:00:01,875\n<b>第一行</b>\n第二行\n",
            encoding="utf-8",
        )
        self.video = self.directory / "带 字幕.mkv"
        subprocess.run(
            [
                TOOLS["ffmpeg"],
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "sine=duration=2",
                "-i",
                self.sub,
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=320x180:rate=20:duration=2",
                "-map",
                "0:a",
                "-map",
                "1:s",
                "-map",
                "2:v",
                "-c:a",
                "copy",
                "-c:v",
                "ffv1",
                "-c:s",
                "copy",
                self.video,
            ],
            check=True,
        )
        self.article = SimpleNamespace(
            cache=self.directory,
            video=self.video,
            state={"duration": 2, "files": {"video": {"sha": "test"}}},
            pending=list,
        )

    def test_compact_pages_and_full_frames_share_ids_and_times(self):
        a = self.article
        screen = {
            "profile": {"roi": [0, 0.8, 1, 1]},
            "candidates": [{"times": [0.25, 1.5]}],
        }
        job = {"tag": "试校"}
        a.path = self.directory
        a.get = {"screen": screen, "session": job}.get
        rows = [
            {"id": f"M{i + 1:04}", "t": i / 20, "end": (i + 1) / 20, "at": i / 20}
            for i in range(35)
        ]
        a.comparison = lambda: rows
        a.reference = lambda: [dict(rows[3], id="L001-0007")]
        batch = run(a, "sheet", "--compact")
        self.assertLess(len(batch["sheets"]), len(run(a, "sheet")["sheets"]))
        self.assertEqual(batch["frames"], len(rows))
        points = [p for page in batch["pages"] for p in page["items"]]
        self.assertEqual(
            [(p["id"], p["at"]) for p in points], [(r["id"], r["at"]) for r in rows]
        )
        scene = run(a, "sheet", "--scene", "--ids", "C0001", "--start", "1")
        frames = run(a, "frame", "--ids", "M0003", "L001-0007", "C0001")
        self.assertEqual(
            [(p["id"], p["at"]) for p in frames],
            [("M0003", 0.1), ("L001-0007", 0.15), ("C0001", 0.25), ("C0001", 1.5)],
        )
        self.assertEqual(scene["pages"][0]["items"], [{"id": "C0001", "at": 1.5}])
        self.assertTrue(all(p["file"].is_file() for p in frames))
        last, first = (p["file"].read_bytes() for p in run(a, "frame", "1.5", "0.25"))
        self.assertNotEqual(first, last)
        self.assertEqual(run(a, "frame", "1.5").read_bytes(), last)
        version = checks.save_preview(a, job["tag"], [dict(rows[20], id="L001-0007")])
        page = run(a, "sheet", "--preview", version)["pages"][0]
        point = run(a, "frame", "--preview", version, "--ids", "L001-0007")[0]
        self.assertEqual((page["items"][0]["at"], point["at"]), (1, 1))

    @unittest.skipUnless(TOOLS["ffprobe"], "需要 ffprobe")
    def test_overlapping_fast_clips_use_original_timeline_and_stop_at_end(self):
        a = self.article
        parts = run(
            a, "clip", "0.25", "--segment", "1", "--overlap", "0.5", "--speed", "2"
        )
        self.assertEqual(
            [(p["t"], p["end"]) for p in parts], [(0.25, 1.25), (0.75, 1.75), (1.25, 2)]
        )
        for p in parts:
            duration = float(media.probe(p["file"], TOOLS)["format"]["duration"])
            self.assertAlmostEqual(duration, (p["end"] - p["t"]) / 2, delta=0.1)
        self.assertNotEqual(parts[0]["file"], run(a, "clip", "0.25", "1.25"))
        with self.assertRaises(ValueError):
            run(a, "clip", "--segment", "1", "--overlap", "1")

    def test_subtitles_by_absolute_stream_index_match_sidecar(self):
        expected = [{"t": 0.125, "end": 1.875, "text": "第一行\n第二行"}]
        self.assertEqual(media.subtitles(self.sub, TOOLS), expected)
        self.assertEqual(media.subtitles(self.video, TOOLS, stream=1), expected)

    @unittest.skipUnless(TOOLS["ffprobe"], "需要 ffprobe")
    def test_clip_past_end_preserves_previous_audio(self):
        dest = self.directory / "原声.mp3"
        media.clip(self.video, TOOLS, 0.5, 1.5, dest)
        self.assertAlmostEqual(
            float(media.probe(dest, TOOLS)["format"]["duration"]), 1.0, delta=0.1
        )
        audio = dest.read_bytes()
        with self.assertRaises(RuntimeError):
            media.clip(self.video, TOOLS, 3, 4, dest)
        self.assertEqual(dest.read_bytes(), audio)
