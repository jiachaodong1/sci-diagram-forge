"""Plan normalisation, source-anchor resolution and ledger construction.

The plan is the human/agent-editable semantic source.  This module turns it
into a verified ledger: every entity, relation, group and chart series must be
tied to a source span or table cell, or be explicitly excluded.
"""
from __future__ import annotations

import re
from pathlib import Path

from sd_util import (assign_colors, contains_label, find_quote, json_dump,
                     json_load, load_palette, norm_key, norm_text, parse_number,
                     utcnow, fuzzy_ratio)
from sd_extract import REL_SYNONYMS, guess_type

REL_VOCAB = {
    "activates": {"directed": True, "sign": 1, "marker": "arrow", "label": "activation"},
    "inhibits": {"directed": True, "sign": -1, "marker": "bar", "label": "inhibition"},
    "binds": {"directed": False, "sign": None, "marker": "none", "label": "binding"},
    "modifies": {"directed": True, "sign": None, "marker": "arrow", "label": "modification"},
    "transports": {"directed": True, "sign": None, "marker": "arrow", "label": "transport"},
    "converts": {"directed": True, "sign": None, "marker": "arrow", "label": "conversion"},
    "upstream_of": {"directed": True, "sign": None, "marker": "arrow", "label": "upstream of"},
    "required_for": {"directed": True, "sign": None, "marker": "arrow", "label": "required for"},
    "contains": {"directed": True, "sign": None, "marker": "enclosure", "label": "containment"},
    "part_of": {"directed": True, "sign": None, "marker": "enclosure", "label": "part of"},
    "regulates": {"directed": True, "sign": None, "marker": "arrow", "label": "regulation"},
    "causes": {"directed": True, "sign": None, "marker": "arrow", "label": "causes"},
    "flow": {"directed": True, "sign": None, "marker": "arrow", "label": "flow"},
    "association": {"directed": False, "sign": None, "marker": "none", "label": "association"},
}

ENTITY_TYPES = {"gene", "protein", "cell", "process", "compartment", "condition", "drug",
                "metabolite", "organism", "tissue", "measurement", "entity", "complex",
                "timepoint", "stimulus"}

PANEL_LETTERS = "abcdefghijklmnopqrstuvwxyz"


def _first(d, keys, default=None):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d[k]
    return default


def _as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _norm_refs(raw, materials, entity_label=None):
    """Resolve arbitrary source_ref forms to verified evidence dicts."""
    refs = []
    for item in _as_list(raw):
        ref = {"raw": item}
        span_id = None
        quote = None
        file = None
        table_ref = None
        if isinstance(item, str):
            if re.fullmatch(r"S\d{3,6}", item):
                span_id = item
            else:
                quote = item
        elif isinstance(item, dict):
            span_id = item.get("span") or item.get("span_id") or item.get("id")
            quote = item.get("quote") or item.get("text") or item.get("evidence") or item.get("excerpt")
            file = item.get("file") or item.get("source") or item.get("document")
            if item.get("table") or item.get("table_id"):
                table_ref = {"table": item.get("table") or item.get("table_id"),
                             "row": item.get("row"), "column": item.get("column"),
                             "value": item.get("value")}
            if span_id and not re.fullmatch(r"S\d{3,6}", str(span_id)):
                # maybe a locator or table id
                if str(span_id).startswith("T"):
                    table_ref = {"table": str(span_id).split(":")[0],
                                 "row": item.get("row"), "column": item.get("column")}
                span_id = None
        span_map = materials.get("_span_map")
        if span_map is None:
            span_map = {s["id"]: s for s in materials.get("spans", [])}
            materials["_span_map"] = span_map
        span = span_map.get(span_id) if span_id else None
        if span is None and quote:
            best = None
            best_ratio = 0.0
            for s in materials.get("spans", []):
                if file and s.get("file") != file:
                    continue
                mode, ratio, _a, _b = find_quote(quote, s["text"])
                if mode and ratio > best_ratio:
                    best, best_ratio = s, ratio
            if best is not None:
                span = best
        if span is not None:
            q = quote or span["text"]
            mode, ratio, _a, _b = find_quote(q, span["text"])
            if (not mode or ratio < 0.90) and quote:
                # The supplied span id may be stale; look for the quote elsewhere.
                best, best_ratio = None, 0.0
                for cand in materials.get("spans", []):
                    cmode, cratio, _c, _d = find_quote(quote, cand["text"])
                    if cmode and cratio > best_ratio:
                        best, best_ratio = cand, cratio
                if best is not None and best_ratio >= 0.90:
                    span, mode, ratio = best, "relocated", best_ratio
            span_id = span["id"]
            ref = {"span": span_id, "file": span.get("file"), "locator": span.get("locator"),
                   "quote": norm_text(q)[:600], "match": mode or "none", "ratio": round(ratio, 3),
                   "verified": bool(mode) and ratio >= 0.90}
            if entity_label and not contains_label(q, entity_label):
                # entity label may be an abbreviation expanded in the span
                if not contains_label(span["text"], entity_label):
                    ref["label_in_quote"] = False
                else:
                    ref["label_in_span"] = True
        elif table_ref is not None:
            tref = _resolve_table_ref(table_ref, materials)
            if tref:
                ref = tref
            else:
                ref = {"table": table_ref.get("table"), "verified": False, "quote": quote}
        elif quote:
            ref = {"quote": norm_text(quote)[:600], "span": None, "verified": False,
                   "match": "unresolved"}
        else:
            continue
        refs.append(ref)
    return refs


