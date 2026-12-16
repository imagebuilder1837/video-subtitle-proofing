"""视频文案校对工作台。"""

import argparse
import importlib.util
import json
import math
import shutil
import sys
from contextlib import ExitStack
from pathlib import Path

import media
from workspace import (
    CHANNELS,
    ROOT,
    Article,
    articles,
    directory,
    init,
    prepare,
    register,
    sha,
)


def emit(value):
    print(json.dumps(value, ensure_ascii=False, default=str), flush=True)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(required=True, dest="cmd")
    for name, desc in [
        ("doctor", "检测运行环境"),
        ("init", "创建日期开头的项目"),
        ("add", "导入素材"),
        ("probe", "列出媒体轨道"),
        ("status", "查看状态"),
        ("prepare", "生成或复用机器材料"),
        ("begin", "领取校对工作稿"),
        ("finish", "核验并提交工作稿"),
        ("shelve", "保留工作稿并让出篇目"),
        ("export", "导出一路机器稿为 SRT"),
        ("sync", "识别手工改稿并更新定位"),
        ("find", "从正文定位原片"),
        ("sheet", "批量查看字幕条或场景拼图"),
        ("frame", "截取高清画面"),
        ("clip", "提取原声片段"),
        ("restore", "按取帧记录补齐截图缓存"),
        ("report", "导出当前对照网页和明细表"),
        ("summary", "生成项目校对说明"),
        ("cache", "统计或清理缓存"),
        ("verify", "验收各篇正式交付"),
    ]:
        sub = commands.add_parser(name, help=desc, description=desc)
        if name == "doctor":
            continue
        sub.add_argument(
            "project",
            help="YYYYMMDD_项目名",
            **({"nargs": "?"} if name == "cache" else {}),
        )
        if name == "add":
            sub.add_argument("files", type=Path, nargs="+")
            sub.add_argument("--draft", type=Path)
            sub.add_argument("--transcript", type=Path)
            choice = sub.add_mutually_exclusive_group()
            choice.add_argument("--subtitle", type=Path)
            choice.add_argument("--track", type=int)
        if name == "report":
            sub.add_argument(
                "--markdown", action="store_true", help="另存声画差异、补录和编者注依据"
            )
        if name in ("init", "add", "summary", "report"):
            continue
        if name in (
            "status",
            "prepare",
            "restore",
            "cache",
            "verify",
            "sync",
        ):
            sub.add_argument("id", nargs="?", help="省略则处理所有篇目")
        else:
            sub.add_argument("id")
        if name == "prepare":
            sub.add_argument(
                "--stage", choices=("all", "audio", "screen", "compare"), default="all"
            )
            sub.add_argument(
                "--force", action="store_true", help="重新生成选定的机器结果"
            )
        if name in ("begin", "finish", "shelve"):
            sub.add_argument("--owner", required=True)
        if name == "export":
            sub.add_argument("channel", choices=CHANNELS)
        if name == "sync":
            sub.add_argument("--rebuild", action="store_true")
        if name == "find":
            sub.add_argument("query")
        if name in ("frame", "clip"):
            sub.add_argument("start", type=float)
            if name == "clip":
                sub.add_argument("end", type=float)
        if name == "finish":
            sub.add_argument("--preview", action="store_true")
        if name == "sheet":
            sub.add_argument("--scene", action="store_true", help="查看候选画面")
            sub.add_argument("--ids", nargs="+", default=[])
            sub.add_argument("--doubts", action="store_true", help="只查机器疑点")
            sub.add_argument("--step", type=float, help="按固定秒数查看场景")
        if name in ("restore", "sheet"):
            sub.add_argument("--start", type=float, default=0)
            sub.add_argument("--end", type=float, default=math.inf)
        if name == "cache":
            sub.add_argument("--clear", action="store_true")
    return p


