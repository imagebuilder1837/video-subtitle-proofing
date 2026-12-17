"""视频文案校对工作台。"""

import argparse
import importlib.util
import json
import math
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import media
from workspace import (
    CHANNELS,
    ROOT,
    Article,
    article_id,
    articles,
    directory,
    init,
    load,
    lock,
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
        ("claim", "从指定篇号中依次尝试，领取一篇就绪稿件"),
        ("begin", "领取校对工作稿"),
        ("handoff", "将工作稿与实际检查依据交给下一位编辑者"),
        ("finish", "核验并提交工作稿"),
        ("shelve", "保留工作稿并让出篇目"),
        ("export", "导出一路机器稿为 SRT"),
        ("sync", "识别手工改稿并更新定位"),
        ("find", "从正文定位原片"),
        ("compare", "按机器行查看画面稿、音频稿与草稿"),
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
        if name == "claim":
            sub.add_argument("ids", nargs="+", help="按优先级排列的篇号")
            sub.add_argument("--owner", required=True)
            continue
        if name == "verify":
            scope = sub.add_mutually_exclusive_group()
            scope.add_argument("id", nargs="?", help="单篇验收，省略则验收整项目")
            scope.add_argument(
                "--batch", nargs="+", metavar="ID", help="验收指定篇目和全项目交付文件"
            )
            sub.add_argument("--full", action="store_true", help="要求全量检查")
        elif name in ("status", "prepare", "restore", "cache", "sync"):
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
        if name in ("begin", "handoff", "shelve"):
            sub.add_argument("--owner", required=True)
        if name == "handoff":
            sub.add_argument("--to", required=True, help="新编辑者标识")
        if name == "export":
            sub.add_argument("channel", choices=CHANNELS)
        if name == "sync":
            sub.add_argument("--rebuild", action="store_true")
        if name == "find":
            sub.add_argument("query")
        if name == "frame":
            sub.add_argument("times", type=float, nargs="*", help="一个或多个取帧秒数")
        if name in ("sheet", "frame"):
            sub.add_argument("--preview", metavar="VERSION", help="按本轮预览底本取帧")
        if name == "clip":
            sub.add_argument("start", type=float, nargs="?", default=0)
            sub.add_argument("end", type=float, nargs="?", help="分段时默认到片尾")
            sub.add_argument("--segment", type=float, help="按原片秒数分段")
            sub.add_argument(
                "--overlap", type=float, default=0, help="相邻片段重叠秒数"
            )
            sub.add_argument("--speed", type=float, default=1, help="播放倍速 0.5 至 2")
        if name == "finish":
            actor = sub.add_mutually_exclusive_group(required=True)
            actor.add_argument("--owner")
            actor.add_argument(
                "--accept", metavar="ROUND", help="按轮次提交已交接的稿件"
            )
            options = sub.add_mutually_exclusive_group()
            options.add_argument("--preview", action="store_true")
            options.add_argument(
                "--ready", action="store_true", help="完成核验，转为待提交"
            )
        if name in ("sheet", "compare", "frame"):
            sub.add_argument("--ids", nargs="+", default=[])
            sub.add_argument(
                "--range", action="store_true", help="按 --ids 首尾编号连续查阅"
            )
        if name in ("sheet", "compare"):
            sub.add_argument("--doubts", action="store_true", help="只查机器疑点")
        if name == "sheet":
            sub.add_argument("--compact", action="store_true", help="每页容纳双倍画面")
            sub.add_argument("--scene", action="store_true", help="查看候选画面")
            sub.add_argument("--step", type=float, help="按固定秒数查看场景")
        if name in ("restore", "sheet", "compare"):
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


def run_one(a, args, tools, audio=None):
    import positioning
    import review

    cmd = args.cmd
    if cmd == "prepare":
        if audio is None:
            processed = prepare(a, tools, args.stage, args.force)
        else:
            processed = audio + prepare(a, tools, "screen", args.force)
            processed += prepare(a, tools, "compare", args.force)
        return {"processed": processed, **a.status(tools)}
    if cmd == "probe":
        return media.probe(a.video, tools)
    if cmd == "begin":
        return review.begin(a, args.owner)
    if cmd == "handoff":
        return review.handoff(a, args.owner, args.to)
    if cmd == "shelve":
        return review.complete(a, args.owner, shelve=True)
    if cmd == "finish":
        return review.complete(
            a, args.owner, preview=args.preview, ready=args.ready, accept=args.accept
        )
    if cmd in ("sync", "find", "export", "compare") and a.pending():
        raise ValueError("请先运行 prepare，更新原片或配套材料")
    if cmd == "export":
        from reports import export

        return export(a, args.channel)
    if cmd == "sync":
        delta = positioning.updated(a, args.rebuild)
        return {
            "changes": len(delta),
            "file": a.storage("changes"),
            "conflicts": a.get("index")["conflicts"],
        }
    if cmd == "find":
        return positioning.find(a, args.query)
    if cmd == "verify":
        return review.verify(a, tools, full=getattr(args, "full", False))
    if cmd == "compare":
        rows = media.select_rows(
            a.comparison(), args.start, args.end, args.ids, args.doubts, args.range
        )
        result = []
        fields = ("id", "t", "end", "flags", "voice_range")
        for r in rows:
            voice_only = r.get("channel") == "原声" or r.get("supplement")
            row = {k: r[k] for k in fields if k in r}
            row.update(
                screen="" if voice_only else r["text"],
                voice=r["text"] if voice_only else r.get("voice", ""),
                draft=r.get("draft", ""),
            )
            result.append(row)
        return result
    if cmd == "sheet":
        from pictures import sheet

        return sheet(
            a,
            args.scene,
            args.start,
            args.end,
            args.ids,
            args.doubts,
            args.step,
            compact=args.compact,
            is_range=args.range,
            preview=args.preview,
        )
    if cmd in ("frame", "clip"):
        duration = a.state.get("duration") or float(
            media.probe(a.video, tools)["format"]["duration"]
        )
        if cmd == "clip":
            return media.clips(
                a,
                tools,
                duration,
                args.start,
                args.end,
                segment=args.segment,
                overlap=args.overlap,
                speed=args.speed,
            )
        from pictures import frames

        return frames(a, duration, args.times, args.ids, args.range, args.preview)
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


def prepare_audio(a, tools, force):
    with a.guard():
        a.state = a.get("state", {})
        return prepare(a, tools, "audio", force)


def run_articles(project, args, tools):
    if args.cmd != "verify" or args.id is not None:
        return run_batch(list(articles(project, args.id)), args, tools)

    import reports

    with lock(project / "审校/.project.lock", wait=True):
        manifest = load(project / "project.json")
        items = manifest["items"]
        if not items:
            raise ValueError("项目尚未登记篇目")
        all_articles = {k: Article(project, k, manifest) for k in items}
        keys = dict.fromkeys(article_id(n, items) for n in args.batch or items)
        batch = [all_articles[k] for k in keys]
        seen = {}
        for a in all_articles.values():
            for path in (a.video, a.final):
                if path in seen:
                    raise ValueError(f"篇目 {seen[path]} 和 {a.id} 共用路径 {path}")
                seen[path] = a.id
        versions = {a: reports.stamp(a) for a in all_articles.values()}
        try:
            if run_batch(batch, args, tools):
                return 1
            audit = reports.verify_files(
                project, tools, manifest, require_summary=bool(args.batch)
            )
        finally:
            reports.check_versions(project, manifest, versions)
        emit({"project": project.name, "articles": len(batch), "result": audit})
    return 0


def run_batch(batch, args, tools):
    failed = False
    with ExitStack() as stack:
        work = {}
        if args.cmd == "prepare" and args.stage == "all" and len(batch) > 1:
            # 后台依次处理音轨，前台接手画面和对照。等音轨时释放篇目锁。
            pool = ThreadPoolExecutor(max_workers=1)
            stack.callback(pool.shutdown, cancel_futures=True)
            work = {
                a.id: pool.submit(prepare_audio, a, tools, args.force) for a in batch
            }
        for a in batch:
            try:
                if args.cmd == "status":
                    a.state = a.get("state", {})
                    emit(a.status(tools))
                    continue
                audio = work[a.id].result() if work else None
                with a.guard():
                    a.state = a.get("state", {})
                    result = run_one(a, args, tools, audio)
                emit({"id": a.id, "result": result})
            except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
                emit({"id": a.id, "error": str(exc)})
                failed = True
    return int(failed)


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
    if args.cmd == "claim":
        from review import claim

        result = claim(project, args.ids, args.owner, tools)
        emit(result)
        return int(result["id"] is None and bool(result["errors"]))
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
    return run_articles(project, args, tools)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, RuntimeError, TypeError) as error:
        emit({"error": str(error)})
        sys.exit(1)
