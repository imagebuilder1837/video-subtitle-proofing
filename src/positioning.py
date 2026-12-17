"""从当前成稿建立可重建的逐句定位。"""

import re
from bisect import bisect_right
from collections import defaultdict, deque
from itertools import accumulate, pairwise
from urllib.parse import unquote

from rapidfuzz.distance import Levenshtein

from alignment import changes, norm, partition, plain
from manuscript import parse, structures
from workspace import signature

INDEX_VERSION = 7

STRUCTURES = {"image": "配图", "table": "表格", "rule": "分隔"}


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


def related(rows, start, end):
    return [r for r in rows if r["span"][0] < end and start < r["span"][1]] or [
        next((r for r in rows if r["span"][1] >= start), rows[-1])
    ]


def revision_positions(records, source, rows, paras):
    if not records or not rows:
        return []
    body = "".join(paras)
    before = "".join(r["text"] for r in source)
    points = {}
    if before != body:
        edges = sorted({0, len(before)} | {x for r in records for x in r["span"]})
        chunks = partition(
            [before[i:j] for i, j in pairwise(edges)],
            body,
            set(accumulate(map(len, paras), initial=0)),
        )
        points = dict(zip(edges, accumulate(map(len, chunks), initial=0)))
    known = {r["id"]: r for r in rows}
    result = []
    for r in records:
        u, v = (points.get(x, x) for x in r["span"])
        matched = []
        if u == v:
            # 删除位置常在相邻两行之间，分界处的标点可能划归任意一侧。
            for key in r["lines"]:
                if key in known:
                    left, right = known[key]["span"]
                    if not norm(body[u:left] + body[right:u]):
                        matched.append(known[key])
        if not matched:
            matched = related(rows, u, v)
        item = dict(
            r,
            span=[u, v],
            lines=[x["id"] for x in matched],
            t=matched[0]["t"],
            end=matched[-1]["end"],
        )
        if points and body[u:v] != before[slice(*r["span"])]:
            item["pending"] = True
        result.append(item)
    return result


def note_positions(note, targets, body, lines):
    linked = [lines[k] for k in note.get("lines", []) if k in lines]
    choices = set(range(len(targets)))
    if note["type"] == "配图" and note.get("source"):
        source = unquote(note["source"])
        choices = {
            i for i, (h, _) in enumerate(targets) if unquote(h["url"]) == source
        }
    annotation = note["type"] == "编者注"
    if annotation and note.get("body"):
        # 人工原句紧邻注释。自动摘录则覆盖整行，可能包含注释后的文字。
        quote = norm(note["body"])
        if linked and norm(body[linked[0][0] : linked[-1][1]]) == quote:
            choices = {
                i for i, (_, at) in enumerate(targets)
                if linked[0][0] <= at <= linked[-1][1]
            }
        else:
            choices = {
                i for i, (_, at) in enumerate(targets)
                if norm(body[:at]).endswith(quote)
            }
    if len(targets) > 1 and linked:
        # 注释跟在原句后面，题板和图表放在关联正文前面。
        choices &= {
            i
            for i, (_, at) in enumerate(targets)
            if any(left <= at - int(annotation) < right for left, right in linked)
        }
    return choices


def assignments(entries, targets, body, lines):
    todo = [(n, note_positions(n, targets, body, lines)) for n in entries]
    result = {}
    while todo:
        n, choices = min(todo, key=lambda pair: len(pair[1]))
        if not choices:
            return None
        if len(choices) > 1:
            free = sorted(set(range(len(targets))) - result.keys())
            if len(free) != len(todo) or len({e["t"] for e, _ in todo}) != len(free):
                return None
            for i, (entry, allowed) in zip(free, sorted(todo, key=lambda p: p[0]["t"])):
                if i not in allowed:
                    return None
                result[i] = entry
            break
        i = next(iter(choices))
        result[i] = n
        todo = [(e, allowed - {i}) for e, allowed in todo if e is not n]
    return result


