"""把工作稿的局部裁决和材料版本合成可长期引用的校对底本。"""

from collections import defaultdict
from itertools import pairwise

from rapidfuzz.distance import Levenshtein

from alignment import norm, plain
from positioning import align, find_span, word_offsets
from workspace import signature

TYPES = {"声画差异": "D", "编者注": "N", "原声补录": "S"}


class Numbers:
    def __init__(self, article, prior, review):
        self.article = article
        self.history = prior.get("history", {}).copy()
        self.maximum = defaultdict(int)
        self.old = {
            r["id"]: r for r in prior.get("rows", []) + review.get("revisions", [])
        }
        self.old.update(
            {
                n["ref"]: n
                for n in review.get("notes", [])
                if n["type"] in TYPES and n.get("ref")
            }
        )
        for key in self.old.keys() | self.history.keys():
            if key:
                self.maximum[key[0]] = max(self.maximum[key[0]], int(key.split("-")[1]))

    def issue(self, prefix):
        self.maximum[prefix] += 1
        width = {"L": 4, "S": 2}.get(prefix, 3)
        return f"{prefix}{self.article}-{self.maximum[prefix]:0{width}}"

    def retire(self, key, targets):
        old = self.old[key]
        self.history[key] = {
            "to": targets,
            "t": old["t"],
            "end": old.get("end", old["t"]),
        }

    def resolve(self, key):
        if key not in self.history:
            return [key]
        return list(
            dict.fromkeys(
                dest for k in self.history[key]["to"] for dest in self.resolve(k)
            )
        )


def automatic(row):
    kind = (
        "原声补录"
        if row.get("supplement")
        else "纯口播"
        if row.get("channel") == "原声"
        else "底部字幕"
    )
    item = {k: row[k] for k in ("id", "text", "t", "end", "at", "coarse") if k in row}
    return dict(
        item,
        source=row["text"] if kind == "底部字幕" else "",
        kind=kind,
        machine=[row["id"]],
        calibrated=False,
    )


def calibrate(a, doc, changes, ids):
    machine = {r["id"]: r for r in a.comparison()}
    base = a.reference()
    if not base:
        base = [automatic(r) for r in machine.values()]
    elif a.get("review", {}).get("results") != a.state["results"]:
        matches = defaultdict(list)
        for key, m in machine.items():
            matches[m["t"], m["end"], m["text"]].append(key)
        for r in base:
            keys = matches.get((r["t"], r["end"], r.get("source") or r["text"]), [])
            r["machine"] = keys if r.get("machine") and len(keys) == 1 else []
    positions = {r["id"]: i for i, r in enumerate(base)}
    patches = {}
    added = []
    for change in changes:
        names = change["from"]
        targets = change["to"]
        if any("id" in v for v in targets):
            raise ValueError("新编号由工作台分配")
        if not names:
            if any("t" not in v or "end" not in v for v in targets):
                raise ValueError("新增定位请填写 t 和 end")
            added.extend(dict(v, calibrated=True, machine=[]) for v in targets)
            continue
        pos = positions[names[0]]
        if [r["id"] for r in base[pos : pos + len(names)]] != names:
            raise ValueError(f"请选择连续的底本或机器行 {names}")
        for key in names:
            if key in patches:
                raise ValueError(f"重复校准 {key}")
            patches[key] = []
        source = base[pos : pos + len(names)]
        origins = []
        if all(r.get("machine") for r in source):
            origins = list(dict.fromkeys(k for r in source for k in r["machine"]))
        template = {
            "t": source[0]["t"],
            "end": source[-1]["end"],
            "kind": source[0]["kind"],
            "source": "".join(r["source"] for r in source),
        }
        if len(source) == 1 and len(targets) == 1:
            template["text"] = source[0]["text"]
            if "span" in source[0]:
                template["span"] = source[0]["span"]
        if len(targets) > 1 and any("t" not in v or "end" not in v for v in targets):
            raise ValueError("拆分后每条都需给出时间")
        for v in targets:
            item = dict(template | v, calibrated=True, machine=origins)
            if len(names) == len(targets) == 1:
                item["id"] = names[0]
            else:
                item["id"] = ids.issue("L")
            patches[names[0]].append(item)
        for key in names:
            if key.startswith("L") and (len(names) != 1 or len(targets) != 1):
                ids.retire(key, [r["id"] for r in patches[names[0]]])
    rows = [dict(v) for r in base for v in patches.get(r["id"], [r])]
    rows += added
    if any(
        x["t"] > y["t"] for x, y in pairwise(rows[: -len(added)] if added else rows)
    ):
        raise ValueError("校准后时间顺序有误")
    rows.sort(key=lambda r: r["t"])
    for r in rows:
        if "id" not in r or r["id"].startswith("M"):
            r["id"] = ids.issue("L")
        r.setdefault("source", "")
        r.setdefault("kind", "原声补录" if not r["source"] else "底部字幕")
        r.setdefault("text", r.get("quote") or r["source"])
        r.setdefault("machine", [])
        if set(r["machine"]) - machine.keys():
            raise ValueError(f"请核对机器编号 {r['machine']}")
    for r, hit in zip(rows, align(rows, doc["paras"])):
        if not r.get("calibrated") and "span" not in r:
            r["confidence"] = hit["confidence"]
        if r["kind"] == "纯口播":
            r.setdefault("voice", r["text"])
        r.update(text=hit["body"], span=hit["span"])
        for key in ("quote", "left", "right"):
            r.pop(key, None)
    if not rows and doc["paras"]:
        raise ValueError("请补充口播或字幕定位")
    return rows


def anchor(text, span):
    a, b = span
    return {"span": span, "left": text[max(0, a - 12) : a], "right": text[b : b + 12]}