def _resolve_table_ref(tref, materials):
    tid = str(tref.get("table") or "").strip()
    table = next((t for t in materials.get("tables", []) if t["id"] == tid), None)
    if table is None:
        table = next((t for t in materials.get("tables", [])
                      if str(tref.get("table")) in (t.get("file"), Path(t.get("file", "")).name)), None)
    if table is None:
        return None
    out = {"table": table["id"], "file": table.get("file"), "verified": True,
           "match": "table", "quote": f"Table {table['id']}"}
    row = tref.get("row")
    col = tref.get("column")
    if row is not None and col is not None:
        try:
            ci = _find_column(table, col)
            ri = int(row) - 1 if int(row) >= 1 else int(row)
            val = table["rows"][ri][ci]
            out.update({"row": int(row), "column": table["columns"][ci]["name"], "value": val,
                        "quote": str(val)})
            if tref.get("value") is not None and norm_text(str(tref["value"])) != norm_text(str(val)):
                out["verified"] = False
                out["reason"] = "value_mismatch"
        except Exception:
            out["verified"] = False
            out["reason"] = "bad_cell"
    return out


def _find_column(table, name):
    if name is None:
        raise KeyError("column missing")
    for i, c in enumerate(table["columns"]):
        if c["name"] == name or c["label"] == name or norm_key(c["name"]) == norm_key(name):
            return i
    raise KeyError(name)


def _find_table(plan_chart, materials):
    tid = plan_chart.get("table") or plan_chart.get("table_id") or plan_chart.get("data")
    if isinstance(tid, dict):
        tid = tid.get("table") or tid.get("table_id") or tid.get("id")
    tables = materials.get("tables", [])
    if tid:
        for t in tables:
            if str(tid) == t["id"] or str(tid) == t.get("file") or Path(str(t.get("file", ""))).name == str(tid):
                return t
        for t in tables:
            if str(tid).lower() in str(t.get("file", "")).lower():
                return t
    # Fall back only when there is exactly one table.
    if len(tables) == 1:
        return tables[0]
    # Or when a sheet name matches.
    return None


