# -*- coding: utf-8 -*-
"""Convert PMC_Data_Sheet.docx into DITA topics + bookmap, extract images,
and publish HTML from the generated map.

Outputs under output/PMC_Data_Sheet/: topics/, maps/, images/, html/
"""
import re
import shutil
import sys
import uuid
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from lxml import etree

# Usage: python build_dita.py [SOURCE.docx] [OUTPUT_ROOT]
SRC = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("C:/Users/Minal/Documents/Project/input/PMC_Data_Sheet.docx")
ROOT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/Users/Minal/Documents/Project/output/PMC_Data_Sheet")
TOPICS = ROOT / "topics"
MAPS = ROOT / "maps"
IMAGES = ROOT / "images"
HTML = ROOT / "html"

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def w(tag):
    return f"{{{W}}}{tag}"


def esc(s):
    return escape(s or "")


# ---------------------------------------------------------------- source
z = zipfile.ZipFile(SRC)
doc = etree.fromstring(z.read("word/document.xml"))
fn_root = etree.fromstring(z.read("word/footnotes.xml"))
rels = etree.fromstring(z.read("word/_rels/document.xml.rels"))
RELS = {r.get("Id"): r.get("Target") for r in rels}

FOOTNOTES = {}
for f in fn_root.iter(w("footnote")):
    fid = f.get(w("id"))
    if int(fid) > 0:  # skip separator / continuationSeparator
        FOOTNOTES[fid] = "".join(t.text or "" for t in f.iter(w("t"))).strip()

body = doc.find(w("body"))
children = [c for c in body if c.tag != w("sectPr")]


def local(el):
    return etree.QName(el).localname


def para_style(p):
    ppr = p.find(w("pPr"))
    if ppr is None or ppr.find(w("pStyle")) is None:
        return ""
    return ppr.find(w("pStyle")).get(w("val"))


def para_tokens(p):
    toks = []
    for node in p.iter(w("t"), w("footnoteReference")):
        if node.tag == w("t"):
            toks.append(("t", node.text or ""))
        else:
            toks.append(("fn", node.get(w("id"))))
    return toks


def para_text(p):
    return "".join(v for k, v in para_tokens(p) if k == "t")


def has_drawing(p):
    return any(True for _ in p.iter("{%s}blip" % A))


def is_empty(p):
    return para_text(p).strip() == "" and not has_drawing(p)


def heading_level(p):
    m = re.fullmatch(r"Heading(\d)", para_style(p))
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- output state
fn_seen = {}          # footnote id -> displayed number (order of appearance)
pending_fns = None    # collects footnote ids referenced inside the current table
used_slugs = set()
used_ids = set()
topics = []           # dicts: slug, title, level, body (list of xml strings)


def unique_id(base):
    cid = base
    n = 2
    while cid in used_ids:
        cid = f"{base}-{n}"
        n += 1
    used_ids.add(cid)
    return cid


def slugify(title):
    t = re.sub(r"^\d+(\.\d+)*\.?\s+", "", title).strip().lower()
    s = re.sub(r"[^a-z0-9]+", "_", t).strip("_")
    base, n = s, 2
    while s in used_slugs:
        s = f"{base}_{n}"
        n += 1
    used_slugs.add(s)
    return s


def inline_xml(toks):
    global pending_fns
    out = []
    for kind, val in toks:
        if kind == "t":
            out.append(esc(val))
        else:
            if val not in fn_seen:
                fn_seen[val] = len(fn_seen) + 1
            if pending_fns is not None and val not in pending_fns:
                pending_fns.append(val)
            out.append(f"<sup>{fn_seen[val]}</sup>")
    return "".join(out)


def cell_xml(tc, header=False):
    paras = [p for p in tc.findall(w("p")) if para_text(p).strip() or any(True for _ in p.iter(w("footnoteReference")))]
    align = ' align="center"' if header else ""
    if not paras:
        return f"<entry{align}></entry>"
    if len(paras) == 1:
        return f"<entry{align}>{inline_xml(para_tokens(paras[0]))}</entry>"
    inner = "".join(f"<p>{inline_xml(para_tokens(p))}</p>" for p in paras)
    return f"<entry{align}>{inner}</entry>"


