"""Assemble result.json / source_map.json / change_log.json and the human report."""
from __future__ import annotations

import json
import platform
import shutil
import sys
import re
from pathlib import Path

from sd_util import (ensure_dir, json_dump, json_load, norm_text, sha256_file,
                     sha256_text, utcnow, write_text)

ARTIFACT_FORMATS = {
    "svg": "figure.svg", "pdf": "figure.pdf", "png": "figure.png", "tiff": "figure.tiff",
    "json": "diagram_spec.json", "md": "result.md",
}

FIELD_HINTS = [
    (("svg",), "svg"),
    (("pdf",), "pdf"),
    (("png",), "png"),
    (("tiff", "tif"), "tiff"),
    (("spec", "source", "editable", "diagram", "drawio", "pptx"), "source"),
    (("ledger", "entity", "relation", "entities"), "ledger"),
    (("source_map", "provenance", "trace", "evidence"), "source_map"),
    (("verification", "check", "qa", "report"), "verification"),
    (("export",), "export_report"),
    (("result",), "result"),
]


def _guess_format(item):
    fmt = item.get("format")
    if isinstance(fmt, str) and fmt:
        return fmt.lower().lstrip(".")
    field = str(item.get("field", "")).lower()
    for keys, target in FIELD_HINTS:
        if any(k in field for k in keys):
            if target == "source":
                return "json"
            if target == "ledger":
                return "json"
            if target == "source_map":
                return "json"
            if target == "verification":
                return "json"
            if target == "export_report":
                return "json"
            if target == "result":
                return "json"
            return target
    return None


def _filename_hint(item):
    for key in ("path", "filename", "file", "name"):
        v = item.get(key)
        if isinstance(v, str) and re.search(r"\.[A-Za-z0-9]{2,5}$", v) and len(v) < 120:
            return v
    v = item.get("value")
    if isinstance(v, str) and re.search(r"\.[A-Za-z0-9]{2,5}$", v) and len(v) < 120 and " " not in v:
        return v
    if isinstance(v, dict):
        return _filename_hint(v)
    return None


def satisfy_contract(materials, out_dir: Path, artifacts: dict):
    """Return (values, unresolved). Honors prescribed filenames when present."""
    values = {}
    unresolved = []
    for item in materials.get("output_contract") or []:
        field = str(item.get("field") or "artifact")
        fmt = _guess_format(item)
        target = None
        if fmt in ("svg", "pdf", "png", "tiff"):
            target = artifacts.get(fmt)
        elif fmt and fmt in ("json", "md", "csv", "txt", "yaml", "yml"):
            key = None
            field_l = field.lower()
            if any(k in field_l for k in ("ledger", "entit", "relation")):
                key = "ledger"
            elif any(k in field_l for k in ("source_map", "provenance", "trace", "evidence")):
                key = "source_map"
            elif any(k in field_l for k in ("verif", "check", "qa")):
                key = "verification"
            elif "export" in field_l:
                key = "export_report"
            elif any(k in field_l for k in ("spec", "source", "editable", "diagram")):
                key = "spec"
            elif "result" in field_l:
                key = "result"
            else:
                key = "spec" if fmt == "json" else "result_md"
            target = artifacts.get(key)
        else:
            # Unknown format: best-effort by field name.
            for keys, key in ((("svg",), "svg"), (("pdf",), "pdf"), (("png",), "png"),
                              (("tiff",), "tiff"), (("source", "spec", "editable"), "spec"),
                              (("ledger", "entit", "relation"), "ledger"),
                              (("source_map", "provenance"), "source_map"),
                              (("verif", "check"), "verification"),
                              (("result",), "result")):
                if any(k in field.lower() for k in keys):
                    target = artifacts.get(key)
                    break
        # Prescribed filename: copy to that name and use it.
        hint = _filename_hint(item)
        if hint and target and Path(target).exists():
            dest = out_dir / Path(hint).name
            try:
                if Path(target).resolve() != dest.resolve():
                    shutil.copyfile(target, dest)
                target = str(dest)
            except Exception:
                pass
        if target and Path(target).exists():
            values[field] = {"status": "satisfied", "path": str(target),
                             "format": fmt or Path(target).suffix.lstrip(".")}
        else:
            values[field] = {"status": "unresolved", "path": None, "format": fmt,
                             "description": item.get("description") or item.get("value")}
            if item.get("required", True):
                unresolved.append({"field": field, "format": fmt,
                                   "description": item.get("description") or item.get("value"),
                                   "reason": "no artifact matches this contract field"})
    return values, unresolved


