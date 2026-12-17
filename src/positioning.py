"""从当前成稿建立可重建的逐句定位。"""

import re
from bisect import bisect_right
from collections import defaultdict, deque
from itertools import accumulate

from rapidfuzz.distance import Levenshtein

from alignment import changes, norm, partition, plain
from manuscript import parse, structures
from workspace import signature

INDEX_VERSION = 6


def find_span(text, quote, start=0, stop=None, left="", right=""):
    stop = len(text) if stop is None else stop
    found = [
        i
        for i in range(start, stop - len(quote) + 1)
        if text.startswith(quote, i)
        and text.endswith(left, 0, i)
        and text.startswith(right, i + len(quote))
    ]
    if len(found) != 1:
        raise ValueError(
            f"正文摘录匹配 {len(found)} 处，请核对范围或补充 left、right：{quote}"
        )
    return [found[0], found[0] + len(quote)]


def word_offsets(text):
    # 句尾标点归前句，下一句的开引号随下一句。
    stops = [0]
    for j, ch in enumerate(text):
        if norm(ch):
            stops.append(j + 1)
        elif len(stops) > 1 and stops[-1] == j and ch not in "“‘「『《【（(":
            stops[-1] += 1
    stops[-1] = len(text)
    return stops


def boundaries(rows, paras):
    words = "".join(paras)
    offsets = list(accumulate(map(len, paras), initial=0))
    fixed = {0: 0, len(rows): len(words)}
    for i, row in enumerate(rows):
        if row.get("quote"):
            a, b = find_span(
                words,
                row["quote"],
                left=row.get("left", ""),
                right=row.get("right", ""),
            )
            for k, pos in ((i, a), (i + 1, b)):
                if fixed.setdefault(k, pos) != pos:
                    raise ValueError("相邻摘录的分界有出入，请把标点计入摘录")
    result = [0]
    start = 0
    for end, stop in sorted(fixed.items())[1:]:
        if stop < fixed[start]:
            raise ValueError("定位摘录顺序与正文有出入")
        original = [r["text"] for r in rows[start:end]]
        section = words[fixed[start] : stop]
        if "".join(original) == section:
            cuts = accumulate(map(len, original))
        elif all("span" in r for r in rows[start:end]):
            # 按确认时的完整正文迁移等值区间，保留标点和连续重复字的原分界。
            parts = partition(original, section, {x - fixed[start] for x in offsets})
            cuts = accumulate(map(len, parts))
        else:
            positions = word_offsets(section)
            starts = {
                len(norm(words[fixed[start] : x]))
                for x in offsets
                if fixed[start] <= x < stop
            }
            parts = partition([norm(x) for x in original], norm(section), starts)
            cuts = (positions[n] for n in accumulate(map(len, parts)))
        result.extend(fixed[start] + cut for cut in cuts)
        start = end
    return result


def align(rows, paras):
    if not rows:
        return []
    words = "".join(paras)
    offsets = list(accumulate(map(len, paras), initial=0))
    stops = boundaries(rows, paras)
    result = []
    for row, left, right in zip(rows, stops, stops[1:]):
        body = words[left:right]
        p = max(1, min(len(paras), bisect_right(offsets, left)))
        chunks = []
        for i in range(p, len(offsets)):
            if offsets[i - 1] >= right:
                break
            chunks.append(
                [i, words[max(left, offsets[i - 1]) : min(right, offsets[i])]]
            )
        item = {
            "t": row["t"],
            "end": row["end"],
            "text": norm(body),
            "body": body,
            "p": p,
            "span": [left, right],
            "confidence": row.get("confidence", 1.0)
            if body == row["text"]
            else round(
                Levenshtein.normalized_similarity(norm(row["text"]), norm(body)), 3
            ),
        }
        if "id" in row:
            item["id"] = row["id"]
        if len(chunks) > 1:
            item["parts"] = chunks
        if body != row["text"]:
            item["prior"] = row["text"]
        result.append(item)
    return result


def locate(rows, query):
    query = norm(plain(query)) or norm(query)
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
                "lines": [r["id"] for r in rows[a : b + 1] if "id" in r],
                "pending": any("prior" in r for r in rows[a : b + 1]),
                "confidence": min(r["confidence"] for r in rows[a : b + 1]),
            }
        )
    return results