def table_xml(tbl, caption, tid):
    global pending_fns
    rows = tbl.findall(w("tr"))
    ncols = len(rows[0].findall(w("tc")))
    widths = {4: ["25*", "45*", "15*", "15*"]}.get(ncols, [f"{100 // ncols}*"] * ncols)
    pending_fns = []
    out = [f'<table frame="all" id="{tid}">', f"<title>{esc(caption)}</title>",
           f"<tgroup cols=\"{ncols}\">"]
    for i, wd in enumerate(widths, 1):
        out.append(f'<colspec colname="c{i}" colnum="{i}" align="left" colwidth="{wd}"/>')
    head = rows[0]
    out.append("<thead><row>" + "".join(cell_xml(tc, header=True) for tc in head.findall(w("tc"))) + "</row></thead>")
    out.append("<tbody>")
    for tr in rows[1:]:
        out.append("<row>" + "".join(cell_xml(tc) for tc in tr.findall(w("tc"))) + "</row>")
    out.append("</tbody></tgroup></table>")
    used = pending_fns
    pending_fns = None
    # footnotes go immediately below the table, text exactly as in the source
    for fid in used:
        out.append(f"<p><sup>{fn_seen[fid]}</sup> {esc(FOOTNOTES[fid])}</p>")
    return "".join(out)


def caption_after(i, pattern):
    """Return (caption_text, index_of_caption_para) for the next non-empty paragraph
    matching pattern, starting at i. Empty paragraphs are skipped."""
    j = i
    while j < len(children) and local(children[j]) == "p" and is_empty(children[j]):
        j += 1
    if j < len(children) and local(children[j]) == "p":
        text = para_text(children[j]).strip()
        if re.match(pattern, text):
            return text, j
    return None, None


def figure_xml(p, caption):
    blip = next(p.iter("{%s}blip" % A))
    target = RELS[blip.get(f"{{{R}}}embed")]          # e.g. media/image1.png
    stem = re.sub(r"[^A-Za-z0-9]+", "_", caption).strip("_")
    name = stem + Path(target).suffix
    IMAGES.mkdir(parents=True, exist_ok=True)
    (IMAGES / name).write_bytes(z.read("word/" + target))
    fid = unique_id("fig-" + stem[:40])
    return (f'<p><fig id="{fid}"><title>{esc(caption)}</title>'
            f'<image href="../images/{name}"/></fig></p>'), name


# ---------------------------------------------------------------- walk body
current = None
i = 0
cover_lines = []
image_names = []
table_count = 0
while i < len(children):
    el = children[i]
    kind = local(el)
    if kind == "p":
        lvl = heading_level(el)
        if lvl:
            title = para_text(el).strip()
            slug = slugify(title)
            current = {"slug": slug, "title": title, "level": lvl, "body": [],
                       "id": unique_id("id-" + slug)}
            topics.append(current)
            i += 1
            continue
        if has_drawing(el):
            cap, j = caption_after(i + 1, r"^Figure\s")
            if cap is None:
                raise SystemExit(f"Image without figure caption at body index {i}")
            xml, name = figure_xml(el, cap)
            image_names.append(name)
            current["body"].append(xml)
            i = j + 1
            continue
        if is_empty(el):
            i += 1
            continue
        if current is None:  # cover-page lines before the first heading
            cover_lines.append(para_text(el).strip())
            i += 1
            continue
        if para_style(el) == "ListParagraph":
            items = []
            while i < len(children) and local(children[i]) == "p" and para_style(children[i]) == "ListParagraph":
                items.append(f"<li>{inline_xml(para_tokens(children[i]))}</li>")
                i += 1
            current["body"].append("<ul>" + "".join(items) + "</ul>")
            continue
        current["body"].append(f"<p>{inline_xml(para_tokens(el))}</p>")
        i += 1
        continue
    if kind == "tbl":
        table_count += 1
        cap, j = caption_after(i + 1, r"^Table\s+\d+\.")
        if cap is None:
            raise SystemExit(f"Table without caption at body index {i}")
        tid = unique_id(f"tbl-{table_count:02d}")
        current["body"].append(table_xml(el, cap, tid))
        i = j + 1
        continue
    i += 1

# ---------------------------------------------------------------- write topics
for d in (TOPICS, MAPS, IMAGES, HTML):
    d.mkdir(parents=True, exist_ok=True)

