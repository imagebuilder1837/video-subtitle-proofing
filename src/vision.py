"""用本机 PaddleOCR 读取硬字幕，按时间轴、画面文字和表格线筛选候选画面。"""

import contextlib
import importlib.util
import math
import re
import sys
from pathlib import Path

import av
import cv2
import numpy as np


@contextlib.contextmanager
def _engine(executable):
    spec = importlib.util.spec_from_file_location(
        "PPOCR_api", executable.with_name("PPOCR_api.py")
    )
    api = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(api)
    pipe = api.PPOCR_pipe(
        str(executable), argument={"det": True, "cls": False, "cpu_threads": 2}
    )
    try:
        yield pipe
    finally:
        # 插件退出时会打印提示，将标准输出留给命令行结果。
        with contextlib.redirect_stdout(sys.stderr):
            pipe.exit()


def _read(pipe, image):
    png = cv2.imencode(".png", image, [cv2.IMWRITE_PNG_COMPRESSION, 1])[1]
    result = pipe.runBytes(png.tobytes())
    if result["code"] == 101:
        return []
    if result["code"] != 100:
        raise RuntimeError(f"OCR 失败 ({result['code']}) {result['data']}")
    return [r for r in result["data"] if r["text"].strip()]


def _thumbnail(frame):
    scale = min(1, 800 / max(frame.width, frame.height))
    return frame.reformat(
        width=max(1, round(frame.width * scale)),
        height=max(1, round(frame.height * scale)),
        format="bgr24",
    ).to_ndarray()


def _crop(image, roi):
    h, w = image.shape[:2]
    x, y, r, b = roi
    return image[int(y * h) : math.ceil(b * h), int(x * w) : math.ceil(r * w)]


def _contrast(gray):
    return cv2.absdiff(gray, cv2.GaussianBlur(gray, (9, 9), 0))


