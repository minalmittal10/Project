# -*- coding: utf-8 -*-
"""Add PDF bookmarks (document outline) derived from the root DITA map.

Usage: python add_pdf_bookmarks.py IN_PDF MAP_FILE OUT_PDF

Standard library only. The PDF produced by Chromium has no outline, so this
script appends an incremental update that adds /Outlines to the catalog.

Page of each map entry is found by decoding the page text (ToUnicode maps),
then locating each navtitle. The HTML table of contents also contains every
title, so matching runs in reverse order: each heading is taken as the last
occurrence before the next heading's position, which selects the body headings
rather than the TOC entries.
"""
import bisect
import re
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

IN_PDF, MAP_FILE, OUT_PDF = (Path(a) for a in sys.argv[1:4])
data = IN_PDF.read_bytes()

# ------------------------------------------------------------ object table
OBJ = {}
for m in re.finditer(rb"(?<![0-9])(\d+) 0 obj", data):
    end = data.find(b"endobj", m.end())
    OBJ[int(m.group(1))] = data[m.end():end]

trailer_start = data.rfind(b"trailer")
trailer = data[trailer_start:]
ROOT = int(re.search(rb"/Root\s+(\d+) 0 R", trailer).group(1))
INFO = int(re.search(rb"/Info\s+(\d+) 0 R", trailer).group(1))
OLD_SIZE = int(re.search(rb"/Size\s+(\d+)", trailer).group(1))
OLD_XREF = int(re.search(rb"startxref\s+(\d+)", data).group(1))


def stream_data(num):
    body = OBJ[num]
    i = body.find(b"stream")
    raw = body[i + 6:]
    raw = raw[2:] if raw.startswith(b"\r\n") else raw[1:]
    raw = raw[:raw.rfind(b"endstream")]
    if b"/FlateDecode" in body[:i]:
        return zlib.decompressobj().decompress(raw)
    return raw


# ------------------------------------------------------------ pages
def page_list(num, out):
    body = OBJ[num]
    if re.search(rb"/Type\s*/Pages", body):
        kids = re.search(rb"/Kids\s*\[([^\]]*)\]", body).group(1)
        for k in re.findall(rb"(\d+) 0 R", kids):
            page_list(int(k), out)
    elif re.search(rb"/Type\s*/Page(?!s)", body):
        out.append(num)
    return out


PAGES_ROOT = int(re.search(rb"/Pages\s+(\d+) 0 R", OBJ[ROOT]).group(1))
PAGES = page_list(PAGES_ROOT, [])

# ------------------------------------------------------------ fonts
def decode_utf16(hexstr):
    return bytes.fromhex(hexstr).decode("utf-16-be", "replace")


