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
from workspace import CHANNELS, articles, inside, load, lock, read, save, signature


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
REPORT_VERSION = 5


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
        "notices": state["notices"],
    }
    part = {"meta": meta, "deco": {}, "history": {}, **{k: [] for k in "LDNRS"}}
    if not record:
        if a.get("reference"):
            raise ValueError("请恢复上次提交的 review.json")
        return part
    if "commit" in a.get("session", {}):
        raise ValueError("请先用 finish 继续上次提交")
    ref = a.get("reference")
    if not a.markdown() or not ref:
        raise ValueError("请从备份恢复成稿或校对底本")
    if ref["video"] != record["video"]:
        raise ValueError("请先完成中断的提交")
    changed = record["video"] != a.state["files"]["video"]["sha"]
    data = positioning.build(a, a.markdown(), record["notes"], source=ref["rows"])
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
    part["R"] = [dict(r, i=i) for r in record["revisions"]]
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


def stamp(a):
    paths = [
        a.final,
        a.video,
        *[
            a.storage(k)
            for k in ("state", "session", "review", "reference", "images", *CHANNELS)
        ],
        *(a.confirmed(k) for k in CHANNELS),
        *(a.file(k) for k in ("draft", "subtitle", "transcript") if k in a.item),
    ]
    marks = []
    for path in paths:
        if path.exists():
            stat = path.stat()
            marks.append((stat.st_size, stat.st_mtime_ns))
        else:
            marks.append(None)
    return signature([REPORT_VERSION, a.item, a.body_after, marks])


def article_part(a, tools):
    cache = a.get("report")
    version = stamp(a)
    if cache and cache["version"] == version:
        if not cache["part"]["meta"].get("changed") and a.state.get(
            "image_source"
        ) == a.state.get("files", {}).get("video", {}).get("sha"):
            pictures.restore(a.video, a.cache, a.get("images", {}))
        return cache["part"]
    state = a.status(tools)
    text = a.markdown()
    part = make_part(a, state)
    if text != a.markdown():
        raise ValueError("导出期间成稿有修改")
    a.put("report", {"version": stamp(a), "part": part})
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


def assemble(project, db, markdown):
    raw = json.dumps(
        db, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).replace("<", "\\u003c")
    template = read(TEMPLATE / "index.html")
    page = (
        template.replace("{{style}}", read(TEMPLATE / "reader.css"))
        .replace("{{script}}", read(TEMPLATE / "reader.js"))
        .replace("{{name}}", html.escape(db["name"]))
        .replace("{{archive}}", raw)
    )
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


def summary(project, tools, enabled):
    lines = [f"# {project.name[9:]} · 校对说明", ""]
    if enabled:
        lines += [f"[逐句对照与原片]({PAGE})", ""]
    if (project / "其他/校对说明.md").is_file():
        lines += ["[迁入时的校对说明](其他/校对说明.md)", ""]
    lines += ["|篇号|文稿|状态|检查方式|实际检查|", "|---|---|---|---|---|"]
    notes = []
    for a in articles(project):
        state = a.status(tools)
        record = a.get("review", {})
        name = a.item.get("title") or a.final.stem
        title = name.replace("|", r"\|")
        if a.final.is_file():
            title = f"[{title}]({quote(a.item['final'])})"
        scope = "—"
        if record:
            if not (ref := a.get("reference")):
                raise ValueError(f"请恢复第 {a.id} 篇的校对底本")
            c = review.coverage(record, ref["rows"])
            checks = []
            if c["viewed"] or not c["legacy"]:
                checks.append(f"按编号核看字幕 {c['viewed']}/{c['subtitles']} 行")
            if c["legacy"]:
                checks.append(f"历史画面检查按时段记录（{len(c['legacy'])} 段）")
            if c["inherited"]:
                checks.append(f"沿用历史全量结论 {c['inherited']} 行")
            if c["scenes"] or c["frames"]:
                checks.append(f"场景 {len(c['scenes'])} 组，查帧 {len(c['frames'])} 张")
            if c["screen"]:
                checks.append(f"场景核查 {len(c['screen'])} 段")
            checks.append(f"听音 {sum(end - t for t, end in c['heard']):.1f} 秒")
            scope = "，".join(checks)
        lines.append(
            f"|{a.id}|{title}|{state['status']} {'、'.join(state['notices'])}|{state['method'] or '—'}|{scope}|"
        )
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
    return "\n".join(lines + notes) + "\n"


def report_data(project, tools, audit=None):
    parts = []
    versions = {}
    for a in articles(project):
        try:
            with a.guard():
                a.state = a.get("state", {})
                if audit is None:
                    part = article_part(a, tools)
                    versions[a.id] = stamp(a)
                else:
                    versions[a.id] = stamp(a)
                    part = make_part(a, a.status(tools), audit)
                parts.append(part)
        except (OSError, ValueError, KeyError, RuntimeError, TypeError) as exc:
            action = "导出失败，请修复后用 report 重试" if audit is None else "验收失败"
            raise ValueError(f"{a.id} {action}。{exc}") from exc
    overview = summary(project, tools, True)
    for a in articles(project):
        if versions.get(a.id) != stamp(a):
            raise ValueError(f"生成对照期间第 {a.id} 篇发生变化，请重试")
    return overview, archive(project, parts)


def publish(project, tools, enable=False, markdown=False):
    manifest = project / "project.json"
    with lock(project / "审校/.project.lock", wait=True):
        config = load(manifest)
        enabled = enable or config.get("report", False)
        if enabled:
            overview, db = report_data(project, tools)
            assemble(project, db, markdown)
            if not config.get("report"):
                save(manifest, dict(config, report=True))
        else:
            overview = summary(project, tools, enabled)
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
            self.archive = json.loads(data)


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
        page.feed(read(project / PAGE))
        page.close()
    except (OSError, ValueError) as exc:
        raise ValueError(f"{PAGE} 缺失或无法读取对照数据。{exc}") from exc
    data = page.archive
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


def verify_project(project, tools):
    with lock(project / "审校/.project.lock", wait=True):
        enabled = load(project / "project.json").get("report", False)
        path = project / "校对说明.md"
        audit = {
            "summary": path.is_file(),
            "report": enabled,
            "records": 0,
            "tables": 0,
            "pictures": 0,
        }
        if enabled:
            overview, db = report_data(project, tools, audit)
            verify_page(project, db)
            audit["records"] = sum(len(db[k]) for k in "LDNRS")
            for dest, content in details(project / "对照", db, False):
                verify_text(dest, content)
                audit["tables"] += 1
        elif path.is_file():
            overview = summary(project, tools, False)
        else:
            return audit
        verify_text(path, overview)
        return audit
