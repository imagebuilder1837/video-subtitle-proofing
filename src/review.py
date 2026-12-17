"""按篇领取、预览、提交与核验。"""

from datetime import datetime
from urllib.parse import unquote

import calibration
import positioning
from alignment import changes, norm
from checks import coverage, handoff_checks, prepare_checks, validate_check
from manuscript import parse
from workspace import (
    CHANNELS,
    Article,
    BusyError,
    article_id,
    inside,
    load,
    read,
    save,
    sha,
    signature,
)


def materials(a):
    if a.body_markers(load(a.project / "project.json")) != a.body_after:
        raise ValueError(f"{a.id} 正文界标配置已改变，请重新读取项目")
    if a.pending():
        raise ValueError("请先运行 prepare，准备当前视频的校对材料")
    for name in CHANNELS:
        if signature(a.get(name)) != a.state["results"][name]:
            raise ValueError(f"{CHANNELS[name]}与领取依据有出入，请恢复或重新识别")
    return a.basis()


def skip_reason(a, tools):
    if not all(a.storage(name).is_file() for name in CHANNELS):
        return "待处理"
    state = a.status(tools)
    if state["pending"]:
        return "待处理"
    if state["status"] not in ("待审稿", "待复核"):
        return state["status"]


def claim(project, numbers, owner, tools):
    if not numbers or not owner.strip():
        raise ValueError("请指定可领取的篇号和编辑者")
    data = load(project / "project.json")
    keys = dict.fromkeys(article_id(n, data["items"]) for n in numbers)
    skipped, errors = {}, {}
    for key in keys:
        try:
            a = Article(project, key, data)
            # 扫描清单时给准备、提交和验收留出篇目锁。
            if reason := skip_reason(a, tools):
                skipped[key] = reason
                continue
            with a.guard():
                a.state = a.get("state", {})
                if reason := skip_reason(a, tools):
                    skipped[key] = reason
                    continue
                work = begin(a, owner)
                return {
                    "id": key,
                    "owner": owner,
                    "round": work.name,
                    "work": work,
                    "skipped": skipped,
                    "errors": errors,
                }
        except BusyError:
            skipped[key] = "占用"
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            errors[key] = str(exc)
    return {"id": None, "skipped": skipped, "errors": errors}


def begin(a, owner):
    if not owner.strip():
        raise ValueError("请填写本篇的编辑者标识")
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
    positioning.updated(a)
    job = {"owner": owner, "base": signature(text), "basis": basis}
    cfg = {"basis": basis, "replace": {}, "changes": []}
    record = {"mode": "按疑点", "notes": prior.get("notes", []), "open": []}
    return start_round(a, job, start, cfg, record)


def start_round(a, job, text, cfg, record):
    job["tag"] = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    work = a.path / "工作" / job["tag"]
    work.mkdir(parents=True)
    save(work / "稿件.md", text)
    save(work / "校准.json", cfg)
    save(work / "记录.json", dict(record, read=False, method="按需核对", checks=[]))
    a.put("session", job)
    return work


def validate(record, duration, *, preview=False):
    if not preview and (
        record.get("read") is not True or not record.get("method", "").strip()
    ):
        raise ValueError("请在通读后填写检查方式及 read")
    if record.get("mode", "按疑点") not in ("按疑点", "全量"):
        raise ValueError("mode 取按疑点或全量")
    if record.get("open") and not preview:
        raise ValueError("尚有待解决的问题，工作稿已保留")
    for row in record["notes"]:
        if not 0 <= row["t"] <= row.get("end", row["t"]) <= duration + 0.1:
            raise ValueError(f"请核对 notes 的时间 {row}")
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
            raise ValueError("声画差异请写明 screen、voice、adopted 和判断理由 text")
        if row["type"] == "原声补录" and row.get("end", 0) <= row["t"]:
            raise ValueError("补录需要独立的起止时间")


def images_present(doc, final):
    for url in doc["images"]:
        name = unquote(url)
        if not inside(final.parent, name).is_file():
            raise FileNotFoundError(name)


def check_records(a, record, ref, data, *, preview=False):
    validate(record, a.state["duration"], preview=preview)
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
    for i, c in enumerate(record["checks"], 1):
        try:
            validate_check(c, a.state["duration"])
            if unknown := set(c.get("lines", [])) - by_id.keys():
                raise ValueError(f"检查范围缺少对应字幕 {sorted(unknown)}")
        except ValueError as exc:
            raise ValueError(f"第 {i} 条检查记录：{exc}") from exc
    scope = coverage(
        record,
        rows,
        a.state["duration"],
        a.get("audio").get("source") != "无音轨",
        preview=preview,
    )
    supplements = {
        key for n in record["notes"] if n["type"] == "原声补录" for key in n["lines"]
    }
    scope["unlinked_supplements"] = [
        r["id"]
        for r in rows
        if r["kind"] == "原声补录" and r["text"] and r["id"] not in supplements
    ]
    scope["missing_supplements"] = [
        n["ref"]
        for n in record["notes"]
        if n["type"] == "原声补录"
        and not any(t <= n["t"] and end >= n["end"] for t, end in scope["heard"])
    ]
    if not preview:
        if keys := scope["unlinked_supplements"]:
            raise ValueError(f"{keys[0]} 请单列原声补录或校准来源")
        if keys := scope["missing_supplements"]:
            raise ValueError(f"请记录补录 {keys[0]} 的实际回听范围")
    return scope


