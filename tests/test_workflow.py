import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import alignment
import positioning
import proof
import reports
import review
import workspace as ws
from manuscript import parse


def row(t, text):
    return {"text": text, "t": t, "end": t + 1}


class PositionTest(unittest.TestCase):
    def test_unsubtitled_sentence_keeps_the_voice_time(self):
        screen = [row(0, "甲"), row(90, "丙")]
        audio = [screen[0], row(55, "补录语句"), screen[1]]
        rows = alignment.compare(screen, audio)
        mapping = positioning.align(rows, ["甲，补录语句。丙。"])
        self.assertEqual(positioning.locate(mapping, "补录语句")[0]["t"], 55)
        self.assertEqual(positioning.locate(mapping, "语句丙")[0]["end"], 91)

    def test_edit_only_realigns_changed_paragraph(self):
        rows = [row(0, "第一段"), row(2, "第二段"), row(4, "第三段")]
        original = positioning.align(rows, ["第一段", "第二段", "第三段"])
        new = positioning.align(rows, ["第一段", "经过查证第二段", "第三段"])
        self.assertEqual(new[0], original[0])
        self.assertEqual(new[2]["t"], original[2]["t"])
        self.assertEqual(new[2]["body"], original[2]["body"])
        self.assertEqual(positioning.locate(new, "经过查证")[0]["t"], 2)
        doc = parse("## 章节名称\n![地图](图(一).jpg)")
        self.assertEqual(doc["images"], ["%E5%9B%BE(%E4%B8%80).jpg"])
        self.assertEqual(doc["paras"], [])


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for module in (ws, proof):
            self.enterContext(patch.object(module, "ROOT", self.root))
        self.real_recognize = ws.recognize
        self.project = ws.init("20261216_讲座")
        self.file = self.root / "第 1 讲.mp4"
        self.file.write_bytes(b"film")
        self.draft = self.file.with_suffix(".md")
        self.draft.write_text("旧稿", encoding="utf8")
        self.tools = ws.media.tools(self.root)
        self.enterContext(
            patch.object(ws.media, "probe", return_value={"format": {"duration": 10}})
        )
        self.recognize = self.enterContext(
            patch.object(ws, "recognize", return_value={"rows": [row(1, "内容")]})
        )

    def start(self):
        ws.register(self.project, [self.file])
        a = ws.Article(self.project, 1)
        self.assertEqual(ws.prepare(a, self.tools), ["audio", "screen", "compare"])
        return a

    def test_changed_input_keeps_confirmed_line_and_only_updates_dependencies(self):
        a = self.start()
        self.assertEqual(ws.prepare(a, self.tools), [])
        reference = dict(row(1, "人工确认"), id="L-1", pictures=["a.jpg"])
        a.put("reference", {"video": ws.sha(a.video), "rows": [reference]})
        ws.save(a.file("draft"), "修订")
        self.assertEqual(ws.prepare(a, self.tools), ["compare"])
        self.assertEqual(a.comparison()[0]["text"], "内容")
        match = a.reference()[0]
        self.assertEqual(
            [match["id"], match["text"], match["pictures"]],
            ["L-1", "人工确认", ["a.jpg"]],
        )
        a.options.update(roi=[0, 0.8, 1, 1])
        self.assertEqual(ws.prepare(a, self.tools), ["screen", "compare"])

    def test_manual_edit_survives_concurrent_finish_and_replacement_marks_stale(self):
        a = self.start()
        work = review.begin(a, "甲")
        with self.assertRaises(ValueError):
            review.begin(a, "乙")
        ws.save(
            work / "记录.json",
            {"read": True, "method": "按需核对", "checks": [], "notes": []},
        )
        ws.save(work / "稿件.md", "拟稿")
        ws.save(a.final, "手改")
        with self.assertRaises(ValueError):
            review.complete(a, "甲")
        self.assertEqual(a.markdown(), "手改")
        review.complete(a, "甲", shelve=True)
        work = review.begin(a, "乙")
        self.assertEqual(ws.read(work / "稿件.md"), "手改")
        ws.save(
            work / "记录.json",
            {"read": True, "method": "按需核对", "checks": [], "notes": []},
        )
        review.complete(a, "乙")
        self.assertEqual(a.status(self.tools)["status"], "已校对")
        a.video.write_bytes(b"changed film")
        ws.prepare(a, self.tools)
        self.assertEqual(a.status(self.tools)["status"], "待复核")

    def test_failed_import_is_retryable_and_track_wins_over_sidecar(self):
        self.file.with_suffix(".srt").write_bytes(b"extra")
        with (
            patch.object(ws.shutil, "copy2", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            ws.register(self.project, [self.file], track=3)
        ws.register(self.project, [self.file], track=3)
        a = ws.Article(self.project, 1)
        with (
            patch("vision.scan", return_value={}),
            patch.object(ws.media, "subtitles", return_value=[row(1, "选轨")]) as subs,
        ):
            self.tools["ocr"] = self.file
            result = self.real_recognize(a, self.tools, "screen", {})
            subs.assert_called_once_with(a.video, self.tools, 3)
            self.assertEqual(result["rows"][0]["text"], "选轨")

    def test_explicit_transcription_leaves_hard_subtitles_independent(self):
        sub = self.file.with_suffix(".srt")
        ws.save(sub, "转写")
        ws.register(self.project, [self.file], transcript=sub)
        a = ws.Article(self.project, 1)
        self.tools["ocr"] = self.file
        with patch("vision.scan", return_value={"rows": [row(1, "硬字幕")]}) as scan:
            result = self.real_recognize(a, self.tools, "screen", {})
            self.assertEqual(result["source"], "画面识别")
            self.assertTrue(scan.call_args.args[1].get("subtitles", True))

    def finish(self, a, text, notes=()):
        work = review.begin(a, "甲")
        ws.save(work / "稿件.md", text)
        ws.save(
            work / "记录.json",
            {"read": True, "method": "通读", "checks": [], "notes": notes},
        )
        review.complete(a, "甲")

    def test_first_delivery_and_cache_rebuild_preserve_times(self):
        ws.media.probe.return_value["format"]["duration"] = 20
        self.recognize.return_value = {
            "rows": [row(1, "第一句"), row(8, "第二句"), row(16, "第三句")]
        }
        a = self.start()
        text = "## 小结\n第一句（编者注：说明）第二句\n## 小结\n第三句"
        self.finish(
            a,
            text,
            [dict(row(t, "小结"), type="标题") for t in (0, 14)]
            + [dict(row(1, "说明"), type="编者注", source="原片")],
        )

        def run(cmd, **fields):
            return proof.run_one(a, SimpleNamespace(cmd=cmd, **fields), self.tools)

        for _ in range(2):
            self.assertEqual(run("find", query="第一句（编者注：说明）")[0]["t"], 1)
            self.assertEqual([r["t"] for r in run("find", query="小结")], [0, 14])
            self.assertEqual(run("sync", rebuild=False)["changes"], 0)
            self.assertEqual(run("find", query="第三句")[0]["t"], 16)
            self.assertEqual(run("verify")["rows"], 3)
            self.assertIn("00:00:08,000", ws.read(run("export", channel="audio")))
            proof.cache(self.project, "001", True)
            self.recognize.side_effect = AssertionError

    def edit(self, a, text, changes=(), **fields):
        work = review.begin(a, "甲")
        ws.save(work / "稿件.md", text)
        ws.save(work / "校准.json", dict(ws.load(work / "校准.json"), changes=changes))
        ws.save(
            work / "记录.json", dict(ws.load(work / "记录.json"), read=True, **fields)
        )
        return work

    def test_preview_split_merge_and_deleted_numbers_never_reused(self):
        a = self.start()
        self.finish(a, "内容")
        old = a.reference()[0]["id"]
        self.edit(
            a,
            "内容",
            [
                {
                    "from": [old],
                    "to": [
                        dict(row(1, "内"), quote="内"),
                        dict(row(2, "容"), quote="容"),
                    ],
                }
            ],
        )
        preview = review.complete(a, "甲", preview=True)
        self.assertEqual(preview["rows"], 2)
        self.assertEqual(a.reference()[0]["id"], old)
        review.complete(a, "甲")
        split = [r["id"] for r in a.reference()]
        self.assertEqual(a.get("reference")["history"][old]["to"], split)
        self.edit(a, "内容", [{"from": split, "to": [{"source": "内容"}]}])
        review.complete(a, "甲")
        merged = a.reference()[0]["id"]
        self.assertNotIn(merged, [old, *split])
        for key in split:
            self.assertEqual(a.get("reference")["history"][key]["to"], [merged])
        self.edit(
            a,
            "新句",
            [
                {"from": [merged], "to": []},
                {"from": [], "to": [dict(row(4, "新句"), source="新句")]},
            ],
        )
        review.complete(a, "甲")
        self.assertEqual(a.get("reference")["history"][merged]["to"], [])
        self.assertGreater(a.reference()[0]["id"], merged)

    def test_ambiguous_supplement_and_full_coverage_survive_cache_rebuild(self):
        a = self.start()
        note = {
            "type": "原声补录",
            "t": 0.1,
            "end": 0.3,
            "text": "一",
            "lines": ["M0001"],
        }
        checks = [
            {"kind": "看图", "lines": ["L001-0001"], "result": "字幕少字"},
            {"kind": "听音", "t": 0, "end": 4, "result": "第一段"},
        ]
        work = self.edit(a, "一字一句", notes=[note], checks=checks, mode="全量")
        with self.assertRaisesRegex(ValueError, "匹配 2 处"):
            review.complete(a, "甲")
        note["right"] = "句"
        record = dict(ws.load(work / "记录.json"), notes=[note])
        ws.save(work / "记录.json", record)
        with self.assertRaisesRegex(ValueError, "连续覆盖"):
            review.complete(a, "甲")
        record["checks"].append({"kind": "听音", "t": 4, "end": 10, "result": "第二段"})
        ws.save(work / "记录.json", record)
        review.complete(a, "甲")
        proof.cache(self.project, "001", True)
        self.assertEqual(positioning.find(a, "一")[0]["t"], 0.1)
        self.assertEqual(a.get("review")["notes"][0]["span"], [2, 3])
        self.assertEqual(review.verify(a, self.tools)["coverage"]["heard"], [[0, 10]])
        self.edit(a, "一字一句。")
        review.complete(a, "甲")
        self.assertEqual(review.verify(a, self.tools)["coverage"]["viewed"], 1)

    def test_interrupted_finish_replays_checked_snapshot(self):
        a = self.start()
        work = self.edit(a, "内容。")
        original = a.put

        def interrupt(name, data):
            if name == "review":
                raise OSError("磁盘已满")
            original(name, data)

        with patch.object(a, "put", side_effect=interrupt), self.assertRaises(OSError):
            review.complete(a, "甲")
        ws.save(work / "稿件.md", "未核实的新文字")
        review.complete(a, "甲")
        self.assertEqual(a.markdown(), "内容。")
        self.assertEqual(review.verify(a, self.tools)["rows"], 1)

    def test_opt_in_exports_survive_edit_refresh_and_failure(self):
        a = self.start()
        a.put("screen", {"rows": []})
        a.state["results"]["screen"] = ws.signature(a.get("screen"))
        a.put("state", a.state)
        self.finish(a, "内容")
        reports.publish(self.project, self.tools)
        self.assertFalse((self.project / "声画差异.html").exists())
        page = reports.publish(self.project, self.tools, True)
        table = self.project / "对照/逐句对照/001.tsv"
        self.assertIn("内容", ws.read(table))
        ws.save(a.final, "新内容")
        reports.publish(self.project, self.tools)
        self.assertIn("新内容", ws.read(table))
        complete = ws.sha(page)
        a.storage("audio").unlink()
        with self.assertRaisesRegex(ValueError, "001"):
            reports.publish(self.project, self.tools)
        self.assertEqual(ws.sha(page), complete)
        self.assertEqual(a.markdown(), "新内容")

    def test_missing_or_out_of_range_positions_block_delivery(self):
        ws.register(self.project, [self.file])
        a = ws.Article(self.project, 1)
        for rows in ([], [row(45, "口播")], [row(1, "口"), row(1, "播")]):
            self.recognize.return_value = {"rows": rows}
            ws.prepare(a, self.tools, force=True)
            with self.assertRaises(ValueError):
                self.finish(a, "口播")
            review.complete(a, "甲", shelve=True)

    def test_new_material_retains_confirmation_and_compares_to_last_review(self):
        a = self.start()
        self.finish(a, "内容")
        a.options["color"] = "#FFFFFF"
        self.assertIn("screen", a.status(self.tools)["updates"])
        ws.prepare(a, self.tools)
        self.assertNotIn("建议复查", a.status(self.tools)["notices"])
        for text in ("首次修订", "二次修订"):
            self.recognize.return_value = {"rows": [row(1, text)]}
            ws.prepare(a, self.tools, "screen", True)
            status = a.status(self.tools)
            self.assertEqual(status["status"], "已校对")
            self.assertIn("建议复查", status["notices"])
            self.assertEqual(a.differences()["screen.rows"][0]["from"], ["内容"])
        self.finish(a, "内容")
        self.assertFalse(a.differences())

    def test_sidecar_change_and_draft_edit_have_distinct_effects(self):
        ws.save(self.file.with_suffix(".srt"), "原字幕")
        a = self.start()
        self.finish(a, "内容")
        ws.save(a.file("draft"), "重新分段")
        self.assertEqual(ws.prepare(a, self.tools), ["compare"])
        self.assertNotIn("建议复查", a.status(self.tools)["notices"])
        ws.save(a.file("subtitle"), "更换后的字幕")
        self.assertEqual(a.status(self.tools)["pending"], ["screen"])
        self.assertEqual(ws.prepare(a, self.tools), ["screen", "compare"])
        state = a.status(self.tools)
        self.assertEqual(state["status"], "已校对")
        self.assertIn("建议复查", state["notices"])

    def test_cache_removal_preserves_project_and_separate_episodes(self):
        a = self.start()
        other = self.root / ".cache" / self.project.name / "002" / "b.jpg"
        ws.save(a.cache / "a.jpg", "one")
        ws.save(other, "two")
        self.assertGreaterEqual(proof.cache(self.project, "001", True)["bytes"], 3)
        self.assertEqual(ws.read(other), "two")
        self.assertEqual(ws.prepare(a, self.tools), ["compare"])
        self.assertEqual(ws.read(a.file("draft")), "旧稿")
        with self.assertRaises(ValueError):
            ws.directory("20261216_a/../../target")