TOPIC_HEADER = ('<?xml version="1.0" encoding="utf-8"?>\n'
                '<!DOCTYPE topic PUBLIC "-//OASIS//DTD DITA Topic//EN" "topic.dtd">\n')
for t in topics:
    xml = (TOPIC_HEADER +
           f'<topic id="{t["id"]}">\n'
           f"<title>{esc(t['title'])}</title>\n"
           "<body>\n" + "\n".join(t["body"]) + "\n</body>\n</topic>\n")
    (TOPICS / f"{t['slug']}.dita").write_text(xml, encoding="utf-8")

# ---------------------------------------------------------------- write map
def topicref(t, tag_attrs):
    return (f'<{tag_attrs} href="../topics/{t["slug"]}.dita" format="dita" locktitle="no">'
            f"<topicmeta><navtitle>{esc(t['title'])}</navtitle></topicmeta>")


map_lines = []
chapters = []
for t in topics:
    if t["level"] == 1:
        chapters.append({"t": t, "children": []})
    else:
        chapters[-1]["children"].append(t)

for ch in chapters:
    t = ch["t"]
    map_lines.append(f'    <chapter format="dita" href="../topics/{t["slug"]}.dita">')
    map_lines.append(f"        <topicmeta><navtitle>{esc(t['title'])}</navtitle></topicmeta>")
    for c in ch["children"]:
        map_lines.append("        " + topicref(c, "topicref") + "</topicref>")
    map_lines.append("    </chapter>")

MAP = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<!DOCTYPE bookmap PUBLIC "-//OASIS//DTD DITA BookMap//EN" "bookmap.dtd">\n'
    f'<bookmap id="GUID-{str(uuid.uuid4()).upper()}" xml:lang="en-us">\n'
    "    <booktitle>\n"
    f"        <mainbooktitle>{esc(cover_lines[0])}</mainbooktitle>\n"
    f"        <booktitlealt>{esc(cover_lines[1])}</booktitlealt>\n"
    "    </booktitle>\n"
    "    <frontmatter>\n"
    "        <bookabstract>\n"
    f"            <shortdesc>{esc(cover_lines[2])}</shortdesc>\n"
    f"            <p>{esc(cover_lines[3])}</p>\n"
    "        </bookabstract>\n"
    "        <booklists>\n"
    '            <toc navtitle="Contents"\n'
    '                outputclass="toc-maximum-display-level=4 toc-maximum-numbering-level=5"/>\n'
    "        </booklists>\n"
    "    </frontmatter>\n"
    + "\n".join(map_lines) + "\n"
    "</bookmap>\n"
)
(MAPS / "PMC_Data_Sheet.ditamap").write_text(MAP, encoding="utf-8")

# ---------------------------------------------------------------- publish HTML
# One consolidated document.html, generated by walking the written .ditamap so
# that hierarchy and sequence come from the map, not from the topic list.
CSS = """body{font-family:Arial,Helvetica,sans-serif;margin:2em auto;max-width:72em;color:#222;line-height:1.4;padding:0 1em}
.cover{border-bottom:2px solid #333;margin-bottom:1.5em;padding-bottom:1em}
.cover .main-title{font-size:2em;font-weight:bold;margin:0}
.cover .sub-title{font-size:1.4em;margin:.2em 0}
.cover .shortdesc{margin:.6em 0 .2em}
.cover .revision{font-size:.9em;color:#555}
nav.toc{background:#f5f7fa;border:1px solid #d5dce6;padding:.8em 1.2em;margin-bottom:2em}
nav.toc h2{font-size:1.2em;margin:.2em 0 .5em}
nav.toc ul{list-style:none;padding-left:1.2em;margin:.2em 0}
nav.toc > ul{padding-left:0}
nav.toc li{margin:.15em 0}
section{margin-bottom:1.5em}
table{border-collapse:collapse;margin:.75em 0;width:100%}
caption{caption-side:top;text-align:left;font-weight:bold;padding:.4em 0}
th,td{border:1px solid #888;padding:.35em .5em;text-align:left;vertical-align:top}
th{background:#e9eef5}
figure{margin:1em 0}
figure img{max-width:100%;border:1px solid #ddd}
figcaption{font-weight:bold;margin-top:.4em}
sup{font-size:.7em}"""


