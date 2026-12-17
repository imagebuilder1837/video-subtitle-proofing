"""使用当前成稿及独立的校对记录，生成可以重新替换的查阅资料。"""

import csv
import html
import io
import json
import re
import tempfile
from graphlib import CycleError, TopologicalSorter
from html.parser import HTMLParser
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from rapidfuzz.distance import Levenshtein

import pictures
import positioning
import review
from workspace import CHANNELS, Article, inside, load, lock, read, save, signature


def clock(t):
    m, s = divmod(round(100 * t), 6000)
    return f"{m // 60:02}:{m % 60:02}:{s / 100:05.2f}"


def export(a, channel):
    def stamp(seconds):
        minutes, ms = divmod(round(seconds * 1000), 60000)
        return f"{minutes // 60:02}:{minutes % 60:02}:{ms // 1000:02},{ms % 1000:03}"

    dest = a.project / "对照" / f"{a.id}-{CHANNELS[channel]}.srt"
    rows = a.get(channel)["rows"]
    save(
        dest,
        "\n".join(
            f"{i}\n{stamp(r['t'])} --> {stamp(r['end'])}\n{r['text']}\n"
            for i, r in enumerate(rows, 1)
        ),
    )
    return dest


TEMPLATE = Path(__file__).parent / "reader"
PAGE = "声画差异.html"
REPORT_VERSION = 6


def evidence(a, record):
    machine, latest = {}, {}
    for name in ("screen", "audio"):
        prior = a.confirmed(name)
        current = a.get(name)
        approved = load(prior) if prior.exists() else current
        if not approved or signature(approved) != record["results"][name]:
            raise ValueError(f"请从备份恢复确认时的{CHANNELS[name]}")

        def pack(data, name=name):
            return [
                data.get("source", CHANNELS[name]),
                [
                    [
                        s["t"],
                        s["end"],
                        s["text"],
                        s.get("confidence"),
                        s.get("at"),
                        s.get("original_end"),
                    ]
                    for row in data["rows"]
                    for s in row.get("samples", [row])
                ],
            ]

        machine[name] = pack(approved)
        if prior.exists() and current:
            latest[name] = pack(current)
    return machine, latest


def difference(n):
    s, v = n["screen"], n["voice"]
    hl = [[], []]
    for tag, i, j, k, l in Levenshtein.opcodes(s, v):
        if tag != "equal":
            if i < j:
                hl[0].append([i, j])
            if k < l:
                hl[1].append([k, l])
    extra = {k: n[k] for k in ("hl", "range", "repeat", "ins") if k in n}
    return {
        "s": s,
        "a": v,
        "g": n.get("g", "B"),
        "ops": n["adopted"],
        "kind": n.get("kind", "语义"),
        "hl": hl,
    } | extra


