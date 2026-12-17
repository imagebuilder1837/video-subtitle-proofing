"""从原片提取高清画面，或按取帧记录补齐缓存。"""

import math
from pathlib import Path, PureWindowsPath

import av
from PIL import Image, ImageDraw, ImageFont

from checks import frame_time, preview_rows, scene_times
from media import select_rows, timestamp
from workspace import inside, signature


def _save(frame, target, spec):
    if "luma" in spec:
        plane = frame.reformat(format="yuv420p").planes[0]
        image = Image.frombuffer(
            "L", (frame.width, frame.height), plane, "raw", "L", plane.line_size, 1
        ).crop(spec["luma"])
    else:
        image = frame.to_image()
    if spec.get("roi"):
        x, y, r, b = spec["roi"]
        image = image.crop(
            (
                int(x * image.width),
                int(y * image.height),
                math.ceil(r * image.width),
                math.ceil(b * image.height),
            )
        )
    if "thumbnail" in spec:
        image.thumbnail(spec["thumbnail"], Image.Resampling.LANCZOS)
    options = {k: spec[k] for k in ("quality", "subsampling") if k in spec}
    _write(image, target, **options)


def _write(image, target, **options):
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".tmp")
    try:
        image.save(
            temp, format="PNG" if target.suffix.lower() == ".png" else "JPEG", **options
        )
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def _extract(video, jobs):
    with av.open(str(video)) as source:
        stream = source.streams.video[0]
        stream.codec_context.thread_type = "FRAME"
        start = float((stream.start_time or 0) * stream.time_base)
        current = None
        for t, target, spec in sorted(jobs):
            if not 0 <= t < math.inf or (
                stream.duration and t >= stream.duration * stream.time_base
            ):
                raise ValueError(f"请核实取帧时间 {t} 秒")
            at = start + t
            threshold = at - spec.get("tolerance", 0.001)
            # 相邻截图共用一次顺序解码，跨越长空档才重新定位到关键帧。
            if current is None or at - current.time > 8:
                source.seek(int(at / stream.time_base), stream=stream)
                frames = source.decode(stream)
                current = None
            if current is None or current.time < threshold:
                for current in frames:
                    if current.time >= threshold:
                        break
                if current is None:
                    raise ValueError(f"未找到 {t} 秒处的画面")
            _save(current, target, spec)


def _candidates(screen):
    return [
        {"id": key, "at": t, "t": t, "end": t}
        for key, times in scene_times(screen).items()
        for t in times
    ]


def _point(row):
    return {"id": row["id"], "at": frame_time(row)}


def frames(a, duration, times, keys, is_range=False, preview=None):
    points = [{"at": t} for t in times]
    if preview is not None and not any(k.startswith("L") for k in keys):
        raise ValueError("请用 --ids 指定预览底本中的 L 行")
    if keys or is_range:
        if a.pending():
            raise ValueError("请先运行 prepare")
        kinds = {key[:1] for key in keys}
        if is_range and len(kinds) != 1:
            raise ValueError("请选择同一组编号的起点和终点")
        rows = []
        if "M" in kinds:
            rows.extend(a.comparison())
        if "L" in kinds:
            rows.extend(
                preview_rows(a, preview) if preview is not None else a.reference() or []
            )
        if "C" in kinds:
            rows.extend(_candidates(a.get("screen")))
        selected = select_rows(rows, 0, math.inf, keys, is_range=is_range)
        points.extend(_point(r) for r in selected)
    if not points or any(not 0 <= p["at"] < duration for p in points):
        raise ValueError("请指定原片内的秒数或有效编号")
    jobs = {}
    for p in points:
        t = p["at"]
        p["file"] = a.cache / "frames" / f"{timestamp(t)}.jpg"
        jobs[p["file"]] = (t, p["file"], {"quality": 95, "subsampling": 0})
    _extract(a.video, jobs.values())
    return points[0]["file"] if not keys and len(times) == 1 else points


def _image_path(dest, key):
    path = PureWindowsPath(key)
    if (
        path.anchor
        or ".." in path.parts
        or ":" in key
        or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}
    ):
        raise ValueError(f"无效的缓存图片路径 {key}")
    return dest / key


def restore(video: Path, dest: Path, recipes: dict[str, dict]) -> int:
    jobs = []
    for key, spec in recipes.items():
        if not _image_path(dest, key).is_file():
            jobs.append((spec["t"], inside(dest, key), spec))
    if jobs:
        _extract(video, jobs)
    return len(jobs)


def recipe(t, roi=None, small=False):
    spec = {"t": t, "quality": 89 if small else 96}
    if roi:
        x, y, r, b = roi
        spec["roi"] = [
            max(0, x - 0.03),
            max(0, y - 0.035),
            min(1, r + 0.03),
            min(1, b + 0.035),
        ]
    if small:
        spec["thumbnail"] = [960, 200] if roi else [480, 270]
    else:
        spec["subsampling"] = 0
    return spec