def _annotate_relation(rel):
    rtype = norm_text(_first(rel, ["type", "kind", "relationship", "interaction"], "")).lower()
    rtype = REL_SYNONYMS.get(rtype, rtype)
    rtype = re.sub(r"[\s\-]+", "_", rtype)
    if rtype in ("downstream_of",):
        rel["from"], rel["to"] = rel.get("to"), rel.get("from")
        rtype = "upstream_of"
    if rtype not in REL_VOCAB:
        # Last chance: choose by sign/verb fragment.
        blob = norm_text(str(rel)).lower()
        for k in ("inhibit", "repress", "suppress", "activate", "promot", "induce", "bind"):
            if k in blob:
                rtype = "inhibits" if k in ("inhibit", "repress", "suppress") else (
                    "binds" if k == "bind" else "activates")
                break
        else:
            rtype = rtype or "association"
    meta = REL_VOCAB.get(rtype, REL_VOCAB["association"])
    rel["type"] = rtype
    rel["directed"] = bool(rel.get("directed", meta["directed"]))
    if "sign" in rel and rel["sign"] is not None:
        try:
            rel["sign"] = int(rel["sign"])
        except Exception:
            rel["sign"] = meta["sign"]
    else:
        rel["sign"] = meta["sign"]
    rel["marker"] = meta["marker"]
    return rel


