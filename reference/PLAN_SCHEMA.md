# plan.json schema

`schema: "scidraw.plan/1.0"`. Only `plan.json` is meant to be edited; everything
else is generated. Unknown extra keys are preserved but ignored.

```jsonc
{
  "schema": "scidraw.plan/1.0",
  "case_id": "…",                       // copied from case.json when present
  "figure": {
    "title": "…",                       // optional; drawn at top
    "caption": "…",                     // optional; wrapped at bottom
    "width_mm": 180,                    // physical print width
    "direction": "LR",                  // LR | TB | RL | BT
    "font_family": "DejaVu Sans",       // resolved with fc-match
    "base_font_pt": 8,                  // 6–8 recommended
    "palette": "okabe_ito",             // assets/palettes.json
    "journal": "generic",               // informational preset name
    "edge_labels": "none",              // none | sign | type | both
    "allow_unanchored": false           // keep false for scientific work
  },
  "panels": [
    {"id": "a", "title": "Mechanism"},
    {"id": "b", "title": "Tumour volume"}
  ],
  "entities": [
    {
      "id": "E1",                       // unique; auto-assigned if omitted
      "label": "TGF-beta",              // required, source wording
      "type": "protein",                // controlled type
      "panel": "a",
      "group": "G1",                    // optional group id
      "aliases": ["TGFB1"],             // matching only, not drawn
      "shape": "round",                 // round | rect | ellipse | hexagon | cylinder | document
      "source_refs": [
        {"span": "S0003", "quote": "TGF-beta activates SMAD3"}
      ]
    }
  ],
  "relations": [
    {
      "id": "R1",
      "from": "E1", "to": "E2",         // entity ids (labels also accepted)
      "type": "activates",              // controlled vocabulary
      "directed": true,                 // optional override (binding default false)
      "label": null,                    // optional drawn label
      "source_refs": [
        {"span": "S0003", "quote": "TGF-beta activates SMAD3"}
      ]
    }
  ],
  "groups": [
    {
      "id": "G1", "label": "Nucleus", "kind": "compartment",
      "panel": "a", "members": ["E2"],
      "source_refs": [{"span": "S0006", "quote": "… in the nucleus"}]
    }
  ],
  "charts": [
    {
      "id": "C1", "panel": "b",
      "type": "bar",                    // bar | line | scatter | dot | heatmap
      "table": "T1",                    // parsed table id
      "x": "group",                     // x column name
      "series": [
        {"column": "collagen_ng_ml", "name": "collagen", "unit": "ng/ml"}
      ],
      "x_label": "group", "y_label": "collagen", "y_unit": "ng/ml",
      "x_unit": null,
      "color_by": "category",           // category | series
      "source_refs": [{"table": "T1"}],
      "title": "optional panel title"
    }
  ],
  "omissions": [
    {"entity": "TGFBR2", "reason": "context only; not part of the mechanism"}
  ],
  "expected_entities": ["…"],           // usually copied from case.json
  "uncertainty": [
    {"code": "AMBIGUOUS_DIRECTION", "message": "…"}
  ],
  "curation": {"state": "curated", "todo": []},
  "edit_history": []                    // appended by edit-plan
}
```

## Source references

Accepted forms, resolved to a verified evidence record:

```jsonc
{"span": "S0003", "quote": "exact or near-exact text"}   // preferred
{"file": "materials/x.pdf", "quote": "…"}                // searched in that file
"…quote text…"                                           // searched everywhere
{"table": "T1", "row": 2, "column": "group", "value": "Treatment"}
```

Resolution behaviour (`sd_plan._norm_refs`):

- whitespace/dash/quote normalisation, then fuzzy ≥0.90;
- if a supplied span id is stale but the quote is found elsewhere, the reference
  is relocated to the best span and marked `match: "relocated"`;
- `verified: true` only when a match is found; otherwise the item is unanchored.

Entity labels additionally must occur in the cited span or elsewhere in the
source; a quote that does not contain the label may still work if the label is
an abbreviation expanded in the same span (reported as `label_in_span`).

## Relation vocabulary

Authoritative list in `assets/vocab.json`. Types outside it fail `REL-VOCAB`
(non-critical but visible). Synonyms are normalised on load:

`promote/induce/upregulate/stimulate/enhance/increase → activates`,
`repress/suppress/downregulate/block/reduce/decrease/attenuate → inhibits`,
`phosphorylate/ubiquitinate/acetylate/methylate/cleave → modifies`,
`translocate/export/import → transports`,
`metabolize → converts`, `comprise/include → contains`,
`component/subunit of → part_of`, `modulate → regulates`,
`drive/mediate → causes`, `downstream of → upstream_of` (endpoints swapped).

## Types

`gene protein cell process compartment condition drug metabolite organism tissue
measurement entity complex timepoint stimulus`. Unknown values are guessed from
the label; the renderer colours by type and the legend is generated from the
types actually drawn.

## Layout knobs

- `figure.direction`: `LR` reads mechanisms left-to-right; `TB` reads protocols
  top-to-bottom. `BT` is accepted but drawn like TB.
- `base_font_pt`: 8 pt default; the builder retries 7.5/7/6.5/6 when a schematic
  is too wide, then uniformly scales and logs `SCHEMATIC_SCALED`.
- Node size is computed from wrapped text; `x_pt/y_pt/w_pt/h_pt` on an entity
  override geometry (used by `import-svg`).
- Edge anchors are distributed across the node face when several edges share it.

## Status semantics

- `curation.state`: `draft`, `imported`, or `curated` (informational).
- `omissions`: expected entities not drawn; checked by `COV-EXPECTED`.
- `uncertainty`: free-form; surfaced in result.json and result.md.

## Minimal valid plan

```json
{
  "schema": "scidraw.plan/1.0",
  "entities": [
    {"id": "E1", "label": "Receptor X", "type": "protein", "panel": "a",
     "source_refs": [{"span": "S0001", "quote": "Receptor X activates Kinase A"}]},
    {"id": "E2", "label": "Kinase A", "type": "protein", "panel": "a",
     "source_refs": [{"span": "S0001", "quote": "Receptor X activates Kinase A"}]}
  ],
  "relations": [
    {"id": "R1", "from": "E1", "to": "E2", "type": "activates",
     "source_refs": [{"span": "S0001", "quote": "Receptor X activates Kinase A"}]}
  ],
  "panels": [{"id": "a", "title": null}]
}
```

Everything else (figure defaults, groups, charts) may be omitted.
