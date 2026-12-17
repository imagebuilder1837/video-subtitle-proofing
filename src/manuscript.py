"""一次解析 Markdown，坐标按可见正文的 Unicode 字符计。"""

import re

from markdown_it import MarkdownIt

MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable(["table", "strikethrough"])
NOTE = re.compile(r"（编者注[：:]((?:[^（）]|（[^（）]*）)*)）")


def inline(token):
    text = ""
    spans, pictures, stack = [], [], []
    for part in token.children:
        if part.type in ("text", "code_inline"):
            if part.type == "code_inline":
                spans.append([len(text), len(text) + len(part.content), "code"])
            text += part.content
        elif part.type in ("softbreak", "hardbreak"):
            text += "\n"
        elif part.type == "image":
            pictures.append(
                {"k": "image", "name": part.content, "url": part.attrGet("src")}
            )
        elif part.nesting == 1:
            stack.append((len(text), part.tag, part.attrGet("href")))
        elif part.nesting == -1:
            start, tag, url = stack.pop()
            spans.append([start, len(text), tag, url])
    return text, spans, pictures


def parse(text):
    tokens = MARKDOWN.parse(text)
    paras, heads, annotations, images = [], [], [], []
    deco = {}
    containers = []
    ordered = []
    table = None

    def paragraph(raw, spans, start, tag):
        pn = len(paras) + 1
        meta = {}
        if tag:
            meta["tag"] = tag
        if ordered:
            meta["bullet"] = f"{ordered[-1]}."
        words = NOTE.sub("", raw)
        for match in NOTE.finditer(raw):
            annotations.append(
                {
                    "p": pn if words else max(1, pn - 1),
                    "at": len(NOTE.sub("", raw[: match.start()]))
                    if words
                    else len(paras[-1])
                    if paras
                    else 0,
                    "note": match[1],
                }
            )
        if not words:
            return
        if heads:
            meta["heads"] = heads.copy()
            heads.clear()
        for left, right, style, *url in spans:
            a = len(NOTE.sub("", raw[: max(0, left - start)]))
            b = len(NOTE.sub("", raw[: max(0, right - start)]))
            if a < b:
                meta.setdefault("spans", []).append([a, b, style, *url])
        if meta:
            deco[str(pn)] = meta
        paras.append(words)

    for i, t in enumerate(tokens):
        if t.nesting == 1:
            containers.append(t.tag)
        if t.type == "ordered_list_open":
            ordered.append(t.attrGet("start") or 1)
        elif t.type == "ordered_list_close":
            ordered.pop()
        elif t.type == "list_item_close" and ordered:
            ordered[-1] += 1
        if t.type == "table_open":
            table = {"k": "table", "name": "", "grid": []}
            if heads and heads[-1]["k"] == "caption":
                table["name"] = heads.pop()["name"]
            heads.append(table)
        elif t.type == "table_close":
            table = None
        elif t.type == "tr_open":
            table["grid"].append([])
        elif t.type == "hr":
            heads.append({"k": "rule", "name": ""})
        elif t.type in ("code_block", "fence"):
            for line in t.content.splitlines():
                paragraph(line, [[0, len(line), "code"]], 0, "")
        elif t.type == "inline":
            raw, spans, pics = inline(t)
            images.extend(x["url"] for x in pics)
            heads.extend(pics)
            if table:
                grid = table["grid"]
                if spans:
                    cell = f"{len(grid) - 1},{len(grid[-1])}"
                    table.setdefault("spans", {})[cell] = spans
                grid[-1].append(raw)
            elif tokens[i - 1].type == "heading_open":
                heads.append({"k": tokens[i - 1].tag, "name": raw})
            elif (
                i + 2 < len(tokens)
                and tokens[i + 2].type == "table_open"
                and any(span[:3] == [0, len(raw), "strong"] for span in spans)
            ):
                heads.append({"k": "caption", "name": raw})
            else:
                cite = "blockquote" in containers
                tag = (
                    ("qlist" if cite else "list")
                    if "li" in containers
                    else ("q" if cite else "")
                )
                offset = 0
                for line in raw.splitlines():
                    paragraph(line, spans, offset, tag)
                    offset += len(line) + 1
        if t.nesting == -1:
            containers.pop()
    if heads:
        deco.setdefault(str(len(paras) or 1), {})["after"] = heads
    return {"paras": paras, "deco": deco, "annotations": annotations, "images": images}


def structures(doc):
    for p, meta in doc["deco"].items():
        for field in ("heads", "after"):
            for head in meta.get(field, []):
                yield int(p), head
