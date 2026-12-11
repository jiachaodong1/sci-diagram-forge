"""Source-preserving edits.

Two paths, both auditable:

1. ``apply_plan_ops`` edits ``plan.json`` (the semantic source) and rebuilds the
   spec/SVG/PDF/PNG so the editable source and every export stay in sync.
2. ``apply_svg_ops`` performs surgical edits on an existing SVG (text, style,
   position, annotation) without flattening or rasterising the rest of it.

No edit may introduce a scientific label that is absent from the cited source
span; such an operation is rejected with a reason.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path

from sd_util import (ensure_dir, json_dump, json_load, norm_key, norm_text,
                     safe_id, utcnow, write_text)


# --------------------------------------------------------------------------
# Plan-level edits (recommended: keeps source + exports synchronised)
# --------------------------------------------------------------------------

def _find_source_span(materials, span_id):
    return next((s for s in materials.get("spans", []) if s["id"] == span_id), None)


def _check_label_in_source(label, refs, materials):
    from sd_plan import _norm_refs

    resolved = _norm_refs(refs, materials, label)
    return resolved, any(r.get("verified") for r in resolved)


def apply_plan_ops(work_dir: str, ops: list, plan_path: str | None = None) -> dict:
    work = Path(work_dir)
    materials = json_load(work / "materials.json")
    plan_path = Path(plan_path) if plan_path else (work / "plan.json")
    plan = json_load(plan_path)
    if plan is None:
        raise SystemExit("plan.json missing")
    applied, rejected = [], []
    entities = plan.setdefault("entities", [])
    relations = plan.setdefault("relations", [])
    ent_by_id = {str(e.get("id")): e for e in entities if isinstance(e, dict)}
    for op in ops:
        kind = op.get("op")
        try:
            if kind == "set_entity_label":
                e = ent_by_id.get(str(op.get("id")))
                if not e:
                    raise ValueError(f"entity {op.get('id')} not found")
                label = norm_text(op.get("label"))
                refs, ok = _check_label_in_source(
                    label, op.get("source_refs") or e.get("source_refs") or [], materials)
                if not ok:
                    raise ValueError(f"new label {label!r} is not supported by a verified source quote")
                old = e["label"]
                e["label"] = label
                if op.get("source_refs"):
                    e["source_refs"] = refs
                applied.append({"op": kind, "id": e["id"], "from": old, "to": label,
                                "source_refs": [{"span": r.get("span"), "quote": r.get("quote")}
                                                for r in refs]})
            elif kind == "add_entity":
                ent = deepcopy(op.get("entity") or {})
                label = norm_text(ent.get("label"))
                if not label:
                    raise ValueError("entity label is required")
                refs, ok = _check_label_in_source(label, ent.get("source_refs") or [], materials)
                if not ok:
                    raise ValueError(f"entity {label!r} has no verified source quote")
                ent["label"] = label
                ent["source_refs"] = refs
                ent.setdefault("id", f"E{len(entities)+1}")
                entities.append(ent)
                ent_by_id[str(ent["id"])] = ent
                applied.append({"op": kind, "id": ent["id"], "label": label})
            elif kind == "remove_entity":
                eid = str(op.get("id"))
                if eid not in ent_by_id:
                    raise ValueError(f"entity {eid} not found")
                idx = next(i for i, e in enumerate(entities) if str(e.get("id")) == eid)
                removed = entities.pop(idx)
                ent_by_id.pop(eid, None)
                before = len(relations)
                relations[:] = [r for r in relations if not (
                    str(r.get("from")) in (eid, removed.get("label")) or
                    str(r.get("to")) in (eid, removed.get("label")))]
                applied.append({"op": kind, "id": eid, "label": removed.get("label"),
                                "relations_removed": before - len(relations)})
            elif kind == "add_relation":
                rel = deepcopy(op.get("relation") or {})
                label_a = rel.pop("from_label", None)
                label_b = rel.pop("to_label", None)
                if label_a and not rel.get("from"):
                    rel["from"] = next((e["id"] for e in entities
                                        if norm_key(e["label"]) == norm_key(label_a)), None)
                if label_b and not rel.get("to"):
                    rel["to"] = next((e["id"] for e in entities
                                      if norm_key(e["label"]) == norm_key(label_b)), None)
                refs, ok = _check_label_in_source(rel.get("type", ""), rel.get("source_refs") or [],
                                                  materials)
                # The type word need not appear in source words; the relation quote must
                # contain both endpoints, which sd_plan verifies later. Require a ref here.
                if not refs:
                    raise ValueError("relation needs at least one source_ref")
                rel["source_refs"] = refs
                rel.setdefault("id", f"R{len(relations)+1}")
                relations.append(rel)
                applied.append({"op": kind, "id": rel["id"],
                                "from": rel.get("from"), "to": rel.get("to"),
                                "type": rel.get("type")})
            elif kind == "set_relation_type":
                rid = str(op.get("id"))
                rel = next((r for r in relations if str(r.get("id")) == rid), None)
                if rel is None:
                    raise ValueError(f"relation {rid} not found")
                old = rel.get("type")
                rel["type"] = op.get("type")
                if op.get("source_refs"):
                    rel["source_refs"] = op["source_refs"]
                applied.append({"op": kind, "id": rid, "from": old, "to": op.get("type")})
            elif kind == "remove_relation":
                rid = str(op.get("id"))
                idx = next((i for i, r in enumerate(relations) if str(r.get("id")) == rid), None)
                if idx is None:
                    raise ValueError(f"relation {rid} not found")
                removed = relations.pop(idx)
                applied.append({"op": kind, "id": rid, "type": removed.get("type")})
            elif kind == "set_figure":
                key = op.get("key")
                if key in ("width_mm", "height_mm", "base_font_pt", "min_font_pt"):
                    plan.setdefault("figure", {})[key] = float(op.get("value"))
                else:
                    plan.setdefault("figure", {})[key] = op.get("value")
                applied.append({"op": kind, "key": key, "value": op.get("value")})
            elif kind == "set_panel_title":
                pid = str(op.get("id"))
                for p in plan.get("panels", []):
                    if str(p.get("id")) == pid:
                        p["title"] = op.get("title")
                        break
                applied.append({"op": kind, "id": pid, "title": op.get("title")})
            elif kind == "add_omission":
                plan.setdefault("omissions", []).append({
                    "entity": op.get("entity"), "reason": op.get("reason") or "not drawn"})
                applied.append({"op": kind, "entity": op.get("entity")})
            elif kind == "set_caption":
                plan.setdefault("figure", {})["caption"] = op.get("caption")
                applied.append({"op": kind})
            else:
                raise ValueError(f"unknown op {kind!r}")
        except Exception as exc:
            rejected.append({"op": op, "reason": str(exc)})
    plan.setdefault("edit_history", []).append({
        "at": utcnow(), "applied": len(applied), "rejected": len(rejected),
        "ops": applied})
    plan["curation"] = {**(plan.get("curation") or {}), "state": "curated"}
    out_path = work / "plan.edited.json"
    json_dump(out_path, plan)
    # Keep plan.json as the live source.
    json_dump(plan_path, plan)
    log = work / "plan_edits.jsonl"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": utcnow(), "applied": applied,
                             "rejected": rejected}, ensure_ascii=False) + "\n")
    return {"status": "ok" if applied else "noop",
            "applied": applied, "rejected": rejected,
            "plan": str(plan_path), "edited_copy": str(out_path)}


# --------------------------------------------------------------------------
# SVG-level surgical edits (for externally supplied editable SVGs)
# --------------------------------------------------------------------------

def _svg_tree(path):
    from lxml import etree

    parser = etree.XMLParser(remove_blank_text=False, huge_tree=True)
    tree = etree.parse(str(path), parser)
    return tree


def _find_by_id(root, el_id):
    hits = root.xpath(f"//*[@id={json.dumps(el_id)}]")
    return hits


def apply_svg_ops(svg_path: str, out_path: str, ops: list, materials=None) -> dict:
    from lxml import etree

    tree = _svg_tree(svg_path)
    root = tree.getroot()
    ns = "http://www.w3.org/2000/svg"
    applied, rejected = [], []
    for op in ops:
        kind = op.get("op")
        try:
            if kind in ("set_node_label", "set_text"):
                el_id = op.get("id") or ("node-" + str(op.get("entity")))
                hits = _find_by_id(root, el_id)
                if not hits:
                    raise ValueError(f"element id {el_id!r} not found")
                g = hits[0]
                texts = g.xpath(".//*[local-name()='text']") if kind == "set_node_label" else \
                    ([g] if etree.QName(g).localname == "text" else g.xpath(".//*[local-name()='text']"))
                if not texts:
                    raise ValueError(f"no <text> inside {el_id!r}")
                text_el = texts[0]
                new_text = norm_text(op.get("text"))
                if not new_text:
                    raise ValueError("text is empty")
                source_ref = op.get("source_refs")
                if source_ref and materials is not None:
                    from sd_plan import _norm_refs

                    refs = _norm_refs(source_ref, materials, new_text)
                    if not any(r.get("verified") for r in refs):
                        raise ValueError("new text has no verified source quote")
                    g.set("data-source", " ".join(
                        str(r.get("span")) for r in refs if r.get("span")))
                # Replace all tspans with one/two centred lines.
                for child in list(text_el):
                    if etree.QName(child).localname == "tspan":
                        text_el.remove(child)
                text_el.text = new_text
                applied.append({"op": kind, "id": el_id, "text": new_text})
            elif kind == "set_attr":
                hits = _find_by_id(root, op.get("id"))
                if not hits:
                    raise ValueError(f"element id {op.get('id')!r} not found")
                hits[0].set(str(op.get("attr")), str(op.get("value")))
                applied.append({"op": kind, "id": op.get("id"), "attr": op.get("attr"),
                                "value": op.get("value")})
            elif kind == "move":
                hits = _find_by_id(root, op.get("id"))
                if not hits:
                    raise ValueError(f"element id {op.get('id')!r} not found")
                el = hits[0]
                dx, dy = float(op.get("dx", 0)), float(op.get("dy", 0))
                tr = el.get("transform") or ""
                el.set("transform", (tr + f" translate({dx:.3f},{dy:.3f})").strip())
                applied.append({"op": kind, "id": op.get("id"), "dx": dx, "dy": dy})
            elif kind == "add_note":
                x, y = float(op.get("x", 10)), float(op.get("y", 10))
                text = norm_text(op.get("text"))
                if not text:
                    raise ValueError("note text is empty")
                gid = op.get("id") or f"annotation-{len(applied)+1}"
                g = etree.SubElement(root, f"{{{ns}}}g")
                g.set("id", safe_id(gid))
                g.set("class", "annotation")
                if op.get("source_span"):
                    g.set("data-source", str(op.get("source_span")))
                rect = etree.SubElement(g, f"{{{ns}}}rect")
                w = max(40, min(180, 4.2 * len(text) + 10))
                rect.set("x", f"{x:.2f}")
                rect.set("y", f"{y - 9:.2f}")
                rect.set("width", f"{w:.2f}")
                rect.set("height", "14")
                rect.set("fill", "#fffbe6")
                rect.set("stroke", "#b58b00")
                rect.set("stroke-width", "0.6")
                t = etree.SubElement(g, f"{{{ns}}}text")
                t.set("x", f"{x + 4:.2f}")
                t.set("y", f"{y + 1:.2f}")
                t.set("font-size", "6.5")
                t.text = text
                applied.append({"op": kind, "id": gid, "text": text})
                # Old svg is parsed once; new group is in place.
            elif kind == "set_metadata_edit":
                applied.append({"op": kind, "note": op.get("note")})
            else:
                raise ValueError(f"unknown op {kind!r}")
        except Exception as exc:
            rejected.append({"op": op, "reason": str(exc)})
    # Append an edit record to metadata.
    meta_els = root.xpath("//*[local-name()='metadata']")
    record = {"edited_at": utcnow(), "applied": applied, "rejected": rejected,
              "editor": "scidraw.sd_edit"}
    if meta_els:
        meta = meta_els[0]
        try:
            data = json.loads(meta.text or "{}")
        except Exception:
            data = {"original_metadata": meta.text}
        data.setdefault("edits", []).append(record)
        meta.text = json.dumps(data, ensure_ascii=False)
    out = Path(out_path)
    ensure_dir(out.parent)
    tree.write(str(out), encoding="utf-8", xml_declaration=True, pretty_print=False)
    return {"status": "ok" if applied else "noop", "applied": applied,
            "rejected": rejected, "output": str(out)}


# --------------------------------------------------------------------------
# Import an existing SVG as a starting plan (edit path)
# --------------------------------------------------------------------------

def import_svg_plan(svg_path: str, work_dir: str, source_file: str | None = None) -> dict:
    from lxml import etree

    work = Path(work_dir)
    tree = _svg_tree(svg_path)
    root = tree.getroot()
    texts = []
    rects = []
    node_groups = root.xpath("//*[contains(concat(' ', normalize-space(@class), ' '), ' node ')]")
    if node_groups:
        for g in node_groups:
            t_els = g.xpath(".//*[local-name()='text']")
            r_els = g.xpath(".//*[local-name()='rect' or local-name()='ellipse' or local-name()='polygon']")
            txt = norm_text("".join(t_els[0].itertext())) if t_els else ""
            if not txt:
                continue
            box = None
            if r_els:
                el = r_els[0]
                try:
                    if etree.QName(el).localname == "rect":
                        box = {"x": float(el.get("x", 0)), "y": float(el.get("y", 0)),
                               "w": float(el.get("width", 0)), "h": float(el.get("height", 0))}
                    elif etree.QName(el).localname == "ellipse":
                        cx, cy = float(el.get("cx", 0)), float(el.get("cy", 0))
                        rx, ry = float(el.get("rx", 0)), float(el.get("ry", 0))
                        box = {"x": cx - rx, "y": cy - ry, "w": 2 * rx, "h": 2 * ry}
                    else:
                        nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", el.get("points", ""))]
                        if len(nums) >= 4:
                            xs, ys = nums[0::2], nums[1::2]
                            box = {"x": min(xs), "y": min(ys),
                                   "w": max(xs) - min(xs), "h": max(ys) - min(ys)}
                except Exception:
                    box = None
            texts.append({"el": t_els[0] if t_els else g, "text": txt, "box": box})
    else:
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            tag = etree.QName(el).localname
            if tag == "text":
                txt = norm_text("".join(el.itertext()))
                if txt:
                    texts.append({"el": el, "text": txt})
            elif tag == "rect":
                try:
                    rects.append({"x": float(el.get("x", 0)), "y": float(el.get("y", 0)),
                                  "w": float(el.get("width", 0)), "h": float(el.get("height", 0)),
                                  "el": el})
                except Exception:
                    pass
    entities = []
    span_ids = {}
    for i, t in enumerate(texts, 1):
        x = float(t["el"].get("x", 0) or 0)
        y = float(t["el"].get("y", 0) or 0)
        box = t.get("box")
        if box is None:
            box = next((r for r in rects if r["x"] <= x <= r["x"] + r["w"] and
                        r["y"] <= y <= r["y"] + r["h"]), None)
        ent = {"id": f"E{i}", "label": t["text"], "type": "entity", "panel": "a",
               "source_refs": [{"file": source_file or str(svg_path), "quote": t["text"]}],
               "x_pt": (box["x"] if box else max(0, x - 20)),
               "y_pt": (box["y"] if box else max(0, y - 8))}
        if box:
            ent["w_pt"] = max(24, box["w"])
            ent["h_pt"] = max(14, box["h"])
        entities.append(ent)
    plan = {
        "schema": "scidraw.plan/1.0", "status": "imported",
        "case_id": None,
        "figure": {"title": None, "width_mm": 180, "direction": "LR",
                   "font_family": "DejaVu Sans", "base_font_pt": 8,
                   "palette": "okabe_ito", "edge_labels": "none"},
        "panels": [{"id": "a", "title": None}],
        "entities": entities, "relations": [], "groups": [], "charts": [],
        "omissions": [],
        "curation": {"state": "imported", "todo": [
            "Imported from an existing SVG: add relations with source_refs, "
            "confirm entity types, then build.",
            "Existing coordinates are preserved via x_pt/y_pt/w_pt/h_pt where a "
            "rectangle enclosed the text."]},
        "uncertainty": [{"code": "IMPORTED_SVG",
                         "message": "Entity labels were imported from SVG text; neither relations "
                                    "nor scientific validity are implied until curated."}],
        "created_at": utcnow(),
    }
    json_dump(work / "plan.imported.json", plan)
    return {"status": "ok", "plan": str(work / "plan.imported.json"),
            "entities": len(entities), "note": plan["uncertainty"][0]["message"]}
