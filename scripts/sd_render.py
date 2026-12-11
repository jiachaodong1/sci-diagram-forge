"""Render a diagram_spec.json to an editable, layered SVG.

All text stays as <text> elements (selectable, editable, not outlined).  Every
scientific element carries stable ids and data-source attributes pointing back
to the source spans, so the figure can be checked and edited object by object.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

from sd_util import ensure_dir, json_dump, json_load, norm_text, safe_id, write_text, xml_attr, xml_escape

EDGE_COLOR = "#333333"
TEXT_COLOR = "#111111"
GROUP_STROKE = "#6b6b6b"
GROUP_FILL = "#f7f7f7"


def _spans_attr(refs):
    ids = []
    for r in refs or []:
        if r.get("span"):
            ids.append(str(r["span"]))
        elif r.get("table"):
            ids.append("TABLE:" + str(r["table"]))
    return " ".join(dict.fromkeys(ids))


def _node_shape(n):
    x, y, w, h = n["x"], n["y"], n["w"], n["h"]
    shape = (n.get("shape") or "round").lower()
    if shape == "ellipse":
        return (f'<ellipse cx="{x + w/2:.2f}" cy="{y + h/2:.2f}" rx="{w/2:.2f}" ry="{h/2:.2f}" '
                f'fill="{n["fill"]}" stroke="{n["stroke"]}" stroke-width="1"/>')
    if shape == "hexagon":
        d = 7
        pts = [(x + d, y), (x + w - d, y), (x + w, y + h / 2), (x + w - d, y + h),
               (x + d, y + h), (x, y + h / 2)]
        p = " ".join(f"{px:.2f},{py:.2f}" for px, py in pts)
        return f'<polygon points="{p}" fill="{n["fill"]}" stroke="{n["stroke"]}" stroke-width="1"/>'
    if shape == "cylinder":
        ry = min(4.5, h * 0.12)
        return (f'<path d="M {x:.2f} {y+ry:.2f} L {x:.2f} {y+h-ry:.2f} A {w/2:.2f} {ry:.2f} 0 0 0 {x+w:.2f} {y+h-ry:.2f} '
                f'L {x+w:.2f} {y+ry:.2f} A {w/2:.2f} {ry:.2f} 0 0 1 {x:.2f} {y+ry:.2f} Z" '
                f'fill="{n["fill"]}" stroke="{n["stroke"]}" stroke-width="1"/>')
    if shape == "document":
        wave = min(4.0, h * 0.15)
        return (f'<path d="M {x:.2f} {y:.2f} L {x+w:.2f} {y:.2f} L {x+w:.2f} {y+h-wave:.2f} '
                f'Q {x+w*0.75:.2f} {y+h:.2f} {x+w*0.5:.2f} {y+h-wave/2:.2f} '
                f'Q {x+w*0.25:.2f} {y+h-2*wave:.2f} {x:.2f} {y+h-wave:.2f} Z" '
                f'fill="{n["fill"]}" stroke="{n["stroke"]}" stroke-width="1"/>')
    rx = 3.5 if shape in ("round", "process", "cell") else 0
    return (f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="{rx}" '
            f'fill="{n["fill"]}" stroke="{n["stroke"]}" stroke-width="1"/>')


def _node_text(n):
    lines = n.get("lines") or [n.get("label", "")]
    fs = n.get("font_pt", 8)
    lh = fs * 1.24
    total = len(lines) * lh
    cy = n["y"] + n["h"] / 2
    y0 = cy - total / 2 + lh / 2
    out = [f'<text class="node-label" x="{n["x"] + n["w"]/2:.2f}" y="{y0:.2f}" '
           f'font-family={xml_attr(n.get("font_family") or "DejaVu Sans")} '
           f'font-size="{fs:.2f}" fill="{n.get("text", TEXT_COLOR)}" text-anchor="middle">']
    for i, line in enumerate(lines):
        dy = 0 if i == 0 else lh
        out.append(f'<tspan x="{n["x"] + n["w"]/2:.2f}" dy="{dy:.2f}">{xml_escape(line)}</tspan>')
    out.append("</text>")
    return "".join(out)


def _edge_path(e):
    d = " ".join(f"{cmd} {x:.2f} {y:.2f}" for cmd, x, y in e["path"])
    attrs = [f'class="edge"', f'data-relation={xml_attr(e["id"])}',
             f'data-from={xml_attr(e["from"])}', f'data-to={xml_attr(e["to"])}',
             f'data-type={xml_attr(e["type"])}']
    if e.get("sign") is not None:
        attrs.append(f'data-sign="{e["sign"]}"')
    if e.get("source_refs"):
        attrs.append(f'data-source={xml_attr(_spans_attr(e["source_refs"]))}')
    parts = [f'<g id="edge-{safe_id(e["id"])}" {" ".join(attrs)}>']
    dash = ' stroke-dasharray="3 2.2"' if e.get("dashed") else ""
    marker = ""
    if e.get("marker_end") == "arrow":
        marker = ' marker-end="url(#arrow-end)"'
    elif e.get("marker_end") == "bar":
        marker = ' marker-end="url(#bar-end)"'
    parts.append(f'<path d="{d}" fill="none" stroke="{EDGE_COLOR}" stroke-width="0.9" '
                 f'stroke-linecap="round" stroke-linejoin="round"{dash}{marker}/>')
    if e.get("label"):
        lx, ly = e.get("label_x"), e.get("label_y")
        if lx is not None:
            parts.append(
                f'<text class="edge-label" x="{lx:.2f}" y="{ly:.2f}" font-family="inherit" '
                f'font-size="{e.get("label_font", 6.5):.2f}" fill="{TEXT_COLOR}" '
                f'text-anchor="middle" dominant-baseline="middle" '
                f'stroke="#ffffff" stroke-width="2.6" paint-order="stroke" '
                f'stroke-linejoin="round">{xml_escape(e["label"])}</text>')
    parts.append("</g>")
    return "".join(parts)


def _legend_block(legend, measurer_guess=7.0):
    if not legend:
        return ""
    out = [f'<g id="legend" class="legend" transform="translate({legend["x"]:.2f},{legend["y"]:.2f})">']
    lh = legend.get("font", 7.0) + 4.5
    y = 3.0
    t = legend.get("title")
    if t:
        out.append(f'<text x="0" y="{y + 6:.2f}" font-size="7.5" font-weight="bold" '
                   f'fill="{TEXT_COLOR}">{xml_escape(t)}</text>')
    for col in legend.get("columns", []):
        cy = y
        out.append(f'<g class="legend-col" data-title={xml_attr(col.get("title", ""))}>')
        out.append(f'<text x="{col["x"]:.2f}" y="{cy + 6:.2f}" font-size="7.5" font-weight="bold" '
                   f'fill="{TEXT_COLOR}">{xml_escape(col.get("title", ""))}</text>')
        cy += lh + 2
        for row in col.get("rows", []):
            cx = col["x"]
            for item, wid in row:
                if item.get("kind") == "swatch":
                    out.append(f'<rect x="{cx + 0.5:.2f}" y="{cy - 2.2:.2f}" width="10" height="6.5" '
                               f'rx="1.6" fill="{item.get("fill", "#ffffff")}" '
                               f'stroke="{item.get("stroke", "#333333")}" stroke-width="0.8"/>')
                    out.append(f'<text x="{cx + 14:.2f}" y="{cy + 2.4:.2f}" '
                               f'font-size="{legend.get("font", 7):.2f}" fill="{TEXT_COLOR}">'
                               f'{xml_escape(item.get("label", ""))}</text>')
                elif item.get("kind") == "glyph":
                    gx, gy = cx + 1, cy + 1
                    dash = ' stroke-dasharray="2.5 2"' if item.get("type") == "required_for" else ""
                    out.append(f'<line x1="{gx:.2f}" y1="{gy:.2f}" x2="{gx + 12:.2f}" y2="{gy:.2f}" '
                               f'stroke="{EDGE_COLOR}" stroke-width="0.9"{dash}/>')
                    glyph = item.get("glyph")
                    if glyph == "arrow":
                        out.append(f'<path d="M {gx+12:.2f} {gy:.2f} l -4 -2.2 l 0 4.4 Z" fill="{EDGE_COLOR}"/>')
                    elif glyph == "bar":
                        out.append(f'<line x1="{gx+12:.2f}" y1="{gy-2.6:.2f}" x2="{gx+12:.2f}" '
                                   f'y2="{gy+2.6:.2f}" stroke="{EDGE_COLOR}" stroke-width="1.1"/>')
                    elif glyph == "enclosure":
                        out.append(f'<rect x="{gx+5:.2f}" y="{gy-3:.2f}" width="7" height="6" rx="1" '
                                   f'fill="none" stroke="{GROUP_STROKE}" stroke-width="0.8" '
                                   f'stroke-dasharray="2 1.5"/>')
                    out.append(f'<text x="{cx + 18:.2f}" y="{cy + 2.4:.2f}" font-size="{legend.get("font", 7):.2f}" '
                               f'fill="{TEXT_COLOR}">{xml_escape(item.get("label", ""))}</text>')
                else:
                    out.append(f'<text x="{cx:.2f}" y="{cy + 2.4:.2f}" font-size="7" '
                               f'fill="{TEXT_COLOR}">{xml_escape(item.get("label", ""))}</text>')
                cx += wid
            cy += lh
        out.append("</g>")
    out.append("</g>")
    return "".join(out)


def _chart_svg(ch, parent_panel):
    out = [f'<g id="chart-{safe_id(ch["id"])}" class="chart" data-chart={xml_attr(ch["id"])} '
           f'data-table={xml_attr(ch["table"])} '
           f'data-source={xml_attr(_spans_attr(ch.get("data_source", [])))}>']
    # panel letter + title are drawn by the panel function
    for pr in ch.get("primitives", []):
        kind = pr.get("kind")
        if kind == "line":
            dash = ' stroke-dasharray="2.5 2"' if pr.get("dash") else ""
            out.append(f'<line x1="{pr["x1"]:.2f}" y1="{pr["y1"]:.2f}" x2="{pr["x2"]:.2f}" '
                       f'y2="{pr["y2"]:.2f}" stroke="{pr.get("stroke", "#333")}" '
                       f'stroke-width="{pr.get("width", 0.6):.2f}"{dash}/>')
        elif kind == "rect":
            out.append(f'<rect x="{pr["x"]:.2f}" y="{pr["y"]:.2f}" width="{pr["w"]:.2f}" '
                       f'height="{pr["h"]:.2f}" fill="{pr.get("fill", "#fff")}" '
                       f'stroke="{pr.get("stroke", "none")}" stroke-width="{pr.get("width", 0):.2f}"/>')
        elif kind == "circle":
            out.append(f'<circle cx="{pr["cx"]:.2f}" cy="{pr["cy"]:.2f}" r="{pr.get("r", 2):.2f}" '
                       f'fill="{pr.get("fill", "#333")}" stroke="{pr.get("stroke", "none")}" '
                       f'stroke-width="{pr.get("width", 0):.2f}"/>')
        elif kind == "path":
            out.append(f'<path d="{pr["d"]}" fill="{pr.get("fill", "none")}" '
                       f'stroke="{pr.get("stroke", "#333")}" stroke-width="{pr.get("width", 1):.2f}"/>')
        elif kind == "text":
            tr = ""
            if pr.get("rotate"):
                tr = f' transform="rotate({pr["rotate"]} {pr["x"]:.2f} {pr["y"]:.2f})"'
            anchor = pr.get("anchor", "middle")
            weight = ' font-weight="bold"' if pr.get("weight") == "bold" else ""
            baseline = pr.get("baseline")
            dom = ""
            if baseline == "middle":
                dom = ' dominant-baseline="middle"'
            elif baseline == "hanging":
                dom = ' dominant-baseline="hanging"'
            elif baseline == "auto":
                dom = ' dominant-baseline="auto"'
            out.append(f'<text x="{pr["x"]:.2f}" y="{pr["y"]:.2f}" font-size="{pr.get("size", 6.5):.2f}" '
                       f'fill="{pr.get("fill", TEXT_COLOR)}" text-anchor="{anchor}"{weight}{dom}{tr}>'
                       f'{xml_escape(pr.get("text", ""))}</text>')
    out.append("</g>")
    return "".join(out)


def render_spec(spec: dict, ledger: dict | None = None) -> str:
    fig = spec["figure"]
    W = fig["width_pt"]
    H = fig["height_pt"]
    wmm = W * 25.4 / 72
    hmm = H * 25.4 / 72
    font = fig.get("font_family") or "DejaVu Sans"
    out = []
    out.append('<?xml version="1.0" encoding="UTF-8"?>')
    out.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'version="1.1" width="{wmm:.3f}mm" height="{hmm:.3f}mm" '
        f'viewBox="0 0 {W:.3f} {H:.3f}" id="scidraw-figure" '
        f'font-family={xml_attr(font)} role="img">')
    out.append(f"<title>{xml_escape(fig.get('title') or 'Scientific figure')}</title>")
    out.append("<desc>Editable scientific diagram generated by scidraw. "
               "Text remains text; every element carries a stable id and data-source span.</desc>")
    # markers
    out.append('<defs>')
    out.append('<marker id="arrow-end" markerWidth="7" markerHeight="7" refX="6.2" refY="3.5" '
               'orient="auto" markerUnits="userSpaceOnUse">'
               '<path d="M 0.4 0.6 L 6.4 3.5 L 0.4 6.4 Z" fill="#333333"/></marker>')
    out.append('<marker id="bar-end" markerWidth="7" markerHeight="9" refX="1.4" refY="4.5" '
               'orient="auto" markerUnits="userSpaceOnUse">'
               '<path d="M 0.8 0.8 L 2.0 0.8 L 2.0 8.2 L 0.8 8.2 Z" '
               'fill="#333333" stroke="none"/></marker>')
    out.append("</defs>")
    # metadata
    meta = {
        "generator": "scidraw",
        "schema": spec.get("schema"),
        "case_id": spec.get("case_id"),
        "created_at": spec.get("created_at"),
        "stats": spec.get("stats"),
        "source_spans": spec.get("provenance", {}).get("source_spans_used", []),
        "editable": True,
    }
    out.append('<metadata id="scidraw-metadata">' +
               xml_escape(json.dumps(meta, ensure_ascii=False)) + "</metadata>")
    out.append(f'<rect id="canvas-background" x="0" y="0" width="{W:.2f}" height="{H:.2f}" fill="#ffffff"/>')
    # figure title and caption
    out.append('<g id="layer-text" class="layer">')
    for t in spec.get("texts", []):
        if t["kind"] == "figure_title":
            lh = t["size"] * 1.24
            for i, line in enumerate(t["lines"]):
                out.append(f'<text x="{t["x"]:.2f}" y="{t["y"] + t["size"] + i * lh:.2f}" '
                           f'font-size="{t["size"]:.2f}" font-weight="bold" fill="{TEXT_COLOR}">'
                           f'{xml_escape(line)}</text>')
        elif t["kind"] == "caption":
            lh = t["size"] * 1.3
            for i, line in enumerate(t["lines"]):
                out.append(f'<text x="{t["x"]:.2f}" y="{t["y"] + t["size"] + i * lh:.2f}" '
                           f'font-size="{t["size"]:.2f}" fill="{TEXT_COLOR}">{xml_escape(line)}</text>')
    out.append("</g>")
    # panels: headers
    out.append('<g id="layer-panels" class="layer">')
    for p in spec.get("panels", []):
        out.append(f'<g id="panel-{safe_id(p["id"])}" class="panel" data-panel={xml_attr(p["id"])}>')
        out.append(f'<text x="{p["x"]:.2f}" y="{p["y"] + 9.5:.2f}" font-size="9.5" font-weight="bold" '
                   f'fill="{TEXT_COLOR}">{xml_escape(p.get("label") or p["id"])}</text>')
        if p.get("title"):
            out.append(f'<text x="{p["x"] + 12:.2f}" y="{p["y"] + 9.5:.2f}" font-size="8.5" '
                       f'font-weight="600" fill="{TEXT_COLOR}">{xml_escape(p["title"])}</text>')
        out.append("</g>")
    out.append("</g>")
    # groups
    out.append('<g id="layer-groups" class="layer">')
    for g in spec.get("groups", []):
        out.append(f'<g id="group-{safe_id(g["id"])}" class="group" data-group={xml_attr(g["id"])} '
                   f'data-source={xml_attr(_spans_attr(g.get("source_refs", [])))}>')
        out.append(f'<rect x="{g["x"]:.2f}" y="{g["y"]:.2f}" width="{g["w"]:.2f}" height="{g["h"]:.2f}" '
                   f'rx="5" fill="{GROUP_FILL}" stroke="{GROUP_STROKE}" stroke-width="0.9" '
                   f'stroke-dasharray="4 2.6"/>')
        out.append(f'<text x="{g["x"] + 4:.2f}" y="{g["y"] + 7.2:.2f}" font-size="7" '
                   f'font-weight="bold" fill="#4a4a4a">{xml_escape(g["label"])}</text>')
        out.append("</g>")
    for enc in spec.get("enclosures", []):
        out.append(f'<g id="{safe_id(enc["id"])}" class="enclosure" data-relation={xml_attr(enc["relation"])} '
                   f'data-source={xml_attr(_spans_attr(enc.get("source_refs", [])))}>')
        out.append(f'<rect x="{enc["x"]:.2f}" y="{enc["y"]:.2f}" width="{enc["w"]:.2f}" height="{enc["h"]:.2f}" '
                   f'rx="5" fill="none" stroke="{GROUP_STROKE}" stroke-width="0.8" '
                   f'stroke-dasharray="2.5 2"/>')
        out.append(f'<text x="{enc["x"] + 3:.2f}" y="{enc["y"] + 6.4:.2f}" font-size="6.2" '
                   f'font-style="italic" fill="#555555">{xml_escape(enc["label"])}</text>')
        out.append("</g>")
    out.append("</g>")
    # edges
    out.append('<g id="layer-edges" class="layer">')
    for e in spec.get("edges", []):
        out.append(_edge_path(e))
    out.append("</g>")
    # nodes
    out.append('<g id="layer-nodes" class="layer">')
    for n in spec.get("nodes", []):
        out.append(f'<g id="node-{safe_id(n["id"])}" class="node" data-entity={xml_attr(n["id"])} '
                   f'data-type={xml_attr(n.get("type", ""))} '
                   f'data-source={xml_attr(_spans_attr(n.get("source_refs", [])))}>')
        out.append(f'<title>{xml_escape(n["label"])} — source: {xml_escape(_spans_attr(n.get("source_refs", [])) or "n/a")}</title>')
        out.append(_node_shape(n))
        out.append(_node_text(n))
        out.append("</g>")
    out.append("</g>")
    # charts (drawn before legend, after nodes irrelevant)
    out.append('<g id="layer-charts" class="layer">')
    for ch in spec.get("charts", []):
        out.append(_chart_svg(ch, None))
    out.append("</g>")
    # figure legend
    out.append('<g id="layer-legend" class="layer">')
    out.append(_legend_block(spec.get("legend")))
    out.append("</g>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def render_and_save(spec: dict, work_dir: str, ledger: dict | None = None) -> Path:
    svg = render_spec(spec, ledger)
    path = Path(work_dir) / "figure.svg"
    write_text(path, svg)
    return path


def svg_text_items(svg_text: str):
    """Extract text items (for verification) without external deps."""
    from lxml import etree

    root = etree.fromstring(svg_text.encode("utf-8"))
    ns = {"s": "http://www.w3.org/2000/svg"}
    items = []
    for el in root.iter("{http://www.w3.org/2000/svg}text"):
        txt = "".join(el.itertext()).strip()
        if not txt:
            continue
        items.append({"id": el.get("id"), "text": txt,
                      "x": el.get("x"), "y": el.get("y"),
                      "font_size": el.get("font-size"),
                      "parent_id": el.getparent().get("id") if el.getparent() is not None else None,
                      "parent_class": el.getparent().get("class") if el.getparent() is not None else None})
    return items
