# Export specifications and checks

## Defaults

| Setting | Default | Where to change |
|---|---|---|
| Print width | 180 mm (double column) | `case.json → constraints.width_mm` or `plan.figure.width_mm` |
| Canvas height | computed from content | automatic |
| Raster DPI | 300 | `constraints.dpi`, contract text (`600 dpi`), or `--dpi` |
| Formats | PDF + PNG (TIFF/EPS on request) | `constraints.formats`, `output_contract`, `--formats` |
| Font | DejaVu Sans (metric-compatible fallbacks via fc-match) | `constraints.font_family`, `plan.figure.font_family` |
| Palette | Okabe–Ito, colour-blind safe | `plan.figure.palette` (`assets/palettes.json`) |
| Colour mode | RGB | `constraints.color_mode` is reported, not faked |
| Minimum font | 5 pt checked, 6 pt preferred | `fig.min_font_pt` in spec |
| Minimum line | 0.25 pt checked; grid 0.4 pt, data/edges 0.9–1.2 pt | layout constants |

## Backends

| Target | Order |
|---|---|
| PDF | cairosvg → PyMuPDF (`fitz.open(svg).convert_to_pdf()`) → rsvg-convert → inkscape |
| PNG | cairosvg → rsvg-convert → inkscape → pdftoppm(PDF) → PyMuPDF |
| TIFF | Pillow from the PNG (LZW, dpi tag) |
| EPS | cairosvg SVG→PS → Ghostscript `eps2write` (if available) |

The chosen backend is recorded in `export_report.json → files.<fmt>.backend`.
The PyMuPDF SVG fallback may substitute fonts; this is flagged
`backend_warning` and `EXP-FONT-SUB` rather than hidden.

## What is checked

### SVG (`EXP-SVG`)

- well-formed XML, `viewBox` and physical width/height present;
- text remains `<text>`; raster `<image>` count 0;
- node ids present, no duplicate ids;
- `<metadata>` carries generator, case id, stats, source spans.

### PDF (`EXP-PDF`)

- one page, page size within 0.6 pt of the spec (mm exact);
- every font embedded (checked with `doc.extract_font()` returning font bytes);
- text extractable: key labels (node labels, series labels, axis labels) appear
  in `page.get_text()`; threshold 80%;
- vector-only: `page.get_images()` empty;
- minimum visible font size ≥ 5 pt;
- font names reported; substitution is a warning.

### PNG (`EXP-PNG`)

- pixel size = mm / 25.4 × dpi (±1 px for rounding by external rasterisers);
- mode RGB (alpha composited on white);
- dpi metadata present and within ±1 dpi;
- Pillow re-saves with `dpi=(dpi,dpi)`.

### TIFF (`EXP-TIFF`)

LZW compression, size/dpi preserved from the PNG. RGB, not CMYK.

## Journal presets

`assets/journal_presets.json` includes generic, single-column, Nature-style,
Science-style, Cell-style and print_cmyk. Presets set width, dpi, formats, font
family and fallbacks, minimum font/line, and colour mode. They are informational
for the layout/export defaults; the contract in `case.json` wins when both are
present.

## Colour and print constraints

- Categorical colours are assigned by first appearance, not by value, so the same
  category keeps its colour across panels. The verifier checks uniqueness and
  cross-chart consistency.
- Colour-blind-safe defaults are Okabe–Ito and Tol muted; grayscale is available.
- CMYK is **not** synthesised. If a case requires CMYK, the result reports RGB
  plus an unresolved `CMYK requested` item. Converting through a generic profile
  without the journal's ICC would be scientifically irresponsible.
- Fonts: journal templates often require Arial/Helvetica. On Linux, Liberation
  Sans is metric-compatible; the PDF will name the embedded font actually used.
  The check reports substitution so the operator can decide.

## Dimension math

All internal geometry is in PDF points (1 pt = 1/72 in). Canvas:

```
width_pt  = width_mm  * 72 / 25.4
height_pt = computed
width_px  = round(width_pt / 72 * dpi)
```

Example: 180 mm at 300 dpi = 2126 px wide.

## Verification is evidence, not a claim

`verification_report.json` stores the raw evidence needed to re-check:
font list with embedded flags, page size, extracted labels, PNG mode/dpi,
legend/series colours, data mark → table row/value pairs, source span ids and
quotes. A reviewer can re-run `verify` on the artifacts without trusting the
narrative.
