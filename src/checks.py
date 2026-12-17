"""将实际查阅的材料关联到确认行，分开统计字幕、场景和原声。"""

import re
from collections import Counter
from functools import cache

from alignment import norm
from workspace import inside, load, save, signature

LINE_FIELDS = ("kind", "source", "t", "end")


def expand_ids(ordered, keys, is_range=False):
    if (
        not isinstance(keys, list)
        or not keys
        or not all(isinstance(k, str) for k in keys)
        or set(keys) - set(ordered)
    ):
        raise ValueError(f"请核对查阅编号 {keys}")
    if not is_range:
        return list(dict.fromkeys(keys))
    if len(keys) != 2:
        raise ValueError("连续范围请给出首尾两个编号")
    first, last = map(ordered.index, keys)
    if first > last:
        raise ValueError(f"请按实际顺序给出范围首尾编号 {keys}")
    return ordered[first : last + 1]


def scene_times(screen):
    return {
        f"C{i:04}": r.get("times") or [r["t"]]
        for i, r in enumerate(screen.get("candidates", []), 1)
    }


def frame_time(row):
    return row.get("at", (row["t"] + row["end"]) / 2)


def _version(a, tag, rows):
    return signature([tag, a.state["files"]["video"]["sha"], rows])[:12]


def save_preview(a, tag, rows):
    fields = ("id", *LINE_FIELDS, "at")
    lines = [{k: r[k] for k in fields if k in r} for r in rows]
    version = _version(a, tag, lines)
    work = inside(a.path / "工作", tag)
    save(work / "底本" / f"{version}.json", lines)
    return version


def preview_rows(a, version, tag=None):
    tag = tag or a.get("session", {}).get("tag")
    if not tag or not re.fullmatch("[0-9a-f]{12}", str(version)):
        raise ValueError("请用 finish --preview 取得本轮底本版本，核看 L 行时填写 preview")
    work = inside(a.path / "工作", tag)
    path = inside(work, f"底本/{version}.json")
    if not path.is_file() or _version(a, tag, rows := load(path)) != version:
        raise ValueError(f"请核对本轮预览底本 {version} 和原片")
    return rows


def _anchors(rows):
    return {r["id"]: [r.get(k) for k in LINE_FIELDS] for r in rows}


def _line_links(before, rows):
    def unique(anchors):
        result = {}
        for key, values in anchors.items():
            identity = tuple(values)
            result[identity] = key if identity not in result else None
        return result

    after = _anchors(rows)
    if before == after:
        return {key: key for key in before}
    destinations = unique(after)
    return {
        key: destinations[identity]
        for identity, key in unique(before).items()
        if key and destinations.get(identity)
    }


def _retain_lines(check, links):
    if "lines" in check:
        keys = check["lines"]
        check["lines"] = [links[k] for k in keys if k in links]
        if keys != check["lines"]:
            check.setdefault("previous_lines", keys)


def _inherit(record, prior, rows, old):
    links = _line_links(_anchors(old.values()), rows)
    legacy = "check_version" not in prior
    record.pop("legacy_exclusions", None)
    if (legacy and prior.get("mode") == "全量") or "legacy_exclusions" in prior:
        excluded = set(prior.get("legacy_exclusions", []))
        eligible = {v: old[k] for k, v in links.items() if k not in excluded}
        record["legacy_exclusions"] = [
            r["id"]
            for r in rows
            if r["id"] not in eligible
            or norm(r["text"]) != norm(eligible[r["id"]]["text"])
        ]
    checks = []
    for original in prior.get("checks", []):
        c = original.copy()
        if legacy:
            c["legacy"] = True
        if c.get("round") and c["round"] == prior.get("round") and prior.get("owner"):
            c.setdefault("owner", prior["owner"])
        _retain_lines(c, links)
        checks.append(c)
    return checks


