# Workflow reference

## 0. Mental model

Three layers, one direction of truth:

1. **Source layer** — `/app/work/materials.json` + `materials_digest.md`.
   Every sentence/cell has a stable span id. Nothing enters the figure without
   pointing here.
2. **Semantic layer** — `/app/work/plan.json` (you edit this).
   Entities, relations, containment groups, chart mappings, omissions.
3. **Geometry/render layer** — `diagram_spec.json` → `figure.svg` → PDF/PNG.
   Generated, never hand-edited for content. Rebuild after plan changes.

`entity_relations.json` is the verified ledger derived from the plan. It records
anchored/unverified status per item. `source_map.json` is the evidence map.

## 1. Intake

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" intake --input /input --work /app/work
```

Parsers:

| Format | Parser | Notes |
|---|---|---|
| `.txt .md .rst .tex .log .yaml .yml` | stdlib | paragraphs → sentences |
| `.csv .tsv .tab .psv` | stdlib `csv` | header, unit parsing, numeric typing |
| `.json` | stdlib | list-of-records → table; else text |
| `.pdf` | PyMuPDF; `pdftotext` fallback; OCR fallback | page/block/sentence locators |
| `.docx` | stdlib zip + OOXML | paragraphs + tables |
| `.xlsx` | stdlib zip + OOXML | shared strings, sheets |
| `.pptx` | stdlib zip + OOXML | slide text |
| `.svg .drawio` | lxml / text | SVG texts inventoried for edit/import |
| images | tesseract if installed | otherwise `IMAGE_NOT_PARSED` note |
| legacy `.doc .xls .ppt` | not parsed | convert with LibreOffice first |

All spans are in `materials.json`; the digest shows the most relevant subset
(caption spans, relation-cue sentences, numeric/unit spans) with ids. The full
list is machine-readable.

## 2. Draft plan

```bash
python3 "$SKILL_DIR/scripts/scidraw.py" bootstrap --work /app/work
```

Auto extraction is deliberately conservative. It proposes:

- entities from explicit relation patterns and entity-like phrases;
- relations from English/Chinese verb patterns, arrows (`→`, `-|`), passive
  voice, upstream/downstream, contains/part-of;
- protocol steps from `Step N:`/`步骤 N` lines, including `repeat Step N`
  feedback edges;
- charts from tables with varying numeric columns, with unit grouping so units
  are never mixed on one axis.

Everything else is in `candidates` for you to accept. The build excludes any
entity/relation without a verified quote, listing it under `spec.excluded`.

## 3. Curating the plan

### 3.1 Entities

```json
{"id": "E1", "label": "TGF-beta", "type": "protein", "panel": "a",
 "group": "G1", "aliases": ["TGFB1"],
 "source_refs": [{"span": "S0003", "quote": "TGF-beta activates SMAD3"}]}
```

- `label` = the wording in the source. Keep abbreviations as used.
- `type` ∈ gene, protein, cell, process, compartment, condition, drug,
  metabolite, organism, tissue, measurement, entity, complex, timepoint, stimulus.
  Type drives the fill colour and the entity legend.
- `group` optional; groups are compartments/complexes and render as boundaries.
- `aliases` only for matching; they are not drawn.

### 3.2 Relations

```json
{"id": "R1", "from": "E1", "to": "E2", "type": "activates",
 "source_refs": [{"span": "S0003", "quote": "TGF-beta activates SMAD3"}]}
