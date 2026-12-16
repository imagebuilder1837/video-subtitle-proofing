"""Agent 的工作稿、人工改稿后的定位和独立交付。"""

from datetime import datetime
from urllib.parse import unquote

import positioning
from alignment import IMAGE
from workspace import inside, load, read, save, signature


def begin(a, owner):
    if a.pending():
        raise ValueError("请先运行 prepare，准备当前视频的校对材料")
    if a.get("session"):
        raise ValueError("篇目已被领取，请查看 session.json 中的编辑者和工作目录")
    text = a.markdown()
    prior = a.get("review", {})
    if text:
        start = text
    elif "draft" in a.item:
        start = read(a.file("draft"))
    else:
        start = "\n".join(row["text"] for row in a.comparison())
    tag = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    work = a.path / "工作" / tag
    work.mkdir(parents=True)
    save(work / "稿件.md", start)
    save(
        work / "记录.json",
        {
            "read": False,
            "method": "按需核对",
            "checks": [],
            "notes": prior.get("notes", []),
            "open": [],
        },
    )
    positioning.updated(a)
    a.put(
        "session",
        {
            "owner": owner,
            "tag": tag,
            "base": signature(text),
            "basis": a.basis(),
        },
    )
    return work


def validate(record, duration):
    if record.get("read") is not True or not record.get("method", "").strip():
        raise ValueError("请在通读后填写检查方式及 read")
    if record.get("open"):
        raise ValueError("尚有待解决的问题，工作稿已保留")
    for group in ("notes", "checks"):
        for row in record[group]:
            if not 0 <= row["t"] <= row.get("end", row["t"]) <= duration + 0.1:
                raise ValueError(f"请核对 {group} 的时间 {row}")
            if group == "checks":
                if not row.get("kind") or not row.get("result"):
                    raise ValueError("检查记录需要填写 kind 和 result")
            elif not row.get("type") or not row.get("text"):
                raise ValueError("校订记录需要填写 type 和 text")
            elif row["type"] == "编者注" and not row.get("source"):
                raise ValueError("编者注请附依据 source")


def images_present(text, final):
    for url in IMAGE.findall(text):
        name = unquote(url.strip("<>"))
        if not inside(final.parent, name).is_file():
            raise FileNotFoundError(name)


def complete(a, owner, shelve=False):
    job = a.get("session")
    if not job or job["owner"] != owner:
        raise ValueError("请核对本篇 session.json 中的编辑者")
    work = inside(a.path / "工作", job["tag"])
    if shelve:
        (a.path / "session.json").unlink()
        return work
    if a.pending() or job["basis"] != a.basis():
        raise ValueError("素材或处理配置发生变化，请搁置工作稿后重做受影响的阶段")
    text = read(work / "稿件.md")
    if not text.strip():
        raise ValueError("工作稿为空")
    record = load(work / "记录.json")
    validate(record, a.state["duration"])
    images_present(text, a.final)
    data = positioning.build(a, text, record["notes"])
    positioning.validate(a, data, text, record["notes"])
    prior = a.get("review", {})
    if prior:
        save(work / "上次确认.json", prior)
    if signature(a.markdown()) != job["base"]:
        raise ValueError(
            "编辑期间成稿被修改，已保留两个版本。请先搁置工作稿，再合并改动"
        )
    if a.final.exists():
        save(work / "编辑前.md", a.markdown())
    if signature(a.markdown()) != job["base"]:
        raise ValueError("成稿有新修改，工作稿已保留")
    save(a.final, text)
    a.put(
        "review",
        record
        | {
            "text": text,
            "basis": job["basis"],
            "owner": owner,
            "video": a.state["files"]["video"]["sha"],
            "sources": a.sources(),
            "results": a.state["results"].copy(),
        },
    )
    for name in a.state["results"]:
        a.confirmed(name).unlink(missing_ok=True)
    a.put("index", data)
    positioning.updated(a)
    (a.path / "session.json").unlink()
    return a.final
