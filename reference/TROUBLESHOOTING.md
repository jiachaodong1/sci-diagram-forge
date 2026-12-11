# Troubleshooting

## Input problems

| Symptom | Cause | Action |
|---|---|---|
| `NO_INPUT` / empty figure (`CONTENT-EMPTY`) | no readable text/table | confirm `/input` contents; OCR a scan if tesseract is available; otherwise return `partial` with the missing reason |
| `no_text` PDF | scanned/image-only PDF | intake tries page-render + tesseract; if unavailable, say OCR is unsupported in this runtime |
| `PARSE_FAILED` | corrupt/unsupported file | convert with LibreOffice (`soffice --headless --convert-to docx/xlsx/pdf`) and re-intake |
| legacy `.doc/.xls/.ppt` | binary OLE, not OOXML | convert to `.docx/.xlsx/.pptx` first; the parser uses zip/OOXML |
| wrong material role | `case.json` lacks roles | roles are advisory in the digest; read the spans, not the filename |
| Chinese text | supported | sentence splitting handles 。！？；, relation patterns include common verbs; still curate labels |

## Plan problems

| Symptom | Cause | Action |
|---|---|---|
| item not in the figure | unanchored → excluded | `spec.excluded` lists it; add a verified `source_refs` quote or record an omission |
| `SRC-LABEL` | label not in cited span | use the source wording; check abbreviation expansion (`label_in_span`) |
| `SRC-NO-INVENTED` | label absent from every span/table cell | remove or replace with source wording; do not add synonyms as labels |
| `SRC-REL-ENDPOINTS` warning | quote lacks one endpoint literally | usually an abbreviation; confirm manually or cite a fuller quote |
| `REL-CONFLICT` | both activation and inhibition for the same pair | add distinct condition nodes, or omit one edge + record `uncertainty` |
| `REL-SIGN` | type/sign/marker mismatch | only `activates` (+/arrow) and `inhibits` (−/bar) carry signs |
| `REL-CONTAINMENT` | contains/part_of left as an edge | move members into a `groups` entry |
| `COVERAGE_MISSING` | `expected_entities` item not drawn | add it with a source quote or an `omissions` reason |

## Layout problems

| Symptom | Cause | Action |
|---|---|---|
| `LAY-NODE-OVERLAP` | manual `x_pt/y_pt` overrides collide | remove overrides or move them |
| `LAY-TEXT-FIT` | label changed after layout / tiny box | rebuild; if manual geometry was set, enlarge `w_pt/h_pt` |
| `LAY-EDGE-CROSS` | dense graph with no free channel | split into panels, remove non-essential edges, or use `direction: TB` |
| `LAY-GROUP-CONTAIN` | a non-member node centre falls in a group box | split the group, reorder members, or reduce group padding by simplifying membership |
| `SCHEMATIC_SCALED` | content wider than print width at 6 pt | reduce nodes/label length, use TB, or accept the scale and check legibility |
| text tiny | automatic down-scaling | shorten labels, split panels, raise `width_mm` only if the journal allows |

## Chart / legend problems

| Symptom | Cause | Action |
|---|---|---|
| `LEG-BIJECTION` | legend items don't equal categories/series | set `color_by` consistently; do not hand-edit `legend_items` (it is generated) |
| `LEG-COLOR` | duplicate or inconsistent colours | reduce categories below the palette size or choose another palette |
| `DATA-VALUES` | plotted value differs from its table cell | fix `series[].column`/`x`; never edit marks by hand |
| `DATA-UNITS` warning | axis unit missing or mismatched | fix the header or the chart's `y_unit`; do not invent a unit |
| replicate-looking bars | multiple rows per category | the renderer draws each row as its own bar — this is intentional; no aggregation |
| mixed units | one table with different units | auto planner splits into one chart per unit group; keep them separate |

## Export problems

| Symptom | Cause | Action |
|---|---|---|
| PDF backend `pymupdf-svg` | cairosvg unavailable or rejected the SVG | check `backend_warning`; fonts may be substituted; if possible install cairosvg |
| `pdf_fonts_embedded` fail | backend did not embed | try another backend or a different font; do not claim compliance |
| `pdf_text` fail | labels missing from extraction | inspect the PDF; some backends outline text — switch backend |
| `pdf_raster` fail | `<image>` in SVG | the renderer never emits images; inspect imported/edited SVGs |
| `EXP-PNG` size ±1 px | rasteriser rounding | tolerated (±1 px); larger mismatch means dpi/size mismatch |
| PNG `RGBA` | transparent background | post-processing composites on white and re-saves RGB |
| CMYK requested | no colour-managed CMYK backend | result reports RGB + unresolved; acceptable only if the target accepts RGB |
| TIFF missing | Pillow unavailable | install Pillow; export PDF/PNG only and mark TIFF unresolved |

## Runtime / environment

| Symptom | Action |
|---|---|
| `ModuleNotFoundError: cairosvg` | PDF falls back to PyMuPDF; PNG to pdftoppm/PyMuPDF. Install cairosvg for best fonts. |
| `ModuleNotFoundError: pymupdf/fitz` | PDF parsing falls back to `pdftotext`; SVG→PDF fallback needs PyMuPDF |
| no `fc-match` | TextMeasurer uses a conservative width model and reports `font_fallback`; exports may still work through cairo |
| `/app` not writable | use `--work "$PWD/work" --out "$PWD/output"` and note it in the result |
| non-ASCII labels render as boxes | font lacks glyphs; choose DejaVu Sans or install a covering font; re-export |
| rerun produces different ids | input changed or a different plan was used; ids are deterministic for the same plan/materials |

## What not to do

- Do not add genes, conditions, concentrations, timepoints or units not present
  in the source to make a figure look complete.
- Do not replace an unverifiable label with a more famous synonym.
- Do not edit the SVG to bypass a verification failure; fix the plan and rebuild.
- Do not report `success` when a required contract field or critical check failed.
  `partial` with precise reasons is the correct outcome.