def html_inline(el):
    out = esc(el.text)
    for c in el:
        if local(c) == "sup":
            out += f"<sup>{esc(c.text)}</sup>"
        else:
            out += html_inline(c)
        out += esc(c.tail)
    return out


def html_block(el):
    kind = local(el)
    if kind == "p":
        fig = el.find("fig")
        if fig is not None:
            return html_figure(fig)
        return f"<p>{html_inline(el)}</p>"
    if kind == "ul":
        return "<ul>" + "".join(f"<li>{html_inline(li)}</li>" for li in el.findall("li")) + "</ul>"
    if kind == "table":
        parts = [f"<table><caption>{esc(el.find('title').text)}</caption>"]
        for section, tag in (("thead", "th"), ("tbody", "td")):
            sec = el.find(f".//{section}")
            if sec is None:
                continue
            parts.append(f"<{section}>")
            for row in sec.findall("row"):
                cells = []
                for e in row.findall("entry"):
                    al = e.get("align")
                    attr = f' style="text-align:{al}"' if al else ""
                    if e.find("p") is not None:
                        inner = "".join(f"<p>{html_inline(p)}</p>" for p in e.findall("p"))
                    else:
                        inner = html_inline(e)
                    cells.append(f"<{tag}{attr}>{inner}</{tag}>")
                parts.append("<tr>" + "".join(cells) + "</tr>")
            parts.append(f"</{section}>")
        parts.append("</table>")
        return "".join(parts)
    return ""


def html_figure(fig):
    src = fig.find("image").get("href")
    title = fig.find("title").text or ""
    return (f'<figure><img src="{esc(src)}" alt="{esc(title)}"/>'
            f"<figcaption>{esc(title)}</figcaption></figure>")


MAP_TREE = etree.parse(str(MAPS / "PMC_Data_Sheet.ditamap")).getroot()


def map_children(el):
    return [c for c in el if local(c) in ("chapter", "topicref")]


def toc_list(el):
    items = []
    for c in map_children(el):
        slug = Path(c.get("href")).stem
        title = c.findtext("topicmeta/navtitle") or ""
        sub = toc_list(c)
        items.append(f'<li><a href="#{slug}">{esc(title)}</a>{sub}</li>')
    return f"<ul>{''.join(items)}</ul>" if items else ""


def sections(el, depth, out):
    for c in map_children(el):
        href = c.get("href")
        slug = Path(href).stem
        topic = etree.parse(str(MAPS / href)).getroot()
        level = min(depth + 1, 6)           # Heading1 -> h1, Heading2 -> h2
        blocks = [html_block(b) for b in topic.find("body")]
        out.append(f'<section id="{slug}"><h{level}>{esc(topic.findtext("title"))}</h{level}>\n'
                   + "\n".join(blocks) + "\n</section>")
        sections(c, depth + 1, out)
    return out


book_title = MAP_TREE.findtext("booktitle/mainbooktitle") or ""
book_sub = MAP_TREE.findtext("booktitle/booktitlealt") or ""
shortdesc = MAP_TREE.findtext("frontmatter/bookabstract/shortdesc") or ""
revision = MAP_TREE.findtext("frontmatter/bookabstract/p") or ""
toc_title = MAP_TREE.find(".//toc").get("navtitle")

COVER = (f'<header class="cover"><p class="main-title">{esc(book_title)}</p>'
         f'<p class="sub-title">{esc(book_sub)}</p>'
         f'<p class="shortdesc">{esc(shortdesc)}</p>'
         f'<p class="revision">{esc(revision)}</p></header>')
TOC = f'<nav class="toc"><h2>{esc(toc_title)}</h2>{toc_list(MAP_TREE)}</nav>'
BODY = "\n".join(sections(MAP_TREE, 0, []))
DOC = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"/>"
       f"<title>{esc(book_title)} {esc(book_sub)}</title><style>{CSS}</style></head><body>\n"
       f"{COVER}\n{TOC}\n<main>\n{BODY}\n</main>\n</body></html>\n")
(HTML / "document.html").write_text(DOC, encoding="utf-8")

# ---------------------------------------------------------------- summary
print("topics:", len(topics))
print("chapters (H1):", len(chapters))
print("H2 topics:", sum(len(c["children"]) for c in chapters))
print("tables:", table_count)
print("images:", image_names)
print("footnotes referenced:", fn_seen)
print("wrote", HTML / "document.html")