```

Types and semantics (see `assets/vocab.json`):

| type | marker | sign | notes |
|---|---|---|---|
| `activates` | arrow | + | promotes, induces, upregulates, enhances, increases |
| `inhibits` | T-bar | − | represses, suppresses, downregulates, blocks, reduces |
| `binds` | line | — | undirected unless `directed: true` is set explicitly |
| `modifies` | arrow | — | phosphorylation, ubiquitination, cleavage |
| `transports` | arrow | — | transport/translocation |
| `converts` | arrow | — | conversion/metabolism |
| `upstream_of` | arrow | — | `downstream of` is auto-reversed |
| `required_for` | dashed arrow | — | dependency, not causation |
| `contains` / `part_of` | enclosure | — | must be groups in practice |
| `regulates` | arrow | — | direction stated, sign unknown |
| `causes` | arrow | — | drives, mediates |
| `flow` | arrow | — | protocol/process order |

Direction rules:

- Active: `A inhibits B` → A→B.
- Passive: `B is inhibited by A` → A→B (extractor reverses).
- `A upstream of B` → A→B; `B downstream of A` → A→B.
- If a sentence is ambiguous, omit the edge and record it in `uncertainty`.

Conflict handling: activation + inhibition for the same ordered pair is a
critical verification failure unless the plan distinguishes conditions. Either
add distinct condition nodes and duplicate the pair under each condition, or
omit the disputed edge and explain in `uncertainty`.

### 3.3 Containment

Correct:

```json
"groups": [{"id": "G1", "label": "Nucleus", "kind": "compartment",
            "members": ["E2"], "source_refs": [{"span": "S0006",
            "quote": "IL-6 inhibits SMAD3 in the nucleus"}]}]
```

Wrong: an arrow labelled "contains" or "part of". The verifier fails
`REL-CONTAINMENT` if a containment type remains a connector. Leftover containment
edges are rendered as a dashed enclosure labelled `part of X`, but a group is
clearer and is checked for membership.

### 3.4 Charts

```json
{"id": "C1", "panel": "b", "type": "bar", "table": "T1",
 "x": "group", "series": [{"column": "collagen_ng_ml", "name": "collagen"}],
 "x_label": "group", "y_label": "collagen", "y_unit": "ng/ml",
 "color_by": "category",
 "data_source": {"table": "T1"}}
```

- Column names refer to the parsed table in `materials.json`.
- Units come from the header (`collagen (ng/ml)`, `collagen_ng_ml`) and are never
  invented. If a header has no unit, the axis has none.
- `color_by: category` colours each x category and shows a category legend;
  `color_by: series` colours each series. The legend is generated from the same
  map, so they cannot diverge.
- Replicates: every row is drawn as its own mark/bar; no means, SEM or p-values
  are computed. If a summary value is required, it must be supplied as a column.
- Mixed units: the auto planner splits one table into one chart per unit group.
  Do not force different units onto one y-axis.

### 3.5 Figure options

```json
"figure": {
  "title": "…", "caption": "…", "width_mm": 180,
  "direction": "LR",            // LR for mechanisms, TB for flowcharts
  "font_family": "DejaVu Sans", "base_font_pt": 8,
  "palette": "okabe_ito", "journal": "generic",
  "edge_labels": "none"          // none | sign | type | both
}
```

`width_mm` is the physical print width. The canvas height is computed. If a
schematic is wider than the print width, the layout tries smaller fonts down to
6 pt and then uniformly scales, reporting `SCHEMATIC_SCALED`.

## 4. Verification semantics

`verification_report.json` checks are grouped:

- **source**: anchors, labels, invented text, exclusions, endpoint quotes.
- **relation**: endpoints, vocabulary, sign/marker, conflicts, containment,
  passive-voice reminder.
- **layout**: node overlap, text fit, canvas bounds, group containment, edge
  crossings, panel overlap.
- **legend**: legend/series/category bijection, colour consistency (within and
  across charts), entity-type legend.
- **data**: every plotted mark equals the table cell it cites; unit consistency.
- **export**: SVG editable text/ids; PDF page size, embedded fonts, extractable
  text, vector-only, minimum font; PNG dimensions, RGB, dpi; line width.
- **coverage/contract**: expected entities, declared output fields.

Critical checks are listed in `sd_verify.CRITICAL`. A critical failure yields
`partial`; the result is never silently upgraded.

## 5. Iteration discipline

Budget-aware loop:

1. Run `all`.
2. If `success`, inspect the preview once and stop.
3. If `partial`, fix only the listed critical failures (usually unanchored
   labels/relations or a chart mapping), rerun `build`.
4. Record unresolved items in `plan.uncertainty` / `omissions` instead of
   inventing support. `partial` is an honest outcome.

Do not repeatedly re-run extraction on the same material; it is deterministic.
Change the plan, not the source.

## 6. Saving partial deliverables

`build` always writes artifacts before verification. Even on failure you get the
SVG/spec/ledger and a `result.json` with `status: partial` and reasons. Never
delete them to make the status look better.
