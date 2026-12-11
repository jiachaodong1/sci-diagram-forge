"""Material intake: inventory /input, parse text, tables, PDF, DOCX, XLSX, PPTX.

Produces ``materials.json`` (machine-readable, with source spans) and
``materials_digest.md`` (compact, agent-readable, spans have stable ids).
Source spans are the backbone of traceability: every scientific element in a
figure must point at one of them.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from sd_util import (contains_label, ensure_dir, json_dump, json_load, norm_text,
                     read_text, sha256_file, utcnow, write_text)

TEXT_EXT = {".txt", ".md", ".markdown", ".rst", ".tex", ".log", ".yaml", ".yml", ".xml", ".html", ".htm"}
TABLE_EXT = {".csv", ".tsv", ".tab", ".psv"}
DOC_EXT = {".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"}
IMG_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif", ".svg"}
DIAGRAM_EXT = {".svg", ".drawio", ".pptx", ".ppt"}

RELATION_CUES = [
    "activat", "inhibit", "repress", "suppress", "promot", "induc", "upregulat",
    "downregulat", "enhanc", "reduc", "decreas", "increas", "blocks", "binds",
    "interact", "phosphorylat", "translocat", "transport", "convert", "metabol",
    "upstream", "downstream", "requir", "drives", "mediates", "regulates",
    "促进", "激活", "抑制", "下调", "上调", "增强", "诱导", "结合", "转运",
    "转化", "调控", "介导", "依赖",
]
CAPTION_RE = re.compile(r"^\s*(fig(?:ure)?\.?\s*\d+|图\s*\d+|scheme\s*\d+|table\s*\d+)", re.I)

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "of", "in", "on", "at", "to", "for",
    "with", "by", "from", "as", "is", "are", "was", "were", "be", "been", "being",
    "this", "that", "these", "those", "we", "our", "it", "its", "their", "they",
    "can", "may", "might", "could", "which", "who", "whom", "whose", "not", "no",
    "than", "then", "also", "via", "using", "used", "use", "such", "into", "within",
    "after", "before", "during", "between", "under", "over", "more", "less",
    "however", "therefore", "thus", "here", "there", "all", "both", "each", "other",
    "data", "results", "figure", "fig", "table", "supplementary", "method", "methods",
    "shown", "shows", "show", "observed", "indicated", "respectively", "whereas",
    "article", "study", "studies", "analysis", "sample", "samples", "value", "values",
    "group", "groups", "control", "controls", "day", "days", "time", "times",
}


# --------------------------------------------------------------------------
# case.json helpers
# --------------------------------------------------------------------------

def deep_find(obj, names):
    """Yield (key, value) for any matching key anywhere in a nested object."""
    names = {n.lower() for n in names}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in names:
                yield k, v
            yield from deep_find(v, names)
    elif isinstance(obj, list):
        for v in obj:
            yield from deep_find(v, names)


def first_value(obj, names, default=None):
    for _k, v in deep_find(obj, names):
        if v is not None:
            return v
    return default


def case_identity(case: dict) -> dict:
    cid = first_value(case, ["case_id", "caseId", "id", "task_id", "instance_id"], None)
    title = first_value(case, ["title", "name", "short_title"], None)
    workorder = first_value(case, ["work_order", "workorder", "task", "request", "instruction"], None)
    task_type = first_value(case, ["task_type", "type", "drawing_type", "figure_type"], None)
    return {"case_id": str(cid) if cid is not None else None,
            "title": title, "workorder": workorder, "task_type": task_type}


def extract_output_contract(case: dict):
    """Return (raw_contract, normalized list of required output descriptors)."""
    raw = first_value(case, ["output_contract", "outputContract", "outputs_contract"], None)
    if raw is None:
        raw = first_value(case, ["required_outputs", "deliverables", "expected_outputs"], None)
    norm = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            desc = {"field": k, "value": v}
            fmt = None
            if isinstance(v, dict):
                fmt = v.get("format") or v.get("type") or v.get("kind")
                desc["format"] = fmt
                desc["description"] = v.get("description") or v.get("desc")
                desc["required"] = v.get("required", True)
            else:
                desc["required"] = True
                s = str(v).lower()
                for f in ("svg", "pdf", "png", "tiff", "json", "md", "pptx"):
                    if f in s:
                        fmt = f
                        break
                desc["format"] = fmt
            norm.append(desc)
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                norm.append({"field": item, "format": None, "required": True})
            elif isinstance(item, dict):
                norm.append({"field": item.get("name") or item.get("field") or item.get("path") or "artifact",
                             "format": item.get("format") or item.get("type"),
                             "description": item.get("description"),
                             "required": item.get("required", True)})
    elif isinstance(raw, str):
        norm.append({"field": raw, "format": None, "required": True})
    return raw, norm


def _item_path(item):
    if isinstance(item, str):
        return item, {}
    if isinstance(item, dict):
        for k in ("path", "file", "file_path", "filename", "name", "source", "location", "uri"):
            if isinstance(item.get(k), str) and item.get(k):
                return item[k], item
    return None, {}


def collect_material_refs(case: dict, input_dir: Path):
    """Find file references in case.json; also scan input_dir for extra files."""
    refs = []
    seen = set()
    media_keys = ["materials", "sources", "source_files", "input_files", "files",
                  "attachments", "documents", "resources", "data_files", "inputs",
                  "primary_sources", "figure_sources"]
    for _k, v in deep_find(case, media_keys):
        items = v if isinstance(v, list) else [v]
        for item in items:
            p, meta = _item_path(item)
            if not p or p.startswith(("http://", "https://")):
                continue
            cand = Path(p)
            if not cand.is_absolute():
                cand = (input_dir / p).resolve()
            if cand.exists() and cand.is_file():
                key = str(cand)
                if key not in seen:
                    seen.add(key)
                    refs.append({"path": cand, "meta": meta or {}})
    # Directory scan (skip case.json / task.md and hidden files).
    skip = {"case.json", "task.md", "instructions.md"}
    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.name.startswith(".") or p.name.lower() in skip:
            continue
        if str(p.resolve()) in seen:
            continue
        # Skip our own outputs if intake is pointed at a tree containing them.
        if "/app/output" in str(p) or "/work/" in str(p):
            continue
        seen.add(str(p.resolve()))
        refs.append({"path": p.resolve(), "meta": {}})
    return refs


def classify(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in TABLE_EXT:
        return "table"
    if ext == ".pdf":
        return "pdf"
    if ext in (".docx", ".doc"):
        return "docx"
    if ext in (".xlsx", ".xls"):
        return "xlsx"
    if ext in (".pptx", ".ppt"):
        return "pptx"
    if ext in (".svg",):
        return "svg"
    if ext == ".drawio":
        return "drawio"
    if ext in IMG_EXT:
        return "image"
    if ext in TEXT_EXT or ext == "":
        return "text"
    if ext == ".json":
        return "json"
    return "other"


def role_of(meta: dict, path: Path, case: dict) -> str:
    for k in ("role", "purpose", "description", "caption", "kind", "type"):
        if isinstance(meta.get(k), str) and meta[k].strip():
            return meta[k].strip()
    # Look for a material entry in the case that mentions this filename.
    try:
        txt = json.dumps(case, ensure_ascii=False)
        if path.name in txt:
            for _k, v in deep_find(case, ["materials", "sources", "files", "inputs", "documents"]):
                for item in (v if isinstance(v, list) else [v]):
                    p, m = _item_path(item)
                    if p and Path(p).name == path.name:
                        for k in ("role", "description", "purpose"):
                            if isinstance(m.get(k), str):
                                return m[k].strip()
    except Exception:
        pass
    return "material"


# --------------------------------------------------------------------------
# Sentence splitting and spans
# --------------------------------------------------------------------------

_ABBREV = re.compile(r"(?:\b(?:e\.g|i\.e|vs\.?|fig|figs|eq|eqs|no|approx|ca|cf|al|etc|ref|refs|resp|dr|prof)\.?)$", re.I)


def split_sentences(paragraph: str):
    """Split English/Chinese prose into sentences, preserving punctuation."""
    paragraph = norm_text(paragraph)
    if not paragraph:
        return []
    out, buf = [], ""
    i = 0
    n = len(paragraph)
    while i < n:
        ch = paragraph[i]
        buf += ch
        if ch in "。！？":
            out.append(buf.strip())
            buf = ""
        elif ch in ".!?;":
            if ch == "." and i > 0 and i + 1 < n and paragraph[i + 1].isdigit():
                pass  # decimal
            elif ch == "." and _ABBREV.search(buf):
                pass
            else:
                nxt = paragraph[i + 1] if i + 1 < n else ""
                if nxt in ("", " ") or ch != ".":
                    out.append(buf.strip())
                    buf = ""
        i += 1
    if buf.strip():
        out.append(buf.strip())
    return [s for s in out if s]


class SpanBuilder:
    def __init__(self):
        self.spans: list[dict] = []
        self.doc_texts: dict[str, list[str]] = {}

    def add(self, rel: str, locator: str, text: str, page=None, kind="sentence", extra=None):
        text = norm_text(text)
        if not text:
            return None
        sid = "S%04d" % (len(self.spans) + 1)
        span = {"id": sid, "file": rel, "locator": locator, "text": text, "kind": kind}
        if page is not None:
            span["page"] = page
        if extra:
            span.update(extra)
        self.spans.append(span)
        return sid


# --------------------------------------------------------------------------
# Parsers
# --------------------------------------------------------------------------

def parse_pdf(path: Path, rel: str, spans: SpanBuilder):
    doc = {"rel": rel, "kind": "pdf", "pages": 0, "text": "", "spans": []}
    try:
        import pymupdf as fitz  # type: ignore
    except Exception:
        try:
            import fitz  # type: ignore
        except Exception:
            fitz = None
    if fitz is not None:
        try:
            pdf = fitz.open(str(path))
            doc["pages"] = pdf.page_count
            page_texts = []
            for pno, page in enumerate(pdf):
                ptext = page.get_text("text")
                page_texts.append(ptext)
                blocks = page.get_text("blocks")
                bidx = 0
                for block in blocks:
                    btext = norm_text(block[4] if len(block) > 4 else "")
                    if not btext:
                        continue
                    bidx += 1
                    for si, sent in enumerate(split_sentences(btext), 1):
                        sid = spans.add(rel, f"p{pno+1}:b{bidx}:s{si}", sent, page=pno + 1)
                        if sid:
                            doc["spans"].append(sid)
            doc["text"] = "\n".join(page_texts)
            # Figure captions
            doc["figures"] = []
            for span in spans.spans:
                if span["file"] == rel and CAPTION_RE.match(span["text"]):
                    doc["figures"].append({"caption_span": span["id"], "page": span.get("page"),
                                           "caption": span["text"][:400]})
            pdf.close()
            doc["parse_status"] = "ok" if doc["spans"] else "no_text"
            return doc
        except Exception as exc:
            doc["parse_error"] = f"{type(exc).__name__}: {exc}"
    # pdftotext fallback
    from sd_util import which, run as _run

    exe = which("pdftotext")
    if exe:
        r = _run([exe, "-layout", str(path), "-"], timeout=120)
        if r.returncode == 0 and r.stdout.strip():
            doc["text"] = r.stdout
            pages = r.stdout.split("\f")
            doc["pages"] = len([p for p in pages if p.strip()])
            for pno, ptext in enumerate(pages, 1):
                for si, sent in enumerate(split_sentences(ptext), 1):
                    sid = spans.add(rel, f"p{pno}:s{si}", sent, page=pno)
                    if sid:
                        doc["spans"].append(sid)
            doc["parse_status"] = "ok_cli"
            return doc
    doc["parse_status"] = "failed"
    return doc


def _ocr_image_file(img_path: Path) -> str | None:
    from sd_util import which, run as _run

    exe = which("tesseract")
    if not exe:
        return None
    r = _run([exe, str(img_path), "stdout", "-l", "eng"], timeout=120)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout
    return None


def _ocr_pdf(path: Path) -> list[str]:
    """Render pages and OCR them when tesseract is available."""
    from sd_util import which

    if not which("tesseract"):
        return []
    try:
        import pymupdf as fitz
    except Exception:
        try:
            import fitz  # type: ignore
        except Exception:
            return []
    pages = []
    try:
        pdf = fitz.open(str(path))
        for page in pdf:
            pix = page.get_pixmap(dpi=200)
            tmp = Path(str(path) + f".ocr{page.number}.png")
            pix.save(str(tmp))
            txt = _ocr_image_file(tmp)
            try:
                tmp.unlink()
            except Exception:
                pass
            pages.append(txt or "")
        pdf.close()
    except Exception:
        return []
    return pages


def parse_ocr_pdf(path: Path, rel: str, spans: SpanBuilder):
    """Fallback for scanned PDFs: OCR text into citable page spans."""
    pages = _ocr_pdf(path)
    if not pages:
        return None
    doc = {"rel": rel, "kind": "pdf_ocr", "pages": len(pages), "text": "", "spans": [],
           "parse_status": "ok_ocr"}
    texts = []
    for pno, ptext in enumerate(pages, 1):
        texts.append(ptext)
        for si, sent in enumerate(split_sentences(ptext), 1):
            sid = spans.add(rel, f"p{pno}:ocr:s{si}", sent, page=pno)
            if sid:
                doc["spans"].append(sid)
    doc["text"] = "\n".join(texts)
    doc["figures"] = []
    for span in spans.spans:
        if span["file"] == rel and CAPTION_RE.match(span["text"]):
            doc["figures"].append({"caption_span": span["id"], "page": span.get("page"),
                                   "caption": span["text"][:400]})
    return doc


def parse_image_ocr(path: Path, rel: str, spans: SpanBuilder):
    txt = _ocr_image_file(path)
    if not txt:
        return None
    doc = {"rel": rel, "kind": "image_ocr", "text": txt, "spans": [], "parse_status": "ok_ocr"}
    for si, sent in enumerate(split_sentences(txt), 1):
        sid = spans.add(rel, f"ocr:s{si}", sent)
        if sid:
            doc["spans"].append(sid)
    return doc


def parse_docx(path: Path, rel: str, spans: SpanBuilder):
    doc = {"rel": rel, "kind": "docx", "text": "", "spans": []}
    paras: list[str] = []
    tables = []
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("word/document.xml")
        root = ET.fromstring(xml)
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        body = root.find("w:body", ns)
        if body is None:
            doc["parse_status"] = "empty"
            return doc
        for el in body:
            tag = el.tag.split("}")[-1]
            if tag == "p":
                txt = "".join(t.text or "" for t in el.iter(f"{{{ns['w']}}}t"))
                if txt.strip():
                    paras.append(norm_text(txt))
            elif tag == "tbl":
                rows = []
                for tr in el.findall("w:tr", ns):
                    cells = []
                    for tc in tr.findall("w:tc", ns):
                        cells.append(norm_text("".join(t.text or "" for t in tc.iter(f"{{{ns['w']}}}t"))))
                    if any(cells):
                        rows.append(cells)
                if rows:
                    tables.append(rows)
        doc["text"] = "\n".join(paras)
        for i, p in enumerate(paras, 1):
            for si, sent in enumerate(split_sentences(p), 1):
                sid = spans.add(rel, f"para{i}:s{si}", sent)
                if sid:
                    doc["spans"].append(sid)
        doc["_tables"] = tables
        doc["parse_status"] = "ok"
    except Exception as exc:
        doc["parse_status"] = "failed"
        doc["parse_error"] = f"{type(exc).__name__}: {exc}"
    return doc


def _xlsx_sheet_rows(z: zipfile.ZipFile, target: str):
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        for si in root.findall("m:si", ns):
            shared.append("".join(t.text or "" for t in si.iter(f"{{{ns['m']}}}t")))
    rows_out = []
    root = ET.fromstring(z.read(target))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    for row in root.iter(f"{{{ns['m']}}}row"):
        cells = {}
        for c in row.findall("m:c", ns):
            ref = c.get("r") or ""
            col_letters = re.match(r"([A-Z]+)", ref)
            if not col_letters:
                continue
            col = 0
            for ch in col_letters.group(1):
                col = col * 26 + (ord(ch) - 64)
            col -= 1
            t = c.get("t")
            v = c.find("m:v", ns)
            val = v.text if v is not None else None
            if t == "s" and val is not None:
                try:
                    val = shared[int(val)]
                except Exception:
                    pass
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{{{ns['m']}}}t"))
            elif t == "b" and val is not None:
                val = "TRUE" if val == "1" else "FALSE"
            cells[col] = val if val is not None else ""
        if cells:
            width = max(cells) + 1
            rows_out.append([cells.get(i, "") for i in range(width)])
    return rows_out


def parse_xlsx(path: Path, rel: str, spans: SpanBuilder):
    doc = {"rel": rel, "kind": "xlsx", "text": "", "spans": [], "tables": []}
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            workbook = ET.fromstring(z.read("xl/workbook.xml"))
            ns_m = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
            ns_r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
            rels = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rroot = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                for rel_el in rroot:
                    rels[rel_el.get("Id")] = rel_el.get("Target")
            for sheet in workbook.iter(f"{{{ns_m}}}sheet"):
                sname = sheet.get("name") or "Sheet"
                rid = sheet.get(f"{{{ns_r}}}id")
                target = rels.get(rid, "")
                target = target.lstrip("/")
                if not target.startswith("xl/"):
                    target = "xl/" + target
                if target not in names:
                    continue
                rows = _xlsx_sheet_rows(z, target)
                if rows:
                    doc["tables"].append({"sheet": sname, "rows": rows})
        doc["parse_status"] = "ok" if doc["tables"] else "empty"
    except Exception as exc:
        doc["parse_status"] = "failed"
        doc["parse_error"] = f"{type(exc).__name__}: {exc}"
    return doc


def parse_pptx(path: Path, rel: str, spans: SpanBuilder):
    doc = {"rel": rel, "kind": "pptx", "text": "", "spans": []}
    try:
        with zipfile.ZipFile(path) as z:
            slide_names = sorted([n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)],
                                 key=lambda n: int(re.search(r"(\d+)", n).group(1)))
            texts = []
            for sno, name in enumerate(slide_names, 1):
                root = ET.fromstring(z.read(name))
                a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
                lines = ["".join(t.text or "" for t in p.iter(f"{{{a_ns}}}t")) for p in root.iter(f"{{{a_ns}}}p")]
                for li, line in enumerate([x for x in lines if x.strip()], 1):
                    for si, sent in enumerate(split_sentences(line), 1):
                        sid = spans.add(rel, f"slide{sno}:line{li}:s{si}", sent)
                        if sid:
                            doc["spans"].append(sid)
                    texts.append(norm_text(line))
            doc["text"] = "\n".join(texts)
        doc["parse_status"] = "ok" if doc["spans"] else "empty"
    except Exception as exc:
        doc["parse_status"] = "failed"
        doc["parse_error"] = f"{type(exc).__name__}: {exc}"
    return doc


UNIT_BASE = {
    "mm", "cm", "m", "nm", "um", "µm", "μm", "ml", "l", "ul", "µl", "μl",
    "ng", "µg", "μg", "ug", "mg", "g", "kg", "pg", "fg", "mol", "mmol",
    "µmol", "μmol", "umol", "nmol", "pmol", "h", "hr", "hrs", "min", "mins",
    "s", "sec", "secs", "ms", "day", "days", "d", "week", "weeks", "wk",
    "fold", "pct", "percent", "c", "k", "au", "rfu", "od", "rpm", "v", "mv",
    "a", "ma", "w", "mw", "hz", "khz", "mhz", "pa", "kpa", "mpa", "bar",
    "mbar", "psi", "mm3", "cm3", "m3", "mm2", "cm2", "mm2", "l2", "x",
}
UNIT_TOKENS_EXTRA = {"count", "counts", "number", "index"}


def _valid_unit_expr(expr: str) -> bool:
    toks = expr.split("_")
    if not toks:
        return False
    for i, t in enumerate(toks):
        if not re.fullmatch(r"[A-Za-zµμ]+[0-9]*", t):
            return False
        low = t.lower()
        if low in UNIT_TOKENS_EXTRA:
            continue
        base = re.sub(r"[0-9]+$", "", low)
        if base not in UNIT_BASE and low not in UNIT_BASE:
            return False
    return toks[0].lower() in UNIT_BASE or toks[0].lower() in UNIT_TOKENS_EXTRA


def _split_header_unit(name: str):
    raw = norm_text(name)
    unit = None
    label = raw
    m = re.match(r"^(.*?)[\s]*[\(\[\{]([^)\]\}]{1,24})[\)\]\}]\s*$", raw)
    if m and m.group(1).strip():
        label, unit = m.group(1).strip(), m.group(2).strip()
    else:
        m = re.match(r"^(.*?)\s*[,;]\s*(unit|units)\s*[:=]\s*(.+)$", raw, re.I)
        if m:
            label, unit = m.group(1).strip(), m.group(3).strip()
        else:
            parts = raw.split("_")
            for i in range(1, len(parts)):
                expr = "_".join(parts[i:])
                if _valid_unit_expr(expr):
                    label = " ".join(parts[:i]).strip()
                    unit = "/".join(parts[i:]) if len(parts) - i >= 2 else expr
                    break
    return label, unit


def make_table(rel: str, rows: list[list], sheet: str | None, spans: SpanBuilder,
               tid: str, source_note: str | None = None):
    rows = [[("" if c is None else norm_text(str(c))) for c in row] for row in rows]
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if not rows:
        return None
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    header = rows[0]
    seen = {}
    cols = []
    for i, h in enumerate(header):
        h = h.strip() or f"column_{i+1}"
        if h in seen:
            seen[h] += 1
            h = f"{h}_{seen[h]}"
        else:
            seen[h] = 1
        label, unit = _split_header_unit(h)
        cols.append({"name": h, "label": label, "unit": unit})
    body = rows[1:]
    if not body:
        body = [["" for _ in cols]]
    for i, c in enumerate(cols):
        vals = [r[i] for r in body]
        numeric = 0
        for v in vals:
            from sd_util import parse_number

            if parse_number(v) is not None:
                numeric += 1
        nonempty = sum(1 for v in vals if v != "")
        c["numeric"] = bool(nonempty) and numeric / max(1, nonempty) >= 0.8
        c["n_nonempty"] = nonempty
    table = {"id": tid, "file": rel, "sheet": sheet, "columns": cols,
             "rows": body, "n_rows": len(body), "n_cols": len(cols)}
    if source_note:
        table["note"] = source_note
    # Register a compact locator span for the table as a whole.
    sid = spans.add(rel, f"{tid}" + (f":{sheet}" if sheet else ""),
                    f"Table {tid}: " + " | ".join(c["name"] for c in cols) +
                    (f" ({len(body)} data rows)" if body else ""), kind="table")
    table["span"] = sid
    return table


def parse_table_file(path: Path, rel: str, spans: SpanBuilder, tid: str):
    ext = path.suffix.lower()
    raw = read_text(path)
    if ext == ".json":
        try:
            data = json.loads(raw)
        except Exception:
            return None
        rows = []
        if isinstance(data, list) and data and isinstance(data[0], dict):
            keys = list(dict.fromkeys(k for d in data for k in d))
            rows = [keys] + [[d.get(k, "") for k in keys] for d in data]
        elif isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    keys = list(dict.fromkeys(kk for d in v for kk in d))
                    rows = [keys] + [[d.get(kk, "") for kk in keys] for d in v]
                    break
                if isinstance(v, list) and v and not isinstance(v[0], (dict, list)):
                    rows = [["value"]] + [[x] for x in v]
                    break
        if not rows:
            return None
        return make_table(rel, rows, None, spans, tid)
    delimiter = "\t" if ext in (".tsv", ".tab") else ("," if ext == ".csv" else None)
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(raw[:4096], delimiters=",\t;|").delimiter
        except Exception:
            delimiter = ","
    rows = list(csv.reader(io.StringIO(raw), delimiter=delimiter))
    return make_table(rel, rows, None, spans, tid)


def parse_text_doc(path: Path, rel: str, spans: SpanBuilder):
    txt = read_text(path)
    doc = {"rel": rel, "kind": "text", "text": txt, "spans": []}
    if path.suffix.lower() in (".html", ".htm"):
        try:
            from lxml import html as lhtml

            tree = lhtml.fromstring(txt)
            parts = []
            for el in tree.iter():
                if el.tag in ("p", "h1", "h2", "h3", "h4", "li", "td", "th", "caption"):
                    t = norm_text(el.text_content())
                    if t:
                        parts.append(t)
            txt = "\n".join(parts) if parts else txt
        except Exception:
            txt = re.sub(r"<[^>]+>", " ", txt)
    paragraphs = [norm_text(p) for p in re.split(r"\n\s*\n|\r\n\s*\r\n", txt) if norm_text(p)]
    if len(paragraphs) <= 1:
        paragraphs = [norm_text(p) for p in txt.splitlines() if norm_text(p)]
    for i, p in enumerate(paragraphs, 1):
        for si, sent in enumerate(split_sentences(p), 1):
            sid = spans.add(rel, f"para{i}:s{si}", sent)
            if sid:
                doc["spans"].append(sid)
    doc["text"] = txt
    doc["parse_status"] = "ok" if doc["spans"] else "empty"
    return doc


def parse_svg(path: Path, rel: str):
    """Extract an editable SVG's texts and basic geometry for edit/import tasks."""
    info = {"rel": rel, "kind": "svg", "texts": [], "nodes": [], "edges": [], "parse_status": "ok"}
    try:
        from lxml import etree

        tree = etree.parse(str(path))
        root = tree.getroot()
        ns = {"s": "http://www.w3.org/2000/svg"}
        for el in root.iter():
            tag = etree.QName(el).localname if isinstance(el.tag, str) else ""
            if tag == "text":
                txt = "".join(el.itertext()).strip()
                if not txt:
                    continue
                info["texts"].append({"id": el.get("id"), "text": norm_text(txt),
                                      "x": el.get("x"), "y": el.get("y"),
                                      "font_size": el.get("font-size")})
            elif tag == "rect":
                info["nodes"].append({"id": el.get("id"), "x": el.get("x"), "y": el.get("y"),
                                      "w": el.get("width"), "h": el.get("height"),
                                      "fill": el.get("fill"), "stroke": el.get("stroke")})
        info["n_text"] = len(info["texts"])
        info["n_rect"] = len(info["nodes"])
        info["has_ids"] = sum(1 for t in info["texts"] if t["id"])
    except Exception as exc:
        info["parse_status"] = "failed"
        info["parse_error"] = f"{type(exc).__name__}: {exc}"
    return info