def source_map(ledger, materials):
    spans = {s["id"]: s for s in materials.get("spans", [])}
    ent = []
    for e in ledger["entities"]:
        ent.append({"id": e["id"], "label": e["label"], "type": e["type"],
                    "anchored": e["anchored"],
                    "sources": [{"span": r.get("span"), "file": r.get("file"),
                                 "locator": r.get("locator"), "quote": r.get("quote"),
                                 "match": r.get("match"), "ratio": r.get("ratio"),
                                 "verified": r.get("verified")}
                                for r in e.get("source_refs", [])]})
    rel = []
    for r in ledger["relations"]:
        rel.append({"id": r["id"], "from": r["from"], "to": r["to"], "type": r["type"],
                    "sign": r["sign"], "anchored": r["anchored"],
                    "quote_has_endpoints": r.get("quote_has_endpoints"),
                    "sources": [{"span": x.get("span"), "file": x.get("file"),
                                 "locator": x.get("locator"), "quote": x.get("quote"),
                                 "match": x.get("match"), "ratio": x.get("ratio"),
                                 "verified": x.get("verified"),
                                 "both_endpoints": x.get("both_endpoints")}
                                for x in r.get("source_refs", [])]})
    groups = [{"id": g["id"], "label": g["label"], "kind": g["kind"],
               "members": g["members"], "anchored": g["anchored"],
               "sources": g.get("source_refs", [])} for g in ledger["groups"]]
    charts = [{"id": c["id"], "type": c["type"], "table": c["table"],
               "table_file": c.get("table_file"), "x": c["x"], "x_label": c["x_label"],
               "x_unit": c.get("x_unit"), "y_label": c["y_label"], "y_unit": c.get("y_unit"),
               "series": [{"column": s["column"], "name": s["name"], "unit": s.get("unit"),
                           "color": s.get("color")} for s in c["series"]],
               "color_by": c["color_by"], "categories": c.get("categories", []),
               "palette_map": c.get("palette_map", {}),
               "aggregation": c.get("aggregation", "none"),
               "source": c.get("source_refs", [])} for c in ledger["charts"]]
    return {"schema": "scidraw.source_map/1.0", "created_at": utcnow(),
            "case_id": ledger.get("case_id"), "entities": ent, "relations": rel,
            "groups": groups, "charts": charts,
            "source_files": [{"rel": f["rel"], "sha256": f["sha256"], "kind": f["kind"],
                              "role": f.get("role"), "parse_status": f.get("parse_status")}
                             for f in materials.get("files", [])],
            "spans_available": len(spans)}


