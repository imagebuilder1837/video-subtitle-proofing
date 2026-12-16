"""从原片提取高清画面，或按取帧记录补齐缓存。"""

import math
from pathlib import Path, PureWindowsPath

import av
from PIL import Image

from workspace import inside


def _save(frame, target, spec):
    if "luma" in spec:
        plane = frame.reformat(format="yuv420p").planes[0]
        image = Image.frombuffer(
            "L", (frame.width, frame.height), plane, "raw", "L", plane.line_size, 1
        ).crop(spec["luma"])
    else:
        image = frame.to_image()
    if "thumbnail" in spec:
        image.thumbnail(spec["thumbnail"], Image.Resampling.LANCZOS)
    target.parent.mkdir(parents=True, exist_ok=True)
    options = {k: spec[k] for k in ("quality", "subsampling") if k in spec}
    image.save(target, **options)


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
        target = inside(dest, key)
        if not target.is_file():
            jobs.append((spec["t"], target, spec))
    if jobs:
        _extract(video, jobs)
    return len(jobs)