# --------------------------------------------------------------------------
# Main intake
# --------------------------------------------------------------------------

def _case_constraints(case: dict) -> dict:
    out = {}
    mapping = {
        "width_mm": ["width_mm", "figure_width_mm", "canvas_width_mm", "width"],
        "height_mm": ["height_mm", "figure_height_mm", "canvas_height_mm", "height"],
        "dpi": ["dpi", "resolution_dpi", "output_dpi", "resolution"],
        "font_family": ["font_family", "font", "typeface"],
        "palette": ["palette", "color_palette", "colours", "colors"],
        "direction": ["direction", "layout_direction", "orientation"],
        "journal": ["journal", "target_journal", "template"],
        "formats": ["formats", "output_formats", "export_formats"],
        "language": ["language", "lang"],
        "max_font_pt": ["max_font_pt", "font_size_pt"],
        "min_font_pt": ["min_font_pt"],
        "line_width_pt": ["line_width_pt", "stroke_pt"],
        "color_mode": ["color_mode", "colorspace", "color_space"],
    }
    for field, names in mapping.items():
        v = first_value(case, names)
        if v is not None and not isinstance(v, (dict, list)):
            out[field] = v
        elif isinstance(v, list) and field in ("formats", "palette"):
            out[field] = v
    return out


def _iter_inline_texts(obj, parent_key=""):
    """Yield plausible inline material strings from case.json."""
    keys = {"content", "text", "body", "material_text", "source_text", "manuscript"}
    if isinstance(obj, dict):
        for k, v in obj.items():
            kl = str(k).lower()
            if kl in keys and isinstance(v, str) and len(v.strip()) >= 40:
                yield k, v
            else:
                yield from _iter_inline_texts(v, kl)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iter_inline_texts(v, parent_key)


