"""按篇领取、预览、提交与核验。"""

from datetime import datetime
from urllib.parse import unquote

import calibration
import positioning
from alignment import norm
from manuscript import parse
from workspace import CHANNELS, inside, load, read, save, sha, signature


def materials(a):
    if a.pending():
        raise ValueError("请先运行 prepare，准备当前视频的校对材料")
    for name in CHANNELS:
        if signature(a.get(name)) != a.state["results"][name]:
            raise ValueError(f"{CHANNELS[name]}与领取依据有出入，请恢复或重新识别")
    return a.basis()


def begin(a, owner):
    basis = materials(a)
    if a.get("session"):
        raise ValueError("篇目已被领取，请查看 session.json 中的编辑者和工作目录")
    text = a.markdown()
    prior = a.get("review", {})
    if prior.get("video") != a.state["files"]["video"]["sha"]:
        prior = {}
    machine = a.comparison()
    start = text or (
        read(a.file("draft"))
        if "draft" in a.item
        else "\n".join(r["text"] for r in machine)
    )
    tag = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    work = a.path / "工作" / tag
    work.mkdir(parents=True)
    save(work / "稿件.md", start)
    save(
        work / "记录.json",
        {
            "read": False,
            "method": "按需核对",
            "mode": "按疑点",
            "checks": [],
            "notes": prior.get("notes", []),
            "open": [],
        },
    )
    save(work / "校准.json", {"basis": basis, "changes": []})
    positioning.updated(a)
    a.put(
        "session", {"owner": owner, "tag": tag, "base": signature(text), "basis": basis}
    )
    return work


def validate(record, duration):
    if record.get("read") is not True or not record.get("method", "").strip():
        raise ValueError("请在通读后填写检查方式及 read")
    if record.get("mode", "按疑点") not in ("按疑点", "全量"):
        raise ValueError("mode 取按疑点或全量")
    if record.get("open"):
        raise ValueError("尚有待解决的问题，工作稿已保留")
    for group in ("notes", "checks"):
        for row in record[group]:
            if not 0 <= row["t"] <= row.get("end", row["t"]) <= duration + 0.1:
                raise ValueError(f"请核对 {group} 的时间 {row}")
            if group == "checks":
                if not row.get("kind") or not row.get("result"):
                    raise ValueError("检查记录需要填写 kind 和 result")
                continue
            if (
                not row.get("type")
                or not row.get("text")
                and row["type"] not in ("分隔", "表格")
            ):
                raise ValueError("校订记录需要填写 type 和 text")
            if row["type"] == "编者注" and not row.get("source"):
                raise ValueError("编者注请附依据 source")
            if row["type"] == "声画差异" and not all(
                row.get(k) for k in ("screen", "voice", "adopted")
            ):
                raise ValueError(
                    "声画差异请写明 screen、voice、adopted 和判断理由 text"
                )
            if row["type"] == "原声补录" and row.get("end", 0) <= row["t"]:
                raise ValueError("补录需要独立的起止时间")


def images_present(doc, final):
    for url in doc["images"]:
        name = unquote(url)
        if not inside(final.parent, name).is_file():
            raise FileNotFoundError(name)


def intervals(checks, kind):
    spans = []
    for c in sorted(checks, key=lambda c: c["t"]):
        if kind not in c["media"] or c.get("lines") and kind == "画面":
            continue
        start, end = c["t"], c.get("end", c["t"])
        if spans and spans[-1][1] >= start:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([start, end])
    return spans


def coverage(record, rows, duration=None, audio=True):
    checks = record["checks"]
    viewed = {key for c in checks if "画面" in c["media"] for key in c.get("lines", [])}
    screen = intervals(checks, "画面")
    heard = intervals(checks, "原声")
    required = [r for r in rows if r["kind"] not in ("纯口播", "原声补录")]
    missing = [
        r["id"]
        for r in required
        if r["id"] not in viewed
        and not any(t < r["end"] and end > r["t"] and end > t for t, end in screen)
    ]
    if duration is not None and record.get("mode") == "全量":
        if missing:
            raise ValueError(f"全量检查还需查看 {len(missing)} 行，起于 {missing[0]}")
        if audio and (
            len(heard) != 1 or heard[0][0] > 0 or heard[0][1] < duration - 0.001
        ):
            raise ValueError("全量检查需连续覆盖原声")
    return {
        "viewed": len(required) - len(missing),
        "subtitles": len(required),
        "heard": heard,
    }


