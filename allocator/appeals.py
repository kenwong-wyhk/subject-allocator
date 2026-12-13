"""Exact Stage 2 Post-Result Subject Appeal (Drop & Add) Optimization Engine.

Pure Python 3 stdlib only. Reuses the Column-Generation Revised Simplex LP core
from allocator.solver and solves to provable integer optimality via Branch-and-Bound.

Features:
- Fixed Round 1 offered classes (block, subject) with user-editable class capacities.
- Toggle A (Non-Appealing Student Protection):
    * allow_block_swaps (default): 100% of non-appealing students (and declined appellants)
      keep their exact Round 1 subject set; silent period shifts across multi-class
      subjects are allowed only when they unlock higher-priority appeals, with a strict
      secondary minimization of moved (student, block) assignments.
    * strict_lock: Non-appealing students (and declined appellants) are strictly locked
      to their exact Round 1 (block -> subject) slots (0 silent block shifts).
- Toggle B (Contested-Seat Priority):
    * max_appeals (default): Maximize granted appeals (primary strongly preferred over
      backup), breaking ties by allocation-order merit on the Add subject, then Round 1
      preference improvement / hardship, then minimal block shifts.
    * merit_priority: Sequential lexicographic feasibility locking ordered by subject
      merit on the requested Add subject (falling back to preference improvement when
      no allocation order is loaded), allowing non-competing multi-way swap chains
      while provably guaranteeing zero justified envy among appellants.
- Force Approve / Force Reject overrides with exact Irreducible Infeasible Subset (IIS)
  conflict diagnostics when forced appeals conflict with capacities, blocks, or each other.
- Direct-fill vs multi-way swap chain decomposition and provably accurate per-appeal
  decline diagnostics.
"""

from __future__ import annotations

import itertools
import math
import time
from typing import Any

from .parsers import (
    ADD_EXTERNAL_3RD,
    DEFAULT_MATH_MODULE_CAP,
    DROP_NONE,
    MATH_ORDER_KEY,
    format_appeal_subject_display,
    format_math_appeal_display,
    normalize_assigned_math_module,
    normalize_math_module_cap,
    normalize_math_module_choice,
    parse_math_module_prefs,
    rank_ordinal,
    validate_appeals,
)
from .solver import solve_lp_cg


class AppealConflictError(ValueError):
    """Raised when Force Approve appeals or tight edited capacities cannot be satisfied."""

    def __init__(self, message: str, conflicts: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.conflicts: list[dict[str, Any]] = conflicts or []


# ---------------------------------------------------------------------------
# Internal helpers: timetable placements & reduced exact MILP
# ---------------------------------------------------------------------------


def _enumerate_block_placements(
    subj_set: frozenset[int],
    n_blocks: int,
    subj_to_blocks: list[list[int]],
    blk_subj_to_cls: dict[tuple[int, int], int],
    r1_blk_tup: tuple[int | None, ...],
) -> list[tuple[tuple[int, ...], tuple[int | None, ...]]]:
    """Return all valid (cls_tup, block_subj_tup) placements of subj_set into 0..n_blocks-1."""
    subjs_sorted = sorted(subj_set, key=lambda s: (len(subj_to_blocks[s]), s))
    k = len(subjs_sorted)
    if k > n_blocks:
        return []
    for s in subjs_sorted:
        if not subj_to_blocks[s]:
            return []

    placements: list[tuple[tuple[int, ...], tuple[int | None, ...]]] = []
    slot: list[int | None] = [None] * n_blocks
    used_blocks: list[bool] = [False] * n_blocks

    def rec(pos: int) -> None:
        if pos == k:
            blk_tup = tuple(slot)
            cls_tup = tuple(blk_subj_to_cls[(b, s)] for b, s in enumerate(blk_tup) if s is not None)
            placements.append((cls_tup, blk_tup))
            return
        s = subjs_sorted[pos]
        for b in subj_to_blocks[s]:
            if not used_blocks[b]:
                used_blocks[b] = True
                slot[b] = s
                rec(pos + 1)
                slot[b] = None
                used_blocks[b] = False

    rec(0)
    # Sort so exact Round 1 placement (0 diffs) comes first
    placements.sort(
        key=lambda item: (
            sum(1 for b in range(n_blocks) if item[1][b] != r1_blk_tup[b]),
            item[0],
        )
    )
    return placements


def _solve_reduced_milp(
    n_students: int,
    cls_caps: list[int],
    allowed_opts_per_student: list[list[tuple[int, int, int, tuple[int, ...]]]],
    # each entry: (orig_opt_idx, cost1, cost2, cls_tup)
    use_secondary: bool = False,
    max_nodes: int = 80,
) -> tuple[tuple[int, int] | None, dict[int, int] | None, list[int]]:
    """Solve exact integer assignment over filtered student options with locked-student reduction.

    Returns (best_obj_pair, full_assign_map_orig_opt_idx, overloaded_class_indices).
    """
    n_classes = len(cls_caps)
    rem_caps = list(cls_caps)
    fixed_assign: dict[int, int] = {}
    fixed_cost1 = 0
    fixed_cost2 = 0

    # Active pool: stu_idx -> list of (orig_opt_idx, cost1, cost2, cls_tup)
    active: dict[int, list[tuple[int, int, int, tuple[int, ...]]]] = {}
    for i in range(n_students):
        opts = allowed_opts_per_student[i]
        if not opts:
            return None, None, []
        active[i] = list(opts)

    # Exact fixpoint reduction: lock singleton students & prune options using 0-residual classes
    while True:
        changed = False
        to_lock: list[int] = []
        for i, opts in active.items():
            if len(opts) == 1:
                to_lock.append(i)
        if to_lock:
            changed = True
            for i in to_lock:
                orig_k, c1, c2, c_tup = active.pop(i)[0]
                fixed_assign[i] = orig_k
                fixed_cost1 += c1
                fixed_cost2 += c2
                for c in c_tup:
                    rem_caps[c] -= 1
            overloaded = [c for c in range(n_classes) if rem_caps[c] < 0]
            if overloaded:
                return None, None, overloaded

        zero_caps = {c for c in range(n_classes) if rem_caps[c] == 0}
        if zero_caps and active:
            for i in list(active.keys()):
                before = active[i]
                after = [opt for opt in before if all(c not in zero_caps for c in opt[3])]
                if not after:
                    return None, None, []
                if len(after) < len(before):
                    active[i] = after
                    changed = True

        if not changed:
            break

    if not active:
        return (fixed_cost1, fixed_cost2), fixed_assign, []

    # Compact active students and active classes for fast CG Simplex + B&B
    act_students = sorted(active.keys())
    referenced_cls = sorted({c for i in act_students for opt in active[i] for c in opt[3]})
    cls_remap = {c: new_c for new_c, c in enumerate(referenced_cls)}
    sub_caps = [rem_caps[c] for c in referenced_cls]

    # Build stu_opts in exact format expected by solve_lp_cg:
    #   (cost1, cost2, mapped_c_tup, orig_opt_idx_tuple)
    stu_opts_lp: list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]] = []
    orig_k_lookup: list[list[int]] = []
    any_c2 = False
    for i in act_students:
        sorted_opts = sorted(active[i], key=lambda x: (x[1], x[2], x[3]))
        lp_list: list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]] = []
        k_list: list[int] = []
        for orig_k, c1, c2, c_tup in sorted_opts:
            if c2 != 0:
                any_c2 = True
            mapped_c = tuple(cls_remap[c] for c in c_tup)
            lp_list.append((c1, c2, mapped_c, (orig_k,)))
            k_list.append(orig_k)
        stu_opts_lp.append(lp_list)
        orig_k_lookup.append(k_list)

    n_act = len(act_students)
    use_tie = bool(use_secondary and any_c2)
    best_obj: list[int] = [10**18, 10**18]
    best_sub_assign: list[dict[int, int] | None] = [None]
    nodes = [0]

    def bnb(forbidden: set[tuple[int, int]], forced: dict[int, set[int]]) -> None:
        if nodes[0] >= max_nodes:
            return
        nodes[0] += 1
        obj1, obj2, sol = solve_lp_cg(
            stu_opts_lp,
            n_act,
            sub_caps,
            forbidden,
            forced,
            use_merit_tiebreak=use_tie,
        )
        if obj1 is None or sol is None:
            return
        lb1 = math.ceil(obj1 - 1e-6)
        lb2 = math.ceil(obj2 - 1e-6) if use_tie else 0
        if lb1 > best_obj[0] or (lb1 == best_obj[0] and (not use_tie or lb2 >= best_obj[1])):
            return

        frac = [(val, si, k) for (si, k), val in sol.items() if 1e-5 < val < 1.0 - 1e-5]
        if not frac:
            iv1 = round(obj1)
            iv2 = round(obj2) if use_tie else 0
            if iv1 < best_obj[0] or (iv1 == best_obj[0] and use_tie and iv2 < best_obj[1]):
                best_obj[0] = iv1
                best_obj[1] = iv2
                best_sub_assign[0] = {si: k for (si, k), val in sol.items() if val > 0.5}
            return

        _, bi, bk = min(frac, key=lambda x: abs(x[0] - 0.5))
        f2 = dict(forced)
        f2[bi] = {bk}
        bnb(forbidden, f2)
        bnb(forbidden | {(bi, bk)}, forced)

    bnb(set(), {})
    if best_sub_assign[0] is None:
        return None, None, []

    full_assign = dict(fixed_assign)
    for local_i, local_k in best_sub_assign[0].items():
        orig_stu = act_students[local_i]
        full_assign[orig_stu] = orig_k_lookup[local_i][local_k]

    # Exact capacity verification
    verify_loads = [0] * n_classes
    for i in range(n_students):
        chosen_orig = full_assign[i]
        chosen_opt = next(o for o in allowed_opts_per_student[i] if o[0] == chosen_orig)
        for c in chosen_opt[3]:
            verify_loads[c] += 1
    if any(verify_loads[c] > cls_caps[c] for c in range(n_classes)):
        return None, None, [c for c in range(n_classes) if verify_loads[c] > cls_caps[c]]

    return (fixed_cost1 + best_obj[0], fixed_cost2 + best_obj[1]), full_assign, []


# ---------------------------------------------------------------------------
# Main Stage 2 Appeal Optimizer
# ---------------------------------------------------------------------------


def _format_slots_str(
    block_names: list[str],
    subjects: list[str],
    blk_tup: tuple[int | None, ...],
    ext_3rd_labels: list[str] | None = None,
) -> str:
    ext_list = list(ext_3rd_labels or [])
    ext_pos = 0
    parts: list[str] = []
    for b_idx, s_idx in enumerate(blk_tup):
        bn = block_names[b_idx]
        if s_idx is not None:
            parts.append(f"{bn}: {subjects[s_idx]}")
        else:
            ext_nm = ext_list[ext_pos] if ext_pos < len(ext_list) else "External"
            ext_pos += 1
            lbl = f"Free ({ext_nm})" if ext_nm != "External" else "Free (Ext)"
            parts.append(f"{bn}: {lbl}")
    return " · ".join(parts)


def _format_order_val(rank: int | None, raw: Any, val_type: str | None) -> str:
    if rank is None:
        return ""
    if raw is not None and val_type == "mark":
        return f"#{rank} ({raw})"
    return f"#{rank}"