def normalize_plan(plan: dict, materials: dict) -> dict:
    """Return a normalised plan + ledger; writes nothing."""
    warnings: list[dict] = []
    uncertainty: list[dict] = []

    fig = plan.setdefault("figure", {}) or {}
    cons = materials.get("constraints", {})
    fig.setdefault("width_mm", cons.get("width_mm") or 180)
    fig.setdefault("direction", str(cons.get("direction") or "LR").upper())
    if fig["direction"] not in ("LR", "TB", "BT", "RL"):
        fig["direction"] = "LR"
    fig.setdefault("font_family", cons.get("font_family") or "DejaVu Sans")
    fig.setdefault("base_font_pt", 8)
    fig.setdefault("palette", cons.get("palette") or "okabe_ito")
    fig.setdefault("journal", cons.get("journal"))
    fig.setdefault("caption", None)
    fig.setdefault("edge_labels", "none")
    fig.setdefault("title", None)
    fig.setdefault("subtitle", None)
    fig["width_mm"] = float(fig.get("width_mm") or 180)

    # ---------------- panels ----------------
    panels = []
    for i, p in enumerate(_as_list(plan.get("panels"))):
        if isinstance(p, str):
            p = {"title": p}
        pid = str(p.get("id") or PANEL_LETTERS[i])
        panels.append({"id": pid, "title": p.get("title"), "label": p.get("label", pid)})
    panel_ids = {p["id"] for p in panels}

    def ensure_panel(pid):
        pid = str(pid or "a")
        if pid not in panel_ids:
            panels.append({"id": pid, "title": None, "label": pid})
            panel_ids.add(pid)
        return pid

    # ---------------- entities ----------------
    entities = []
    seen_ids = set()
    label_to_id = {}
    raw_entities = []
    if isinstance(plan.get("entities"), dict):
        for k, v in plan["entities"].items():
            if isinstance(v, dict):
                v.setdefault("id", k)
                raw_entities.append(v)
            else:
                raw_entities.append({"id": k, "label": str(v)})
    else:
        raw_entities = _as_list(plan.get("entities"))
    for i, e in enumerate(raw_entities):
        if not isinstance(e, dict):
            continue
        eid = str(e.get("id") or e.get("key") or f"E{i+1}")
        label = norm_text(_first(e, ["label", "name", "text", "title"], ""))
        if not label:
            warnings.append({"code": "ENTITY_NO_LABEL", "message": f"entity {eid} has no label; dropped"})
            continue
        if eid in seen_ids:
            n = 2
            while f"{eid}_{n}" in seen_ids:
                n += 1
            eid = f"{eid}_{n}"
        seen_ids.add(eid)
        etype = norm_text(_first(e, ["type", "entity_type", "kind"], "entity")).lower()
        if etype not in ENTITY_TYPES:
            etype = guess_type(label)
        group = _first(e, ["group", "groups", "parent", "container"])
        if isinstance(group, list):
            group = group[0] if group else None
        refs = _norm_refs(_first(e, ["source_refs", "sources", "provenance", "evidence", "refs"], []),
                          materials, label)
        # If no ref was supplied, look the label up in the source text.
        if not refs:
            hit = find_label_span(label, materials)
            if hit:
                refs = [{"span": hit["id"], "file": hit.get("file"), "locator": hit.get("locator"),
                         "quote": hit["text"][:300], "match": "label_lookup", "ratio": 1.0,
                         "verified": True, "label_in_span": True}]
        anchored = any(r.get("verified") for r in refs)
        ent = {"id": eid, "label": label, "type": etype,
               "panel": ensure_panel(e.get("panel")), "group": group,
               "aliases": [norm_text(a) for a in _as_list(e.get("aliases")) if norm_text(a)],
               "source_refs": refs, "anchored": anchored,
               "shape": e.get("shape")}
        if e.get("omit") or e.get("excluded"):
            plan.setdefault("omissions", []).append({
                "entity": label, "reason": e.get("omit_reason") or e.get("excluded") or "marked omitted"})
            continue
        if not refs:
            refs = []
        label_to_id.setdefault(norm_key(label), eid)
        for a in ent["aliases"]:
            label_to_id.setdefault(norm_key(a), eid)
        entities.append(ent)
    # resolve group refs later (after groups are known)
    entity_ids = {e["id"] for e in entities}

    # ---------------- groups ----------------
    groups = []
    group_ids = set()
    raw_groups = plan.get("groups") or plan.get("containers") or []
    if isinstance(raw_groups, dict):
        raw_groups = [dict(id=k, **(v if isinstance(v, dict) else {"label": v}))
                      for k, v in raw_groups.items()]
    for i, g in enumerate(_as_list(raw_groups)):
        if not isinstance(g, dict):
            continue
        gid = str(g.get("id") or f"G{i+1}")
        label = norm_text(_first(g, ["label", "name", "title"], ""))
        if not label:
            continue
        if gid in group_ids:
            continue
        group_ids.add(gid)
        members = []
        for m in _as_list(_first(g, ["members", "children", "contains", "entities", "members_ids"], [])):
            if isinstance(m, dict):
                m = m.get("id") or m.get("label")
            m = str(m)
            if m in entity_ids:
                members.append(m)
            elif norm_key(m) in label_to_id:
                members.append(label_to_id[norm_key(m)])
            else:
                hit = next((e for e in entities if norm_key(e["label"]) == norm_key(m)), None)
                if hit:
                    members.append(hit["id"])
                else:
                    warnings.append({"code": "GROUP_MEMBER_MISSING",
                                     "message": f"group {gid} member '{m}' is not an entity; ignored"})
        refs = _norm_refs(_first(g, ["source_refs", "sources", "evidence", "refs"], []), materials, label)
        if not refs:
            hit = find_label_span(label, materials)
            if hit:
                refs = [{"span": hit["id"], "file": hit.get("file"), "locator": hit.get("locator"),
                         "quote": hit["text"][:300], "match": "label_lookup", "ratio": 1.0,
                         "verified": True, "label_in_span": True}]
        groups.append({"id": gid, "label": label,
                       "kind": norm_text(g.get("kind") or g.get("type") or "compartment").lower(),
                       "panel": ensure_panel(g.get("panel")),
                       "members": list(dict.fromkeys(members)),
                       "source_refs": refs,
                       "anchored": any(r.get("verified") for r in refs)})
    group_map = {g["id"]: g for g in groups}
    # Normalise entity.group references (id, label, or list)
    for e in entities:
        g = e.get("group")
        if isinstance(g, list):
            g = g[0] if g else None
        if g is None:
            continue
        gs = str(g)
        if gs in group_map:
            e["group"] = gs
        elif norm_key(gs) in {norm_key(gg["label"]): gg["id"] for gg in groups}.keys():
            e["group"] = {norm_key(gg["label"]): gg["id"] for gg in groups}[norm_key(gs)]
        else:
            e["group"] = None
    # Add implicit members from entity.group and remove members claimed twice.
    assigned = {}
    for g in groups:
        for m in g["members"]:
            if m in assigned and assigned[m] != g["id"]:
                warnings.append({"code": "MULTI_GROUP", "message":
                                 f"entity {m} is in {assigned[m]} and {g['id']}; keeping {assigned[m]}"})
                g["members"].remove(m)
            else:
                assigned[m] = g["id"]
    for e in entities:
        if e.get("group"):
            g = group_map.get(e["group"])
            if g and e["id"] not in g["members"]:
                g["members"].append(e["id"])
                assigned[e["id"]] = g["id"]

    # ---------------- relations ----------------
    relations = []
    seen_rel = set()
    for i, r in enumerate(_as_list(plan.get("relations"))):
        if not isinstance(r, dict):
            continue
        rid = str(r.get("id") or f"R{i+1}")
        a = _first(r, ["from", "source", "subject", "src", "parent"])
        b = _first(r, ["to", "target", "object", "dst", "child"])
        if isinstance(a, dict):
            a = a.get("id") or a.get("label")
        if isinstance(b, dict):
            b = b.get("id") or b.get("label")
        a, b = str(a) if a is not None else "", str(b) if b is not None else ""
        if a not in entity_ids and norm_key(a) in label_to_id:
            a = label_to_id[norm_key(a)]
        if b not in entity_ids and norm_key(b) in label_to_id:
            b = label_to_id[norm_key(b)]
        if a not in entity_ids or b not in entity_ids:
            warnings.append({"code": "REL_ENDPOINT_MISSING",
                             "message": f"relation {rid} endpoint missing ({a!r} -> {b!r}); dropped"})
            continue
        r = _annotate_relation(dict(r))
        # containment types are authored as groups normally; if one slips in,
        # keep it but mark it so the renderer uses an enclosure, never an arrow.
        refs = _norm_refs(_first(r, ["source_refs", "sources", "provenance", "evidence", "refs"], []),
                          materials, None)
        anchored = any(x.get("verified") for x in refs)
        # Quote must mention both endpoints (or their aliases) for a strong anchor.
        label_a = next(e["label"] for e in entities if e["id"] == a)
        label_b = next(e["label"] for e in entities if e["id"] == b)
        quote_ok = False
        for ref in refs:
            q = ref.get("quote") or ""
            if (contains_label(q, label_a) and contains_label(q, label_b)) or \
                    (contains_label(q, norm_key(label_a)) and contains_label(q, norm_key(label_b))):
                quote_ok = True
                ref["both_endpoints"] = True
            else:
                ref["both_endpoints"] = False
        key = (a, b, r["type"])
        if key in seen_rel:
            continue
        seen_rel.add(key)
        rel = {"id": rid, "from": a, "to": b, "type": r["type"],
               "directed": r["directed"], "sign": r["sign"], "marker": r["marker"],
               "label": r.get("label"), "source_refs": refs, "anchored": anchored,
               "quote_has_endpoints": quote_ok}
        if not anchored:
            warnings.append({"code": "REL_UNANCHORED",
                             "message": f"relation {rid} ({label_a} -> {label_b}) has no verified source quote"})
        relations.append(rel)
    # conflicts: same ordered pair positive + negative
    pair_signs: dict[tuple, list] = {}
    for r in relations:
        if r["type"] in ("activates", "inhibits"):
            pair_signs.setdefault((r["from"], r["to"]), []).append(r)
    for (a, b), rs in pair_signs.items():
        if {r["type"] for r in rs} == {"activates", "inhibits"}:
            uncertainty.append({"code": "REL_CONFLICT",
                                "message": f"conflicting activation and inhibition for {a} -> {b}; "
                                           f"resolve with distinct conditions or omit one edge",
                                "relations": [r["id"] for r in rs]})

    # Materialise simple containment relations as groups (only when no group exists).
    groups, entities, relations = _materialise_containment(groups, entities, relations, warnings)
    group_map = {g["id"]: g for g in groups}

    # ---------------- charts ----------------
    charts = []
    palette = load_palette(str(fig.get("palette") or "okabe_ito"))
    global_colors: dict[str, str] = {}
    for i, c in enumerate(_as_list(plan.get("charts"))):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or f"C{i+1}")
        ctype = norm_text(_first(c, ["type", "chart_type", "kind", "plot"], "bar")).lower()
        ctype = {"barplot": "bar", "bar_chart": "bar", "line_chart": "line", "lineplot": "line",
                 "scatterplot": "scatter", "dotplot": "dot", "heat_map": "heatmap"}.get(ctype, ctype)
        if ctype not in ("bar", "line", "scatter", "dot", "heatmap"):
            ctype = "bar"
        table = _find_table(c, materials)
        if table is None:
            warnings.append({"code": "CHART_TABLE_MISSING",
                             "message": f"chart {cid}: data table not found; chart skipped"})
            continue
        cols = table["columns"]
        # x column
        xname = _first(c, ["x", "x_column", "category", "categories", "x_col"], None)
        if isinstance(xname, dict):
            xname = xname.get("column") or xname.get("name")
        xi = None
        if xname is not None:
            try:
                xi = _find_column(table, xname)
            except KeyError:
                warnings.append({"code": "CHART_X_MISSING",
                                 "message": f"chart {cid}: x column {xname!r} not in table {table['id']}"})
        if xi is None:
            xi = 0
        # series
        series_in = _first(c, ["series", "y", "columns", "values", "y_columns"], None)
        series_cols = []
        if isinstance(series_in, dict):
            series_in = [dict(column=k, **(v if isinstance(v, dict) else {"name": v}))
                         for k, v in series_in.items()]
        if isinstance(series_in, list) and series_in:
            for s in series_in:
                if isinstance(s, str):
                    s = {"column": s}
                if not isinstance(s, dict):
                    continue
                cname = s.get("column") or s.get("name") or s.get("y")
                try:
                    ci = _find_column(table, cname)
                except KeyError:
                    warnings.append({"code": "CHART_SERIES_MISSING",
                                     "message": f"chart {cid}: series column {cname!r} not found"})
                    continue
                series_cols.append({"ci": ci, "column": cols[ci]["name"],
                                    "name": norm_text(s.get("name") or s.get("label") or
                                                      cols[ci]["label"]),
                                    "label": norm_text(s.get("label") or cols[ci]["label"]),
                                    "unit": norm_text(s.get("unit") or cols[ci].get("unit") or "") or None})
        else:
            for ci, col in enumerate(cols):
                if ci != xi and col.get("numeric") and not re.search(r"(?:_sd|_sem|_se|_err|_ci|_std)$", col["name"], re.I):
                    series_cols.append({"ci": ci, "column": col["name"], "name": col["label"],
                                        "label": col["label"], "unit": col.get("unit")})
        if not series_cols:
            warnings.append({"code": "CHART_NO_SERIES",
                             "message": f"chart {cid}: no valid numeric series; chart skipped"})
            continue
        # ensure numeric data exists
        def col_values(ci):
            out = []
            for row in table["rows"]:
                v = parse_number(row[ci]) if ci < len(row) else None
                if v is not None:
                    out.append(v)
            return out
        good_series = []
        for s in series_cols:
            vals = col_values(s["ci"])
            if len(vals) == 0:
                warnings.append({"code": "CHART_EMPTY_SERIES",
                                 "message": f"chart {cid}: column {s['column']} has no numeric values"})
                continue
            s["n"] = len(vals)
            good_series.append(s)
        if not good_series:
            continue
        series_cols = good_series
        color_by = str(_first(c, ["color_by", "colour_by", "color"], "series") or "series").lower()
        xcol = cols[xi]
        x_is_numeric = bool(xcol.get("numeric"))
        # Category values in row order (deduped, blanks dropped).
        categories = []
        for row in table["rows"]:
            v = norm_text(row[xi]) if xi < len(row) else ""
            if v and v not in categories:
                categories.append(v)
        # palette assignment
        if color_by == "category" and categories:
            global_colors = assign_colors(categories, palette, global_colors)
            palette_map = {k: global_colors[k] for k in categories}
        else:
            labels = [s["name"] for s in series_cols]
            global_colors = assign_colors(labels, palette, global_colors)
            palette_map = {k: global_colors[k] for k in labels}
        chart = {
            "id": cid, "panel": ensure_panel(c.get("panel") or "b"), "type": ctype,
            "title": c.get("title"), "table": table["id"], "table_file": table.get("file"),
            "x": xcol["name"], "x_index": xi, "x_label": norm_text(c.get("x_label") or xcol["label"]),
            "x_unit": norm_text(c.get("x_unit") or xcol.get("unit") or "") or None,
            "y_label": norm_text(c.get("y_label") or series_cols[0]["label"]),
            "y_unit": norm_text(c.get("y_unit") or series_cols[0]["unit"] or "") or None,
            "series": [{"column": s["column"], "column_index": s["ci"], "name": s["name"],
                        "label": s["label"], "unit": s["unit"], "color": palette_map.get(s["name"])}
                       for s in series_cols],
            "color_by": color_by if color_by in ("category", "series") else "series",
            "categories": categories,
            "palette_map": palette_map,
            "x_is_numeric": x_is_numeric,
            "source_refs": [{"table": table["id"], "file": table.get("file"), "verified": True,
                             "match": "table", "quote": f"Table {table['id']}",
                             "span": table.get("span")}],
            "aggregation": "none",
        }
        # Optional error columns: match <series>_sd/_sem/_err/_ci
        errors = []
        for s in chart["series"]:
            for suffix in ("_sd", "_sem", "_se", "_err", "_ci", "_std"):
                for j, col in enumerate(cols):
                    if col["name"].lower() == s["column"].lower() + suffix and col.get("numeric"):
                        errors.append({"series": s["name"], "column": col["name"],
                                       "column_index": j, "unit": s["unit"]})
        chart["error_columns"] = errors
        charts.append(chart)

    # ---------------- coverage ----------------
    expected = [str(x) for x in _as_list(plan.get("expected_entities")) if str(x).strip()]
    coverage = []
    for label in expected:
        ek = norm_key(label)
        found = next((e for e in entities if norm_key(e["label"]) == ek or
                      any(norm_key(a) == ek for a in e.get("aliases", []))), None)
        omitted = next((o for o in _as_list(plan.get("omissions"))
                        if isinstance(o, dict) and norm_key(str(o.get("entity", ""))) == ek), None)
        in_source = find_label_span(label, materials) is not None
        coverage.append({"expected": label,
                         "status": "covered" if found else ("omitted" if omitted else
                                                           ("missing" if in_source else "not_in_source")),
                         "entity": found["id"] if found else None,
                         "reason": omitted.get("reason") if omitted else None})
    for item in coverage:
        if item["status"] == "missing":
            warnings.append({"code": "COVERAGE_MISSING",
                             "message": f"expected entity '{item['expected']}' appears in source but is not in the figure"})

    ledger = {
        "schema": "scidraw.ledger/1.0",
        "case_id": plan.get("case_id") or materials.get("identity", {}).get("case_id"),
        "created_at": utcnow(),
        "figure": fig,
        "panels": panels,
        "entities": entities,
        "relations": relations,
        "groups": groups,
        "charts": charts,
        "coverage": coverage,
        "omissions": _as_list(plan.get("omissions")),
        "warnings": warnings,
        "uncertainty": uncertainty + _as_list(plan.get("uncertainty")),
        "curation": plan.get("curation") or {"state": "unknown"},
    }
    return ledger