def attach(doc, notes, candidates, rows):
    body = "".join(doc["paras"])
    offsets = list(accumulate(map(len, doc["paras"]), initial=0))
    lines = {r["id"]: r["span"] for r in rows}
    groups = defaultdict(list)
    for ann in doc["annotations"]:
        key = "编者注", ann["note"].rstrip("。")
        groups[key].append((ann, offsets[ann["p"] - 1] + ann["at"]))
    for p, h in structures(doc):
        key = STRUCTURES.get(h["k"], "标题"), norm(h["name"])
        groups[key].append((h, offsets[p - 1]))
    manual = defaultdict(list)
    for n in notes:
        kind = n["type"]
        if kind == "编者注":
            manual[kind, n["text"].rstrip("。")].append(n)
        elif kind == "标题" or kind in STRUCTURES.values():
            manual[kind, norm(n.get("text", ""))].append(n)
    conflicts = []
    for key in dict.fromkeys([*groups, *manual]):
        kind, name = key
        items, targets = manual[key], groups[key]
        pairs = assignments(items, targets, body, lines)
        if pairs is None or kind == "编者注" and len(items) != len(targets):
            refs = "、".join(n["ref"] for n in items if n.get("ref"))
            conflicts.append(
                f"{kind}“{name}”定位冲突 {refs}，请核对原句、关联行或配图路径"
            )
            continue
        for i, n in pairs.items():
            target = targets[i][0]
            if kind == "编者注":
                target["id"] = n["ref"]
            else:
                target["note"] = n
    headings = defaultdict(deque)
    for r in candidates:
        if r["reason"] in ("h1", "h2", "h3", "h4", "h5", "h6", "标题"):
            headings[norm(r["text"])].append(r)
    titles = []
    for p, h in structures(doc):
        note = h.pop("note", None)
        if h["k"] not in STRUCTURES and (queue := headings[norm(h["name"])]):
            machine = queue.popleft()
            note = note or machine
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
    return titles, conflicts


def build(a, text, notes, current=None, source=None, *, revisions=()):
    if source is None:
        source = a.reference() or a.comparison()
    candidates = a.get("screen", {}).get("candidates", [])
    body = a.body(text) if text or a.final.is_file() else ""
    basis = signature([INDEX_VERSION, source, notes, candidates, revisions])
    digest = signature(body)
    if current and current["basis"] == basis and current["hash"] == digest:
        return current
    doc = parse(body)
    rows = align(source, doc["paras"])
    titles, conflicts = attach(doc, notes, candidates, rows)
    return {
        "hash": digest,
        "basis": basis,
        "rows": rows,
        "titles": titles,
        "doc": doc,
        "revisions": revision_positions(revisions, source, rows, doc["paras"]),
        "conflicts": conflicts,
    }


def indexed(a, refresh=False):
    text = a.markdown()
    current = None if refresh else a.get("index")
    source = a.reference()
    if source is None:
        source, record = a.comparison(), {}
    else:
        record = a.get("review", {})
    result = build(
        a,
        text,
        record.get("notes", []),
        current,
        source,
        revisions=record.get("revisions", []),
    )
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


def validate(a, data, text, notes, source=None, *, revisions=None):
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
    expected = build(a, text, notes, source=source, revisions=revisions or ())
    doc = expected["doc"]
    if rows != expected["rows"] or "".join(doc["paras"]) != "".join(
        r["body"] for r in rows
    ):
        raise ValueError("正文或时间与定位有出入")
    if expected["conflicts"]:
        raise ValueError("、".join(expected["conflicts"]))
    if expected["titles"] != data["titles"] or doc != data["doc"]:
        raise ValueError("标题、注释或配图定位有出入")
    if revisions is not None and expected["revisions"] != data["revisions"]:
        raise ValueError("草稿改动定位有出入，请用 sync --rebuild 重建")
    if (
        len(rows) > 1
        and len({r["t"] for r in source}) == 1
        and sum(bool(r["text"]) for r in rows) > 1
    ):
        raise ValueError("多句正文集中在同一时刻，请核实定位")
    return sum(1 for r in rows if r["text"] and r["confidence"] < 0.5)
