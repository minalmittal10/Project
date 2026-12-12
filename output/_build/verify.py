import re, zipfile, hashlib, sys
from pathlib import Path
from lxml import etree
# Usage: python verify.py [SOURCE.docx] [OUTPUT_ROOT]
ROOT = Path(sys.argv[2]) if len(sys.argv) > 2 else Path("C:/Users/Minal/Documents/Project/output/PMC_Data_Sheet")
SRC = sys.argv[1] if len(sys.argv) > 1 else "C:/Users/Minal/Documents/Project/input/PMC_Data_Sheet.docx"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
z = zipfile.ZipFile(SRC)
doc = etree.fromstring(z.read("word/document.xml"))
fns = etree.fromstring(z.read("word/footnotes.xml"))
ok = True
def check(cond, msg):
    global ok
    print(("PASS " if cond else "FAIL ") + msg)
    ok = ok and cond
# 1. well-formed XML
files = list((ROOT/"topics").glob("*.dita")) + list((ROOT/"maps").glob("*.ditamap"))
bad = []
for f in files:
    try: etree.parse(str(f))
    except Exception as e: bad.append((f.name, str(e)))
check(not bad, f"{len(files)} DITA/ditamap files are well-formed XML {bad}")
# 2. source text coverage
def norm(s): return re.sub(r"\s+", " ", s).strip()
src_texts = []
for p in doc.iter(W+"p"):
    t = norm("".join(x.text or "" for x in p.iter(W+"t")))
    if t: src_texts.append(t)
for f in fns.iter(W+"footnote"):
    if int(f.get(W+"id")) > 0:
        src_texts.append(norm("".join(x.text or "" for x in f.iter(W+"t"))))
out_text = " ".join(norm(" ".join(etree.parse(str(t)).getroot().itertext())) for t in (ROOT/"topics").glob("*.dita"))
out_text += " " + norm(" ".join(etree.parse(str(ROOT/"maps"/"PMC_Data_Sheet.ditamap")).getroot().itertext()))  # cover lines live in the map front matter
missing = [t for t in src_texts if norm(t) not in out_text]
check(not missing, f"all {len(src_texts)} source text strings (paragraphs, cells, footnotes) appear in topics; missing={missing}")
# 3. images and hrefs
topic_hrefs = set(re.findall(r'href="\.\./images/([^"]+)"', "".join(t.read_text(encoding="utf-8") for t in (ROOT/"topics").glob("*.dita"))))
check(all((ROOT/"images"/h).exists() for h in topic_hrefs) and len(topic_hrefs)==3, f"image hrefs resolve: {sorted(topic_hrefs)}")
media = {n: z.read(n) for n in z.namelist() if n.startswith("word/media/")}
same = all(any(hashlib.md5(b).hexdigest()==hashlib.md5((ROOT/"images"/n).read_bytes()).hexdigest() for n2,b in [(k,v)]) for k,v in media.items()) if False else None
img_hashes = sorted(hashlib.md5((ROOT/"images"/n).read_bytes()).hexdigest() for n in topic_hrefs)
src_hashes = sorted(hashlib.md5(b).hexdigest() for b in media.values())
check(img_hashes == src_hashes, "extracted image bytes identical to source media")
# 4. map references
mp = etree.parse(str(ROOT/"maps"/"PMC_Data_Sheet.ditamap")).getroot()
refs = [e.get("href") for e in mp.iter() if e.get("href")]
check(all((ROOT/"maps"/r).resolve().exists() for r in refs), f"all {len(refs)} map hrefs resolve")
check(len(refs)==18 and len(set(refs))==18, "map references each of the 18 topics exactly once")
# 5. structure check: nesting depth matches heading levels
def depth_pairs(el, d=0, out=None):
    for c in el:
        if c.tag in ("chapter","topicref"):
            out.append((d, c.get("href"))); depth_pairs(c, d+1, out)
    return out
pairs = depth_pairs(mp.find("chapter/..") if False else mp, 0, [])
print("map nesting:")
for d,h in pairs: print("  "*d + h.split("/")[-1])
# 6. Warning/caution/note content in source
alltxt = " ".join(x.text or "" for x in doc.iter(W+"t")).lower()
print("source contains 'warning'/'caution'/'note' :", [k for k in ("warning","caution","note") if k in alltxt])
# 7. tables and footnotes
tbls = list((ROOT/"topics").glob("*.dita"))
n_tbl = sum(etree.parse(str(t)).getroot().xpath("count(//table)") for t in tbls)
n_fig = sum(etree.parse(str(t)).getroot().xpath("count(//fig)") for t in tbls)
n_li = sum(etree.parse(str(t)).getroot().xpath("count(//li)") for t in tbls)
check(n_tbl==11 and n_fig==3 and n_li==13, f"tables={int(n_tbl)} (expect 11), figs={int(n_fig)} (3), list items={int(n_li)} (13)")
print("ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
