"""Shared utilities for scidraw: text, measurement, geometry, palettes.

All coordinates in this project are PDF points (1 pt = 1/72 inch) unless a
variable name says otherwise.  Canvas millimetres are converted at the edges.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape, quoteattr

# --------------------------------------------------------------------------
# JSON / files
# --------------------------------------------------------------------------


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ensure_dir(path) -> Path:
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def json_load(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    try:
        with p.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return default


def json_dump(path, obj, indent: int = 2) -> None:
    p = Path(path)
    ensure_dir(p.parent)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=p.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, indent=indent, ensure_ascii=False, sort_keys=False)
            fh.write("\n")
        os.replace(tmp, p)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_text(path) -> str:
    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def write_text(path, text: str) -> None:
    p = Path(path)
    ensure_dir(p.parent)
    p.write_text(text, encoding="utf-8", newline="\n")


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str, n: int = 16) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:n]


def deep_find(obj, names):
    """Yield (key, value) for matching keys anywhere in a nested structure."""
    names = {str(n).lower() for n in names}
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


# --------------------------------------------------------------------------
# Text normalisation / evidence matching
# --------------------------------------------------------------------------
_DASH = dict.fromkeys(map(ord, "‐‑‒–—−"), "-")
_QUOTES = dict.fromkeys(map(ord, "‘’‚‛"), "'")
_QUOTES.update(dict.fromkeys(map(ord, "“”„‟"), '"'))


def norm_text(s: str) -> str:
    """NFKC + typographic normalisation + whitespace collapse (case kept)."""
    if s is None:
        return ""
    s = unicodedata.normalize("NFKC", str(s))
    s = s.translate(_DASH).translate(_QUOTES)
    s = s.replace(" ", " ").replace(" ", " ").replace(" ", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def norm_key(s: str) -> str:
    """Aggressive key for entity matching: NFKC, casefold, alphanumerics."""
    s = unicodedata.normalize("NFKC", str(s or "")).casefold()
    s = s.translate(_DASH)
    s = re.sub(r"[^0-9a-z一-鿿]+", "", s)
    return s


def fuzzy_ratio(a: str, b: str) -> float:
    import difflib

    return difflib.SequenceMatcher(None, norm_text(a).casefold(), norm_text(b).casefold()).ratio()


def find_quote(quote: str, haystack: str, window: int = 400):
    """Locate ``quote`` in ``haystack``.

    Returns (mode, ratio, start, end) where mode is one of exact/normalised/
    fuzzy/None.  Robust to whitespace, dash and case differences.
    """
    q = norm_text(quote)
    if not q:
        return None, 0.0, -1, -1
    h = norm_text(haystack)
    pos = h.find(q)
    if pos >= 0:
        return "exact", 1.0, pos, pos + len(q)
    ql = q.casefold()
    pos = h.casefold().find(ql)
    if pos >= 0:
        return "normalised", 1.0, pos, pos + len(ql)
    # Fuzzy: slide over sentence-sized chunks, best ratio wins.
    best = (0.0, -1, -1)
    chunks = re.split(r"(?<=[.!?;])\s+|\n", h)
    off = 0
    for ch in chunks:
        idx = h.find(ch, off)
        if idx < 0:
            idx = off
        off = idx + len(ch)
        if not ch:
            continue
        r = fuzzy_ratio(q, ch)
        if r > best[0]:
            best = (r, idx, idx + len(ch))
    if best[0] >= 0.90:
        return "fuzzy", best[0], best[1], best[2]
    return None, best[0], -1, -1


def contains_label(haystack: str, label: str) -> bool:
    """True when label (or its aggressive key) occurs in the given text."""
    if not label:
        return False
    h = norm_text(haystack).casefold()
    l = norm_text(label).casefold()
    if l and l in h:
        return True
    hk, lk = norm_key(haystack), norm_key(label)
    return bool(lk) and lk in hk


# --------------------------------------------------------------------------
# Numbers
# --------------------------------------------------------------------------


def parse_number(v):
    """Parse a numeric cell. Returns float or None. No unit guessing."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return float(v)
    s = norm_text(str(v)).replace("−", "-")
    if not s:
        return None
    s = s.replace(",", "") if re.fullmatch(r"[-+]?\d{1,3}(,\d{3})+(\.\d+)?", s) else s
    m = re.fullmatch(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", s)
    if not m:
        # allow a single trailing % (value kept as-is, unit noted separately)
        m = re.fullmatch(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*%", s)
        if not m:
            return None
        return float(m.group(1))
    try:
        return float(s)
    except ValueError:
        return None


def nice_ticks(lo: float, hi: float, n: int = 5, include_zero: bool = False):
    """Return (ticks, step, decimals) using 1/2/2.5/5 x 10^k steps."""
    if lo is None or hi is None or not math.isfinite(lo) or not math.isfinite(hi):
        lo, hi = 0.0, 1.0
    if include_zero:
        lo, hi = min(0.0, lo), max(0.0, hi)
    if hi == lo:
        pad = abs(hi) * 0.1 or 1.0
        lo, hi = lo - pad, hi + pad
    span = hi - lo
    raw = span / max(1, n)
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1.0
    for mult in (1, 2, 2.5, 5, 10):
        step = mult * mag
        if span / step <= n + 1:
            break
    if step <= 0:
        step = 1.0
    start = math.floor(lo / step + 1e-9) * step
    end = math.ceil(hi / step - 1e-9) * step
    ticks = []
    v = start
    guard = 0
    while v <= end + step * 1e-6 and guard < 1000:
        ticks.append(round(v, 12))
        v += step
        guard += 1
    decimals = max(0, -int(math.floor(math.log10(step))) if step < 1 else 0)
    if abs(step - round(step)) > 1e-9 and step >= 1:
        decimals = 1
    return ticks, step, decimals


def fmt_num(v: float, decimals: int = 0) -> str:
    if v is None or not math.isfinite(v):
        return ""
    if abs(v) < 5e-12:
        v = 0.0
    s = f"{v:.{decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


# --------------------------------------------------------------------------
# Text measurement
# --------------------------------------------------------------------------
_FONT_CACHE: dict = {}
_FONT_PATH_CACHE: dict = {}

_FONT_CANDIDATES = {
    "DejaVu Sans": [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ],
    "Liberation Sans": [
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ],
}
_BOLD_CANDIDATES = {
    "DejaVu Sans": ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
    "Liberation Sans": [
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf",
    ],
}


def _fc_match(family: str, bold: bool = False) -> str | None:
    key = (family, bold)
    if key in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[key]
    pat = family + (":bold" if bold else ":regular")
    try:
        out = subprocess.run(
            ["fc-match", "-f", "%{file}", pat],
            capture_output=True, text=True, timeout=5, check=False,
        ).stdout.strip()
        if out and Path(out).exists():
            _FONT_PATH_CACHE[key] = out
            return out
    except Exception:
        pass
    _FONT_PATH_CACHE[key] = None
    return None


def resolve_font(family: str, bold: bool = False, allow_fallback: bool = True) -> str | None:
    env = os.environ.get("SCIDRAW_FONT")
    if env and Path(env).exists():
        return env
    bold_table = _BOLD_CANDIDATES.get(family, [])
    if bold:
        for p in bold_table:
            if Path(p).exists():
                return p
    for p in _FONT_CANDIDATES.get(family, []):
        if Path(p).exists():
            return p
    p = _fc_match(family, bold)
    if p:
        return p
    if allow_fallback:
        for fam in ("DejaVu Sans", "Liberation Sans", "Noto Sans"):
            p = _fc_match(fam, bold=bold) or _fc_match(fam, bold=False)
            if p:
                return p
    return None


class TextMeasurer:
    """Measure strings in points; PIL is optional with a conservative fallback."""

    def __init__(self, family: str = "DejaVu Sans"):
        self.family = family
        self.used_fallback = False
        self._pil_fonts: dict = {}
        self._have_pil = False
        try:
            from PIL import ImageFont  # noqa: F401

            self._have_pil = True
        except Exception:
            self._have_pil = False

    def _font(self, size_pt: float, bold: bool):
        if not self._have_pil:
            return None
        key = (round(size_pt, 3), bold)
        if key in self._pil_fonts:
            return self._pil_fonts[key]
        path = resolve_font(self.family, bold)
        if not path:
            self.used_fallback = True
            self._pil_fonts[key] = None
            return None
        try:
            from PIL import ImageFont

            f = ImageFont.truetype(path, max(1, int(round(size_pt))))
        except Exception:
            self.used_fallback = True
            f = None
        self._pil_fonts[key] = f
        return f

    def width(self, text: str, size_pt: float, bold: bool = False) -> float:
        text = text or ""
        f = self._font(size_pt, bold)
        if f is not None:
            try:
                return float(f.getlength(text))
            except Exception:
                pass
        # Fallback: conservative width model (CJK ~1em, ASCII ~0.58em).
        total = 0.0
        for ch in text:
            if unicodedata.east_asian_width(ch) in ("W", "F"):
                total += 1.0
            elif ch in "ilI.,:;'|! ":
                total += 0.32
            elif ch.isupper():
                total += 0.68
            else:
                total += 0.56
        return total * size_pt

    def line_height(self, size_pt: float, leading: float = 1.28) -> float:
        return size_pt * leading


def wrap_text(text: str, max_width: float, size_pt: float, measurer: TextMeasurer,
              bold: bool = False, max_lines: int | None = None):
    """Greedy wrap that also handles CJK (per-character breaks when needed)."""
    text = norm_text(text)
    if not text:
        return [""]
    tokens = re.split(r"(?<= )", text)  # keep spaces at end of tokens
    words: list[str] = []
    for t in tokens:
        if not t:
            continue
        if any(unicodedata.east_asian_width(c) in ("W", "F") for c in t):
            words.extend(list(t))
        else:
            words.append(t)
    lines: list[str] = []
    cur = ""
    for w in words:
        cand = cur + w
        if cur and measurer.width(cand.rstrip(), size_pt, bold) > max_width:
            lines.append(cur.rstrip())
            cur = w.lstrip()
            # break a single overlong token
            while cur and measurer.width(cur, size_pt, bold) > max_width and len(cur) > 1:
                cut = len(cur) - 1
                while cut > 1 and measurer.width(cur[:cut], size_pt, bold) > max_width:
                    cut -= 1
                lines.append(cur[:cut])
                cur = cur[cut:]
        else:
            cur = cand
    if cur.strip() or not lines:
        lines.append(cur.rstrip())
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
        while lines and measurer.width(lines[-1] + "…", size_pt, bold) > max_width:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1] + "…"
    return lines


# --------------------------------------------------------------------------
# Geometry
# --------------------------------------------------------------------------


def rect(x, y, w, h):
    return {"x": float(x), "y": float(y), "w": float(w), "h": float(h)}


def rect_right(r):
    return r["x"] + r["w"]


def rect_bottom(r):
    return r["y"] + r["h"]


def rect_center(r):
    return (r["x"] + r["w"] / 2.0, r["y"] + r["h"] / 2.0)


def rects_overlap(a, b, tol: float = 0.0) -> bool:
    return not (
        rect_right(a) <= b["x"] + tol
        or rect_right(b) <= a["x"] + tol
        or rect_bottom(a) <= b["y"] + tol
        or rect_bottom(b) <= a["y"] + tol
    )


def overlap_area(a, b) -> float:
    dx = min(rect_right(a), rect_right(b)) - max(a["x"], b["x"])
    dy = min(rect_bottom(a), rect_bottom(b)) - max(a["y"], b["y"])
    return max(0.0, dx) * max(0.0, dy)


def point_in_rect(px, py, r, pad: float = 0.0) -> bool:
    return (r["x"] - pad) <= px <= (rect_right(r) + pad) and (r["y"] - pad) <= py <= (rect_bottom(r) + pad)


def seg_intersects_rect(p0, p1, r, shrink: float = 0.0) -> bool:
    """Liang-Barsky segment/rect intersection (rect shrunk on each side)."""
    x0, y0 = p0
    x1, y1 = p1
    rx0, ry0, rx1, ry1 = r["x"] + shrink, r["y"] + shrink, rect_right(r) - shrink, rect_bottom(r) - shrink
    if rx1 <= rx0 or ry1 <= ry0:
        return False
    dx, dy = x1 - x0, y1 - y0
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, x0 - rx0), (dx, rx1 - x0), (-dy, y0 - ry0), (dy, ry1 - y0)):
        if abs(p) < 1e-12:
            if q < 0:
                return False
        else:
            t = q / p
            if p < 0:
                if t > t1:
                    return False
                if t > t0:
                    t0 = t
            else:
                if t < t0:
                    return False
                if t < t1:
                    t1 = t
    return True