def run_intake(input_dir: str, out_dir: str, case_path: str | None = None) -> dict:
    input_dir = Path(input_dir).resolve()
    out = ensure_dir(out_dir)
    case_path = Path(case_path).resolve() if case_path else (input_dir / "case.json")
    case = json_load(case_path, {}) or {}
    task_md_path = input_dir / "task.md"
    task_md = read_text(task_md_path) if task_md_path.exists() else ""

    identity = case_identity(case)
    raw_contract, contract = extract_output_contract(case)
    constraints = _case_constraints(case)

    spans = SpanBuilder()
    documents, tables, files, figures, notes = [], [], [], [], []
    tidx = 0

    refs = collect_material_refs(case, input_dir)
    for ref in refs:
        path: Path = ref["path"]
        rel = str(path.relative_to(input_dir)) if str(path).startswith(str(input_dir)) else path.name
        kind = classify(path)
        role = role_of(ref["meta"], path, case)
        entry = {"rel": rel, "path": str(path), "kind": kind, "role": role,
                 "bytes": path.stat().st_size, "sha256": sha256_file(path)}
        try:
            if kind == "pdf":
                doc = parse_pdf(path, rel, spans)
                if doc.get("parse_status") == "no_text":
                    ocr_doc = parse_ocr_pdf(path, rel, spans)
                    if ocr_doc is not None:
                        doc = ocr_doc
                        notes.append({"level": "warn", "code": "OCR_USED",
                                      "message": f"{rel} had no text layer; OCR text was used. "
                                                 f"Verify OCR labels against the page image."})
                documents.append(doc)
                entry["parse_status"] = doc.get("parse_status")
                for f in doc.get("figures", []):
                    figures.append({"file": rel, **f})
            elif kind == "docx":
                doc = parse_docx(path, rel, spans)
                documents.append(doc)
                entry["parse_status"] = doc.get("parse_status")
                for ti, rows in enumerate(doc.get("_tables", [])):
                    tidx += 1
                    t = make_table(rel, rows, f"table{ti+1}", spans, f"T{tidx}")
                    if t:
                        tables.append(t)
                doc.pop("_tables", None)
            elif kind == "xlsx":
                doc = parse_xlsx(path, rel, spans)
                documents.append({k: v for k, v in doc.items() if k != "tables"})
                entry["parse_status"] = doc.get("parse_status")
                for sh in doc.get("tables", []):
                    tidx += 1
                    t = make_table(rel, sh["rows"], sh["sheet"], spans, f"T{tidx}")
                    if t:
                        tables.append(t)
            elif kind == "pptx":
                doc = parse_pptx(path, rel, spans)
                documents.append(doc)
                entry["parse_status"] = doc.get("parse_status")
            elif kind == "table":
                tidx += 1
                t = parse_table_file(path, rel, spans, f"T{tidx}")
                if t:
                    tables.append(t)
                    entry["parse_status"] = "ok"
                else:
                    entry["parse_status"] = "no_table"
            elif kind == "json":
                tidx += 1
                t = parse_table_file(path, rel, spans, f"T{tidx}")
                if t:
                    tables.append(t)
                    entry["parse_status"] = "ok_table"
                else:
                    doc = parse_text_doc(path, rel, spans)
                    documents.append(doc)
                    entry["parse_status"] = doc.get("parse_status")
            elif kind == "svg":
                info = parse_svg(path, rel)
                entry["parse_status"] = info.get("parse_status")
                entry["svg_info"] = {k: info[k] for k in ("n_text", "n_rect", "has_ids") if k in info}
                # Make SVG text citable.
                for i, t in enumerate(info.get("texts", []), 1):
                    sid = spans.add(rel, f"text{i}" + (f"#{t['id']}" if t.get("id") else ""),
                                    t["text"], kind="svg_text")
                    if sid and "span_id" not in t:
                        t["span_id"] = sid
                figures.append({"file": rel, "svg_info": info})
            elif kind == "image":
                ocr_doc = parse_image_ocr(path, rel, spans)
                if ocr_doc is not None:
                    documents.append(ocr_doc)
                    entry["parse_status"] = "ok_ocr"
                    notes.append({"level": "warn", "code": "OCR_USED",
                                  "message": f"{rel} was read by OCR; verify labels against the image."})
                else:
                    entry["parse_status"] = "recorded"
                    notes.append({"level": "warn", "code": "IMAGE_NOT_PARSED",
                                  "message": f"Image {rel} was inventoried; OCR was unavailable "
                                             f"(install tesseract) so it is visual reference only."})
            else:
                doc = parse_text_doc(path, rel, spans)
                documents.append(doc)
                entry["parse_status"] = doc.get("parse_status")
        except Exception as exc:
            entry["parse_status"] = "failed"
            entry["parse_error"] = f"{type(exc).__name__}: {exc}"
            notes.append({"level": "error", "code": "PARSE_FAILED",
                          "message": f"Could not parse {rel}: {exc}"})
        files.append(entry)

    # Inline material embedded in case.json (no file path).
    try:
        inline_items = list(_iter_inline_texts(case))
    except Exception:
        inline_items = []
    for idx, (_k, text) in enumerate(inline_items, 1):
        rel = f"inline:case.json#{idx}"
        doc = {"rel": rel, "kind": "inline_text", "text": text, "spans": [],
               "parse_status": "ok"}
        for pi, para in enumerate([x for x in re.split(r"\n\s*\n|\r\n\s*\r\n", text) if x.strip()], 1):
            for si, sent in enumerate(split_sentences(para), 1):
                sid = spans.add(rel, f"inline{idx}:para{pi}:s{si}", sent)
                if sid:
                    doc["spans"].append(sid)
        documents.append(doc)
        files.append({"rel": rel, "path": None, "kind": "inline", "role": "inline case material",
                      "bytes": len(text.encode("utf-8")), "sha256": hashlib.sha256(
                          text.encode("utf-8")).hexdigest(),
                      "parse_status": "ok"})
    # task.md is a workorder; keep its sentences citable but marked as instructions.
    if task_md.strip():
        doc = {"rel": "task.md", "kind": "task", "text": task_md, "spans": [],
               "parse_status": "ok"}
        for pi, para in enumerate([x for x in re.split(r"\n\s*\n|\r\n\s*\r\n", task_md)
                                   if x.strip()], 1):
            for si, sent in enumerate(split_sentences(para), 1):
                sid = spans.add("task.md", f"task:para{pi}:s{si}", sent, kind="task")
                if sid:
                    doc["spans"].append(sid)
        documents.append(doc)
        files.append({"rel": "task.md", "path": str(task_md_path), "kind": "task",
                      "role": "workorder (not primary scientific source)",
                      "bytes": len(task_md.encode("utf-8")),
                      "sha256": hashlib.sha256(task_md.encode("utf-8")).hexdigest(),
                      "parse_status": "ok"})
    if not case and not task_md.strip():
        notes.append({"level": "error", "code": "NO_INPUT",
                      "message": "Neither case.json nor task.md provided readable content."})
    if not documents and not tables:
        notes.append({"level": "warn", "code": "NO_TEXT",
                      "message": "No readable text or table material found."})

    materials = {
        "schema": "scidraw.materials/1.0",
        "created_at": utcnow(),
        "input_dir": str(input_dir),
        "case_path": str(case_path),
        "case": case,
        "identity": identity,
        "task_md": task_md,
        "output_contract_raw": raw_contract,
        "output_contract": contract,
        "constraints": constraints,
        "files": files,
        "documents": documents,
        "tables": tables,
        "figures": figures,
        "spans": spans.spans,
        "notes": notes,
    }
    json_dump(out / "materials.json", materials)
    write_text(out / "materials_digest.md", build_digest(materials))
    write_text(out / "case_brief.md", build_case_brief(materials))
    return materials


