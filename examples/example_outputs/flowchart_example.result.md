# Result — example-flowchart

**Status:** `success`  
**Figure:** 180.0 × 109.45 mm  
**Generated:** 2026-12-11T13:29:42Z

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

- Entities: 5 (5 source-anchored)
- Relations: 5 (5 source-anchored)
- Groups: 0; chart panels: 0
  - `E1` Collect Sample S and record the identifier (process) ← para2:s1
  - `E2` Incubate Sample S at 37 °C for 30 min (process) ← para3:s1
  - `E3` Add Reagent R to Sample S (process) ← para4:s1
  - `E4` Measure Product P (process) ← para5:s1
  - `E5` Store Product P at -80 °C (process) ← para7:s1
  - `R1` E1 –[flow]→ E2
  - `R2` E2 –[flow]→ E3
  - `R3` E3 –[flow]→ E4
  - `R4` E4 –[flow]→ E5
  - `R5` E4 –[flow]→ E2

## Verification

- Overall: **success** — {'pass': 28, 'warn': 1, 'fail': 0, 'skip': 0}
- WARN `SRC-REL-ENDPOINTS`: 5 relation quotes do not literally contain both endpoint labels (check abbreviation expansion manually)

## Notes

- Numbers and units in charts come only from the cited data table; no aggregation was computed.
- Text is preserved as editable <text> elements; node/edge/group ids and data-source attributes point to source spans.

_Machine-generated summary; human scientific review is still recommended._
