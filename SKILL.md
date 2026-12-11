---
name: scidraw-source-bound
description: Build source-traceable, editable scientific relationship schematics, flowcharts and data figures from case materials (text, PDF, DOCX, XLSX, CSV/TSV/JSON). Use when a task asks for a scientific mechanism diagram, pathway schematic, protocol flowchart, or data figure that must be delivered as an editable source plus compliant PDF/PNG exports, with every entity, relation, value and unit traceable to the source. Also use to edit an existing scidraw figure or a supplied SVG without flattening it.
---

# scidraw — source-bound scientific diagrams

A deterministic pipeline plus a scientific curation loop:

```
materials → source spans → plan.json (semantics) → diagram_spec.json (geometry)
          → figure.svg (editable, layered) → PDF/PNG/TIFF → verification_report.json → result.json
```

The plan is the editable source of truth. Geometry is computed (layered layout,
obstacle-avoiding connectors, data-driven axes) so labels do not overlap and a
label change does not require redrawing.

## When to use

- Mechanism / pathway / relationship schematics with activation, inhibition,
  binding, transport, conversion, containment or flow.
- Protocol / experimental flowcharts with numbered steps and branches.
- Data figures (bar, line, scatter, dot, heatmap) whose values and units come
  from a supplied table.
- Editing an existing scidraw figure (plan edits) or a supplied SVG (surgical
  text/style/annotation edits).
- Not for statistical computation, regression, p-values, poster layout, or
  artistic illustration. The skill plots supplied values only; it never computes
  summary statistics.

## Runtime quickstart (do this first)

`SKILL_DIR` is the directory containing this file (e.g. `/skills/weekly-skill`).
Original input is `/input/case.json` + `/input/task.md`; use `/app/work` for
intermediates and `/app/output` for deliverables.

```bash
export SKILL_DIR=/skills/weekly-skill
python3 "$SKILL_DIR/scripts/scidraw.py" all \
  --input /input --work /app/work --out /app/output
```

If `/app` is not writable, use `--work "$PWD/work" --out "$PWD/output"` and say
so in the result. `all` = intake → draft plan → build → export → verify →
`result.json`. It is safe to rerun; outputs are overwritten atomically.

Minimum acceptance after `all`:

1. `jq '.status, .verification, .critical_failures' /app/output/result.json`
2. Open `/app/output/figure.png` (or SVG) and check labels/arrows against
   `/app/work/materials_digest.md`.
3. If `partial`, read `verification_report.json` and fix one critical check at a
   time, then rerun `build`.

## Recommended workflow (scientific curation)

The auto draft is conservative: it only draws items with an exact source quote,
but it can miss or mis-scope items. Spend the curation effort on the plan.

### 1. Intake

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" intake --input /input --work /app/work
```

Read `/app/work/materials_digest.md` (and `case_brief.md`). The digest lists
every relevant source span with a stable id (`S0001`…), tables with parsed
columns/units, and any figure-caption candidates. **Do not assume content from
file names or labels; read the spans.**

### 2. Draft plan

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" bootstrap --work /app/work
```

Creates `/app/work/plan.json` (and `plan.draft.json`) with:

- `entities`: label, type, panel, `source_refs` (`{"span": "S0003", "quote": "…"}`).
- `relations`: `from`, `to`, `type`, `source_refs`.
- `groups`: compartments/complexes containing entities (containment is a group,
  never an arrow).
- `charts`: table id, x column, series columns, axis labels/units.
- `candidates`: extra proposed items for you to accept or ignore.

### 3. Curate `plan.json` (the main scientific step)

Edit the JSON directly. Keep every item that you keep tied to a span id **and
an exact quote from that span**; the build excludes unanchored items and records
them under `spec.excluded`.

Rules that the verifier enforces or reports:

1. **Direction**: `A activates B` and `B is activated by A` both mean A → B.
   Passive voice must be reversed. `downstream of` is stored as upstream with
   swapped endpoints.
2. **Sign**: `activates` → arrow head; `inhibits` → T-bar. If the same ordered
   pair has both, the source must distinguish conditions, otherwise omit one and
   record the conflict in `uncertainty`.
3. **Containment**: `contains` / `part_of` must be represented by a group
   (`kind: compartment|complex`) with `members`, not by an arrow. The renderer
   can draw a dashed enclosure for leftover containment edges, never a parallel
   arrow.
4. **No invented content**: every gene, protein, cell type, concentration, time
   point, unit and number must occur in the material. Do not expand abbreviations
   into names the source does not use; keep the source's own label.