def prepare_checks(record, prior, rows, tag):
    known = {r["id"]: r for r in rows}
    checks = []
    for c in prior.get("checks", []):
        if c.get("lines"):
            kept = [k for k in c["lines"] if k in known]
            if not kept:
                if "原声" not in c["media"]:
                    continue
                c = dict(c, media=["原声"])
                c.pop("lines")
            else:
                c = dict(c, lines=kept)
        checks.append(c)
    for c in record["checks"]:
        c["round"] = tag
        if "media" not in c:
            c["media"] = [
                key
                for key, word in (("画面", "看图"), ("原声", "听音"))
                if word in c["kind"]
            ]
        if not c["media"] or set(c["media"]) - {"画面", "原声"}:
            raise ValueError("请在 media 指明实际检查的画面或原声")
        if c.get("lines"):
            keys = c["lines"]
            if len(keys) == 2 and c.get("range"):
                order = list(known)
                keys = order[order.index(keys[0]) : order.index(keys[1]) + 1]
            c["lines"] = keys
            if not keys or set(keys) - known.keys():
                raise ValueError("请按预览结果核对检查范围的字幕编号")
            if "原声" in c["media"] and not {"t", "end"} <= c.keys():
                raise ValueError("听音请提供实际起止时间")
            c.setdefault("t", known[keys[0]]["t"])
            c.setdefault("end", known[keys[-1]]["end"])
        checks.append(c)
    record["checks"] = checks


def check_records(a, record, ref, data):
    validate(record, a.state["duration"])
    images_present(data["doc"], a.final)
    rows = ref["rows"]
    by_id = {r["id"]: r for r in rows}
    body = "".join(r["text"] for r in rows)
    keys = [r["id"] for r in rows]
    annotations = data["doc"]["annotations"]
    refs = {n["ref"] for n in record["notes"] if n["type"] == "编者注"}
    if {n.get("id") for n in annotations} != refs or len(annotations) != len(refs):
        raise ValueError("请逐条核对正文编者注与记录中的文字及出处")
    for row, hit in zip(rows, data["rows"]):
        if hit["span"] != row["span"] or hit["body"] != row["text"]:
            raise ValueError(f"请核对底本和成稿 {row['id']}")
    for n in record["notes"] + record.get("revisions", []) + record.get("edits", []):
        if set(n.get("lines", [])) - by_id.keys():
            raise ValueError(f"校订记录缺少对应字幕 {n}")
        if n.get("type") in calibration.TYPES:
            keys.append(n["ref"])
        if "id" in n:
            keys.append(n["id"])
        if n.get("type") == "原声补录" and norm(body[slice(*n["span"])]) != norm(
            n["text"]
        ):
            raise ValueError(f"请核对补录 {n['ref']}")
    if len(set(keys)) != len(keys) or set(keys).intersection(ref["history"]):
        raise ValueError("请核对重复或已停用的编号")
    for c in record["checks"]:
        if set(c.get("lines", [])) - by_id.keys():
            raise ValueError("检查范围缺少对应字幕")
    scope = coverage(
        record, rows, a.state["duration"], a.get("audio").get("source") != "无音轨"
    )
    supplements = {
        key for n in record["notes"] if n["type"] == "原声补录" for key in n["lines"]
    }
    for row in rows:
        if row["kind"] == "原声补录" and row["text"] and row["id"] not in supplements:
            raise ValueError(f"{row['id']} 请单列原声补录或校准来源")
    for n in record["notes"]:
        if n["type"] == "原声补录" and not any(
            t <= n["t"] and end >= n["end"] for t, end in scope["heard"]
        ):
            raise ValueError(f"请记录补录 {n['ref']} 的实际回听范围")
    return scope