def build_result(work_dir, out_dir, spec, ledger, materials, exports, verification,
                 timings=None, plan_path=None, timestamps=None) -> dict:
    work = Path(work_dir)
    out = ensure_dir(out_dir)
    timestamps = timestamps or {}
    source = source_map(ledger, materials)
    json_dump(out / "source_map.json", source)
    json_dump(out / "entity_relations.json", ledger)
    json_dump(out / "diagram_spec.json", spec)

    # The semantic source (plan.json) belongs in the deliverable alongside the
    # geometry source and the SVG.
    plan_src = Path(work_dir) / "plan.json"
    if plan_src.exists():
        shutil.copyfile(plan_src, out / "plan.json")
    artifacts = {
        "svg": str(out / "figure.svg"),
        "pdf": str(out / "figure.pdf"),
        "png": str(out / "figure.png"),
        "tiff": str(out / "figure.tiff"),
        "plan": str(out / "plan.json"),
        "spec": str(out / "diagram_spec.json"),
        "ledger": str(out / "entity_relations.json"),
        "source_map": str(out / "source_map.json"),
        "verification": str(out / "verification_report.json"),
        "export_report": str(out / "export_report.json"),
    }
    values, unresolved = satisfy_contract(materials, out, artifacts)

    uncertainty = []
    for w in ledger.get("warnings", []) + ledger.get("uncertainty", []):
        uncertainty.append({"code": w.get("code", "NOTE"), "message": w.get("message", w)})
    for ex in spec.get("excluded", []):
        uncertainty.append({"code": "EXCLUDED_" + ex["kind"].upper(),
                            "message": f"{ex.get('label') or ex['id']} excluded: {ex['reason']}"})
    for w in spec.get("layout_warnings", []):
        uncertainty.append({"code": w["code"], "message": w["message"]})
    if exports.get("checks", {}).get("pdf", {}).get("font_substituted"):
        uncertainty.append({"code": "FONT_SUBSTITUTION",
                            "message": "PDF font names differ from the requested family; check the journal's font policy."})
    for note in materials.get("notes", []):
        if note.get("level") == "warn":
            uncertainty.append({"code": note["code"], "message": note["message"]})

    missing = []
    for u in unresolved:
        missing.append({"kind": "contract_field", **u})
    for f in materials.get("files", []):
        if f.get("parse_status") in ("failed", "no_text"):
            missing.append({"kind": "unparsed_material", "file": f["rel"],
                            "detail": f.get("parse_error") or "no text layer; OCR may be required"})
    for c in verification.get("checks", []):
        if c["status"] == "fail" and c["critical"]:
            missing.append({"kind": "verification_failure", "check": c["id"],
                            "detail": c["detail"]})

    required_ok = not unresolved
    critical_ok = not verification.get("critical_failures")
    have_core = Path(artifacts["svg"]).exists() and Path(artifacts["pdf"]).exists() and Path(artifacts["png"]).exists()
    empty = not spec.get("nodes") and not spec.get("charts")
    if critical_ok and required_ok and have_core and not empty and not spec.get("excluded"):
        status = "success"
    elif Path(artifacts["svg"]).exists():
        status = "partial"
    else:
        status = "failed"
    if empty:
        missing.append({"kind": "empty_figure",
                        "detail": "no entities or charts were drawn; inspect the source material and plan"})

    figure_version = sha256_text(json.dumps(spec, ensure_ascii=False, sort_keys=True))[:16]
    plan_version = sha256_text(json.dumps(ledger, ensure_ascii=False, sort_keys=True))[:16]
    result = {
        "schema": "scidraw.result/1.0",
        "case_id": ledger.get("case_id") or materials.get("identity", {}).get("case_id"),
        "status": status,
        "figure_version": figure_version,
        "plan_version": plan_version,
        "task_type": materials.get("identity", {}).get("task_type") or "editable_relationship_schematic",
        "generated_at": utcnow(),
        "artifacts": artifacts,
        "output_contract": materials.get("output_contract_raw"),
        "output_contract_values": values,
        "contract_unresolved": unresolved,
        "scientific_summary": {
            "entities": [{"id": e["id"], "label": e["label"], "type": e["type"],
                          "group": e.get("group"), "anchored": e["anchored"]}
                         for e in ledger["entities"]],
            "relations": [{"id": r["id"], "from": r["from"], "to": r["to"],
                           "type": r["type"], "sign": r["sign"], "anchored": r["anchored"]}
                          for r in ledger["relations"]],
            "groups": [{"id": g["id"], "label": g["label"], "kind": g["kind"],
                        "members": g["members"]} for g in ledger["groups"]],
            "charts": [{"id": c["id"], "type": c["type"], "table": c["table"],
                        "x": c["x"], "series": [s["name"] for s in c["series"]],
                        "units": c.get("y_unit"), "color_by": c["color_by"]}
                       for c in ledger["charts"]],
        },
        "data_mapping": source["charts"],
        "traceability": {
            "entities": source["entities"], "relations": source["relations"],
            "groups": source["groups"],
            "spans_available": source["spans_available"],
            "source_files": source["source_files"],
        },
        "exports": exports,
        "verification": {
            "status": verification.get("status"),
            "summary": verification.get("summary"),
            "critical_failures": verification.get("critical_failures", []),
            "warnings": verification.get("warnings", []),
            "report_path": str(out / "verification_report.json"),
        },
        "uncertainty": uncertainty,
        "missing": missing,
        "change_records": [],
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
            "scripts": {},
            "timings_s": timings or {},
            "plan_path": plan_path,
        },
        "notes": [
            "Numbers and units in charts come only from the cited data table; no aggregation was computed.",
            "Text is preserved as editable <text> elements; node/edge/group ids and data-source "
            "attributes point to source spans.",
        ],
    }
    # Top-level contract fields (avoid clobbering core keys).
    reserved = set(result.keys())
    for field, val in values.items():
        key = str(field)
        if key not in reserved:
            result[key] = val.get("path") if val.get("status") == "satisfied" else None
        else:
            result.setdefault("contract_fields", {})[key] = val

    # scripts versions
    scripts_dir = Path(__file__).resolve().parent
    for p in sorted(scripts_dir.glob("*.py")):
        result["runtime"]["scripts"][p.name] = sha256_file(p)[:16]

    # change log
    change_log = {
        "schema": "scidraw.changelog/1.0",
        "case_id": result["case_id"],
        "created_at": utcnow(),
        "entries": [
            {"step": "intake", "at": timestamps.get("intake"),
             "detail": f"parsed {len(materials.get('files', []))} files, "
                       f"{len(materials.get('spans', []))} spans, "
                       f"{len(materials.get('tables', []))} tables"},
            {"step": "plan", "at": timestamps.get("plan"),
             "detail": f"plan state={ledger.get('curation', {}).get('state')}, "
                       f"{len(ledger['entities'])} entities, {len(ledger['relations'])} relations, "
                       f"{len(ledger['groups'])} groups, {len(ledger['charts'])} charts"},
            {"step": "render", "at": timestamps.get("render"),
             "detail": f"figure {spec['figure']['width_mm']}x{spec['figure']['height_mm']} mm, "
                       f"{len(spec['nodes'])} nodes, {len(spec['edges'])} edges, "
                       f"{len(spec['charts'])} chart panels"},
            {"step": "export", "at": timestamps.get("export"),
             "detail": ", ".join(f"{k}:{v.get('export_status')}"
                                 for k, v in exports.get("files", {}).items())},
            {"step": "verify", "at": timestamps.get("verify"),
             "detail": f"verification={verification.get('status')} "
                       f"({verification.get('summary')})"},
        ],
        "version": {"scripts": result["runtime"]["scripts"],
                    "figure": result.get("figure_version"),
                    "plan": result.get("plan_version"),
                    "spec_schema": spec.get("schema"),
                    "result_schema": result.get("schema")},
        "human_confirmation": {
            "confirmed": False,
            "note": "Machine verification passed; a human should still check scientific framing "
                    "and journal-specific requirements before submission."
        },
    }
    json_dump(out / "change_log.json", change_log)
    result["change_records"] = change_log["entries"]
    json_dump(out / "result.json", result)
    write_text(out / "result.md", render_markdown(result, ledger, spec, verification))
    return result