def make_part(a, state, audit=None):
    record = a.get("review")
    i = int(a.id)
    meta = {
        "i": i,
        "short": a.item.get("title")
        or re.sub(r"^\d{3}\s+|【[^】]+】$", "", a.final.stem)
        or a.final.stem,
        "movie": a.item["video"],
        "name": a.item["final"],
        "draft": a.item.get("draft", False),
        "seconds": a.state.get("duration", 0),
        "paras": 0,
        "state": state["status"],
        "notices": state["notices"].copy(),
    }
    part = {"meta": meta, "deco": {}, "history": {}, **{k: [] for k in "LDNRS"}}
    if state["status"] == "提交中":
        raise ValueError("请先用 finish 继续上次提交")
    if not record:
        if a.get("reference"):
            raise ValueError("请恢复上次提交的 review.json")
        return part
    ref = a.get("reference")
    if not a.markdown() or not ref:
        raise ValueError("请从备份恢复成稿或校对底本")
    if ref["video"] != record["video"]:
        raise ValueError("请先完成中断的提交")
    changed = record["video"] != a.state["files"]["video"]["sha"]
    data = positioning.build(
        a,
        a.markdown(),
        record["notes"],
        source=ref["rows"],
        revisions=record.get("revisions", []),
    )
    meta["notices"].extend(data["conflicts"])
    doc = data["doc"]
    part["deco"] = doc["deco"]
    part["history"] = ref["history"]
    machine, latest = evidence(a, record)
    meta.update(
        machine=machine,
        latest=latest,
        changed=changed,
        checks=record["checks"],
        method=record["method"],
        round=record.get("round"),
        paras=len(doc["paras"]),
        chars=sum(len(r["text"]) for r in data["rows"]),
    )
    if "check_version" in record:
        meta["check_version"] = record["check_version"]
    if state["pending"]:
        meta["notices"].append(
            "请恢复或重新准备" + "、".join(CHANNELS[k] for k in state["pending"])
        )
    for r, line in zip(ref["rows"], data["rows"], strict=True):
        z = {
            k: r[k]
            for k in (
                "id",
                "kind",
                "source",
                "pictures",
                "calibrated",
                "note",
                "coarse",
                "at",
                "labels",
                "frame",
            )
            if k in r
        }
        z.update(
            {
                k: line[k]
                for k in ("t", "end", "body", "p", "parts", "prior")
                if k in line
            }
        )
        z.update(i=i, pictures=z.get("pictures", []))
        if r["kind"] == "纯口播":
            z["voice"] = r.get("voice", r["text"])
        part["L"].append(z)
    lines = {z["id"]: z for z in part["L"]}
    positions = {}
    for ann in doc["annotations"]:
        deco = doc["deco"].setdefault(str(ann["p"]), {})
        deco.setdefault("annotations", []).append(ann)
        if ann.get("id"):
            positions[ann["id"]] = ann
    for n in record["notes"]:
        if n["type"] not in ("声画差异", "编者注", "原声补录"):
            continue
        z = {
            "i": i,
            "id": n["ref"],
            "t": n["t"],
            "end": n.get("end", n["t"]),
            "note": n["text"],
            "lines": n["lines"],
        }
        related = [lines[key] for key in z["lines"]]
        mode = z["id"][0]
        if mode == "D":
            z.update(difference(n))
        elif mode == "N":
            info = positions.get(z["id"])
            src = n["source"]
            links = (
                src
                if isinstance(src, list)
                else [[src, src if src.startswith(("http://", "https://")) else ""]]
            )
            z.update(
                body=n["body"],
                kind=n.get(
                    "kind", "资料核对" if any(v for _, v in links) else "片内互证"
                ),
                links=links,
            )
            if info:
                z.update(p=info["p"], at=info["at"])
            else:
                z["pending"] = True
        elif mode == "S":
            z["reason"] = n.get("reason", "")
            for line in related:
                line.setdefault("supp", []).append(
                    [z["note"], z["t"], z["end"], z["id"]]
                )
                line["add"] = line.get("add", "") + z["note"]
        part[mode].append(z)
    for edit in record.get("edits", []):
        for key in edit["lines"]:
            lines[key].setdefault("edits", []).append(
                [edit["old"], edit["new"], edit["reason"], edit["source"]]
            )
    part["R"] = [dict(r, i=i) for r in data["revisions"]]
    if changed:
        for _, head in positioning.structures(doc):
            head.pop("images", None)
        for z in part["L"]:
            z["pictures"] = []
    elif audit is None:
        pictures.illustrate(a, part["L"], doc)
    else:
        review.images_present(doc, a.final)
        audit["pictures"] += len(set(doc["images"]))
        audit["pictures"] += pictures.illustrate(a, part["L"], doc, verify=True)
    return part


def file_mark(path):
    try:
        stat = path.stat()
        return [stat.st_size, stat.st_mtime_ns]
    except FileNotFoundError:
        return None


def image_marks(a):
    return {name: file_mark(a.storage(name)) for name in ("state", "images")}