def _materialise_containment(groups, entities, relations, warnings):
    """Convert simple contains/part_of edges into groups when unambiguous."""
    if not relations:
        return groups, entities, relations
    degree = {}
    for r in relations:
        if r["type"] not in ("contains", "part_of"):
            degree[r["from"]] = degree.get(r["from"], 0) + 1
            degree[r["to"]] = degree.get(r["to"], 0) + 1
    entity_ids = {e["id"] for e in entities}
    group_by_label = {norm_key(g["label"]): g for g in groups}
    member_of = {m for g in groups for m in g["members"]}
    removed = set()
    for r in relations:
        if r["type"] not in ("contains", "part_of"):
            continue
        parent, child = (r["from"], r["to"]) if r["type"] == "contains" else (r["to"], r["from"])
        if parent not in entity_ids or child not in entity_ids:
            continue
        if child in member_of:
            removed.add(r["id"])
            continue
        pe = next(e for e in entities if e["id"] == parent)
        g = group_by_label.get(norm_key(pe["label"]))
        if g is None and degree.get(parent, 0) <= 1:
            gid = "G%d_auto" % (len(groups) + 1)
            g = {"id": gid, "label": pe["label"], "kind": "complex", "panel": pe["panel"],
                 "members": [], "source_refs": pe.get("source_refs", [])[:1],
                 "anchored": pe.get("anchored", False), "auto_from_relation": r["id"]}
            groups.append(g)
            group_by_label[norm_key(pe["label"])] = g
        if g is not None:
            if child not in g["members"]:
                g["members"].append(child)
            member_of.add(child)
            removed.add(r["id"])
            # Parent is represented by the group only when it has no other edges.
            if degree.get(parent, 0) <= 1:
                pe["represented_by_group"] = g["id"]
    if removed:
        relations = [r for r in relations if r["id"] not in removed]
    # Drop entities represented solely by a group.
    drop = {e["id"] for e in entities if e.get("represented_by_group")}
    if drop:
        relations = [r for r in relations if r["from"] not in drop and r["to"] not in drop]
        entities = [e for e in entities if e["id"] not in drop]
        for g in groups:
            g["members"] = [m for m in g["members"] if m not in drop]
    return groups, entities, relations


