import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Event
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

    def test_claim_respects_order_scope_locks_and_current_state(self):
        first = self.start()
        other = self.root / "第二讲.mp4"
        other.write_bytes(b"other")
        ws.register(self.project, [other])
        second = ws.Article(self.project, 2)

        def claim(*numbers):
            return review.claim(self.project, numbers, "乙", self.tools)

        for scope in [(), ("1", ""), ("001", "003")]:
            with self.assertRaises(ValueError):
                claim(*scope)
        self.assertIsNone(claim("2")["id"])
        self.assertFalse(first.get("session"))
        ws.prepare(second, self.tools)
        with second.guard():
            result = claim("002", "1")
            self.assertEqual(result["skipped"], {"002": "占用"})
            self.assertEqual(result["id"], "001")
        review.complete(first, "乙", shelve=True)
        self.assertEqual(claim("2", "001")["id"], "002")
        self.finish(first, "内容")
        self.assertIsNone(claim("1", "2")["id"])
        self.assertEqual(review.verify(first, self.tools)["owner"], "甲")
        ws.save(first.final, "手改")
        self.assertEqual(ws.read(claim("1")["work"] / "稿件.md"), "手改")

    def test_concurrent_claimants_share_one_available_article(self):
        a = self.start()
        gate = Barrier(3)

        def claim(owner):
            gate.wait(5)
            return review.claim(self.project, [a.id], owner, self.tools)

        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(claim, ["甲", "乙", "丙"]))
        self.assertFalse(any(r["errors"] for r in results))
        winners = [r["owner"] for r in results if r["id"]]
        self.assertEqual(winners, [a.status(self.tools)["owner"]])

    def test_claim_skips_article_finished_between_scan_and_lock(self):
        a = self.start()
        guard = a.guard

        def finish_before_lock(article):
            self.finish(a, "内容")
            return guard()

        with patch.object(ws.Article, "guard", finish_before_lock):
            result = review.claim(self.project, [1], "乙", self.tools)
        self.assertEqual(result["skipped"], {"001": "已校对"})
        self.assertEqual(review.verify(a, self.tools)["owner"], "甲")

    def test_prepare_overlaps_channels_and_resumes_after_one_article_fails(self):
        other = self.root / "第二讲.mp4"
        other.write_bytes(b"other")
        ws.register(self.project, [self.file, other])
        second_audio, first_screen = Event(), Event()

        def recognize(a, tools, stage, info):
            if (a.id, stage) == ("002", "audio"):
                second_audio.set()
                self.assertTrue(first_screen.wait(5))
            if (a.id, stage) == ("001", "screen"):
                first_screen.set()
                self.assertTrue(second_audio.wait(5))
                raise RuntimeError("画面失败")
            return {"rows": [row(1, "内容")]}

        args = proof.parser().parse_args(["prepare", self.project.name])
        self.recognize.side_effect = recognize
        with patch.object(proof, "emit") as output:
            self.assertEqual(proof.run_articles(self.project, args, self.tools), 1)
            self.assertIn("画面失败", output.call_args_list[0].args[0]["error"])
            self.assertEqual(output.call_args.args[0]["result"]["status"], "待审稿")
            self.recognize.reset_mock(side_effect=True)
            self.assertEqual(proof.run_articles(self.project, args, self.tools), 0)
            self.recognize.assert_called_once()
            self.assertEqual(self.recognize.call_args.args[2], "screen")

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

    def test_scoped_body_drives_comparison_and_review_but_full_file_detects_conflicts(
        self,
    ):
        ws.save(self.draft, "作者甲\n草稿起点\n内容")
        a = self.start()
        self.assertIn("作者甲", a.comparison()[0]["draft"])
        manifest = self.project / "project.json"
        config = ws.load(manifest)
        config["body_after"] = {"draft": "草稿起点\n", "final": "正文起点\n"}
        ws.save(manifest, config)
        a = ws.Article(self.project, 1)
        self.assertEqual(a.comparison()[0]["draft"], "内容")
        text = "作者甲\n正文起点\n内容。"
        self.finish(a, text)
        self.assertEqual(a.markdown(), text)
        self.assertEqual(a.reference()[0]["text"], "内容。")
        self.assertFalse(a.get("review")["revisions"])
        ws.save(a.final, text.replace("甲", "乙"))
        self.assertEqual(review.verify(a, self.tools)["state"], "已校对")
        self.assertFalse(positioning.updated(a))
        self.assertFalse(positioning.find(a, "作者乙"))
        config["body_after"]["final"] = "起点\n"
        ws.save(manifest, config)
        a = ws.Article(self.project, 1)
        self.assertEqual(a.status(self.tools)["status"], "已校对")
        self.edit(a, text)
        ws.save(a.final, text.replace("甲", "丙"))
        with self.assertRaisesRegex(ValueError, "编辑期间"):
            review.complete(a, "甲")
        review.complete(a, "甲", shelve=True)
        config["body_after"]["final"] = "作者丙\n"
        ws.save(manifest, config)
        a = ws.Article(self.project, 1)
        self.assertEqual(a.status(self.tools)["status"], "待复核")
        self.assertTrue(positioning.find(a, "正文起点"))
        for invalid in ("无界标", "作者丙\n作者丙\n正文", "作者丙\n"):
            ws.save(a.final, invalid)
            with self.assertRaisesRegex(ValueError, "001"):
                positioning.updated(a)
            self.assertEqual(ws.read(a.final), invalid)

    def test_unconfigured_markdown_preserves_the_first_section(self):
        text = "---\nlayout: post\n\n第一节内容。\n\n---\n第二节。"
        self.assertIn("第一节内容。", alignment.plain(text))

    def test_searchable_examples_keep_emphasis_and_deletions(self):
        a = self.start()
        text = (
            "**改稿**\n\n| 修改前 | 修改后 |\n| --- | --- |\n"
            "| 他~~又~~写了 | 他**写**了 |\n\n内容"
        )
        self.finish(a, text, [dict(row(0, "改稿"), type="表格")])
        self.assertEqual(positioning.find(a, "他又写了")[0]["t"], 0)
        self.assertEqual(a.reference()[0]["text"], "内容")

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
        moved = ws.load(preview["file"])["positions"]
        self.assertEqual(moved[old]["from"]["text"], "内容")
        self.assertIsNone(moved[old]["to"])
        self.assertEqual(a.reference()[0]["id"], old)
        review.complete(a, "甲")
        split = [r["id"] for r in a.reference()]
        self.assertEqual([moved[k]["to"]["text"] for k in split], ["内", "容"])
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

    def test_preview_exposes_open_work_and_batch_corrections_without_confirming(self):
        self.recognize.return_value = {"rows": [row(1, "内容"), row(4, "甲")]}
        a = self.start()
        work = review.begin(a, "乙")
        path = work / "校准.json"
        ws.save(path, dict(ws.load(path), replace={"M0001": "原文", "M0002": "乙"}))
        ws.save(work / "稿件.md", "原文乙")
        record = work / "记录.json"
        ws.save(record, dict(ws.load(record), open=["待查"]))
        preview = review.complete(a, "乙", preview=True)
        self.assertFalse(preview["read"])
        self.assertEqual(preview["open"], ["待查"])
        self.assertEqual(preview["calibrations"], 2)
        self.assertTrue(preview["changes"])
        with self.assertRaisesRegex(ValueError, "通读"):
            review.complete(a, "乙")
        self.assertFalse(a.final.exists())
        ws.save(record, dict(ws.load(record), read=True, open=[]))
        review.complete(a, "乙")
        self.assertEqual([r["source"] for r in a.reference()], ["原文", "乙"])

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

    def test_full_review_separates_scenes_lines_and_audio_gaps(self):
        self.recognize.return_value = {
            "rows": [row(1, "甲"), row(4, "乙")],
            "candidates": [dict(row(3, "题板"), times=[3, 3.5], reason="画面文字")],
        }
        a = self.start()
        checks = [
            {"kind": "看图", "t": 0, "end": 10, "result": "扫看场景"},
            {"kind": "看图", "scenes": ["C0001"], "result": "题板"},
            {"kind": "看图", "frames": [3, 5], "result": "原帧"},
            {"kind": "听音", "t": 5, "end": 10, "result": "结尾"},
            {"kind": "听音", "t": 0, "end": 4, "result": "开头"},
        ]
        work = self.edit(a, "甲乙", mode="全量", checks=checks)
        scope = review.complete(a, "甲", preview=True)["coverage"]
        self.assertEqual(scope["missing"], ["L001-0001", "L001-0002"])
        self.assertEqual(scope["screen"], [[0, 10]])
        self.assertEqual(scope["scenes"], ["C0001"])
        self.assertEqual(scope["frames"], [3, 3.5, 5])
        self.assertEqual(scope["unheard"], [[4, 5]])
        with self.assertRaisesRegex(ValueError, "L001-0001"):
            review.complete(a, "甲")
        record = ws.load(work / "记录.json")
        record["checks"] += [
            {
                "kind": "看图",
                "lines": ["M0001", "M0002"],
                "range": True,
                "result": "逐条",
            },
            {"kind": "听音", "t": 3, "end": 6, "result": "中段"},
        ]
        ws.save(work / "记录.json", record)
        review.complete(a, "甲")
        scope = review.verify(a, self.tools)["coverage"]
        self.assertEqual(scope["heard"], [[0, 10]])
        self.assertEqual(scope["viewed"], 2)
        first = a.reference()[0]["id"]
        self.edit(a, "甲乙", [{"from": [first], "to": [{"t": 0}]}], mode="全量")
        scope = review.complete(a, "甲", preview=True)["coverage"]
        self.assertEqual(scope["missing"], [first])
        self.assertEqual(scope["unheard"], [])

    def test_machine_checks_follow_only_reliable_calibration_links(self):
        self.recognize.side_effect = [
            {"source": "无音轨", "rows": []},
            {"rows": [row(1, "甲"), row(2, "乙"), row(4, "丙丁"), row(7, "戊")]},
        ]
        a = self.start()
        changes = [
            {"from": ["M0001", "M0002"], "to": [{"source": "甲乙"}]},
            {"from": [], "to": [{"t": 1.5, "end": 2, "source": "图"}]},
            {
                "from": ["M0003"],
                "to": [
                    {"t": 4, "end": 4.5, "source": "丙"},
                    {"t": 4.5, "end": 5, "source": "丁"},
                ],
            },
        ]
        partial = {
            "kind": "看图",
            "lines": ["M0001", "M0003", "M0004"],
            "result": "对照",
        }
        work = self.edit(a, "甲乙图丙丁戊", changes, mode="全量", checks=[partial])
        scope = review.complete(a, "甲", preview=True)["coverage"]
        self.assertEqual(scope["viewed"], 1)
        merged, added, _, last = scope["missing"]
        record = ws.load(work / "记录.json")
        record["checks"].append({"kind": "看图", "lines": ["M0002"], "result": "补查"})
        ws.save(work / "记录.json", record)
        scope = review.complete(a, "甲", preview=True)["coverage"]
        self.assertNotIn(merged, scope["missing"])
        self.assertEqual(len(scope["missing"]), 3)
        record["checks"].append(
            {
                "kind": "看图",
                "lines": [added, last],
                "range": True,
                "result": "按底本顺序补查",
            }
        )
        ws.save(work / "记录.json", record)
        review.complete(a, "甲")
        self.assertEqual(review.verify(a, self.tools)["coverage"]["viewed"], 5)

    def test_legacy_confirmation_survives_punctuation_without_inventing_line_checks(
        self,
    ):
        self.recognize.return_value = {"rows": [row(1, "甲"), row(4, "乙")]}
        a = self.start()
        self.finish(a, "甲乙")
        old = a.get("review")
        old.pop("check_version")
        old.update(
            mode="全量",
            checks=[
                {
                    "kind": "看图听音",
                    "media": ["画面", "原声"],
                    "t": 0,
                    "end": 10,
                    "round": old["round"],
                    "result": "全片",
                }
            ],
        )
        a.put("review", old)
        scope = review.verify(a, self.tools)["coverage"]
        self.assertEqual(scope["legacy"], [[0, 10]])
        self.assertEqual(scope["viewed"], 0)
        self.edit(a, "甲，乙。", mode="全量")
        review.complete(a, "甲")
        self.assertEqual(review.verify(a, self.tools)["coverage"]["inherited"], 2)
        work = review.begin(a, "乙")
        ws.save(work / "稿件.md", "甲，丙。")
        record = dict(ws.load(work / "记录.json"), read=True, mode="全量")
        ws.save(work / "记录.json", record)
        scope = review.complete(a, "乙", preview=True)["coverage"]
        self.assertEqual(scope["missing"], ["L001-0002"])
        with self.assertRaisesRegex(ValueError, "L001-0002"):
            review.complete(a, "乙")
        record["checks"] = [
            {"kind": "看图", "lines": scope["missing"], "result": "补查"}
        ]
        ws.save(work / "记录.json", record)
        review.complete(a, "乙")
        checks = a.get("review")["checks"]
        self.assertEqual([c["owner"] for c in checks], ["甲", "乙"])
        self.assertNotIn("lines", checks[0])
        self.assertEqual(review.verify(a, self.tools)["coverage"]["viewed"], 1)

    def test_ordered_release_binds_reviewed_work_and_allows_publication_fields(self):
        self.start()
        path = self.project / "project.json"
        ws.save(path, dict(ws.load(path), body_after={"final": "正文起点\n"}))
        a = ws.Article(self.project, 1)
        text = "初稿\n正文起点\n内容。"
        work = self.edit(a, text, open=["待核对"])
        review.complete(a, "甲", preview=True)
        with self.assertRaisesRegex(ValueError, "待解决"):
            review.complete(a, "甲", ready=True)
        with self.assertRaisesRegex(ValueError, "轮次"):
            review.complete(a, None, accept=work.name)
        record = ws.load(work / "记录.json")
        ws.save(work / "记录.json", dict(record, open=[]))
        ready = review.complete(a, "甲", ready=True)
        self.assertEqual(a.status(self.tools)["status"], "待提交")
        self.assertIsNone(review.claim(self.project, [1], "乙", self.tools)["id"])
        with self.assertRaisesRegex(ValueError, "轮次"):
            review.complete(a, None, accept="旧轮次")
        for name, changed in [
            ("稿件.md", text + "新句"),
            ("记录.json", record),
            ("校准.json", dict(ws.load(work / "校准.json"), replace={"M0001": "改"})),
        ]:
            original = ws.read(work / name)
            ws.save(work / name, changed)
            self.assertEqual(a.status(self.tools)["status"], "校对中")
            with self.assertRaisesRegex(ValueError, "交接后"):
                review.complete(a, None, accept=ready["round"])
            ws.save(work / name, original)
        self.assertFalse(a.final.exists())
        published = text.replace("初稿", "第 1 篇")
        ws.save(work / "稿件.md", published)
        review.complete(a, None, accept=ready["round"])
        self.assertEqual(a.markdown(), published)
        result = review.verify(a, self.tools)
        self.assertEqual((result["owner"], result["round"]), ("甲", work.name))
        with self.assertRaisesRegex(ValueError, "全量"):
            review.verify(a, self.tools, full=True)

    def test_transfer_keeps_actual_checks_and_requires_a_fresh_read(self):
        self.recognize.return_value = {"rows": [row(1, "甲"), row(4, "乙")]}
        a = self.start()
        first = self.edit(
            a,
            "甲乙",
            mode="全量",
            open=["核尾句"],
            checks=[
                {"kind": "看图", "lines": ["M0001"], "result": "开头"},
                {"kind": "看图", "lines": ["L001-0002"], "result": "原时段"},
                {"kind": "听音", "t": 0, "end": 6, "result": "开头"},
            ],
        )
        with self.assertRaisesRegex(ValueError, "编辑者"):
            review.handoff(a, "乙", "丙")
        second = review.handoff(a, "甲", "乙")
        with self.assertRaisesRegex(ValueError, "编辑者"):
            review.complete(a, "甲")
        preview = review.complete(a, "乙", preview=True)
        self.assertFalse(preview["read"])
        self.assertEqual(preview["open"], ["核尾句"])
        self.assertEqual(preview["coverage"]["viewed"], 2)
        self.assertEqual(preview["coverage"]["unheard"], [[6, 10]])
        cfg = second / "校准.json"
        ws.save(
            cfg, dict(ws.load(cfg), changes=[{"from": ["M0002"], "to": [{"t": 3}]}])
        )
        record = second / "记录.json"
        ws.save(
            record,
            dict(
                ws.load(record),
                open=[],
                checks=[{"kind": "听音", "t": 6, "end": 10, "result": "结尾"}],
            ),
        )
        third = review.handoff(a, "乙", "丙")
        missing = review.complete(a, "丙", preview=True)["coverage"]["missing"]
        self.assertEqual(missing, ["L001-0002"])
        record = third / "记录.json"
        ws.save(
            record,
            dict(
                ws.load(record),
                read=True,
                checks=[{"kind": "看图", "lines": missing, "result": "补查"}],
            ),
        )
        review.complete(a, "丙")
        result = review.verify(a, self.tools, full=True)
        self.assertEqual((result["owner"], result["mode"]), ("丙", "全量"))
        self.assertEqual(result["coverage"]["heard"], [[0, 10]])
        self.assertEqual(
            [(c["owner"], c["round"]) for c in a.get("review")["checks"]],
            [("甲", first.name)] * 3 + [("乙", second.name), ("丙", third.name)],
        )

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
        self.assertEqual(a.status(self.tools)["status"], "提交中")
        with self.assertRaisesRegex(ValueError, "中断"):
            review.handoff(a, "甲", "乙")
        ws.save(work / "稿件.md", "未核实的新文字")
        manifest = self.project / "project.json"
        old = ws.load(manifest)
        ws.save(manifest, dict(old, body_after={"final": "内"}))
        with self.assertRaisesRegex(ValueError, "恢复"):
            review.complete(ws.Article(self.project, 1), "甲")
        ws.save(manifest, old)
        review.complete(a, "甲")
        self.assertEqual(a.markdown(), "内容。")
        self.assertEqual(review.verify(a, self.tools)["rows"], 1)

    def test_opt_in_exports_survive_edit_refresh_and_failure(self):
        a = self.start()
        manifest = self.project / "project.json"
        config = ws.load(manifest)
        config["items"][a.id]["title"] = "第一讲"
        ws.save(manifest, config)
        a.put("screen", {"rows": []})
        a.state["results"]["screen"] = ws.signature(a.get("screen"))
        a.put("state", a.state)
        self.finish(a, "内容")
        overview = reports.publish(self.project, self.tools)
        self.assertIn("[第一讲](", ws.read(overview))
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

    def test_project_verification_checks_delivered_files_without_repairing_them(self):
        from PIL import Image

        a = self.start()
        self.finish(a, "内容")
        self.assertFalse(reports.verify_project(self.project, self.tools)["summary"])
        overview = reports.publish(self.project, self.tools)
        self.assertFalse(reports.verify_project(self.project, self.tools)["report"])
        ws.save(overview, "旧说明")
        with self.assertRaisesRegex(ValueError, "校对说明.md"):
            reports.verify_project(self.project, self.tools)

        def extract(video, jobs):
            for _, dest, _ in jobs:
                dest.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (4, 4)).save(dest)

        with patch("pictures._extract", extract):
            page = reports.publish(self.project, self.tools, True)
        result = reports.verify_project(self.project, self.tools)
        self.assertEqual(result["pictures"], 1)
        self.assertEqual(result["tables"], 2)
        key = a.reference()[0]["id"]
        table = self.project / "对照/逐句对照/001.tsv"
        for path, old, new in [
            (page, '"body":"内容"', '"body":"旧版"'),
            (table, "#" + key, "#L002-9999"),
        ]:
            original = path.read_bytes()
            path.write_bytes(original.replace(old.encode(), new.encode()))
            with self.assertRaisesRegex(ValueError, key):
                reports.verify_project(self.project, self.tools)
            path.write_bytes(original)
        shot = a.cache / next(iter(a.get("images")))
        shot.unlink()
        with self.assertRaisesRegex(ValueError, key):
            reports.verify_project(self.project, self.tools)
        self.assertFalse(shot.exists())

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
