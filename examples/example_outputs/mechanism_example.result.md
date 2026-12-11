# Result — example-mechanism

**Status:** `success`  
**Figure:** 180.0 × 53.38 mm  
**Generated:** 2026-12-11T13:29:41Z

## Deliverables

- `examples/example_outputs/figure.svg`
- `examples/example_outputs/figure.pdf`
- `examples/example_outputs/figure.png`
- `examples/example_outputs/plan.json`
- `examples/example_outputs/diagram_spec.json`
- `examples/example_outputs/entity_relations.json`
- `examples/example_outputs/source_map.json`
- `examples/example_outputs/verification_report.json`
- `examples/example_outputs/export_report.json`

## Scientific content

- Entities: 6 (6 source-anchored)
- Relations: 5 (5 source-anchored)
- Groups: 1; chart panels: 0
  - `E1` Receptor X (entity) ← para2:s1
  - `E2` Kinase A (protein) ← para2:s1
  - `E3` Protein B (protein) ← para2:s2
  - `E4` Gene C (entity) ← para3:s2
  - `E5` Cell D survival (process) ← para3:s2
  - `E6` Protein E (protein) ← para4:s1
  - `R1` E1 –[activates]→ E2
  - `R2` E2 –[inhibits]→ E3
  - `R3` E3 –[activates]→ E4
  - `R4` E4 –[required_for]→ E5
  - `R5` E1 –[binds]→ E6

## Verification

- Overall: **success** — {'pass': 29, 'warn': 0, 'fail': 0, 'skip': 0}

## Notes

- Numbers and units in charts come only from the cited data table; no aggregation was computed.
- Text is preserved as editable <text> elements; node/edge/group ids and data-source attributes point to source spans.

_Machine-generated summary; human scientific review is still recommended._