5. **Charts**: use only table columns. `x`, `series[].column`, `x_label`,
   `y_label`, `y_unit` must match the table. Do not add a unit to a column that
   has none. Do not aggregate replicates: the renderer draws each supplied row.
6. **Omissions**: put expected-but-not-drawn entities in `omissions` with a
   reason. Set `curation.state` to `curated`.

Validate before rendering:

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" plan-check --work /app/work
```

This prints anchored counts, coverage of `expected_entities` from `case.json`,
warnings, and conflicts (including `REL_CONFLICT` and `COVERAGE_MISSING`).

### 4. Build and verify

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" build --work /app/work --out /app/output
```

Writes:

| Artifact | Meaning |
|---|---|
| `figure.svg` | layered editable figure: `<text>` stays text; node/edge/group ids; `data-source` span ids |
| `figure.pdf` | vector PDF with embedded fonts; page size = figure mm |
| `figure.png` | RGB raster at the contract dpi (default 300) with dpi metadata |
| `Figure3.svg/.pdf/.png` | copies under names prescribed by `case.json → output_contract`, if any |
| `diagram_spec.json` | geometry-level editable source (regenerate SVG/PDF/PNG) |
| `entity_relations.json` | verified ledger: every entity/relation + source span/quote |
| `source_map.json` | traceability + data mapping (table → series → colour → legend) |
| `verification_report.json` | pass/warn/fail per check with evidence |
| `export_report.json` | backend, dimensions, fonts, embedding, text extraction |
| `result.json` | all declared output-contract fields + status/uncertainty/change records |
| `result.md` | human-readable summary |

### 5. Fix loop

Read `verification_report.json`. Critical checks and usual fixes:

| Code | Fix |
|---|---|
| `SRC-LABEL` / `SRC-NO-INVENTED` | label not in the cited span; use the source wording or drop the item |
| `SRC-REL-ANCHOR` | relation lacks a verified quote; add the span/quote |
| `REL-SIGN` / `REL-CONFLICT` | wrong marker or contradictory pair; correct type or omit |
| `REL-CONTAINMENT` | containment drawn as arrow; move members into a group |
| `LAY-NODE-OVERLAP` / `LAY-EDGE-CROSS` | dense graph; reduce nodes, split panels, or set `figure.direction` / smaller `base_font_pt` |
| `LAY-GROUP-CONTAIN` | group bbox contains a non-member; reconsider membership or split groups |
| `LEG-BIJECTION` / `LEG-COLOR` | legend/series mismatch; fix `color_by`, `series`, `palette_map` |
| `DATA-VALUES` | plotted mark does not match its table cell; fix the chart mapping |
| `EXP-PDF` / `EXP-PNG` | export failure; see `export_report.json` notes (backend, font, size) |
| `CONTENT-EMPTY` | no scientific content extracted; read the digest and curate manually |

Rerun `build` after edits. Do not hand-edit the SVG for content changes that also
exist in the plan — edit the plan and rebuild, so source and exports stay in sync.

## Editing paths

### Edit a scidraw figure (recommended)

```bash
cat > /app/work/ops.json <<'JSON'
{"ops": [
  {"op": "set_entity_label", "id": "E1", "label": "TGF-beta",
   "source_refs": [{"span": "S0003", "quote": "TGF-beta activates SMAD3"}]},
  {"op": "set_relation_type", "id": "R2", "type": "inhibits"},
  {"op": "remove_entity", "id": "E7"},
  {"op": "add_omission", "entity": "TGFBR2", "reason": "context only"}
]}
JSON
python3 "$SKILL_DIR/scripts/scidraw.py" edit-plan --work /app/work \
  --ops /app/work/ops.json --build --out /app/output
```

Supported ops: `set_entity_label`, `add_entity`, `remove_entity`, `add_relation`,
`set_relation_type`, `remove_relation`, `set_figure`, `set_panel_title`,
`add_omission`, `set_caption`. Label-changing ops are rejected unless the new
label is found in a verified source quote; rejected ops are reported, not applied.

### Edit a supplied SVG without flattening it

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" edit-svg \
  --svg /input/original.svg --out /app/output --ops /app/work/svg_ops.json \
  --work /app/work