def stamp(a):
    paths = [
        a.final,
        a.video,
        *(a.storage(k) for k in ("session", "review", "reference", *CHANNELS)),
        *(a.confirmed(k) for k in CHANNELS),
        *(a.file(k) for k in ("draft", "subtitle", "transcript") if k in a.item),
    ]
    job = a.get("session", {})
    if "ready" in job and "commit" not in job:
        paths.extend(a.work_paths(job))
    marks = [file_mark(p) for p in paths]
    return {
        "inputs": signature([REPORT_VERSION, a.item, a.body_after, marks]),
        **image_marks(a),
    }


def article_part(a, state, version):
    cache = a.get("report")
    if cache and cache["version"] == version:
        if not cache["part"]["meta"].get("changed") and a.state.get(
            "image_source"
        ) == a.state.get("files", {}).get("video", {}).get("sha"):
            pictures.restore(a.video, a.cache, a.get("images", {}))
        return cache["part"]
    part = make_part(a, state)
    # 生成截图会在篇目锁内补写取帧凭据和原片摘要，其他输入仍按导出前的版本核对。
    version.update(image_marks(a))
    a.put("report", {"version": version, "part": part})
    return part


def table(header, rows):
    stream = io.StringIO()
    out = csv.writer(stream, dialect="excel-tab")
    out.writerow(header.split())
    out.writerows(rows)
    return "\ufeff" + stream.getvalue()


def details(folder, db, markdown):
    fields = {
        "D": (
            "声画差异",
            "类别 画面 口播 采用 理由",
            ("kind", "s", "a", "ops", "note"),
        ),
        "N": ("编者注", "原句 说明 出处", ("body", "note", "sources")),
        "S": ("原声补录", "补入文字 说明", ("note", "reason")),
        "R": (
            "草稿改动",
            "类型 草稿上文 草稿 草稿下文 成稿上文 成稿 成稿下文",
            ("kind", "op", "old", "oq", "np", "new", "nq"),
        ),
    }
    related = {}
    for mode, (name, header, keys) in fields.items():
        rows = []
        lines = ["# " + name, ""]
        for z in db[mode]:
            for key in z["lines"]:
                related.setdefault(key, []).append(z["id"])
            link = "../" + PAGE + "#" + z["id"]
            values = [
                z.get(k, "")
                if k != "sources"
                else " | ".join(" ".join(pair) for pair in z["links"])
                for k in keys
            ]
            rows.append(
                [
                    z["id"],
                    clock(z["t"]),
                    clock(z["end"]),
                    *values,
                    "、".join(z["lines"]),
                    link,
                ]
            )
            if markdown and mode != "R":
                lines.append(
                    f"- [{z['id']}　{clock(z['t'])}]({link})　" + "　".join(values)
                )
        dest = folder / (name + ".tsv")
        if rows or dest.is_file():
            yield (
                dest,
                table(
                    "编号 起点 终点 " + header + " 字幕编号 离线定位",
                    rows,
                ),
            )
            if markdown and mode != "R":
                yield folder / (name + ".md"), "\n".join(lines) + "\n"
    for meta in db["meta"]:
        rows = [
            [
                r["id"],
                r["t"],
                r["end"],
                r["kind"],
                r["source"],
                r["body"],
                r["p"],
                "、".join(related.get(r["id"], [])),
                r.get("prior", ""),
                "../../" + PAGE + "#" + r["id"],
            ]
            for r in db["L"]
            if r["i"] == meta["i"]
        ]
        dest = folder / "逐句对照" / f"{meta['i']:03}.tsv"
        if rows or dest.is_file():
            yield (
                dest,
                table(
                    "编号 起点秒 终点秒 来源 画面文字 成稿片段 首段 关联记录 待复核原文 离线定位",
                    rows,
                ),
            )