def path_points(path, step: float = 1.0):
    """Sample a polyline path (list of ('M'|'L', x, y)) at ~step spacing."""
    pts: list[tuple[float, float]] = []
    cur = None
    for cmd, x, y in path:
        if cmd == "M":
            pts.append((x, y))
            cur = (x, y)
        else:
            if cur is None:
                pts.append((x, y))
                cur = (x, y)
                continue
            x0, y0 = cur
            dist = math.hypot(x - x0, y - y0)
            n = max(1, int(dist / step))
            for i in range(1, n + 1):
                pts.append((x0 + (x - x0) * i / n, y0 + (y - y0) * i / n))
            cur = (x, y)
    return pts


def path_length(path) -> float:
    total = 0.0
    cur = None
    for cmd, x, y in path:
        if cmd == "M":
            cur = (x, y)
        elif cur:
            total += math.hypot(x - cur[0], y - cur[1])
            cur = (x, y)
    return total


def simplify_path(path):
    """Drop collinear inner points (keeps M/L structure)."""
    if len(path) <= 2:
        return path
    out = [path[0]]
    for i in range(1, len(path) - 1):
        _c0, x0, y0 = out[-1]
        _c1, x1, y1 = path[i]
        _c2, x2, y2 = path[i + 1]
        if abs((x1 - x0) * (y2 - y1) - (y1 - y0) * (x2 - x1)) < 1e-6:
            continue
        out.append(path[i])
    out.append(path[-1])
    return out