def verify(a, tools, *, full=False):
    state = a.status(tools)
    if state["status"] != "已校对" or state["pending"]:
        raise ValueError(state)
    record = a.get("review")
    if full and record.get("mode") != "全量":
        raise ValueError(f"{a.id} 本次要求全量检查，请核对审校范围")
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
        "owner": record.get("owner"),
        "round": record.get("round"),
        "mode": record.get("mode", "按疑点"),
        "method": record["method"],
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
        or record.get("body_after", {}) != a.body_after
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


def position_changes(previous, rows):
    def locations(records):
        return {r["id"]: {k: r[k] for k in ("t", "end", "text")} for r in records}

    before, after = locations(previous), locations(rows)
    return {
        key: {"from": before.get(key), "to": after.get(key)}
        for key in before | after
        if before.get(key) != after.get(key)
    }


def session(a, owner):
    job = a.get("session")
    if not job or job["owner"] != owner:
        raise ValueError("请核对本篇 session.json 中的编辑者")
    return job


def check_inputs(a, job, cfg):
    if materials(a) != job["basis"] or cfg["basis"] != job["basis"]:
        raise ValueError("素材或底本发生变化，请搁置并重新领取")
    if signature(a.markdown()) != job["base"]:
        raise ValueError("编辑期间成稿被修改，已保留两个版本")


def corrections(cfg):
    replacements = cfg.get("replace", {})
    if not isinstance(replacements, dict) or not all(
        isinstance(s, str) and s.strip() for s in replacements.values()
    ):
        raise ValueError("请用 replace 提供编号和对应的画面文字，删除行用 changes")
    return [
        {"from": [key], "to": [{"source": source, "text": source}]}
        for key, source in replacements.items()
    ] + cfg["changes"]


def handoff(a, owner, successor):
    job = session(a, owner)
    if "commit" in job:
        raise ValueError("上次提交中断，请用 finish 继续")
    if not successor.strip() or successor == owner:
        raise ValueError("请填写新编辑者的独立标识")
    text, cfg, record = a.work_inputs(job)
    check_inputs(a, job, cfg)
    rows = []
    if job.get("handoff", {}).get("lines") or any(
        str(k).startswith("L") for c in record["checks"] for k in c.get("lines", [])
    ):
        ids = calibration.Numbers(a.id, a.get("reference", {}), a.get("review", {}))
        rows = calibration.calibrate(a, parse(a.body(text)), corrections(cfg), ids)
    transfer = handoff_checks(a, record["checks"], rows, job)
    next_job = {
        "owner": successor,
        "base": job["base"],
        "basis": job["basis"],
        "handoff": transfer,
    }
    return start_round(a, next_job, text, cfg, record)


def complete(a, owner, shelve=False, preview=False, *, ready=False, accept=None):
    if accept is not None:
        job = a.get("session", {})
        if (
            owner is not None
            or preview
            or ready
            or shelve
            or "ready" not in job
            or job["tag"] != accept
        ):
            raise ValueError("请核对待提交的轮次，按交接记录执行 finish --accept")
        owner = job["owner"]
    else:
        job = session(a, owner)
    work = inside(a.path / "工作", job["tag"])
    if "commit" in job:
        if shelve or preview or ready:
            raise ValueError("上次提交中断，请用 finish 继续")
        return submit(a, job)
    if shelve:
        a.storage("session").unlink()
        return work
    text, cfg, record = a.work_inputs(job)
    check_inputs(a, job, cfg)
    if not text.strip():
        raise ValueError("工作稿为空")
    body = a.body(text)
    stamp = a.work_signature(text, cfg, record)
    if "ready" in job and not (ready or preview) and job["ready"] != stamp:
        raise ValueError("交接后正文、校准或检查记录已改变，请负责人重新确认")
    prior = a.get("review", {})
    old = a.get("reference", {})
    video = a.state["files"]["video"]["sha"]
    ids = calibration.Numbers(a.id, old, prior)
    patches = corrections(cfg)
    rows = calibration.calibrate(a, parse(body), patches, ids)
    if prior.get("video") != video:
        for key in ids.old:
            ids.retire(key, [])
        prior = {}
    prepare_checks(a, record, prior, rows, job)
    validate(record, a.state["duration"], preview=preview)
    calibration.link(record["notes"], rows, ids)
    record.update(
        text=text,
        body_after=a.body_after,
        draft_body=signature(a.draft_body()),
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
    scope = check_records(a, record, ref, data, preview=preview)
    if preview:
        path = work / "预览.json"
        before = a.body(a.markdown()) if a.final.is_file() else a.draft_body()
        delta = changes(before.splitlines(), body.splitlines())
        moved = position_changes(old["rows"], rows) if old else {}
        save(
            path,
            {
                "reference": ref,
                "index": data,
                "review": record,
                "changes": delta,
                "positions": moved,
                "calibration": patches,
                "coverage": scope,
            },
        )
        return {
            "file": path,
            "read": record.get("read") is True,
            "open": record.get("open", []),
            "changes": len(delta),
            "positions": len(moved),
            "calibrations": len(patches),
            "rows": len(rows),
            "low_confidence": weak,
            "coverage": scope,
        }
    check_inputs(a, job, cfg)
    current = a.work_inputs(job)
    if current[0] != text or a.work_signature(*current) != stamp:
        raise ValueError("核验期间工作稿有变动，请核对后重试")
    if ready:
        job["ready"] = stamp
        a.put("session", job)
        return {
            "state": "待提交",
            "owner": owner,
            "round": job["tag"],
            "mode": record.get("mode", "按疑点"),
            "coverage": scope,
        }
    if a.storage("review").exists():
        save(work / "上次确认.json", a.get("review"))
    if old:
        save(work / "上次底本.json", old)
    if a.final.exists():
        save(work / "编辑前.md", a.markdown())
    job["commit"] = [record, ref]
    a.put("session", job)
    return submit(a, job)
