"""Deterministic layout engine: plan -> geometry spec.

Coordinates are in PDF points.  The output ``diagram_spec.json`` is the
geometry source of truth; the SVG renderer and the PDF fallback both read it.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

from sd_plan import REL_VOCAB
from sd_util import (assign_colors, clamp, ensure_dir, json_dump, load_palette,
                     mm_to_pt, nice_ticks, fmt_num, path_length, path_points,
                     rects_overlap, seg_intersects_rect, simplify_path,
                     TextMeasurer, wrap_text, norm_text, parse_number, utcnow)

# Visual constants (pt)
MARGIN = 6.0
PANEL_HEAD = 13.0
PANEL_GAP = 9.0
NODE_PAD_X = 5.0
NODE_PAD_Y = 3.6
NODE_MIN_W = 34.0
NODE_MIN_H = 20.0
RANK_GAP_LR = 30.0
RANK_GAP_TB = 22.0
PEER_GAP_SAME_GROUP = 6.0
PEER_GAP_DIFF_GROUP = 14.0
GROUP_PAD = 7.0
GROUP_LABEL_H = 9.0
STROKE = 0.9
EDGE_COLOR = "#333333"
TEXT_COLOR = "#111111"
GRID_COLOR = "#e3e3e3"

FONT_NODE = 8.0
FONT_EDGE = 6.5
FONT_LEGEND = 7.0
FONT_TICK = 6.5
FONT_AXIS = 7.0
FONT_PANEL = 9.0
FONT_FIG_TITLE = 10.0
FONT_CAPTION = 6.8


def tint(hex_color: str, amount: float) -> str:
    """Mix a colour with white; amount=0 -> original, 1 -> white."""
    h = hex_color.lstrip("#")
    if len(h) != 6:
        return hex_color
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    r = int(r + (255 - r) * amount)
    g = int(g + (255 - g) * amount)
    b = int(b + (255 - b) * amount)
    return "#%02x%02x%02x" % (r, g, b)


def _type_color_map(entities, palette):
    types = []
    for e in entities:
        if e["type"] not in types:
            types.append(e["type"])
    return assign_colors(types, palette)


def _node_size(e, measurer, font_pt, max_text_w):
    lines = wrap_text(e["label"], max_text_w, font_pt, measurer)
    tw = max((measurer.width(l, font_pt) for l in lines), default=0)
    lh = measurer.line_height(font_pt)
    w = max(NODE_MIN_W, tw + 2 * NODE_PAD_X)
    h = max(NODE_MIN_H, len(lines) * lh + 2 * NODE_PAD_Y)
    shape = (e.get("shape") or "").lower()
    if shape in ("ellipse", "hexagon", "diamond"):
        w *= 1.14
        h *= 1.12
    return lines, w, h


def _build_graph(nodes, relations):
    """Return adjacency, back-edge ids and rank per node id."""
    ids = [n["id"] for n in nodes]
    idx = {nid: i for i, nid in enumerate(ids)}
    directed = [r for r in relations if r["directed"] and r["marker"] != "enclosure"
                and r["from"] in idx and r["to"] in idx and r["from"] != r["to"]]
    adj = {nid: [] for nid in ids}
    radj = {nid: [] for nid in ids}
    for r in directed:
        adj[r["from"]].append((r["to"], r["id"]))
        radj[r["to"]].append((r["from"], r["id"]))
    # DFS back-edge detection (iterative).
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {nid: WHITE for nid in ids}
    back = set()
    for root in ids:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(adj[root]))]
        color[root] = GRAY
        while stack:
            u, it = stack[-1]
            advanced = False
            for v, rid in it:
                if color[v] == GRAY:
                    back.add(rid)
                elif color[v] == WHITE:
                    color[v] = GRAY
                    stack.append((v, iter(adj[v])))
                    advanced = True
                    break
            if not advanced:
                color[u] = BLACK
                stack.pop()
    dag = [r for r in directed if r["id"] not in back]
    # Longest-path ranks on the DAG.
    indeg = {nid: 0 for nid in ids}
    for r in dag:
        indeg[r["to"]] += 1
    rank = {nid: 0 for nid in ids}
    queue = [nid for nid in ids if indeg[nid] == 0]
    processed = 0
    while queue:
        u = queue.pop(0)
        processed += 1
        for r in dag:
            if r["from"] == u:
                rank[r["to"]] = max(rank[r["to"]], rank[u] + 1)
                indeg[r["to"]] -= 1
                if indeg[r["to"]] == 0:
                    queue.append(r["to"])
    if processed < len(ids):
        for nid in ids:
            rank[nid] = max(rank[nid], 0)
    return adj, radj, back, rank


def _order_layers(layers, radj, adj, group_of, group_order):
    """Barycenter sweeps; group-aware ordering keeps group members together."""
    pos = {}
    for layer in layers.values():
        for i, nid in enumerate(layer):
            pos[nid] = i
    for _sweep in range(4):
        for r in sorted(layers):
            layer = layers[r]
            if not layer:
                continue
            scored = []
            for i, nid in enumerate(layer):
                nb = [pos[x] for x, _rid in radj.get(nid, []) if x in pos]
                nb2 = [pos[x] for x, _rid in adj.get(nid, []) if x in pos]
                vals = nb + nb2
                bary = sum(vals) / len(vals) if vals else i
                scored.append((group_order.get(group_of.get(nid), 999), bary, i, nid))
            scored.sort()
            layers[r] = [x[3] for x in scored]
            for i, nid in enumerate(layers[r]):
                pos[nid] = i
    return layers


def _route_forward_lr(s, t, obstacles, feedback=False, bbox=None, level=0,
                      sy_frac=0.5, ty_frac=0.5):
    if feedback:
        bottom = max((o["y"] + o["h"] for o in obstacles), default=s["y"] + s["h"])
        ch = bottom + 8 + level * 5
        sx, sy = s["x"] + s["w"] / 2, s["y"] + s["h"]
        tx, ty = t["x"] + t["w"] / 2, t["y"] + t["h"]
        path = [("M", sx, sy), ("L", sx, ch), ("L", tx, ch), ("L", tx, ty)]
        return simplify_path(path), ch
    sx, sy = s["x"] + s["w"], s["y"] + s["h"] * sy_frac
    tx, ty = t["x"], t["y"] + t["h"] * ty_frac
    stub1, stub2 = sx + 5, tx - 5
    if abs(sy - ty) < 0.5 and not any(seg_intersects_rect((sx, sy), (tx, ty), o, 1.5) for o in obstacles):
        return [("M", sx, sy), ("L", tx, ty)], sy
    mid_candidates = []
    base = (stub1 + stub2) / 2
    mid_candidates.append(base)
    for d in (8, -8, 14, -14, 22, -22, 30, -30):
        mid_candidates.append(base + d)
    best = None
    for mid in mid_candidates:
        if mid <= stub1 - 1 or mid >= stub2 + 1:
            continue
        path = [("M", sx, sy), ("L", stub1, sy), ("L", mid, sy),
                ("L", mid, ty), ("L", stub2, ty), ("L", tx, ty)]
        if not _path_hits(path, obstacles):
            best = path
            break
    if best is None:
        # route above or below every obstacle
        top = min((o["y"] for o in obstacles), default=min(sy, ty))
        bot = max((o["y"] + o["h"] for o in obstacles), default=max(sy, ty))
        for ch in (top - 9, bot + 9, top - 16, bot + 16):
            path = [("M", sx, sy), ("L", stub1, sy), ("L", stub1, ch),
                    ("L", stub2, ch), ("L", stub2, ty), ("L", tx, ty)]
            if not _path_hits(path, obstacles):
                best = path
                break
        if best is None:
            best = [("M", sx, sy), ("L", stub1, sy), ("L", base, sy),
                    ("L", base, ty), ("L", stub2, ty), ("L", tx, ty)]
    return simplify_path(best), ty


def _route_forward_tb(s, t, obstacles, feedback=False, bbox=None, level=0,
                      sx_frac=0.5, tx_frac=0.5):
    if feedback:
        right = max((o["x"] + o["w"] for o in obstacles), default=s["x"] + s["w"])
        ch = right + 8 + level * 5
        sx, sy = s["x"] + s["w"], s["y"] + s["h"] / 2
        tx, ty = t["x"] + t["w"], t["y"] + t["h"] / 2
        path = [("M", sx, sy), ("L", ch, sy), ("L", ch, ty), ("L", tx, ty)]
        return simplify_path(path), ch
    sx, sy = s["x"] + s["w"] * sx_frac, s["y"] + s["h"]
    tx, ty = t["x"] + t["w"] * tx_frac, t["y"]
    stub1, stub2 = sy + 5, ty - 5
    if abs(sx - tx) < 0.5 and not any(seg_intersects_rect((sx, sy), (tx, ty), o, 1.5) for o in obstacles):
        return [("M", sx, sy), ("L", tx, ty)], sx
    base = (stub1 + stub2) / 2
    cands = [base] + [base + d for d in (8, -8, 14, -14, 22, -22)]
    for mid in cands:
        if mid <= stub1 - 1 or mid >= stub2 + 1:
            continue
        path = [("M", sx, sy), ("L", sx, stub1), ("L", sx, mid),
                ("L", tx, mid), ("L", tx, stub2), ("L", tx, ty)]
        if not _path_hits(path, obstacles):
            return simplify_path(path), tx
    left = min((o["x"] for o in obstacles), default=min(sx, tx))
    right = max((o["x"] + o["w"] for o in obstacles), default=max(sx, tx))
    for ch in (left - 9, right + 9, left - 16, right + 16):
        path = [("M", sx, sy), ("L", sx, stub1), ("L", ch, stub1),
                ("L", ch, stub2), ("L", tx, stub2), ("L", tx, ty)]
        if not _path_hits(path, obstacles):
            return simplify_path(path), ch
    path = [("M", sx, sy), ("L", sx, stub1), ("L", sx, base),
            ("L", tx, base), ("L", tx, stub2), ("L", tx, ty)]
    return simplify_path(path), tx


def _path_hits(path, obstacles):
    pts = path_points(path, 1.5)
    for i in range(len(pts) - 1):
        for o in obstacles:
            if seg_intersects_rect(pts[i], pts[i + 1], o, 1.2):
                return True
    return False


def _point_on_path(path, frac=0.5):
    total = path_length(path)
    target = total * frac
    cur = None
    acc = 0.0
    for cmd, x, y in path:
        if cmd == "M":
            cur = (x, y)
            continue
        x0, y0 = cur
        d = math.hypot(x - x0, y - y0)
        if acc + d >= target and d > 0:
            r = (target - acc) / d
            return x0 + (x - x0) * r, y0 + (y - y0) * r, (x - x0), (y - y0)
        acc += d
        cur = (x, y)
    if cur:
        return cur[0], cur[1], 1.0, 0.0
    return 0.0, 0.0, 1.0, 0.0


def layout_schematic(ledger, avail_w, font_pt, measurer, direction):
    """Lay out entities/groups/relations in local coordinates; return dict."""
    entities = [e for e in ledger["entities"] if e.get("_included", True)]
    relations = [r for r in ledger["relations"] if r.get("_included", True)]
    if not entities:
        return None
    palette = load_palette(ledger["figure"].get("palette", "okabe_ito"))
    type_colors = _type_color_map(entities, palette)
    max_text_w = clamp(avail_w * 0.17, 42, 80)
    nodes = []
    for e in entities:
        lines, w, h = _node_size(e, measurer, font_pt, max_text_w)
        nodes.append({"id": e["id"], "entity": e["id"], "label": e["label"],
                      "type": e["type"], "lines": lines, "font_pt": font_pt,
                      "w": w, "h": h, "fill": tint(type_colors[e["type"]], 0.82),
                      "stroke": type_colors[e["type"]], "text": TEXT_COLOR,
                      "shape": e.get("shape") or "round",
                      "source_refs": e.get("source_refs", []),
                      "panel": e.get("panel")})
    node_by_id = {n["id"]: n for n in nodes}
    # Keep only relations whose endpoints survived.
    rels = []
    for r in relations:
        if r["from"] in node_by_id and r["to"] in node_by_id and r["from"] != r["to"]:
            rels.append(r)
    adj, radj, back, rank = _build_graph(nodes, rels)
    # ordering
    group_of = {}
    group_order = {}
    for g in ledger["groups"]:
        for m in g["members"]:
            if m in node_by_id and m not in group_of:
                group_of[m] = g["id"]
                group_order.setdefault(g["id"], len(group_order))
    ranked = {}
    for nid, rk in rank.items():
        ranked.setdefault(rk, []).append(nid)
    layers = {rk: list(v) for rk, v in ranked.items()}
    layers = _order_layers(layers, radj, adj, group_of, group_order)

    # sizes per layer
    if direction in ("TB", "BT"):
        # Ranks run downward; nodes within a row are laid out left-to-right.
        row_height = {rk: max(node_by_id[nid]["h"] for nid in layer)
                      for rk, layer in layers.items() if layer}
        y_cursor = 0.0
        for rk in sorted(layers):
            layer = layers[rk]
            if not layer:
                continue
            total_w = sum(node_by_id[nid]["w"] for nid in layer) + \
                sum(PEER_GAP_SAME_GROUP if group_of.get(layer[i]) == group_of.get(layer[i + 1])
                    else PEER_GAP_DIFF_GROUP for i in range(len(layer) - 1))
            x = -total_w / 2
            for i, nid in enumerate(layer):
                n = node_by_id[nid]
                n["x"] = x
                n["y"] = y_cursor + (row_height[rk] - n["h"]) / 2
                x += n["w"] + (PEER_GAP_SAME_GROUP if i + 1 < len(layer) and
                               group_of.get(layer[i]) == group_of.get(layer[i + 1])
                               else PEER_GAP_DIFF_GROUP)
            y_cursor += row_height[rk] + RANK_GAP_TB
        max_x = max((n["x"] + n["w"] for n in nodes), default=0)
    else:
        layer_width = {}
        for rk, layer in layers.items():
            layer_width[rk] = max((node_by_id[nid]["w"] for nid in layer), default=0)
        x_cursor = 0.0
        for rk in sorted(layers):
            layer = layers[rk]
            if not layer:
                continue
            total_h = sum(node_by_id[nid]["h"] for nid in layer) + \
                sum(PEER_GAP_SAME_GROUP if group_of.get(layer[i]) == group_of.get(layer[i + 1])
                    else PEER_GAP_DIFF_GROUP for i in range(len(layer) - 1))
            y = -total_h / 2
            for i, nid in enumerate(layer):
                n = node_by_id[nid]
                n["x"] = x_cursor + (layer_width[rk] - n["w"]) / 2
                n["y"] = y
                y += n["h"] + (PEER_GAP_SAME_GROUP if i + 1 < len(layer) and
                               group_of.get(layer[i]) == group_of.get(layer[i + 1]) else PEER_GAP_DIFF_GROUP)
            x_cursor += layer_width[rk] + RANK_GAP_LR
        max_x = max((n["x"] + n["w"] for n in nodes), default=0)
    # shift to positive origin
    min_x = min(n["x"] for n in nodes)
    min_y = min(n["y"] for n in nodes)
    for n in nodes:
        n["x"] -= min_x
        n["y"] -= min_y
    # apply explicit geometry overrides
    for e in entities:
        if any(k in e for k in ("x_pt", "y_pt", "w_pt", "h_pt")):
            n = node_by_id[e["id"]]
            if "x_pt" in e:
                n["x"] = float(e["x_pt"])
            if "y_pt" in e:
                n["y"] = float(e["y_pt"])
            if "w_pt" in e:
                n["w"] = float(e["w_pt"])
            if "h_pt" in e:
                n["h"] = float(e["h_pt"])
    # groups
    groups_out = []
    members_rect = {}
    for g in ledger["groups"]:
        members = [m for m in g["members"] if m in node_by_id]
        if not members:
            continue
        xs = [node_by_id[m]["x"] for m in members]
        ys = [node_by_id[m]["y"] for m in members]
        x2 = [node_by_id[m]["x"] + node_by_id[m]["w"] for m in members]
        y2 = [node_by_id[m]["y"] + node_by_id[m]["h"] for m in members]
        r = {"id": g["id"], "label": g["label"], "kind": g.get("kind", "compartment"),
             "members": members,
             "x": min(xs) - GROUP_PAD, "y": min(ys) - GROUP_PAD - GROUP_LABEL_H,
             "w": max(x2) - min(xs) + 2 * GROUP_PAD,
             "h": max(y2) - min(ys) + 2 * GROUP_PAD + GROUP_LABEL_H,
             "source_refs": g.get("source_refs", [])}
        need_w = measurer.width(g["label"], 7.0, bold=True) + 12
        if r["w"] < need_w:
            r["w"] = need_w
        groups_out.append(r)
        members_rect[g["id"]] = r
    # expand origin if groups go negative
    gx = [g["x"] for g in groups_out]
    gy = [g["y"] for g in groups_out]
    shift_x = max(0.0, -min(gx)) if gx else 0.0
    shift_y = max(0.0, -min(gy)) if gy else 0.0
    if shift_x or shift_y:
        for n in nodes:
            n["x"] += shift_x
            n["y"] += shift_y
        for g in groups_out:
            g["x"] += shift_x
            g["y"] += shift_y
    # edges
    obstacles = [{"x": n["x"], "y": n["y"], "w": n["w"], "h": n["h"]} for n in nodes]
    edges = []
    max_extent_y = max((n["y"] + n["h"] for n in nodes), default=0)
    max_extent_x = max((n["x"] + n["w"] for n in nodes), default=0)
    # Distribute anchors when several edges share a face, so arrowheads and
    # inhibition bars do not stack on the same point.
    in_groups: dict[str, list] = {}
    out_groups: dict[str, list] = {}
    for r in rels:
        if r["marker"] == "enclosure":
            continue
        in_groups.setdefault(r["to"], []).append(r["id"])
        out_groups.setdefault(r["from"], []).append(r["id"])
    feedback_level = 0
    for r in rels:
        s, t = node_by_id[r["from"]], node_by_id[r["to"]]
        if r["marker"] == "enclosure":
            continue
        feedback = r["id"] in back
        if feedback:
            sy_frac = sx_frac = 0.5
            ty_frac = tx_frac = 0.5
            in_idx = out_idx = 0
            in_n = out_n = 1
        else:
            in_list = in_groups.get(r["to"], [r["id"]])
            out_list = out_groups.get(r["from"], [r["id"]])
            in_idx = in_list.index(r["id"])
            out_idx = out_list.index(r["id"])
            in_n, out_n = len(in_list), len(out_list)
            sy_frac = (out_idx + 1) / (out_n + 1)
            ty_frac = (in_idx + 1) / (in_n + 1)
            sx_frac = (out_idx + 1) / (out_n + 1)
            tx_frac = (in_idx + 1) / (in_n + 1)
        if direction in ("TB", "BT"):
            path, _ch = _route_forward_tb(s, t, obstacles, feedback=feedback,
                                          level=feedback_level,
                                          sx_frac=sx_frac, tx_frac=tx_frac)
        else:
            path, _ch = _route_forward_lr(s, t, obstacles, feedback=feedback,
                                          level=feedback_level,
                                          sy_frac=sy_frac, ty_frac=ty_frac)
        if feedback:
            feedback_level += 1
        ys = [p[2] for p in path]
        xs = [p[1] for p in path]
        max_extent_y = max(max_extent_y, max(ys) if ys else 0)
        max_extent_x = max(max_extent_x, max(xs) if xs else 0)
        mx, my, dx, dy = _point_on_path(path, 0.5)
        label = None
        style = ledger["figure"].get("edge_labels", "none")
        if r["type"] == "activates":
            label = "+" if style in ("sign", "both") else (
                REL_VOCAB["activates"]["label"] if style in ("type", "both") else None)
        elif r["type"] == "inhibits":
            label = "−" if style in ("sign", "both") else (
                REL_VOCAB["inhibits"]["label"] if style in ("type", "both") else None)
        elif style in ("type", "both"):
            label = REL_VOCAB.get(r["type"], {}).get("label")
        if label:
            perp = (-dy, dx)
            nlen = math.hypot(*perp) or 1.0
            lx = mx + perp[0] / nlen * 5
            ly = my + perp[1] / nlen * 5
            lw = measurer.width(label, FONT_EDGE)
            lx = clamp(lx, lw / 2 + 2, max_extent_x - lw / 2 - 2)
        else:
            lx = ly = None
        edges.append({"id": r["id"], "relation": r["id"], "from": r["from"], "to": r["to"],
                      "type": r["type"], "sign": r["sign"], "directed": r["directed"],
                      "marker": r["marker"], "marker_end": r["marker"],
                      "path": [[c, round(x, 2), round(y, 2)] for c, x, y in path],
                      "dashed": bool(feedback or r["type"] == "required_for"),
                      "label": label, "label_x": lx, "label_y": ly,
                      "label_font": FONT_EDGE,
                      "source_refs": r.get("source_refs", []),
                      "both_endpoints": r.get("quote_has_endpoints", False)})
    # enclosure relations (contains / part_of)
    enclosures = []
    used_children = set()
    for r in rels:
        if r["marker"] != "enclosure":
            continue
        parent, child = (r["from"], r["to"]) if r["type"] == "contains" else (r["to"], r["from"])
        if child not in node_by_id or parent not in node_by_id:
            continue
        # If the child already sits in a group named like the parent, skip.
        if any(g["label"] and parent in node_by_id and
               norm_text(g["label"]) == norm_text(node_by_id[parent]["label"])
               for g in groups_out):
            continue
        if child in used_children:
            continue
        used_children.add(child)
        cn = node_by_id[child]
        pn = node_by_id[parent]
        enclosures.append({
            "id": "ENC-" + r["id"], "relation": r["id"], "parent": parent, "child": child,
            "label": "part of " + pn["label"], "type": r["type"],
            "x": cn["x"] - 5, "y": cn["y"] - 5 - GROUP_LABEL_H,
            "w": cn["w"] + 10, "h": cn["h"] + 10 + GROUP_LABEL_H,
            "source_refs": r.get("source_refs", []),
        })
    # bbox
    max_x = max([max_extent_x] + [g["x"] + g["w"] for g in groups_out] +
                [e["x"] + e["w"] for e in enclosures] + [n["x"] + n["w"] for n in nodes])
    max_y = max([max_extent_y] + [g["y"] + g["h"] for g in groups_out] +
                [e["y"] + e["h"] for e in enclosures] + [n["y"] + n["h"] for n in nodes])
    min_all_x = min([n["x"] for n in nodes] + [g["x"] for g in groups_out] +
                    [e["x"] for e in enclosures])
    min_all_y = min([n["y"] for n in nodes] + [g["y"] for g in groups_out] +
                    [e["y"] for e in enclosures])
    # normalise
    for item in nodes + groups_out + enclosures:
        item["x"] -= min_all_x
        item["y"] -= min_all_y
    for e in edges:
        e["path"] = [[c, x - min_all_x, y - min_all_y] for c, x, y in e["path"]]
        if e.get("label_x") is not None:
            e["label_x"] -= min_all_x
            e["label_y"] -= min_all_y
    width = max_x - min_all_x
    height = max_y - min_all_y
    # legends (figure-level) for entity types and relation types
    type_items = [{"label": t, "fill": tint(type_colors[t], 0.82), "stroke": type_colors[t],
                   "kind": "swatch", "shape": "round"} for t in type_colors]
    rel_types = []
    for r in rels:
        if r["type"] not in rel_types:
            rel_types.append(r["type"])
    rel_items = [{"label": REL_VOCAB.get(t, {}).get("label", t), "kind": "glyph",
                  "glyph": REL_VOCAB.get(t, {}).get("marker", "arrow"), "type": t}
                 for t in rel_types]
    return {"nodes": nodes, "edges": edges, "groups": groups_out, "enclosures": enclosures,
            "width": width, "height": height, "type_items": type_items,
            "relation_items": rel_items, "font_pt": font_pt}


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------

def _series_values(table, ci):
    out = []
    for row in table["rows"]:
        v = parse_number(row[ci]) if ci < len(row) else None
        if v is not None:
            out.append(v)
    return out


def _legend_layout(items, measurer, max_width, font_pt=FONT_LEGEND):
    """Return (rows, col_widths, height) for a horizontal legend block."""
    widths = [measurer.width(it["label"], font_pt) + (26 if it.get("kind") == "glyph" else 16)
              for it in items]
    rows = []
    cur, cur_w = [], 0.0
    for it, w in zip(items, widths):
        if cur and cur_w + w > max_width:
            rows.append(cur)
            cur, cur_w = [], 0.0
        cur.append((it, w))
        cur_w += w
    if cur:
        rows.append(cur)
    height = len(rows) * (font_pt + 4.5) + 2
    return rows, height


def layout_chart(ch, table, avail_w, measurer, panel_label, palette):
    ctype = ch["type"]
    cols = table["columns"]
    rows = table["rows"]
    xi = ch["x_index"]
    series = ch["series"]
    categories = ch["categories"]

    # Determine legend items.
    color_by = ch.get("color_by", "series")
    if color_by == "category" and categories and not ch.get("x_is_numeric"):
        legend_items = [{"label": c, "color": ch["palette_map"][c], "kind": "swatch",
                         "shape": "rect"} for c in categories]
        item_color = {it["label"]: it["color"] for it in legend_items}
    else:
        legend_items = [{"label": s["name"], "color": s["color"], "kind": "swatch",
                         "shape": "rect"} for s in series]
        item_color = {s["name"]: s["color"] for s in series}

    # Plot box: reserve legend on the right when it fits, else top.
    W = avail_w
    title = ch.get("title")
    top_title_h = 10 if title else 0
    right_pad = 10
    left_pad = 46
    bottom_pad = 46
    legend_right = None
    legend_top = None
    legend_h = 0
    if len(legend_items) > 1:
        if len(legend_items) <= 6 and W >= 380:
            legend_right = {"x": 0, "y": 0, "w": 92, "h": 0}
            right_pad = 100
        else:
            legend_top = True
    plot_x = left_pad
    plot_y = top_title_h + 10
    plot_w = W - left_pad - right_pad
    plot_h = clamp(W * 0.40, 120, 210) - plot_y - bottom_pad
    plot = {"x": plot_x, "y": plot_y, "w": plot_w, "h": max(60, plot_h)}

    # x labels width -> rotation
    if ch.get("x_is_numeric"):
        x_vals = []
        for row in rows:
            v = parse_number(row[xi]) if xi < len(row) else None
            if v is not None:
                x_vals.append(v)
        xmin, xmax = (min(x_vals), max(x_vals)) if x_vals else (0.0, 1.0)
        if xmin == xmax:
            xmin, xmax = xmin - 1, xmax + 1
        pad = (xmax - xmin) * 0.04
        xmin, xmax = xmin - pad, xmax + pad
        xticks, xstep, xdec = nice_ticks(xmin, xmax, 5)
        x_scale = lambda v: plot["x"] + plot["w"] * (v - xmin) / (xmax - xmin)
        band = None
        rotate = 0
    else:
        n = max(1, len(categories))
        band = plot["w"] / n
        x_scale = lambda i: plot["x"] + band * (i + 0.5)
        xticks = None
        max_lab_w = max((measurer.width(c, FONT_TICK) for c in categories), default=0)
        rotate = -30 if max_lab_w > band * 0.95 else 0
        if rotate:
            bottom_pad = 62
            plot["h"] = max(60, plot["h"] - 16)

    # y range
    all_vals = []
    for s in series:
        all_vals.extend(_series_values(table, s["column_index"]))
    for e in ch.get("error_columns", []):
        all_vals.extend(_series_values(table, e["column_index"]))
    if not all_vals:
        all_vals = [0.0, 1.0]
    ymin_data, ymax_data = min(all_vals), max(all_vals)
    if ctype in ("bar",):
        ymin, ymax = min(0.0, ymin_data), max(0.0, ymax_data)
    else:
        span = ymax_data - ymin_data
        if span == 0:
            span = abs(ymax_data) or 1.0
        ymin, ymax = ymin_data - span * 0.08, ymax_data + span * 0.08
    yticks, ystep, ydec = nice_ticks(ymin, ymax, 5, include_zero=ctype in ("bar",))
    ymin, ymax = min(yticks[0], ymin), max(yticks[-1], ymax)
    if ymax == ymin:
        ymax = ymin + 1
    y_scale = lambda v: plot["y"] + plot["h"] * (1 - (v - ymin) / (ymax - ymin))

    prim: list[dict] = []
    marks: list[dict] = []

    def add_text(x, y, text, size=FONT_TICK, anchor="middle", weight="normal",
                 fill=TEXT_COLOR, rotate=0, baseline="middle"):
        prim.append({"kind": "text", "x": round(x, 2), "y": round(y, 2), "text": str(text),
                     "size": size, "anchor": anchor, "weight": weight, "fill": fill,
                     "rotate": rotate, "baseline": baseline})

    # grid + y axis
    for t in yticks:
        yy = y_scale(t)
        prim.append({"kind": "line", "x1": plot["x"], "y1": round(yy, 2),
                     "x2": plot["x"] + plot["w"], "y2": round(yy, 2),
                     "stroke": GRID_COLOR, "width": 0.4})
        add_text(plot["x"] - 3, yy, fmt_num(t, ydec), FONT_TICK, "end")
    prim.append({"kind": "line", "x1": plot["x"], "y1": plot["y"],
                 "x2": plot["x"], "y2": plot["y"] + plot["h"], "stroke": "#333333", "width": 0.8})
    prim.append({"kind": "line", "x1": plot["x"], "y1": plot["y"] + plot["h"],
                 "x2": plot["x"] + plot["w"], "y2": plot["y"] + plot["h"],
                 "stroke": "#333333", "width": 0.8})
    # x axis
    if ch.get("x_is_numeric"):
        for t in xticks:
            xx = x_scale(t)
            prim.append({"kind": "line", "x1": round(xx, 2), "y1": plot["y"] + plot["h"],
                         "x2": round(xx, 2), "y2": plot["y"] + plot["h"] + 2, "stroke": "#333333",
                         "width": 0.6})
            add_text(xx, plot["y"] + plot["h"] + 7, fmt_num(t, xdec), FONT_TICK)
    else:
        step = max(1, int(math.ceil(len(categories) / 14)))
        for i, c in enumerate(categories):
            if i % step != 0 and i != len(categories) - 1:
                continue
            xx = x_scale(i)
            add_text(xx, plot["y"] + plot["h"] + 5, c, FONT_TICK,
                     "end" if rotate else "middle", rotate=rotate,
                     baseline="middle")
    # axis labels
    xlab = ch.get("x_label") or ""
    if ch.get("x_unit"):
        xlab = f"{xlab} ({ch['x_unit']})" if xlab else ch["x_unit"]
    if xlab:
        add_text(plot["x"] + plot["w"] / 2, plot["y"] + plot["h"] + (34 if rotate else 22),
                 xlab, FONT_AXIS)
    ylab = ch.get("y_label") or ""
    if ch.get("y_unit"):
        ylab = f"{ylab} ({ch['y_unit']})" if ylab else ch["y_unit"]
    if ylab:
        add_text(plot["x"] - 30, plot["y"] + plot["h"] / 2, ylab, FONT_AXIS, rotate=-90)

    def row_value(r, ci):
        try:
            return parse_number(table["rows"][r][ci])
        except Exception:
            return None

    if ctype in ("bar",):
        n = max(1, len(categories))
        band_w = plot["w"] / n
        if color_by == "category" and not ch.get("x_is_numeric") and len(series) == 1:
            for i, cat in enumerate(categories):
                ridxs = [ri for ri, row in enumerate(table["rows"]) if norm_text(row[xi]) == cat]
                vals = [(ri, row_value(ri, series[0]["column_index"])) for ri in ridxs]
                vals = [(ri, v) for ri, v in vals if v is not None]
                if not vals:
                    continue
                col = ch["palette_map"].get(cat, "#333333")
                # Never aggregate replicates: draw each row as its own bar.
                bw = band_w * 0.68 / len(vals)
                for k, (ridx, v) in enumerate(vals):
                    xx = x_scale(i) - band_w * 0.34 + k * bw
                    yv, y0 = y_scale(v), y_scale(clamp(0, ymin, ymax))
                    top, hgt = min(yv, y0), abs(y0 - yv)
                    prim.append({"kind": "rect", "x": round(xx, 2), "y": round(top, 2),
                                 "w": round(bw * 0.9, 2), "h": round(hgt, 2), "fill": col,
                                 "stroke": col, "width": 0.5})
                    marks.append({"kind": "bar", "series": series[0]["name"], "category": cat,
                                  "row": ridx, "value": v, "x": xx, "y": top,
                                  "w": bw * 0.9, "h": hgt, "fill": col})
                    _error_bar(ch, table, ridx, series[0], xx + bw * 0.45, v, y_scale, prim)
        else:
            ns = max(1, len(series))
            group_w = band_w * 0.78
            bw = group_w / ns
            # use per-row values for each series; series may share x rows
            for i, cat in enumerate(categories):
                ridxs = [ri for ri, row in enumerate(table["rows"]) if norm_text(row[xi]) == cat]
                if not ridxs:
                    continue
                for si, s in enumerate(series):
                    vals = [(ri, row_value(ri, s["column_index"])) for ri in ridxs]
                    vals = [(ri, v) for ri, v in vals if v is not None]
                    if not vals:
                        continue
                    # no aggregation: if replicates, draw each as a thin bar
                    sub_w = bw / len(vals) if len(vals) > 1 else bw
                    for k, (ri, v) in enumerate(vals):
                        xx = x_scale(i) - group_w / 2 + si * bw + k * sub_w
                        col = s["color"] if color_by != "category" else ch["palette_map"].get(cat, s["color"])
                        yv, y0 = y_scale(v), y_scale(clamp(0, ymin, ymax))
                        top, hgt = min(yv, y0), abs(y0 - yv)
                        prim.append({"kind": "rect", "x": round(xx, 2), "y": round(top, 2),
                                     "w": round(sub_w * 0.92, 2), "h": round(hgt, 2),
                                     "fill": col, "stroke": col, "width": 0.4})
                        marks.append({"kind": "bar", "series": s["name"], "category": cat,
                                      "row": ri, "value": v, "x": xx, "y": top,
                                      "w": sub_w * 0.92, "h": hgt, "fill": col})
                        _error_bar(ch, table, ri, s, xx + sub_w * 0.46, v, y_scale, prim)
    elif ctype in ("line", "dot"):
        # group rows by series; sort by x if numeric
        for s in series:
            pts = []
            for ri, row in enumerate(table["rows"]):
                v = row_value(ri, s["column_index"])
                xv = parse_number(row[xi]) if xi < len(row) else None
                if v is None:
                    continue
                if ch.get("x_is_numeric") and xv is None:
                    continue
                pts.append((ri, xv if ch.get("x_is_numeric") else norm_text(row[xi]), v))
            if ch.get("x_is_numeric"):
                pts.sort(key=lambda t: t[1])
                coords = [(ri, x_scale(xv), y_scale(v), v, xv) for ri, xv, v in pts]
            else:
                order = {c: i for i, c in enumerate(categories)}
                pts.sort(key=lambda t: order.get(t[1], 999))
                coords = [(ri, x_scale(order.get(cat, 0)), y_scale(v), v, cat)
                          for ri, cat, v in pts]
            if ctype == "line" and len(coords) >= 2:
                d = " ".join(("M" if i == 0 else "L") + f" {round(x,2)} {round(y,2)}"
                             for i, (_ri, x, y, _v, _x) in enumerate(coords))
                prim.append({"kind": "path", "d": d, "stroke": s["color"], "fill": "none",
                             "width": 1.2})
            for (ri, x, y, v, xv) in coords:
                prim.append({"kind": "circle", "cx": round(x, 2), "cy": round(y, 2), "r": 2.2,
                             "fill": s["color"], "stroke": "#ffffff", "width": 0.5})
                marks.append({"kind": "point", "series": s["name"], "row": ri, "value": v,
                              "x": x, "y": y, "x_value": xv, "fill": s["color"]})
                _error_bar(ch, table, ri, s, x, v, y_scale, prim)
    elif ctype == "scatter":
        s = series[0]
        for ri, row in enumerate(table["rows"]):
            yv = row_value(ri, s["column_index"])
            xv = parse_number(row[xi]) if xi < len(row) else None
            if yv is None or (ch.get("x_is_numeric") and xv is None):
                continue
            x = x_scale(xv) if ch.get("x_is_numeric") else x_scale(
                categories.index(norm_text(row[xi])) if norm_text(row[xi]) in categories else 0)
            y = y_scale(yv)
            prim.append({"kind": "circle", "cx": round(x, 2), "cy": round(y, 2), "r": 2.6,
                         "fill": s["color"], "stroke": "#ffffff", "width": 0.5})
            marks.append({"kind": "point", "series": s["name"], "row": ri, "value": yv,
                          "x": x, "y": y, "x_value": xv, "fill": s["color"]})
    elif ctype == "heatmap":
        # rows = table rows, columns = numeric series columns
        numeric_series = [s for s in series if cols[s["column_index"]].get("numeric")]
        if not numeric_series:
            numeric_series = series[:4]
        vals = []
        for s in numeric_series:
            vals.extend(v for v in _series_values(table, s["column_index"]) if v is not None)
        vmin, vmax = (min(vals), max(vals)) if vals else (0, 1)
        from sd_util import load_palette as _lp

        seq = _lp("sequential_blue")
        nrows = min(len(rows), 18)
        ncols = len(numeric_series)
        cell_w = plot["w"] / max(1, ncols)
        cell_h = plot["h"] / max(1, nrows)
        for rj in range(nrows):
            for cj, s in enumerate(numeric_series):
                v = row_value(rj, s["column_index"])
                if v is None:
                    continue
                frac = 0 if vmax == vmin else (v - vmin) / (vmax - vmin)
                col = seq[int(round(frac * (len(seq) - 1)))]
                xx, yy = plot["x"] + cj * cell_w, plot["y"] + rj * cell_h
                prim.append({"kind": "rect", "x": round(xx, 2), "y": round(yy, 2),
                             "w": round(cell_w, 2), "h": round(cell_h, 2), "fill": col,
                             "stroke": "#ffffff", "width": 0.4})
                marks.append({"kind": "cell", "series": s["name"], "row": rj, "value": v,
                              "x": xx, "y": yy, "w": cell_w, "h": cell_h, "fill": col})
        # colorbar
        cbx = plot["x"] + plot["w"] + 8
        cbh = plot["h"]
        for i, col in enumerate(seq):
            hh = cbh / len(seq)
            prim.append({"kind": "rect", "x": round(cbx, 2), "y": round(plot["y"] + cbh - (i + 1) * hh, 2),
                         "w": 8, "h": round(hh + 0.4, 2), "fill": col, "stroke": "none", "width": 0})
        add_text(cbx + 12, plot["y"], fmt_num(vmax, 2), FONT_TICK, "start")
        add_text(cbx + 12, plot["y"] + cbh, fmt_num(vmin, 2), FONT_TICK, "start")

    # legend
    legend = None
    if len(legend_items) > 1 or (legend_items and len(series) > 1):
        if legend_right is not None:
            rows_l, h = _legend_layout(legend_items, measurer, 88, FONT_LEGEND)
            lx = plot["x"] + plot["w"] + 14
            ly = plot["y"] + max(0, (plot["h"] - h) / 2)
            legend = {"x": lx, "y": ly, "w": 88, "h": h, "items": legend_items,
                      "rows": [[(it, w) for it, w in r] for r in rows_l], "font": FONT_LEGEND}
            for it in legend_items:
                pass
            legend_h = h
        else:
            rows_l, h = _legend_layout(legend_items, measurer, plot["w"], FONT_LEGEND)
            lx = plot["x"]
            ly = plot["y"] + plot["h"] + (30 if rotate else 28)
            legend = {"x": lx, "y": ly, "w": plot["w"], "h": h, "items": legend_items,
                      "rows": [[(it, w) for it, w in r] for r in rows_l], "font": FONT_LEGEND}
            legend_h = h
            bottom_extra = h + 4
            plot["h"] = max(40, plot["h"] - 0)
    # Draw chart legend items as real primitives (editable swatches + text).
    if legend is not None:
        lh = legend.get("font", FONT_LEGEND) + 4.5
        for ri, row in enumerate(rows_l):
            cx = legend["x"]
            cy = legend["y"] + ri * lh + 3.2
            for item, wid in row:
                prim.append({"kind": "rect", "x": round(cx + 0.5, 2), "y": round(cy - 2.2, 2),
                             "w": 10, "h": 6.5, "fill": item.get("color", "#ffffff"),
                             "stroke": item.get("color", "#333333"), "width": 0.6})
                prim.append({"kind": "text", "x": round(cx + 14, 2), "y": round(cy + 2.4, 2),
                             "text": item.get("label", ""), "size": legend.get("font", FONT_LEGEND),
                             "anchor": "start", "weight": "normal", "fill": TEXT_COLOR,
                             "rotate": 0, "baseline": "auto"})
                cx += wid
    # chart title
    if title:
        add_text(plot["x"], 4, title, FONT_AXIS, "start", "bold", baseline="hanging")
    # total height
    content_bottom = plot["y"] + plot["h"] + (34 if rotate else 22) + 10
    if legend is not None and legend_right is None:
        content_bottom = max(content_bottom, legend["y"] + legend["h"] + 2)
    # panel title handled outside
    chart_out = {
        "id": ch["id"], "panel": ch["panel"], "type": ctype,
        "table": table["id"], "table_file": table.get("file"),
        "x": plot["x"], "y": plot["y"], "w": plot["w"], "h": plot["h"],
        "plot": plot, "primitives": prim, "marks": marks, "legend": legend,
        "legend_items": legend_items,
        "title": title,
        "x_label": xlab, "y_label": ylab,
        "x_unit": ch.get("x_unit"), "y_unit": ch.get("y_unit"),
        "x_is_numeric": bool(ch.get("x_is_numeric")),
        "x_ticks": xticks, "y_ticks": yticks,
        "x_min": xmin if ch.get("x_is_numeric") else None,
        "x_max": xmax if ch.get("x_is_numeric") else None,
        "y_min": ymin, "y_max": ymax,
        "categories": categories,
        "series": series,
        "color_by": color_by,
        "palette_map": ch.get("palette_map", {}),
        "data_source": ch.get("source_refs", []),
        "height": content_bottom,
        "axis_rotation": rotate,
        "error_columns": ch.get("error_columns", []),
    }
    return chart_out


def _error_bar(ch, table, row_index, series, x_center, value, y_scale, prim):
    ecol = next((e for e in ch.get("error_columns", []) if e["series"] == series["name"]), None)
    if not ecol:
        return
    try:
        ev = parse_number(table["rows"][row_index][ecol["column_index"]])
    except Exception:
        return
    if ev is None:
        return
    y1, y2 = y_scale(value - ev), y_scale(value + ev)
    prim.append({"kind": "line", "x1": round(x_center - 2.2, 2), "y1": round(y1, 2),
                 "x2": round(x_center + 2.2, 2), "y2": round(y1, 2), "stroke": "#333333", "width": 0.6})
    prim.append({"kind": "line", "x1": round(x_center - 2.2, 2), "y1": round(y2, 2),
                 "x2": round(x_center + 2.2, 2), "y2": round(y2, 2), "stroke": "#333333", "width": 0.6})
    prim.append({"kind": "line", "x1": round(x_center, 2), "y1": round(y1, 2),
                 "x2": round(x_center, 2), "y2": round(y2, 2), "stroke": "#333333", "width": 0.6})


# --------------------------------------------------------------------------
# Spec assembly
# --------------------------------------------------------------------------

def build_spec(ledger: dict, materials: dict) -> dict:
    fig = ledger["figure"]
    palette = load_palette(fig.get("palette", "okabe_ito"))
    measurer = TextMeasurer(fig.get("font_family", "DejaVu Sans"))
    width_pt = mm_to_pt(fig.get("width_mm", 180))
    avail_w = width_pt - 2 * MARGIN
    layout_warnings: list[dict] = []

    # inclusion policy: unanchored scientific items are excluded unless allowed.
    allow_unanchored = bool((fig.get("allow_unanchored") or
                             (ledger.get("curation") or {}).get("allow_unanchored")))
    excluded = []
    for e in ledger["entities"]:
        if e["anchored"] or allow_unanchored:
            e["_included"] = True
        else:
            e["_included"] = False
            excluded.append({"kind": "entity", "id": e["id"], "label": e["label"],
                             "reason": "no verified source quote"})
    for r in ledger["relations"]:
        er = next((e for e in ledger["entities"] if e["id"] == r["from"]), None)
        et = next((e for e in ledger["entities"] if e["id"] == r["to"]), None)
        if not er or not et or not er.get("_included") or not et.get("_included"):
            r["_included"] = False
            continue
        if not r["anchored"] and not allow_unanchored:
            r["_included"] = False
            excluded.append({"kind": "relation", "id": r["id"],
                             "reason": "no verified source quote"})
        else:
            r["_included"] = True
    included_entities = [e for e in ledger["entities"] if e.get("_included")]
    included_relations = [r for r in ledger["relations"] if r.get("_included")]

    # Chart data check
    tables = {t["id"]: t for t in materials.get("tables", [])}
    charts = [c for c in ledger["charts"] if c.get("table") in tables]

    direction = str(fig.get("direction", "LR")).upper()
    schematic = None
    base_font = float(fig.get("base_font_pt") or FONT_NODE)
    if included_entities:
        for fp in (base_font, 7.5, 7.0, 6.5, 6.0):
            schematic = layout_schematic(ledger, avail_w, fp, measurer, direction)
            if schematic is None:
                break
            if schematic["width"] <= avail_w or fp <= 6.0:
                break
            for e in included_entities:
                e.pop("_included", None)
            for r in included_relations:
                r.pop("_included", None)
            # re-mark inclusion for the next attempt
            for e in ledger["entities"]:
                e["_included"] = bool(e["anchored"] or allow_unanchored)
            for r in ledger["relations"]:
                r["_included"] = r["anchored"] or allow_unanchored
        if schematic and schematic["width"] > avail_w + 0.5:
            scale = avail_w / schematic["width"]
            for n in schematic["nodes"]:
                n["x"] *= scale
                n["y"] *= scale
                n["w"] *= scale
                n["h"] *= scale
                n["font_pt"] *= scale
            for coll in ("groups", "enclosures"):
                for it in schematic[coll]:
                    it["x"] *= scale
                    it["y"] *= scale
                    it["w"] *= scale
                    it["h"] *= scale
            for e in schematic["edges"]:
                e["path"] = [[c, x * scale, y * scale] for c, x, y in e["path"]]
                if e.get("label_x") is not None:
                    e["label_x"] *= scale
                    e["label_y"] *= scale
                e["label_font"] = e.get("label_font", 6.5) * scale
            schematic["width"] *= scale
            schematic["height"] *= scale
            layout_warnings.append({"code": "SCHEMATIC_SCALED",
                                    "message": f"schematic scaled by {scale:.2f} to fit "
                                               f"{avail_w:.0f}pt width; check minimum font size"})
    if not included_entities:
        schematic = None

    # Chart layouts (local).
    chart_layouts = []
    for ch in charts:
        table = tables[ch["table"]]
        lay = layout_chart(ch, table, avail_w, measurer, ch.get("panel"), palette)
        chart_layouts.append(lay)

    # Figure title / caption heights
    title = fig.get("title")
    caption = fig.get("caption")
    title_lines = wrap_text(title, avail_w, FONT_FIG_TITLE, measurer, bold=True) if title else []
    title_h = len(title_lines) * measurer.line_height(FONT_FIG_TITLE) + (3 if title_lines else 0)
    cap_lines = wrap_text(caption, avail_w, FONT_CAPTION, measurer) if caption else []
    cap_h = len(cap_lines) * measurer.line_height(FONT_CAPTION) + 3 if cap_lines else 0

    # Figure legend sizing (entities + relations)
    legend = None
    if schematic and (schematic["type_items"] or schematic["relation_items"]):
        col1 = schematic["type_items"]
        col2 = schematic["relation_items"]
        rows1, h1 = _legend_layout(col1, measurer, avail_w * 0.44, FONT_LEGEND) if col1 else ([], 0)
        rows2, h2 = _legend_layout(col2, measurer, avail_w * 0.52, FONT_LEGEND) if col2 else ([], 0)
        nrows = max(len(rows1), len(rows2))
        leg_h = nrows * (FONT_LEGEND + 4.5) + 12
        legend = {"x": 0, "y": 0, "w": avail_w, "h": leg_h,
                  "columns": [
                      {"title": "Entity type", "x": 0, "y": 0, "w": avail_w * 0.44,
                       "rows": [[(it, w) for it, w in r] for r in rows1]},
                      {"title": "Relation", "x": avail_w * 0.48, "y": 0, "w": avail_w * 0.52,
                       "rows": [[(it, w) for it, w in r] for r in rows2]},
                  ], "font": FONT_LEGEND}

    # Panel stack: schematic first, then chart panels in occurrence order.
    panel_meta = {p["id"]: p for p in ledger["panels"]}
    order = []
    if schematic:
        sch_panel = included_entities[0].get("panel") or "a"
        order.append(("schematic", sch_panel))
    for cl in chart_layouts:
        order.append(("chart", cl["panel"]))
    # Ensure every chart panel gets a header; verify ids exist.
    panels_out = []
    cursor_y = MARGIN + title_h
    if title_lines:
        pass
    spec_texts = []
    if title:
        spec_texts.append({"kind": "figure_title", "x": MARGIN, "y": MARGIN,
                           "lines": title_lines, "size": FONT_FIG_TITLE, "weight": "bold"})
    for kind, pid in order:
        meta = panel_meta.get(pid, {"id": pid, "label": pid, "title": None})
        panel = {"id": pid, "label": meta.get("label") or pid, "title": meta.get("title"),
                 "x": MARGIN, "y": cursor_y, "w": avail_w, "h": PANEL_HEAD}
        if kind == "schematic":
            sw = schematic["width"]
            sh = schematic["height"]
            panel["h"] = PANEL_HEAD + sh + 4
            offset_x = MARGIN + max(0.0, (avail_w - sw) / 2)
            offset_y = cursor_y + PANEL_HEAD + 2
            # shift schematic local coords into place
            for coll in ("nodes", "groups", "enclosures"):
                for item in schematic[coll]:
                    item["x"] += offset_x
                    item["y"] += offset_y
            for e in schematic["edges"]:
                e["path"] = [[c, x + offset_x, y + offset_y] for c, x, y in e["path"]]
                if e.get("label_x") is not None:
                    e["label_x"] += offset_x
                    e["label_y"] += offset_y
            schematic["origin"] = [offset_x, offset_y]
        else:
            cl = next(c for c in chart_layouts if c["panel"] == pid)
            panel["h"] = PANEL_HEAD + cl["height"] + 4
            offset_x = MARGIN
            offset_y = cursor_y + PANEL_HEAD + 2
            for pr in cl["primitives"]:
                for key in ("x", "y", "x1", "y1", "x2", "y2", "cx", "cy"):
                    if key in pr:
                        pr[key] += offset_x if key in ("x", "x1", "x2", "cx") else offset_y
                if pr.get("rotate") and pr["kind"] == "text":
                    # rotation anchor point already moved
                    pass
            for m in cl["marks"]:
                m["x"] += offset_x
                m["y"] += offset_y
            if cl.get("legend"):
                cl["legend"]["x"] += offset_x
                cl["legend"]["y"] += offset_y
            for key in ("x", "y"):
                cl[key] += offset_x if key == "x" else offset_y
            cl["plot"]["x"] += offset_x
            cl["plot"]["y"] += offset_y
            # keep w/h
            cl["origin"] = [offset_x, offset_y]
        panels_out.append(panel)
        cursor_y += panel["h"] + PANEL_GAP
    # figure legend
    if legend:
        legend["y"] = cursor_y
        legend["x"] = MARGIN
        cursor_y += legend["h"] + 4
    # caption at bottom
    caption_text = None
    if cap_lines:
        caption_text = {"kind": "caption", "x": MARGIN, "y": cursor_y,
                        "lines": cap_lines, "size": FONT_CAPTION}
        cursor_y += cap_h
    height_pt = cursor_y + MARGIN

    spec = {
        "schema": "scidraw.spec/1.0",
        "case_id": ledger.get("case_id"),
        "created_at": utcnow(),
        "figure": {
            "width_pt": round(width_pt, 2), "height_pt": round(height_pt, 2),
            "width_mm": round(width_pt * 25.4 / 72, 2), "height_mm": round(height_pt * 25.4 / 72, 2),
            "margin_pt": MARGIN, "font_family": fig.get("font_family", "DejaVu Sans"),
            "base_font_pt": base_font, "title": title, "caption": caption,
            "direction": direction, "palette": fig.get("palette", "okabe_ito"),
            "journal": fig.get("journal"), "stroke_pt": STROKE,
            "min_font_pt": min([fp for fp in (FONT_TICK, FONT_EDGE, FONT_LEGEND, FONT_AXIS,
                                              base_font, FONT_CAPTION)] +
                               [n["font_pt"] for n in (schematic["nodes"] if schematic else [])]),
            "color_mode": "RGB",
        },
        "panels": panels_out,
        "nodes": schematic["nodes"] if schematic else [],
        "edges": schematic["edges"] if schematic else [],
        "groups": schematic["groups"] if schematic else [],
        "enclosures": schematic["enclosures"] if schematic else [],
        "charts": chart_layouts,
        "legend": legend,
        "texts": spec_texts + ([caption_text] if caption_text else []),
        "excluded": excluded,
        "layout_warnings": layout_warnings,
        "stats": {
            "entities_drawn": len(schematic["nodes"]) if schematic else 0,
            "relations_drawn": len(schematic["edges"]) if schematic else 0,
            "groups_drawn": len(schematic["groups"]) if schematic else 0,
            "charts_drawn": len(chart_layouts),
            "entities_excluded_unanchored": sum(1 for x in excluded if x["kind"] == "entity"),
            "relations_excluded_unanchored": sum(1 for x in excluded if x["kind"] == "relation"),
            "font_fallback": bool(measurer.used_fallback),
            "font_resolved": True,
        },
        "provenance": {
            "generated_by": "scidraw",
            "plan_entities": len(ledger["entities"]),
            "plan_relations": len(ledger["relations"]),
            "source_spans_used": sorted({ref.get("span") for coll in
                                         (ledger["entities"] + ledger["relations"] + ledger["groups"])
                                         for ref in (coll.get("source_refs") or [])
                                         if ref.get("span")}),
        },
    }
    return spec


def build_and_save(work_dir: str) -> dict:
    from sd_plan import build_ledger

    ledger, materials = build_ledger(work_dir)
    spec = build_spec(ledger, materials)
    json_dump(Path(work_dir) / "diagram_spec.json", spec)
    return spec
