#!/usr/bin/env python3
"""scidraw — source-traceable scientific diagram skill.

One-command pipeline:
    python3 scripts/scidraw.py all --input /input --out /app/output --work /app/work

Subcommands: intake, bootstrap, plan-check, build, all, selftest, demo.
All paths are explicit; nothing outside --work/--out is written.
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from sd_util import ensure_dir, json_dump, json_load, utcnow, write_text  # noqa: E402


def _log(msg: str):
    print(msg, file=sys.stderr, flush=True)


def _copy(src, dst):
    src, dst = Path(src), Path(dst)
    if src.exists():
        ensure_dir(dst.parent)
        shutil.copyfile(src, dst)


def _targets(constraints, contract, cli_formats):
    if cli_formats:
        return [x.strip().lower().lstrip(".") for x in cli_formats.split(",") if x.strip()]
    formats = constraints.get("formats")
    if isinstance(formats, str):
        formats = [f.strip() for f in formats.replace(";", ",").split(",") if f.strip()]
    if isinstance(formats, list) and formats:
        out = []
        for f in formats:
            f = str(f).lower().lstrip(".")
            if f in ("pdf", "png", "tiff", "tif", "eps"):
                out.append("tiff" if f == "tif" else f)
        if out:
            return list(dict.fromkeys(out))
    wanted = {"pdf", "png"}
    for item in contract or []:
        fmt = str(item.get("format") or "").lower()
        if fmt in ("tiff", "eps"):
            wanted.add(fmt)
    return [x for x in ("pdf", "png", "tiff", "eps") if x in wanted]


def _dpi(constraints, contract, cli_dpi):
    if cli_dpi:
        return int(cli_dpi)
    for key in ("dpi", "resolution", "output_dpi"):
        v = constraints.get(key)
        if v:
            try:
                return int(float(str(v).replace("dpi", "").strip()))
            except Exception:
                pass
    for item in contract or []:
        s = json.dumps(item).lower()
        m = __import__("re").search(r"(\d{3,4})\s*dpi", s)
        if m:
            return int(m.group(1))
    return 300


def cmd_intake(args):
    from sd_intake import run_intake

    m = run_intake(args.input, args.work, args.case)
    print(json.dumps({"status": "ok", "materials": str(Path(args.work) / "materials.json"),
                      "digest": str(Path(args.work) / "materials_digest.md"),
                      "case_id": m.get("identity", {}).get("case_id"),
                      "files": len(m.get("files", [])), "spans": len(m.get("spans", [])),
                      "tables": len(m.get("tables", []))}, ensure_ascii=False, indent=2))
    return 0


def cmd_bootstrap(args):
    from sd_extract import write_draft

    plan = write_draft(args.work)
    print(json.dumps({"status": "ok", "plan": str(Path(args.work) / "plan.json"),
                      "draft": str(Path(args.work) / "plan.draft.json"),
                      "stats": plan.get("stats"),
                      "todo": plan.get("curation", {}).get("todo", [])},
                     ensure_ascii=False, indent=2))
    return 0


def cmd_plan_check(args):
    from sd_plan import build_ledger, plan_summary

    ledger, _materials = build_ledger(args.work, args.plan)
    print(json.dumps({"status": "ok", "summary": plan_summary(ledger),
                      "warnings": ledger.get("warnings", []),
                      "uncertainty": ledger.get("uncertainty", []),
                      "coverage": ledger.get("coverage", [])}, ensure_ascii=False, indent=2))
    return 0


def run_build(args, timestamps=None):
    from sd_intake import run_intake
    from sd_extract import write_draft
    from sd_plan import build_ledger, plan_summary
    from sd_layout import build_spec
    from sd_render import render_and_save
    from sd_export import export_all, save_exports
    from sd_verify import verify_all
    from sd_result import build_result

    t0 = time.time()
    timestamps = timestamps or {}
    work = ensure_dir(args.work)
    out = ensure_dir(args.out)
    materials_path = work / "materials.json"
    if not materials_path.exists():
        _log("[scidraw] intake ...")
        run_intake(args.input or "/input", str(work), args.case)
        timestamps["intake"] = utcnow()
    else:
        timestamps.setdefault("intake", utcnow())
    materials = json_load(materials_path) or {}

    plan_path = Path(args.plan) if args.plan else (work / "plan.json")
    if not plan_path.exists():
        _log("[scidraw] no plan.json — building a conservative auto draft ...")
        write_draft(str(work))
        plan_path = work / "plan.json"
    timestamps.setdefault("plan", utcnow())

    _log("[scidraw] normalise plan + resolve source anchors ...")
    ledger, materials = build_ledger(str(work), str(plan_path))
    summary = plan_summary(ledger)
    _log(f"[scidraw] plan: {summary}")

    _log("[scidraw] layout + spec ...")
    spec = build_spec(ledger, materials)
    json_dump(work / "diagram_spec.json", spec)
    timestamps["render"] = utcnow()

    _log("[scidraw] render SVG ...")
    svg_work = render_and_save(spec, str(work), ledger)

    targets = _targets(materials.get("constraints", {}), materials.get("output_contract"),
                       args.formats)
    dpi = _dpi(materials.get("constraints", {}), materials.get("output_contract"), args.dpi)
    _log(f"[scidraw] export {targets} @ {dpi} dpi ...")
    _copy(svg_work, out / "figure.svg")
    exports = export_all(out / "figure.svg", out, spec, targets=targets, dpi=dpi)
    save_exports(exports, out)
    _copy(work / "diagram_spec.json", out / "diagram_spec.json")
    timestamps["export"] = utcnow()

    _log("[scidraw] verify ...")
    verification = verify_all(str(work), str(out), spec, ledger, materials, exports)
    timestamps["verify"] = utcnow()

    _log("[scidraw] assemble result ...")
    result = build_result(str(work), str(out), spec, ledger, materials, exports, verification,
                          timings={"total_s": round(time.time() - t0, 2)},
                          plan_path=str(plan_path), timestamps=timestamps)
    json_dump(work / "result.json", result)
    print(json.dumps({
        "status": result["status"],
        "case_id": result["case_id"],
        "verification": verification.get("status"),
        "summary": verification.get("summary"),
        "critical_failures": verification.get("critical_failures", []),
        "artifacts": {k: v for k, v in result["artifacts"].items() if Path(v).exists()},
        "entities": len(ledger["entities"]), "relations": len(ledger["relations"]),
        "charts": len(ledger["charts"]),
        "result": str(out / "result.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if result["status"] in ("success", "partial") else 2


def cmd_build(args):
    return run_build(args)


def cmd_all(args):
    args.work = args.work or str(Path(args.out).parent / "work")
    ensure_dir(args.work)
    return run_build(args)


# --------------------------------------------------------------------------
# Self-test with synthetic cases (clearly labelled, never presented as answers)
# --------------------------------------------------------------------------

SYNTHETIC = {
    "mechanism": {
        "case": {"case_id": "selftest-mechanism", "title": "Synthetic mechanism self-test",
                 "task_type": "editable_relationship_schematic",
                 "output_contract": {"figure_svg": {"format": "svg", "required": True},
                                     "figure_pdf": {"format": "pdf", "required": True},
                                     "figure_png": {"format": "png", "required": True},
                                     "editable_source": {"format": "json", "required": True}}},
        "text": """Synthetic self-test material (not a real biological claim).