def font_info(fnum):
    """Return (cmap: code->text, code_width_bytes)."""
    cmap, width = {}, None
    m = re.search(rb"/ToUnicode\s+(\d+) 0 R", OBJ[fnum])
    if m:
        s = stream_data(int(m.group(1))).decode("latin-1")
        for sec in re.findall(r"beginbfchar(.*?)endbfchar", s, re.S):
            for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>", sec):
                cmap[int(src, 16)] = decode_utf16(dst)
                width = width or len(src) // 2
        for sec in re.findall(r"beginbfrange(.*?)endbfrange", s, re.S):
            for lo, hi, dst in re.findall(
                    r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]+>|\[[^\]]*\])", sec):
                width = width or len(lo) // 2
                if dst.startswith("["):
                    for idx, d in enumerate(re.findall(r"<([0-9A-Fa-f]+)>", dst)):
                        cmap[int(lo, 16) + idx] = decode_utf16(d)
                else:
                    h = dst[1:-1]
                    base = int(h, 16)
                    for off in range(int(hi, 16) - int(lo, 16) + 1):
                        cmap[int(lo, 16) + off] = (base + off).to_bytes(len(h) // 2, "big").decode("utf-16-be", "replace")
    return cmap, width or 1


FONT_CACHE = {}


def get_font(fnum):
    if fnum not in FONT_CACHE:
        FONT_CACHE[fnum] = font_info(fnum)
    return FONT_CACHE[fnum]


def show_bytes(raw, font):
    if font is None:
        return raw.decode("latin-1")
    cmap, width = get_font(font)
    if not cmap:
        return raw.decode("latin-1")
    out = []
    for i in range(0, len(raw), width):
        out.append(cmap.get(int.from_bytes(raw[i:i + width], "big"), ""))
    return "".join(out)


# ------------------------------------------------------------ content streams
TOK = re.compile(rb"<([0-9A-Fa-f\s]*)>|\(((?:\\.|[^\\()])*)\)|/([^\s/\[\]<>()]*)|(\[|\])|([+-]?\d*\.?\d+)|([A-Za-z'\"*]+)", re.S)


def unescape_pdf(lit):
    return re.sub(rb"\\(.)", lambda m: {b"n": b"\n", b"r": b"\r", b"t": b"\t"}.get(m.group(1), m.group(1)), lit)


def page_text(page_num):
    body = OBJ[page_num]
    rm = re.search(rb"/Resources\s+(\d+) 0 R", body)
    res = OBJ[int(rm.group(1))] if rm else body  # Chromium often inlines resources
    fm = re.search(rb"/Font\s+(\d+) 0 R", res)
    font_dict = OBJ[int(fm.group(1))] if fm else res[res.find(b"/Font"):]
    fonts = {n.decode(): int(o) for n, o in re.findall(rb"/([A-Za-z0-9_+.-]+)\s+(\d+) 0 R", font_dict)}
    cm = re.search(rb"/Contents\s+(\d+) 0 R", body)
    if cm:
        content = stream_data(int(cm.group(1)))
    else:
        arr = re.search(rb"/Contents\s*\[([^\]]*)\]", body).group(1)
        content = b" ".join(stream_data(int(n)) for n in re.findall(rb"(\d+) 0 R", arr))

    texts, cur, stack, ops = [], None, None, []
    for m in TOK.finditer(content):
        hx, lit, name, bracket, num, op = m.groups()
        if bracket == b"[":
            stack = []
            continue
        if bracket == b"]":
            ops.append(("arr", stack))
            stack = None
            continue
        if stack is not None:
            if hx is not None:
                h = re.sub(rb"\s", b"", hx)
                stack.append(("s", bytes.fromhex(h.decode() + ("0" if len(h) % 2 else ""))))
            elif lit is not None:
                stack.append(("s", unescape_pdf(lit)))
            elif num is not None:
                stack.append(("n", float(num)))
            continue
        if hx is not None:
            h = re.sub(rb"\s", b"", hx)
            ops.append(("s", bytes.fromhex(h.decode() + ("0" if len(h) % 2 else ""))))
        elif lit is not None:
            ops.append(("s", unescape_pdf(lit)))
        elif name is not None:
            ops.append(("name", name.decode("latin-1")))
        elif num is not None:
            ops.append(("n", float(num)))
        elif op is not None:
            if op == b"Tf" and len(ops) >= 2 and ops[-2][0] == "name":
                cur = fonts.get(ops[-2][1])
            elif op in (b"Tj", b"'", b'"') and ops and ops[-1][0] == "s":
                texts.append(show_bytes(ops[-1][1], cur))
            elif op == b"TJ" and ops and ops[-1][0] == "arr":
                for kind, v in ops[-1][1]:
                    if kind == "s":
                        texts.append(show_bytes(v, cur))
                    elif kind == "n" and v < -200:
                        texts.append(" ")
            ops = []
    return "".join(texts)


# ------------------------------------------------------------ map tree
root_map = ET.parse(MAP_FILE).getroot()


def build_nodes(el):
    nodes = []
    for c in el:
        if c.tag in ("chapter", "topicref"):
            title = (c.findtext("topicmeta/navtitle") or "").strip()
            nodes.append({"title": title, "children": build_nodes(c)})
    return nodes


TREE = build_nodes(root_map)


def flatten(nodes, out):
    for n in nodes:
        out.append(n)
        flatten(n["children"], out)
    return out


FLAT = flatten(TREE, [])

# ------------------------------------------------------------ locate headings
page_texts = [re.sub(r"\s+", "", page_text(p)) for p in PAGES]
starts, total = [], 0
for t in page_texts:
    starts.append(total)
    total += len(t)
full = "".join(page_texts)

pos = len(full)
for n in reversed(FLAT):
    key = re.sub(r"\s+", "", n["title"])
    idx = full.rfind(key, 0, pos)
    if idx < 0:
        raise SystemExit(f"Heading not found in PDF text: {n['title']!r}")
    n["page"] = PAGES[bisect.bisect_right(starts, idx) - 1]
    pos = idx

# ------------------------------------------------------------ outline objects
next_num = max(OBJ) + 1
OUTLINE_ROOT = next_num
next_num += 1


def utf16_hex(s):
    return ("﻿" + s).encode("utf-16-be").hex().upper()


new_objs = {}  # num -> bytes


def count_desc(nodes):
    return sum(1 + count_desc(n["children"]) for n in nodes)


def emit_siblings(nodes, parent_num):
    """Allocate numbers for siblings, write them, return (first, last)."""
    global next_num
    nums = []
    for n in nodes:
        n["num"] = next_num
        next_num += 1
        nums.append(n["num"])
    for i, n in enumerate(nodes):
        parts = [f"/Title <{utf16_hex(n['title'])}>", f"/Parent {parent_num} 0 R"]
        if i > 0:
            parts.append(f"/Prev {nums[i - 1]} 0 R")
        if i < len(nodes) - 1:
            parts.append(f"/Next {nums[i + 1]} 0 R")
        if n["children"]:
            first, last = emit_siblings(n["children"], n["num"])
            parts.append(f"/First {first} 0 R /Last {last} 0 R /Count {count_desc(n['children'])}")
        parts.append(f"/Dest [{n['page']} 0 R /Fit]")
        new_objs[n["num"]] = ("<< " + " ".join(parts) + " >>").encode("latin-1")
    return nums[0], nums[-1]


first, last = emit_siblings(TREE, OUTLINE_ROOT)
new_objs[OUTLINE_ROOT] = (
    f"<< /Type /Outlines /First {first} 0 R /Last {last} 0 R /Count {count_desc(TREE)} >>"
).encode("latin-1")

# catalog: same dictionary plus /Outlines and /PageMode
cat = OBJ[ROOT].rstrip()
k = cat.rfind(b">>")
new_cat = cat[:k] + f"/Outlines {OUTLINE_ROOT} 0 R /PageMode /UseOutlines ".encode("latin-1") + cat[k:]

# ------------------------------------------------------------ incremental update
out = bytearray(data)
if not out.endswith(b"\n"):
    out += b"\n"
offsets = {}


def emit(num, body):
    offsets[num] = len(out)
    out.extend(f"{num} 0 obj\n".encode("latin-1") + body + b"\nendobj\n")


emit(ROOT, new_cat)
for num in sorted(new_objs):
    emit(num, new_objs[num])

xref_off = len(out)
out += b"xref\n"
nums = sorted(offsets)
groups, g = [], [nums[0]]
for n in nums[1:]:
    if n == g[-1] + 1:
        g.append(n)
    else:
        groups.append(g)
        g = [n]
groups.append(g)
for g in groups:
    out += f"{g[0]} {len(g)}\n".encode("latin-1")
    for n in g:
        out += f"{offsets[n]:010d} 00000 n \n".encode("latin-1")
size = max(max(nums) + 1, OLD_SIZE)
out += (f"trailer\n<< /Size {size} /Root {ROOT} 0 R /Info {INFO} 0 R /Prev {OLD_XREF} >>\n"
        f"startxref\n{xref_off}\n%%EOF\n").encode("latin-1")
OUT_PDF.write_bytes(bytes(out))

# ------------------------------------------------------------ self-check
chk = OUT_PDF.read_bytes()
for n, off in offsets.items():
    assert chk[off:].startswith(f"{n} 0 obj".encode()), f"bad xref offset for object {n}"
page_index = {p: i + 1 for i, p in enumerate(PAGES)}
print(f"wrote {OUT_PDF} with {count_desc(TREE)} bookmarks")
for n in flatten(TREE, []):
    pass


def show(nodes, depth):
    for n in nodes:
        print(f"{'  ' * depth}p{page_index[n['page']]:>2}  {n['title']}")
        show(n["children"], depth + 1)


show(TREE, 0)