def sheet(
    a, scene, start, end, keys, doubts, step, compact=False, is_range=False,
    preview=None,
):
    if a.pending():
        raise ValueError("请先运行 prepare")
    screen = a.get("screen")
    roi = None if scene else screen.get("profile", {}).get("roi")
    if not 0 <= start < end:
        raise ValueError("拼图起止时间有误")
    if preview is not None and (scene or doubts):
        raise ValueError("预览底本请按 L 行或时段查阅")
    if step is not None:
        if not scene or not 0 < step < math.inf:
            raise ValueError("等间隔取帧请选场景并指定正数间隔")
        end = min(end, a.state["duration"])
        rows = [
            {
                "id": f"F{i + 1:04}",
                "t": start + i * step,
                "end": start + (i + 1) * step,
                "at": start + i * step,
            }
            for i in range(math.ceil((end - start) / step))
        ]
    elif scene:
        rows = _candidates(screen)
    elif preview is not None:
        rows = preview_rows(a, preview)
    elif any(k.startswith("L") for k in keys):
        rows = a.reference() or []
    else:
        rows = a.comparison()
    selected = select_rows(rows, start, end, keys, doubts and not scene, is_range)
    points = [_point(r) for r in selected]
    jobs, labels = {}, []
    for point in points:
        t = point["at"]
        spec = recipe(t, roi, True)
        key = (
            "thumbs/"
            + signature([a.state["files"]["video"]["sha"], spec])[:24]
            + ".jpg"
        )
        jobs[key] = spec
        labels.append((f"{point['id']}  {t:.2f}s", key))
    restore(a.video, a.cache, jobs)
    pages = []
    columns, per = (1, 16) if roi else (3, 12)
    if compact:
        columns, per = (2, 32) if roi else (4, 24)
    font = ImageFont.load_default(size=16)
    for j in range(0, len(labels), per):
        group = labels[j : j + per]
        digest = signature([columns, group]) if compact else signature(group)
        path = a.cache / "sheets" / (digest[:24] + ".jpg")
        pages.append({"file": path, "items": points[j : j + per]})
        if path.is_file():
            continue
        tiles = []
        for label, key in group:
            with Image.open(a.cache / key) as image:
                tiles.append((label, image.convert("RGB")))
        w = max(im.width for _, im in tiles)
        h = max(im.height for _, im in tiles) + 25
        cols = min(columns, len(tiles))
        result = Image.new(
            "RGB", (w * cols, h * math.ceil(len(tiles) / cols)), "#151815"
        )
        draw = ImageDraw.Draw(result)
        for k, (label, image) in enumerate(tiles):
            x, y = k % cols * w, k // cols * h
            draw.text(
                (x + 5, y + 2),
                label,
                font=font,
                fill="#8cf1c4",
            )
            result.paste(image, (x, y + 23))
        _write(result, path, quality=94)
    return {"frames": len(labels), "sheets": [p["file"] for p in pages], "pages": pages}


def illustrate(a, lines, doc, *, verify=False):
    from manuscript import structures

    video = a.state["files"]["video"]["sha"]
    saved = a.get("images", {}) if video == a.state.get("image_source") else {}
    roi = a.get("screen", {}).get("profile", {}).get("roi")
    required = {}

    def ensure(group, field, times, band=None):
        if not group.get(field):
            group[field] = []
            for t in times:
                spec = recipe(t, band)
                path = "shots/" + signature([video, spec])[:24] + ".jpg"
                if not verify:
                    saved[path] = spec
                group[field].append(path)
        for path in group[field]:
            label = group.get("id") or group.get("name") or group.get("k")
            if path not in saved:
                raise ValueError(f"{label} 请恢复截图凭据 {path}")
            if verify and path not in required:
                try:
                    with Image.open(_image_path(a.cache, path)) as image:
                        image.verify()
                except (OSError, SyntaxError, ValueError) as exc:
                    raise ValueError(f"{label} 截图缺失或损坏 {path}") from exc
            required[path] = saved[path]

    for line in lines:
        if line["kind"] != "纯口播" or line.get("pictures"):
            ensure(
                line,
                "pictures",
                [frame_time(line)],
                roi if line["kind"] == "底部字幕" else None,
            )
    for _, h in structures(doc):
        if h.get("images") or ("t" in h and not h.get("coarse") and h["k"] != "image"):
            ensure(h, "images", h.get("shots") or [h["t"]])
    if verify:
        return len(required)
    if required and saved != a.get("images", {}):
        a.put("images", saved)
        a.state["image_source"] = video
        a.put("state", a.state)
    restore(a.video, a.cache, required)