def attach(doc, notes, candidates, rows):
    headings = defaultdict(deque)
    manual = defaultdict(deque)
    for r in candidates:
        if r["reason"] in ("h1", "h2", "h3", "h4", "h5", "h6", "标题"):
            headings[norm(r["text"])].append(r)
    for n in notes:
        if n["type"] in ("标题", "配图", "表格", "分隔"):
            manual[norm(n["text"])].append(n)
    headings.update(manual)
    titles = []
    for p, h in structures(doc):
        queue = headings[norm(h["name"])]
        note = queue.popleft() if queue else None
        if not note:
            note = next((r for r in rows if r["p"] >= p), rows[-1] if rows else None)
            h["coarse"] = True
        if not note:
            continue
        h["t"] = note["t"]
        for k in ("original", "images", "shots"):
            if k in note:
                h[k] = note[k]
        title = norm(h["name"] + "".join("".join(r) for r in h.get("grid", [])))
        titles.append(
            {
                "t": note["t"],
                "end": note.get("end", note["t"]),
                "text": title,
                "confidence": 0.4 if h.get("coarse") else 1.0,
                "p": p,
            }
        )
    by_text = defaultdict(deque)
    for n in notes:
        if n["type"] == "编者注":
            by_text[n["text"].rstrip("。")].append(n)
    for annotation in doc["annotations"]:
        queue = by_text[annotation["note"].rstrip("。")]
        if queue:
            annotation["id"] = queue.popleft().get("ref")
    return titles


def build(a, text, notes, current=None, source=None):
    if source is None:
        source = a.reference() or a.comparison()
    candidates = a.get("screen", {}).get("candidates", [])
    body = a.body(text) if text or a.final.is_file() else ""
    basis = signature([INDEX_VERSION, source, notes, candidates])
    digest = signature(body)
    if current and current["basis"] == basis and current["hash"] == digest:
        return current
    doc = parse(body)
    rows = align(source, doc["paras"])
    titles = attach(doc, notes, candidates, rows)
    return {
        "hash": digest,
        "basis": basis,
        "rows": rows,
        "titles": titles,
        "doc": doc,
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
    prior = a.get("review")
    before = a.reviewed_body(prior) if prior else ""
    current = a.body(a.markdown()) if a.final.is_file() else ""
    delta = changes(before.splitlines(), current.splitlines())
    indexed(a, refresh)
    a.put("changes", {"body": delta, "materials": a.differences()})
    return delta


def find(a, query):
    data = indexed(a)
    hits = locate(data["rows"], query)
    for heading in data["titles"]:
        hits.extend(locate([heading], query))
    changed = {r.get("id") for r in data["rows"] if "prior" in r}
    if not a.reference():
        return sorted(hits, key=lambda h: h["t"])
    for n in a.get("review", {}).get("notes", []):
        if (
            n["type"] == "原声补录"
            and norm(query)
            and norm(query) in norm(n["text"])
            and not changed.intersection(n.get("lines", []))
        ):
            hits.append({**n, "confidence": 1})
    return sorted(hits, key=lambda h: h["t"])


def validate(a, data, text, notes, source=None):
    source = source if source is not None else a.reference() or a.comparison()
    rows = data["rows"]
    duration = a.state["duration"]
    for group in (
        source,
        rows,
        data["titles"],
        a.get("audio")["rows"],
        a.get("screen")["rows"],
    ):
        for r in group:
            if not 0 <= r["t"] < duration or not r["t"] <= r["end"] <= duration + 0.1:
                raise ValueError(f"定位越出原片范围 {r['t']}–{r['end']}")
    doc = parse(a.body(text))
    if rows != align(source, doc["paras"]) or "".join(doc["paras"]) != "".join(
        r["body"] for r in rows
    ):
        raise ValueError("正文或时间与定位有出入")
    if (
        attach(doc, notes, a.get("screen").get("candidates", []), rows)
        != data["titles"]
        or doc != data["doc"]
    ):
        raise ValueError("标题、注释或配图定位有出入")
    if (
        len(rows) > 1
        and len({r["t"] for r in source}) == 1
        and sum(bool(r["text"]) for r in rows) > 1
    ):
        raise ValueError("多句正文集中在同一时刻，请核实定位")
    return sum(1 for r in rows if r["text"] and r["confidence"] < 0.5)