def _sample(video, pipe, roi):
    bands = []
    sampled = 0
    with av.open(str(video)) as source:
        stream = source.streams.video[0]
        duration = (
            float(stream.duration * stream.time_base)
            if stream.duration
            else (source.duration or 0) / av.time_base
        )
        count = min(10, max(1, math.ceil(duration * 2)))
        for i in range(count):
            target = (stream.start_time or 0) + int(
                duration * (i + 0.5) / count / stream.time_base
            )
            source.seek(target, stream=stream)
            frame = next(
                (f for f in source.decode(stream) if f.pts is None or f.pts >= target),
                None,
            )
            if frame is None:
                continue
            sampled += 1
            image = _thumbnail(frame)
            h, w = image.shape[:2]
            for line in _read(pipe, image):
                xs, ys = zip(*line["box"])
                x, y, r, b = (
                    max(0, min(xs)),
                    max(0, min(ys)),
                    min(w, max(xs)),
                    min(h, max(ys)),
                )
                cx, cy = (x + r) / (2 * w), (y + b) / (2 * h)
                if line["score"] < 0.65 or b <= y or r <= x:
                    continue
                if roi:
                    if not (roi[0] <= cx <= roi[2] and roi[1] <= cy <= roi[3]):
                        continue
                elif abs(cx - 0.5) > 0.21:
                    continue
                crop = image[y:b, x:r]
                pixels = crop[_contrast(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)) > 35]
                background = np.median(crop[[0, -1]], axis=(0, 1))
                pixels = pixels[np.abs(pixels - background).max(axis=1) > 60]
                bands.append((i, cy, (b - y) / h, line["text"], pixels))

    def rank(group):
        return (len({r[0] for r in group}), len({r[3] for r in group}), group[0][1])

    groups = [
        [r for r in bands if abs(r[1] - cy) < max(0.018, height * 0.6)]
        for _, cy, height, _, _ in bands
    ]
    if not roi:
        groups = [g for g in groups if rank(g)[1] > 1 or g[0][1] >= 0.72]
    group = max(groups, key=rank, default=[])
    if not group:
        return sampled, 0, None, None
    y = float(np.median([r[1] for r in group]))
    pad = float(np.median([r[2] for r in group])) * 0.92
    band = [0, max(0, round(y - pad, 4)), 1, min(1, round(y + pad, 4))]
    pixels = np.concatenate([r[4] for r in group]).astype(int)
    color = None
    if len(pixels):
        bins = (pixels // 32) @ [64, 8, 1]
        dominant = np.bincount(bins).argmax()
        bgr = np.median(pixels[bins == dominant], axis=0)
        color = "#" + "".join(f"{int(c):02X}" for c in bgr[::-1])
    return sampled, rank(group)[0], band, color


def _profile(video, pipe, options):
    roi = options.get("roi")
    if roi == "auto":
        roi = None
    if roi is not None and (
        len(roi) != 4 or not (0 <= roi[0] < roi[2] <= 1 and 0 <= roi[1] < roi[3] <= 1)
    ):
        raise ValueError("roi 应为 0 至 1 之间的 [左, 上, 右, 下]")
    color = options.get("color", "auto")
    if color != "auto" and not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
        raise ValueError("color 应为 auto 或 #RRGGBB")
    samples = matches = 0
    band = detected = None
    if options.get("subtitles", True) and (roi is None or color == "auto"):
        samples, matches, band, detected = _sample(video, pipe, roi)
    return {
        "roi": roi or band,
        "color": color if color != "auto" else detected or "auto",
        "roi_source": "manual" if roi else "auto" if band else "unknown",
        "color_source": "manual"
        if color != "auto"
        else "auto"
        if detected
        else "contrast",
        "samples": samples,
        "matches": matches,
        "tolerance": int(options.get("tolerance", 60)),
        "sample_fps": float(options.get("sample_fps", 4)),
        "min_chars": int(options.get("min_chars", 16)),
        "grid": options.get("grid", True),
        "gap_seconds": float(options.get("gap_seconds", 0.48)),
        "merge_seconds": float(options.get("merge_seconds", 1.25)),
    }


def _ink(crop, profile):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    mask = cv2.threshold(_contrast(gray), 30, 255, cv2.THRESH_BINARY)[1]
    if profile["color"] != "auto":
        bgr = np.array(list(bytes.fromhex(profile["color"][1:]))[::-1])
        tolerance = profile["tolerance"]
        mask &= cv2.inRange(crop, bgr - tolerance, bgr + tolerance)
    return mask


def _change(previous, current):
    total = cv2.countNonZero(previous) + cv2.countNonZero(current)
    delta = previous ^ current
    count = cv2.countNonZero(delta)
    if count > 0.24 * total:
        return "cut"
    if count > 0.12 * total:
        return "local"
    if count < 12:
        return None
    # 单字变化在整行中占比很小，按半个字幕带高度检查相邻字块。
    size = max(8, current.shape[0] // 2)
    bins = max(1, current.shape[1] // size)
    diff = cv2.resize(delta, (bins, 1), interpolation=cv2.INTER_AREA)
    ink = cv2.resize(previous | current, (bins, 1), interpolation=cv2.INTER_AREA)
    if np.any((diff >= 5) & (diff > 0.22 * ink)):
        return "local"


def _subtitle(pipe, rows, profile, start, end, frame, at):
    crop = _crop(frame.to_ndarray(format="bgr24"), profile["roi"])
    ink = _ink(crop, profile)

    def recognize(image):
        lines = []
        for item in _read(pipe, image):
            xs, ys = zip(*item["box"])
            region = ink[max(0, min(ys)) : max(ys), max(0, min(xs)) : max(xs)]
            if region.size and cv2.countNonZero(region) >= 0.01 * region.size:
                lines.append(item)
        text = "\n".join(item["text"].strip() for item in lines)
        score = min((item["score"] for item in lines), default=0)
        return round(score, 4), text

    confidence, text = recognize(crop)
    if not text:
        return
    if confidence < 0.85:
        score, alt = recognize(255 - crop)
        if score > confidence and len(alt) >= len(text.replace("\n", "")):
            confidence, text = score, alt
    sample = {"t": start, "end": end, "at": at, "text": text, "confidence": confidence}
    if rows and rows[-1]["text"] == text and rows[-1]["end"] == start:
        last = rows[-1]
        last.setdefault("samples", [last.copy()]).append(sample)
        last["end"] = end
        if confidence > last["confidence"]:
            last.update(at=at, confidence=confidence)
    else:
        rows.append(sample)


def _grid(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gradient = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    edges = cv2.threshold(gradient, 50, 255, cv2.THRESH_BINARY)[1]

    def lines(a):
        kernel = np.ones((1, max(3, a.shape[1] // 5)), np.uint8)
        runs = cv2.morphologyEx(a, cv2.MORPH_OPEN, kernel).any(axis=1)
        return np.count_nonzero(np.diff(np.flatnonzero(runs)) > 3) + int(runs.any())

    return lines(edges) >= 5 and lines(edges.T) >= 3


def _feature(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.resize(
        cv2.merge([gray, _contrast(gray)]), (96, 54), interpolation=cv2.INTER_AREA
    )


def _cut(previous, current):
    brightness, edges = cv2.split(cv2.absdiff(current, previous))
    return brightness.mean() > 12 or ((brightness > 12) & (edges > 12)).mean() > 0.015


def _screen(pipe, profile, start, end, at, image):
    lines = [item["text"] for item in _read(pipe, image) if item["score"] >= 0.65]
    text = "\n".join(lines)
    reasons = []
    if sum(c.isalnum() for c in text) >= profile["min_chars"]:
        reasons.append("画面文字")
    if profile["grid"] and _grid(image):
        reasons.append("疑似表格线")
    return {"t": start, "end": end, "at": at, "text": text, "reasons": reasons}


def _candidates(scenes, cues, profile):
    gaps = []
    cursor = 0
    for cue in sorted(cues, key=lambda r: r["t"]):
        if cue["t"] > cursor and cue["t"] - cursor >= profile["gap_seconds"]:
            gaps.append((cursor, cue["t"]))
        cursor = max(cursor, cue["end"])
    if profile["duration"] - cursor >= profile["gap_seconds"]:
        gaps.append((cursor, profile["duration"]))

    groups = []
    j = 0
    for scene in scenes:
        reasons = scene["reasons"].copy()
        at = scene["at"]
        while j < len(gaps) and gaps[j][1] <= scene["t"]:
            j += 1
        times = []
        for k in range(j, len(gaps)):
            left, right = gaps[k]
            if left >= scene["end"]:
                break
            left, right = max(scene["t"], left), min(scene["end"], right)
            times.append(at if left <= at < right else round((left + right) / 2, 4))
        if times:
            reasons.append("字幕空档")
        elif reasons:
            times.append(at)
        else:
            continue
        if not groups or times[0] - groups[-1]["times"][-1] > profile["merge_seconds"]:
            groups.append(
                {
                    "t": scene["t"],
                    "end": scene["end"],
                    "times": [],
                    "reasons": [],
                    "texts": [],
                }
            )
        group = groups[-1]
        group["end"] = scene["end"]
        group["times"].extend(times)
        group["reasons"].extend(reasons)
        if scene["text"]:
            group["texts"].append(scene["text"])
    for group in groups:
        group["reason"] = "、".join(dict.fromkeys(group.pop("reasons")))
        group["text"] = "\n".join(dict.fromkeys(group.pop("texts")))
    return groups


def scan(video: Path, options: dict, ocr: Path) -> dict:
    rows, scenes = [], []
    with _engine(ocr) as pipe, av.open(str(video)) as source:
        if not source.streams.video:
            raise ValueError("文件中缺少视频轨道")
        profile = _profile(video, pipe, options)
        fps = profile["sample_fps"]
        if not 0 < fps < math.inf or not 0 <= profile["tolerance"] <= 255:
            raise ValueError("sample_fps 应为正数，tolerance 应为 0 至 255 的整数")
        if profile["min_chars"] < 0 or any(
            not 0 <= profile[k] < math.inf for k in ("gap_seconds", "merge_seconds")
        ):
            raise ValueError("min_chars、gap_seconds 和 merge_seconds 应为非负数")
        stream = source.streams.video[0]
        origin = float((stream.start_time or 0) * stream.time_base)
        rate = float(stream.average_rate or fps)
        roi = profile["roi"]
        read_subs = options.get("subtitles", True) and roi
        next_time = 0
        pending = None
        ink = feature = chosen = shot = None
        start = chosen_at = since = at = 0
        for index, frame in enumerate(source.decode(stream)):
            t = round(
                frame.time - origin if frame.time is not None else index / rate, 4
            )
            end = round(
                t
                + (
                    float(frame.duration * frame.time_base)
                    if frame.duration
                    else 1 / rate
                ),
                4,
            )
            if t + 0.0001 < next_time:
                continue
            next_time = (math.floor((t + 0.0001) * fps) + 1) / fps
            image = _thumbnail(frame)
            if read_subs:
                current = _ink(_crop(image, roi), profile)
                change = (
                    "cut" if ink is None or t - start >= 6 else _change(ink, current)
                )
                # 小幅变化延续到第二次采样才切行，过滤压缩噪声。
                if change != "local":
                    pending = None
                if change == "local" and pending is None:
                    pending = (t, current, frame)
                elif change:
                    boundary = pending or (t, current, frame)
                    if ink is not None and ink.any():
                        _subtitle(
                            pipe, rows, profile, start, boundary[0], chosen, chosen_at
                        )
                    start, ink, chosen = boundary
                    chosen_at = start
                    pending = None
                elif chosen_at == start and pending is None:
                    chosen, chosen_at = frame, t

            if roi:
                _crop(image, roi)[:] = 0
            tiny = _feature(image)
            if feature is None or _cut(feature, tiny) or t - since >= 6:
                if feature is not None:
                    scenes.append(_screen(pipe, profile, since, t, at, shot))
                feature, since, shot, at = tiny, t, image, t
            elif at == since:
                shot, at = image, t

        if feature is None:
            raise ValueError("视频缺少可解码的画面")
        if ink is not None and ink.any():
            _subtitle(pipe, rows, profile, start, end, chosen, chosen_at)
        scenes.append(_screen(pipe, profile, since, end, at, shot))
        profile["duration"] = end
    candidates = _candidates(scenes, options.get("cues", rows), profile)
    return {"rows": rows, "candidates": candidates, "profile": profile}
