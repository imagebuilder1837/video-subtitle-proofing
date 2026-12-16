"""以连续文字作锚点，跨越字幕和段落边界。"""

from bisect import bisect_right
from itertools import accumulate, pairwise

from rapidfuzz.distance import Levenshtein


def norm(text):
    return "".join(ch.lower() for ch in text if ch.isalnum() or ch in "%％")


def plain(text):
    from manuscript import parse

    return "".join(parse(text)["paras"])


def partition(parts, other, starts=()):
    """把两路稿分到相应字幕行。段首插入的文字跟随新段。"""
    source = "".join(parts)
    if not source:
        return [other] + [""] * (len(parts) - 1) if parts else []
    offsets = [0] * (len(source) + 1)
    for tag, a, b, c, d in Levenshtein.opcodes(source, other):
        for k in range(a + 1, b + 1):
            offsets[k] = c + round((k - a) * (d - c) / (b - a))
        if b:
            offsets[b] = c if tag == "insert" and c in starts and b < len(source) else d
    stops = [0] + [offsets[i] for i in accumulate(map(len, parts))]
    return [other[s:e] for s, e in pairwise(stops)]


def compare(screen, audio, draft=""):
    """文字相同时对齐，画面缺漏处保留原声的时间范围。"""
    screen = [x for x in screen if norm(x["text"])]
    audio = [x for x in audio if norm(x["text"])]
    if not screen and not audio:
        return []
    source = screen or audio
    if screen and audio:
        # 字幕空档中的独立语句必须保留原声时刻，否则会吸附到相邻字幕。
        cursor = 0
        extra = []
        for row in audio:
            while cursor < len(screen) and screen[cursor]["end"] <= row["t"]:
                cursor += 1
            if cursor == len(screen) or screen[cursor]["t"] >= row["end"]:
                extra.append(dict(row, supplement=True))
        if extra:
            source = sorted(screen + extra, key=lambda x: x["t"])
    chunks = [norm(x["text"]) for x in source]
    speech = [norm(x["text"]) for x in audio]
    matched = partition(chunks, "".join(speech)) if screen and audio else speech
    prior = partition(chunks, norm(plain(draft))) if draft else []
    ends = list(accumulate(map(len, speech)))
    offset, result = 0, []
    for i, row in enumerate(source):
        flags = []
        item = dict(row, id=f"M{i + 1:04}", flags=flags)
        if row.get("supplement"):
            flags.append("原声待补")
        if screen and audio:
            excerpt = matched[i]
            item["voice"] = excerpt
            if excerpt:
                left = audio[bisect_right(ends, offset)]
                offset += len(excerpt)
                right = audio[bisect_right(ends, offset - 1)]
                item["voice_range"] = [left["t"], right["end"]]
                if right["end"] < row["t"] - 1 or left["t"] > row["end"] + 1:
                    flags.append("时序偏差")
            if chunks[i] != excerpt:
                flags.append("声画待辨")
        else:
            item["channel"] = "画面" if screen else "原声"
        if row.get("coarse"):
            flags.append("仅全文时间")
        if row.get("confidence") is not None and row["confidence"] < 0.8:
            flags.append("低置信度")
        if prior:
            item["draft"] = prior[i]
            if prior[i] != chunks[i]:
                flags.append("草稿有别")
        if (
            result
            and screen
            and not row.get("supplement")
            and not result[-1].get("supplement")
        ):
            last = result[-1]
            score = Levenshtein.normalized_similarity(chunks[i - 1], chunks[i])
            if 0 <= row["t"] - last["end"] <= 0.25 and score >= 0.7:
                group = last.setdefault("near", last["id"])
                item["near"] = group
                if "近似重复" not in last["flags"]:
                    last["flags"].append("近似重复")
                flags.append("近似重复")
        result.append(item)
    return result


def changes(old, new):
    return [
        {"line": c + 1, "old_line": a + 1, "from": old[a:b], "to": new[c:d]}
        for tag, a, b, c, d in Levenshtein.opcodes(old, new)
        if tag != "equal"
    ]