# --------------------------------------------------------------------------
# XML
# --------------------------------------------------------------------------


def xml_escape(text) -> str:
    return _xml_escape(str(text if text is not None else ""), {'"': "&quot;"})


def xml_attr(text) -> str:
    return quoteattr(str(text if text is not None else ""))


def safe_id(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text)).strip("-")
    if not s:
        s = "id"
    if not re.match(r"[A-Za-z_]", s):
        s = "x-" + s
    return s


# --------------------------------------------------------------------------
# Palettes
# --------------------------------------------------------------------------

DEFAULT_PALETTES = {
    "okabe_ito": [
        "#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00",
        "#56B4E9", "#F0E442", "#000000",
    ],
    "tol_muted": [
        "#332288", "#88CCEE", "#44AA99", "#117733", "#999933",
        "#DDCC77", "#CC6677", "#882255", "#AA4499",
    ],
    "grayscale": ["#222222", "#555555", "#777777", "#999999", "#bbbbbb", "#dddddd"],
    "sequential_blue": ["#f7fbff", "#deebf7", "#c6dbef", "#9ecae1", "#6baed6",
                        "#4292c6", "#2171b5", "#08519c", "#08306b"],
}


def load_palette(name: str = "okabe_ito") -> list[str]:
    try:
        here = Path(__file__).resolve().parent.parent / "assets" / "palettes.json"
        data = json.loads(here.read_text(encoding="utf-8"))
        if name in data and isinstance(data[name], dict) and "colors" in data[name]:
            return list(data[name]["colors"])
        if name in data and isinstance(data[name], list):
            return list(data[name])
    except Exception:
        pass
    return list(DEFAULT_PALETTES.get(name, DEFAULT_PALETTES["okabe_ito"]))


def assign_colors(labels, palette: list[str], existing: dict | None = None) -> dict:
    """Stable first-appearance colour assignment. Never hashes labels."""
    out = dict(existing or {})
    used = set(out.values())
    idx = 0
    for label in labels:
        if label in out:
            continue
        while idx < len(palette) and palette[idx] in used:
            idx += 1
        color = palette[idx % len(palette)] if palette else "#333333"
        out[label] = color
        used.add(color)
        idx += 1
    return out


# --------------------------------------------------------------------------
# Misc
# --------------------------------------------------------------------------


def mm_to_pt(mm: float) -> float:
    return float(mm) * 72.0 / 25.4


def pt_to_mm(pt: float) -> float:
    return float(pt) * 25.4 / 72.0


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def pct(count, total):
    return round(100.0 * count / total, 1) if total else 0.0


def which(cmd: str) -> str | None:
    from shutil import which as _w

    return _w(cmd)


def run(cmd, timeout=120, stdin=None):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              input=stdin, check=False)
    except Exception as exc:  # pragma: no cover
        class R:
            returncode = -1
            stdout = ""
            stderr = str(exc)
        return R()
