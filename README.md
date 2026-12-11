# scidraw — source-bound, editable scientific diagrams

scidraw turns research material into figures that can be checked, edited and
submitted: mechanism/pathway schematics, protocol flowcharts and data figures.
It is built for one rule: **nothing appears in the figure that cannot be traced
back to a source span or a table cell.**

Unlike "generate an illustration" tools, scidraw keeps a three-layer, auditable
chain:

```
materials (PDF/DOCX/XLSX/CSV/text)
  → source spans with page/sentence/table locators
  → plan.json (entities, relations, containment, chart mappings)   ← you edit here
  → diagram_spec.json (computed geometry)
  → figure.svg (layered, text stays text, stable ids, data-source attributes)
  → figure.pdf / figure.png / figure.tiff
  → verification_report.json / export_report.json / result.json
```

## What it guarantees (and checks)

- **Source traceability**: every drawn entity and relation carries a span id and
  an exact quote. Unanchored items are excluded and reported, never silently
  drawn.
- **Semantic correctness**: activation (arrow) vs inhibition (T-bar), passive
  voice reversal, upstream/downstream, containment as groups/enclosures instead
  of arrows, conflict detection for contradictory pairs.
- **Data fidelity**: chart values and units come from supplied tables; every
  plotted mark is checked against its cell; no means/SEM/p-values are computed.
- **Legend/data consistency**: legend items, colours and categories are generated
  from one mapping and verified as a bijection, within and across panels.
- **Editability**: SVG keeps `<text>` (not outlines), stable element ids and
  layer groups; `diagram_spec.json` can regenerate every export; plan edits are
  audited and rebuild the source and exports together.
- **Export compliance**: physical size in mm, embedded fonts, extractable text,
  vector-only PDF, 300/600 dpi RGB PNG with DPI metadata, minimum font/line
  widths, and a machine-readable report with raw evidence.
- **Honest status**: `success` only when critical checks pass and required output
  contract fields exist; otherwise `partial` with reasons and an uncertainty log.

## Quickstart

```bash
# Input: /input/case.json + /input/task.md (+ materials)
python3 scripts/scidraw.py all --input /input --work /app/work --out /app/output
```

This produces `figure.svg`, `figure.pdf`, `figure.png`, `diagram_spec.json`,
`entity_relations.json`, `source_map.json`, `verification_report.json`,
`export_report.json`, `result.json`, `result.md`.

Recommended curation loop:

```bash
python3 scripts/scidraw.py intake    --input /input --work /app/work
# read work/materials_digest.md
python3 scripts/scidraw.py bootstrap --work /app/work
# edit work/plan.json (every item cites a span + quote)
python3 scripts/scidraw.py plan-check --work /app/work
python3 scripts/scidraw.py build     --work /app/work --out /app/output
```

## Demo / self-test

```bash
python3 scripts/scidraw.py selftest --out /tmp/scidraw-selftest
python3 scripts/scidraw.py demo     --out /tmp/scidraw-demo
```

`selftest` runs three synthetic end-to-end cases (relationship schematic,
protocol flowchart, data chart). The `examples/` directory contains the same
inputs plus example outputs. **They are synthetic and clearly labelled; they are
not official case answers.**

## Editing

- Plan-level (recommended): `edit-plan --ops ops.json --build` applies audited
  semantic edits; label changes require a verified source quote and are rejected
  otherwise.
- SVG-level: `edit-svg --svg in.svg --out DIR --ops ops.json` changes text,
  attributes, positions or annotations while preserving everything else and
  appending an edit record to `<metadata>`.
- `import-svg` starts a plan from an existing SVG (using `class="node"` groups or
  text+rect heuristics) for further editing.

## Dependencies

Python 3.10+, `cairosvg`, `Pillow`, `PyMuPDF` (`pymupdf`), `lxml`. Optional:
`tesseract` for OCR. Fonts via `fc-match` (DejaVu Sans / Liberation Sans are good
defaults). No network access required.

Tested environment: Linux, Python 3.14, cairosvg 2.9, Pillow 13, PyMuPDF 2.2,
lxml 6.1.

## Limits

- No statistical computation or inference; only supplied values are plotted.
- CMYK is reported as unsupported rather than faked; RGB exports are produced.
- Legacy binary Office formats (`.doc/.xls/.ppt`) need conversion to OOXML/PDF.
- OCR needs `tesseract`; without it, scanned sources are reported as unparsed.
- Very dense graphs may need manual splitting into panels; the layout reports
  edge crossings rather than hiding them.
- Font substitution in the PyMuPDF fallback is flagged; cairosvg is preferred.

## Repository layout

```
SKILL.md                  skill contract (YAML frontmatter + workflow)
scripts/                  deterministic pipeline modules and CLI
assets/                   palettes, relation vocabulary, journal presets
reference/                workflow, plan schema, export specs, troubleshooting
examples/                 synthetic example inputs and example outputs
```

## License

MIT (see `LICENSE`).