def verify(a, tools):
    state = a.status(tools)
    if state["status"] != "已校对" or state["pending"]:
        raise ValueError(state)
    record = a.get("review")
    ref = a.get("reference")
    if not ref or sha(a.video) != record["video"] or ref["video"] != record["video"]:
        raise ValueError("原片或校对底本有变动")
    materials(a)
    for name in CHANNELS:
        old = a.confirmed(name)
        if (
            signature(load(old)) if old.exists() else a.state["results"][name]
        ) != record["results"][name]:
            raise ValueError(f"请恢复上次确认时的{CHANNELS[name]}")
    data = positioning.indexed(a)
    weak = positioning.validate(a, data, a.markdown(), record["notes"])
    scope = check_records(a, record, ref, data)
    return {
        "rows": len(data["rows"]),
        "low_confidence": weak,
        "coverage": scope,
        "notes": len(record["notes"]),
        "notices": state["notices"],
        "state": state["status"],
    }


def submit(a, job):
    # 会话保存整套已验收的提交内容，断电后再次 finish 从相同快照继续。
    record, ref = job["commit"]
    text = record["text"]
    if signature(a.markdown()) != job["base"] and a.markdown() != text:
        raise ValueError("编辑期间成稿被修改，已保留两个版本")
    materials(a)
    if (
        record.get("draft") != a.state["files"].get("draft", {}).get("sha")
        or record["results"] != a.state["results"]
        or record["sources"] != a.sources()
    ):
        raise ValueError("请恢复提交时的原片和材料再继续")
    save(a.final, text)
    a.put("reference", ref)
    a.put("review", record)
    for name in CHANNELS:
        a.confirmed(name).unlink(missing_ok=True)
    positioning.updated(a)
    a.storage("session").unlink()
    return a.final


def complete(a, owner, shelve=False, preview=False):
    job = a.get("session")
    if not job or job["owner"] != owner:
        raise ValueError("请核对本篇 session.json 中的编辑者")
    work = inside(a.path / "工作", job["tag"])
    if "commit" in job:
        if shelve or preview:
            raise ValueError("上次提交中断，请用 finish 继续")
        return submit(a, job)
    if shelve:
        a.storage("session").unlink()
        return work
    cfg = load(work / "校准.json")
    if materials(a) != job["basis"] or cfg["basis"] != job["basis"]:
        raise ValueError("素材或底本发生变化，请搁置并重新领取")
    if signature(a.markdown()) != job["base"]:
        raise ValueError("编辑期间成稿被修改，已保留两个版本")
    text = read(work / "稿件.md")
    if not text.strip():
        raise ValueError("工作稿为空")
    record = load(work / "记录.json")
    prior = a.get("review", {})
    old = a.get("reference", {})
    video = a.state["files"]["video"]["sha"]
    ids = calibration.Numbers(a.id, old, prior)
    rows = calibration.calibrate(a, parse(text), cfg["changes"], ids)
    if prior.get("video") != video:
        for key in ids.old:
            ids.retire(key, [])
        prior = {}
    prepare_checks(record, prior, rows, job["tag"])
    validate(record, a.state["duration"])
    calibration.link(record["notes"], rows, ids)
    record.update(
        text=text,
        basis=job["basis"],
        owner=owner,
        video=video,
        round=job["tag"],
        sources=a.sources(),
        results=a.state["results"].copy(),
        draft=a.state["files"].get("draft", {}).get("sha"),
        revisions=calibration.revisions(a, rows, ids, prior),
        edits=prior.get("edits", []),
    )
    for edit in record["edits"]:
        edit["lines"] = list(
            dict.fromkeys(v for k in edit["lines"] for v in ids.resolve(k))
        )
    ref = {"video": video, "rows": rows, "history": ids.history}
    data = positioning.build(a, text, record["notes"], source=rows)
    weak = positioning.validate(a, data, text, record["notes"], rows)
    scope = check_records(a, record, ref, data)
    if preview:
        path = work / "预览.json"
        save(path, {"reference": ref, "index": data, "review": record})
        return {
            "file": path,
            "rows": len(rows),
            "low_confidence": weak,
            "coverage": scope,
        }
    if a.storage("review").exists():
        save(work / "上次确认.json", a.get("review"))
    if old:
        save(work / "上次底本.json", old)
    if a.final.exists():
        save(work / "编辑前.md", a.markdown())
    if signature(a.markdown()) != job["base"] or materials(a) != job["basis"]:
        raise ValueError("成稿或材料有新修改，工作稿已保留")
    job["commit"] = [record, ref]
    a.put("session", job)
    return submit(a, job)