def _link_machine(checks, rows, machine):
    viewed = {key for c in checks for key in c.get("machine", [])}
    if not viewed:
        return
    uses = Counter(k for row in rows for k in row["machine"])
    positions = {key: i for i, key in enumerate(machine)}
    links = {}
    for r in rows:
        keys = r["machine"]
        if not keys or r["kind"] != "底部字幕" or not viewed.issuperset(keys):
            continue
        if any(
            uses[key] != 1
            or positions[key] != positions[keys[0]] + i
            or machine[key].get("supplement")
            or machine[key].get("channel") == "原声"
            for i, key in enumerate(keys)
        ):
            continue
        if (
            r["t"] == machine[keys[0]]["t"]
            and r["end"] == machine[keys[-1]]["end"]
            and r["source"] == "".join(machine[k]["text"] for k in keys)
        ):
            links.update(dict.fromkeys(keys, r["id"]))
    for c in checks:
        if "machine" in c:
            c["lines"] = list(
                dict.fromkeys(links[k] for k in c["machine"] if k in links)
            )


def _frame_bounds(times, duration):
    if (
        not isinstance(times, list)
        or not times
        or not all(type(t) in (int, float) and 0 <= t < duration for t in times)
    ):
        raise ValueError("请填写原片内实际查看的帧时间 frames")
    return min(times), max(times)


def validate_check(c, duration):
    if not all(isinstance(c.get(k), str) and c[k].strip() for k in ("kind", "result")):
        raise ValueError("检查记录需要填写 kind 和 result")
    media = c.get("media")
    if (
        not isinstance(media, list)
        or not media
        or any(m not in ("画面", "原声") for m in media)
    ):
        raise ValueError("请在 media 指明实际检查的画面或原声")
    for key in ("frames", "line_frames"):
        if key in c:
            _frame_bounds(c[key], duration)
    t, end = c.get("t"), c.get("end", c.get("t"))
    if type(t) not in (int, float) or type(end) not in (int, float):
        raise ValueError("请填写实际核查的字幕编号、场景组或时间")
    if not 0 <= t <= end <= duration + 0.1:
        raise ValueError(f"请核对检查时间 {t}–{end}")
    if "原声" in media and end <= t:
        raise ValueError("听音请提供实际起止时间")


def _pending_checks(a, current, job, rows=None):
    @cache
    def snapshot(tag, version):
        saved = preview_rows(a, version, tag)
        links = _line_links(_anchors(saved), rows) if rows is not None else {}
        return {r["id"]: r for r in saved}, links

    machine = {r["id"]: r for r in a.comparison()}
    candidates = scene_times(a.get("screen"))
    for c in current:
        for field in ("legacy", "previous_lines", "machine", "line_frames", "basis"):
            c.pop(field, None)
        c.update(round=job["tag"], owner=job["owner"])
        if "media" not in c:
            c["media"] = [
                key
                for key, word in (("画面", "看图"), ("原声", "听音"))
                if word in str(c.get("kind", ""))
            ]
        media = c["media"] if isinstance(c["media"], list) else []
        if "原声" in media and not {"t", "end"} <= c.keys():
            raise ValueError("听音请提供实际起止时间")
        target = c.keys() & {"lines", "scenes", "frames"}
        if len(target) > 1 or (target and "画面" not in media):
            raise ValueError("请分别登记实际查看的字幕、场景或画面时间点")
        span = c.pop("range", False)
        if not isinstance(span, bool) or (span and not target & {"lines", "scenes"}):
            raise ValueError("range 仅用于连续编号")
        if "lines" in c:
            keys = c.pop("lines")
            if not isinstance(keys, list) or not keys:
                raise ValueError("请给出实际查看的字幕编号 lines")
            source = machine
            if not str(keys[0]).startswith("M"):
                source, _ = snapshot(job["tag"], str(c.get("preview")))
            keys = expand_ids(list(source), keys, span)
            if source is machine:
                c["machine"] = keys
                c["basis"] = job["basis"]
            else:
                c["lines"] = keys
            c["line_frames"] = [frame_time(source[k]) for k in keys]
            c.setdefault("t", min(source[k]["t"] for k in keys))
            c.setdefault("end", max(source[k]["end"] for k in keys))
        if "scenes" in c:
            keys = expand_ids(list(candidates), c["scenes"], span)
            c["basis"] = job["basis"]
            c["scenes"] = {k: candidates[k] for k in keys}
            c["frames"] = [t for group in c["scenes"].values() for t in group]
        if not target and "t" in c and c["t"] == c.get("end", c["t"]):
            c["frames"] = [c["t"]]
        if "frames" in c:
            t, end = _frame_bounds(c["frames"], a.state["duration"])
            c.setdefault("t", t)
            c.setdefault("end", end)
    transfer = job.get("handoff", {})
    checks = [c.copy() for c in transfer.get("checks", [])] + current
    if rows is None:
        return checks
    for c in checks:
        if "lines" not in c or "machine" in c:
            continue
        if "preview" in c:
            _, links = snapshot(c["round"], c["preview"])
        else:
            links = _line_links(transfer["lines"], rows)
        _retain_lines(c, links)
    _link_machine(checks, rows, machine)
    return checks


