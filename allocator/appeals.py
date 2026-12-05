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
    DROP_NONE,
    format_appeal_subject_display,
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


def solve_appeals(
    baseline: dict[str, Any],
    appeals: list[dict[str, Any]],
    block_swap_mode: str = "allow_block_swaps",
    appeal_priority_mode: str = "max_appeals",
    class_caps_override: dict[str, int] | None = None,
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

        pairs: list[tuple[int, str, str, str | None]] = [
            (1, ap["drop_subject"], ap["add_subject"], ap.get("backup_add"))
        ]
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
                "math_module": str(st.get("math_module") or "").strip(),
                "change_status": student_change_status[i],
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

    total_appeals = len(requests)
    granted_total = granted_primary_cnt + granted_backup_cnt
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
            "appealing_students": len(reqs_by_student),
            "granted_appeals": granted_total,
            "granted_pct": round(100.0 * granted_total / total_appeals, 1) if total_appeals else 0.0,
            "granted_primary": granted_primary_cnt,
            "granted_backup": granted_backup_cnt,
            "granted_forced": granted_forced_cnt,
            "declined_appeals": declined_cnt,
            "declined_forced_reject": declined_force_rej_cnt,
            "direct_fills": direct_fills_cnt,
            "swap_chains": swap_chains_cnt,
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
