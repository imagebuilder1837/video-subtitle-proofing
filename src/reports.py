"""使用当前成稿及独立的校对记录，生成可以重新替换的查阅资料。"""

import csv
import html
import io
import os
from pathlib import Path
from urllib.parse import quote

from positioning import indexed
from workspace import CHANNELS, articles, save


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


def summary(project, tools):
    lines = [
        f"# {project.name[9:]} · 校对说明",
        "",
        "|篇号|文稿|状态|检查方式|记录数|",
        "|---|---|---|---|---:|",
    ]
    if (project / "其他/校对说明.md").is_file():
        lines[2:2] = [
            "[迁入时的校对说明](其他/校对说明.md)　·　[逐句对照与原片](其他/声画差异.html)",
            "",
        ]
    details = []
    for a in articles(project):
        state = a.status(tools)
        review = a.get("review", {})
        title = a.final.stem
        if a.final.is_file():
            title = f"[{title}]({quote(a.item['final'])})"
        notes = review.get("notes", [])
        lines.append(
            f"|{a.id}|{title}|{state['status']}|{state['method'] or '—'}|{len(notes)}|"
        )
        if notes:
            details.extend(["", f"## {a.id}　{a.final.stem}", ""])
        for n in notes:
            sources = n.get("source", "")
            if isinstance(sources, list):
                sources = " ".join(f"[{k}]({v})" for k, v in sources)
            stamp = clock(n["t"])
            if n.get("ref") and (project / "其他/声画差异.html").exists():
                stamp = f"[{stamp}](其他/声画差异.html#{n['ref']})"
            details.append(f"- {stamp}　{n['type']}　{n['text']} {sources}".rstrip())
    dest = project / "校对说明.md"
    save(dest, "\n".join(lines + details) + "\n")
    return dest


def report(a, tools):
    folder = a.project / "对照"
    dst = folder / (a.id + ".html")
    video = quote(Path(os.path.relpath(a.video, folder)).as_posix())
    state = a.status(tools)
    notices = html.escape("、".join(state["notices"]))
    title = html.escape(a.final.stem)
    doc = [
        f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · 逐句对照</title>
<style>body{{margin:auto;padding:1rem;max-width:68rem;color:#263630;background:#fbfbf8;font:16px/1.6 system-ui}}
h1{{font-size:1.3rem}}header{{display:flex;gap:1rem;align-items:center;position:sticky;top:0;background:#fbfbf8;padding:.6rem 0}}
video{{width:45%;max-height:28vh;background:#172622}}input,button{{font:inherit;max-width:100%}}input{{box-sizing:border-box;width:100%}}
button{{cursor:pointer;color:#095747;border:0;border-radius:4px;background:#e0f0e9}}article{{padding:.75rem 0;border-top:1px solid #ddd}}
article:target{{background:#eef5e4}}small{{color:#565b57}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}}</style>
<h1>{title}</h1><p>{state["status"]}　{notices}　{html.escape(state["method"] or "机器材料")}</p>
<header><video controls preload="metadata" src="{video}"></video>
<div><input type="search" placeholder="查找文字或时间" aria-label="查找"><small>点时间回放。正文定位略去标点，时间按原句估计。</small></div></header>"""
    ]
    tsv = io.StringIO()
    tab = csv.writer(tsv, dialect="excel-tab")
    tab.writerow(
        [
            "起点秒",
            "终点秒",
            "原始识别或校对底本",
            "音频稿",
            "已有草稿",
            "成稿定位",
            "提示",
        ]
    )
    aligned = indexed(a)["rows"]

    def row(t, label, body, ident):
        doc.append(
            f'<article id="{ident}"><button data-t="{float(t)}">{clock(t)}</button> '
            f"{html.escape(label)}<br><small>{html.escape(body)}</small></article>"
        )

    for field, differences in a.differences().items():
        name, section = field.split(".")
        label = CHANNELS[name] + ("候选画面" if section == "candidates" else "")
        for k, delta in enumerate(differences):
            body = " / ".join(delta["from"]) + " → " + " / ".join(delta["to"])
            row(delta["t"], label + "变化", body, f"{field}-{k}")
    for k, record in enumerate(a.get("review", {}).get("notes", []), 1):
        row(record["t"], record["type"], record["text"], f"note{k}")
    for k, r in enumerate(a.comparison()):
        flags = "、".join(r.get("flags", []))
        words = aligned[k]["text"] if k < len(aligned) else ""
        tab.writerow(
            [
                r["t"],
                r["end"],
                r["text"],
                r.get("voice", ""),
                r.get("draft", ""),
                words,
                flags,
            ]
        )
        voice = "　原声转写 " + r["voice"] if r.get("voice") else ""
        row(r["t"], r["text"], f"{flags}{voice}　正文定位 {words}", f"line{k + 1}")
    doc.append("""<script>
const video=document.querySelector('video');
document.addEventListener('click',e=>{if(e.target.matches('button')){
video.currentTime=Number(e.target.dataset.t);video.play().catch(()=>{});}});
document.querySelector('input').oninput=e=>document.querySelectorAll('article').forEach(r=>{
r.hidden=!r.textContent.toLowerCase().includes(e.target.value.trim().toLowerCase())});
</script></html>""")
    save(dst, "\n".join(doc))
    save(dst.with_suffix(".tsv"), "\ufeff" + tsv.getvalue())
    return dst