def _solve_math_appeals(
    students: list[dict[str, Any]],
    clean_appeals: list[dict[str, Any]],
    stu_idx_by_id: dict[str, int],
    m1_cap: int,
    m2_cap: int,
    appeal_priority_mode: str,
    order_obj: dict[str, Any] | None,
    baseline_math_summary: dict[str, Any] | None,
    merit_value_type: str | None,
    existing_swap_chain_count: int,
) -> dict[str, Any]:
    """Solve Stage 2 Mathematics Extended Part (M1 / M2) add, drop, and switch appeals to exact optimality.

    Independent of X1..X3 timetable blocks (zero cross-block conflict):
    - Non-appealing students and force-rejected math appellants keep their Round 1 assigned module.
    - Handles freed seats from drops and cyclic M1 <-> M2 swaps at full capacity.
    - Supports Auto / Force Approve / Force Reject overrides with clear conflict errors.
    - Prioritizes scarce seats by Math priority rank (merit_priority enforces strict Math priority;
      max_appeals maximizes (primary, backup) granted appeals breaking ties by Math rank).
    """
    n_students = len(students)
    cap1 = normalize_math_module_cap(m1_cap, default=DEFAULT_MATH_MODULE_CAP)
    cap2 = normalize_math_module_cap(m2_cap, default=DEFAULT_MATH_MODULE_CAP)
    caps = {"M1": cap1, "M2": cap2}

    r1_math: list[str] = []
    math_choices: list[str] = []
    for st in students:
        rm = normalize_assigned_math_module(
            st.get("assigned_math_module") if "assigned_math_module" in st else st.get("math_module")
        )
        rc = normalize_math_module_choice(
            st.get("math_module_choice") if "math_module_choice" in st else (st.get("math_module") or rm)
        )
        r1_math.append(rm)
        math_choices.append(rc)

    r1_m1_enr = sum(1 for m in r1_math if m == "M1")
    r1_m2_enr = sum(1 for m in r1_math if m == "M2")

    # Resolve Math priority ranks from attached order_obj or student math_order_rank metadata
    ord_active = bool(order_obj and order_obj.get("active"))
    ord_ranks = (order_obj.get("order_ranks") or {}) if ord_active else {}
    ord_raw = (order_obj.get("order_raw") or {}) if ord_active else {}
    top_mr = (order_obj.get("math_order_ranks") or {}) if ord_active else {}
    top_mw = (order_obj.get("math_order_raw") or {}) if ord_active else {}

    has_unified = ord_active and (
        any(ord_ranks.get(st["id_str"], {}).get(MATH_ORDER_KEY) is not None for st in students)
        or any(top_mr.get(st["id_str"]) is not None for st in students)
    )
    has_m1_col = ord_active and any(ord_ranks.get(st["id_str"], {}).get("M1") is not None for st in students)
    has_m2_col = ord_active and any(ord_ranks.get(st["id_str"], {}).get("M2") is not None for st in students)
    has_stu_mr = any(st.get("math_order_rank") is not None for st in students)
    has_math_order = bool(has_unified or has_m1_col or has_m2_col or has_stu_mr)

    rank_for_mod: dict[str, list[int | None]] = {"M1": [None] * n_students, "M2": [None] * n_students}
    raw_for_mod: dict[str, list[Any]] = {"M1": [None] * n_students, "M2": [None] * n_students}
    disp_rank: list[int | None] = [None] * n_students
    disp_raw: list[Any] = [None] * n_students

    if has_math_order:
        for i, st in enumerate(students):
            sid = st["id_str"]
            sr = ord_ranks.get(sid, {})
            sw = ord_raw.get(sid, {})
            u_r = sr.get(MATH_ORDER_KEY)
            u_w = sw.get(MATH_ORDER_KEY)
            if u_r is None and sid in top_mr:
                u_r = top_mr.get(sid)
                u_w = top_mw.get(sid)
            if u_r is None and not (has_m1_col or has_m2_col) and st.get("math_order_rank") is not None:
                u_r = st.get("math_order_rank")
                u_w = st.get("math_raw_score")
            m1_r = sr.get("M1") if (has_m1_col and sr.get("M1") is not None) else (u_r if u_r is not None else sr.get("M2"))
            m1_w = sw.get("M1") if (has_m1_col and sr.get("M1") is not None) else (u_w if u_r is not None else sw.get("M2"))
            m2_r = sr.get("M2") if (has_m2_col and sr.get("M2") is not None) else (u_r if u_r is not None else sr.get("M1"))
            m2_w = sw.get("M2") if (has_m2_col and sr.get("M2") is not None) else (u_w if u_r is not None else sw.get("M1"))
            rank_for_mod["M1"][i] = int(m1_r) if m1_r is not None else (n_students + 1)
            rank_for_mod["M2"][i] = int(m2_r) if m2_r is not None else (n_students + 1)
            raw_for_mod["M1"][i] = m1_w
            raw_for_mod["M2"][i] = m2_w
            if u_r is not None:
                disp_rank[i] = int(u_r)
                disp_raw[i] = u_w
            elif r1_math[i] in ("M1", "M2"):
                disp_rank[i] = rank_for_mod[r1_math[i]][i]
                disp_raw[i] = raw_for_mod[r1_math[i]][i]
            else:
                disp_rank[i] = rank_for_mod["M1"][i]
                disp_raw[i] = raw_for_mod["M1"][i]

    def _f4_flag(stu_i: int) -> int:
        st = students[stu_i]
        return 0 if (st.get("is_f4_repeater") or int(st.get("priority_tier") or 2) == 1) else 1

    def _prio_num(stu_i: int, mod: str) -> int:
        if has_math_order and mod in ("M1", "M2"):
            rv = rank_for_mod[mod][stu_i]
            if rv is not None:
                return int(rv)
        if _f4_flag(stu_i) == 0:
            pr = students[stu_i].get("priority_rank")
            return int(pr) if pr is not None else (stu_i + 1)
        return (n_students + 10) + stu_i

    def _item_key(item: dict[str, Any], mod: str | None = None) -> tuple[int, int, int, int]:
        si = item["student_idx"]
        tmod = mod or item["primary_target"] or item["r1_math"] or "M1"
        pr_v = int(students[si]["priority_rank"]) if students[si].get("priority_rank") is not None else 10**6
        return (_prio_num(si, tmod), _f4_flag(si), pr_v, si)

    # Round 1 cut-offs
    bms = baseline_math_summary or {}
    r1_m1_admitted = [i for i in range(n_students) if r1_math[i] == "M1" and rank_for_mod["M1"][i] is not None]
    r1_m2_admitted = [i for i in range(n_students) if r1_math[i] == "M2" and rank_for_mod["M2"][i] is not None]
    r1_m1_cut_r = max((rank_for_mod["M1"][i] or 0) for i in r1_m1_admitted) if r1_m1_admitted else bms.get("m1_cutoff_rank")
    r1_m1_cut_w = raw_for_mod["M1"][max(r1_m1_admitted, key=lambda i: rank_for_mod["M1"][i] or 0)] if r1_m1_admitted else bms.get("m1_cutoff_raw")
    r1_m2_cut_r = max((rank_for_mod["M2"][i] or 0) for i in r1_m2_admitted) if r1_m2_admitted else bms.get("m2_cutoff_rank")
    r1_m2_cut_w = raw_for_mod["M2"][max(r1_m2_admitted, key=lambda i: rank_for_mod["M2"][i] or 0)] if r1_m2_admitted else bms.get("m2_cutoff_raw")

    math_items: list[dict[str, Any]] = []
    for ap in clean_appeals:
        ma = str(ap.get("math_appeal") or "").strip()
        if not ma:
            continue
        si = stu_idx_by_id[ap["student_id"]]
        rm = r1_math[si]
        ov = str(ap.get("math_override") or ap.get("override") or "auto").strip().lower()
        if ov not in ("auto", "force_approve", "force_reject"):
            ov = "auto"
        if ma == "drop":
            pt, bt = "", None
        elif ma == "add_m1":
            pt, bt = "M1", None
        elif ma == "add_m2":
            pt, bt = "M2", None
        elif ma == "add_m1_b2":
            pt, bt = "M1", "M2"
        elif ma == "add_m2_b1":
            pt, bt = "M2", "M1"
        elif ma == "switch_m1_m2":
            pt, bt = "M2", None
        elif ma == "switch_m2_m1":
            pt, bt = "M1", None
        else:
            continue
        math_items.append(
            {
                "m_idx": len(math_items),
                "appeal_id": ap["appeal_id"],
                "student_idx": si,
                "student_id": students[si]["id_str"],
                "math_appeal": ma,
                "display": format_math_appeal_display(ma, rm),
                "r1_math": rm,
                "primary_target": pt,
                "backup_target": bt,
                "override": ov,
                "note": ap.get("note") or "",
                "is_combined": bool(ap.get("drop_subject") and ap.get("add_subject")),
            }
        )

    final_math = list(r1_math)
    outcomes: dict[int, str] = {}  # m_idx -> 'primary' | 'backup' | 'declined'
    final_target: dict[int, str] = {}  # m_idx -> '' | 'M1' | 'M2'

    def _is_feasible(e1: int, e2: int, f_bak: int, rem_sw12: int, rem_sw21: int, c1: int, c2: int) -> bool:
        return (
            e1 + e2 + f_bak <= c1 + c2
            and e1 - rem_sw12 <= c1
            and e2 - rem_sw21 <= c2
        )

    if math_items:
        # Categorize math appeal items
        forced_drops: list[dict[str, Any]] = []
        auto_drops: list[dict[str, Any]] = []
        forced_single: list[dict[str, Any]] = []
        forced_b12: list[dict[str, Any]] = []
        forced_b21: list[dict[str, Any]] = []
        auto_sw12: list[dict[str, Any]] = []
        auto_sw21: list[dict[str, Any]] = []
        auto_add1: list[dict[str, Any]] = []
        auto_add2: list[dict[str, Any]] = []
        auto_b12: list[dict[str, Any]] = []
        auto_b21: list[dict[str, Any]] = []

        for it in math_items:
            ov = it["override"]
            ma = it["math_appeal"]
            if ov == "force_reject":
                outcomes[it["m_idx"]] = "declined"
                final_target[it["m_idx"]] = it["r1_math"]
            elif ma == "drop":
                (forced_drops if ov == "force_approve" else auto_drops).append(it)
            elif ov == "force_approve":
                if ma == "add_m1_b2":
                    forced_b12.append(it)
                elif ma == "add_m2_b1":
                    forced_b21.append(it)
                else:
                    forced_single.append(it)
            else:
                if ma == "switch_m1_m2":
                    auto_sw12.append(it)
                elif ma == "switch_m2_m1":
                    auto_sw21.append(it)
                elif ma == "add_m1":
                    auto_add1.append(it)
                elif ma == "add_m2":
                    auto_add2.append(it)
                elif ma == "add_m1_b2":
                    auto_b12.append(it)
                elif ma == "add_m2_b1":
                    auto_b21.append(it)

        # Sort every bucket by Math priority rank
        forced_b12.sort(key=lambda x: _item_key(x, "M1"))
        forced_b21.sort(key=lambda x: _item_key(x, "M2"))
        auto_sw12.sort(key=lambda x: _item_key(x, "M2"))
        auto_sw21.sort(key=lambda x: _item_key(x, "M1"))
        auto_add1.sort(key=lambda x: _item_key(x, "M1"))
        auto_add2.sort(key=lambda x: _item_key(x, "M2"))
        auto_b12.sort(key=lambda x: _item_key(x, "M1"))
        auto_b21.sort(key=lambda x: _item_key(x, "M2"))

        # Approve all non-rejected drops immediately (drops only free seats)
        e1 = r1_m1_enr
        e2 = r1_m2_enr
        for it in forced_drops + auto_drops:
            if it["r1_math"] == "M1":
                e1 -= 1
            elif it["r1_math"] == "M2":
                e2 -= 1
            outcomes[it["m_idx"]] = "primary"
            final_target[it["m_idx"]] = ""
            final_math[it["student_idx"]] = ""

        # Apply all single-target forced approvals
        forced_m1_entrants: list[dict[str, Any]] = []
        forced_m2_entrants: list[dict[str, Any]] = []
        for it in forced_single:
            if it["r1_math"] == "M1":
                e1 -= 1
            elif it["r1_math"] == "M2":
                e2 -= 1
            if it["primary_target"] == "M1":
                e1 += 1
                forced_m1_entrants.append(it)
            elif it["primary_target"] == "M2":
                e2 += 1
                forced_m2_entrants.append(it)
            outcomes[it["m_idx"]] = "primary"
            final_target[it["m_idx"]] = it["primary_target"]
            final_math[it["student_idx"]] = it["primary_target"]

        has_any_forced_entry = bool(forced_m1_entrants or forced_m2_entrants or forced_b12 or forced_b21)
        f_bak_total = len(forced_b12) + len(forced_b21)

        # Strict feasibility check for Force Approve math appeals
        if has_any_forced_entry and not _is_feasible(
            e1, e2, f_bak_total, len(auto_sw12), len(auto_sw21), cap1, cap2
        ):
            conflicts: list[dict[str, Any]] = []
            if e1 - len(auto_sw12) > cap1 and (forced_m1_entrants or forced_b12 or forced_b21):
                inv = forced_m1_entrants or (forced_b12 + forced_b21)
                conflicts.append(
                    {
                        "type": "math_capacity",
                        "subject": "M1",
                        "appeal_ids": [x["appeal_id"] for x in inv],
                        "students": [f"{students[x['student_idx']]['name']} ({x['student_id']})" for x in inv],
                        "message": f"Force-approved M1 appeals exceed M1 capacity ({e1 - len(auto_sw12)} required vs cap {cap1}).",
                    }
                )
            if e2 - len(auto_sw21) > cap2 and (forced_m2_entrants or forced_b12 or forced_b21):
                inv = forced_m2_entrants or (forced_b12 + forced_b21)
                conflicts.append(
                    {
                        "type": "math_capacity",
                        "subject": "M2",
                        "appeal_ids": [x["appeal_id"] for x in inv],
                        "students": [f"{students[x['student_idx']]['name']} ({x['student_id']})" for x in inv],
                        "message": f"Force-approved M2 appeals exceed M2 capacity ({e2 - len(auto_sw21)} required vs cap {cap2}).",
                    }
                )
            if e1 + e2 + f_bak_total > cap1 + cap2 and not conflicts:
                inv = forced_m1_entrants + forced_m2_entrants + forced_b12 + forced_b21
                conflicts.append(
                    {
                        "type": "math_capacity",
                        "subject": "M1 / M2",
                        "appeal_ids": [x["appeal_id"] for x in inv],
                        "students": [f"{students[x['student_idx']]['name']} ({x['student_id']})" for x in inv],
                        "message": (
                            f"Force-approved M1/M2 appeals require {e1 + e2 + f_bak_total} combined seats "
                            f"but total M1+M2 capacity is {cap1 + cap2} (M1={cap1}, M2={cap2})."
                        ),
                    }
                )
            raise AppealConflictError(
                conflicts[0]["message"] if conflicts else "Force-approved M1/M2 appeals exceed module capacity.",
                conflicts=conflicts,
            )

        # If no forced entry caused overflow, non-appealing Round 1 incumbents stay intact even if cap was lowered
        eff_cap1 = cap1 if (e1 - len(auto_sw12) <= cap1) else e1
        eff_cap2 = cap2 if (e2 - len(auto_sw21) <= cap2) else e2

        def _can_enter_m1(cur_e1: int, new_e1: int) -> bool:
            return new_e1 <= cap1 if new_e1 > cur_e1 else new_e1 <= eff_cap1

        def _can_enter_m2(cur_e2: int, new_e2: int) -> bool:
            return new_e2 <= cap2 if new_e2 > cur_e2 else new_e2 <= eff_cap2

        if appeal_priority_mode == "merit_priority":
            rem_sw12 = len(auto_sw12)
            rem_sw21 = len(auto_sw21)
            rem_fb = f_bak_total

            # 1. Assign forced backup-add appeals in Math rank order (prefer primary over backup)
            forced_b_all = sorted(forced_b12 + forced_b21, key=lambda x: _item_key(x))
            for it in forced_b_all:
                rem_fb -= 1
                pt = it["primary_target"]
                bt = it["backup_target"] or pt
                if pt == "M1" and _is_feasible(e1 + 1, e2, rem_fb, rem_sw12, rem_sw21, cap1, cap2):
                    e1 += 1
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M1"
                    final_math[it["student_idx"]] = "M1"
                elif pt == "M2" and _is_feasible(e1, e2 + 1, rem_fb, rem_sw12, rem_sw21, cap1, cap2):
                    e2 += 1
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M2"
                    final_math[it["student_idx"]] = "M2"
                else:
                    if bt == "M1":
                        e1 += 1
                    else:
                        e2 += 1
                    outcomes[it["m_idx"]] = "backup"
                    final_target[it["m_idx"]] = bt
                    final_math[it["student_idx"]] = bt

            # 2. Sequential lexicographic locking of auto non-drop appeals ordered strictly by Math priority rank
            auto_all = sorted(
                auto_sw12 + auto_sw21 + auto_add1 + auto_add2 + auto_b12 + auto_b21,
                key=lambda x: _item_key(x),
            )
            for it in auto_all:
                ma = it["math_appeal"]
                if ma == "switch_m1_m2":
                    rem_sw12 -= 1
                elif ma == "switch_m2_m1":
                    rem_sw21 -= 1

                pt = it["primary_target"]
                bt = it["backup_target"]
                rm = it["r1_math"]

                def _try_target(tgt: str) -> bool:
                    nonlocal e1, e2
                    ne1 = e1 + (1 if tgt == "M1" else 0) - (1 if rm == "M1" else 0)
                    ne2 = e2 + (1 if tgt == "M2" else 0) - (1 if rm == "M2" else 0)
                    # Enforce strict cap on module being entered (if cap == 0, never enter!)
                    if tgt == "M1" and cap1 <= 0:
                        return False
                    if tgt == "M2" and cap2 <= 0:
                        return False
                    c1_use = cap1 if tgt == "M1" else eff_cap1
                    c2_use = cap2 if tgt == "M2" else eff_cap2
                    if _is_feasible(ne1, ne2, 0, rem_sw12, rem_sw21, c1_use, c2_use):
                        e1, e2 = ne1, ne2
                        return True
                    return False

                if _try_target(pt):
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = pt
                    final_math[it["student_idx"]] = pt
                elif bt and _try_target(bt):
                    outcomes[it["m_idx"]] = "backup"
                    final_target[it["m_idx"]] = bt
                    final_math[it["student_idx"]] = bt
                else:
                    outcomes[it["m_idx"]] = "declined"
                    final_target[it["m_idx"]] = rm
        else:
            # max_appeals: exact global max over (primary_granted, backup_granted, -primary_rank_sum, -backup_rank_sum)
            def _opt_auto_adds(rem1: int, rem2: int) -> tuple[int, int, int, int, list[int], list[int], list[int], list[int]]:
                # Returns (prim_cnt, bak_cnt, prim_rsum, bak_rsum, p1_ids, p2_ids, b12_to_m2_ids, b21_to_m1_ids)
                n_a1, n_b12 = len(auto_add1), len(auto_b12)
                n_a2, n_b21 = len(auto_add2), len(auto_b21)
                r_a1 = [_prio_num(x["student_idx"], "M1") for x in auto_add1]
                r_b12_p = [_prio_num(x["student_idx"], "M1") for x in auto_b12]
                r_b12_b = [_prio_num(x["student_idx"], "M2") for x in auto_b12]
                r_a2 = [_prio_num(x["student_idx"], "M2") for x in auto_add2]
                r_b21_p = [_prio_num(x["student_idx"], "M2") for x in auto_b21]
                r_b21_b = [_prio_num(x["student_idx"], "M1") for x in auto_b21]

                pref_a1 = [0]
                for v in r_a1:
                    pref_a1.append(pref_a1[-1] + v)
                pref_b12_p = [0]
                for v in r_b12_p:
                    pref_b12_p.append(pref_b12_p[-1] + v)
                pref_a2 = [0]
                for v in r_a2:
                    pref_a2.append(pref_a2[-1] + v)
                pref_b21_p = [0]
                for v in r_b21_p:
                    pref_b21_p.append(pref_b21_p[-1] + v)

                p1 = min(max(0, rem1), n_a1 + n_b12)
                p2 = min(max(0, rem2), n_a2 + n_b21)
                spare1 = max(0, rem1 - p1)
                spare2 = max(0, rem2 - p2)
                ov1 = max(0, n_a1 + n_b12 - p1)
                ov2 = max(0, n_a2 + n_b21 - p2)

                # Pick M1-first side (possible backup spill into spare2)
                s12 = min(ov1, spare2, n_b12) if (spare2 > 0 and cap2 > 0) else 0
                best1: tuple[int, int, int] | None = None  # (prim_rsum, bak_rsum, k_b12)
                k12_lo = max(0, p1 - n_a1)
                k12_hi = min(p1, n_b12 - s12)
                for k_b in range(k12_lo, k12_hi + 1):
                    k_a = p1 - k_b
                    prs = pref_a1[k_a] + pref_b12_p[k_b]
                    brs = sum(sorted(r_b12_b[k_b:])[:s12]) if s12 > 0 else 0
                    cand = (prs, brs, k_b)
                    if best1 is None or cand < best1:
                        best1 = cand
                assert best1 is not None
                prs1, brs1, kb12 = best1
                ka1 = p1 - kb12
                p1_sel = [auto_add1[j]["m_idx"] for j in range(ka1)] + [auto_b12[j]["m_idx"] for j in range(kb12)]
                rem_b12_idx = sorted(range(kb12, n_b12), key=lambda j: (r_b12_b[j], j))[:s12]
                b12_sel = [auto_b12[j]["m_idx"] for j in rem_b12_idx]

                # Pick M2-first side (possible backup spill into spare1)
                s21 = min(ov2, spare1, n_b21) if (spare1 > 0 and cap1 > 0) else 0
                best2: tuple[int, int, int] | None = None
                k21_lo = max(0, p2 - n_a2)
                k21_hi = min(p2, n_b21 - s21)
                for k_b in range(k21_lo, k21_hi + 1):
                    k_a = p2 - k_b
                    prs = pref_a2[k_a] + pref_b21_p[k_b]
                    brs = sum(sorted(r_b21_b[k_b:])[:s21]) if s21 > 0 else 0
                    cand = (prs, brs, k_b)
                    if best2 is None or cand < best2:
                        best2 = cand
                assert best2 is not None
                prs2, brs2, kb21 = best2
                ka2 = p2 - kb21
                p2_sel = [auto_add2[j]["m_idx"] for j in range(ka2)] + [auto_b21[j]["m_idx"] for j in range(kb21)]
                rem_b21_idx = sorted(range(kb21, n_b21), key=lambda j: (r_b21_b[j], j))[:s21]
                b21_sel = [auto_b21[j]["m_idx"] for j in rem_b21_idx]

                return p1 + p2, s12 + s21, prs1 + prs2, brs1 + brs2, p1_sel, p2_sel, b12_sel, b21_sel

            best_score: tuple[int, int, int, int] | None = None
            best_plan: dict[str, Any] | None = None
            n_fb12, n_fb21 = len(forced_b12), len(forced_b21)
            n_sw12, n_sw21 = len(auto_sw12), len(auto_sw21)
            r_sw12 = [_prio_num(x["student_idx"], "M2") for x in auto_sw12]
            r_sw21 = [_prio_num(x["student_idx"], "M1") for x in auto_sw21]
            r_fb12_p = [_prio_num(x["student_idx"], "M1") for x in forced_b12]
            r_fb12_b = [_prio_num(x["student_idx"], "M2") for x in forced_b12]
            r_fb21_p = [_prio_num(x["student_idx"], "M2") for x in forced_b21]
            r_fb21_b = [_prio_num(x["student_idx"], "M1") for x in forced_b21]

            for x12 in range(n_fb12 + 1):
                for x21 in range(n_fb21 + 1):
                    fe1 = e1 + x12 + (n_fb21 - x21)
                    fe2 = e2 + x21 + (n_fb12 - x12)
                    if (x12 > 0 or (n_fb21 - x21) > 0) and cap1 <= 0:
                        continue
                    if (x21 > 0 or (n_fb12 - x12) > 0) and cap2 <= 0:
                        continue
                    fb_prim = x12 + x21
                    fb_bak = (n_fb12 - x12) + (n_fb21 - x21)
                    fb_prs = sum(r_fb12_p[:x12]) + sum(r_fb21_p[:x21])
                    fb_brs = sum(r_fb12_b[x12:]) + sum(r_fb21_b[x21:])

                    for net_t in range(-n_sw21, n_sw12 + 1):
                        k_sw12 = min(n_sw12, n_sw21 + net_t)
                        k_sw21 = k_sw12 - net_t
                        if k_sw12 > 0 and cap2 <= 0:
                            continue
                        if k_sw21 > 0 and cap1 <= 0:
                            continue
                        se1 = fe1 - k_sw12 + k_sw21
                        se2 = fe2 + k_sw12 - k_sw21
                        # Ensure switches/forced entries never exceed strict cap on entered module
                        if (k_sw21 > 0 or has_any_forced_entry) and se1 > cap1:
                            continue
                        if (k_sw12 > 0 or has_any_forced_entry) and se2 > cap2:
                            continue
                        if se1 > eff_cap1 or se2 > eff_cap2:
                            continue
                        rem1 = max(0, cap1 - se1)
                        rem2 = max(0, cap2 - se2)
                        ap_p, ap_b, ap_prs, ap_brs, p1_sel, p2_sel, b12_sel, b21_sel = _opt_auto_adds(rem1, rem2)
                        tot_p = fb_prim + k_sw12 + k_sw21 + ap_p
                        tot_b = fb_bak + ap_b
                        tot_prs = fb_prs + sum(r_sw12[:k_sw12]) + sum(r_sw21[:k_sw21]) + ap_prs
                        tot_brs = fb_brs + ap_brs
                        score = (tot_p, tot_b, -tot_prs, -tot_brs)
                        if best_score is None or score > best_score:
                            best_score = score
                            best_plan = {
                                "x12": x12,
                                "x21": x21,
                                "k_sw12": k_sw12,
                                "k_sw21": k_sw21,
                                "p1_sel": set(p1_sel),
                                "p2_sel": set(p2_sel),
                                "b12_sel": set(b12_sel),
                                "b21_sel": set(b21_sel),
                            }

            if best_plan is None:
                best_plan = {"x12": 0, "x21": 0, "k_sw12": 0, "k_sw21": 0, "p1_sel": set(), "p2_sel": set(), "b12_sel": set(), "b21_sel": set()}

            for j, it in enumerate(forced_b12):
                if j < best_plan["x12"]:
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M1"
                    final_math[it["student_idx"]] = "M1"
                else:
                    outcomes[it["m_idx"]] = "backup"
                    final_target[it["m_idx"]] = "M2"
                    final_math[it["student_idx"]] = "M2"
            for j, it in enumerate(forced_b21):
                if j < best_plan["x21"]:
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M2"
                    final_math[it["student_idx"]] = "M2"
                else:
                    outcomes[it["m_idx"]] = "backup"
                    final_target[it["m_idx"]] = "M1"
                    final_math[it["student_idx"]] = "M1"
            for j, it in enumerate(auto_sw12):
                if j < best_plan["k_sw12"]:
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M2"
                    final_math[it["student_idx"]] = "M2"
                else:
                    outcomes[it["m_idx"]] = "declined"
                    final_target[it["m_idx"]] = "M1"
            for j, it in enumerate(auto_sw21):
                if j < best_plan["k_sw21"]:
                    outcomes[it["m_idx"]] = "primary"
                    final_target[it["m_idx"]] = "M1"
                    final_math[it["student_idx"]] = "M1"
                else:
                    outcomes[it["m_idx"]] = "declined"
                    final_target[it["m_idx"]] = "M2"
            for it in auto_add1 + auto_add2 + auto_b12 + auto_b21:
                mi = it["m_idx"]
                if mi in best_plan["p1_sel"]:
                    outcomes[mi] = "primary"
                    final_target[mi] = "M1"
                    final_math[it["student_idx"]] = "M1"
                elif mi in best_plan["p2_sel"]:
                    outcomes[mi] = "primary"
                    final_target[mi] = "M2"
                    final_math[it["student_idx"]] = "M2"
                elif mi in best_plan["b12_sel"]:
                    outcomes[mi] = "backup"
                    final_target[mi] = "M2"
                    final_math[it["student_idx"]] = "M2"
                elif mi in best_plan["b21_sel"]:
                    outcomes[mi] = "backup"
                    final_target[mi] = "M1"
                    final_math[it["student_idx"]] = "M1"
                else:
                    outcomes[mi] = "declined"
                    final_target[mi] = ""

    # Identify mutual M1 <-> M2 cyclic swap chains
    approved_drops_m1 = sum(1 for it in math_items if it["math_appeal"] == "drop" and it["r1_math"] == "M1" and outcomes.get(it["m_idx"]) == "primary")
    approved_drops_m2 = sum(1 for it in math_items if it["math_appeal"] == "drop" and it["r1_math"] == "M2" and outcomes.get(it["m_idx"]) == "primary")
    after_drop_m1 = r1_m1_enr - approved_drops_m1
    after_drop_m2 = r1_m2_enr - approved_drops_m2
    free_m1_before_sw = max(0, cap1 - after_drop_m1)
    free_m2_before_sw = max(0, cap2 - after_drop_m2)

    app_sw12 = [it for it in math_items if it["math_appeal"] == "switch_m1_m2" and outcomes.get(it["m_idx"]) == "primary"]
    app_sw21 = [it for it in math_items if it["math_appeal"] == "switch_m2_m1" and outcomes.get(it["m_idx"]) == "primary"]
    need_swap_pairs = 0
    if app_sw12 and app_sw21:
        max_pairs = min(len(app_sw12), len(app_sw21))
        if len(app_sw12) > free_m2_before_sw or len(app_sw21) > free_m1_before_sw:
            need_swap_pairs = max_pairs

    math_swap_chains: list[dict[str, Any]] = []
    mech_by_idx: dict[int, str] = {}
    chain_id_by_idx: dict[int, str] = {}
    chain_note_by_idx: dict[int, str] = {}
    for p_i in range(need_swap_pairs):
        a = app_sw12[p_i]
        b = app_sw21[p_i]
        cid = f"SC-{existing_swap_chain_count + len(math_swap_chains) + 1}"
        sa = students[a["student_idx"]]
        sb = students[b["student_idx"]]
        desc = (
            f"Math 2-way swap: {sa['class']} #{sa['num']} {sa['name']} (M1 to M2) "
            f"paired with {sb['class']} #{sb['num']} {sb['name']} (M2 to M1)"
        )
        math_swap_chains.append(
            {
                "chain_id": cid,
                "kind": "math_2way_swap",
                "length": 2,
                "description": desc,
                "appeal_ids": [a["appeal_id"], b["appeal_id"]],
            }
        )
        for it, partner in ((a, sb), (b, sa)):
            mech_by_idx[it["m_idx"]] = "swap_chain"
            chain_id_by_idx[it["m_idx"]] = cid
            chain_note_by_idx[it["m_idx"]] = (
                f"Granted via 2-way M1/M2 swap ({cid}) with {partner['class']} #{partner['num']} {partner['name']}."
            )

    # Final enrollments, hits, cut-offs, and rosters
    fin_m1_enr = sum(1 for m in final_math if m == "M1")
    fin_m2_enr = sum(1 for m in final_math if m == "M2")
    fin_m1_adm = [i for i in range(n_students) if final_math[i] == "M1" and rank_for_mod["M1"][i] is not None]
    fin_m2_adm = [i for i in range(n_students) if final_math[i] == "M2" and rank_for_mod["M2"][i] is not None]
    fin_m1_cut_r = max((rank_for_mod["M1"][i] or 0) for i in fin_m1_adm) if fin_m1_adm else None
    fin_m1_cut_w = raw_for_mod["M1"][max(fin_m1_adm, key=lambda i: rank_for_mod["M1"][i] or 0)] if fin_m1_adm else None
    fin_m2_cut_r = max((rank_for_mod["M2"][i] or 0) for i in fin_m2_adm) if fin_m2_adm else None
    fin_m2_cut_w = raw_for_mod["M2"][max(fin_m2_adm, key=lambda i: rank_for_mod["M2"][i] or 0)] if fin_m2_adm else None

    # Audit justified Math envy among auto math appellants
    math_envy_cnt = 0
    if has_math_order and math_items:
        for it in math_items:
            if it["override"] != "auto" or it["math_appeal"] == "drop":
                continue
            out = outcomes.get(it["m_idx"], "declined")
            if out == "primary":
                continue
            wanted_mods = [it["primary_target"]]
            if out == "declined" and it["backup_target"]:
                wanted_mods.append(it["backup_target"])
            si = it["student_idx"]
            for wm in wanted_mods:
                if wm not in ("M1", "M2") or caps[wm] <= 0:
                    continue
                ri = rank_for_mod[wm][si]
                if ri is None:
                    continue
                for jt in math_items:
                    if jt["m_idx"] == it["m_idx"] or jt["override"] != "auto":
                        continue
                    if final_target.get(jt["m_idx"]) != wm or jt["r1_math"] == wm:
                        continue
                    # Don't flag a Core->M2 student envying an M1->M2 swap partner whose freed M1 seat sustained a cycle
                    if it["r1_math"] == "" and jt["r1_math"] != "" and mech_by_idx.get(jt["m_idx"]) == "swap_chain":
                        continue
                    rj = rank_for_mod[wm][jt["student_idx"]]
                    if rj is not None and rj > ri:
                        math_envy_cnt += 1
                        break

    # Build math audit items
    math_audit: list[dict[str, Any]] = []
    m_granted_primary = m_granted_backup = m_granted_forced = 0
    m_declined = m_declined_force_rej = m_direct = m_swaps = 0

    for it in math_items:
        mi = it["m_idx"]
        si = it["student_idx"]
        st = students[si]
        out = outcomes.get(mi, "declined")
        rm = it["r1_math"]
        ft = final_target.get(mi, rm)
        pt = it["primary_target"]
        bt = it["backup_target"]
        drop_disp = rm if rm else "Core Mathematics"
        add_disp = pt if pt else "Core Mathematics"
        bak_disp = bt if bt else ""
        ref_mod = pt if pt in ("M1", "M2") else (rm if rm in ("M1", "M2") else "M1")
        mr = rank_for_mod[ref_mod][si] if has_math_order else None
        mw = raw_for_mod[ref_mod][si] if has_math_order else None
        cut_r = r1_m1_cut_r if pt == "M1" else (r1_m2_cut_r if pt == "M2" else None)
        cut_w = r1_m1_cut_w if pt == "M1" else (r1_m2_cut_w if pt == "M2" else None)
        met_cut: bool | None = None
        if has_math_order and pt in ("M1", "M2") and mr is not None:
            r1_enr_t = r1_m1_enr if pt == "M1" else r1_m2_enr
            if caps[pt] > 0 and r1_enr_t < caps[pt]:
                met_cut = True
            elif cut_r is not None:
                met_cut = bool(mr <= int(cut_r))

        if out == "declined":
            m_declined += 1
            status = "declined"
            status_label = "Declined"
            mech = "declined"
            cid = None
            granted_disp = None
            if it["override"] == "force_reject":
                m_declined_force_rej += 1
                expl = "Force Rejected by teacher override."
            elif pt in ("M1", "M2") and caps[pt] <= 0:
                expl = f"{pt} is closed (capacity 0)."
            elif pt in ("M1", "M2"):
                enr_now = fin_m1_enr if pt == "M1" else fin_m2_enr
                if it["math_appeal"] in ("switch_m1_m2", "switch_m2_m1"):
                    other = "M2" if pt == "M1" else "M1"
                    expl = f"{pt} is full ({enr_now}/{caps[pt]}) with no higher-priority vacancy or mutual {pt}/{other} swap available."
                else:
                    expl = (
                        f"{pt} is full ({enr_now}/{caps[pt]}); remaining seats filled by higher Math priority."
                        if has_math_order
                        else f"{pt} is full ({enr_now}/{caps[pt]})."
                    )
            else:
                expl = "Math module appeal could not be accommodated."
        else:
            mech = mech_by_idx.get(mi, "direct_fill")
            cid = chain_id_by_idx.get(mi)
            if mech == "swap_chain":
                m_swaps += 1
            else:
                m_direct += 1
            if it["override"] == "force_approve":
                m_granted_forced += 1
                if out == "backup":
                    m_granted_backup += 1
                else:
                    m_granted_primary += 1
                status = "forced"
                status_label = "Forced"
                granted_disp = ft if ft else "Core Mathematics"
                expl = f"Force Approved ({it['display']}). {chain_note_by_idx.get(mi, '')}".strip()
            elif out == "backup":
                m_granted_backup += 1
                status = "backup_granted"
                status_label = "Backup Granted"
                granted_disp = ft
                expl = f"Backup module ({ft}) granted; primary ({pt}) is full ({fin_m1_enr if pt == 'M1' else fin_m2_enr}/{caps[pt]})."
            else:
                m_granted_primary += 1
                if mech == "swap_chain":
                    status = "swapped"
                    status_label = "Swapped"
                    expl = chain_note_by_idx[mi]
                else:
                    status = "granted"
                    status_label = "Granted"
                    if it["math_appeal"] == "drop":
                        expl = f"Dropped {rm} to Core Mathematics (freed 1 {rm} seat)."
                    elif it["math_appeal"] in ("switch_m1_m2", "switch_m2_m1"):
                        expl = f"Switched from {rm} to {ft} using available {ft} capacity."
                    else:
                        expl = f"Added {ft} using available capacity."
                granted_disp = ft if ft else "Core Mathematics"

        math_audit.append(
            {
                "appeal_id": it["appeal_id"],
                "pair_index": 3 if it["is_combined"] else 1,
                "appeal_kind": "math",
                "math_appeal": it["math_appeal"],
                "math_appeal_display": it["display"],
                "math_from": rm,
                "math_to": ft,
                "student_id": st["id_str"],
                "class": st["class"],
                "num": st["num"],
                "name": st["name"],
                "chi_name": st["chi_name"],
                "round1_subjects": [rm] if rm else [],
                "round1_slots_str": rm if rm else "Core Mathematics",
                "drop_subject": rm or "Core Math",
                "drop_display": drop_disp,
                "add_subject": pt or "Core Math",
                "add_display": add_disp,
                "backup_add": bt,
                "backup_display": bak_disp,
                "override": it["override"],
                "note": it["note"],
                "add_merit_rank": mr,
                "add_merit_raw": mw,
                "add_merit_display": _format_order_val(mr, mw, merit_value_type),
                "add_r1_cutoff_rank": cut_r,
                "add_r1_cutoff_raw": cut_w,
                "add_r1_cutoff_display": _format_order_val(cut_r, cut_w, merit_value_type),
                "met_r1_cutoff": met_cut,
                "drop_pref_rank": None,
                "add_pref_rank": None,
                "status": status,
                "status_label": status_label,
                "granted": out != "declined",
                "granted_subject": granted_disp,
                "mechanism": mech,
                "chain_id": cid,
                "final_subjects": [ft] if ft else [],
                "final_slots_str": ft if ft else "Core Mathematics",
                "explanation": expl,
            }
        )

    # Final student hits & updated rosters
    fin_hits: list[str] = []
    for i in range(n_students):
        fm = final_math[i]
        ch = math_choices[i]
        prefs = parse_math_module_prefs(ch)
        if not prefs:
            fin_hits.append("added" if fm else "")
        elif fm and fm == prefs[0]:
            fin_hits.append("1st")
        elif fm and len(prefs) > 1 and fm == prefs[1]:
            fin_hits.append("2nd")
        elif not fm and r1_math[i]:
            fin_hits.append("dropped")
        else:
            fin_hits.append("unsuccessful")

    math_rosters: dict[str, list[dict[str, Any]]] = {"M1": [], "M2": []}
    for mod in ("M1", "M2"):
        members = sorted(
            [i for i in range(n_students) if final_math[i] == mod],
            key=lambda idx: (str(students[idx]["class"]), int(students[idx]["num"]), str(students[idx]["id_str"])),
        )
        for idx in members:
            st = students[idx]
            changed_m = final_math[idx] != r1_math[idx]
            math_rosters[mod].append(
                {
                    "block": "Ext Math",
                    "subject": mod,
                    "base_subject": mod,
                    "class_size": len(members),
                    "cap": caps[mod],
                    "class": st["class"],
                    "num": st["num"],
                    "id": st["id"],
                    "id_str": st["id_str"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "is_f4_repeater": bool(st.get("is_f4_repeater")),
                    "math_module_choice": math_choices[idx],
                    "round1_math_module": r1_math[idx],
                    "math_choice_hit": fin_hits[idx],
                    "preference_rank": 1 if fin_hits[idx] == "1st" else (2 if fin_hits[idx] == "2nd" else None),
                    "preference_rank_ordinal": fin_hits[idx],
                    "math_order_rank": rank_for_mod[mod][idx] if has_math_order else None,
                    "math_raw_score": raw_for_mod[mod][idx] if has_math_order else None,
                    "merit_rank": rank_for_mod[mod][idx] if has_math_order else None,
                    "merit_raw": raw_for_mod[mod][idx] if has_math_order else None,
                    "change_status": "Math Module Changed" if changed_m else "Unchanged",
                }
            )

    any_math_data = bool(
        math_items
        or r1_m1_enr > 0
        or r1_m2_enr > 0
        or fin_m1_enr > 0
        or fin_m2_enr > 0
        or any(bool(c) for c in math_choices)
    )
    math_granted_total = m_granted_primary + m_granted_backup
    math_summary = {
        "m1_cap": cap1,
        "m2_cap": cap2,
        "r1_m1_enrolled": r1_m1_enr,
        "r1_m2_enrolled": r1_m2_enr,
        "m1_enrolled": fin_m1_enr,
        "m2_enrolled": fin_m2_enr,
        "m1_delta": fin_m1_enr - r1_m1_enr,
        "m2_delta": fin_m2_enr - r1_m2_enr,
        "m1_vacancies": max(0, cap1 - fin_m1_enr),
        "m2_vacancies": max(0, cap2 - fin_m2_enr),
        "m1_utilization_pct": round(100.0 * fin_m1_enr / cap1, 1) if cap1 > 0 else 0.0,
        "m2_utilization_pct": round(100.0 * fin_m2_enr / cap2, 1) if cap2 > 0 else 0.0,
        "r1_m1_cutoff_rank": r1_m1_cut_r,
        "r1_m1_cutoff_raw": r1_m1_cut_w,
        "r1_m2_cutoff_rank": r1_m2_cut_r,
        "r1_m2_cutoff_raw": r1_m2_cut_w,
        "m1_cutoff_rank": fin_m1_cut_r,
        "m1_cutoff_raw": fin_m1_cut_w,
        "m2_cutoff_rank": fin_m2_cut_r,
        "m2_cutoff_raw": fin_m2_cut_w,
        "m1_full": cap1 > 0 and fin_m1_enr >= cap1,
        "m2_full": cap2 > 0 and fin_m2_enr >= cap2,
        "appeals_total": len(math_items),
        "appeals_granted": math_granted_total,
        "appeals_granted_primary": m_granted_primary,
        "appeals_granted_backup": m_granted_backup,
        "appeals_granted_forced": m_granted_forced,
        "appeals_declined": m_declined,
        "appeals_declined_forced_reject": m_declined_force_rej,
        "direct_fills": m_direct,
        "swap_chains": m_swaps,
        "math_appellant_envy_count": math_envy_cnt,
        "has_math_order": has_math_order,
        "math_value_type": merit_value_type if has_math_order else None,
        "priority_source": "Math result" if has_math_order else "Preferences only",
        "has_math_data": any_math_data,
    }

    math_audit_by_stu: dict[int, dict[str, Any]] = {}
    for it, aud in zip(math_items, math_audit):
        math_audit_by_stu[it["student_idx"]] = aud

    return {
        "m1_cap": cap1,
        "m2_cap": cap2,
        "r1_math": r1_math,
        "final_math": final_math,
        "math_choices": math_choices,
        "math_hits": fin_hits,
        "disp_rank": disp_rank,
        "disp_raw": disp_raw,
        "math_audit": math_audit,
        "math_audit_by_stu": math_audit_by_stu,
        "math_swap_chains": math_swap_chains,
        "math_rosters": math_rosters,
        "math_summary": math_summary,
        "counts": {
            "total": len(math_items),
            "granted_primary": m_granted_primary,
            "granted_backup": m_granted_backup,
            "granted_forced": m_granted_forced,
            "declined": m_declined,
            "declined_force_rej": m_declined_force_rej,
            "direct_fills": m_direct,
            "swap_chains": m_swaps,
            "envy": math_envy_cnt,
        },
        "appealing_student_indices": {it["student_idx"] for it in math_items},
    }


def solve_appeals(
    baseline: dict[str, Any],
    appeals: list[dict[str, Any]],
    block_swap_mode: str = "allow_block_swaps",
    appeal_priority_mode: str = "max_appeals",
    class_caps_override: dict[str, int] | None = None,
    m1_cap: int | None = None,
    m2_cap: int | None = None,
) -> dict[str, Any]:
    """Run exact Stage 2 Post-Result Subject Appeal optimization.

    Args:
        baseline: Canonical Stage 2 Round 1 baseline dict (from baseline_from_stage1_scenario
                  or parse_round1_result).
        appeals: List of appeal request dicts (validated against baseline).
        block_swap_mode: 'allow_block_swaps' (default) | 'strict_lock'.
        appeal_priority_mode: 'max_appeals' (default) | 'merit_priority'.
        class_caps_override: Optional mapping of '<block>::<subject>' or '<subject>' to edited cap.
    """
    t0 = time.time()

    if block_swap_mode in ("allow", "allow_block_swaps"):
        block_swap_mode = "allow_block_swaps"
    elif block_swap_mode in ("strict", "strict_lock"):
        block_swap_mode = "strict_lock"
    else:
        raise ValueError(f"Unsupported block_swap_mode: {block_swap_mode}")

    if appeal_priority_mode not in ("max_appeals", "merit_priority"):
        raise ValueError(f"Unsupported appeal_priority_mode: {appeal_priority_mode}")

    block_names: list[str] = list(baseline["block_names"])
    n_blocks = len(block_names)
    subjects: list[str] = list(baseline["subjects"])
    n_subj = len(subjects)
    subj_to_idx = {s: idx for idx, s in enumerate(subjects)}
    blk_to_idx = {bn: idx for idx, bn in enumerate(block_names)}
    students: list[dict[str, Any]] = list(baseline["students"])
    n_students = len(students)

    if n_students == 0:
        raise ValueError("Round 1 baseline contains no students.")

    # Build offered classes (block, subject) with optional cap overrides
    caps_ov = class_caps_override or {}
    cls_meta: list[dict[str, Any]] = []
    cls_caps: list[int] = []
    blk_subj_to_cls: dict[tuple[int, int], int] = {}
    subj_to_blocks: list[list[int]] = [[] for _ in range(n_subj)]
    r1_cls_enrolled: list[int] = []

    for bc in baseline["block_classes"]:
        b_i = blk_to_idx[bc["block"]]
        s_i = subj_to_idx[bc["subject"]]
        sections = max(1, int(bc.get("sections") or 1))
        base_cap = int(bc["cap"])
        key_bs = f"{bc['block']}::{bc['subject']}"
        if key_bs in caps_ov:
            cap_val = max(1, int(caps_ov[key_bs]))
        elif bc["subject"] in caps_ov:
            cap_val = max(1, int(caps_ov[bc["subject"]]) * sections)
        else:
            cap_val = max(1, base_cap)
        c_idx = len(cls_meta)
        cls_meta.append(
            {
                "cls_idx": c_idx,
                "block": bc["block"],
                "block_idx": b_i,
                "subject": bc["subject"],
                "subj_idx": s_i,
                "sections": sections,
                "per_section_cap": max(1, math.ceil(cap_val / sections)),
                "cap": cap_val,
                "section_labels": list(bc.get("section_labels") or [bc["subject"]]),
                "r1_cutoff_rank": bc.get("cutoff_rank"),
                "r1_cutoff_raw": bc.get("cutoff_raw"),
            }
        )
        cls_caps.append(cap_val)
        r1_cls_enrolled.append(0)
        blk_subj_to_cls[(b_i, s_i)] = c_idx
        if b_i not in subj_to_blocks[s_i]:
            subj_to_blocks[s_i].append(b_i)

    n_classes = len(cls_meta)
    for b_list in subj_to_blocks:
        b_list.sort()

    # Reconstruct Round 1 student tuples & enrollments
    stu_idx_by_id: dict[str, int] = {st["id_str"]: i for i, st in enumerate(students)}
    r1_blk_tups: list[tuple[int | None, ...]] = []
    r1_cls_tups: list[tuple[int, ...]] = []
    r1_subj_sets: list[frozenset[int]] = []

    for i, st in enumerate(students):
        slots: list[int | None] = [None] * n_blocks
        c_list: list[int] = []
        for a in st["round1_assignments"]:
            b_i = blk_to_idx[a["block"]]
            if not a.get("is_external"):
                s_i = subj_to_idx[a["subject"]]
                slots[b_i] = s_i
                c_idx = blk_subj_to_cls[(b_i, s_i)]
                c_list.append(c_idx)
                r1_cls_enrolled[c_idx] += 1
        r1_blk_tups.append(tuple(slots))
        r1_cls_tups.append(tuple(c_list))
        r1_subj_sets.append(frozenset(s for s in slots if s is not None))

    # Order / Merit lookup
    order_obj = baseline.get("order")
    order_ranks: dict[str, dict[str, int]] = (
        order_obj.get("order_ranks") if (order_obj and order_obj.get("active")) else {}
    )
    order_raw: dict[str, dict[str, Any]] = (
        order_obj.get("order_raw") if (order_obj and order_obj.get("active")) else {}
    )
    merit_active = bool(order_obj and order_obj.get("active"))
    merit_value_type = order_obj.get("value_type") if merit_active else baseline.get("merit_value_type")
    has_pref_ranks = bool(baseline.get("has_preference_ranks"))
    subject_cutoffs = baseline.get("subject_cutoffs") or {}

    def get_merit_rank(stu_i: int, s_i: int | None) -> int | None:
        if not merit_active or s_i is None:
            return None
        v = order_ranks.get(students[stu_i]["id_str"], {}).get(subjects[s_i])
        return int(v) if v is not None else (n_students + 1)

    def get_merit_raw(stu_i: int, s_i: int | None) -> Any:
        if not merit_active or s_i is None:
            return None
        return order_raw.get(students[stu_i]["id_str"], {}).get(subjects[s_i])

    def get_pref_rank(stu_i: int, s_i: int | None) -> int | None:
        if s_i is None:
            return None
        ranks = students[stu_i].get("ranks")
        if ranks is not None and len(ranks) == n_subj:
            return int(ranks[s_i])
        # Fallback to assigned rank if student held s_i in Round 1
        s_name = subjects[s_i]
        for a in students[stu_i]["round1_assignments"]:
            if not a.get("is_external") and a["subject"] == s_name and a.get("rank") is not None:
                return int(a["rank"])
        return None

    # Validate & expand appeals into atomic request pairs
    validated = validate_appeals(appeals, baseline)
    if validated["validation"]["error_count"] > 0:
        first_err = validated["validation"]["errors"][0]
        raise ValueError(
            f"Invalid appeal request ({first_err['student']}): {first_err['message']}"
        )
    clean_appeals = validated["appeals"]

    requests: list[dict[str, Any]] = []
    reqs_by_student: dict[int, list[int]] = {}

    for ap in clean_appeals:
        stu_i = stu_idx_by_id[ap["student_id"]]
        st = students[stu_i]
        r1_assigned_ranks = [
            int(a["rank"]) for a in st["round1_assignments"] if not a.get("is_external") and a.get("rank") is not None
        ]
        r1_max_rank = max(r1_assigned_ranks) if r1_assigned_ranks else n_blocks

        pairs: list[tuple[int, str, str, str | None]] = []
        if ap.get("drop_subject") and ap.get("add_subject"):
            pairs.append((1, ap["drop_subject"], ap["add_subject"], ap.get("backup_add")))
            if ap.get("drop_subject_2") and ap.get("add_subject_2"):
                pairs.append((2, ap["drop_subject_2"], ap["add_subject_2"], None))

        for pair_idx, d_tok, a_tok, b_tok in pairs:
            d_idx = None if d_tok == DROP_NONE else subj_to_idx[d_tok]
            a_idx = None if a_tok == ADD_EXTERNAL_3RD else subj_to_idx[a_tok]
            has_bak = b_tok is not None
            b_idx = None if (not has_bak or b_tok == ADD_EXTERNAL_3RD) else subj_to_idx[b_tok]

            d_pref = get_pref_rank(stu_i, d_idx)
            a_pref = get_pref_rank(stu_i, a_idx)
            b_pref = get_pref_rank(stu_i, b_idx) if has_bak else None
            pref_imp = (d_pref - a_pref) if (d_pref is not None and a_pref is not None) else 0
            bak_pref_imp = (d_pref - b_pref) if (d_pref is not None and b_pref is not None) else 0

            req_idx = len(requests)
            requests.append(
                {
                    "req_idx": req_idx,
                    "appeal_id": ap["appeal_id"],
                    "pair_index": pair_idx,
                    "student_idx": stu_i,
                    "student_id": st["id_str"],
                    "drop_token": d_tok,
                    "add_token": a_tok,
                    "backup_token": b_tok,
                    "drop_subj": d_idx,
                    "add_subj": a_idx,
                    "has_backup": has_bak,
                    "backup_subj": b_idx,
                    "override": ap.get("override") or "auto",
                    "note": ap.get("note") or "",
                    "add_merit_rank": get_merit_rank(stu_i, a_idx),
                    "add_merit_raw": get_merit_raw(stu_i, a_idx),
                    "backup_merit_rank": get_merit_rank(stu_i, b_idx) if has_bak else None,
                    "drop_pref_rank": d_pref,
                    "add_pref_rank": a_pref,
                    "backup_pref_rank": b_pref,
                    "pref_improvement": pref_imp,
                    "backup_pref_improvement": bak_pref_imp,
                    "r1_max_rank": r1_max_rank,
                }
            )
            reqs_by_student.setdefault(stu_i, []).append(req_idx)

    # Helper to build candidate option objects for all students under a chosen block_swap_mode
    def build_all_student_options(mode: str) -> list[list[dict[str, Any]]]:
        all_opts: list[list[dict[str, Any]]] = []
        for i in range(n_students):
            r1_blk = r1_blk_tups[i]
            r1_set = r1_subj_sets[i]
            stu_req_ids = reqs_by_student.get(i, [])
            active_req_ids = [r_i for r_i in stu_req_ids if requests[r_i]["override"] != "force_reject"]

            # Build all valid outcome combinations across student's requests
            opts_i: list[dict[str, Any]] = []
            if not active_req_ids:
                placements = (
                    [(r1_cls_tups[i], r1_blk)]
                    if mode == "strict_lock"
                    else _enumerate_block_placements(r1_set, n_blocks, subj_to_blocks, blk_subj_to_cls, r1_blk)
                )
                declined_map = {r_i: "declined" for r_i in stu_req_ids}
                for c_tup, blk_tup in placements:
                    changed_blks = sum(1 for b in range(n_blocks) if blk_tup[b] != r1_blk[b])
                    opts_i.append(
                        {
                            "opt_idx": len(opts_i),
                            "outcomes": dict(declined_map),
                            "any_granted": False,
                            "target_subjs": r1_set,
                            "cls_tup": c_tup,
                            "blk_tup": blk_tup,
                            "bystander_shifts": changed_blks,
                            "appellant_extra_shifts": 0,
                            "blocks_changed": changed_blks,
                        }
                    )
                all_opts.append(opts_i)
                continue

            # Appealing student with >= 1 non-force_reject request
            choices_per_req: list[list[str]] = []
            for r_i in active_req_ids:
                req = requests[r_i]
                ch = ["declined", "primary"]
                if req["has_backup"]:
                    ch.append("backup")
                choices_per_req.append(ch)

            r1_blk_of_subj = {s: b for b, s in enumerate(r1_blk) if s is not None}

            for combo in itertools.product(*choices_per_req):
                outcomes_map = {r_i: "declined" for r_i in stu_req_ids}
                cur_subjs = set(r1_set)
                cur_free = n_blocks - len(cur_subjs)
                valid_combo = True
                any_granted = False

                for r_i, outcome in zip(active_req_ids, combo):
                    outcomes_map[r_i] = outcome
                    if outcome == "declined":
                        continue
                    any_granted = True
                    req = requests[r_i]
                    d_s = req["drop_subj"]
                    a_s = req["add_subj"] if outcome == "primary" else req["backup_subj"]
                    if d_s is None:
                        if cur_free <= 0:
                            valid_combo = False
                            break
                        cur_free -= 1
                    else:
                        if d_s not in cur_subjs:
                            valid_combo = False
                            break
                        cur_subjs.remove(d_s)
                    if a_s is None:
                        cur_free += 1
                    else:
                        if a_s in cur_subjs:
                            valid_combo = False
                            break
                        cur_subjs.add(a_s)

                if not valid_combo or not (1 <= len(cur_subjs) <= n_blocks) or (len(cur_subjs) + cur_free != n_blocks):
                    continue

                target_fset = frozenset(cur_subjs)
                if not any_granted and mode == "strict_lock":
                    placements = [(r1_cls_tups[i], r1_blk)]
                else:
                    placements = _enumerate_block_placements(
                        target_fset, n_blocks, subj_to_blocks, blk_subj_to_cls, r1_blk
                    )

                for c_tup, blk_tup in placements:
                    blocks_changed = sum(1 for b in range(n_blocks) if blk_tup[b] != r1_blk[b])
                    if not any_granted:
                        bystander_shifts = blocks_changed
                        app_extra_shifts = 0
                    else:
                        bystander_shifts = 0
                        kept_subjs = target_fset & r1_set
                        app_extra_shifts = sum(
                            1
                            for b, s in enumerate(blk_tup)
                            if s is not None and s in kept_subjs and r1_blk_of_subj.get(s) != b
                        )
                    opts_i.append(
                        {
                            "opt_idx": len(opts_i),
                            "outcomes": outcomes_map,
                            "any_granted": any_granted,
                            "target_subjs": target_fset,
                            "cls_tup": c_tup,
                            "blk_tup": blk_tup,
                            "bystander_shifts": bystander_shifts,
                            "appellant_extra_shifts": app_extra_shifts,
                            "blocks_changed": blocks_changed,
                        }
                    )

            all_opts.append(opts_i)
        return all_opts

    all_student_opts = build_all_student_options(block_swap_mode)

    # Helper to build filtered option lists respecting req_constraints: req_idx -> allowed outcomes set
    def filter_options(
        opts_source: list[list[dict[str, Any]]],
        req_constraints: dict[int, set[str]],
        cost_fn,
        lock_target_subjs: dict[int, frozenset[int]] | None = None,
    ) -> list[list[tuple[int, int, int, tuple[int, ...]]]]:
        out: list[list[tuple[int, int, int, tuple[int, ...]]]] = []
        for i in range(n_students):
            stu_req_ids = reqs_by_student.get(i, [])
            lock_t = lock_target_subjs.get(i) if lock_target_subjs is not None else None
            filtered_i: list[tuple[int, int, int, tuple[int, ...]]] = []
            for opt in opts_source[i]:
                if lock_t is not None and opt["target_subjs"] != lock_t:
                    continue
                ok = True
                for r_i in stu_req_ids:
                    allowed_set = req_constraints.get(r_i)
                    if allowed_set is not None and opt["outcomes"][r_i] not in allowed_set:
                        ok = False
                        break
                if not ok:
                    continue
                c1, c2 = cost_fn(i, opt)
                filtered_i.append((opt["opt_idx"], c1, c2, opt["cls_tup"]))
            out.append(filtered_i)
        return out

    # Base constraint map enforcing Force Approve and Force Reject overrides
    base_constraints: dict[int, set[str]] = {}
    forced_approve_reqs: list[int] = []
    for req in requests:
        r_i = req["req_idx"]
        ov = req["override"]
        if ov == "force_approve":
            base_constraints[r_i] = {"primary"}
            forced_approve_reqs.append(r_i)
        elif ov == "force_reject":
            base_constraints[r_i] = {"declined"}
        else:
            base_constraints[r_i] = {"primary", "backup", "declined"} if req["has_backup"] else {"primary", "declined"}

    def zero_cost(_i: int, _opt: dict[str, Any]) -> tuple[int, int]:
        return 0, 0

    def shift_cost(_i: int, opt: dict[str, Any]) -> tuple[int, int]:
        return 10 * opt["bystander_shifts"] + opt["appellant_extra_shifts"], 0

    # Check baseline capacity feasibility (in case user lowered class caps below Round 1 enrollment)
    r1_only_constraints = {req["req_idx"]: {"declined"} for req in requests}
    _, r1_cap_check, overloaded_r1 = _solve_reduced_milp(
        n_students,
        cls_caps,
        filter_options(all_student_opts, r1_only_constraints, zero_cost),
        use_secondary=False,
    )
    if r1_cap_check is None and not forced_approve_reqs:
        # Even without forced approvals, check if any appeal combination can fix tight edited caps
        _, any_check, overloaded_any = _solve_reduced_milp(
            n_students,
            cls_caps,
            filter_options(all_student_opts, base_constraints, zero_cost),
            use_secondary=False,
        )
        if any_check is None:
            bad_cls = overloaded_any or overloaded_r1
            if bad_cls:
                desc = ", ".join(
                    f"{cls_meta[c]['block']} {cls_meta[c]['subject']} (enrolled {r1_cls_enrolled[c]}, cap {cls_caps[c]})"
                    for c in bad_cls
                )
                msg = f"Edited class capacity is below locked Round 1 enrollment: {desc}. Raise class capacity or allow block swaps."
            else:
                msg = "No feasible timetable satisfies the edited class capacities under the selected block lock mode."
            raise AppealConflictError(msg, [{"type": "capacity", "message": msg}])

    # Check Force Approve feasibility & compute exact IIS conflict diagnostics if infeasible
    def _diagnose_forced_conflicts() -> AppealConflictError:
        conflicts: list[dict[str, Any]] = []
        indiv_infeasible: list[int] = []

        # Allow non-forced auto appeals to help as swap partners when checking forced feasibility
        auto_open = {
            req["req_idx"]: ({"declined"} if req["override"] == "force_reject" else ({"primary", "backup", "declined"} if req["has_backup"] else {"primary", "declined"}))
            for req in requests
        }
        alt_opts_allow = (
            build_all_student_options("allow_block_swaps") if block_swap_mode == "strict_lock" else None
        )

        for r_i in forced_approve_reqs:
            req = requests[r_i]
            st = students[req["student_idx"]]
            stu_tag = f"{st['class']} #{st['num']} {st['name']} ({st['id_str']})"
            d_disp = format_appeal_subject_display(req["drop_token"])
            a_disp = format_appeal_subject_display(req["add_token"])

            test_c = dict(auto_open)
            test_c[r_i] = {"primary"}
            filtered_single = filter_options(all_student_opts, test_c, zero_cost)
            if not filtered_single[req["student_idx"]]:
                indiv_infeasible.append(r_i)
                add_blks = (
                    ", ".join(block_names[b] for b in subj_to_blocks[req["add_subj"]])
                    if req["add_subj"] is not None
                    else "any"
                )
                conflicts.append(
                    {
                        "type": "block_clash",
                        "student_id": st["id_str"],
                        "student": stu_tag,
                        "request": f"{d_disp} -> {a_disp}",
                        "message": (
                            f"Force Approve impossible for {stu_tag} ({d_disp} -> {a_disp}): "
                            f"time block clash — {a_disp} only runs in {add_blks}, which cannot fit alongside kept Round 1 subjects."
                        ),
                    }
                )
                continue

            _, sol_single, over_c = _solve_reduced_milp(n_students, cls_caps, filtered_single, use_secondary=False)
            if sol_single is None:
                indiv_infeasible.append(r_i)
                extra_hint = ""
                if alt_opts_allow is not None:
                    _, sol_allow, _ = _solve_reduced_milp(
                        n_students,
                        cls_caps,
                        filter_options(alt_opts_allow, test_c, zero_cost),
                        use_secondary=False,
                    )
                    if sol_allow is not None:
                        extra_hint = " Switching to Allow Silent Block Swaps unlocks this forced request."
                cap_detail = ""
                if req["add_subj"] is not None:
                    a_s = req["add_subj"]
                    enr_a = sum(r1_cls_enrolled[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == a_s)
                    cap_a = sum(cls_caps[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == a_s)
                    cap_detail = f" (target {a_disp}: {enr_a}/{cap_a} seats used)"
                elif over_c:
                    cap_detail = " (" + ", ".join(
                        f"{cls_meta[c]['block']} {cls_meta[c]['subject']} {r1_cls_enrolled[c]}/{cls_caps[c]}"
                        for c in over_c
                    ) + ")"
                conflicts.append(
                    {
                        "type": "forced_infeasible",
                        "student_id": st["id_str"],
                        "student": stu_tag,
                        "request": f"{d_disp} -> {a_disp}",
                        "message": (
                            f"Force Approve impossible for {stu_tag} ({d_disp} -> {a_disp}): "
                            f"insufficient capacity or swap partner{cap_detail}.{extra_hint}"
                        ),
                    }
                )

        if not indiv_infeasible and len(forced_approve_reqs) >= 2:
            # Deletion-filter IIS to find the minimal mutually conflicting subset of Force Approve requests
            iis = list(forced_approve_reqs)
            for cand in list(iis):
                trial = [r for r in iis if r != cand]
                test_c = dict(auto_open)
                for r in trial:
                    test_c[r] = {"primary"}
                _, sol_tr, _ = _solve_reduced_milp(
                    n_students, cls_caps, filter_options(all_student_opts, test_c, zero_cost), use_secondary=False
                )
                if sol_tr is None:
                    iis = trial

            contested_subjs: list[str] = []
            student_descs: list[str] = []
            for r_i in iis:
                req = requests[r_i]
                st = students[req["student_idx"]]
                d_disp = format_appeal_subject_display(req["drop_token"])
                a_disp = format_appeal_subject_display(req["add_token"])
                student_descs.append(f"{st['class']} #{st['num']} {st['name']} ({st['id_str']}: {d_disp} -> {a_disp})")
                if req["add_subj"] is not None:
                    s_nm = subjects[req["add_subj"]]
                    if s_nm not in contested_subjs:
                        contested_subjs.append(s_nm)

            subj_cap_notes = []
            for s_nm in contested_subjs:
                s_i = subj_to_idx[s_nm]
                enr_s = sum(r1_cls_enrolled[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == s_i)
                cap_s = sum(cls_caps[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == s_i)
                subj_cap_notes.append(f"{s_nm} ({enr_s}/{cap_s}, {max(0, cap_s - enr_s)} open)")

            extra_hint = ""
            if alt_opts_allow is not None:
                test_iis = dict(auto_open)
                for r in iis:
                    test_iis[r] = {"primary"}
                _, sol_allow, _ = _solve_reduced_milp(
                    n_students, cls_caps, filter_options(alt_opts_allow, test_iis, zero_cost), use_secondary=False
                )
                if sol_allow is not None:
                    extra_hint = " Switching to Allow Silent Block Swaps resolves this conflict."

            msg = (
                f"Conflicting Force Approve requests among {len(iis)} appeal(s)"
                + (f" competing for {', '.join(subj_cap_notes)}" if subj_cap_notes else "")
                + f": {'; '.join(student_descs)}. Increase class capacity or change one override to Auto / Force Reject.{extra_hint}"
            )
            conflicts.append(
                {
                    "type": "forced_mutual_conflict",
                    "conflicting_students": [requests[r]["student_id"] for r in iis],
                    "contested_subjects": contested_subjs,
                    "message": msg,
                }
            )

        if not conflicts:
            msg = "Force Approve overrides could not be satisfied simultaneously under current class capacities and block lock settings."
            conflicts.append({"type": "forced_infeasible", "message": msg})

        summary_msg = " ".join(c["message"] for c in conflicts)
        return AppealConflictError(summary_msg, conflicts)

    # Verify base_constraints feasibility (Force Approve + Force Reject + caps)
    _, base_witness, _ = _solve_reduced_milp(
        n_students,
        cls_caps,
        filter_options(all_student_opts, base_constraints, zero_cost),
        use_secondary=False,
    )
    if base_witness is None:
        raise _diagnose_forced_conflicts()

    # Priority key for merit_priority and envy audit (F4 repeaters / Tier-1 always precede Tier-2 F3)
    def _stu_tier(req: dict[str, Any]) -> int:
        st = students[req["student_idx"]]
        return 1 if (st.get("is_f4_repeater") or int(st.get("priority_tier") or 2) == 1) else 2

    def request_priority_key(req: dict[str, Any], is_backup: bool = False) -> tuple[Any, ...]:
        target_s = req["backup_subj"] if is_backup else req["add_subj"]
        if target_s is None:
            # Dropping to External 3rd frees an in-school seat (never competes for scarce Add seat)
            return (0, 0, 0, 0, -req["r1_max_rank"], req["student_idx"], req["pair_index"])
        p_rank = req["backup_pref_rank"] if is_backup else req["add_pref_rank"]
        p_imp = req["backup_pref_improvement"] if is_backup else req["pref_improvement"]
        tier = _stu_tier(req)
        if merit_active:
            m_rank = req["backup_merit_rank"] if is_backup else req["add_merit_rank"]
            m_val = m_rank if m_rank is not None else (n_students + 1)
            return (1, tier, m_val, p_rank if p_rank is not None else 99, -p_imp, -req["r1_max_rank"], req["student_idx"], req["pair_index"])
        return (1, tier, -p_imp, p_rank if p_rank is not None else 99, -req["r1_max_rank"], req["student_idx"], req["pair_index"])

    def same_subject_claim_key(req: dict[str, Any], is_backup: bool = False) -> tuple[Any, ...]:
        """Priority comparison for two appellants competing for the SAME Add subject S."""
        p_rank = req["backup_pref_rank"] if is_backup else req["add_pref_rank"]
        p_imp = req["backup_pref_improvement"] if is_backup else req["pref_improvement"]
        tier = _stu_tier(req)
        if merit_active:
            m_rank = req["backup_merit_rank"] if is_backup else req["add_merit_rank"]
            m_val = m_rank if m_rank is not None else (n_students + 1)
            return (tier, m_val, p_rank if p_rank is not None else 99, -p_imp)
        return (tier, -p_imp, p_rank if p_rank is not None else 99, -req["r1_max_rank"])

    # -----------------------------------------------------------------------
    # Solve according to Toggle B (appeal_priority_mode)
    # -----------------------------------------------------------------------
    final_assign: dict[int, int]

    if appeal_priority_mode == "max_appeals":
        # Pass 1: Maximize granted appeals (primary > backup), tie-breaking by merit -> pref/hardship -> shifts
        def max_appeals_cost(i: int, opt: dict[str, Any]) -> tuple[int, int]:
            stu_r = reqs_by_student.get(i)
            if not stu_r:
                # Non-appealing student: 0 primary cost, tiny shift tie-break in cost2
                return 0, 10 * opt["bystander_shifts"]

            c1 = 0
            c2 = 0
            for r_i in stu_r:
                req = requests[r_i]
                if req["override"] == "force_reject":
                    continue
                out = opt["outcomes"][r_i]
                if out == "declined":
                    c1 += 100_000
                elif out == "backup":
                    c1 += 10_000
                    m_val = (req["backup_merit_rank"] or 0) if (merit_active and req["backup_subj"] is not None) else 0
                    p_score = max(0, 20 - req["backup_pref_improvement"]) * 2 + max(0, 12 - req["r1_max_rank"])
                    c2 += m_val * 20_000 + p_score * 200
                else:
                    # primary
                    m_val = (req["add_merit_rank"] or 0) if (merit_active and req["add_subj"] is not None) else 0
                    p_score = max(0, 20 - req["pref_improvement"]) * 2 + max(0, 12 - req["r1_max_rank"])
                    c2 += m_val * 20_000 + p_score * 200
            c2 += 10 * opt["bystander_shifts"] + opt["appellant_extra_shifts"]
            return c1, c2

        _, pass1_assign, _ = _solve_reduced_milp(
            n_students,
            cls_caps,
            filter_options(all_student_opts, base_constraints, max_appeals_cost),
            use_secondary=True,
            max_nodes=80,
        )
        if pass1_assign is None:
            raise _diagnose_forced_conflicts()

        # Pass 2: Lock exact winning target subject sets and strictly minimize block shifts
        locked_targets = {i: all_student_opts[i][pass1_assign[i]]["target_subjs"] for i in range(n_students)}
        locked_req_outcomes: dict[int, set[str]] = {}
        for req in requests:
            r_i = req["req_idx"]
            si = req["student_idx"]
            locked_req_outcomes[r_i] = {all_student_opts[si][pass1_assign[si]]["outcomes"][r_i]}

        _, pass2_assign, _ = _solve_reduced_milp(
            n_students,
            cls_caps,
            filter_options(all_student_opts, locked_req_outcomes, shift_cost, lock_target_subjs=locked_targets),
            use_secondary=False,
            max_nodes=80,
        )
        final_assign = pass2_assign if pass2_assign is not None else pass1_assign

    else:
        # merit_priority: Sequential lexicographic feasibility locking guaranteeing zero justified envy
        req_constraints = {k: set(v) for k, v in base_constraints.items()}
        auto_reqs = [req for req in requests if req["override"] == "auto"]
        primary_order = sorted(auto_reqs, key=lambda r: request_priority_key(r, is_backup=False))
        prio_rank_pos = {req["req_idx"]: pos for pos, req in enumerate(primary_order)}
        n_auto = len(primary_order)

        def witness_builder_cost(i: int, opt: dict[str, Any]) -> tuple[int, int]:
            stu_r = reqs_by_student.get(i)
            if not stu_r:
                return 0, 10 * opt["bystander_shifts"]
            c1 = 0
            for r_i in stu_r:
                req = requests[r_i]
                if req["override"] != "auto":
                    continue
                pos = prio_rank_pos.get(r_i, n_auto)
                # Higher priority requests get slightly stronger reward to pack witness densely
                w = 100_000 + (n_auto - pos) * 100
                out = opt["outcomes"][r_i]
                if out == "declined":
                    c1 += w
                elif out == "backup":
                    c1 += w // 5
            return c1, 10 * opt["bystander_shifts"] + opt["appellant_extra_shifts"]

        # Build an initial high-priority witness solution
        _, witness_assign, _ = _solve_reduced_milp(
            n_students,
            cls_caps,
            filter_options(all_student_opts, req_constraints, witness_builder_cost),
            use_secondary=False,
            max_nodes=60,
        )
        if witness_assign is None:
            witness_assign = base_witness

        # Phase 1: Lock feasible primary requests in strict priority order
        declined_primary_reqs: list[dict[str, Any]] = []
        for req in primary_order:
            r_i = req["req_idx"]
            si = req["student_idx"]
            if all_student_opts[si][witness_assign[si]]["outcomes"][r_i] == "primary":
                req_constraints[r_i] = {"primary"}
                continue

            test_c = {k: set(v) for k, v in req_constraints.items()}
            test_c[r_i] = {"primary"}
            _, cand_assign, _ = _solve_reduced_milp(
                n_students,
                cls_caps,
                filter_options(all_student_opts, test_c, witness_builder_cost),
                use_secondary=False,
                max_nodes=60,
            )
            if cand_assign is not None:
                req_constraints[r_i] = {"primary"}
                witness_assign = cand_assign
            else:
                req_constraints[r_i] = {"backup", "declined"} if req["has_backup"] else {"declined"}
                declined_primary_reqs.append(req)

        # Phase 2: Lock feasible backup requests (for declined primaries that have a backup) in strict priority order
        backup_cands = [req for req in declined_primary_reqs if req["has_backup"]]
        backup_order = sorted(backup_cands, key=lambda r: request_priority_key(r, is_backup=True))
        for req in backup_order:
            r_i = req["req_idx"]
            si = req["student_idx"]
            if all_student_opts[si][witness_assign[si]]["outcomes"][r_i] == "backup":
                req_constraints[r_i] = {"backup"}
                continue

            test_c = {k: set(v) for k, v in req_constraints.items()}
            test_c[r_i] = {"backup"}
            _, cand_assign, _ = _solve_reduced_milp(
                n_students,
                cls_caps,
                filter_options(all_student_opts, test_c, witness_builder_cost),
                use_secondary=False,
                max_nodes=60,
            )
            if cand_assign is not None:
                req_constraints[r_i] = {"backup"}
                witness_assign = cand_assign
            else:
                req_constraints[r_i] = {"declined"}

        # Phase 3: Lock exact winning outcomes and strictly minimize block shifts
        locked_targets = {i: all_student_opts[i][witness_assign[i]]["target_subjs"] for i in range(n_students)}
        _, pass3_assign, _ = _solve_reduced_milp(
            n_students,
            cls_caps,
            filter_options(all_student_opts, req_constraints, shift_cost, lock_target_subjs=locked_targets),
            use_secondary=False,
            max_nodes=80,
        )
        final_assign = pass3_assign if pass3_assign is not None else witness_assign

    # -----------------------------------------------------------------------
    # Extract final per-request outcomes & verify zero non-appealing subject loss
    # -----------------------------------------------------------------------
    final_req_outcome: dict[int, str] = {}
    for req in requests:
        r_i = req["req_idx"]
        si = req["student_idx"]
        final_req_outcome[r_i] = all_student_opts[si][final_assign[si]]["outcomes"][r_i]

    # Exact final class enrollment
    final_cls_enrolled = [0] * n_classes
    for i in range(n_students):
        for c in all_student_opts[i][final_assign[i]]["cls_tup"]:
            final_cls_enrolled[c] += 1

    # -----------------------------------------------------------------------
    # Exact Justified Envy Audit Among Appellants
    # -----------------------------------------------------------------------
    appellant_envy_details: list[dict[str, Any]] = []
    granted_auto_reqs = [
        req for req in requests if final_req_outcome[req["req_idx"]] in ("primary", "backup") and req["override"] != "force_approve"
    ]
    declined_auto_reqs = [
        req for req in requests if final_req_outcome[req["req_idx"]] == "declined" and req["override"] != "force_reject"
    ]

    for r_hi in declined_auto_reqs:
        hi_s = r_hi["add_subj"]
        if hi_s is None:
            continue
        hi_claim = same_subject_claim_key(r_hi, is_backup=False)
        for r_lo in granted_auto_reqs:
            if r_lo["student_idx"] == r_hi["student_idx"]:
                continue
            lo_out = final_req_outcome[r_lo["req_idx"]]
            lo_is_bak = lo_out == "backup"
            lo_s = r_lo["backup_subj"] if lo_is_bak else r_lo["add_subj"]
            if lo_s != hi_s:
                continue
            lo_claim = same_subject_claim_key(r_lo, is_backup=lo_is_bak)
            if not (lo_is_bak or hi_claim < lo_claim):
                continue

            # Exact swap-out feasibility check: keep all other granted appeals, swap r_lo -> declined, r_hi -> primary
            swap_c: dict[int, set[str]] = {}
            for rq in requests:
                ri = rq["req_idx"]
                if ri == r_hi["req_idx"]:
                    swap_c[ri] = {"primary"}
                elif ri == r_lo["req_idx"]:
                    swap_c[ri] = {"declined"}
                else:
                    swap_c[ri] = {final_req_outcome[ri]}
            _, swap_sol, _ = _solve_reduced_milp(
                n_students,
                cls_caps,
                filter_options(all_student_opts, swap_c, zero_cost),
                use_secondary=False,
                max_nodes=40,
            )
            if swap_sol is not None:
                st_hi = students[r_hi["student_idx"]]
                st_lo = students[r_lo["student_idx"]]
                appellant_envy_details.append(
                    {
                        "subject": subjects[hi_s],
                        "declined_student_id": st_hi["id_str"],
                        "declined_student": f"{st_hi['class']} #{st_hi['num']} {st_hi['name']}",
                        "declined_merit": r_hi["add_merit_rank"],
                        "granted_student_id": st_lo["id_str"],
                        "granted_student": f"{st_lo['class']} #{st_lo['num']} {st_lo['name']}",
                        "granted_merit": r_lo["backup_merit_rank"] if lo_is_bak else r_lo["add_merit_rank"],
                    }
                )
                break  # Record once per envying declined appeal

    # -----------------------------------------------------------------------
    # Direct Fill vs Swap Chain Decomposition
    # -----------------------------------------------------------------------
    # Compute Round 1 remaining vacancies per subject
    r1_subj_vac: dict[int, int] = {}
    for s_i in range(n_subj):
        cap_tot = sum(cls_caps[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == s_i)
        enr_tot = sum(r1_cls_enrolled[c] for c in range(n_classes) if cls_meta[c]["subj_idx"] == s_i)
        r1_subj_vac[s_i] = max(0, cap_tot - enr_tot)

    granted_reqs_all = [req for req in requests if final_req_outcome[req["req_idx"]] in ("primary", "backup")]
    req_mechanism: dict[int, str] = {}
    req_chain_id: dict[int, str | None] = {}
    req_chain_note: dict[int, str] = {}
    swap_chains_summary: list[dict[str, Any]] = []

    # Build directed moves (drop_subj -> granted_add_subj) for granted appeals
    granted_add_of: dict[int, int | None] = {}
    for req in granted_reqs_all:
        ri = req["req_idx"]
        out = final_req_outcome[ri]
        granted_add_of[ri] = req["add_subj"] if out == "primary" else req["backup_subj"]

    # 1. Detect directed cycles among granted moves (e.g., 2-way swap, 3-way cyclic swap chain)
    in_chain_reqs: set[int] = set()
    adj_from_subj: dict[int, list[int]] = {}
    for req in granted_reqs_all:
        d_s = req["drop_subj"]
        a_s = granted_add_of[req["req_idx"]]
        if d_s is not None and a_s is not None:
            adj_from_subj.setdefault(d_s, []).append(req["req_idx"])

    # Prefer finding cycles involving zero-vacancy (or tight) subjects first
    remaining_for_cycle = {req["req_idx"] for req in granted_reqs_all if req["drop_subj"] is not None and granted_add_of[req["req_idx"]] is not None}

    def _find_cycle(start_req: int) -> list[int] | None:
        start_subj = requests[start_req]["drop_subj"]
        assert start_subj is not None
        path_reqs = [start_req]
        visited_subjs = {start_subj}

        def dfs(cur_subj: int) -> list[int] | None:
            if cur_subj == start_subj:
                return list(path_reqs)
            if cur_subj in visited_subjs or len(path_reqs) >= 8:
                return None
            visited_subjs.add(cur_subj)
            for nxt_r in adj_from_subj.get(cur_subj, []):
                if nxt_r not in remaining_for_cycle or nxt_r in path_reqs:
                    continue
                nxt_a = granted_add_of[nxt_r]
                if nxt_a is None:
                    continue
                path_reqs.append(nxt_r)
                res = dfs(nxt_a)
                if res is not None:
                    return res
                path_reqs.pop()
            visited_subjs.remove(cur_subj)
            return None

        first_target = granted_add_of[start_req]
        if first_target is None:
            return None
        return dfs(first_target)

    # Order cycle search seeds by tightest target subject vacancy first
    cycle_seeds = sorted(
        list(remaining_for_cycle),
        key=lambda ri: (r1_subj_vac.get(granted_add_of[ri] or -1, 99), ri),
    )
    for seed_r in cycle_seeds:
        if seed_r not in remaining_for_cycle:
            continue
        cyc = _find_cycle(seed_r)
        if cyc and len(cyc) >= 2:
            # Verify whether this cycle actually needed the swap (at least one subject in cycle had inflows > R1 vacancy, or full R1 class)
            cyc_subjs = [granted_add_of[ri] for ri in cyc if granted_add_of[ri] is not None]
            needs_swap = any(
                r1_subj_vac.get(s, 0) < sum(1 for r2 in granted_reqs_all if granted_add_of[r2["req_idx"]] == s)
                or any(
                    r1_cls_enrolled[c] >= cls_caps[c]
                    for c in range(n_classes)
                    if cls_meta[c]["subj_idx"] == s
                )
                for s in cyc_subjs
            )
            if needs_swap:
                cid = f"CHAIN-{len(swap_chains_summary) + 1}"
                chain_parts = []
                for ri in cyc:
                    remaining_for_cycle.discard(ri)
                    in_chain_reqs.add(ri)
                    req_mechanism[ri] = "swap_chain"
                    req_chain_id[ri] = cid
                    rq = requests[ri]
                    st = students[rq["student_idx"]]
                    a_s = granted_add_of[ri]
                    d_lbl = subjects[rq["drop_subj"]] if rq["drop_subj"] is not None else "Free"
                    a_lbl = subjects[a_s] if a_s is not None else "Ext 3rd"
                    chain_parts.append(f"{st['name']} ({d_lbl}->{a_lbl})")
                desc = f"{len(cyc)}-way cyclic swap chain: " + " -> ".join(chain_parts)
                for ri in cyc:
                    req_chain_note[ri] = desc
                swap_chains_summary.append(
                    {
                        "chain_id": cid,
                        "kind": "cyclic_swap",
                        "length": len(cyc),
                        "description": desc,
                        "members": [requests[ri]["student_id"] for ri in cyc],
                    }
                )

    # 2. Classify remaining granted appeals as Direct Fill vs Vacancy-Triggered Swap Chain
    # Track remaining R1 vacancies per subject (after accounting for cyclic swaps which are net-0!)
    vac_left = dict(r1_subj_vac)
    non_cycle_granted = [req for req in granted_reqs_all if req["req_idx"] not in in_chain_reqs]

    # Map which non-cycle granted appeals dropped each subject
    donors_by_subj: dict[int, list[int]] = {}
    for req in non_cycle_granted:
        if req["drop_subj"] is not None:
            donors_by_subj.setdefault(req["drop_subj"], []).append(req["req_idx"])

    # Assign direct fills first when target subject had R1 vacancy (or is External 3rd)
    for req in non_cycle_granted:
        ri = req["req_idx"]
        a_s = granted_add_of[ri]
        if a_s is None:
            req_mechanism[ri] = "direct_fill"
            req_chain_id[ri] = None
            req_chain_note[ri] = "Dropped in-school subject to take External 3rd (free block)."
            continue
        if vac_left.get(a_s, 0) > 0:
            vac_left[a_s] -= 1
            req_mechanism[ri] = "direct_fill"
            req_chain_id[ri] = None
            # Check which final block student landed in for a_s
            st_blk_tup = all_student_opts[req["student_idx"]][final_assign[req["student_idx"]]]["blk_tup"]
            landed_b = next((b for b, s in enumerate(st_blk_tup) if s == a_s), None)
            if landed_b is not None:
                c_idx = blk_subj_to_cls[(landed_b, a_s)]
                req_chain_note[ri] = (
                    f"Direct fill into {block_names[landed_b]} {subjects[a_s]} "
                    f"({r1_cls_enrolled[c_idx]}->{final_cls_enrolled[c_idx]}/{cls_caps[c_idx]})."
                )
            else:
                req_chain_note[ri] = f"Direct fill into open seat in {subjects[a_s]}."
        else:
            # Relied on a seat vacated by another appealing student dropping a_s!
            donor_list = donors_by_subj.get(a_s, [])
            cid = f"CHAIN-{len(swap_chains_summary) + 1}"
            req_mechanism[ri] = "swap_chain"
            req_chain_id[ri] = cid
            if donor_list:
                d_req = requests[donor_list.pop(0)]
                d_st = students[d_req["student_idx"]]
                d_to = granted_add_of[d_req["req_idx"]]
                d_to_lbl = subjects[d_to] if d_to is not None else "External 3rd"
                desc = (
                    f"Swap chain: filled seat in {subjects[a_s]} vacated by "
                    f"{d_st['class']} #{d_st['num']} {d_st['name']} ({subjects[a_s]}->{d_to_lbl})."
                )
                members = [req["student_id"], d_req["student_id"]]
            else:
                desc = f"Swap chain: filled seat in {subjects[a_s]} unlocked via coordinated appeal reshuffle."
                members = [req["student_id"]]
            req_chain_note[ri] = desc
            swap_chains_summary.append(
                {
                    "chain_id": cid,
                    "kind": "vacancy_chain",
                    "length": len(members),
                    "description": desc,
                    "members": members,
                }
            )

    # -----------------------------------------------------------------------
    # Exact Decline Diagnostics (provably verified per declined request!)
    # -----------------------------------------------------------------------
    alt_allow_opts_cache: list[list[dict[str, Any]]] | None = None

    def _diagnose_declined(req: dict[str, Any]) -> str:
        ri = req["req_idx"]
        si = req["student_idx"]
        if req["override"] == "force_reject":
            return "Force Rejected by coordinator override."

        a_s = req["add_subj"]
        d_s = req["drop_subj"]
        a_disp = format_appeal_subject_display(req["add_token"])
        d_disp = format_appeal_subject_display(req["drop_token"])

        # 1. Check whether target subject set even has ANY block placement in Round 1 timetable
        has_any_primary_opt = any(opt["outcomes"][ri] == "primary" for opt in all_student_opts[si])
        if not has_any_primary_opt:
            r1_blk = r1_blk_tups[si]
            d_blk_str = (
                block_names[next(b for b, s in enumerate(r1_blk) if s == d_s)]
                if d_s is not None and d_s in r1_blk
                else "free block"
            )
            a_blks_str = (
                ", ".join(block_names[b] for b in subj_to_blocks[a_s]) if a_s is not None else "any block"
            )
            kept = [subjects[s] for s in r1_subj_sets[si] if s != d_s]
            return (
                f"Time block clash: dropping {d_disp} frees {d_blk_str}, but {a_disp} only runs in "
                f"{a_blks_str} where your kept subjects ({'/'.join(kept)}) have no valid non-overlapping placement."
            )

        # 2. Under strict_lock, provably test if switching to allow_block_swaps unlocks this appeal!
        nonlocal alt_allow_opts_cache
        if block_swap_mode == "strict_lock":
            if alt_allow_opts_cache is None:
                alt_allow_opts_cache = build_all_student_options("allow_block_swaps")
            # Keep all currently granted appeals granted, plus try granting ri
            test_c = {
                rq["req_idx"]: (
                    {"primary"}
                    if rq["req_idx"] == ri
                    else ({final_req_outcome[rq["req_idx"]]} if final_req_outcome[rq["req_idx"]] in ("primary", "backup") else {"declined"})
                )
                for rq in requests
            }
            _, allow_sol, _ = _solve_reduced_milp(
                n_students,
                cls_caps,
                filter_options(alt_allow_opts_cache, test_c, zero_cost),
                use_secondary=False,
                max_nodes=40,
            )
            if allow_sol is not None:
                return (
                    f"Blocked under strict block lock — switching to Allow Silent Block Swaps unlocks this change "
                    f"(re-slotting a multi-class subject frees a block for {a_disp})."
                )

        # 3. Inspect target subject capacity, open blocks, and competing winners
        if a_s is not None:
            a_classes = [c for c in range(n_classes) if cls_meta[c]["subj_idx"] == a_s]
            final_enr_a = sum(final_cls_enrolled[c] for c in a_classes)
            total_cap_a = sum(cls_caps[c] for c in a_classes)
            winners_into_a = [
                rq for rq in granted_reqs_all if granted_add_of[rq["req_idx"]] == a_s
            ]

            if final_enr_a >= total_cap_a:
                if winners_into_a:
                    if appeal_priority_mode == "merit_priority" and merit_active and req["add_merit_rank"] is not None:
                        win_ranks = [
                            (rq["backup_merit_rank"] if final_req_outcome[rq["req_idx"]] == "backup" else rq["add_merit_rank"])
                            for rq in winners_into_a
                        ]
                        valid_w = [w for w in win_ranks if w is not None]
                        if valid_w:
                            worst_w = max(valid_w)
                            if req["add_merit_rank"] > worst_w:
                                return (
                                    f"Target class {a_disp} full ({final_enr_a}/{total_cap_a}); "
                                    f"available/vacated seat(s) awarded to higher-merit appeal(s) "
                                    f"(your order #{req['add_merit_rank']} vs admitted appeal cut-off #{worst_w})."
                                )
                            return (
                                f"Target class {a_disp} full ({final_enr_a}/{total_cap_a}); "
                                f"granted seat(s) required a self-contained swap partner vacating a full subject."
                            )
                    return (
                        f"Target class {a_disp} full ({final_enr_a}/{total_cap_a}); "
                        f"vacated seats filled by higher-priority or swap-chain appeals."
                    )
                return (
                    f"Target class {a_disp} full ({final_enr_a}/{total_cap_a}) with no open seats or outgoing swap partners."
                )

            # Target subject has vacancy overall, so specific block alignment / kept subjects blocked it!
            open_blks = [cls_meta[c]["block"] for c in a_classes if final_cls_enrolled[c] < cls_caps[c]]
            r1_blk = r1_blk_tups[si]
            d_blk_str = (
                block_names[next(b for b, s in enumerate(r1_blk) if s == d_s)]
                if d_s is not None and d_s in r1_blk
                else "free block"
            )
            clashing_kept = [
                subjects[r1_blk[blk_to_idx[bn]]]
                for bn in open_blks
                if r1_blk[blk_to_idx[bn]] is not None and r1_blk[blk_to_idx[bn]] != d_s
            ]
            kept_txt = "/".join(clashing_kept) if clashing_kept else "kept subjects"
            lock_suffix = " under strict lock" if block_swap_mode == "strict_lock" else " (alternate block classes full)"
            return (
                f"Time block clash: dropping {d_disp} frees {d_blk_str}, but {a_disp} only has vacancy in "
                f"{', '.join(open_blks)} where your {kept_txt} have no alternate fit{lock_suffix}."
            )

        return "Could not satisfy appeal without violating class capacity or time block constraints."

    # -----------------------------------------------------------------------
    # Build Timetable Change Log, Final Students, Final Rosters, Class Enrollment, KPIs
    # -----------------------------------------------------------------------
    timetable_changes: list[dict[str, Any]] = []
    student_change_status: dict[int, str] = {}
    silent_shift_students = 0
    silent_shift_slots = 0
    appellant_reshuffles = 0
    non_appealing_total = 0
    non_appealing_kept = 0

    for i, st in enumerate(students):
        opt = all_student_opts[i][final_assign[i]]
        r1_blk = r1_blk_tups[i]
        fin_blk = opt["blk_tup"]
        is_appealing = i in reqs_by_student
        if not is_appealing:
            non_appealing_total += 1
            if opt["target_subjs"] == r1_subj_sets[i]:
                non_appealing_kept += 1

        if opt["any_granted"]:
            student_change_status[i] = "Appeal Changed"
            if opt["appellant_extra_shifts"] > 0:
                appellant_reshuffles += 1
            stu_reqs = reqs_by_student.get(i, [])
            granted_parts = []
            for ri in stu_reqs:
                out = final_req_outcome[ri]
                if out in ("primary", "backup"):
                    rq = requests[ri]
                    d_lbl = format_appeal_subject_display(rq["drop_token"])
                    a_tok = rq["add_token"] if out == "primary" else rq["backup_token"]
                    a_lbl = format_appeal_subject_display(a_tok)
                    tag = " (backup)" if out == "backup" else ""
                    granted_parts.append(f"{d_lbl} -> {a_lbl}{tag}")
            change_reason = "; ".join(
                req_chain_note.get(ri, "")
                for ri in stu_reqs
                if final_req_outcome[ri] in ("primary", "backup") and req_chain_note.get(ri)
            )
            timetable_changes.append(
                {
                    "student_id": st["id_str"],
                    "class": st["class"],
                    "num": st["num"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "change_type": "appeal_subject_change",
                    "change_label": "Appeal Subject Change",
                    "round1_slots_str": _format_slots_str(block_names, subjects, r1_blk, st.get("external_3rd")),
                    "final_slots_str": _format_slots_str(block_names, subjects, fin_blk, st.get("external_3rd")),
                    "subject_change_str": "; ".join(granted_parts),
                    "blocks_changed": opt["blocks_changed"],
                    "reason": change_reason or "Appeal granted",
                }
            )
        elif opt["blocks_changed"] > 0:
            student_change_status[i] = "Silent Block Re-slot"
            silent_shift_students += 1
            silent_shift_slots += opt["blocks_changed"]
            moved_pairs = []
            for b in range(n_blocks):
                if fin_blk[b] != r1_blk[b]:
                    old_s = subjects[r1_blk[b]] if r1_blk[b] is not None else "Free"
                    new_s = subjects[fin_blk[b]] if fin_blk[b] is not None else "Free"
                    moved_pairs.append(f"{block_names[b]}: {old_s}->{new_s}")
            timetable_changes.append(
                {
                    "student_id": st["id_str"],
                    "class": st["class"],
                    "num": st["num"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "change_type": "silent_block_reslot",
                    "change_label": "Silent Block Re-slot",
                    "round1_slots_str": _format_slots_str(block_names, subjects, r1_blk, st.get("external_3rd")),
                    "final_slots_str": _format_slots_str(block_names, subjects, fin_blk, st.get("external_3rd")),
                    "subject_change_str": "Same subjects (periods shifted)",
                    "blocks_changed": opt["blocks_changed"],
                    "reason": f"Silent period shift ({', '.join(moved_pairs)}) to unlock appeal(s) while keeping exact Round 1 subjects.",
                }
            )
        else:
            student_change_status[i] = "Unchanged"

    # Sort timetable_changes: Appeal Subject Changes first, then Silent Block Re-slots, each by Class, #
    timetable_changes.sort(
        key=lambda x: (0 if x["change_type"] == "appeal_subject_change" else 1, x["class"], x["num"])
    )

    # Build Appeal Outcome Audit rows
    appeal_audit: list[dict[str, Any]] = []
    granted_primary_cnt = 0
    granted_backup_cnt = 0
    granted_forced_cnt = 0
    declined_cnt = 0
    declined_force_rej_cnt = 0
    direct_fills_cnt = 0
    swap_chains_cnt = 0

    for req in requests:
        ri = req["req_idx"]
        si = req["student_idx"]
        st = students[si]
        out = final_req_outcome[ri]
        opt = all_student_opts[si][final_assign[si]]
        r1_blk = r1_blk_tups[si]
        fin_blk = opt["blk_tup"]

        r1_subjs_list = [subjects[s] for s in r1_blk if s is not None]
        fin_subjs_list = [subjects[s] for s in fin_blk if s is not None]

        # Round 1 cut-off indicator on primary Add subject
        add_s_name = subjects[req["add_subj"]] if req["add_subj"] is not None else None
        cut_info = subject_cutoffs.get(add_s_name, {}) if add_s_name else {}
        r1_cut_rank = cut_info.get("cutoff_rank")
        r1_cut_raw = cut_info.get("cutoff_raw")
        met_r1_cutoff: bool | None = None
        if merit_active and add_s_name and req["add_merit_rank"] is not None:
            if not cut_info.get("oversubscribed") and r1_cut_rank is None:
                met_r1_cutoff = True
            elif r1_cut_rank is not None:
                met_r1_cutoff = bool(req["add_merit_rank"] <= int(r1_cut_rank) or not cut_info.get("oversubscribed"))

        if out == "declined":
            declined_cnt += 1
            if req["override"] == "force_reject":
                declined_force_rej_cnt += 1
            status = "declined"
            status_label = "Declined"
            mech = "declined"
            chain_id = None
            granted_subj_disp = None
            explanation = _diagnose_declined(req)
        else:
            mech = req_mechanism.get(ri, "direct_fill")
            chain_id = req_chain_id.get(ri)
            if mech == "swap_chain":
                swap_chains_cnt += 1
            else:
                direct_fills_cnt += 1

            if req["override"] == "force_approve":
                granted_forced_cnt += 1
                granted_primary_cnt += 1
                status = "forced"
                status_label = "Forced"
                granted_subj_disp = format_appeal_subject_display(req["add_token"])
                explanation = f"Force Approved. {req_chain_note.get(ri, '')}".strip()
            elif out == "backup":
                granted_backup_cnt += 1
                status = "backup_granted"
                status_label = "Backup Granted"
                granted_subj_disp = format_appeal_subject_display(req["backup_token"])
                primary_reason = _diagnose_declined(req)
                explanation = (
                    f"Backup Add ({granted_subj_disp}) granted. {req_chain_note.get(ri, '')} "
                    f"(Primary {format_appeal_subject_display(req['add_token'])}: {primary_reason})"
                ).strip()
            else:
                granted_primary_cnt += 1
                if mech == "swap_chain":
                    status = "swapped"
                    status_label = "Swapped"
                else:
                    status = "granted"
                    status_label = "Granted"
                granted_subj_disp = format_appeal_subject_display(req["add_token"])
                explanation = req_chain_note.get(ri, "Appeal granted.")

            if silent_shift_students > 0 and block_swap_mode == "allow_block_swaps":
                # Note if this student's own kept subjects shifted
                if opt["appellant_extra_shifts"] > 0:
                    explanation += f" ({opt['appellant_extra_shifts']} own kept subject period re-slotted.)"

        appeal_audit.append(
            {
                "appeal_id": req["appeal_id"],
                "pair_index": req["pair_index"],
                "appeal_kind": "elective",
                "math_appeal": "",
                "math_appeal_display": "",
                "student_id": st["id_str"],
                "class": st["class"],
                "num": st["num"],
                "name": st["name"],
                "chi_name": st["chi_name"],
                "round1_subjects": r1_subjs_list,
                "round1_slots_str": _format_slots_str(block_names, subjects, r1_blk, st.get("external_3rd")),
                "drop_subject": req["drop_token"],
                "drop_display": format_appeal_subject_display(req["drop_token"]),
                "add_subject": req["add_token"],
                "add_display": format_appeal_subject_display(req["add_token"]),
                "backup_add": req["backup_token"],
                "backup_display": format_appeal_subject_display(req["backup_token"]),
                "override": req["override"],
                "note": req["note"],
                "add_merit_rank": req["add_merit_rank"],
                "add_merit_raw": req["add_merit_raw"],
                "add_merit_display": _format_order_val(req["add_merit_rank"], req["add_merit_raw"], merit_value_type),
                "add_r1_cutoff_rank": r1_cut_rank,
                "add_r1_cutoff_raw": r1_cut_raw,
                "add_r1_cutoff_display": _format_order_val(r1_cut_rank, r1_cut_raw, merit_value_type),
                "met_r1_cutoff": met_r1_cutoff,
                "drop_pref_rank": req["drop_pref_rank"],
                "add_pref_rank": req["add_pref_rank"],
                "status": status,
                "status_label": status_label,
                "granted": out != "declined",
                "granted_subject": granted_subj_disp,
                "mechanism": mech,
                "chain_id": chain_id,
                "final_subjects": fin_subjs_list,
                "final_slots_str": _format_slots_str(block_names, subjects, fin_blk, st.get("external_3rd")),
                "explanation": explanation,
            }
        )

    # Solve Mathematics Extended Part (M1 / M2) Stage 2 appeals independently (outside X1..X3 blocks)
    base_ms = baseline.get("math_summary") or {}
    raw_m1_c = (
        m1_cap
        if m1_cap is not None
        else (
            caps_ov["Ext Math::M1"]
            if "Ext Math::M1" in caps_ov
            else (
                caps_ov["M1"]
                if "M1" in caps_ov
                else (baseline.get("m1_cap") if baseline.get("m1_cap") is not None else base_ms.get("m1_cap"))
            )
        )
    )
    raw_m2_c = (
        m2_cap
        if m2_cap is not None
        else (
            caps_ov["Ext Math::M2"]
            if "Ext Math::M2" in caps_ov
            else (
                caps_ov["M2"]
                if "M2" in caps_ov
                else (baseline.get("m2_cap") if baseline.get("m2_cap") is not None else base_ms.get("m2_cap"))
            )
        )
    )
    eff_m1_cap = normalize_math_module_cap(raw_m1_c, default=DEFAULT_MATH_MODULE_CAP)
    eff_m2_cap = normalize_math_module_cap(raw_m2_c, default=DEFAULT_MATH_MODULE_CAP)

    math_res = _solve_math_appeals(
        students=students,
        clean_appeals=clean_appeals,
        stu_idx_by_id=stu_idx_by_id,
        m1_cap=eff_m1_cap,
        m2_cap=eff_m2_cap,
        appeal_priority_mode=appeal_priority_mode,
        order_obj=order_obj,
        baseline_math_summary=base_ms,
        merit_value_type=merit_value_type,
        existing_swap_chain_count=len(swap_chains_summary),
    )

    if math_res["math_swap_chains"]:
        swap_chains_summary.extend(math_res["math_swap_chains"])

    if math_res["math_audit"]:
        ap_order = {ap["appeal_id"]: idx for idx, ap in enumerate(clean_appeals)}
        appeal_audit.extend(math_res["math_audit"])
        appeal_audit.sort(
            key=lambda row: (
                ap_order.get(row.get("appeal_id", ""), 10**6),
                0 if row.get("appeal_kind", "elective") == "elective" else 1,
                int(row.get("pair_index") or 1),
            )
        )

    # Merge granted math module changes into student_change_status & timetable_changes
    tc_by_sid = {row["student_id"]: row for row in timetable_changes}
    for i, st in enumerate(students):
        rm = math_res["r1_math"][i]
        fm = math_res["final_math"][i]
        if fm == rm:
            continue
        rm_lbl = rm or "Core Math"
        fm_lbl = fm or "Core Math"
        math_chg_txt = f"Math: {rm_lbl} to {fm_lbl}"
        maud = math_res["math_audit_by_stu"].get(i)
        m_reason = maud["explanation"] if maud else math_chg_txt
        sid = st["id_str"]
        if sid in tc_by_sid:
            existing_tc = tc_by_sid[sid]
            existing_tc["subject_change_str"] = f"{existing_tc['subject_change_str']}; {math_chg_txt}"
            existing_tc["math_from"] = rm
            existing_tc["math_to"] = fm
            if existing_tc["change_type"] == "appeal_subject_change":
                student_change_status[i] = "Appeal + Math"
                existing_tc["change_label"] = "Appeal + Math Module"
            else:
                student_change_status[i] = "Math + Re-slot"
                existing_tc["change_label"] = "Math Module + Block Re-slot"
            existing_tc["reason"] = f"{existing_tc['reason']} {m_reason}".strip()
        else:
            student_change_status[i] = "Math Module Changed"
            r1_blk = r1_blk_tups[i]
            opt = all_student_opts[i][final_assign[i]]
            fin_blk = opt["blk_tup"]
            timetable_changes.append(
                {
                    "student_id": sid,
                    "class": st["class"],
                    "num": st["num"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "change_type": "math_module_change",
                    "change_label": "Math Module Appeal",
                    "round1_slots_str": _format_slots_str(block_names, subjects, r1_blk, st.get("external_3rd")),
                    "final_slots_str": _format_slots_str(block_names, subjects, fin_blk, st.get("external_3rd")),
                    "subject_change_str": math_chg_txt,
                    "math_from": rm,
                    "math_to": fm,
                    "blocks_changed": 0,
                    "reason": m_reason,
                }
            )
    if any(math_res["final_math"][i] != math_res["r1_math"][i] for i in range(n_students)):
        timetable_changes.sort(
            key=lambda x: (
                0 if x["change_type"] == "appeal_subject_change" else (1 if x["change_type"] == "math_module_change" else 2),
                x["class"],
                x["num"],
            )
        )

    # -----------------------------------------------------------------------
    # Build Final Students, Final Block Rosters, Class Enrollment Delta & Top-K KPIs
    # -----------------------------------------------------------------------
    r1_topk_seats = 0
    r1_total_seats = 0
    r1_full_topk = 0
    r1_rank_sum = 0
    fin_topk_seats = 0
    fin_total_seats = 0
    fin_full_topk = 0
    fin_rank_sum = 0

    class_members: list[list[tuple[int, int | None]]] = [[] for _ in range(n_classes)]
    block_external_counts: dict[str, int] = {bn: 0 for bn in block_names}
    final_students: list[dict[str, Any]] = []
    any_external_final = False

    for i, st in enumerate(students):
        r1_blk = r1_blk_tups[i]
        opt = all_student_opts[i][final_assign[i]]
        fin_blk = opt["blk_tup"]
        fin_cls = opt["cls_tup"]

        # Round 1 metrics
        r1_ranks: list[int] = []
        for s_i in r1_blk:
            if s_i is not None:
                r1_total_seats += 1
                rv = get_pref_rank(i, s_i)
                if rv is not None:
                    r1_ranks.append(rv)
        r1_k_i = sum(1 for s_i in r1_blk if s_i is not None)
        r1_thresh = r1_k_i if r1_k_i > 0 else n_blocks
        r1_hits = sum(1 for r in r1_ranks if r <= r1_thresh)
        r1_topk_seats += r1_hits
        r1_rank_sum += sum(r1_ranks)
        if r1_ranks and r1_hits == r1_k_i:
            r1_full_topk += 1

        # Update external_3rd labels if student switched into/out of External 3rd
        orig_ext3 = list(st.get("external_3rd") or [])
        ext_4th = list(st.get("external_4th") or [])
        fin_free_cnt = sum(1 for s_i in fin_blk if s_i is None)
        if fin_free_cnt == 0:
            fin_ext3: list[str] = []
        elif fin_free_cnt <= len(orig_ext3):
            fin_ext3 = orig_ext3[:fin_free_cnt]
        else:
            fin_ext3 = list(orig_ext3) + ["External 3rd"] * (fin_free_cnt - len(orig_ext3))
        if fin_ext3 or ext_4th:
            any_external_final = True

        ext_parts = [
            ("External (3rd)" if s.strip().lower() in ("external", "external 3rd") else f"{s} (3rd)")
            for s in fin_ext3
        ] + [f"{s} (4th)" for s in ext_4th]
        ext_label = ", ".join(ext_parts)

        fin_assignments: list[dict[str, Any]] = []
        fin_ranks: list[int] = []
        c_pos = 0
        ext_pos = 0
        for b_idx, s_i in enumerate(fin_blk):
            bn = block_names[b_idx]
            changed_slot = fin_blk[b_idx] != r1_blk[b_idx]
            if s_i is not None:
                c_idx = fin_cls[c_pos]
                c_pos += 1
                rv = get_pref_rank(i, s_i)
                class_members[c_idx].append((i, rv))
                fin_total_seats += 1
                if rv is not None:
                    fin_ranks.append(rv)
                mr = get_merit_rank(i, s_i)
                mraw = get_merit_raw(i, s_i)
                fin_assignments.append(
                    {
                        "block": bn,
                        "subject": subjects[s_i],
                        "rank": rv,
                        "rank_ordinal": rank_ordinal(rv) if rv is not None else "",
                        "merit_rank": mr,
                        "merit_raw": mraw,
                        "is_external": False,
                        "changed": changed_slot,
                    }
                )
            else:
                block_external_counts[bn] += 1
                ext_nm = fin_ext3[ext_pos] if ext_pos < len(fin_ext3) else "External"
                ext_pos += 1
                disp = f"{ext_nm} (External)" if ext_nm not in ("External", "External 3rd") else "External"
                fin_assignments.append(
                    {
                        "block": bn,
                        "subject": disp,
                        "rank": None,
                        "rank_ordinal": "3rd (Ext)",
                        "merit_rank": None,
                        "merit_raw": None,
                        "is_external": True,
                        "external_subject": ext_nm,
                        "changed": changed_slot,
                    }
                )

        sorted_fin_rs = sorted(fin_ranks)
        fin_k_i = sum(1 for s_i in fin_blk if s_i is not None)
        fin_thresh = fin_k_i if fin_k_i > 0 else n_blocks
        fin_hits = sum(1 for r in sorted_fin_rs if r <= fin_thresh)
        fin_topk_seats += fin_hits
        fin_rsum = sum(sorted_fin_rs)
        fin_rank_sum += fin_rsum
        if sorted_fin_rs and fin_hits == fin_k_i:
            fin_full_topk += 1

        all_ranks_ord = (
            [rank_ordinal(r) for r in st["ranks"]]
            if (has_pref_ranks and st.get("ranks") is not None)
            else []
        )

        final_students.append(
            {
                "class": st["class"],
                "num": st["num"],
                "id": st["id"],
                "id_str": st["id_str"],
                "name": st["name"],
                "chi_name": st["chi_name"],
                "priority_tier": 1 if (st.get("is_f4_repeater") or int(st.get("priority_tier") or 2) == 1) else 2,
                "is_f4_repeater": bool(st.get("is_f4_repeater") or int(st.get("priority_tier") or 2) == 1),
                "priority_rank": st.get("priority_rank"),
                "required_electives": fin_k_i,
                "external_3rd": fin_ext3,
                "external_4th": ext_4th,
                "external_elective": ext_label,
                "math_module_choice": math_res["math_choices"][i],
                "round1_math_module": math_res["r1_math"][i],
                "assigned_math_module": math_res["final_math"][i],
                "math_module": math_res["final_math"][i],
                "math_choice_hit": math_res["math_hits"][i],
                "math_order_rank": math_res["disp_rank"][i],
                "math_raw_score": math_res["disp_raw"][i],
                "math_changed": math_res["final_math"][i] != math_res["r1_math"][i],
                "change_status": student_change_status[i],
                # Preserve the exact original slots for a later publication from the audit workbook.
                "round1_assignments": [
                    {key: slot[key] for key in ("block", "subject", "is_external", "external_subject") if key in slot}
                    for slot in st["round1_assignments"]
                ],
                "round1_external": st.get("external_elective") or "",
                "round1_slots_str": _format_slots_str(block_names, subjects, r1_blk, st.get("external_3rd")),
                "assignments": fin_assignments,
                "assigned_ranks_str": " / ".join(rank_ordinal(r) for r in sorted_fin_rs),
                "topk_hits": fin_hits,
                "rank_sum": fin_rsum,
                "max_rank": max(sorted_fin_rs) if sorted_fin_rs else 0,
                "all_ranks": all_ranks_ord,
            }
        )

    # Final class enrollment & rosters
    blocks_summary: dict[str, list[dict[str, Any]]] = {bn: [] for bn in block_names}
    class_enrollment: list[dict[str, Any]] = []
    rosters: list[dict[str, Any]] = []

    for c_idx, cm in enumerate(cls_meta):
        bn = cm["block"]
        s_name = cm["subject"]
        s_i = cm["subj_idx"]
        n_sec = cm["sections"]
        cap_tot = cls_caps[c_idx]
        per_sec_cap = cm["per_section_cap"]
        members = class_members[c_idx]
        members.sort(key=lambda pair: (students[pair[0]]["class"], students[pair[0]]["num"]))

        fin_cut_rank: int | None = None
        fin_cut_raw: Any = None
        if merit_active and members:
            wi = max(members, key=lambda pair: get_merit_rank(pair[0], s_i) or 0)[0]
            fin_cut_rank = get_merit_rank(wi, s_i)
            fin_cut_raw = get_merit_raw(wi, s_i)

        r1_enr = r1_cls_enrolled[c_idx]
        fin_enr = len(members)
        delta = fin_enr - r1_enr
        vac = max(0, cap_tot - fin_enr)
        util = round(100.0 * fin_enr / cap_tot, 1) if cap_tot else 0.0
        sec_display = s_name if n_sec == 1 else f"{s_name} ({n_sec} classes)"

        class_enrollment.append(
            {
                "block": bn,
                "subject": s_name,
                "section_label": sec_display,
                "sections": n_sec,
                "round1_enrolled": r1_enr,
                "final_enrolled": fin_enr,
                "delta": delta,
                "cap": cap_tot,
                "vacancies": vac,
                "utilization_pct": util,
                "r1_cutoff_rank": cm.get("r1_cutoff_rank"),
                "r1_cutoff_raw": cm.get("r1_cutoff_raw"),
                "final_cutoff_rank": fin_cut_rank,
                "final_cutoff_raw": fin_cut_raw,
            }
        )

        # Split balanced across sections if n_sec > 1
        if n_sec == 1:
            chunks = [(s_name, members)]
        else:
            chunks = [
                (f"{s_name} ({sec_i + 1})", [members[k] for k in range(sec_i, len(members), n_sec)])
                for sec_i in range(n_sec)
            ]

        for sec_lbl, chunk in chunks:
            sec_cut_rank = None
            sec_cut_raw = None
            if merit_active and chunk:
                wi = max(chunk, key=lambda pair: get_merit_rank(pair[0], s_i) or 0)[0]
                sec_cut_rank = get_merit_rank(wi, s_i)
                sec_cut_raw = get_merit_raw(wi, s_i)
            sec_cap = per_sec_cap if n_sec > 1 else cap_tot
            blocks_summary[bn].append(
                {
                    "block": bn,
                    "subject": s_name,
                    "section_label": sec_lbl,
                    "round1_enrolled": r1_enr if n_sec == 1 else None,
                    "enrolled": len(chunk),
                    "delta": delta if n_sec == 1 else None,
                    "cap": sec_cap,
                    "vacancies": max(0, sec_cap - len(chunk)),
                    "utilization_pct": round(100.0 * len(chunk) / sec_cap, 1) if sec_cap else 0.0,
                    "cutoff_rank": sec_cut_rank,
                    "cutoff_raw": sec_cut_raw,
                    "is_full": len(chunk) >= sec_cap,
                }
            )
            for stu_i, r_val in chunk:
                st = students[stu_i]
                rosters.append(
                    {
                        "block": bn,
                        "subject": sec_lbl,
                        "base_subject": s_name,
                        "class_size": len(chunk),
                        "cap": sec_cap,
                        "class": st["class"],
                        "num": st["num"],
                        "id": st["id"],
                        "id_str": st["id_str"],
                        "name": st["name"],
                        "chi_name": st["chi_name"],
                        "preference_rank": r_val,
                        "preference_rank_ordinal": rank_ordinal(r_val) if r_val is not None else "",
                        "merit_rank": get_merit_rank(stu_i, s_i),
                        "merit_raw": get_merit_raw(stu_i, s_i),
                        "change_status": student_change_status[stu_i],
                    }
                )

    mc = math_res["counts"]
    elective_total_appeals = len(requests)
    elective_granted_total = granted_primary_cnt + granted_backup_cnt
    total_appeals = elective_total_appeals + mc["total"]
    granted_primary_all = granted_primary_cnt + mc["granted_primary"]
    granted_backup_all = granted_backup_cnt + mc["granted_backup"]
    granted_forced_all = granted_forced_cnt + mc["granted_forced"]
    granted_total = granted_primary_all + granted_backup_all
    declined_all = declined_cnt + mc["declined"]
    declined_force_rej_all = declined_force_rej_cnt + mc["declined_force_rej"]
    direct_fills_all = direct_fills_cnt + mc["direct_fills"]
    swap_chains_all = swap_chains_cnt + mc["swap_chains"]
    all_appealing_students = set(reqs_by_student.keys()) | math_res["appealing_student_indices"]
    non_app_pct = round(100.0 * non_appealing_kept / non_appealing_total, 2) if non_appealing_total else 100.0
    r1_topk_pct = round(100.0 * r1_topk_seats / r1_total_seats, 2) if r1_total_seats else 0.0
    fin_topk_pct = round(100.0 * fin_topk_seats / fin_total_seats, 2) if fin_total_seats else 0.0

    return {
        "ok": True,
        "solve_seconds": round(time.time() - t0, 3),
        "scenario_label": baseline.get("scenario_label") or baseline.get("filename") or "Stage 2 Appeals",
        "block_swap_mode": block_swap_mode,
        "appeal_priority_mode": appeal_priority_mode,
        "block_names": block_names,
        "n_blocks": n_blocks,
        "subjects": subjects,
        "excluded_subjects": list(baseline.get("excluded_subjects") or []),
        "excluded_students": list(baseline.get("excluded_students") or []),
        "f4_repeaters_count": sum(1 for st in final_students if st.get("is_f4_repeater")),
        "ranks_shifted": bool(baseline.get("ranks_shifted")),
        "n_students": n_students,
        "m1_cap": eff_m1_cap,
        "m2_cap": eff_m2_cap,
        "math_summary": math_res["math_summary"],
        "math_rosters": math_res["math_rosters"],
        "merit_active": merit_active,
        "merit_value_type": merit_value_type,
        "merit_format": order_obj.get("detected_format") if (merit_active and order_obj) else None,
        "formula_rules": list(order_obj.get("formula_rules") or [])
        if (merit_active and order_obj and order_obj.get("detected_format") == "master_marksheet")
        else [],
        "active_formulas": dict(order_obj.get("active_formulas") or {})
        if (merit_active and order_obj and order_obj.get("detected_format") == "master_marksheet")
        else {},
        "tie_breaker": order_obj.get("tie_breaker")
        if (merit_active and order_obj and order_obj.get("detected_format") == "master_marksheet")
        else None,
        "formula_customized": bool(order_obj.get("is_customized"))
        if (merit_active and order_obj and order_obj.get("detected_format") == "master_marksheet")
        else False,
        "has_preference_ranks": has_pref_ranks,
        "has_external_electives": any_external_final or bool(baseline.get("has_external_electives")),
        "summary": {
            "total_appeals": total_appeals,
            "elective_appeals_total": elective_total_appeals,
            "elective_appeals_granted": elective_granted_total,
            "math_appeals_total": mc["total"],
            "math_appeals_granted": mc["granted_primary"] + mc["granted_backup"],
            "math_appeals_declined": mc["declined"],
            "math_appellant_envy_count": mc["envy"],
            "appealing_students": len(all_appealing_students),
            "granted_appeals": granted_total,
            "granted_pct": round(100.0 * granted_total / total_appeals, 1) if total_appeals else 0.0,
            "granted_primary": granted_primary_all,
            "granted_backup": granted_backup_all,
            "granted_forced": granted_forced_all,
            "declined_appeals": declined_all,
            "declined_forced_reject": declined_force_rej_all,
            "direct_fills": direct_fills_all,
            "swap_chains": swap_chains_all,
            "non_appealing_students": non_appealing_total,
            "non_appealing_subjects_kept": non_appealing_kept,
            "non_appealing_kept_pct": non_app_pct,
            "silent_block_shifts_students": silent_shift_students,
            "silent_block_shifts_slots": silent_shift_slots,
            "appellant_block_reshuffles": appellant_reshuffles,
            "total_changed_students": len(timetable_changes),
            "appellant_envy_count": len(appellant_envy_details),
            "round1_topk_seats": r1_topk_seats,
            "round1_total_seats": r1_total_seats,
            "round1_topk_pct": r1_topk_pct,
            "round1_full_topk_students": r1_full_topk,
            "round1_rank_sum": r1_rank_sum,
            "final_topk_seats": fin_topk_seats,
            "final_total_seats": fin_total_seats,
            "final_topk_pct": fin_topk_pct,
            "final_full_topk_students": fin_full_topk,
            "final_rank_sum": fin_rank_sum,
            "topk_seats_delta": fin_topk_seats - r1_topk_seats,
            "rank_sum_delta": fin_rank_sum - r1_rank_sum,
        },
        "appellant_envy_details": appellant_envy_details,
        "appeal_audit": appeal_audit,
        "timetable_changes": timetable_changes,
        "swap_chains": swap_chains_summary,
        "class_enrollment": class_enrollment,
        "blocks": blocks_summary,
        "block_external_counts": block_external_counts,
        "students": final_students,
        "rosters": rosters,
    }