def related(rows, start, end):
    return [r for r in rows if r["span"][0] < end and start < r["span"][1]] or [
        next((r for r in rows if r["span"][1] >= start), rows[-1])
    ]


def link(notes, rows, ids):
    known = {r["id"]: r for r in rows}
    by_machine = defaultdict(list)
    for r in rows:
        for key in r.get("machine", []):
            by_machine[key].append(r["id"])
    body = "".join(r["text"] for r in rows)
    for n in notes:
        prefix = TYPES.get(n["type"])
        if not prefix:
            if "lines" in n:
                n["lines"] = list(
                    dict.fromkeys(v for k in n["lines"] for v in ids.resolve(k))
                )
            continue
        if not n.get("ref"):
            n["ref"] = ids.issue(prefix)
        elif n["ref"] not in ids.old or not n["ref"].startswith(prefix):
            raise ValueError(f"请保留原编号或让工作台分配 {n['ref']}")
        if n.get("lines"):
            links = [
                v
                for k in n["lines"]
                for v in (by_machine[k] if k.startswith("M") else ids.resolve(k))
            ]
        else:
            links = [
                r["id"]
                for r in rows
                if r["end"] > n["t"] and r["t"] < n.get("end", n["t"] + 0.001)
            ]
        if not links or set(links) - known.keys():
            raise ValueError(f"请用 lines 关联有效字幕 {n['ref']}")
        n["lines"] = list(dict.fromkeys(links))
        left, right = known[links[0]]["span"][0], known[links[-1]]["span"][1]
        if prefix == "S" or n.get("quote"):
            quote = n.get("quote", n["text"])
            try:
                span = find_span(
                    body, quote, left, right, n.get("left", ""), n.get("right", "")
                )
            except ValueError:
                if "span" not in n:
                    raise
                span = find_span(body, quote, left, right)
            n.update(anchor(body, span))
        if n.get("replaces"):
            for key in n.pop("replaces"):
                if key not in ids.old or key[0] != prefix or key == n["ref"]:
                    raise ValueError(f"请核对被替代的编号 {key}")
                if key not in ids.history:
                    ids.retire(key, [])
                ids.history[key]["to"].append(n["ref"])
        if prefix == "S":
            n["lines"] = [r["id"] for r in related(rows, *span)]
        if prefix == "N":
            n.setdefault("body", body[left:right])
    for old in ids.old.keys() - {n.get("ref") for n in notes}:
        if old[0] in "DNS" and old not in ids.history:
            ids.retire(old, [])


def revisions(a, rows, ids, prior):
    old = prior.get("revisions", [])
    if "draft" not in a.item or not rows:
        for r in old:
            ids.retire(r["id"], [])
        return []
    text = "".join(r["text"] for r in rows)
    source = a.draft_body()
    draft = plain(source)
    same = (
        prior["draft_body"] == signature(source)
        if "draft_body" in prior
        else prior.get("draft") == a.state["files"]["draft"]["sha"]
        and "draft" not in a.body_after
    )
    original = plain(a.reviewed_body(prior)) if same else ""
    stable = []
    if same:
        for tag, i, j, k, l in Levenshtein.opcodes(original, text):
            if tag == "equal":
                stable.append((i, j, k - i))
    # 人工归为一组的改动可能跨越多个自动差异，只更新改到的范围。
    kept = []
    for r in old:
        u, v = r["span"]
        for i, j, shift in stable:
            if (i < u or i == 0) and (v < j or j == len(original)):
                item = r.copy()
                item["span"] = [u + shift, v + shift]
                if shift or any(line in ids.history for line in item["lines"]):
                    matched = related(rows, *item["span"])
                    item.update(
                        lines=[x["id"] for x in matched],
                        t=matched[0]["t"],
                        end=matched[-1]["end"],
                    )
                kept.append(item)
                break
    if same and text == original:
        return kept
    before, after = word_offsets(draft), word_offsets(text)
    result = []
    for tag, i, j, k, l in Levenshtein.opcodes(norm(draft), norm(text)):
        if tag == "equal":
            continue
        start, stop = before[i], before[j]
        u, v = after[k], after[l]
        if any(
            (i + shift < u or i == 0) and (v < j + shift or j + shift == len(text))
            for i, j, shift in stable
        ):
            continue
        lines = related(rows, u, v)
        r = {
            "old": draft[start:stop],
            "new": text[u:v],
            "op": draft[max(0, start - 12) : start],
            "oq": draft[stop : stop + 12],
            "np": text[max(0, u - 12) : u],
            "nq": text[v : v + 12],
            "span": [u, v],
            "lines": [x["id"] for x in lines],
            "t": lines[0]["t"],
            "end": lines[-1]["end"],
            "kind": {"replace": "文字改动", "insert": "成稿增加", "delete": "成稿删去"}[
                tag
            ],
        }
        result.append(r)
    # 同行可有多处相同删字，须按前后文区分。
    used = {r["id"] for r in kept}
    for item in result:
        matches = [
            r
            for r in old
            if r["id"] not in used
            and all(norm(r.get(k, "")) == norm(item[k]) for k in ("old", "new"))
            and set(item["lines"]).intersection(r["lines"])
        ]
        if len(matches) > 1:
            matches = [
                r
                for r in matches
                if all(
                    norm(r.get(key, ""))[-6:] == norm(item[key])[-6:]
                    for key in ("np", "nq")
                )
            ]
        item["id"] = matches[0]["id"] if len(matches) == 1 else ids.issue("R")
        used.add(item["id"])
    for r in old:
        if r["id"] not in used:
            ids.retire(r["id"], [])
    return sorted(kept + result, key=lambda r: r["span"])
