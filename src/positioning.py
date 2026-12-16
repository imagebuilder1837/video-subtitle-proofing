"""从当前成稿建立可重建的逐句定位。"""

import re
from bisect import bisect_right
from collections import defaultdict, deque
from itertools import accumulate

from rapidfuzz.distance import Levenshtein

from alignment import IMAGE, TITLE, changes, norm, partition, plain
from workspace import signature

INDEX_VERSION = 1


def index(rows, text, previous=()):
    if not rows:
        return []
    chunks = [norm(row["text"]) for row in rows]
    parts = [norm(x) for x in plain(text).splitlines()]
    starts = set(accumulate(map(len, parts), initial=0))
    current = "".join(parts)
    # 保留未改的首尾。重复词和短句在全文重新分配时容易跨行移动。
    left, right = 0, len(rows)
    a, b = 0, len(current)
    if len(previous) == len(rows) and any(r["text"] for r in previous):
        while (
            left < right
            and previous[left]["text"]
            and current.startswith(previous[left]["text"], a)
        ):
            a += len(previous[left]["text"])
            left += 1
        while (
            right > left
            and previous[right - 1]["text"]
            and current.endswith(previous[right - 1]["text"], a, b)
        ):
            b -= len(previous[right - 1]["text"])
            right -= 1
        if left == right and a < b:
            if right < len(rows) and (a in starts or left == 0):
                b += len(previous[right]["text"])
                right += 1
            else:
                left -= 1
                a -= len(previous[left]["text"])
    wording = partition(chunks[left:right], current[a:b], {n - a for n in starts})
    changed = [
        {
            "t": row["t"],
            "end": row["end"],
            "text": part,
            "confidence": round(Levenshtein.normalized_similarity(base, part), 3),
        }
        for row, base, part in zip(rows[left:right], chunks[left:right], wording)
    ]
    return [*previous[:left], *changed, *previous[right:]]


def locate(rows, query):
    query = norm(plain(query))
    if not query or not rows:
        return []
    text = "".join(r["text"] for r in rows)
    offsets = list(accumulate(len(r["text"]) for r in rows))
    results = []
    for hit in re.finditer(re.escape(query), text):
        a, b = bisect_right(offsets, hit.start()), bisect_right(offsets, hit.end() - 1)
        results.append(
            {
                "t": rows[a]["t"],
                "end": rows[b]["end"],
                "text": text[max(0, hit.start() - 12) : hit.end() + 12],
                "confidence": min(r["confidence"] for r in rows[a : b + 1]),
            }
        )
    return results


def split(a, text, notes):
    titles = []
    headings = defaultdict(deque)
    images = IMAGE.findall(text)

    def anchor(row):
        return {
            "t": row["t"],
            "end": row.get("end", row["t"]),
            "text": norm(plain(row["text"])),
            "confidence": 1.0,
        }

    for item in a.get("screen", {}).get("candidates", []):
        if item["reason"] in ("h1", "h2", "h3", "h4", "标题"):
            entry = anchor(item)
            headings[entry["text"]].append(entry)
    manual = defaultdict(deque)
    for note in sorted(notes, key=lambda n: n["t"]):
        if note["type"] == "标题":
            entry = anchor(note)
            manual[entry["text"]].append(entry)
        elif note["type"] == "配图" and note.get("source") in images:
            titles.append(anchor(note))
    headings.update(manual)

    def heading(match):
        queue = headings[norm(plain(match[1]))]
        if queue:
            titles.append(queue.popleft())
        return ""

    return TITLE.sub(heading, text), titles


def build(a, text, notes, current=None):
    body, titles = split(a, text, notes)
    source = a.comparison()
    basis = signature([INDEX_VERSION, source, titles])
    if current and current["basis"] == basis and current["hash"] == signature(text):
        return current
    previous = current["rows"] if current and current["basis"] == basis else []
    return {
        "hash": signature(text),
        "basis": basis,
        "rows": index(source, body, previous),
        "titles": titles,
    }


def indexed(a, refresh=False):
    text = a.markdown()
    current = None if refresh else a.get("index")
    notes = a.get("review", {}).get("notes", [])
    result = build(a, text, notes, current)
    if result != current:
        a.put("index", result)
    return result


def updated(a, refresh=False):
    before = a.get("review", {}).get("text", "")
    delta = changes(before.splitlines(), a.markdown().splitlines())
    indexed(a, refresh)
    a.put("changes", {"body": delta, "materials": a.differences()})
    return delta


def find(a, query):
    data = indexed(a)
    hits = locate(data["rows"], query)
    for heading in data["titles"]:
        hits.extend(locate([heading], query))
    return sorted(hits, key=lambda h: h["t"])


def validate(a, data, text, notes):
    source = a.comparison()
    rows = data["rows"]
    if len(rows) != len(source):
        raise ValueError("定位条数与对照记录有出入")
    duration = a.state["duration"]
    for group in (
        source,
        rows,
        data["titles"],
        a.get("audio")["rows"],
        a.get("screen")["rows"],
    ):
        for row in group:
            if (
                not 0 <= row["t"] < duration
                or not row["t"] <= row["end"] <= duration + 0.1
            ):
                raise ValueError(f"定位越出原片范围 {row['t']}–{row['end']}")
    body, titles = split(a, text, notes)
    words = norm(plain(body))
    if titles != data["titles"] or words != "".join(r["text"] for r in rows):
        raise ValueError("正文或标题缺少定位")
    for row, cue in zip(rows, source):
        if (row["t"], row["end"]) != (cue["t"], cue["end"]):
            raise ValueError("定位时间与原句有出入")
    if words and not locate(rows, words):
        raise ValueError("正文无法检索")
    if len({r["t"] for r in rows if r["text"]}) == 1 and len(source) > 1:
        matches = {r["t"] for r in source if norm(r["text"]) in words}
        if (
            len(matches) > 1
            or index(source, body) != rows
            or (
                len({r["t"] for r in source}) == 1
                and sum(bool(r["text"]) for r in rows) > 1
            )
        ):
            raise ValueError("多句正文集中在同一时刻，请重建定位")
    return sum(1 for r in rows if r["text"] and r["confidence"] < 0.5)
