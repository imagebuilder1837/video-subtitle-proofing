"""查找本机工具，提取字幕、原声和带时间码的 Whisper 转写。"""

import ctypes as ct
import html
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

PATH_TOOLS = ("ffmpeg", "ffprobe")


def tools(root: Path) -> dict[str, Path | None]:
    config = root / "tools.local.json"
    custom = (
        json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
    )
    if not isinstance(custom, dict):
        raise TypeError("tools.local.json 应为 JSON 对象")
    found = {}
    for key in PATH_TOOLS:
        path = shutil.which(key)
        found[key] = Path(path) if path else None
    for key in ("whisper", "model", "ocr"):
        value = custom.get(key, "")
        if not isinstance(value, str):
            raise TypeError(f"tools.local.json 中的 {key} 应为路径字符串")
        found[key] = (
            (root / Path(os.path.expandvars(value)).expanduser()).resolve()
            if value.strip()
            else None
        )
    return found


def require(tools, key: str) -> Path:
    path = tools[key]
    if path is None or not path.is_file():
        source = "PATH" if key in PATH_TOOLS else "tools.local.json"
        raise FileNotFoundError(f"请检查 {source} 中的 {key} 路径")
    return path


def _run(program: Path, *args) -> str:
    result = subprocess.run(
        [program, "-v", "error", *args],
        check=False,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(
            f"{program.name} 运行失败 ({result.returncode}) {result.stderr.strip()}"
        )
    return result.stdout


def probe(video: Path, tools: dict) -> dict:
    ffprobe = require(tools, "ffprobe")
    return json.loads(
        _run(ffprobe, "-show_streams", "-show_format", "-of", "json", video)
    )


def select_rows(rows, start, end, keys, doubts=False, is_range=False):
    from checks import expand_ids

    if not 0 <= start < end:
        raise ValueError("查阅起止时间有误")
    if keys or is_range:
        ordered = list(dict.fromkeys(r["id"] for r in rows))
        keys = set(expand_ids(ordered, keys, is_range))
    return [
        r
        for r in rows
        if (not keys or r["id"] in keys)
        and (not doubts or r.get("flags"))
        and r["t"] < end
        and (r["end"] > start or r["t"] == start)
    ]


def timestamp(t):
    return f"{t:.3f}" if t == round(t, 3) else str(t)


def clip(
    video: Path, tools: dict, start: float, end: float, dest: Path, speed: float = 1
) -> None:
    if not 0 <= start < end < math.inf:
        raise ValueError("请指定有效的原声起止秒数")
    if not 0.5 <= speed <= 2:
        raise ValueError("听音速度应在 0.5 至 2 倍之间")
    if dest.exists() and video.samefile(dest):
        raise ValueError("请为原声片段选择独立的输出路径")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as directory:
        audio = Path(directory) / "clip.mp3"
        _run(
            require(tools, "ffmpeg"),
            "-abort_on",
            "empty_output",
            "-ss",
            f"{start:.6f}",
            "-t",
            f"{end - start:.6f}",
            "-i",
            video,
            "-map",
            "0:a:0",
            *(["-af", f"atempo={speed}"] if speed != 1 else []),
            "-c:a",
            "libmp3lame",
            "-b:a",
            "192k",
            audio,
        )
        audio.replace(dest)


def clips(a, tools, duration, start, end, *, segment, overlap, speed):
    if end is None:
        if segment is None:
            raise ValueError("请指定结束秒数或 --segment 分段秒数")
        end = duration
    if not 0 <= start < end <= duration + 0.1 or start >= duration:
        raise ValueError("核对起止时间")
    suffix = "" if speed == 1 else f"-{speed}x"

    def extract(t, stop):
        path = a.cache / "clips" / f"{timestamp(t)}-{timestamp(stop)}{suffix}.mp3"
        clip(a.video, tools, t, stop, path, speed)
        return path

    if segment is None:
        if overlap:
            raise ValueError("重叠听音请指定 --segment")
        return extract(start, end)
    if not 0 <= overlap < segment < math.inf or round(segment - overlap, 6) == 0:
        raise ValueError("分段秒数应为正，重叠秒数应非负且小于分段秒数")
    end = min(end, duration)
    result = []
    t = start
    while t < end:
        stop = min(end, round(t + segment, 6))
        path = extract(t, stop)
        result.append({"t": t, "end": stop, "speed": speed, "file": path})
        if stop == end:
            break
        t = round(start + len(result) * (segment - overlap), 6)
    return result


def _seconds(stamp: str) -> float:
    hours, minutes, seconds, ms = map(int, re.split("[:,]", stamp))
    return hours * 3600 + minutes * 60 + seconds + ms / 1000


def subtitles(path: Path, tools: dict, stream: int | None = None) -> list[dict]:
    track = "0:s:0" if stream is None else f"0:{stream}"
    ffmpeg = require(tools, "ffmpeg")
    srt = _run(ffmpeg, "-xerror", "-i", path, "-map", track, "-f", "srt", "pipe:1")
    rows = []
    for cue in re.split(r"(?m)^\d+\n(?=\d+:\d+:\d+,\d+ --> )", srt):
        if not cue:
            continue
        timing, _, text = cue.partition("\n")
        start, end = timing.split(" --> ")
        text = re.sub(
            r"</?(?:[bius]|font)(?:\s+[^>]*)?>|\{\\[^}]*\}",
            "",
            text,
            flags=re.IGNORECASE,
        )
        text = html.unescape(text).strip()
        if text:
            rows.append({"t": _seconds(start), "end": _seconds(end), "text": text})
    return rows


class _Setup(ct.Structure):
    _fields_ = [
        ("impl", ct.c_uint32),
        ("flags", ct.c_uint32),
        ("adapter", ct.c_wchar_p),
    ]


class _Params(ct.Structure):
    _fields_ = [
        ("strategy", ct.c_int),
        ("threads", ct.c_int),
        ("max_context", ct.c_int),
        ("offset_ms", ct.c_int),
        ("duration_ms", ct.c_int),
        ("flags", ct.c_uint32),
        ("language", ct.c_uint32),
        ("thresholds", ct.c_float * 2),
        ("limits", ct.c_int * 2),
        ("greedy", ct.c_int),
        ("beam_search", ct.c_int * 3),
        ("audio_context", ct.c_int),
        ("prompt", ct.c_void_p),
        ("prompt_length", ct.c_int),
        ("callbacks", ct.c_void_p * 4),
    ]


class _Segment(ct.Structure):
    _fields_ = [
        ("text", ct.c_char_p),
        ("start", ct.c_uint64),
        ("end", ct.c_uint64),
        ("first", ct.c_uint32),
        ("count", ct.c_uint32),
    ]


def _recognize(wav: Path, whisper: Path, model_path: Path, language: str) -> list[dict]:
    if os.name != "nt":
        raise RuntimeError("Whisper.dll 需要 Windows")
    ptr = ct.c_void_p
    out = ct.POINTER(ptr)
    dll = ct.WinDLL(str(whisper))
    dll.initMediaFoundation.argtypes = [out]
    dll.initMediaFoundation.restype = ct.HRESULT
    dll.loadModel.argtypes = [ct.c_wchar_p, ct.POINTER(_Setup), ptr, out]
    dll.loadModel.restype = ct.HRESULT
    dll.findLanguageKeyW.argtypes = [ct.c_wchar_p]
    dll.findLanguageKeyW.restype = ct.c_uint32
    key = dll.findLanguageKeyW(language)
    if key == 0xFFFFFFFF:
        raise ValueError(f"Whisper 无法识别语言代码 {language}")

    # 槽位依照 Whisper/API 的 IUnknown 接口顺序，HRESULT 由 ctypes 检查。
    def method(slot, name, *args, result=ct.HRESULT):
        return ct.WINFUNCTYPE(result, *args)(slot, name)

    media, reader, model, context, results = (ptr() for _ in range(5))
    try:
        dll.initMediaFoundation(ct.byref(media))
        method(4, "openAudioFile", ct.c_wchar_p, ct.c_bool, out)(
            media, str(wav), False, ct.byref(reader)
        )
        dll.loadModel(
            str(model_path), ct.byref(_Setup(1, 0, None)), None, ct.byref(model)
        )
        method(3, "createContext", out)(model, ct.byref(context))
        params = _Params()
        method(9, "fullDefaultParams", ct.c_int, ct.POINTER(_Params))(
            context, 0, ct.byref(params)
        )
        params.flags = 2  # NoContext
        params.language = key
        progress = (ptr * 2)()
        method(4, "runStreamed", ptr, ptr, ptr)(
            context, ct.byref(params), progress, reader
        )
        method(6, "getResults", ct.c_uint32, out)(
            context, 2, ct.byref(results)
        )  # Timestamps
        counts = (ct.c_uint32 * 2)()
        method(3, "getSize", ptr)(results, counts)
        segments = method(4, "getSegments", result=ct.POINTER(_Segment))(results)
        rows = []
        for i in range(counts[0]):
            s = segments[i]
            text = s.text.decode().strip()
            if text:
                rows.append(
                    {"t": s.start / 10_000_000, "end": s.end / 10_000_000, "text": text}
                )
        return rows
    finally:
        release = method(2, "Release", result=ct.c_uint32)
        for obj in (results, context, model, reader, media):
            if obj:
                release(obj)


def transcribe(
    video: Path, tools: dict, language: str = "zh", *, cache: Path | None = None
) -> list[dict]:
    whisper = require(tools, "whisper")
    model = require(tools, "model")
    with tempfile.TemporaryDirectory(dir=cache) as directory:
        wav = Path(directory) / "audio.wav"
        _run(
            require(tools, "ffmpeg"),
            "-abort_on",
            "empty_output",
            "-i",
            video,
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            wav,
        )
        return _recognize(wav, whisper, model, language)


def bound_transcript(result, duration):
    kept = []
    for row in result["rows"]:
        if not 0 <= row["t"] <= row["end"] < float("inf"):
            raise ValueError("转写时间异常")
        if row["t"] >= duration:
            result.setdefault("outside", []).append(row)
            continue
        if row["end"] > duration:
            row = dict(row, original_end=row["end"], end=duration)
        kept.append(row)
    result["rows"] = kept
