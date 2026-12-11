"""Export editable SVG to PDF / PNG / TIFF with compliance checks.

Backend order is deliberately redundant:
  PDF : cairosvg -> PyMuPDF SVG document -> rsvg-convert -> inkscape
  PNG : cairosvg -> rsvg-convert -> inkscape -> pdftoppm(PDF) -> PyMuPDF
Every export records the backend, expected dimensions, fonts, embedded status,
text extractability and colour mode.
"""
from __future__ import annotations

import json
import math
import os
import re
from pathlib import Path

from sd_util import (ensure_dir, json_dump, json_load, mm_to_pt, norm_text,
                     pt_to_mm, sha256_file, utcnow, which, write_text, run as run_cmd)

TEXT_COLOR = "#111111"


def _cairosvg():
    try:
        import cairosvg  # type: ignore

        return cairosvg
    except Exception:
        return None


def _fitz():
    try:
        import pymupdf as fitz  # type: ignore

        return fitz
    except Exception:
        try:
            import fitz  # type: ignore

            return fitz
        except Exception:
            return None


# --------------------------------------------------------------------------
# PDF
# --------------------------------------------------------------------------

def export_pdf(svg_path: Path, pdf_path: Path, spec: dict) -> dict:
    notes = []
    pd = _cairosvg()
    if pd is not None:
        try:
            pd.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
            if pdf_path.exists() and pdf_path.stat().st_size > 800:
                return {"backend": "cairosvg", "status": "ok"}
        except Exception as exc:
            notes.append(f"cairosvg failed: {type(exc).__name__}: {exc}")
    fitz = _fitz()
    if fitz is not None:
        try:
            sd = fitz.open(str(svg_path))
            pdf = sd.convert_to_pdf()
            pdf_path.write_bytes(pdf)
            if pdf_path.exists() and pdf_path.stat().st_size > 800:
                return {"backend": "pymupdf-svg", "status": "ok",
                        "warning": "PyMuPDF converted the SVG; font substitution is possible",
                        "notes": notes}
        except Exception as exc:
            notes.append(f"pymupdf-svg failed: {type(exc).__name__}: {exc}")
    for cmd, argv in (
        ("rsvg-convert", ["rsvg-convert", "-f", "pdf", "-o", str(pdf_path), str(svg_path)]),
        ("inkscape", ["inkscape", str(svg_path), "--export-type=pdf", f"--export-filename={pdf_path}"]),
    ):
        exe = which(cmd)
        if not exe:
            continue
        r = run_cmd([exe] + argv[1:], timeout=120)
        if r.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 800:
            return {"backend": cmd, "status": "ok", "notes": notes}
        notes.append(f"{cmd} failed rc={r.returncode}: {r.stderr[:200]}")
    return {"backend": None, "status": "failed", "notes": notes}