```

Ops: `set_text` / `set_node_label` (with optional verified `source_refs`),
`set_attr`, `move`, `add_note`. Everything not touched is preserved byte-for-byte
in meaning; an edit record is appended to `<metadata>`.

To start a plan from an existing SVG: `import-svg --svg file.svg --work DIR`
(uses `class="node"` groups when present, otherwise text+rect heuristics).

## Output contract

`case.json → output_contract` may declare fields with formats and filenames.
`result.json`:

- contains every declared field at top level (path) and in
  `output_contract_values` (status/path/format);
- copies artifacts to prescribed filenames (e.g. `Figure3.svg`);
- lists unsatisfied required fields in `contract_unresolved` and downgrades
  status to `partial` rather than pretending they exist;
- always includes `case_id`, `status`, sources, traceability, data mapping,
  verification, exports, uncertainty, missing items and change records.

`status` is `success` only when critical verification checks pass, required
contract fields are satisfied, PDF/PNG exist, the figure is non-empty, and no
unanchored item was excluded. Otherwise `partial`, with the reasons. `failed`
means no usable SVG.

## Exit codes / failure handling

- `0`: success or partial with artifacts.
- `2`: build ran but no artifact/verification demands attention.
- `1`: unhandled runtime error (traceback printed). Fix the environment or
  re-run `intake`; never fabricate source data.

Cases the skill handles explicitly:

| Situation | Behaviour |
|---|---|
| missing `case.json`/`task.md` | intake records `NO_INPUT`; empty figure → partial with missing reason |
| PDF without text layer | records `no_text`; OCR is attempted only if `tesseract` is installed, otherwise `missing` entry |
| scanned image material | inventoried, not silently treated as text; `IMAGE_NOT_PARSED` note |
| missing table for a chart | chart dropped with a warning; result lists it |
| conflicting activation/inhibition | `REL-CONFLICT` critical failure until resolved |
| font unavailable | fallback font resolved; `EXP-FONT-SUB` warning; PDF font names reported |
| PDF export backends unavailable | tries cairosvg → PyMuPDF → rsvg-convert → inkscape; failure is explicit |
| CMYK requested | reports RGB + unresolved CMYK rather than faking a profile |
| contract field unknown | `contract_unresolved` with reason; does not claim satisfaction |

## Dependencies

Python ≥3.10 (tested with 3.14) and:
`cairosvg` (PDF/PNG), `Pillow` (measurement, PNG/TIFF post-processing, fallback),
`PyMuPDF` (`pymupdf`/`fitz`: PDF parsing/checks and SVG→PDF fallback),
`lxml` (SVG/XML). All other parsing (DOCX/XLSX/PPTX/CSV) uses the standard
library. `tesseract` is optional and enables OCR for scanned PDFs/images. Fonts are resolved through `fc-match`; DejaVu Sans and
Liberation Sans are bundled on most Linux systems. No network access is needed.

If `cairosvg` is missing, PDF export falls back to PyMuPDF (text may be substituted
and is reported). PNG then falls back to `pdftoppm` or PyMuPDF.

## Self-check

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" selftest --out /app/work/selftest
```

Runs three synthetic end-to-end cases (relationship schematic, protocol
flowchart, data chart) and asserts critical checks pass. The cases are labelled
synthetic and are not official case answers. Expected: `status: success` for all
three; a `selftest_report.json` records the evidence.

## Files

- `scripts/scidraw.py` — CLI entry (`intake`, `bootstrap`, `plan-check`, `build`, `all`, `edit-plan`, `edit-svg`, `import-svg`, `selftest`, `demo`).
- `scripts/sd_intake.py` — material inventory, span extraction, digest.
- `scripts/sd_extract.py` — conservative candidate extraction (relations, steps, charts).
- `scripts/sd_plan.py` — plan normalisation, anchor resolution, ledger, coverage.
- `scripts/sd_layout.py` — layered layout, groups, connector routing, chart geometry.
- `scripts/sd_render.py` — layered SVG renderer (text stays text).
- `scripts/sd_export.py` — PDF/PNG/TIFF export and compliance inspection.
- `scripts/sd_verify.py` — independent source/layout/legend/data/export checks.
- `scripts/sd_result.py` — result.json, source_map.json, change_log.json, result.md.
- `scripts/sd_edit.py` — audited plan and SVG edits, SVG import.
- `assets/palettes.json`, `assets/vocab.json`, `assets/journal_presets.json` — reusable vocabularies and presets.
- `reference/` — full workflow, plan schema, export specs, troubleshooting.
- `examples/` — synthetic example inputs and example outputs (clearly labelled; not answers).