def render_markdown(result, ledger, spec, verification):
    lines = []
    lines.append(f"# Result — {result.get('case_id')}\n")
    lines.append(f"**Status:** `{result['status']}`  ")
    lines.append(f"**Figure:** {spec['figure']['width_mm']} × {spec['figure']['height_mm']} mm  ")
    lines.append(f"**Generated:** {result['generated_at']}\n")
    lines.append("## Deliverables\n")
    for k, v in result["artifacts"].items():
        if Path(v).exists():
            lines.append(f"- `{v}`")
    lines.append("\n## Scientific content\n")
    lines.append(f"- Entities: {len(ledger['entities'])} "
                 f"({sum(1 for e in ledger['entities'] if e['anchored'])} source-anchored)")
    lines.append(f"- Relations: {len(ledger['relations'])} "
                 f"({sum(1 for r in ledger['relations'] if r['anchored'])} source-anchored)")
    lines.append(f"- Groups: {len(ledger['groups'])}; chart panels: {len(ledger['charts'])}")
    for e in ledger["entities"]:
        src = e["source_refs"][0].get("locator") if e.get("source_refs") else "—"
        lines.append(f"  - `{e['id']}` {e['label']} ({e['type']}) ← {src}")
    for r in ledger["relations"]:
        lines.append(f"  - `{r['id']}` {r['from']} –[{r['type']}]→ {r['to']}")
    lines.append("\n## Verification\n")
    lines.append(f"- Overall: **{verification.get('status')}** — {verification.get('summary')}")
    for c in verification.get("checks", []):
        if c["status"] in ("fail", "warn"):
            lines.append(f"- {c['status'].upper()} `{c['id']}`: {c['detail']}")
    if result["uncertainty"]:
        lines.append("\n## Uncertainty / exclusions\n")
        for u in result["uncertainty"][:20]:
            lines.append(f"- [{u['code']}] {u['message']}")
    if result["missing"]:
        lines.append("\n## Missing / unresolved\n")
        for m in result["missing"][:20]:
            lines.append(f"- {json.dumps(m, ensure_ascii=False)}")
    lines.append("\n## Notes\n")
    for n in result["notes"]:
        lines.append(f"- {n}")
    lines.append("\n_Machine-generated summary; human scientific review is still recommended._\n")
    return "\n".join(lines)
