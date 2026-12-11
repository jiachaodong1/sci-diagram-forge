# Example outputs (synthetic, for interface demonstration only)

These files were produced by the bundled pipeline from the synthetic cases in
`examples/*_case/input`. **They are examples, not official case answers and not
pre-generated submissions.** Each source text is explicitly marked synthetic.

| Example | Editable source | Rendered SVG | Summary |
|---|---|---|---|
| mechanism | `mechanism_example.diagram_spec.json` | `mechanism_example.svg` | `mechanism_example.result.md` |
| chart | `chart_example.diagram_spec.json` | `chart_example.svg` | `chart_example.result.md` |
| flowchart | `flowchart_example.diagram_spec.json` | `flowchart_example.svg` | `flowchart_example.result.md` |

To reproduce the mechanism example:

```bash
python3 scripts/scidraw.py demo --out /tmp/scidraw-demo
```

The demo also writes PDF/PNG previews at runtime; only SVG and JSON/MD files are
included in this submission because the submission package accepts text files only.
