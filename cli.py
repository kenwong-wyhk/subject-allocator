#!/usr/bin/env python3
"""Command-line interface for headless/batch Subject Allocation runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from allocator.appeals import AppealConflictError, solve_appeals
from allocator.exporter import (
    build_comparison_csv_bytes,
    build_rosters_csv_bytes,
    build_stage2_csv_zip_bytes,
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
)
from allocator.parsers import (
    parse_allocation_order,
    parse_appeals,
    parse_f4_repeaters,
    parse_round1_result,
    parse_student_choices,
    suggest_subject_config,
)
from allocator.solver import solve_scenarios, validate_rank_weights


def _parse_class_override(spec: str) -> tuple[str, int, int]:
    """Parse 'VA=0..1' or 'Phy=3' into (subject, min_c, max_c)."""
    if "=" not in spec:
        raise ValueError(f"Invalid --classes override '{spec}'. Expected Subject=N or Subject=Min..Max.")
    subj, rng = spec.split("=", 1)
    subj = subj.strip()
    rng = rng.strip()
    if ".." in rng:
        lo_s, hi_s = rng.split("..", 1)
        return subj, int(lo_s), int(hi_s)
    v = int(rng)
    return subj, v, v


def _parse_cap_override(spec: str) -> tuple[str, int]:
    if "=" not in spec:
        raise ValueError(f"Invalid --subject-cap override '{spec}'. Expected Subject=Cap.")
    subj, cap_s = spec.split("=", 1)
    return subj.strip(), int(cap_s.strip())


def _parse_block_cap_override(spec: str) -> tuple[str, int]:
    """Parse 'X1:Phy=33', 'X1::Phy=33', or 'Phy=33' into (override_key, cap)."""
    if "=" not in spec:
        raise ValueError(f"Invalid --block-cap override '{spec}'. Expected Block:Subject=Cap or Subject=Cap.")
    lhs, cap_s = spec.split("=", 1)
    lhs = lhs.strip()
    cap_v = int(cap_s.strip())
    if "::" in lhs:
        blk, subj = lhs.split("::", 1)
        return f"{blk.strip()}::{subj.strip()}", cap_v
    if ":" in lhs:
        blk, subj = lhs.split(":", 1)
        return f"{blk.strip()}::{subj.strip()}", cap_v
    return lhs, cap_v


def _parse_formula_override(spec: str) -> tuple[str, str]:
    """Parse 'ICT=2 * CL + ENG + MATH' into (subject, expr)."""
    if "=" not in spec:
        raise ValueError(f"Invalid --formula override '{spec}'. Expected Subject=Expression.")
    subj, expr = spec.split("=", 1)
    subj = subj.strip()
    expr = expr.strip()
    if not subj or not expr:
        raise ValueError(f"Invalid --formula override '{spec}'. Both subject and expression are required.")
    return subj, expr


def _collect_formula_overrides(specs: list[str]) -> dict[str, str] | None:
    if not specs:
        return None
    out: dict[str, str] = {}
    for spec in specs:
        subj, expr = _parse_formula_override(spec)
        out[subj] = expr
    return out


def _parse_rank_weights_arg(raw: str) -> list[int | float]:
    """Parse --rank-weights '10,9,8,5,1,-5' or JSON array '[10, 9, 8]'."""
    txt = str(raw).strip()
    if not txt:
        raise ValueError("--rank-weights cannot be empty.")
    if txt.startswith("["):
        return validate_rank_weights(json.loads(txt))
    vals: list[float] = []
    for idx, tok in enumerate(txt.split(",")):
        part = tok.strip()
        if not part:
            raise ValueError(f"Empty value at position {idx + 1} in --rank-weights.")
        try:
            vals.append(float(part))
        except ValueError as exc:
            raise ValueError(f"Invalid weight '{part}' at position {idx + 1} in --rank-weights.") from exc
    return validate_rank_weights(vals)


def _run_stage2_appeals_cli(args: argparse.Namespace) -> int:
    if not args.round1:
        print("Error: --round1 <file> is required when running Stage 2 appeals.", file=sys.stderr)
        return 1
    r1_path = Path(args.round1)
    if not r1_path.is_file():
        print(f"Error: Round 1 file not found: {r1_path}", file=sys.stderr)
        return 1

    choices_data: dict[str, Any] | None = None
    choices_src = args.choices or args.input
    if choices_src:
        ch_path = Path(choices_src)
        if not ch_path.is_file():
            print(f"Error: Student choices file not found: {ch_path}", file=sys.stderr)
            return 1
        choices_data = parse_student_choices(ch_path.read_bytes(), ch_path.name)

    baseline = parse_round1_result(
        r1_path.read_bytes(),
        r1_path.name,
        default_cap=args.cap,
        choices_data=choices_data,
    )

    if args.order:
        ord_path = Path(args.order)
        if not ord_path.is_file():
            print(f"Error: Allocation order file not found: {ord_path}", file=sys.stderr)
            return 1
        try:
            formula_overrides = _collect_formula_overrides(args.formula)
            order_data = parse_allocation_order(
                ord_path.read_bytes(),
                ord_path.name,
                baseline["students"],
                baseline["subjects"],
                format_hint=args.order_format,
                value_type=args.order_type,
                formula_overrides=formula_overrides,
                tie_breaker=args.tie_breaker,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        from allocator.parsers import attach_order_to_baseline

        attach_order_to_baseline(baseline, order_data)
        custom_note = ""
        if order_data.get("is_customized"):
            n_cust = sum(1 for r in (order_data.get("formula_rules") or []) if r.get("is_custom"))
            custom_note = f" [custom formulas: {n_cust} edited, tie-break={order_data.get('tie_breaker')}]"
        print(
            f"Loaded allocation order ({order_data['detected_format']}): "
            f"{order_data['total_matched_students']}/{baseline['total_students']} students matched.{custom_note}"
        )

    appeals_list: list[dict[str, Any]] = []
    if args.appeals:
        ap_path = Path(args.appeals)
        if not ap_path.is_file():
            print(f"Error: Appeals file not found: {ap_path}", file=sys.stderr)
            return 1
        parsed_ap = parse_appeals(ap_path.read_bytes(), ap_path.name, baseline)
        appeals_list = parsed_ap["appeals"]
        val = parsed_ap["validation"]
        if val["warning_count"]:
            for w in val["warnings"]:
                print(f"Warning (row {w['row']}, {w['student']}): {w['message']}", file=sys.stderr)
        if val["error_count"]:
            for e in val["errors"]:
                print(f"Validation error (row {e['row']}, {e['student']}): {e['message']}", file=sys.stderr)
            print(f"Loaded {len(appeals_list)} valid appeal(s), skipped {val['error_count']} invalid row(s).")

    caps_override: dict[str, int] = {}
    for spec in args.block_cap:
        k, v = _parse_block_cap_override(spec)
        caps_override[k] = v
    for spec in args.subject_cap:
        s_name, cap_v = _parse_cap_override(spec)
        caps_override[s_name] = cap_v

    block_swap_mode = "strict_lock" if args.block_swaps in ("strict", "strict_lock") else "allow_block_swaps"
    try:
        res = solve_appeals(
            baseline=baseline,
            appeals=appeals_list,
            block_swap_mode=block_swap_mode,
            appeal_priority_mode=args.appeal_priority,
            class_caps_override=caps_override or None,
            m1_cap=args.m1_cap,
            m2_cap=args.m2_cap,
        )
    except AppealConflictError as exc:
        print(f"Conflict error: {exc}", file=sys.stderr)
        for c in exc.conflicts:
            print(f"  - {c.get('message', c)}", file=sys.stderr)
        return 2

    sm = res["summary"]
    print(
        f"Stage 2 Appeals ({block_swap_mode}, {args.appeal_priority}): "
        f"Granted {sm['granted_appeals']}/{sm['total_appeals']} ({sm['granted_pct']}%), "
        f"Direct={sm['direct_fills']}, SwapChains={sm['swap_chains']}, "
        f"NonAppealingKept={sm['non_appealing_kept_pct']}%, "
        f"SilentShifts={sm['silent_block_shifts_students']} students ({sm['silent_block_shifts_slots']} slots), "
        f"Top-{res['n_blocks']}: {sm['round1_topk_seats']}->{sm['final_topk_seats']}, "
        f"AppellantEnvy={sm['appellant_envy_count']} ({res['solve_seconds']}s)"
    )

    xlsx_bytes = build_stage2_xlsx_bytes(res)
    zip_bytes = build_stage2_csv_zip_bytes(res)

    written: list[Path] = []
    if args.out_xlsx:
        p = Path(args.out_xlsx)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(xlsx_bytes)
        written.append(p)
    if args.out_zip:
        p = Path(args.out_zip)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(zip_bytes)
        written.append(p)
    if not args.out_xlsx and not args.out_zip:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "stage2_appeals.xlsx").write_bytes(xlsx_bytes)
        (out_dir / "stage2_appeals_csv.zip").write_bytes(zip_bytes)
        (out_dir / "stage2_summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        written.append(out_dir)

    print("Exported Stage 2 outputs to: " + ", ".join(str(p.resolve()) for p in written))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run exact subject allocation (Stage 1) or post-result appeals (Stage 2)."
    )
    parser.add_argument("input", nargs="?", help="Stage 1 student choices file (.numbers, .xlsx, or .csv)")
    parser.add_argument(
        "--stage",
        choices=["initial", "appeals"],
        default="initial",
        help="Workflow stage: 'initial' (Stage 1) or 'appeals' (Stage 2; auto-selected if --round1 is given)",
    )
    parser.add_argument("--round1", help="Stage 2: saved Round 1 result file (.xlsx or students.csv)")
    parser.add_argument("--appeals", help="Stage 2: student appeals file (.numbers, .xlsx, .csv, or .tsv)")
    parser.add_argument("--choices", help="Stage 2 (optional): original student choices file for full shifted ranks")
    parser.add_argument(
        "--block-swaps",
        choices=["allow", "strict", "allow_block_swaps", "strict_lock"],
        default="allow",
        help="Stage 2 Toggle A: 'allow' (silent block swaps, default) or 'strict' (strict block lock)",
    )
    parser.add_argument(
        "--appeal-priority",
        choices=["max_appeals", "merit_priority"],
        default="max_appeals",
        help="Stage 2 Toggle B: 'max_appeals' (default) or 'merit_priority'",
    )
    parser.add_argument(
        "--block-cap",
        action="append",
        default=[],
        help="Stage 2 class cap override, e.g. --block-cap X1:Econ=33 or --block-cap Econ=33",
    )
    parser.add_argument("--out-xlsx", help="Stage 2: explicit output path for Stage 2 .xlsx workbook")
    parser.add_argument("--out-zip", help="Stage 2: explicit output path for Stage 2 CSV .zip bundle")
    parser.add_argument("--order", help="Optional per-subject student allocation order file (.numbers, .xlsx, .csv)")
    parser.add_argument(
        "--order-format",
        choices=["auto", "master_marksheet", "matrix", "ordered_lists"],
        default="auto",
        help="Allocation order file format (default: auto; supports master_marksheet, matrix, ordered_lists)",
    )
    parser.add_argument(
        "--formula",
        action="append",
        default=[],
        help="Override Master Marksheet formula for a subject, e.g. --formula 'ICT=2 * CL + ENG + MATH'",
    )
    parser.add_argument(
        "--tie-breaker",
        default=None,
        help="Master Marksheet tie-breaker column token (default: AVG), e.g. AVG, CHIN, or none",
    )
    parser.add_argument(
        "--exclude-missing-order",
        action="store_true",
        help="Automatically exclude F3 students present in choices but absent from the Master Marksheet / Order file",
    )
    parser.add_argument(
        "--exclude-id",
        action="append",
        default=[],
        help="Exclude specific student ID(s) (F3 repeaters / leaving), repeatable or comma-separated",
    )
    parser.add_argument(
        "--f4-repeaters",
        help="Optional F4 Repeaters / Priority Entrants file (.numbers, .xlsx, .csv) placed at top ranks 1..R",
    )
    parser.add_argument(
        "--order-type",
        choices=["rank", "mark"],
        default="rank",
        help="For matrix order files: 'rank' (1=highest) or 'mark' (higher=highest)",
    )
    parser.add_argument(
        "--mode",
        choices=["cohort_satisfaction", "strict_merit"],
        default="cohort_satisfaction",
        help="Allocation mode (default: cohort_satisfaction)",
    )
    parser.add_argument(
        "--scoring",
        "--scoring-target",
        "--target",
        dest="scoring",
        choices=["all", "tail_penalty", "flat_top3_linear", "linear", "custom_weights", "both"],
        default="all",
        help="Satisfaction scoring target: 'all', 'tail_penalty', 'flat_top3_linear', 'linear', 'custom_weights', or 'both' (default: all)",
    )
    parser.add_argument(
        "--rank-weights",
        default=None,
        help="Comma-separated per-rank point weights for 1st..Mth choices, e.g. '10,9,8,5,1,-5,-15,-35,-75'",
    )
    parser.add_argument(
        "--no-shift-ext3-weights",
        dest="custom_weights_shift_ext3",
        action="store_false",
        default=True,
        help="Disable shifting External-3rd backup choices to 4th+ custom weight slots",
    )
    parser.add_argument("--blocks", default="X1,X2,X3", help="Comma-separated block names (2 to 5, default: X1,X2,X3)")
    parser.add_argument("--cap", type=int, default=32, help="Default max class size (default: 32)")
    parser.add_argument("--m1-cap", type=int, default=None, help="Max capacity for Mathematics M1 (default: 36; 0 = closed)")
    parser.add_argument("--m2-cap", type=int, default=None, help="Max capacity for Mathematics M2 (default: 36; 0 = closed)")
    parser.add_argument(
        "--classes",
        action="append",
        default=[],
        help="Override class range per subject, e.g. --classes VA=0..1 --classes Bio=2",
    )
    parser.add_argument(
        "--subject-cap",
        action="append",
        default=[],
        help="Override max class size per subject, e.g. --subject-cap Phy=30",
    )
    parser.add_argument("--out-dir", default="allocation_output", help="Output directory for .xlsx, .csv, and summary.json")
    parser.add_argument("--no-option-b", action="store_true", help="Deprecated alias: run only 'linear' target when --scoring is default")
    parser.add_argument(
        "--exhaustive",
        action="store_true",
        help="Run exhaustive global optimality proof across all enumerated block layouts",
    )
    args = parser.parse_args(argv)

    if args.stage == "appeals" or args.round1:
        return _run_stage2_appeals_cli(args)

    if not args.input:
        print("Error: input student choices file is required for Stage 1 (or pass --round1 for Stage 2).", file=sys.stderr)
        return 1

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"Error: Input file not found: {in_path}", file=sys.stderr)
        return 1

    parsed = parse_student_choices(in_path.read_bytes(), in_path.name)
    if parsed.get("reduced_load_students") or parsed.get("extra_elective_students"):
        print(
            f"External electives detected: {parsed['reduced_load_students']} reduced-load (3rd elective), "
            f"{parsed['extra_elective_students']} extra (4th elective); "
            f"{parsed['required_in_school_seats']} total in-school seats at 3 blocks."
        )
    block_names = [b.strip() for b in args.blocks.split(",") if b.strip()]
    n_blocks = len(block_names)

    subj_configs = suggest_subject_config(
        parsed["subjects"], parsed["demand"], n_blocks=n_blocks, default_cap=args.cap
    )
    cfg_by_lower = {c["subject"].lower(): c for c in subj_configs}

    for item in args.classes:
        s_name, lo, hi = _parse_class_override(item)
        if s_name.lower() not in cfg_by_lower:
            print(f"Warning: unknown subject '{s_name}' in --classes", file=sys.stderr)
            continue
        cfg_by_lower[s_name.lower()]["min_classes"] = lo
        cfg_by_lower[s_name.lower()]["max_classes"] = hi

    for item in args.subject_cap:
        s_name, cap_v = _parse_cap_override(item)
        if s_name.lower() not in cfg_by_lower:
            print(f"Warning: unknown subject '{s_name}' in --subject-cap", file=sys.stderr)
            continue
        cfg_by_lower[s_name.lower()]["max_class_size"] = cap_v

    order_data: dict[str, Any] | None = None
    if args.order:
        ord_path = Path(args.order)
        if not ord_path.is_file():
            print(f"Error: Allocation order file not found: {ord_path}", file=sys.stderr)
            return 1
        try:
            formula_overrides = _collect_formula_overrides(args.formula)
            order_data = parse_allocation_order(
                ord_path.read_bytes(),
                ord_path.name,
                parsed["students"],
                parsed["subjects"],
                format_hint=args.order_format,
                value_type=args.order_type,
                formula_overrides=formula_overrides,
                tie_breaker=args.tie_breaker,
            )
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        custom_note = ""
        if order_data.get("is_customized"):
            n_cust = sum(1 for r in (order_data.get("formula_rules") or []) if r.get("is_custom"))
            custom_note = f" [custom formulas: {n_cust} edited, tie-break={order_data.get('tie_breaker')}]"
        print(
            f"Loaded allocation order ({order_data['detected_format']}): "
            f"{order_data['total_matched_students']}/{parsed['total_students']} students matched.{custom_note}"
        )

    excluded_ids: list[str] = []
    excluded_reasons: dict[str, str] = {}
    for raw_spec in args.exclude_id:
        for tok in str(raw_spec).split(","):
            t = tok.strip()
            if t and t not in excluded_ids:
                excluded_ids.append(t)
                excluded_reasons[t] = "Excluded via CLI"
    if args.exclude_missing_order and order_data and order_data.get("missing_from_order_ids"):
        for cand in order_data.get("excluded_candidates") or []:
            cid = cand["id_str"]
            if cid not in excluded_ids:
                excluded_ids.append(cid)
                excluded_reasons[cid] = cand.get("reason") or "Absent from Marksheet / Order"

    f4_repeaters: list[dict[str, Any]] = []
    if args.f4_repeaters:
        f4_path = Path(args.f4_repeaters)
        if not f4_path.is_file():
            print(f"Error: F4 repeaters file not found: {f4_path}", file=sys.stderr)
            return 1
        parsed_f4 = parse_f4_repeaters(f4_path.read_bytes(), f4_path.name, parsed["subjects"])
        f4_repeaters = parsed_f4["repeaters"]
        print(f"Loaded {len(f4_repeaters)} F4 repeater(s) / priority entrant(s) (top ranks 1..{len(f4_repeaters)}).")

    parsed_rank_weights: list[int | float] | None = None
    if args.rank_weights is not None:
        try:
            parsed_rank_weights = _parse_rank_weights_arg(args.rank_weights)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    scoring_target = "linear" if (args.no_option_b and args.scoring in ("all", "both")) else args.scoring
    config: dict[str, Any] = {
        "block_names": block_names,
        "allocation_mode": args.mode,
        "scoring_target": scoring_target,
        "custom_weights_shift_ext3": bool(args.custom_weights_shift_ext3),
        "subjects_config": subj_configs,
        "exhaustive": bool(args.exhaustive),
        "excluded_ids": excluded_ids,
        "excluded_reasons": excluded_reasons,
        "f4_repeaters": f4_repeaters,
    }
    if args.m1_cap is not None:
        config["m1_cap"] = args.m1_cap
    if args.m2_cap is not None:
        config["m2_cap"] = args.m2_cap
    if parsed_rank_weights is not None:
        config["rank_weights"] = parsed_rank_weights
    try:
        res = solve_scenarios(parsed["students"], parsed["subjects"], config, order_data=order_data)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for sc in res["scenarios"]:
        slug = sc["slug"]
        (out_dir / f"{slug}.xlsx").write_bytes(build_xlsx_bytes(sc, parsed["subjects"], all_scenarios=res["scenarios"]))
        (out_dir / f"{slug}_students.csv").write_bytes(build_students_csv_bytes(sc, parsed["subjects"]))
        (out_dir / f"{slug}_rosters.csv").write_bytes(build_rosters_csv_bytes(sc))
        excl_tag = f" [excl: {','.join(sc['excluded_subjects'])}]" if sc.get("excluded_subjects") else ""
        score_tag = (
            f"Tail={sc.get('tail_penalty_units', 0)}"
            if sc.get("scoring_target") == "tail_penalty"
            else f"Pts={sc.get('scoring_points')}/{sc.get('scoring_points_max')}"
        )
        print(
            f"  {sc['label']}{excl_tag}: Primary {sc['topk_seats']}/{sc['total_seats']} ({sc['topk_seats_pct']}%), "
            f"Full={sc['full_topk_students']}/{sc['n_students']}, RankSum={sc['total_rank_sum']}, "
            f"{score_tag}, +1={sc.get('miss_1_seats', sc['rank_k1_seats'])} "
            f"+2={sc.get('miss_2_seats', sc['rank_k2_seats'])} "
            f"+3+={sc.get('miss_3_plus_seats', sc['rank_k3_plus_seats'])} "
            f"Multi={sc.get('multi_miss_students', 0)}, Envy={sc['justified_envy_count']} ({sc['solve_seconds']}s)"
        )

    (out_dir / "comparison_summary.csv").write_bytes(build_comparison_csv_bytes(res["scenarios"]))
    (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Exported {len(res['scenarios'])} scenario(s) to {out_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