def archive(project, parts):
    db = {
        "name": project.name[9:],
        "cache": "../../.cache/" + project.name + "/",
        "meta": [p["meta"] for p in parts],
        "deco": {str(p["meta"]["i"]): p["deco"] for p in parts},
        "history": {k: v for p in parts for k, v in p["history"].items()},
        **{k: [z for p in parts for z in p[k]] for k in "LDNRS"},
    }
    ids = set()
    for part in parts:
        number = f"{part['meta']['i']:03}"
        for mode in "LDNRS":
            for row in part[mode]:
                key = row["id"]
                if key in ids or not re.fullmatch(rf"{mode}{number}-[0-9]+", key):
                    raise ValueError(f"{number} 编号重复或与篇目、类别不符 {key}")
                ids.add(key)
        for key in part["history"]:
            if key in ids or not re.fullmatch(rf"[LDNRS]{number}-[0-9]+", key):
                raise ValueError(f"{number} 停用编号重复或与篇目不符 {key}")
            ids.add(key)
    history = {k: v["to"] for k, v in db["history"].items()}
    for key, targets in history.items():
        for dest in targets:
            if dest not in ids or key.split("-")[0] != dest.split("-")[0]:
                raise ValueError(f"请核对 {key} 的去向 {dest}")
    try:
        TopologicalSorter(history).prepare()
    except CycleError as exc:
        raise ValueError(f"停用编号循环引用 {' → '.join(exc.args[1])}") from exc
    lines = {z["id"]: z["i"] for z in db["L"]}
    for k in "DNRS":
        for z in db[k]:
            if not z["lines"] or any(lines.get(v) != z["i"] for v in z["lines"]):
                raise ValueError(f"请核对 {z['id']} 的关联字幕 {z['lines']}")
            if z.get("repeat", z["id"]) not in ids:
                raise ValueError(f"请核对 {z['id']} 的重播编号 {z['repeat']}")
    return db


def render_page(name, raw):
    template = read(TEMPLATE / "index.html")
    return (
        template.replace("{{style}}", read(TEMPLATE / "reader.css"))
        .replace("{{script}}", read(TEMPLATE / "reader.js"))
        .replace("{{name}}", html.escape(name))
        .replace("{{archive}}", raw)
    )


def assemble(project, db, markdown):
    raw = json.dumps(
        db, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).replace("<", "\\u003c")
    page = render_page(db["name"], raw)
    with tempfile.TemporaryDirectory(dir=project) as d:
        temp = Path(d)
        for dest, content in details(project / "对照", db, markdown):
            save(temp / dest.relative_to(project), content)
        save(temp / PAGE, page)
        for src in (temp / "对照").rglob("*"):
            if src.is_file():
                dest = project / src.relative_to(temp)
                dest.parent.mkdir(exist_ok=True, parents=True)
                src.replace(dest)
        (temp / PAGE).replace(project / PAGE)


def summary_entry(a, state, enabled):
    record = a.get("review", {})
    name = a.item.get("title") or a.final.stem
    title = name.replace("|", r"\|")
    if a.final.is_file():
        title = f"[{title}]({quote(a.item['final'])})"
    scope = "—"
    if record:
        if not (ref := a.get("reference")):
            raise ValueError(f"请恢复第 {a.id} 篇的校对底本")
        c = review.coverage(record, ref["rows"], screen=a.get("screen"))
        checks = []
        if c["viewed"] or not c["legacy"]:
            checks.append(f"按编号核看字幕 {c['viewed']}/{c['subtitles']} 行")
        if c["legacy"]:
            checks.append(f"历史画面检查按时段记录（{len(c['legacy'])} 段）")
        if c["inherited"]:
            checks.append(f"沿用历史全量结论 {c['inherited']} 行")
        if c["scene_count"] or c["frames"]:
            checks.append(f"场景 {c['scene_count']} 组，查帧 {len(c['frames'])} 张")
        if c["screen"]:
            checks.append(f"场景核查 {len(c['screen'])} 段")
        checks.append(f"听音 {sum(end - t for t, end in c['heard']):.1f} 秒")
        scope = "，".join(checks)
    line = (
        f"|{a.id}|{title}|{state['status']} {'、'.join(state['notices'])}"
        f"|{state['method'] or '—'}|{scope}|"
    )
    notes = []
    nlist = [
        n
        for n in record.get("notes", [])
        if n["type"] not in ("标题", "分隔", "配图", "表格")
    ]
    if nlist:
        notes.extend(["", f"## {a.id}　{name}", ""])
    for n in nlist:
        sources = n.get("source", "")
        if isinstance(sources, list):
            sources = " ".join(f"[{k}]({v})" if v else k for k, v in sources)
        stamp = clock(n["t"])
        if enabled and n.get("ref"):
            stamp = f"[{stamp}]({PAGE}#{n['ref']})"
        notes.append(f"- {stamp}　{n['type']}　{n['text']} {sources}".rstrip())
    return line, notes


