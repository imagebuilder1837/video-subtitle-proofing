import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import media

TOOLS = media.tools(ROOT)


class TranscriptTest(unittest.TestCase):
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
                "-map",
                "0:a",
                "-map",
                "1:s",
                "-c",
                "copy",
                self.video,
            ],
            check=True,
        )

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
