"""工作台、项目和按篇持久化的处理结果。"""

import errno
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import media

SUBTITLES = (".srt", ".vtt", ".ass", ".ssa")
CHANNELS = {"audio": "音频稿", "screen": "画面稿"}
DERIVED = {"compare", "changes", "index", "report"}

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return path.read_text(encoding="utf-8-sig")


def load(path):
    return json.loads(read(path))


def save(path, value):
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf8", dir=path.parent, delete=False, newline="\n"
    ) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(text)
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def signature(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def inside(parent, name):
    path = (parent / name).resolve()
    if (
        not name
        or path == parent.resolve()
        or not path.is_relative_to(parent.resolve())
    ):
        raise ValueError(f"路径超出范围 {name!r}")
    return path


def directory(name):
    if not re.fullmatch(r"\d{8}_[^/\\:*?\"<>|]+", name) or name.endswith((" ", ".")):
        raise ValueError("项目名格式为 YYYYMMDD_项目名")
    datetime.strptime(name[:8], "%Y%m%d")
    return inside(ROOT / "projects", name)


def init(name):
    project = directory(name)
    project.mkdir(exist_ok=False, parents=True)
    for sub in ("视频", "草稿", "成稿", "审校"):
        (project / sub).mkdir()
    save(project / "project.json", {"vision": {}, "items": {}})
    return project


class BusyError(RuntimeError):
    """已有操作持有文件锁。"""


@contextmanager
def lock(path, wait=False):
    """操作系统在进程退出时释放文件锁，锁文件始终留在原处。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            def acquire():
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            def acquire():
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)

        while True:
            try:
                acquire()
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if not wait:
                    raise BusyError(f"已有任务正在操作 {path}") from None
                time.sleep(0.5)
        yield


def copy_input(src, dst):
    if dst.exists():
        if src.samefile(dst) or sha(src) == sha(dst):
            return
        raise FileExistsError(dst)
    dst.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as out:
        temp = Path(out.name)
    try:
        shutil.copy2(src, temp)
        if sha(src) != sha(temp):
            raise OSError(f"复制校验失败 {src}")
        temp.rename(dst)
    finally:
        temp.unlink(missing_ok=True)


def register(project, files, draft=None, subtitle=None, transcript=None, track=None):
    if len(files) != 1 and any(
        x is not None for x in [draft, subtitle, transcript, track]
    ):
        raise ValueError("显式指定配套材料时请逐篇登记")
    supplied = [x for x in (draft, subtitle, transcript) if x]
    for i, path in enumerate(supplied):
        if any(path.samefile(other) for other in supplied[:i]):
            raise ValueError("同一文件请选择一种材料用途")
    with lock(project / "审校/.project.lock"):
        manifest = project / "project.json"
        data = load(manifest)
        items = data["items"]
        ids = []
        for src in files:
            if not src.is_file():
                raise FileNotFoundError(src)
            stem = src.stem
            if (project / "成稿" / (stem + ".md")).exists():
                raise FileExistsError(stem)
            if any(
                Path(x["video"]).stem.casefold() == stem.casefold()
                for x in items.values()
            ):
                raise ValueError(f"已有同名篇目 {stem}")
            num = max(map(int, items), default=0) + 1
            key = f"{num:03}"
            target = inside(project, Path("视频") / src.name)
            copy_input(src, target)
            entry = {
                "video": target.relative_to(project).as_posix(),
                "final": f"成稿/{stem}.md",
            }
            for group, explicit, folder, extensions in [
                ("draft", draft, "草稿", (".md", ".txt")),
                ("subtitle", subtitle, "字幕", SUBTITLES),
                ("transcript", transcript, "转写", ()),
            ]:
                if track is not None and group == "subtitle":
                    continue
                matches = [
                    d / (stem + ext)
                    for d in (project / folder, src.parent)
                    for ext in extensions
                    if (d / (stem + ext)).is_file()
                    and all(not (d / (stem + ext)).samefile(x) for x in supplied)
                ]
                choice = explicit or next(iter(matches), None)
                if choice:
                    dst = inside(project, Path(folder) / (stem + choice.suffix))
                    copy_input(choice, dst)
                    entry[group] = dst.relative_to(project).as_posix()
            if track is not None:
                if subtitle:
                    raise ValueError("字幕轨与外挂字幕请选其一")
                entry["track"] = track
            items[key] = entry
            save(manifest, data)
            ids.append(key)
        return ids


def fingerprint(path, previous=None):
    stat = path.stat()
    mark = [stat.st_size, stat.st_mtime_ns]
    if previous and previous["mark"] == mark:
        return previous
    return {"mark": mark, "sha": sha(path)}


def article_id(number, items):
    number = str(number)
    key = number.zfill(3)
    if not number.isascii() or not number.isdecimal() or key not in items:
        raise ValueError(f"请核对篇号 {number}")
    return key


class Article:
    def __init__(self, project, number, data=None):
        self.project = project
        data = data or load(project / "project.json")
        self.id = article_id(number, data["items"])
        self.item = data["items"][self.id]
        self.options = data.get("vision", {}) | self.item.get("vision", {})
        self.body_after = self.body_markers(data)
        self.language = self.item.get("language", data.get("language", "zh"))
        self.path = inside(project, f"审校/{self.id}")
        self.cache = inside(ROOT / ".cache", f"{project.name}/{self.id}")
        self.video = self.file("video")
        self.final = self.file("final")
        self.state = self.get("state", {})

    def file(self, key):
        return inside(self.project, self.item[key])

    def body_markers(self, data):
        markers = {}
        for level in (data, data["items"][self.id]):
            config = level.get("body_after", {})
            if not isinstance(config, dict) or config.keys() - {"draft", "final"}:
                raise ValueError(
                    f"{self.id} 请用 body_after 的 draft、final 项指定正文界标"
                )
            markers.update(config)
        return markers

    def storage(self, name):
        if name in CHANNELS:
            return inside(self.project, f"{CHANNELS[name]}/{self.id}.json")
        folder = self.cache if name in DERIVED else self.path
        return folder / (name + ".json")

    def get(self, name, default=None):
        try:
            return load(self.storage(name))
        except FileNotFoundError:
            return default

    def put(self, name, value):
        save(self.storage(name), value)

    def guard(self):
        return lock(self.path / ".lock")

    def reference(self):
        reference = self.get("reference")
        if reference and reference["video"] == self.state["files"]["video"]["sha"]:
            return reference["rows"]

    def refresh(self):
        inputs = {}
        for key in ("video", "draft", "subtitle", "transcript"):
            if key in self.item:
                inputs[key] = fingerprint(
                    self.file(key), self.state.get("files", {}).get(key)
                )
        self.state["files"] = inputs

    def signals(self, tools):
        inputs = self.state["files"]
        vid = inputs["video"]["sha"]

        def version(name):
            p = tools[name]
            return (
                [p.name, p.stat().st_size, p.stat().st_mtime_ns]
                if p is not None and p.is_file()
                else None
            )

        def content(name):
            return inputs.get(name, {}).get("sha")

        return {
            "audio": signature(
                [
                    vid,
                    content("transcript")
                    or [self.language, version("whisper"), version("model")],
                ]
            ),
            "screen": signature(
                [
                    vid,
                    content("subtitle"),
                    self.item.get("track"),
                    self.options,
                    version("ocr"),
                ]
            ),
        }

    def sources(self):
        files = self.state["files"]
        video = files["video"]["sha"]
        return {
            "audio": [video, files.get("transcript", {}).get("sha")],
            "screen": [
                video,
                files.get("subtitle", {}).get("sha"),
                self.item.get("track"),
            ],
        }

    def pending(self):
        self.refresh()
        return [
            name
            for name, source in self.sources().items()
            if self.state.get("sources", {}).get(name) != source
            or not self.storage(name).is_file()
        ]

    def materials(self):
        if self.body_markers(load(self.project / "project.json")) != self.body_after:
            raise ValueError(f"{self.id} 正文界标配置已改变，请重新读取项目")
        if self.pending():
            raise ValueError("请先运行 prepare，准备当前视频的校对材料")
        for name in CHANNELS:
            if signature(self.get(name)) != self.state["results"][name]:
                raise ValueError(f"{CHANNELS[name]}与领取依据有出入，请恢复或重新识别")
        inputs = [
            self.state["sources"],
            self.state["results"],
            self.state["files"].get("draft", {}).get("sha"),
            self.get("reference"),
            self.get("review"),
        ]
        # 全文项目沿用已有会话的签名。
        if self.body_after:
            inputs.append(self.body_after)
        return signature(inputs)

    def comparison(self, force=False, processed=None):
        from alignment import compare

        basis = signature(
            [
                self.state["results"],
                self.state["files"].get("draft"),
                self.body_after.get("draft"),
            ]
        )
        cached = None if force else self.get("compare")
        if cached and cached["basis"] == basis:
            return cached["rows"]
        audio, screen = self.get("audio"), self.get("screen")
        rows = compare(screen["rows"], audio["rows"], self.draft_body())
        self.put("compare", {"basis": basis, "rows": rows})
        if processed is not None:
            processed.append("compare")
        return rows

    def confirmed(self, name):
        return self.path / "依据" / (name + ".json")

    def differences(self):
        from alignment import changes

        def lines(data, field):
            return [row["text"] for row in data.get(field, [])]

        differences = {}
        for name in CHANNELS:
            prior = self.confirmed(name)
            if not prior.exists():
                continue
            old = load(prior)
            new = self.get(name)
            for field in ("rows", "candidates"):
                before, after = lines(old, field), lines(new, field)
                if "".join(before) == "".join(after):
                    if before == after:
                        moved = [
                            {
                                "line": i,
                                "old_line": i,
                                "from": [row["text"]],
                                "to": [other["text"]],
                                "t": other["t"],
                                "previous_t": row["t"],
                                "previous_end": row["end"],
                                "end": other["end"],
                            }
                            for i, (row, other) in enumerate(
                                zip(old.get(field, []), new.get(field, [])), 1
                            )
                            if max(abs(row[k] - other[k]) for k in ("t", "end")) > 1
                        ]
                        if moved:
                            differences[f"{name}.{field}"] = moved
                    continue
                delta = changes(before, after)
                for part in delta:
                    rows = new[field] if part["to"] else old[field]
                    line = part["line"] if part["to"] else part["old_line"]
                    part["t"] = rows[line - 1]["t"]
                differences[f"{name}.{field}"] = delta
        return differences

    def markdown(self):
        return read(self.final) if self.final.is_file() else ""

    def body(self, text, role="final", *, after=None):
        markers = self.body_after if after is None else after
        if role not in markers:
            return text
        marker = markers[role]
        if not isinstance(marker, str) or not marker.strip() or text.count(marker) != 1:
            raise ValueError(f"{self.id} 请核对 {role} 的正文界标，应为唯一的非空文本")
        body = text.partition(marker)[2]
        if not body.strip():
            raise ValueError(f"{self.id} {role} 界标后的正文为空")
        return body

    def draft_body(self):
        return (
            self.body(read(self.file("draft")), "draft") if "draft" in self.item else ""
        )

    def reviewed_body(self, record):
        return self.body(record["text"], after=record.get("body_after", {}))

    def work_paths(self, job):
        work = inside(self.path / "工作", job["tag"])
        return work / "稿件.md", work / "校准.json", work / "记录.json"

    def work_inputs(self, job, *, accept=False):
        manuscript, calibration, checks = self.work_paths(job)
        text, cfg, record = read(manuscript), load(calibration), load(checks)
        if self.materials() != job["basis"] or cfg["basis"] != job["basis"]:
            raise ValueError("素材或底本发生变化，请搁置并重新领取")
        if signature(self.markdown()) != job["base"]:
            raise ValueError("编辑期间成稿被修改，已保留两个版本")
        if accept and self.work_signature(text, cfg, record) != job["ready"]:
            raise ValueError("交接后正文、校准或检查记录已改变，请负责人重新确认")
        return text, cfg, record

    def work_signature(self, text, cfg, record):
        # 项目可在轮到发布时填写正文范围外的信息。
        return signature([self.body(text), cfg, record])

    def status(self, tools):
        todo = self.pending()
        expected = self.signals(tools)
        approved = self.get("review")
        updates = [
            n for n in CHANNELS if n not in todo and self.state[n] != expected[n]
        ]
        files = self.state["files"]
        notices = []
        if (
            approved
            and approved["video"] == files["video"]["sha"]
            and (
                approved["sources"] != self.sources()
                or (not todo and self.differences())
            )
        ):
            notices.append("建议复查")
        if approved and "screen" in todo and "subtitle" in files:
            notices.append("外挂字幕待比对")
        if not todo:
            audio, screen = (self.get(n) for n in CHANNELS)
            if audio["rows"] and "".join(r["text"] for r in audio["rows"]) == "".join(
                r["text"] for r in screen["rows"]
            ):
                notices.append("两路文字相同，可能同源")
        hashes = [v["sha"] for k, v in files.items() if k != "video"]
        if len(set(hashes)) < len(hashes):
            notices.append("导入材料内容相同，可能同源")
        if self.get("audio", {}).get("outside"):
            notices.append("片外转写待辨")
        active = self.get("session", {})
        text = self.markdown()
        body = self.body(text) if self.final.is_file() else ""
        old_scope = (approved or {}).get("body_after", {})
        draft = (
            self.draft_body()
            if "draft" in self.body_after or "draft" in old_scope
            else ""
        )
        draft_changed = (
            approved
            and old_scope.get("draft") != self.body_after.get("draft")
            and approved.get("draft_body") != signature(draft)
        )
        if "commit" in active:
            phase = "提交中"
        elif "ready" in active:
            try:
                self.work_inputs(active, accept=True)
                phase = "待提交"
            except (OSError, ValueError, KeyError, TypeError) as exc:
                phase = "校对中"
                notices.append(f"请负责人复核交接材料。{exc}")
        elif active:
            phase = "校对中"
        elif not text:
            phase = "待审稿" if not todo else "待处理"
        elif (
            not approved
            or self.reviewed_body(approved) != body
            or draft_changed
            or approved["video"] != files["video"]["sha"]
        ):
            phase = "待复核"
        else:
            phase = "已校对"
        return {
            "id": self.id,
            "title": self.item.get("title") or self.final.stem,
            "owner": active.get("owner"),
            "round": active.get("tag") or (approved or {}).get("round"),
            "status": phase,
            "pending": todo,
            "updates": updates,
            "notices": notices,
            "method": (approved or {}).get("method"),
        }


def articles(project, key=None):
    data = load(project / "project.json")
    for n in [key] if key is not None else data["items"]:
        yield Article(project, n, data)


def recognize(article, tools, stage, info):
    if stage == "audio":
        if "transcript" in article.item:
            f = article.file("transcript")
            if f.suffix.lower() in SUBTITLES:
                rows = media.subtitles(f, tools)
            elif f.suffix.lower() == ".json":
                rows = load(f)
            else:
                rows = [
                    {
                        "t": 0,
                        "end": article.state["duration"],
                        "text": read(f).strip(),
                        "coarse": True,
                    }
                ]
            source = "已有转写"
        elif any(s["codec_type"] == "audio" for s in info["streams"]):
            article.cache.mkdir(exist_ok=True, parents=True)
            rows = media.transcribe(
                article.video, tools, article.language, cache=article.cache
            )
            source = "Whisper"
        else:
            source, rows = "无音轨", []
        return {"source": source, "rows": rows}

    import vision

    options = article.options.copy()
    cues, source = [], "画面识别"
    if "subtitle" in article.item:
        source = "外挂字幕"
        cues = media.subtitles(article.file("subtitle"), tools)
    elif "track" in article.item:
        source = "内嵌字幕"
        cues = media.subtitles(article.video, tools, article.item["track"])
    if cues:
        options.update(subtitles=False, cues=cues)
    result = vision.scan(article.video, options, media.require(tools, "ocr"))
    if cues:
        result["rows"] = cues
    return dict(result, source=source)


def prepare(a, tools, stage="all", force=False):
    todo = a.pending()
    expected = a.signals(tools)
    selected = [
        n
        for n in CHANNELS
        if stage in (n, "all")
        and (
            force
            or n in todo
            or (a.state.get(n) != expected[n] and n not in a.state.get("imported", []))
        )
    ]
    if selected and a.get("session"):
        raise ValueError("本篇正在校对，请先结束或搁置工作稿")
    if selected:
        info = media.probe(a.video, tools)
        a.state["duration"] = float(info["format"]["duration"])
    for name in selected:
        with lock(ROOT / "venv" / f".{name}.lock", wait=True):
            result = recognize(a, tools, name, info)
        if name == "audio" and result.get("source") == "Whisper":
            media.bound_transcript(result, a.state["duration"])
        for row in result["rows"]:
            if not 0 <= row["t"] <= row["end"] or not isinstance(row["text"], str):
                raise ValueError("请核对识别结果的时间与文字")
        digest = signature(result)
        confirmed = a.get("review", {}).get("results", {}).get(name)
        prior = a.confirmed(name)
        if confirmed and digest != confirmed and not prior.exists():
            if not a.storage(name).exists() or signature(a.get(name)) != confirmed:
                raise ValueError(f"请先从备份恢复上次确认的{CHANNELS[name]}")
            copy_input(a.storage(name), prior)
        a.put(name, result)
        if digest == confirmed:
            prior.unlink(missing_ok=True)
        a.state.setdefault("results", {})[name] = digest
        a.state.setdefault("sources", {})[name] = a.sources()[name]
        a.state[name] = expected[name]
        if name in a.state.get("imported", []):
            a.state["imported"].remove(name)
        a.put("state", a.state)
    if stage in ("all", "compare"):
        if a.pending():
            raise ValueError("请先准备两路文稿")
        a.comparison(force=force or bool(selected), processed=selected)
    return selected