def check_versions(project, manifest, versions):
    try:
        current = load(project / "project.json")
    except (OSError, ValueError) as exc:
        raise ValueError(f"项目清单读取失败，请核对 project.json 后重试。{exc}") from exc
    before, after = manifest["items"], current["items"]
    if current != manifest or list(before) != list(after):
        changed = sorted(
            k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
        )
        scope = "、".join(changed) or "全项目"
        raise ValueError(f"项目清单发生变化（{scope}），请重试")
    changed = [a.id for a, version in versions.items() if stamp(a) != version]
    if changed:
        raise ValueError(f"篇目 {'、'.join(changed)} 的材料发生变化，请重试")


def delivery_data(project, tools, manifest, enabled, audit=None):
    lines = [f"# {project.name[9:]} · 校对说明", ""]
    if enabled:
        lines += [f"[逐句对照与原片]({PAGE})", ""]
    if (project / "其他/校对说明.md").is_file():
        lines += ["[迁入时的校对说明](其他/校对说明.md)", ""]
    lines += ["|篇号|文稿|状态|检查方式|实际检查|", "|---|---|---|---|---|"]
    notes = []
    parts, versions = [], {}
    for key in manifest["items"]:
        try:
            a = Article(project, key, manifest)
            with a.guard():
                a.state = a.get("state", {})
                if audit is None:
                    versions[a] = stamp(a)
                state = a.status(tools)
                line, entries = summary_entry(a, state, enabled)
                lines.append(line)
                notes.extend(entries)
                if enabled:
                    part = (
                        article_part(a, state, versions[a])
                        if audit is None
                        else make_part(a, state, audit)
                    )
                    parts.append(part)
        except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
            action = "导出失败，请修复后重试" if audit is None else "验收失败"
            raise ValueError(f"{key} {action}。{exc}") from exc
    if audit is None:
        check_versions(project, manifest, versions)
    return "\n".join(lines + notes) + "\n", archive(project, parts) if enabled else None


def publish(project, tools, enable=False, markdown=False):
    manifest = project / "project.json"
    with lock(project / "审校/.project.lock", wait=True):
        config = load(manifest)
        enabled = enable or config.get("report", False)
        overview, db = delivery_data(project, tools, config, enabled)
        if enabled:
            assemble(project, db, markdown)
            if not config.get("report"):
                save(manifest, dict(config, report=True))
        save(project / "校对说明.md", overview)
    return project / (PAGE if enable else "校对说明.md")


class ReaderPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.archive = None
        self.in_archive = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("id") == "archive":
            self.in_archive = True
        for key in ("href", "src"):
            if attrs.get(key):
                self.links.append(attrs[key])

    def handle_data(self, data):
        if self.in_archive:
            self.in_archive = False
            if self.archive is not None:
                raise ValueError(f"{PAGE} 重复嵌入对照数据")
            self.archive = data