def handoff_checks(a, current, job):
    checks = _pending_checks(a, current, job)
    for c in checks:
        validate_check(c, a.state["duration"])
    return {
        **job.get("handoff", {}),
        "owner": job["owner"],
        "round": job["tag"],
        "checks": checks,
    }


def prepare_checks(a, record, prior, rows, job):
    old = {r["id"]: r for r in a.reference() or []}
    checks = _inherit(record, prior, rows, old)
    record["check_version"] = 3
    record["checks"] = checks + _pending_checks(a, record["checks"], job, rows)


def intervals(checks, kind):
    spans = []
    for c in sorted(checks, key=lambda c: c["t"]):
        if kind not in c["media"] or kind == "画面" and ("lines" in c or "frames" in c):
            continue
        start, end = c["t"], c.get("end", c["t"])
        if kind == "原声" and spans and spans[-1][1] >= start:
            spans[-1][1] = max(end, spans[-1][1])
        else:
            spans.append([start, end])
    return spans


def coverage(record, rows, duration=None, audio=True, *, preview=False, screen=None):
    checks = record["checks"]
    old = "check_version" not in record
    legacy = intervals([c for c in checks if old or c.get("legacy")], "画面")
    recent = [c for c in checks if not old and not c.get("legacy")]
    frames = {t for c in recent for t in c.get("frames", [])}
    groups = set()
    candidates = scene_times(screen or {})
    for c in recent:
        if not (scenes := c.get("scenes")):
            continue
        if isinstance(scenes, dict):
            groups.update(map(tuple, scenes.values()))
        elif len(scenes) == 1:
            groups.add(tuple(c["frames"]))
        elif set(scenes) <= candidates.keys() and c["frames"] == [
            t for k in scenes for t in candidates[k]
        ]:
            groups.update(tuple(candidates[k]) for k in scenes)
    viewed = {k for c in checks if "画面" in c["media"] for k in c.get("lines", [])}
    required = [r for r in rows if r["kind"] not in ("纯口播", "原声补录")]
    full = record.get("mode") == "全量"
    excluded = set(record.get("legacy_exclusions", []))
    inherited = 0
    missing = []
    for r in required:
        if r["id"] in viewed:
            continue
        if (
            (old and full or "legacy_exclusions" in record)
            and r["id"] not in excluded
            and any(t < r["end"] and end > r["t"] and end > t for t, end in legacy)
        ):
            inherited += 1
        else:
            missing.append(r["id"])
    heard = intervals(checks, "原声")
    unheard = []
    if duration is not None and audio:
        cursor = 0
        for t, end in heard:
            if t > cursor:
                unheard.append([cursor, t])
            cursor = end
        if cursor < duration - 0.001:
            unheard.append([cursor, duration])
    if duration is not None and full and not preview:
        if missing:
            raise ValueError(f"全量检查还需查看 {len(missing)} 行，起于 {missing[0]}")
        if unheard:
            raise ValueError(f"全量检查需连续覆盖原声，缺少 {unheard[0]}")
    return {
        "viewed": len(required) - len(missing) - inherited,
        "subtitles": len(required),
        "inherited": inherited,
        "missing": missing,
        "heard": heard,
        "unheard": unheard,
        "scenes": [k for k, times in candidates.items() if tuple(times) in groups],
        "scene_count": len(groups),
        "frames": sorted(frames),
        "screen": intervals(recent, "画面"),
        "legacy": legacy,
    }
