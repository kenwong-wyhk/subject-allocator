#!/usr/bin/env python3
"""Command-line interface for headless/batch Subject Allocation runs."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from allocator.exporter import (
    build_comparison_csv_bytes,
    build_rosters_csv_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
)
from allocator.parsers import parse_allocation_order, parse_student_choices, suggest_subject_config
from allocator.solver import solve_scenarios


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run exact subject allocation from .numbers, .xlsx, or .csv files."
    )
    parser.add_argument("input", help="Path to student choices file (.numbers, .xlsx, or .csv)")
    parser.add_argument("--order", help="Optional per-subject student allocation order file (.numbers, .xlsx, .csv)")
    parser.add_argument(
        "--order-format",
        choices=["auto", "matrix", "ordered_lists"],
        default="auto",
        help="Allocation order file format (default: auto)",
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
        "--target",
        dest="scoring",
        choices=["both", "linear", "flat_top3_linear"],
        default="both",
        help="Satisfaction scoring target: 'both' (compare side-by-side), 'linear', or 'flat_top3_linear' (default: both)",
    )
    parser.add_argument("--blocks", default="X1,X2,X3", help="Comma-separated block names (2 to 5, default: X1,X2,X3)")
    parser.add_argument("--cap", type=int, default=32, help="Default max class size (default: 32)")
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
        order_data = parse_allocation_order(
            ord_path.read_bytes(),
            ord_path.name,
            parsed["students"],
            parsed["subjects"],
            format_hint=args.order_format,
            value_type=args.order_type,
        )
        print(
            f"Loaded allocation order ({order_data['detected_format']}): "
            f"{order_data['total_matched_students']}/{parsed['total_students']} students matched."
        )

    scoring_target = "linear" if (args.no_option_b and args.scoring == "both") else args.scoring
    config = {
        "block_names": block_names,
        "allocation_mode": args.mode,
        "scoring_target": scoring_target,
        "subjects_config": subj_configs,
        "exhaustive": bool(args.exhaustive),
    }
    res = solve_scenarios(parsed["students"], parsed["subjects"], config, order_data=order_data)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for sc in res["scenarios"]:
        slug = sc["slug"]
        (out_dir / f"{slug}.xlsx").write_bytes(build_xlsx_bytes(sc, parsed["subjects"], all_scenarios=res["scenarios"]))
        (out_dir / f"{slug}_students.csv").write_bytes(build_students_csv_bytes(sc, parsed["subjects"]))
        (out_dir / f"{slug}_rosters.csv").write_bytes(build_rosters_csv_bytes(sc))
        excl_tag = f" [excl: {','.join(sc['excluded_subjects'])}]" if sc.get("excluded_subjects") else ""
        print(
            f"  {sc['label']}{excl_tag}: Top-{n_blocks} {sc['topk_seats']}/{sc['total_seats']} ({sc['topk_seats_pct']}%), "
            f"RankSum={sc['total_rank_sum']}, Pen>{n_blocks}={sc.get('penalty_gt_k', 0)}, "
            f"Pts={sc.get('scoring_points')}/{sc.get('scoring_points_max')}, "
            f"{n_blocks+1}th={sc['rank_k1_seats']} {n_blocks+2}th={sc['rank_k2_seats']} "
            f"{n_blocks+3}th+={sc['rank_k3_plus_seats']}, Envy={sc['justified_envy_count']} ({sc['solve_seconds']}s)"
        )

    (out_dir / "comparison_summary.csv").write_bytes(build_comparison_csv_bytes(res["scenarios"]))
    (out_dir / "summary.json").write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Exported {len(res['scenarios'])} scenario(s) to {out_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