def differing_field(expected, actual):
    missing = expected.keys() ^ actual.keys()
    if missing:
        return min(missing)
    return next(k for k in expected if expected[k] != actual[k])


def record_label(row):
    if not isinstance(row, dict):
        return "无效记录"
    return row.get("id") or "篇号 " + str(row.get("i", "?")).zfill(3)


def verify_page(project, db):
    page = ReaderPage()
    try:
        text = read(project / PAGE)
        page.feed(text)
        page.close()
        data = json.loads(page.archive) if page.archive is not None else None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{PAGE} 缺失或无法读取对照数据。{exc}") from exc
    if data is None:
        raise ValueError(f"{PAGE} 缺少对照数据")
    if not isinstance(data, dict):
        raise TypeError(f"{PAGE} 对照数据应为对象")
    if data.keys() != db.keys():
        raise ValueError(f"{PAGE} 对照数据栏目有误 {differing_field(db, data)}")
    for key, expected in db.items():
        actual = data[key]
        if expected == actual:
            continue
        where = key
        if isinstance(expected, list) and isinstance(actual, list):
            for i, (row, other) in enumerate(zip_longest(expected, actual), 1):
                if row == other:
                    continue
                want, got = record_label(row), record_label(other)
                if row is None:
                    raise ValueError(f"{PAGE} 多出记录 {got}")
                if other is None:
                    raise ValueError(f"{PAGE} 缺少记录 {want}")
                if want != got:
                    raise ValueError(f"{PAGE} {key} 第 {i} 条应为 {want}，实际为 {got}")
                where = f"{want} {differing_field(row, other)}"
                break
        elif isinstance(expected, dict) and isinstance(actual, dict):
            where += " " + differing_field(expected, actual)
        raise ValueError(f"{PAGE} {where} 与当前稿件或校对记录不符")
    expected = render_page(db["name"], page.archive)
    if text != expected:
        lines = zip_longest(io.StringIO(expected), io.StringIO(text))
        line = next(i for i, (a, b) in enumerate(lines, 1) if a != b)
        raise ValueError(f"{PAGE} 第 {line} 行与当前模板不符，请运行 summary 刷新")
    for url in page.links:
        path = urlsplit(url)
        if path.scheme in ("http", "https"):
            continue
        if path.scheme or (
            path.path and not inside(project, unquote(path.path)).is_file()
        ):
            raise ValueError(f"{PAGE} 本地链接缺失 {url}")


def verify_text(path, expected):
    if not path.is_file():
        raise ValueError(f"缺少 {path}")

    def rows(text):
        if path.suffix == ".tsv":
            return csv.reader(io.StringIO(text), dialect="excel-tab", strict=True)
        return text.splitlines()

    try:
        pairs = zip_longest(rows(expected.removeprefix("\ufeff")), rows(read(path)))
        for i, (want, got) in enumerate(pairs, 1):
            if want != got:
                label = want or got or "空行"
                key = label[0] if isinstance(label, list) else label[:60]
                raise ValueError(f"{path} 第 {i} 行 {key} 与当前稿件或校对记录不符")
    except (UnicodeError, csv.Error) as exc:
        raise ValueError(f"{path} 格式有误。{exc}") from exc


def verify_files(project, tools, manifest, *, require_summary):
    enabled = manifest.get("report", False)
    path = project / "校对说明.md"
    audit = {
        "summary": path.is_file(),
        "report": enabled,
        "records": 0,
        "tables": 0,
        "pictures": 0,
    }
    if not audit["summary"]:
        if enabled or require_summary:
            raise ValueError(f"缺少 {path}")
        return audit
    overview, db = delivery_data(project, tools, manifest, enabled, audit)
    if enabled:
        verify_page(project, db)
        audit["records"] = sum(len(db[k]) for k in "LDNRS")
        for dest, content in details(project / "对照", db, False):
            verify_text(dest, content)
            audit["tables"] += 1
    verify_text(path, overview)
    return audit