In this synthetic pathway, Receptor A activates Kinase B. Kinase B inhibits Protein C.
Protein C promotes Gene D transcription. Gene D is required for Cell E survival.
Receptor A binds Protein F in the plasma membrane. Kinase B is activated by Receptor A.
Figure 1. Synthetic relationship schematic used only to test the scidraw pipeline.
""",
    },
    "flowchart": {
        "case": {"case_id": "selftest-flowchart", "title": "Synthetic protocol self-test",
                 "task_type": "flowchart"},
        "text": """Synthetic protocol self-test (not a real experiment).
Step 1: Collect Sample S and record the sample identifier.
Step 2: Incubate Sample S at 37 °C for 30 min.
Step 3: Add Reagent R to Sample S. Reagent R activates Enzyme E.
Step 4: Measure Product P. If Product P is above threshold, repeat Step 2.
Step 5: Store Product P at -80 °C.
""",
    },
    "chart": {
        "case": {"case_id": "selftest-chart", "title": "Synthetic data figure self-test",
                 "task_type": "bar_chart", "output_contract": {"figure_svg": "svg"}},
        "text": "Synthetic data self-test. The table contains made-up values.\n",
        "csv": "group,tumor_volume_mm3,mice\nControl,120,6\nTreatment,78,6\nCombination,41,6\n",
    },
}


def _write_synthetic(root: Path, name: str, spec: dict):
    inp = ensure_dir(root / name / "input")
    base = {"case_id": spec["case"]["case_id"], "title": spec["case"].get("title"),
            "task_type": spec["case"].get("task_type"),
            "materials": [{"path": "materials/source.txt", "role": "synthetic self-test text"}],
            "output_contract": spec["case"].get("output_contract", {})}
    if "csv" in spec:
        base["materials"].append({"path": "materials/data.csv", "role": "synthetic self-test data table"})
        write_text(inp / "materials" / "data.csv", spec["csv"])
    write_text(inp / "materials" / "source.txt",
               spec["text"] + "\n*SYNTHETIC SELF-TEST MATERIAL — generated by scidraw selftest.*\n")
    json_dump(inp / "case.json", base)
    write_text(inp / "task.md",
               "SYNTHETIC SELF-TEST — not an official case. Build the requested diagram from the "
               "provided synthetic material.\n")
    return inp


def cmd_selftest(args):
    root = ensure_dir(args.out)
    from sd_intake import run_intake
    from sd_extract import write_draft
    from sd_plan import build_ledger
    from sd_layout import build_spec
    from sd_render import render_and_save
    from sd_export import export_all, save_exports
    from sd_verify import verify_all

    results = []
    for name, spec in SYNTHETIC.items():
        case_root = root / name
        inp = _write_synthetic(case_root, "input", spec)
        work = ensure_dir(case_root / "work")
        out = ensure_dir(case_root / "output")
        try:
            run_intake(str(inp), str(work))
            plan = write_draft(str(work))
            ledger, materials = build_ledger(str(work))
            ds = build_spec(ledger, materials)
            json_dump(work / "diagram_spec.json", ds)
            svg = render_and_save(ds, str(work), ledger)
            _copy(svg, out / "figure.svg")
            exp = export_all(out / "figure.svg", out, ds, targets=["pdf", "png"], dpi=300)
            save_exports(exp, out)
            ver = verify_all(str(work), str(out), ds, ledger, materials, exp)
            results.append({"case": name, "status": ver["status"],
                            "summary": ver["summary"],
                            "critical": ver["critical_failures"],
                            "entities": len(ledger["entities"]),
                            "relations": len(ledger["relations"]),
                            "charts": len(ledger["charts"]),
                            "artifacts": [str(p) for p in (out / "figure.svg", out / "figure.pdf",
                                                           out / "figure.png") if p.exists()]})
            _log(f"[selftest] {name}: {ver['status']} {ver['summary']} critical={ver['critical_failures']}")
        except Exception as exc:
            results.append({"case": name, "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}",
                            "trace": traceback.format_exc()[-2000:]})
            _log(f"[selftest] {name}: FAILED {exc}")
    ok = all(r["status"] == "success" for r in results)
    report = {"schema": "scidraw.selftest/1.0", "created_at": utcnow(),
              "status": "success" if ok else "partial",
              "note": "All cases are synthetic and generated for pipeline testing only; "
                      "they are not official case answers.",
              "cases": results}
    json_dump(root / "selftest_report.json", report)
    lines = ["# scidraw self-test (synthetic)\n",
             f"Overall: **{report['status']}**\n"]
    for r in results:
        lines.append(f"- `{r['case']}`: {r['status']} — {r.get('summary', r.get('error'))} "
                     f"critical={r.get('critical', [])}")
    lines.append("\nThese are synthetic pipeline tests, not official case outputs.\n")
    write_text(root / "selftest_report.md", "\n".join(lines))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def cmd_edit_plan(args):
    from sd_edit import apply_plan_ops

    ops = json_load(args.ops, None)
    if ops is None:
        raise SystemExit(f"ops file not readable: {args.ops}")
    ops = ops.get("ops", ops) if isinstance(ops, dict) else ops
    res = apply_plan_ops(args.work, ops, args.plan)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.build:
        return run_build(args)
    return 0


def cmd_edit_svg(args):
    from sd_edit import apply_svg_ops
    from sd_export import export_all, save_exports

    ops = json_load(args.ops, None)
    if ops is None:
        raise SystemExit(f"ops file not readable: {args.ops}")
    ops = ops.get("ops", ops) if isinstance(ops, dict) else ops
    materials = json_load(Path(args.work) / "materials.json") if args.work else None
    out_svg = Path(args.svg_out or (Path(args.out or ".") / "figure.edited.svg"))
    res = apply_svg_ops(args.svg, str(out_svg), ops, materials)
    if args.out:
        ensure_dir(args.out)
        _copy(out_svg, Path(args.out) / "figure.svg")
        spec = {"figure": {"width_pt": 0, "height_pt": 0, "width_mm": 0, "height_mm": 0,
                           "font_family": "DejaVu Sans"}}
        # Basic export only; semantic verification is out of scope for external SVGs.
        try:
            from sd_export import inspect_svg
            res["svg_check"] = inspect_svg(out_svg, {"nodes": []})
        except Exception:
            pass
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_import_svg(args):
    from sd_edit import import_svg_plan

    res = import_svg_plan(args.svg, args.work, args.source_file)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_demo(args):
    root = ensure_dir(args.out)
    examples = HERE.parent / "examples"
    src = examples / "mechanism_case"
    if not src.exists():
        print(json.dumps({"status": "failed", "reason": "examples/mechanism_case missing"}))
        return 2
    work = ensure_dir(root / "work")
    out = ensure_dir(root / "output")
    from sd_intake import run_intake
    from sd_extract import write_draft
    from sd_plan import build_ledger
    from sd_layout import build_spec
    from sd_render import render_and_save
    from sd_export import export_all, save_exports
    from sd_verify import verify_all
    run_intake(str(src / "input"), str(work))
    write_draft(str(work))
    ledger, materials = build_ledger(str(work))
    ds = build_spec(ledger, materials)
    json_dump(work / "diagram_spec.json", ds)
    svg = render_and_save(ds, str(work), ledger)
    _copy(svg, out / "figure.svg")
    exp = export_all(out / "figure.svg", out, ds, targets=["pdf", "png"], dpi=300)
    save_exports(exp, out)
    ver = verify_all(str(work), str(out), ds, ledger, materials, exp)
    print(json.dumps({"status": ver["status"], "summary": ver["summary"],
                      "critical": ver["critical_failures"],
                      "entities": len(ledger["entities"]),
                      "relations": len(ledger["relations"])}, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="scidraw", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--work", default=None, help="working directory (materials, plan, spec)")
        p.add_argument("--out", default=None, help="output directory (artifacts + result.json)")
        p.add_argument("--input", default="/input", help="input directory containing case.json/task.md")
        p.add_argument("--case", default=None, help="explicit case.json path")
        p.add_argument("--plan", default=None, help="explicit plan.json path (curated)")
        p.add_argument("--formats", default=None, help="comma list: pdf,png,tiff,eps")
        p.add_argument("--dpi", default=None, help="raster dpi (default 300)")

    p = sub.add_parser("intake", help="parse input materials into source spans")
    common(p)
    p.set_defaults(func=cmd_intake)
    p = sub.add_parser("bootstrap", help="generate plan.json draft from materials")
    common(p)
    p.set_defaults(func=cmd_bootstrap)
    p = sub.add_parser("plan-check", help="normalise plan and print ledger summary")
    common(p)
    p.set_defaults(func=cmd_plan_check)
    p = sub.add_parser("build", help="build figure + exports + verification + result.json")
    common(p)
    p.set_defaults(func=cmd_build)
    p = sub.add_parser("all", help="intake (if needed) -> build")
    common(p)
    p.set_defaults(func=cmd_all)
    p = sub.add_parser("edit-plan", help="apply audited semantic edits to plan.json")
    common(p)
    p.add_argument("--ops", required=True, help="JSON file with an ops list")
    p.add_argument("--build", action="store_true", help="rebuild after applying edits")
    p.set_defaults(func=cmd_edit_plan)
    p = sub.add_parser("edit-svg", help="surgical edits on an existing SVG (source preserving)")
    p.add_argument("--svg", required=True)
    p.add_argument("--out", default=None, help="output directory")
    p.add_argument("--svg-out", default=None, help="edited SVG path")
    p.add_argument("--ops", required=True)
    p.add_argument("--work", default=None)
    p.set_defaults(func=cmd_edit_svg)
    p = sub.add_parser("import-svg", help="start a plan from an existing SVG")
    p.add_argument("--svg", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--source-file", default=None)
    p.set_defaults(func=cmd_import_svg)
    p = sub.add_parser("selftest", help="run synthetic end-to-end tests")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_selftest)
    p = sub.add_parser("demo", help="run the bundled example")
    p.add_argument("--out", required=True)
    p.set_defaults(func=cmd_demo)

    args = ap.parse_args(argv)
    if args.cmd in ("intake", "bootstrap", "plan-check", "build", "all"):
        if not args.work:
            args.work = str(Path(args.out or "/app/work").parent / "work")
    try:
        return args.func(args)
    except SystemExit:
        raise
    except Exception as exc:
        traceback.print_exc()
        print(json.dumps({"status": "failed", "error": f"{type(exc).__name__}: {exc}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