def find_label_span(label: str, materials: dict):
    """Find the shortest span containing label (exact, then key match)."""
    if not label:
        return None
    exact = []
    key_hits = []
    for s in materials.get("spans", []):
        if contains_label(s["text"], label):
            exact.append(s)
        elif len(norm_key(label)) >= 4 and norm_key(label) in norm_key(s["text"]):
            key_hits.append(s)
    pool = exact or key_hits
    if not pool:
        return None
    return min(pool, key=lambda s: len(s["text"]))


def build_ledger(work_dir: str, plan_path: str | None = None) -> tuple[dict, dict]:
    work = Path(work_dir)
    materials = json_load(work / "materials.json", None)
    if materials is None:
        raise SystemExit("materials.json missing: run intake first")
    if plan_path:
        plan = json_load(plan_path, None)
    else:
        plan = json_load(work / "plan.json", None) or json_load(work / "plan.draft.json", None)
    if plan is None:
        raise SystemExit("plan.json / plan.draft.json missing: run bootstrap first")
    ledger = normalize_plan(plan, materials)
    json_dump(work / "ledger.json", ledger)
    json_dump(work / "plan.normalized.json", {**plan, "figure": ledger["figure"],
                                              "panels": ledger["panels"]})
    return ledger, materials


def plan_summary(ledger: dict) -> dict:
    return {
        "entities": len(ledger["entities"]),
        "relations": len(ledger["relations"]),
        "groups": len(ledger["groups"]),
        "charts": len(ledger["charts"]),
        "anchored_entities": sum(1 for e in ledger["entities"] if e["anchored"]),
        "anchored_relations": sum(1 for r in ledger["relations"] if r["anchored"]),
        "warnings": len(ledger["warnings"]),
        "uncertainty": len(ledger["uncertainty"]),
    }