def inspect_pdf(pdf_path: Path, spec: dict) -> dict:
    fitz = _fitz()
    fig = spec["figure"]
    expected_w, expected_h = fig["width_pt"], fig["height_pt"]
    out = {"path": str(pdf_path), "exists": pdf_path.exists(),
           "bytes": pdf_path.stat().st_size if pdf_path.exists() else 0,
           "expected_width_pt": round(expected_w, 2), "expected_height_pt": round(expected_h, 2),
           "expected_width_mm": round(pt_to_mm(expected_w), 2),
           "expected_height_mm": round(pt_to_mm(expected_h), 2)}
    if not pdf_path.exists():
        out.update({"status": "missing"})
        return out
    if fitz is None:
        out.update({"status": "unverified", "note": "PyMuPDF unavailable"})
        return out
    try:
        doc = fitz.open(str(pdf_path))
        out["pages"] = doc.page_count
        page = doc[0]
        w, h = page.rect.width, page.rect.height
        out["width_pt"], out["height_pt"] = round(w, 2), round(h, 2)
        out["width_mm"], out["height_mm"] = round(pt_to_mm(w), 2), round(pt_to_mm(h), 2)
        out["size_ok"] = abs(w - expected_w) <= 0.6 and abs(h - expected_h) <= 0.6
        fonts = []
        for f in page.get_fonts(full=True):
            xref = f[0]
            base = f[3]
            ext = f[1]
            try:
                ex = doc.extract_font(xref)
                embedded = bool(ex and len(ex) > 3 and ex[3])
                fname = ex[0] if ex else base
            except Exception:
                embedded, fname = False, base
            fonts.append({"name": base, "file_name": fname, "type": f[2], "ext": ext,
                          "embedded": embedded, "subset": "+" in str(base)})
        out["fonts"] = fonts
        out["all_fonts_embedded"] = bool(fonts) and all(f["embedded"] for f in fonts)
        out["fonts_requested"] = fig.get("font_family")
        out["font_substituted"] = not any(
            (fig.get("font_family") or "").split()[0].lower().replace(" ", "") in
            (f["file_name"] or "").lower().replace(" ", "") for f in fonts) if fonts else True
        text = page.get_text("text") or ""
        out["text"] = text
        out["text_chars"] = len(text.strip())
        labels = key_labels(spec)
        found = [l for l in labels if norm_text(l).casefold() in norm_text(text).casefold()]
        out["key_labels_checked"] = labels
        out["key_labels_found"] = found
        out["text_ok"] = len(found) >= max(1, int(math.ceil(len(labels) * 0.8))) if labels else bool(text.strip())
        images = page.get_images()
        out["raster_images"] = len(images)
        out["vector_only"] = len(images) == 0
        sizes = []
        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        sizes.append(round(float(span.get("size", 0)), 2))
        out["font_sizes_pt"] = sorted(set(sizes))
        out["min_font_pt"] = min(sizes) if sizes else None
        out["min_font_ok"] = (out["min_font_pt"] or 0) >= 5.0 if sizes else False
        out["page_count_ok"] = doc.page_count == 1
        out["color_mode"] = "RGB (vector, DeviceRGB)" if not images else "contains raster images"
        doc.close()
        out["status"] = "ok"
    except Exception as exc:
        out["status"] = "failed"
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def key_labels(spec: dict) -> list[str]:
    labels = []
    for n in spec.get("nodes", []):
        labels.append(n["label"])
    for ch in spec.get("charts", []):
        for s in ch.get("series", []):
            labels.append(s.get("label") or s.get("name") or "")
        if ch.get("x_label"):
            labels.append(ch["x_label"])
    labels = [norm_text(l) for l in labels if l and len(norm_text(l)) >= 2]
    uniq = list(dict.fromkeys(labels))
    if len(uniq) > 14:
        step = max(1, len(uniq) // 14)
        uniq = uniq[::step][:14]
    return uniq


# --------------------------------------------------------------------------
# PNG / TIFF
# --------------------------------------------------------------------------

def export_png(svg_path: Path, png_path: Path, spec: dict, dpi: int) -> dict:
    fig = spec["figure"]
    expected_w = int(round(fig["width_pt"] / 72.0 * dpi))
    expected_h = int(round(fig["height_pt"] / 72.0 * dpi))
    notes = []
    backend = None
    pd = _cairosvg()
    if pd is not None:
        try:
            pd.svg2png(url=str(svg_path), write_to=str(png_path), scale=dpi / 96.0)
            if png_path.exists() and png_path.stat().st_size > 500:
                backend = "cairosvg"
        except Exception as exc:
            notes.append(f"cairosvg failed: {type(exc).__name__}: {exc}")
    if backend is None and which("rsvg-convert"):
        r = run_cmd([which("rsvg-convert"), "-d", str(dpi), "-p", str(dpi),
                     "-o", str(png_path), str(svg_path)], timeout=120)
        if r.returncode == 0 and png_path.exists():
            backend = "rsvg-convert"
        else:
            notes.append(f"rsvg-convert failed: {r.stderr[:160]}")
    if backend is None and which("inkscape"):
        r = run_cmd([which("inkscape"), str(svg_path), "--export-type=png",
                     f"--export-filename={png_path}", f"--export-dpi={dpi}"], timeout=180)
        if r.returncode == 0 and png_path.exists():
            backend = "inkscape"
        else:
            notes.append(f"inkscape failed: {r.stderr[:160]}")
    if backend is None:
        # Render from a PDF via pdftoppm / PyMuPDF.
        pdf_tmp = png_path.with_suffix(".source.pdf")
        pr = export_pdf(svg_path, pdf_tmp, spec)
        if pr["status"] == "ok":
            if which("pdftoppm"):
                r = run_cmd([which("pdftoppm"), "-r", str(dpi), "-png", "-singlefile",
                             str(pdf_tmp), str(png_path.with_suffix(""))], timeout=180)
                if r.returncode == 0 and png_path.exists():
                    backend = "pdftoppm"
            if backend is None:
                fitz = _fitz()
                if fitz is not None:
                    try:
                        doc = fitz.open(str(pdf_tmp))
                        pix = doc[0].get_pixmap(dpi=dpi)
                        pix.save(str(png_path))
                        backend = "pymupdf"
                    except Exception as exc:
                        notes.append(f"pymupdf png failed: {exc}")
        if pdf_tmp.exists():
            try:
                pdf_tmp.unlink()
            except Exception:
                pass
    if backend is None or not png_path.exists():
        return {"status": "failed", "backend": backend, "notes": notes}
    # Post-process: RGB on white, DPI metadata, exact dimensions.
    post = {"converted_to_rgb": False, "dpi_tag": False}
    try:
        from PIL import Image

        im = Image.open(png_path)
        post["original_mode"] = im.mode
        post["original_size"] = list(im.size)
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
            bg.alpha_composite(im)
            im = bg.convert("RGB")
            post["converted_to_rgb"] = True
        elif im.mode != "RGB":
            im = im.convert("RGB")
            post["converted_to_rgb"] = True
        if im.size != (expected_w, expected_h):
            post["size_mismatch"] = {"expected": [expected_w, expected_h], "actual": list(im.size)}
        im.save(png_path, format="PNG", dpi=(dpi, dpi), optimize=True)
        post["dpi_tag"] = True
        im.close()
    except Exception as exc:
        notes.append(f"PIL post-process failed: {type(exc).__name__}: {exc}")
    out = {"status": "ok", "backend": backend,
           "dpi": dpi, "expected_px": [expected_w, expected_h],
           "notes": notes, "post": post}
    out.update(inspect_png(png_path, dpi, (expected_w, expected_h)))
    return out


def inspect_png(png_path: Path, dpi: int, expected_px) -> dict:
    out = {"path": str(png_path), "exists": png_path.exists(),
           "bytes": png_path.stat().st_size if png_path.exists() else 0}
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            out["mode"] = im.mode
            out["size"] = list(im.size)
            info = im.info or {}
            out["dpi_metadata"] = list(info.get("dpi")) if info.get("dpi") else None
            out["size_ok"] = (abs(im.size[0] - expected_px[0]) <= 1
                              and abs(im.size[1] - expected_px[1]) <= 1)
            out["rgb_ok"] = im.mode == "RGB"
            out["dpi_ok"] = bool(info.get("dpi")) and abs(float(info["dpi"][0]) - dpi) <= 1.0
            out["status"] = "ok" if (out["size_ok"] and out["rgb_ok"]) else "warn"
    except Exception as exc:
        out["status"] = "unverified"
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def export_tiff(png_path: Path, tiff_path: Path, dpi: int) -> dict:
    try:
        from PIL import Image

        with Image.open(png_path) as im:
            im.save(tiff_path, format="TIFF", compression="tiff_lzw", dpi=(dpi, dpi))
        with Image.open(tiff_path) as im:
            return {"status": "ok", "path": str(tiff_path), "size": list(im.size),
                    "mode": im.mode, "compression": "LZW", "dpi": dpi,
                    "bytes": tiff_path.stat().st_size}
    except Exception as exc:
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------
# SVG check
# --------------------------------------------------------------------------

def inspect_svg(svg_path: Path, spec: dict) -> dict:
    from lxml import etree

    out = {"path": str(svg_path), "exists": svg_path.exists(),
           "bytes": svg_path.stat().st_size if svg_path.exists() else 0}
    try:
        raw = svg_path.read_text(encoding="utf-8")
        root = etree.fromstring(raw.encode("utf-8"))
        ns = "http://www.w3.org/2000/svg"
        texts = [t for t in root.iter(f"{{{ns}}}text")]
        out["text_elements"] = len(texts)
        out["text_chars"] = sum(len("".join(t.itertext()).strip()) for t in texts)
        out["paths"] = len(list(root.iter(f"{{{ns}}}path")))
        out["rects"] = len(list(root.iter(f"{{{ns}}}rect")))
        out["images"] = len(list(root.iter(f"{{{ns}}}image")))
        out["groups"] = len(list(root.iter(f"{{{ns}}}g")))
        out["has_viewbox"] = bool(root.get("viewBox"))
        out["width"] = root.get("width")
        out["height"] = root.get("height")
        ids = [el.get("id") for el in root.iter() if el.get("id")]
        out["id_count"] = len(ids)
        out["duplicate_ids"] = sorted({i for i in ids if ids.count(i) > 1})
        expected_nodes = {f'node-{n["id"]}' for n in spec.get("nodes", [])}
        out["node_ids_present"] = all(i in ids for i in expected_nodes)
        out["text_editable"] = out["text_elements"] > 0 and out["images"] == 0
        out["status"] = "ok" if out["text_editable"] and not out["duplicate_ids"] else "warn"
    except Exception as exc:
        out["status"] = "failed"
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


# --------------------------------------------------------------------------
# Orchestrator
# --------------------------------------------------------------------------

def export_all(svg_path: Path, out_dir: Path, spec: dict, targets=None, dpi: int = 300,
               basename: str = "figure") -> dict:
    out = ensure_dir(out_dir)
    fig = spec["figure"]
    if targets is None:
        targets = ["pdf", "png"]
    targets = [str(t).lower().lstrip(".") for t in targets]
    result = {"schema": "scidraw.exports/1.0", "created_at": utcnow(),
              "svg": inspect_svg(Path(svg_path), spec),
              "targets": targets, "files": {}, "checks": {}}
    pdf_path = out / f"{basename}.pdf"
    png_path = out / f"{basename}.png"
    if "pdf" in targets or "tiff" in targets:
        pr = export_pdf(Path(svg_path), pdf_path, spec)
        result["files"]["pdf"] = {"path": str(pdf_path), "backend": pr.get("backend"),
                                  "export_status": pr.get("status"),
                                  "sha256": sha256_file(pdf_path) if pdf_path.exists() else None,
                                  "notes": pr.get("notes", [])}
        result["checks"]["pdf"] = inspect_pdf(pdf_path, spec)
        if pr.get("warning"):
            result["checks"]["pdf"]["backend_warning"] = pr["warning"]
    if "png" in targets or "tiff" in targets:
        pr = export_png(Path(svg_path), png_path, spec, dpi)
        result["files"]["png"] = {"path": str(png_path), "backend": pr.get("backend"),
                                  "export_status": pr.get("status"),
                                  "sha256": sha256_file(png_path) if png_path.exists() else None}
        result["checks"]["png"] = pr
    if "tiff" in targets and png_path.exists():
        tiff_path = out / f"{basename}.tiff"
        tr = export_tiff(png_path, tiff_path, dpi)
        result["files"]["tiff"] = {"path": str(tiff_path), **{k: v for k, v in tr.items() if k != "path"}}
        result["checks"]["tiff"] = tr
    if "eps" in targets:
        eps_path = out / f"{basename}.eps"
        pd = _cairosvg()
        ok = False
        if pd is not None and hasattr(pd, "svg2ps"):
            try:
                ps_path = out / f"{basename}.ps"
                pd.svg2ps(url=str(Path(svg_path)), write_to=str(ps_path))
                if which("gs"):
                    r = run_cmd([which("gs"), "-q", "-dNOPAUSE", "-dBATCH", "-dSAFER",
                                 "-sDEVICE=eps2write", f"-sOutputFile={eps_path}", str(ps_path)],
                                timeout=120)
                    ok = r.returncode == 0 and eps_path.exists()
                if ps_path.exists():
                    ps_path.unlink()
            except Exception as exc:
                result["files"]["eps"] = {"path": str(eps_path), "export_status": "failed",
                                          "error": str(exc)}
        result["files"]["eps"] = {"path": str(eps_path),
                                  "export_status": "ok" if ok else "failed"}
        result["checks"]["eps"] = {"status": "ok" if ok else "failed",
                                   "bytes": eps_path.stat().st_size if eps_path.exists() else 0}
    # Overall checks summary.
    c = result["checks"]
    fails = []
    if c.get("svg", {}).get("status") not in ("ok", None):
        fails.append("svg")
    if "pdf" in c:
        pdf = c["pdf"]
        if pdf.get("status") != "ok":
            fails.append("pdf_status")
        if pdf.get("status") == "ok":
            if not pdf.get("size_ok"):
                fails.append("pdf_size")
            if not pdf.get("all_fonts_embedded"):
                fails.append("pdf_fonts_embedded")
            if not pdf.get("text_ok"):
                fails.append("pdf_text")
            if not pdf.get("vector_only"):
                fails.append("pdf_raster")
            if not pdf.get("min_font_ok"):
                fails.append("pdf_min_font")
    if "png" in c:
        png = c["png"]
        if png.get("status") != "ok":
            fails.append("png")
        if not png.get("size_ok"):
            fails.append("png_size")
        if not png.get("rgb_ok"):
            fails.append("png_rgb")
        if not png.get("dpi_ok"):
            fails.append("png_dpi")
    if "tiff" in c and c["tiff"].get("status") != "ok":
        fails.append("tiff")
    result["summary"] = {"status": "ok" if not fails else "warn",
                         "failed_checks": fails}
    return result


def save_exports(exports: dict, out_dir: Path) -> Path:
    path = Path(out_dir) / "export_report.json"
    json_dump(path, exports)
    return path
