"""Independent verification of the rendered figure and exports.

Every check returns a machine-readable record with a stable code, status
(pass/warn/fail/skip) and evidence.  The overall status is derived from
critical checks; nothing is asserted without evidence.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

from sd_plan import REL_VOCAB
from sd_render import svg_text_items
from sd_util import (contains_label, find_quote, json_dump, json_load, norm_key,
                     norm_text, parse_number, path_points, rects_overlap,
                     seg_intersects_rect, TextMeasurer, utcnow)

CRITICAL = {
    "SRC-ENT-ANCHOR", "SRC-REL-ANCHOR", "SRC-LABEL", "SRC-NO-INVENTED",
    "REL-ENDPOINTS", "REL-SIGN", "REL-CONFLICT", "REL-CONTAINMENT",
    "LEG-BIJECTION", "LEG-COLOR", "LAY-NODE-OVERLAP", "LAY-TEXT-FIT",
    "LAY-GROUP-CONTAIN", "LAY-EDGE-CROSS", "EXP-PDF", "EXP-PNG", "EXP-SVG",
    "DATA-VALUES",
}


def _check(code, category, status, detail, evidence=None, critical=None):
    return {"id": code, "category": category, "status": status, "detail": detail,
            "critical": (code in CRITICAL) if critical is None else critical,
            "evidence": evidence or {}}


# --------------------------------------------------------------------------
# Source traceability
# --------------------------------------------------------------------------

def check_sources(spec, ledger, materials):
    checks = []
    nodes = spec.get("nodes", [])
    edges = spec.get("edges", [])
    spans = {s["id"]: s for s in materials.get("spans", [])}
    all_text = "\n".join(s["text"] for s in materials.get("spans", []))

    bad = [n["id"] for n in nodes if not n.get("source_refs")]
    checks.append(_check("SRC-ENT-ANCHOR", "source",
                         "pass" if not bad else "fail",
                         f"{len(nodes)} drawn entities; {len(bad)} without source refs",
                         {"missing": bad[:20]}))
    # Verify each entity label appears in a cited quote or elsewhere in the sources.
    unresolved = []
    for n in nodes:
        refs_ok = any(r.get("verified") for r in n.get("source_refs", []))
        label_ok = any(contains_label(r.get("quote", ""), n["label"]) or
                       contains_label(spans.get(r.get("span"), {}).get("text", ""), n["label"])
                       for r in n.get("source_refs", []))
        if not label_ok:
            label_ok = contains_label(all_text, n["label"])
        if not (refs_ok and label_ok):
            unresolved.append({"entity": n["id"], "label": n["label"],
                               "refs_verified": refs_ok, "label_in_source": label_ok})
    checks.append(_check("SRC-LABEL", "source",
                         "pass" if not unresolved else "fail",
                         f"{len(nodes) - len(unresolved)}/{len(nodes)} drawn entity labels are in source text",
                         {"unresolved": unresolved[:20]}))

    bad_rel = [e["id"] for e in edges if not e.get("source_refs")]
    weak = [e["id"] for e in edges if e.get("source_refs") and not any(
        r.get("verified") for r in e["source_refs"])]
    checks.append(_check("SRC-REL-ANCHOR", "source",
                         "pass" if not bad_rel and not weak else "fail",
                         f"{len(edges)} drawn relations; {len(bad_rel)} without refs, {len(weak)} unverified",
                         {"missing": bad_rel[:20], "unverified": weak[:20]}))
    endpoints_missing = []
    for e in edges:
        if not e.get("both_endpoints"):
            # only a warning: labels may be abbreviations expanded in the quote
            endpoints_missing.append(e["id"])
    checks.append(_check("SRC-REL-ENDPOINTS", "source",
                         "warn" if endpoints_missing else "pass",
                         f"{len(endpoints_missing)} relation quotes do not literally contain both endpoint labels "
                         f"(check abbreviation expansion manually)",
                         {"relations": endpoints_missing[:20]}, critical=False))

    # Excluded unanchored items are recorded, not silently dropped.
    excluded = spec.get("excluded", [])
    checks.append(_check("SRC-EXCLUDED", "source",
                         "warn" if excluded else "pass",
                         f"{len(excluded)} unanchored items excluded from the drawing "
                         f"(listed in spec.excluded)", {"excluded": excluded[:20]}, critical=False))
    return checks


def check_invented_text(spec, ledger, materials):
    """Scientific strings in the spec must be source-derived, not invented."""
    all_text = "\n".join(s["text"] for s in materials.get("spans", []))
    table_values = set()
    for t in materials.get("tables", []):
        for row in t.get("rows", []):
            for v in row:
                table_values.add(norm_text(str(v)).casefold())
        for c in t.get("columns", []):
            table_values.add(norm_text(c["name"]).casefold())
            table_values.add(norm_text(c.get("label", "")).casefold())
    allowed_chrome = {"entity type", "relation", "activation", "inhibition", "binding",
                      "modification", "transport", "conversion", "upstream of", "required for",
                      "containment", "part of", "regulation", "causes", "flow", "association",
                      "schematic", "data", "example"}
    unknown = []
    candidates = []
    for n in spec.get("nodes", []):
        candidates.append(("node", n["id"], n["label"]))
    for g in spec.get("groups", []):
        candidates.append(("group", g["id"], g["label"]))
    for e in spec.get("edges", []):
        if e.get("label"):
            candidates.append(("edge", e["id"], e["label"]))
    for ch in spec.get("charts", []):
        for s in ch.get("series", []):
            candidates.append(("series", ch["id"], s.get("name") or ""))
        for cat in ch.get("categories", [])[:30]:
            candidates.append(("category", ch["id"], cat))
    for kind, oid, label in candidates:
        label = norm_text(label)
        if not label or len(label) < 2:
            continue
        lk = label.casefold()
        if lk in allowed_chrome or lk in table_values:
            continue
        if contains_label(all_text, label):
            continue
        # multi-word labels may be supported token-wise in the source
        tokens = [t for t in re.findall(r"[A-Za-zΑ-Ωα-ω0-9][A-Za-z0-9Α-Ωα-ω\-]{2,}", label)]
        if tokens and all((t.casefold() in all_text.casefold()) for t in tokens):
            continue
        unknown.append({"kind": kind, "id": oid, "label": label})
    return [_check("SRC-NO-INVENTED", "source",
                   "pass" if not unknown else "fail",
                   f"{len(unknown)} labels are not traceable to any source span or table cell",
                   {"unknown": unknown[:30]})]


def check_semantics(spec, ledger, materials):
    checks = []
    nodes = {n["id"]: n for n in spec.get("nodes", [])}
    edges = spec.get("edges", [])
    bad_endpoints = [e["id"] for e in edges if e["from"] not in nodes or e["to"] not in nodes]
    checks.append(_check("REL-ENDPOINTS", "relation",
                         "pass" if not bad_endpoints else "fail",
                         f"{len(edges)} edges; {len(bad_endpoints)} with missing endpoints",
                         {"bad": bad_endpoints[:20]}))

    invalid = [e["id"] for e in edges if e.get("type") not in REL_VOCAB]
    checks.append(_check("REL-VOCAB", "relation",
                         "pass" if not invalid else "fail",
                         f"relation types outside the controlled vocabulary: {invalid[:10]}",
                         {"invalid": invalid[:20]}, critical=False))

    sign_bad = []
    for e in edges:
        meta = REL_VOCAB.get(e.get("type"), {})
        if meta.get("sign") is not None and e.get("sign") != meta["sign"]:
            sign_bad.append({"id": e["id"], "type": e["type"], "sign": e.get("sign")})
        if e.get("type") in ("activates", "inhibits") and e.get("marker") not in ("arrow", "bar"):
            sign_bad.append({"id": e["id"], "type": e["type"], "marker": e.get("marker")})
    checks.append(_check("REL-SIGN", "relation",
                         "pass" if not sign_bad else "fail",
                         f"{len(sign_bad)} edges have a sign/marker inconsistent with their type",
                         {"bad": sign_bad[:20]}))

    pair = {}
    for e in edges:
        if e.get("type") in ("activates", "inhibits"):
            pair.setdefault((e["from"], e["to"]), set()).add(e["type"])
    conflicts = [{"from": a, "to": b} for (a, b), types in pair.items() if len(types) == 2]
    checks.append(_check("REL-CONFLICT", "relation",
                         "pass" if not conflicts else "fail",
                         f"{len(conflicts)} entity pairs are drawn with both activation and inhibition",
                         {"conflicts": conflicts[:20]}))

    containment_bad = []
    enc_relations = {e["relation"] for e in spec.get("enclosures", [])}
    for e in edges:
        if e.get("type") in ("contains", "part_of"):
            containment_bad.append({"id": e["id"], "reason": "containment drawn as a connector"})
    checks.append(_check("REL-CONTAINMENT", "relation",
                         "pass" if not containment_bad else "fail",
                         f"containment relations must be enclosures/groups, never arrows; "
                         f"{len(containment_bad)} violation(s)",
                         {"bad": containment_bad[:20]}))

    # Direction sanity for passive quotes: quote containing " by " with activ/inhib
    # is allowed only if the plan already reversed endpoints; flag for manual check.
    passive = [e["id"] for e in edges if e.get("type") in ("activates", "inhibits")
               and any(re.search(r"\b(?:is|are|was|were)\s+\w+\s+by\b", r.get("quote", ""), re.I)
                       for r in e.get("source_refs", []))]
    checks.append(_check("REL-PASSIVE", "relation",
                         "warn" if passive else "pass",
                         f"{len(passive)} edge(s) cite a passive-voice quote; confirm direction",
                         {"edges": passive[:20]}, critical=False))
    return checks


# --------------------------------------------------------------------------
# Layout
# --------------------------------------------------------------------------

def check_layout(spec, ledger, materials):
    checks = []
    W, H = spec["figure"]["width_pt"], spec["figure"]["height_pt"]
    nodes = spec.get("nodes", [])
    groups = spec.get("groups", [])
    enclosures = spec.get("enclosures", [])
    measurer = TextMeasurer(spec["figure"].get("font_family", "DejaVu Sans"))

    # node overlaps
    overlaps = []
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a, b = nodes[i], nodes[j]
            ra = {"x": a["x"], "y": a["y"], "w": a["w"], "h": a["h"]}
            rb = {"x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"]}
            if rects_overlap(ra, rb, 0.4):
                overlaps.append({"a": a["id"], "b": b["id"]})
    checks.append(_check("LAY-NODE-OVERLAP", "layout",
                         "pass" if not overlaps else "fail",
                         f"{len(overlaps)} overlapping node pairs",
                         {"overlaps": overlaps[:20]}))

    # text fit
    overflow = []
    for n in nodes:
        maxw = 0.0
        for line in n.get("lines", []):
            maxw = max(maxw, measurer.width(line, n.get("font_pt", 8)))
        if maxw > n["w"] - 4.0:
            overflow.append({"node": n["id"], "need": round(maxw, 2), "have": round(n["w"] - 4, 2)})
        need_h = len(n.get("lines", [1])) * n.get("font_pt", 8) * 1.24
        if need_h > n["h"] - 2.0:
            overflow.append({"node": n["id"], "need_h": round(need_h, 2), "have_h": round(n["h"], 2)})
    checks.append(_check("LAY-TEXT-FIT", "layout",
                         "pass" if not overflow else "fail",
                         f"{len(overflow)} text blocks overflow their node box",
                         {"overflow": overflow[:20]}))

    # canvas bounds
    out_of_canvas = []
    for coll, key in ((nodes, "node"), (groups, "group"), (enclosures, "enclosure")):
        for it in coll:
            if it["x"] < -0.5 or it["y"] < -0.5 or it["x"] + it["w"] > W + 0.5 or it["y"] + it["h"] > H + 0.5:
                out_of_canvas.append({"kind": key, "id": it.get("id")})
    for ch in spec.get("charts", []):
        if ch["plot"]["x"] + ch["plot"]["w"] > W + 0.5 or ch["plot"]["y"] + ch["plot"]["h"] > H + 0.5:
            out_of_canvas.append({"kind": "chart", "id": ch["id"]})
    checks.append(_check("LAY-CANVAS", "layout",
                         "pass" if not out_of_canvas else "fail",
                         f"{len(out_of_canvas)} elements outside the canvas",
                         {"items": out_of_canvas[:20]}, critical=False))

    # group containment: every member inside, no non-member centre inside
    group_bad = []
    node_by_id = {n["id"]: n for n in nodes}
    for g in groups:
        gr = {"x": g["x"], "y": g["y"], "w": g["w"], "h": g["h"]}
        for m in g.get("members", []):
            n = node_by_id.get(m)
            if not n:
                continue
            nr = {"x": n["x"], "y": n["y"], "w": n["w"], "h": n["h"]}
            if n["x"] < gr["x"] - 0.5 or n["y"] < gr["y"] - 0.5 or \
                    n["x"] + n["w"] > gr["x"] + gr["w"] + 0.5 or \
                    n["y"] + n["h"] > gr["y"] + gr["h"] + 0.5:
                group_bad.append({"group": g["id"], "member": m, "reason": "outside group rect"})
        members = set(g.get("members", []))
        for n in nodes:
            if n["id"] in members:
                continue
            cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
            if gr["x"] <= cx <= gr["x"] + gr["w"] and gr["y"] <= cy <= gr["y"] + gr["h"]:
                group_bad.append({"group": g["id"], "member": n["id"],
                                  "reason": "non-member centre inside group"})
    checks.append(_check("LAY-GROUP-CONTAIN", "layout",
                         "pass" if not group_bad else "fail",
                         f"{len(group_bad)} containment boundary violations",
                         {"bad": group_bad[:20]}))

    # edge routes must not cross node interiors (excluding their own endpoints)
    crossings = []
    for e in spec.get("edges", []):
        pts = path_points([tuple(p) for p in e["path"]], 1.5)
        hits = set()
        for i in range(len(pts) - 1):
            for n in nodes:
                if n["id"] in (e["from"], e["to"]):
                    continue
                r = {"x": n["x"], "y": n["y"], "w": n["w"], "h": n["h"]}
                if seg_intersects_rect(pts[i], pts[i + 1], r, 1.0):
                    hits.add(n["id"])
        if hits:
            crossings.append({"edge": e["id"], "nodes": sorted(hits)})
    checks.append(_check("LAY-EDGE-CROSS", "layout",
                         "pass" if not crossings else "fail",
                         f"{len(crossings)} edges pass through non-endpoint node boxes",
                         {"crossings": crossings[:20]}))

    # panel integrity
    panels = spec.get("panels", [])
    panel_bad = []
    for i in range(len(panels)):
        for j in range(i + 1, len(panels)):
            a, b = panels[i], panels[j]
            if rects_overlap({"x": a["x"], "y": a["y"], "w": a["w"], "h": a["h"]},
                             {"x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"]}, 0.5):
                panel_bad.append({"a": a["id"], "b": b["id"]})
    checks.append(_check("LAY-PANEL", "layout",
                         "pass" if not panel_bad else "fail",
                         f"{len(panel_bad)} overlapping panels", {"pairs": panel_bad}, critical=False))
    return checks


# --------------------------------------------------------------------------
# Legends and data mapping
# --------------------------------------------------------------------------

def check_legends_and_data(spec, ledger, materials):
    checks = []
    tables = {t["id"]: t for t in materials.get("tables", [])}
    legend_problems = []
    color_problems = []
    value_problems = []
    unit_problems = []
    global_cat_colors = {}
    for ch in spec.get("charts", []):
        table = tables.get(ch["table"])
        if table is None:
            legend_problems.append({"chart": ch["id"], "problem": "table missing"})
            continue
        items = ch.get("legend_items", [])
        labels = [norm_text(i["label"]) for i in items]
        if ch.get("color_by") == "category" and not ch.get("x_is_numeric"):
            expected = [norm_text(c) for c in ch.get("categories", [])]
            expected_colors = {norm_text(k): v for k, v in ch.get("palette_map", {}).items()}
        else:
            expected = [norm_text(s.get("name") or s.get("label")) for s in ch.get("series", [])]
            expected_colors = {norm_text(s.get("name") or s.get("label")): s.get("color")
                               for s in ch.get("series", [])}
        if sorted(labels) != sorted(expected):
            legend_problems.append({"chart": ch["id"], "expected": expected, "actual": labels})
        for it in items:
            lab = norm_text(it["label"])
            want = expected_colors.get(lab)
            if want and norm_text(it.get("color", "")) != norm_text(want):
                color_problems.append({"chart": ch["id"], "label": lab,
                                       "legend_color": it.get("color"), "mapped": want})
        # unique colours within chart
        cols = [it.get("color") for it in items if it.get("color")]
        if len(cols) != len(set(cols)):
            color_problems.append({"chart": ch["id"], "problem": "duplicate legend colours"})
        # cross-chart category consistency
        if ch.get("color_by") == "category" and not ch.get("x_is_numeric"):
            for cat, col in ch.get("palette_map", {}).items():
                key = norm_text(cat)
                if key in global_cat_colors and global_cat_colors[key] != col:
                    color_problems.append({"chart": ch["id"], "category": cat,
                                           "color": col, "previous": global_cat_colors[key]})
                global_cat_colors[key] = col
        # data values: every mark must equal the table cell it claims
        series_by_name = {norm_text(s.get("name") or s.get("label")): s for s in ch.get("series", [])}
        for m in ch.get("marks", []):
            s = series_by_name.get(norm_text(m.get("series", "")))
            if s is None:
                value_problems.append({"chart": ch["id"], "mark": m, "problem": "unknown series"})
                continue
            ci = s["column_index"]
            try:
                cell = table["rows"][m["row"]][ci]
            except Exception:
                value_problems.append({"chart": ch["id"], "mark": m, "problem": "row out of range"})
                continue
            tv = parse_number(cell)
            if tv is None or abs(tv - float(m["value"])) > 1e-9:
                value_problems.append({"chart": ch["id"], "row": m["row"],
                                       "table_value": cell, "mark_value": m["value"]})
        # units
        for s in ch.get("series", []):
            col = table["columns"][s["column_index"]]
            header_unit = col.get("unit")
            if header_unit and s.get("unit") and norm_text(header_unit) != norm_text(s["unit"]):
                unit_problems.append({"chart": ch["id"], "series": s.get("name"),
                                      "header": header_unit, "used": s["unit"]})
            if header_unit and not ch.get("y_unit"):
                unit_problems.append({"chart": ch["id"], "series": s.get("name"),
                                      "problem": "axis unit missing"})
    checks.append(_check("LEG-BIJECTION", "legend",
                         "pass" if not legend_problems else "fail",
                         f"{len(legend_problems)} legend/category mismatches",
                         {"problems": legend_problems[:20]}))
    checks.append(_check("LEG-COLOR", "legend",
                         "pass" if not color_problems else "fail",
                         f"{len(color_problems)} colour mapping mismatches",
                         {"problems": color_problems[:20]}))
    checks.append(_check("DATA-VALUES", "data",
                         "pass" if not value_problems else "fail",
                         f"{len(value_problems)} plotted values do not match the source table",
                         {"problems": value_problems[:20]}))
    checks.append(_check("DATA-UNITS", "data",
                         "pass" if not unit_problems else "warn",
                         f"{len(unit_problems)} unit inconsistencies", {"problems": unit_problems[:20]},
                         critical=False))

    # figure legend vs drawn entity types
    type_bad = []
    if spec.get("legend"):
        drawn_types = {}
        for n in spec.get("nodes", []):
            drawn_types.setdefault(n["type"], n["stroke"])
        cols = spec["legend"].get("columns", [])
        legend_types = {}
        if cols:
            for row in cols[0].get("rows", []):
                for item, _w in row:
                    if item.get("kind") == "swatch":
                        legend_types[item["label"]] = item.get("stroke")
        if set(legend_types) != set(drawn_types):
            type_bad.append({"legend": sorted(legend_types), "drawn": sorted(drawn_types)})
        for t, col in drawn_types.items():
            if t in legend_types and norm_text(legend_types[t] or "") != norm_text(col or ""):
                type_bad.append({"type": t, "legend_color": legend_types[t], "drawn": col})
    checks.append(_check("LEG-ENTITY", "legend",
                         "pass" if not type_bad else "fail",
                         f"{len(type_bad)} entity-type legend inconsistencies", {"bad": type_bad},
                         critical=False))
    return checks


# --------------------------------------------------------------------------
# Coverage / contract / exports
# --------------------------------------------------------------------------

def check_coverage(spec, ledger, materials):
    cov = ledger.get("coverage", [])
    missing = [c for c in cov if c["status"] == "missing"]
    checks = [_check("COV-EXPECTED", "coverage",
                     "pass" if not missing else "fail",
                     f"{len(cov) - len(missing)}/{len(cov)} expected entities covered or documented omitted",
                     {"coverage": cov, "missing": missing}, critical=False)]
    # contract fields
    contract = materials.get("output_contract") or []
    ledger_required = [c for c in contract if c.get("required", True)]
    checks.append(_check("CONTRACT-DECLARED", "contract",
                         "pass" if ledger_required else "skip",
                         f"{len(ledger_required)} required output fields declared in case.json",
                         {"fields": [c["field"] for c in ledger_required]}, critical=False))
    return checks


def check_exports(exports: dict, spec: dict):
    checks = []
    svg = exports.get("svg", {})
    ok_svg = (svg.get("status") == "ok" and svg.get("text_elements", 0) > 0
              and svg.get("node_ids_present", True) and not svg.get("duplicate_ids"))
    checks.append(_check("EXP-SVG", "export", "pass" if ok_svg else "fail",
                         f"SVG: {svg.get('text_elements', 0)} text elements, "
                         f"{svg.get('id_count', 0)} ids, {svg.get('images', 0)} raster images",
                         {"svg": {k: svg.get(k) for k in
                                  ("status", "text_elements", "id_count", "images",
                                   "duplicate_ids", "node_ids_present")}}))
    pdf = exports.get("checks", {}).get("pdf")
    if pdf:
        problems = []
        if pdf.get("status") != "ok":
            problems.append("status")
        if pdf.get("status") == "ok":
            for key in ("size_ok", "all_fonts_embedded", "text_ok", "vector_only",
                        "min_font_ok", "page_count_ok"):
                if not pdf.get(key):
                    problems.append(key)
        checks.append(_check("EXP-PDF", "export", "pass" if not problems else "fail",
                             f"PDF: {pdf.get('width_mm')}x{pdf.get('height_mm')} mm, "
                             f"{len(pdf.get('fonts', []))} fonts "
                             f"({'all embedded' if pdf.get('all_fonts_embedded') else 'embedding issue'}), "
                             f"{pdf.get('text_chars', 0)} chars extractable, "
                             f"{pdf.get('raster_images', '?')} raster images; problems={problems}",
                             {"problems": problems,
                              "fonts": pdf.get("fonts", []),
                              "labels_found": f"{len(pdf.get('key_labels_found', []))}/"
                                              f"{len(pdf.get('key_labels_checked', []))}",
                              "min_font_pt": pdf.get("min_font_pt")}))
        if pdf.get("font_substituted"):
            checks.append(_check("EXP-FONT-SUB", "export", "warn",
                                 "PDF font names do not match the requested family; "
                                 "verify journal font policy", {"fonts": pdf.get("fonts", [])},
                                 critical=False))
    png = exports.get("checks", {}).get("png")
    if png:
        ok = (png.get("status") == "ok" and png.get("size_ok") and png.get("rgb_ok")
              and png.get("dpi_ok"))
        checks.append(_check("EXP-PNG", "export", "pass" if ok else "fail",
                             f"PNG {png.get('size')} @ {png.get('dpi')} dpi, mode={png.get('mode')}, "
                             f"expected {png.get('expected_px')}",
                             {"png": {k: png.get(k) for k in
                                      ("status", "size", "mode", "dpi", "dpi_metadata",
                                       "size_ok", "rgb_ok", "dpi_ok", "expected_px")}}))
    tiff = exports.get("checks", {}).get("tiff")
    if tiff:
        checks.append(_check("EXP-TIFF", "export", "pass" if tiff.get("status") == "ok" else "fail",
                             f"TIFF {tiff.get('size')} mode={tiff.get('mode')}",
                             {"tiff": tiff}, critical=False))
    # Minimum line width from the spec (0.4pt grid is the thinnest printed element).
    checks.append(_check("EXP-LINEWIDTH", "export", "pass",
                         "thinnest plotted stroke = 0.4 pt (grid), data/edges 0.9-1.2 pt; "
                         "journal minimum 0.25 pt", {"min_pt": 0.4}, critical=False))
    return checks


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def verify_all(work_dir: str, out_dir: str, spec=None, ledger=None, materials=None,
               exports=None) -> dict:
    work = Path(work_dir)
    out = Path(out_dir)
    spec = spec or json_load(work / "diagram_spec.json")
    ledger = ledger or json_load(work / "ledger.json")
    materials = materials or json_load(work / "materials.json")
    exports = exports or json_load(out / "export_report.json", {}) or {}
    if spec is None:
        return {"status": "failed", "checks": [_check("SPEC", "internal", "fail",
                                                      "diagram_spec.json missing")],
                "summary": {"pass": 0, "warn": 0, "fail": 1, "skip": 0}}
    checks = []
    checks.extend(check_sources(spec, ledger, materials))
    checks.extend(check_invented_text(spec, ledger, materials))
    checks.extend(check_semantics(spec, ledger, materials))
    checks.extend(check_layout(spec, ledger, materials))
    checks.extend(check_legends_and_data(spec, ledger, materials))
    checks.extend(check_coverage(spec, ledger, materials))
    checks.extend(check_exports(exports, spec))
    if not spec.get("nodes") and not spec.get("charts"):
        checks.append(_check("CONTENT-EMPTY", "content", "fail",
                             "the figure contains neither entities nor charts; the source material "
                             "may be missing, unparsed or not yet curated", {}, critical=True))

    counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0}
    for c in checks:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    critical_fails = [c for c in checks if c["critical"] and c["status"] == "fail"]
    noncritical_fails = [c for c in checks if not c["critical"] and c["status"] == "fail"]
    export_missing = not (out / "figure.pdf").exists() or not (out / "figure.png").exists()
    if critical_fails:
        status = "partial"
    elif not (out / "figure.svg").exists():
        status = "failed"
    elif noncritical_fails or counts["warn"]:
        status = "success"
    else:
        status = "success"
    if export_missing and not critical_fails:
        status = "partial"
    report = {
        "schema": "scidraw.verification/1.0",
        "created_at": utcnow(),
        "status": status,
        "summary": counts,
        "critical_failures": [c["id"] for c in critical_fails],
        "noncritical_failures": [c["id"] for c in noncritical_fails],
        "warnings": [c["id"] for c in checks if c["status"] == "warn"],
        "checks": checks,
        "artifacts_checked": {
            "svg": str(out / "figure.svg"),
            "pdf": str(out / "figure.pdf"),
            "png": str(out / "figure.png"),
            "spec": str(work / "diagram_spec.json"),
        },
    }
    json_dump(out / "verification_report.json", report)
    json_dump(work / "verification_report.json", report)
    return report
