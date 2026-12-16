"""从原片提取高清画面，或按取帧记录补齐缓存。"""

import math
from pathlib import Path, PureWindowsPath

import av
from PIL import Image, ImageDraw, ImageFont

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
    target.parent.mkdir(parents=True, exist_ok=True)
    options = {k: spec[k] for k in ("quality", "subsampling") if k in spec}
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


def frame(video: Path, t: float, dest: Path) -> None:
    _extract(video, [(t, dest, {"quality": 95, "subsampling": 0})])


def restore(video: Path, dest: Path, recipes: dict[str, dict]) -> int:
    jobs = []
    for key, spec in recipes.items():
        path = PureWindowsPath(key)
        if (
            path.anchor
            or ".." in path.parts
            or ":" in key
            or path.suffix.lower() not in {".jpg", ".jpeg", ".png"}
        ):
            raise ValueError(f"无效的缓存图片路径 {key}")
        if not (dest / key).is_file():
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


def sheet(a, scene, start, end, keys, doubts, step):
    if a.pending():
        raise ValueError("请先运行 prepare")
    screen = a.get("screen")
    roi = None if scene else screen.get("profile", {}).get("roi")
    if not 0 <= start < end:
        raise ValueError("拼图起止时间有误")
    keys = set(keys)
    rows = []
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
        for i, r in enumerate(screen.get("candidates", []), 1):
            for t in r.get("times") or [r["t"]]:
                rows.append({"id": f"C{i:04}", "at": t, "t": t, "end": t})
    elif any(k.startswith("L") for k in keys):
        rows = a.reference() or []
    else:
        rows = a.comparison()
    if keys - {r["id"] for r in rows}:
        raise ValueError("请核对所选编号和拼图种类")
    jobs, labels = {}, []
    for r in rows:
        if r["t"] >= end or r["end"] < start or r["end"] == start > r["t"]:
            continue
        if keys and r["id"] not in keys or doubts and not scene and not r.get("flags"):
            continue
        t = r.get("at", (r["t"] + r["end"]) / 2)
        spec = recipe(t, roi, True)
        key = (
            "thumbs/"
            + signature([a.state["files"]["video"]["sha"], spec])[:24]
            + ".jpg"
        )
        jobs[key] = spec
        labels.append((f"{r['id']}  {t:.2f}s", key))
    restore(a.video, a.cache, jobs)
    paths = []
    per = 16 if roi else 12
    for j in range(0, len(labels), per):
        group = labels[j : j + per]
        path = a.cache / "sheets" / (signature(group)[:24] + ".jpg")
        paths.append(path)
        if path.is_file():
            continue
        tiles = []
        for label, key in group:
            with Image.open(a.cache / key) as image:
                tiles.append((label, image.convert("RGB")))
        w = max(im.width for _, im in tiles)
        h = max(im.height for _, im in tiles) + 25
        cols = 1 if roi else min(3, len(tiles))
        result = Image.new(
            "RGB", (w * cols, h * math.ceil(len(tiles) / cols)), "#151815"
        )
        draw = ImageDraw.Draw(result)
        for k, (label, image) in enumerate(tiles):
            x, y = k % cols * w, k // cols * h
            draw.text(
                (x + 5, y + 2),
                label,
                font=ImageFont.load_default(size=16),
                fill="#8cf1c4",
            )
            result.paste(image, (x, y + 23))
        path.parent.mkdir(parents=True, exist_ok=True)
        result.save(path, quality=94)
    return {"frames": len(labels), "sheets": paths}


def illustrate(a, lines, doc):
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
                saved[path] = spec
                group[field].append(path)
        for path in group[field]:
            if path not in saved:
                raise ValueError(f"请恢复截图凭据 {path}")
            required[path] = saved[path]

    for line in lines:
        if line["kind"] != "纯口播":
            ensure(
                line,
                "pictures",
                [line.get("at", (line["t"] + line["end"]) / 2)],
                roi if line["kind"] == "底部字幕" else None,
            )
    for _, h in structures(doc):
        if "t" in h and not h.get("coarse") and h["k"] != "image":
            ensure(h, "images", h.get("shots") or [h["t"]])
    if required and saved != a.get("images", {}):
        a.put("images", saved)
        a.state["image_source"] = video
        a.put("state", a.state)
    restore(a.video, a.cache, required)