def cache(project, key, clear):
    root = ROOT.resolve() / ".cache"
    if root.is_symlink() or root.resolve() != root:
        raise ValueError("请核实工作台缓存目录")
    if not root.exists():
        return {"bytes": 0}
    paths = [root / project.name] if project else list(root.iterdir())
    if key:
        paths = [root / project.name / Article(project, key).id]
    with ExitStack() as busy:
        for path in paths:
            if (
                path.is_symlink()
                or path.resolve() != path.absolute()
                or not path.resolve().is_relative_to(root.resolve())
            ):
                raise ValueError(f"请核实缓存范围 {path}")
            if not clear or not path.is_dir():
                continue
            folder = project if key else ROOT / "projects" / path.name
            if (folder / "project.json").is_file():
                for a in articles(folder, key):
                    busy.enter_context(a.guard())
        sizes = {}
        for path in paths:
            if not path.exists():
                continue
            sizes[str(path)] = (
                sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
                if path.is_dir()
                else path.stat().st_size
            )
            if clear:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
        return {"bytes": sum(sizes.values()), "paths": sizes, "cleared": clear}


def run_one(a, args, tools):
    import positioning
    import review

    cmd = args.cmd
    if cmd == "prepare":
        return {
            "processed": prepare(a, tools, args.stage, args.force),
            **a.status(tools),
        }
    if cmd == "probe":
        return media.probe(a.video, tools)
    if cmd == "begin":
        return review.begin(a, args.owner)
    if cmd in ("finish", "shelve"):
        return review.complete(
            a, args.owner, cmd == "shelve", getattr(args, "preview", False)
        )
    if cmd in ("sync", "find", "export") and a.pending():
        raise ValueError("请先运行 prepare，更新原片或配套材料")
    if cmd == "export":
        from reports import export

        return export(a, args.channel)
    if cmd == "sync":
        delta = positioning.updated(a, args.rebuild)
        return {"changes": len(delta), "file": a.storage("changes")}
    if cmd == "find":
        return positioning.find(a, args.query)
    if cmd == "verify":
        return review.verify(a, tools)
    if cmd == "sheet":
        from pictures import sheet

        return sheet(
            a, args.scene, args.start, args.end, args.ids, args.doubts, args.step
        )
    if cmd in ("frame", "clip"):
        t = args.start
        duration = a.state.get("duration") or float(
            media.probe(a.video, tools)["format"]["duration"]
        )
        if not 0 <= t < duration:
            raise ValueError("提取时间应在原片内")
        if cmd == "clip":
            if not t < args.end <= duration + 0.1:
                raise ValueError("核对起止时间")
            file = a.cache / "clips" / f"{t:.3f}-{args.end:.3f}.mp3"
            media.clip(a.video, tools, t, args.end, file)
        else:
            from pictures import frame

            file = a.cache / "frames" / f"{t:.3f}.jpg"
            frame(a.video, t, file)
        return file
    if cmd == "restore":
        from pictures import restore

        images = a.get("images", {})
        if images and a.state["image_source"] != sha(a.video):
            raise ValueError("请使用与旧截图对应的原片")
        selected = {k: s for k, s in images.items() if args.start <= s["t"] < args.end}
        return {
            "restored": restore(a.video, a.cache, selected),
            "selected": len(selected),
        }
    raise ValueError(cmd)


def main():
    args = parser().parse_args()
    tools = media.tools(ROOT)
    if args.cmd == "doctor":
        ocr = tools["ocr"]
        paths = tools | {"ocr_script": ocr.with_name("PPOCR_api.py") if ocr else None}
        missing = [key for key, x in paths.items() if x is None or not x.is_file()]
        missing += [
            key
            for key in ["rapidfuzz", "av", "cv2", "numpy", "PIL", "markdown_it"]
            if not importlib.util.find_spec(key)
        ]
        emit({"python": sys.executable, "tools": paths, "missing": missing})
        return int(bool(missing))
    if args.cmd == "init":
        emit(init(args.project))
        return 0
    project = directory(args.project) if args.project else None
    if args.cmd == "cache":
        emit(cache(project, args.id, args.clear))
        return 0
    if args.cmd == "add":
        emit(
            register(
                project,
                args.files,
                args.draft,
                args.subtitle,
                args.transcript,
                args.track,
            )
        )
        return 0
    if args.cmd in ("summary", "report"):
        from reports import publish

        emit(
            publish(
                project, tools, args.cmd == "report", getattr(args, "markdown", False)
            )
        )
        return 0
    failed = False
    for a in articles(project, args.id):
        try:
            if args.cmd == "status":
                emit(a.status(tools))
            else:
                with a.guard():
                    a.state = a.get("state", {})
                    emit({"id": a.id, "result": run_one(a, args, tools)})
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            emit({"id": a.id, "error": str(exc)})
            failed = True
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as error:
        emit({"error": str(error)})
        sys.exit(1)