# --------------------------------------------------------------------------
# Digest
# --------------------------------------------------------------------------

def span_score(span: dict) -> float:
    t = span["text"]
    low = t.lower()
    score = 0.0
    if CAPTION_RE.match(t):
        score += 8
    for cue in RELATION_CUES:
        if cue in low:
            score += 3
            break
    caps = re.findall(r"\b[A-Z][A-Za-z0-9\-]{1,}\b", t)
    score += min(4.0, 0.6 * len(caps))
    if re.search(r"\d+(\.\d+)?\s*(%|h|hr|hours?|days?|weeks?|mg|kg|µm|μm|mm|cm|ml|nm|°C|fold)", t, re.I):
        score += 2
    if len(t) < 60:
        score -= 0.5
    if len(t) > 500:
        score -= 1
    if span.get("kind") == "table":
        score -= 1
    return score


def build_digest(materials: dict, max_spans: int = 520) -> str:
    lines = []
    ident = materials.get("identity", {})
    lines.append("# Materials digest (source spans for traceability)\n")
    lines.append(f"- Generated: {materials.get('created_at')}")
    lines.append(f"- Case id: `{ident.get('case_id')}`  Title: {ident.get('title')}")
    lines.append(f"- Task type hint: {ident.get('task_type')}")
    lines.append("")
    if materials.get("task_md", "").strip():
        lines.append("## task.md (verbatim)\n")
        tm = materials["task_md"].strip()
        lines.append(tm[:6000] + ("\n\n*(truncated)*" if len(tm) > 6000 else "") + "\n")
    brief = build_case_brief(materials)
    lines.append(brief)
    lines.append("\n## File inventory\n")
    for f in materials.get("files", []):
        lines.append(f"- `{f['rel']}` — {f['kind']}, {f['bytes']} bytes, role={f.get('role')}, "
                     f"parse={f.get('parse_status')}, sha256={f['sha256'][:12]}…")
    if materials.get("notes"):
        lines.append("\n## Intake notes\n")
        for n in materials["notes"]:
            lines.append(f"- [{n['level']}/{n['code']}] {n['message']}")
    # Spans
    spans = materials.get("spans", [])
    by_file: dict[str, list] = {}
    for s in spans:
        by_file.setdefault(s["file"], []).append(s)
    lines.append("\n## Source spans\n")
    lines.append("Quote a span id in plan `source_refs` and repeat the exact quote. "
                 "Every figure label must be supportable by one of these spans.\n")
    total_shown = 0
    for file, group in by_file.items():
        group = [s for s in group if s.get("kind") != "table"]
        scored = sorted(group, key=span_score, reverse=True)
        keep_n = min(len(scored), max(40, max_spans // max(1, len(by_file))))
        kept = {s["id"] for s in scored[:keep_n]}
        selected = [s for s in group if s["id"] in kept]
        selected.sort(key=lambda s: spans.index(s))
        lines.append(f"\n### `{file}` — {len(group)} spans, showing {len(selected)} most relevant\n")
        for s in selected:
            t = s["text"]
            if len(t) > 700:
                t = t[:697] + "…"
            lines.append(f"- **[{s['id']}]** ({s['locator']}) {t}")
            total_shown += 1
        total_shown += 0
    if not spans:
        lines.append("*(no spans extracted)*")
    lines.append(f"\n_Showing {total_shown} of {len(spans)} spans; the complete list is in materials.json._\n")
    # Tables
    if materials.get("tables"):
        lines.append("\n## Data tables\n")
        lines.append("Table values are the only permitted source of plotted numbers and units.\n")
        for t in materials["tables"]:
            unit_note = ", ".join(
                f"`{c['name']}`{' [' + c['unit'] + ']' if c.get('unit') else ''}"
                f"{' (numeric)' if c.get('numeric') else ''}" for c in t["columns"])
            lines.append(f"\n### {t['id']} — `{t['file']}`"
                         + (f" sheet `{t['sheet']}`" if t.get("sheet") else "")
                         + f" ({t['n_rows']} rows)\n")
            lines.append(f"Columns: {unit_note}\n")
            cols = [c["name"] for c in t["columns"]]
            lines.append("| " + " | ".join(cols) + " |")
            lines.append("|" + "|".join(["---"] * len(cols)) + "|")
            for row in t["rows"][:40]:
                vals = [v.replace("|", "\\|") for v in row]
                lines.append("| " + " | ".join(vals) + " |")
            if t["n_rows"] > 40:
                lines.append(f"| … {t['n_rows'] - 40} more rows … |" + " |" * (len(cols) - 1))
    # Figure candidates
    if materials.get("figures"):
        lines.append("\n## Figure / caption candidates\n")
        for f in materials["figures"]:
            if "caption_span" in f:
                lines.append(f"- `{f['file']}` page {f.get('page')} — [{f['caption_span']}] {f.get('caption','')[:400]}")
            elif "svg_info" in f:
                info = f["svg_info"]
                lines.append(f"- `{f['file']}` — editable SVG with {info.get('n_text')} text items, "
                             f"{info.get('n_rect')} rects")
    lines.append("")
    return "\n".join(lines)


def build_case_brief(materials: dict) -> str:
    ident = materials.get("identity", {})
    lines = ["## Case brief (machine-extracted — verify against task.md)\n"]
    lines.append(f"- **case_id**: `{ident.get('case_id')}`")
    if ident.get("title"):
        lines.append(f"- **title**: {ident['title']}")
    if ident.get("task_type"):
        lines.append(f"- **task_type**: {ident['task_type']}")
    c = materials.get("constraints", {})
    if c:
        lines.append("- **constraints**: " + json.dumps(c, ensure_ascii=False))
    oc = materials.get("output_contract")
    if oc:
        lines.append("- **output_contract fields** (must appear in result.json):")
        for item in oc:
            lines.append(f"  - `{item['field']}` format={item.get('format')} required={item.get('required')}")
    else:
        lines.append("- **output_contract**: not declared in case.json — emit the default artifact set "
                     "(editable SVG + spec JSON + PDF + PNG + result.json).")
    lines.append("")
    return "\n".join(lines)


def load_materials(work_dir: str) -> dict | None:
    return json_load(Path(work_dir) / "materials.json", None)
