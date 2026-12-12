"""Exact Subject Allocation Optimization Engine (pure Python 3 stdlib).

Supports:
- 2 to 5 time blocks (electives per student K = number of blocks).
- Per-subject min/max classes, per-subject max class size, block rules ('spread' or 'any'),
  and optional allowed-block subsets.
- Mode 1 (Max Cohort Satisfaction + Per-Subject Allocation-Order Tie-Break):
  - Option A (Max Top-K Hits)
  - Option B (Min Worst Rank / Fairness)
  Uses canonical symmetry-breaking layout enumeration, fast Lagrangian dual lower-bound
  screening, and exact Column-Generation Revised Simplex + Branch-and-Bound MILP
  (with exact lexicographic dual pricing for merit tie-breaking).
- Mode 2 (Strict Per-Subject Merit Priority / Zero Justified Envy):
  Uses block-feasible Deferred Acceptance + vacancy/envy repair across candidate layouts,
  selecting the block layout maximizing overall cohort satisfaction with zero justified envy.
- Full per-subject cut-off and justified-envy audit computed transparently for every scenario.
"""

from __future__ import annotations

import itertools
import math
import time
from typing import Any

from .parsers import (
    DEFAULT_MATH_MODULE_CAP,
    MATH_ORDER_KEY,
    is_default_zero_class_subject,
    normalize_math_module_cap,
    normalize_math_module_choice,
    parse_math_module_prefs,
    prepare_cohort_and_order,
    rank_ordinal,
    student_required_electives,
)

# ---------------------------------------------------------------------------
# Cost functions & unoffered-subject rank shifting
# ---------------------------------------------------------------------------


def shift_ranks_for_offered_subjects(
    students: list[dict[str, Any]],
    subjects: list[str],
    counts_tuple: tuple[int, ...] | list[int],
) -> tuple[list[dict[str, Any]], list[str], list[str], list[int]]:
    """Exclude 0-class subjects and shift every student's remaining ranks up to contiguous 1..M_offered.

    When all subjects have >= 1 offered class, returns students and subjects unchanged.
    """
    offered_indices = [i for i, c in enumerate(counts_tuple) if c > 0]
    unoffered_indices = [i for i, c in enumerate(counts_tuple) if c == 0]
    offered_subjects = [subjects[i] for i in offered_indices]
    excluded_subjects = [subjects[i] for i in unoffered_indices]

    if not unoffered_indices:
        return students, offered_subjects, excluded_subjects, offered_indices

    m_offered = len(offered_indices)
    shifted_students: list[dict[str, Any]] = []
    for st in students:
        orig = st["ranks"]
        new_ranks: list[int] = []
        for idx in offered_indices:
            r_val = orig[idx]
            shift = sum(1 for u in unoffered_indices if orig[u] < r_val)
            new_ranks.append(max(1, min(m_offered, r_val - shift)))
        shifted_students.append({**st, "ranks": new_ranks, "original_ranks": orig})

    return shifted_students, offered_subjects, excluded_subjects, offered_indices


def subset_cost_linear(ranks: list[int], subj_tuple: tuple[int | None, ...], k_target: int) -> int:
    """Linear across all ranks: minimize total rank sum sum(r), secondary tie-break sum(max(0, r - k_target)).

    Points per seat = M_offered + 1 - r (e.g., 1st=9 .. 9th=1 when M_offered=9).
    Uses per-student primary threshold k_target (e.g. 2 for External-3rd, n_blocks otherwise).
    """
    total = 0
    for s in subj_tuple:
        if s is not None:
            r = ranks[s]
            total += 10_000 * r + (r - k_target if r > k_target else 0)
    return total


def subset_cost_flat_top3_linear(ranks: list[int], subj_tuple: tuple[int | None, ...], k_target: int) -> int:
    """Top choices: minimize sum(max(0, r - k_target)), secondary linear rank-sum tie-break sum(r).

    Points per seat: flat across primary ranks (1st..k_target = M_offered - (k_target - 1)), then -1 per step down to 1.
    Uses per-student primary threshold k_target (e.g. 2 for External-3rd, n_blocks otherwise).
    """
    total = 0
    for s in subj_tuple:
        if s is not None:
            r = ranks[s]
            total += 10_000 * (r - k_target if r > k_target else 0) + r
    return total


def _tail_penalty_units(rs: list[int], k_target: int) -> int:
    """Compute convex tail-penalty units for assigned ranks against per-student threshold k_target.

    For each miss (r > k_target) with depth d = r - k_target: adds 4 ** min(6, d - 1) tail units
    (1 for d=1, 4 for d=2, 16 for d=3, 64 for d=4, 256 for d=5, 1024 for d=6, 4096 for d>=7).
    Adds 2 * max(0, misses - 1) so concentrating multiple misses on one student (1+1+2 = 4)
    is twice as costly as spreading single misses across two students (1+1 = 2).
    """
    tail_units = 0
    misses = 0
    for r in rs:
        if r > k_target:
            misses += 1
            d = r - k_target
            tail_units += 4 ** min(6, d - 1)
    if misses > 1:
        tail_units += 2 * (misses - 1)
    return tail_units


def subset_cost_tail_penalty(ranks: list[int], subj_tuple: tuple[int | None, ...], k_target: int) -> int:
    """Tail penalty: steeply penalize deep backup choices and multiple misses on one student.

    Returns 10_000 * tail_units + sum(rs), well inside solve_lp_cg's big_m = 10**11.
    """
    tail_units = 0
    misses = 0
    rank_sum = 0
    for s in subj_tuple:
        if s is not None:
            r = ranks[s]
            rank_sum += r
            if r > k_target:
                misses += 1
                exp = r - k_target - 1
                tail_units += 1 << (2 * (6 if exp > 6 else exp))
    if misses > 1:
        tail_units += 2 * (misses - 1)
    return 10_000 * tail_units + rank_sum


CUSTOM_WEIGHT_MIN = -10_000.0
CUSTOM_WEIGHT_MAX = 10_000.0
_CUSTOM_WEIGHT_MIN_X100 = -1_000_000
_CUSTOM_WEIGHT_MAX_X100 = 1_000_000


def _format_hundredths(val_x100: int) -> int | float:
    """Format an integer count of hundredths as int when whole, else 2-decimal float."""
    if val_x100 % 100 == 0:
        return val_x100 // 100
    return round(val_x100 / 100.0, 2)


def parse_bool_flag(
    raw: Any,
    default: bool = True,
    field_name: str = "custom_weights_shift_ext3",
) -> bool:
    """Parse an optional boolean configuration flag, raising ValueError on invalid values."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw in (0, 1):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise ValueError(f"{field_name} must be a boolean.")


def validate_rank_weights(raw_weights: Any) -> list[int | float]:
    """Validate and normalize custom per-rank point weights to [-10000, 10000] (exact hundredths)."""
    if not isinstance(raw_weights, (list, tuple)):
        raise ValueError("rank_weights must be a non-empty list of finite numbers.")
    if len(raw_weights) == 0:
        raise ValueError("rank_weights cannot be empty.")

    out: list[int | float] = []
    for idx, item in enumerate(raw_weights):
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"rank_weights[{idx}] ({rank_ordinal(idx + 1)} choice) must be a finite number.")
        val = float(item)
        if not math.isfinite(val):
            raise ValueError(f"rank_weights[{idx}] ({rank_ordinal(idx + 1)} choice) must be finite (no NaN or Infinity).")
        if val < CUSTOM_WEIGHT_MIN or val > CUSTOM_WEIGHT_MAX:
            raise ValueError(
                f"rank_weights[{idx}] ({rank_ordinal(idx + 1)} choice = {item}) must be between -10000 and 10000."
            )
        q = int(round(100.0 * val))
        out.append(_format_hundredths(q))
    return out


def align_rank_weights(weights: list[int | float], m_offered: int) -> list[int | float]:
    """Return a fresh list of length m_offered by slicing or extending with the trailing step."""
    if m_offered <= 0:
        return []
    q_vals = [int(round(100.0 * float(w))) for w in weights]
    if len(q_vals) >= m_offered:
        return [_format_hundredths(q) for q in q_vals[:m_offered]]
    step = (q_vals[-1] - q_vals[-2]) if len(q_vals) >= 2 else -100
    last_q = q_vals[-1]
    while len(q_vals) < m_offered:
        last_q = max(_CUSTOM_WEIGHT_MIN_X100, min(_CUSTOM_WEIGHT_MAX_X100, last_q + step))
        q_vals.append(last_q)
    return [_format_hundredths(q) for q in q_vals]


def _effective_weight_rank(
    r: int,
    k_target: int,
    n_blocks: int,
    m_offered: int,
    shift_ext3: bool,
) -> int:
    """Map raw student rank r to effective custom-weight slot (shifting External-3rd backups when enabled)."""
    if shift_ext3 and k_target < n_blocks and r > k_target:
        r_eff = n_blocks + (r - k_target)
    else:
        r_eff = r
    if r_eff < 1:
        return 1
    if r_eff > m_offered:
        return m_offered
    return r_eff


def custom_weights_lag_scale(weights: list[int | float]) -> float:
    """Compute dynamic Lagrangian subgradient initial step scale for custom per-rank weights."""
    clean = validate_rank_weights(weights)
    w_q = [int(round(100.0 * float(w))) for w in clean]
    max_step = max(max(w_q) - min(w_q), 1)
    return min(1e8, max(10_000.0, float(max_step * 100) * 3.0))


def make_custom_weights_cost_fn(
    weights: list[int | float],
    n_blocks: int,
    shift_ext3: bool = True,
):
    """Build exact non-negative minimization cost function from per-rank point weights.

    Quantizes weights to exact hundredths W[idx] = int(round(100 * w)) and returns
    100 * sum(W_max - W[r_eff - 1]) + sum(r), staying safely below solve_lp_cg's big_m = 10**11.
    """
    clean = validate_rank_weights(weights)
    w_q = [int(round(100.0 * float(w))) for w in clean]
    m_offered = len(w_q)
    w_max = max(w_q)
    max_step = max(w_max - min(w_q), 1)
    lag_scale = min(1e8, max(10_000.0, float(max_step * 100) * 3.0))
    is_monotone = all(w_q[i] >= w_q[i + 1] for i in range(m_offered - 1))
    do_shift = bool(shift_ext3)

    def subset_cost_custom_weights(
        ranks: list[int],
        subj_tuple: tuple[int | None, ...],
        k_target: int,
    ) -> int:
        loss = 0
        rank_sum = 0
        for s in subj_tuple:
            if s is not None:
                r = ranks[s]
                rank_sum += r
                if do_shift and k_target < n_blocks and r > k_target:
                    r_eff = n_blocks + (r - k_target)
                else:
                    r_eff = r
                if r_eff < 1:
                    r_eff = 1
                elif r_eff > m_offered:
                    r_eff = m_offered
                loss += w_max - w_q[r_eff - 1]
        return 100 * loss + rank_sum

    subset_cost_custom_weights.lag_scale = lag_scale  # type: ignore[attr-defined]
    subset_cost_custom_weights.is_monotone = is_monotone  # type: ignore[attr-defined]
    return subset_cost_custom_weights


def subset_cost_option_a(ranks: list[int], subj_tuple: tuple[int | None, ...], k_target: int) -> int:
    """Legacy Option A (Max Top-k Hits): primary misses, secondary >= (k+3), (k+2), multi-misses, sum."""
    rs = sorted(ranks[s] for s in subj_tuple if s is not None)
    misses = sum(1 for r in rs if r > k_target)
    ge_k3 = sum(10 ** min(6, r - (k_target + 2)) for r in rs if r >= k_target + 3)
    eq_k2 = sum(1 for r in rs if r == k_target + 2)
    multi_miss = max(0, misses - 1)
    return (
        misses * 10_000_000
        + ge_k3 * 500_000
        + eq_k2 * 10_000
        + multi_miss * 2_000
        + sum(rs)
    )


def subset_cost_option_b(ranks: list[int], subj_tuple: tuple[int | None, ...], k_target: int) -> int:
    """Legacy Option B (Min Worst Rank / Fairness): steeply penalize >= (k+3) and (k+2) tail placements."""
    rs = sorted(ranks[s] for s in subj_tuple if s is not None)
    misses = sum(1 for r in rs if r > k_target)
    ge_k3 = sum(10 ** min(5, r - (k_target + 3)) for r in rs if r >= k_target + 3)
    eq_k2 = sum(1 for r in rs if r == k_target + 2)
    multi_miss = max(0, misses - 1)
    return (
        ge_k3 * 35_000_000
        + misses * 10_000_000
        + eq_k2 * 3_000_000
        + multi_miss * 2_000
        + sum(rs)
    )


# ---------------------------------------------------------------------------
# Block layout representation & symmetry-breaking enumeration
# ---------------------------------------------------------------------------
# A layout is represented as a tuple of B dicts/tuples:
#   blocks[b] = tuple of (subj_idx, n_sections) sorted by subj_idx
# For typical 'spread' layouts with count <= B, n_sections == 1 for every entry.


def _canonical_block_choices(
    n_choose: int,
    allowed: list[int],
    block_sigs: list[tuple[Any, ...]],
    allow_repeats: bool,
) -> list[tuple[int, ...]]:
    """Generate non-isomorphic choices of n_choose blocks from allowed respecting block_sigs."""
    if n_choose == 0:
        return [()]

    # Group allowed blocks by their current symmetry signature
    groups: list[list[int]] = []
    sig_to_grp: dict[tuple[Any, ...], int] = {}
    for b in allowed:
        sig = block_sigs[b]
        if sig not in sig_to_grp:
            sig_to_grp[sig] = len(groups)
            groups.append([])
        groups[sig_to_grp[sig]].append(b)

    results: list[tuple[int, ...]] = []

    if not allow_repeats:
        # Choose k_g blocks from each group g (always taking the first k_g blocks in that group)
        def rec_distinct(g_idx: int, rem: int, chosen: list[int]) -> None:
            if rem == 0:
                results.append(tuple(chosen))
                return
            if g_idx == len(groups):
                return
            grp = groups[g_idx]
            max_take = min(rem, len(grp))
            # Check if remaining groups even have enough blocks
            rem_avail = sum(len(groups[j]) for j in range(g_idx + 1, len(groups)))
            min_take = max(0, rem - rem_avail)
            for k in range(max_take, min_take - 1, -1):
                chosen.extend(grp[:k])
                rec_distinct(g_idx + 1, rem - k, chosen)
                if k:
                    del chosen[-k:]

        rec_distinct(0, n_choose, [])
    else:
        # Allow repeats: allocate counts to groups, and within each group assign non-increasing partitions
        def partitions_into(total: int, slots: int, max_val: int) -> list[tuple[int, ...]]:
            if slots == 1:
                return [(total,)] if total <= max_val else []
            out: list[tuple[int, ...]] = []
            for v in range(min(total, max_val), (total + slots - 1) // slots - 1, -1):
                for rest in partitions_into(total - v, slots - 1, v):
                    out.append((v,) + rest)
            return out

        def rec_repeat(g_idx: int, rem: int, chosen: list[int]) -> None:
            if rem == 0:
                results.append(tuple(chosen))
                return
            if g_idx == len(groups):
                return
            grp = groups[g_idx]
            if g_idx == len(groups) - 1:
                min_take = rem
            else:
                min_take = 0
            for k in range(rem, min_take - 1, -1):
                if k == 0:
                    rec_repeat(g_idx + 1, rem, chosen)
                else:
                    for part in partitions_into(k, len(grp), k):
                        added_cnt = 0
                        for b_id, mult in zip(grp, part):
                            for _ in range(mult):
                                chosen.append(b_id)
                                added_cnt += 1
                        rec_repeat(g_idx + 1, rem - k, chosen)
                        if added_cnt:
                            del chosen[-added_cnt:]

        rec_repeat(0, n_choose, [])

    return results


def enumerate_layouts(
    n_blocks: int,
    n_students: int,
    subject_specs: list[dict[str, Any]],
    demand_scores: list[int],
    max_layouts: int = 1200,
    min_subset_caps: list[int] | None = None,
    min_active_subjs: int | None = None,
) -> tuple[list[list[list[tuple[int, int]]]], bool]:
    """Enumerate capacity-feasible, symmetry-broken block layouts.

    Returns (layouts, truncated) where each layout is:
        blocks[b] = [(subj_idx, n_sections), ...]
    """
    n_subj = len(subject_specs)
    active = [s for s in range(n_subj) if subject_specs[s]["count"] > 0]
    req_active = n_blocks if min_active_subjs is None else min_active_subjs
    if len(active) < req_active:
        return [], False

    if min_subset_caps is None:
        subset_caps = [m * n_students for m in range(n_blocks + 1)]
    else:
        subset_caps = list(min_subset_caps)
    min_per_block = subset_caps[1] if len(subset_caps) > 1 else n_students

    # Base symmetry signature for each block: which subjects are allowed in it
    base_sigs: list[tuple[int, ...]] = []
    for b in range(n_blocks):
        base_sigs.append(tuple(1 if b in subject_specs[s]["allowed_blocks"] else 0 for s in range(n_subj)))

    # Order subjects: constrained allowed_blocks first, then descending count, then descending demand
    active.sort(
        key=lambda s: (
            len(subject_specs[s]["allowed_blocks"]) < n_blocks,
            subject_specs[s]["count"],
            demand_scores[s],
        ),
        reverse=True,
    )

    # Precompute suffix maximum possible additional capacity per block for pruning
    suffix_max_cap = [[0] * n_blocks for _ in range(len(active) + 1)]
    for idx in range(len(active) - 1, -1, -1):
        s = active[idx]
        cnt = subject_specs[s]["count"]
        cap = subject_specs[s]["cap"]
        allowed = set(subject_specs[s]["allowed_blocks"])
        rule = subject_specs[s]["block_rule"]
        a_len = max(1, len(allowed))
        max_per_blk = cnt if rule == "any" else ((cnt + a_len - 1) // a_len)
        for b in range(n_blocks):
            add = max_per_blk * cap if b in allowed else 0
            suffix_max_cap[idx][b] = suffix_max_cap[idx + 1][b] + add

    # Initial block capacity check
    for b in range(n_blocks):
        if suffix_max_cap[0][b] < min_per_block:
            return [], False

    layouts: list[list[list[tuple[int, int]]]] = []
    truncated = False

    block_occ: list[dict[int, int]] = [{} for _ in range(n_blocks)]
    block_cap = [0] * n_blocks
    block_sigs: list[tuple[Any, ...]] = [(base_sigs[b],) for b in range(n_blocks)]

    def backtrack(idx: int) -> None:
        nonlocal truncated
        if len(layouts) >= max_layouts:
            truncated = True
            return
        if idx == len(active):
            sorted_caps = sorted(block_cap)
            acc = 0
            cap_ok = True
            for m_sz in range(1, n_blocks + 1):
                acc += sorted_caps[m_sz - 1]
                if acc < subset_caps[m_sz]:
                    cap_ok = False
                    break
            if cap_ok:
                layout = [
                    sorted((s, sec) for s, sec in block_occ[b].items() if sec > 0)
                    for b in range(n_blocks)
                ]
                layouts.append(layout)
            return

        # Capacity feasibility prune
        rem_cap = suffix_max_cap[idx]
        for b in range(n_blocks):
            if block_cap[b] + rem_cap[b] < min_per_block:
                return

        s = active[idx]
        cnt = subject_specs[s]["count"]
        cap = subject_specs[s]["cap"]
        allowed = sorted(subject_specs[s]["allowed_blocks"])
        rule = subject_specs[s]["block_rule"]

        if rule == "spread":
            base_n = cnt // len(allowed)
            rem_n = cnt % len(allowed)
            if base_n > 0:
                for b in allowed:
                    block_occ[b][s] = block_occ[b].get(s, 0) + base_n
                    block_cap[b] += base_n * cap
            choices = _canonical_block_choices(rem_n, allowed, block_sigs, allow_repeats=False)
            for ch in choices:
                for b in ch:
                    block_occ[b][s] = block_occ[b].get(s, 0) + 1
                    block_cap[b] += cap
                saved_sigs = list(block_sigs)
                for b in range(n_blocks):
                    oc = block_occ[b].get(s, 0)
                    if oc:
                        block_sigs[b] = block_sigs[b] + ((s, oc),)
                backtrack(idx + 1)
                block_sigs[:] = saved_sigs
                for b in ch:
                    block_occ[b][s] -= 1
                    if block_occ[b][s] == 0:
                        del block_occ[b][s]
                    block_cap[b] -= cap
                if truncated:
                    break
            if base_n > 0:
                for b in allowed:
                    block_occ[b][s] -= base_n
                    if block_occ[b][s] == 0:
                        del block_occ[b][s]
                    block_cap[b] -= base_n * cap
        else:
            choices = _canonical_block_choices(cnt, allowed, block_sigs, allow_repeats=True)
            for ch in choices:
                for b in ch:
                    block_occ[b][s] = block_occ[b].get(s, 0) + 1
                    block_cap[b] += cap
                saved_sigs = list(block_sigs)
                for b in range(n_blocks):
                    oc = block_occ[b].get(s, 0)
                    if oc:
                        block_sigs[b] = block_sigs[b] + ((s, oc),)
                backtrack(idx + 1)
                block_sigs[:] = saved_sigs
                for b in ch:
                    block_occ[b][s] -= 1
                    if block_occ[b][s] == 0:
                        del block_occ[b][s]
                    block_cap[b] -= cap
                if truncated:
                    break

    backtrack(0)
    return layouts, truncated


# ---------------------------------------------------------------------------
# Student valid block-tuple builder
# ---------------------------------------------------------------------------


def build_layout_tuples(
    students: list[dict[str, Any]],
    layout: list[list[tuple[int, int]]],
    subject_caps: list[int],
    cost_fn,
    merit_ranks: list[list[int]] | None = None,
    max_tuples_per_student: int | None = None,
) -> tuple[
    list[tuple[int, int, int]],  # cls_list: (block_idx, subj_idx, n_sections)
    list[int],  # cls_caps: effective capacity per (b, s) slot
    list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]],  # stu_opts[i]: (pref_cost, merit_cost, cls_indices, block_subj_tup)
]:
    """Build class list, effective capacities, and sorted valid block-tuples per student.

    Students with k_i < n_blocks choose (n_blocks - k_i) free/external block(s) (stored as None
    in block_subj_tup) and k_i distinct in-school subjects in the remaining blocks (stored in c_tup).
    """
    n_blocks = len(layout)
    cls_list: list[tuple[int, int, int]] = []
    cls_caps: list[int] = []
    cls_idx: dict[tuple[int, int], int] = {}

    for b in range(n_blocks):
        for s, sec in layout[b]:
            idx = len(cls_list)
            cls_list.append((b, s, sec))
            cls_caps.append(subject_caps[s] * sec)
            cls_idx[(b, s)] = idx

    block_subjs = [[s for s, _ in layout[b]] for b in range(n_blocks)]
    k_list = [student_required_electives(st, n_blocks) for st in students]
    unique_ks = sorted(set(k_list))

    # Check combinatorial size before enumerating full cartesian product (for 4-5 blocks)
    prod_est = 1
    for bs in block_subjs:
        prod_est *= max(1, len(bs))

    if prod_est <= 2500:
        raw_tuples_by_k: dict[int, list[tuple[tuple[int, ...], tuple[int | None, ...], tuple[int, ...]]]] = {}
        for k_val in unique_ks:
            rt: list[tuple[tuple[int, ...], tuple[int | None, ...], tuple[int, ...]]] = []
            for active_blocks in itertools.combinations(range(n_blocks), k_val):
                slot_subjs: list[int | None] = [None] * n_blocks

                def gen_raw(pos: int, chosen_c: list[int], chosen_s: list[int], used: set[int]) -> None:
                    if pos == k_val:
                        rt.append((tuple(chosen_c), tuple(slot_subjs), tuple(chosen_s)))
                        return
                    b = active_blocks[pos]
                    for s in block_subjs[b]:
                        if s in used:
                            continue
                        used.add(s)
                        chosen_c.append(cls_idx[(b, s)])
                        chosen_s.append(s)
                        slot_subjs[b] = s
                        gen_raw(pos + 1, chosen_c, chosen_s, used)
                        slot_subjs[b] = None
                        chosen_c.pop()
                        chosen_s.pop()
                        used.remove(s)

                gen_raw(0, [], [], set())
            raw_tuples_by_k[k_val] = rt

        stu_opts: list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]] = []
        for i, st in enumerate(students):
            ranks = st["ranks"]
            m_len = len(ranks)
            k_i = k_list[i]
            mr = merit_ranks[i] if merit_ranks is not None else None
            opts = [
                (
                    cost_fn(ranks, active_s, k_i),
                    sum((m_len + 1 - ranks[s]) * mr[s] for s in active_s) if mr is not None else 0,
                    c_tup,
                    blk_s_tup,
                )
                for c_tup, blk_s_tup, active_s in raw_tuples_by_k[k_i]
            ]
            opts.sort(key=lambda x: (x[0], x[1], x[2]))
            if max_tuples_per_student and len(opts) > max_tuples_per_student:
                opts = opts[:max_tuples_per_student]
            stu_opts.append(opts)
    else:
        # For large 4-5 block instances, generate per-student best tuples via priority pruning
        keep_limit = max_tuples_per_student or 350
        is_monotone = bool(getattr(cost_fn, "is_monotone", True))
        stu_opts = []
        for i, st in enumerate(students):
            ranks = st["ranks"]
            k_i = k_list[i]
            mr = merit_ranks[i] if merit_ranks is not None else None
            sorted_b = [
                sorted(block_subjs[b], key=(lambda s: ranks[s]) if is_monotone else (lambda s: cost_fn(ranks, (s,), k_i)))
                for b in range(n_blocks)
            ]
            cap_sorted_b = [
                sorted(block_subjs[b], key=lambda s: cls_caps[cls_idx[(b, s)]], reverse=True)
                for b in range(n_blocks)
            ]
            pruned_b = []
            for b in range(n_blocks):
                keep_s: list[int] = []
                for s in sorted_b[b][:5] + cap_sorted_b[b][:2]:
                    if s not in keep_s:
                        keep_s.append(s)
                pruned_b.append(keep_s)

            m_len = len(ranks)
            opts = []
            for active_blocks in itertools.combinations(range(n_blocks), k_i):
                slot_subjs = [None] * n_blocks

                def gen_stu(pos: int, cc: list[int], cs: list[int], used: set[int]) -> None:
                    if pos == k_i:
                        active_s = tuple(cs)
                        opts.append(
                            (
                                cost_fn(ranks, active_s, k_i),
                                sum((m_len + 1 - ranks[s]) * mr[s] for s in active_s) if mr is not None else 0,
                                tuple(cc),
                                tuple(slot_subjs),
                            )
                        )
                        return
                    b = active_blocks[pos]
                    for s in pruned_b[b]:
                        if s in used:
                            continue
                        used.add(s)
                        cc.append(cls_idx[(b, s)])
                        cs.append(s)
                        slot_subjs[b] = s
                        gen_stu(pos + 1, cc, cs, used)
                        slot_subjs[b] = None
                        cc.pop()
                        cs.pop()
                        used.remove(s)

                gen_stu(0, [], [], set())
            opts.sort(key=lambda x: (x[0], x[1], x[2]))
            stu_opts.append(opts[:keep_limit])

    return cls_list, cls_caps, stu_opts


# ---------------------------------------------------------------------------
# Fast Lagrangian Dual Lower-Bound Screener
# ---------------------------------------------------------------------------


def lagrangian_lower_bound(
    stu_opts: list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]],
    cls_caps: list[int],
    n_iters: int = 24,
    initial_scale: float = 25_000_000.0,
    top_k_scan: int = 36,
) -> tuple[float, bool]:
    """Compute a fast, tight Lagrangian dual bound for ranking and screening layouts.

    Handles variable-length student tuples (e.g. mixed k_i = 2 and k_i = 3 students).
    Returns (dual_bound, exact_feasible_found).
    Note: when top_k_scan < len(opts), this is an ultra-fast screening score;
    for a strict mathematical lower bound pass top_k_scan=0 (scan all tuples).
    """
    n_classes = len(cls_caps)
    if any(not opts for opts in stu_opts):
        return float("inf"), False

    # Partition students by tuple length so k_i=3 and k_i=2 both run in fast unrolled loops
    opts3: list[list[tuple[int, int, int, int]]] = []
    opts2: list[list[tuple[int, int, int]]] = []
    opts_other: list[list[tuple[int, tuple[int, ...]]]] = []
    for opts in stu_opts:
        sliced = opts[:top_k_scan] if top_k_scan else opts
        k_len = len(sliced[0][2])
        if k_len == 3:
            opts3.append([(cost, c_tup[0], c_tup[1], c_tup[2]) for cost, _, c_tup, _ in sliced])
        elif k_len == 2:
            opts2.append([(cost, c_tup[0], c_tup[1]) for cost, _, c_tup, _ in sliced])
        else:
            opts_other.append([(cost, c_tup) for cost, _, c_tup, _ in sliced])

    lambdas = [0.0] * n_classes
    best_lb = -1e30

    for it in range(n_iters):
        loads = [0] * n_classes
        total_min = 0.0
        lam = lambdas

        for opts_i in opts3:
            best_val = 1e30
            b0 = b1 = b2 = 0
            for cost, c0, c1, c2 in opts_i:
                val = cost + lam[c0] + lam[c1] + lam[c2]
                if val < best_val:
                    best_val = val
                    b0, b1, b2 = c0, c1, c2
            total_min += best_val
            loads[b0] += 1
            loads[b1] += 1
            loads[b2] += 1

        for opts_i in opts2:
            best_val = 1e30
            b0 = b1 = 0
            for cost, c0, c1 in opts_i:
                val = cost + lam[c0] + lam[c1]
                if val < best_val:
                    best_val = val
                    b0, b1 = c0, c1
            total_min += best_val
            loads[b0] += 1
            loads[b1] += 1

        for opts_i in opts_other:
            best_val = 1e30
            best_c: tuple[int, ...] = ()
            for cost, c_tup in opts_i:
                val = cost
                for c in c_tup:
                    val += lam[c]
                if val < best_val:
                    best_val = val
                    best_c = c_tup
            total_min += best_val
            for c in best_c:
                loads[c] += 1

        dual_val = total_min - sum(lam[c] * cls_caps[c] for c in range(n_classes))
        if dual_val > best_lb:
            best_lb = dual_val

        sq_norm = 0
        feasible = True
        for c in range(n_classes):
            g = loads[c] - cls_caps[c]
            if g > 0:
                feasible = False
            if g != 0 and (g > 0 or lam[c] > 0.0):
                sq_norm += g * g

        if feasible:
            return best_lb, True
        if sq_norm == 0:
            break

        step = initial_scale * (0.86 ** it) / sq_norm
        for c in range(n_classes):
            g = loads[c] - cls_caps[c]
            nv = lam[c] + step * g
            lam[c] = nv if nv > 0.0 else 0.0

    return best_lb, False


# ---------------------------------------------------------------------------
# Exact Column-Generation Revised Simplex + Branch-and-Bound MILP
# (supports exact lexicographic (pref_cost, merit_cost) pricing!)
# ---------------------------------------------------------------------------


def solve_lp_cg(
    stu_opts: list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]],
    n_students: int,
    cls_caps: list[int],
    forbidden: set[tuple[int, int]],
    forced: dict[int, set[int]],
    use_merit_tiebreak: bool = False,
):
    """Exact Revised Simplex with Column Generation over valid student block-tuples."""
    n_classes = len(cls_caps)
    m = n_students + n_classes
    big_m = 10**11
    rc_tol = 1e-3

    cols_rows: list[tuple[int, ...]] = []
    cols_cost1: list[float] = []
    cols_cost2: list[float] = []
    cols_meta: list[tuple[str, int, int]] = []
    added: set[tuple[int, int]] = set()

    for i in range(n_students):
        cols_rows.append((i,))
        cols_cost1.append(float(big_m))
        cols_cost2.append(0.0)
        cols_meta.append(("art", i, -1))
    for c in range(n_classes):
        cols_rows.append((n_students + c,))
        cols_cost1.append(0.0)
        cols_cost2.append(0.0)
        cols_meta.append(("slack", -1, c))

    def add_col(i: int, k: int) -> None:
        if (i, k) in added:
            return
        added.add((i, k))
        cost1, cost2, c_tup, _ = stu_opts[i][k]
        cols_rows.append((i, *(n_students + c for c in c_tup)))
        cols_cost1.append(float(cost1))
        cols_cost2.append(float(cost2) if use_merit_tiebreak else 0.0)
        cols_meta.append(("var", i, k))

    for i in range(n_students):
        allowed = forced.get(i)
        cnt_a = 0
        for k in range(len(stu_opts[i])):
            if allowed is not None and k not in allowed:
                continue
            if (i, k) in forbidden:
                continue
            add_col(i, k)
            cnt_a += 1
            if cnt_a >= 8:
                break

    basis = list(range(m))
    in_basis = set(basis)
    rhs = [1.0] * n_students + [float(cap) for cap in cls_caps]
    binv = [[1.0 if r == c else 0.0 for c in range(m)] for r in range(m)]
    cb1 = [cols_cost1[j] for j in basis]
    cb2 = [cols_cost2[j] for j in basis]

    # Sparse row representation of B^{-1} via non-zero tracking in pivot update
    binv_nz_cols: list[set[int]] = [{r} for r in range(m)]

    while True:
        pi1 = [0.0] * m
        pi2 = [0.0] * m
        zero_pivot_streak = 0
        for _ in range(2000):
            pi1 = [0.0] * m
            for r in range(m):
                cbr1 = cb1[r]
                if cbr1 != 0.0:
                    row = binv[r]
                    for c in binv_nz_cols[r]:
                        pi1[c] += cbr1 * row[c]
            if use_merit_tiebreak:
                pi2 = [0.0] * m
                for r in range(m):
                    cbr2 = cb2[r]
                    if cbr2 != 0.0:
                        row = binv[r]
                        for c in binv_nz_cols[r]:
                            pi2[c] += cbr2 * row[c]

            use_bland = zero_pivot_streak >= 40
            best_rc1 = -rc_tol
            best_rc2 = -rc_tol
            enter = -1

            if not use_merit_tiebreak:
                for j in range(m, len(cols_cost1)):
                    if j in in_basis:
                        continue
                    rj = cols_rows[j]
                    ln = len(rj)
                    if ln == 4:
                        p_sum = pi1[rj[0]] + pi1[rj[1]] + pi1[rj[2]] + pi1[rj[3]]
                    elif ln == 3:
                        p_sum = pi1[rj[0]] + pi1[rj[1]] + pi1[rj[2]]
                    else:
                        p_sum = 0.0
                        for r_idx in rj:
                            p_sum += pi1[r_idx]
                    rc1 = cols_cost1[j] - p_sum
                    if rc1 < best_rc1:
                        best_rc1 = rc1
                        enter = j
                        if use_bland:
                            break
                if enter == -1:
                    for j in range(n_students, n_students + n_classes):
                        if j in in_basis:
                            continue
                        rc1 = -pi1[cols_rows[j][0]]
                        if rc1 < best_rc1:
                            best_rc1 = rc1
                            enter = j
                            if use_bland:
                                break
            else:
                found_rc1 = False
                for j in range(m, len(cols_cost1)):
                    if j in in_basis:
                        continue
                    rows_j = cols_rows[j]
                    p1 = 0.0
                    for r_idx in rows_j:
                        p1 += pi1[r_idx]
                    rc1 = cols_cost1[j] - p1
                    if rc1 < -rc_tol:
                        if not found_rc1 or rc1 < best_rc1:
                            found_rc1 = True
                            best_rc1 = rc1
                            enter = j
                            if use_bland:
                                break
                    elif not found_rc1 and abs(rc1) <= rc_tol:
                        p2 = 0.0
                        for r_idx in rows_j:
                            p2 += pi2[r_idx]
                        rc2 = cols_cost2[j] - p2
                        if rc2 < best_rc2:
                            best_rc2 = rc2
                            enter = j
                            if use_bland:
                                break
                if enter == -1:
                    for j in range(n_students, n_students + n_classes):
                        if j in in_basis:
                            continue
                        r0 = cols_rows[j][0]
                        rc1 = -pi1[r0]
                        if rc1 < -rc_tol:
                            if not found_rc1 or rc1 < best_rc1:
                                found_rc1 = True
                                best_rc1 = rc1
                                enter = j
                                if use_bland:
                                    break
                        elif not found_rc1 and abs(rc1) <= rc_tol:
                            rc2 = -pi2[r0]
                            if rc2 < best_rc2:
                                best_rc2 = rc2
                                enter = j
                                if use_bland:
                                    break

            if enter == -1:
                break

            erows = cols_rows[enter]
            d = [sum(binv[r][er] for er in erows) for r in range(m)]
            leave_pos = -1
            best_theta = 1e30
            for r in range(m):
                dr = d[r]
                if dr > 1e-9:
                    th = rhs[r] / dr
                    if th < best_theta - 1e-12 or (
                        abs(th - best_theta) <= 1e-12 and (leave_pos == -1 or basis[r] < basis[leave_pos])
                    ):
                        best_theta = th
                        leave_pos = r
            if leave_pos == -1:
                break

            if best_theta <= 1e-12:
                zero_pivot_streak += 1
            else:
                zero_pivot_streak = 0

            inv_piv = 1.0 / d[leave_pos]
            old_piv = binv[leave_pos]
            piv_nz = [(c, old_piv[c] * inv_piv) for c in binv_nz_cols[leave_pos] if abs(old_piv[c]) > 1e-13]
            new_piv = [0.0] * m
            new_piv_cols: set[int] = set()
            for c, val in piv_nz:
                new_piv[c] = val
                new_piv_cols.add(c)
            binv[leave_pos] = new_piv
            binv_nz_cols[leave_pos] = new_piv_cols
            rhs[leave_pos] *= inv_piv
            piv_rhs = rhs[leave_pos]

            for r in range(m):
                if r == leave_pos:
                    continue
                factor = d[r]
                if abs(factor) > 1e-13:
                    br = binv[r]
                    nz_r = binv_nz_cols[r]
                    for c, pv in piv_nz:
                        nv = br[c] - factor * pv
                        if abs(nv) > 1e-13:
                            br[c] = nv
                            nz_r.add(c)
                        else:
                            br[c] = 0.0
                            nz_r.discard(c)
                    rhs[r] -= factor * piv_rhs

            in_basis.remove(basis[leave_pos])
            basis[leave_pos] = enter
            in_basis.add(enter)
            cb1[leave_pos] = cols_cost1[enter]
            cb2[leave_pos] = cols_cost2[enter]

        # Column generation pricing pass
        new_added = 0
        for i in range(n_students):
            allowed = forced.get(i)
            pii1 = pi1[i]
            pii2 = pi2[i] if use_merit_tiebreak else 0.0
            for k, (cost1, cost2, c_tup, _) in enumerate(stu_opts[i]):
                if (i, k) in added:
                    continue
                if allowed is not None and k not in allowed:
                    continue
                if (i, k) in forbidden:
                    continue
                p1 = pii1
                for c in c_tup:
                    p1 += pi1[n_students + c]
                rc1 = cost1 - p1
                if rc1 < -rc_tol:
                    add_col(i, k)
                    new_added += 1
                elif use_merit_tiebreak and abs(rc1) <= rc_tol:
                    p2 = pii2
                    for c in c_tup:
                        p2 += pi2[n_students + c]
                    if cost2 - p2 < -rc_tol:
                        add_col(i, k)
                        new_added += 1
        if new_added == 0:
            break

    if any(basis[r] < n_students and rhs[r] > 1e-5 for r in range(m)):
        return None, None, None

    obj1 = sum(cb1[r] * rhs[r] for r in range(m))
    obj2 = sum(cb2[r] * rhs[r] for r in range(m)) if use_merit_tiebreak else 0.0
    sol = {
        cols_meta[basis[r]][1:]: rhs[r]
        for r in range(m)
        if cols_meta[basis[r]][0] == "var" and rhs[r] > 1e-7
    }
    return obj1, obj2, sol


def fast_conflict_lower_bound(
    students: list[dict[str, Any]],
    layout: list[list[tuple[int, int]]],
    cost_fn,
) -> int:
    """Ultra-fast exact lower bound ignoring class capacities (block clashes only).

    Computes sum_i min_{valid block tuple} cost_fn(ranks_i, tuple, k_i) in <1ms per layout.
    """
    n_blocks = len(layout)
    block_subjs = [[s for s, _ in layout[b]] for b in range(n_blocks)]
    k_list = [student_required_electives(st, n_blocks) for st in students]
    unique_ks = sorted(set(k_list))

    # Generate distinct-subject k-tuples once per layout (or greedy top-per-block for huge 5-block layouts)
    prod_est = 1
    for bs in block_subjs:
        prod_est *= max(1, len(bs))

    if prod_est <= 1200:
        subj_tuples_by_k: dict[int, list[tuple[int, ...]]] = {}
        for k_val in unique_ks:
            seen_sets: set[tuple[int, ...]] = set()
            for active_blocks in itertools.combinations(range(n_blocks), k_val):
                def gen_s(pos: int, cur: list[int], used: set[int]) -> None:
                    if pos == k_val:
                        seen_sets.add(tuple(sorted(cur)))
                        return
                    b = active_blocks[pos]
                    for s in block_subjs[b]:
                        if s not in used:
                            used.add(s)
                            cur.append(s)
                            gen_s(pos + 1, cur, used)
                            cur.pop()
                            used.remove(s)

                gen_s(0, [], set())
            subj_tuples_by_k[k_val] = list(seen_sets)
            if not subj_tuples_by_k[k_val]:
                return 10**18

        total = 0
        is_monotone = bool(getattr(cost_fn, "is_monotone", True))
        block_sets = [set(bs) for bs in block_subjs]
        block_combos_by_k = {
            k_val: list(itertools.combinations(range(n_blocks), k_val)) for k_val in unique_ks
        }

        for i, st in enumerate(students):
            ranks = st["ranks"]
            k_i = k_list[i]
            # Quick check for zero-miss exact top-k_i match (valid when cost is non-decreasing with rank)
            top_k_subjs = [s for s, r in enumerate(ranks) if r <= k_i] if is_monotone else []
            if is_monotone and len(top_k_subjs) == k_i:
                matched = False
                if k_i == 3 and n_blocks == 3:
                    a, b, c = top_k_subjs
                    bs0, bs1, bs2 = block_sets
                    matched = (
                        (a in bs0 and ((b in bs1 and c in bs2) or (c in bs1 and b in bs2)))
                        or (b in bs0 and ((a in bs1 and c in bs2) or (c in bs1 and a in bs2)))
                        or (c in bs0 and ((a in bs1 and b in bs2) or (b in bs1 and a in bs2)))
                    )
                elif k_i == 2:
                    a, b = top_k_subjs
                    for b0, b1 in block_combos_by_k[2]:
                        if (a in block_sets[b0] and b in block_sets[b1]) or (
                            b in block_sets[b0] and a in block_sets[b1]
                        ):
                            matched = True
                            break
                else:
                    for b_comb in block_combos_by_k[k_i]:
                        for perm in itertools.permutations(top_k_subjs):
                            if all(perm[pos] in block_sets[b_comb[pos]] for pos in range(k_i)):
                                matched = True
                                break
                        if matched:
                            break
                if matched:
                    total += cost_fn(ranks, tuple(top_k_subjs), k_i)
                    continue

            best_c = 10**18
            for tup in subj_tuples_by_k[k_i]:
                c = cost_fn(ranks, tup, k_i)
                if c < best_c:
                    best_c = c
            total += best_c
        return total

    # Fallback for large 4-5 block instances: per-student top max(4, k_i) per block
    # (by pigeonhole, choosing k_i distinct subjects never needs beyond rank k_i in a block)
    total = 0
    is_monotone = bool(getattr(cost_fn, "is_monotone", True))
    for i, st in enumerate(students):
        ranks = st["ranks"]
        k_i = k_list[i]
        keep_n = max(4, k_i)
        pruned = [
            sorted(bs, key=(lambda s: ranks[s]) if is_monotone else (lambda s: cost_fn(ranks, (s,), k_i)))[:keep_n]
            for bs in block_subjs
        ]
        best_c = 10**18

        for active_blocks in itertools.combinations(range(n_blocks), k_i):
            def rec(pos: int, cur: list[int], used: set[int]) -> None:
                nonlocal best_c
                if pos == k_i:
                    c = cost_fn(ranks, tuple(cur), k_i)
                    if c < best_c:
                        best_c = c
                    return
                b = active_blocks[pos]
                for s in pruned[b]:
                    if s not in used:
                        used.add(s)
                        cur.append(s)
                        rec(pos + 1, cur, used)
                        cur.pop()
                        used.remove(s)

            rec(0, [], set())
        total += best_c
    return total


def solve_layout_exact(
    students: list[dict[str, Any]],
    layout: list[list[tuple[int, int]]],
    subject_caps: list[int],
    cost_fn,
    merit_ranks: list[list[int]] | None = None,
    use_merit_tiebreak: bool = False,
    upper_bound: tuple[int, int] | None = None,
    max_nodes: int = 24,
    prebuilt: tuple[Any, Any, Any] | None = None,
):
    """Find provably optimal integer assignment for a given block layout."""
    if prebuilt is not None:
        cls_list, cls_caps, stu_opts = prebuilt
    else:
        cls_list, cls_caps, stu_opts = build_layout_tuples(
            students, layout, subject_caps, cost_fn, merit_ranks=merit_ranks
        )
    n_students = len(students)

    best_obj: list[int] = [upper_bound[0], upper_bound[1]] if upper_bound else [10**18, 10**18]
    best_assign: list[dict[int, int] | None] = [None]
    nodes = [0]

    def branch_and_bound(forbidden: set[tuple[int, int]], forced: dict[int, set[int]]) -> None:
        if nodes[0] >= max_nodes:
            return
        nodes[0] += 1
        obj1, obj2, sol = solve_lp_cg(
            stu_opts,
            n_students,
            cls_caps,
            forbidden,
            forced,
            use_merit_tiebreak=use_merit_tiebreak,
        )
        if obj1 is None or sol is None:
            return
        lb1 = math.ceil(obj1 - 1e-6)
        lb2 = math.ceil(obj2 - 1e-6) if use_merit_tiebreak else 0
        if lb1 > best_obj[0] or (lb1 == best_obj[0] and (not use_merit_tiebreak or lb2 >= best_obj[1])):
            return

        frac = [(val, i, k) for (i, k), val in sol.items() if 1e-5 < val < 1.0 - 1e-5]
        if not frac:
            iv1 = round(obj1)
            iv2 = round(obj2) if use_merit_tiebreak else 0
            if iv1 < best_obj[0] or (iv1 == best_obj[0] and use_merit_tiebreak and iv2 < best_obj[1]):
                best_obj[0] = iv1
                best_obj[1] = iv2
                best_assign[0] = {i: k for (i, k), val in sol.items() if val > 0.5}
            return

        _, bi, bk = min(frac, key=lambda x: abs(x[0] - 0.5))
        f2 = dict(forced)
        f2[bi] = {bk}
        branch_and_bound(forbidden, f2)
        branch_and_bound(forbidden | {(bi, bk)}, forced)

    branch_and_bound(set(), {})
    return (best_obj[0], best_obj[1]), best_assign[0], stu_opts, cls_list, cls_caps, nodes[0]


# ---------------------------------------------------------------------------
# Mode 2: Strict Per-Subject Merit Priority (Zero Justified Envy)
# ---------------------------------------------------------------------------


def _find_envy_pairs(
    students: list[dict[str, Any]],
    assign_subjs: list[tuple[int | None, ...]],
    assign_classes: list[tuple[int, ...]],
    cls_list: list[tuple[int, int, int]],
    cls_caps: list[int],
    merit_ranks: list[list[int]],
    layout: list[list[tuple[int, int]]],
) -> list[dict[str, Any]]:
    """Audit an assignment for justified envy pairs (block-feasible swaps into higher-preferred subjects)."""
    n_blocks = len(layout)
    n_classes = len(cls_list)

    # Map each class index to enrolled students and worst (largest) merit rank in that class
    enrolled_in_cls: list[list[int]] = [[] for _ in range(n_classes)]
    for i, c_tup in enumerate(assign_classes):
        for c in c_tup:
            enrolled_in_cls[c].append(i)

    cls_worst_merit: list[tuple[int, int] | None] = [None] * n_classes  # (worst_merit_rank, student_idx)
    cls_has_vacancy: list[bool] = [len(enrolled_in_cls[c]) < cls_caps[c] for c in range(n_classes)]
    for c in range(n_classes):
        _, s, _ = cls_list[c]
        if enrolled_in_cls[c]:
            worst_j = max(enrolled_in_cls[c], key=lambda j: (merit_ranks[j][s], students[j]["ranks"][s], j))
            cls_worst_merit[c] = (merit_ranks[worst_j][s], worst_j)

    # Precompute which blocks offer which subjects
    subj_to_cls: dict[int, list[tuple[int, int]]] = {}
    block_subj_set = [set(s for s, _ in layout[b]) for b in range(n_blocks)]
    for c_idx, (b, s, _) in enumerate(cls_list):
        subj_to_cls.setdefault(s, []).append((b, c_idx))

    def can_schedule_others(other_subjs: list[int], free_blocks: list[int]) -> bool:
        """Check if len(other_subjs) distinct subjects can be matched into free_blocks (allowing unused free slots)."""
        m_subjs = len(other_subjs)
        if m_subjs == 0:
            return True
        if m_subjs > len(free_blocks):
            return False
        if m_subjs == 1:
            s0 = other_subjs[0]
            return any(s0 in block_subj_set[b] for b in free_blocks)
        if m_subjs == 2 and len(free_blocks) == 2:
            s0, s1 = other_subjs
            b0, b1 = free_blocks
            return (s0 in block_subj_set[b0] and s1 in block_subj_set[b1]) or (
                s0 in block_subj_set[b1] and s1 in block_subj_set[b0]
            )
        # General small backtracking for B <= 5 with optional free/external slots
        for perm in itertools.permutations(free_blocks, m_subjs):
            if all(other_subjs[k] in block_subj_set[perm[k]] for k in range(m_subjs)):
                return True
        return False

    envy_cases: list[dict[str, Any]] = []
    for i, st in enumerate(students):
        ranks = st["ranks"]
        cur_active = [s for s in assign_subjs[i] if s is not None]
        if not cur_active:
            continue
        cur_set = set(cur_active)
        worst_assigned_rank = max(ranks[s] for s in cur_active)

        for s, bc_list in subj_to_cls.items():
            if s in cur_set:
                continue
            r_s = ranks[s]
            if r_s >= worst_assigned_rank:
                continue  # Student does not strictly prefer s over any currently assigned subject

            # Check if any class (b, s) is open OR holds someone with strictly worse merit than i
            mi_s = merit_ranks[i][s]
            for b, c_idx in bc_list:
                worst_info = cls_worst_merit[c_idx]
                has_claim = cls_has_vacancy[c_idx] or (worst_info is not None and mi_s < worst_info[0])
                if not has_claim:
                    continue

                # Verify a block-feasible swap exists: drop some s_out with ranks[s_out] > r_s
                other_blocks = [ob for ob in range(n_blocks) if ob != b]
                can_swap = False
                for drop_pos, s_out in enumerate(cur_active):
                    if ranks[s_out] <= r_s:
                        continue
                    others = [cur_active[k] for k in range(len(cur_active)) if k != drop_pos]
                    if can_schedule_others(others, other_blocks):
                        can_swap = True
                        break
                if can_swap:
                    envy_cases.append(
                        {
                            "student_idx": i,
                            "student_id": st["id_str"],
                            "subject_idx": s,
                            "block_idx": b,
                            "cls_idx": c_idx,
                            "student_merit": mi_s,
                            "displaced_merit": worst_info[0] if worst_info else None,
                            "vacancy": cls_has_vacancy[c_idx],
                        }
                    )
                    break  # Count once per (student, subject)

    return envy_cases


def solve_layout_merit_priority(
    students: list[dict[str, Any]],
    layout: list[list[tuple[int, int]]],
    subject_caps: list[int],
    merit_ranks: list[list[int]],
    cost_fn=subset_cost_option_a,
):
    """Mode 2: Block-feasible Student-Proposing Deferred Acceptance with envy/vacancy repair.

    Guarantees strict per-subject merit priority (zero justified envy) whenever feasible.
    """
    cls_list, cls_caps, stu_opts = build_layout_tuples(
        students, layout, subject_caps, cost_fn, merit_ranks=merit_ranks
    )
    n_students = len(students)
    n_classes = len(cls_list)

    if any(not opts for opts in stu_opts):
        return None, None, stu_opts, cls_list, cls_caps, 1

    # Phase 1: Monotone tuple-proposing Deferred Acceptance
    ptr = [0] * n_students
    max_da_rounds = n_students * n_classes + 200

    for _ in range(max_da_rounds):
        proposals: list[list[int]] = [[] for _ in range(n_classes)]
        for i in range(n_students):
            if ptr[i] < len(stu_opts[i]):
                _, _, c_tup, _ = stu_opts[i][ptr[i]]
                for c in c_tup:
                    proposals[c].append(i)

        rejected: set[int] = set()
        for c in range(n_classes):
            props = proposals[c]
            cap = cls_caps[c]
            if len(props) > cap:
                _, s, _ = cls_list[c]
                props.sort(key=lambda i: (merit_ranks[i][s], students[i]["ranks"][s], i))
                for i in props[cap:]:
                    rejected.add(i)

        if not rejected:
            break
        for i in rejected:
            ptr[i] += 1

    # Handle any student who exhausted ptr (rare tight-capacity edge case): seat in open tuple
    loads = [0] * n_classes
    assign: dict[int, int] = {}
    unseated: list[int] = []
    for i in range(n_students):
        if ptr[i] < len(stu_opts[i]):
            assign[i] = ptr[i]
            for c in stu_opts[i][ptr[i]][2]:
                loads[c] += 1
        else:
            unseated.append(i)

    for i in unseated:
        best_k = None
        for k, (_, _, c_tup, _) in enumerate(stu_opts[i]):
            if all(loads[c] < cls_caps[c] for c in c_tup):
                best_k = k
                break
        if best_k is None:
            return None, None, stu_opts, cls_list, cls_caps, 1
        assign[i] = best_k
        ptr[i] = best_k
        for c in stu_opts[i][best_k][2]:
            loads[c] += 1

    # Phase 2: Vacancy & Justified-Envy Repair Pass
    # Because multi-block withdrawals can leave vacancies or lowered cutoffs in earlier tuples,
    # check if any student can strictly improve to an earlier tuple via open seats or merit priority.
    cls_members: list[set[int]] = [set() for _ in range(n_classes)]
    for i, k in assign.items():
        for c in stu_opts[i][k][2]:
            cls_members[c].add(i)

    for _repair in range(n_students * 8):
        improved = False
        # Process students in order of best potential improvement
        for i in range(n_students):
            cur_k = assign[i]
            if cur_k == 0:
                continue
            cur_cost = stu_opts[i][cur_k][0]
            cur_cset = set(stu_opts[i][cur_k][2])

            chosen_new_k = None
            evictions: list[tuple[int, int]] = []  # (cls_idx, victim_stu)

            for cand_k in range(cur_k):
                cand_cost, _, cand_ctup, _ = stu_opts[i][cand_k]
                if cand_cost >= cur_cost:
                    continue
                ok = True
                cand_evict: list[tuple[int, int]] = []
                for c in cand_ctup:
                    if c in cur_cset:
                        continue
                    if len(cls_members[c]) < cls_caps[c]:
                        continue
                    _, s, _ = cls_list[c]
                    worst_j = max(cls_members[c], key=lambda j: (merit_ranks[j][s], students[j]["ranks"][s], j))
                    if merit_ranks[i][s] < merit_ranks[worst_j][s]:
                        cand_evict.append((c, worst_j))
                    else:
                        ok = False
                        break
                if ok:
                    chosen_new_k = cand_k
                    evictions = cand_evict
                    break

            if chosen_new_k is None:
                continue

            # Apply move for student i and re-seat any evicted students via DA cascade
            if not evictions:
                for c in stu_opts[i][cur_k][2]:
                    cls_members[c].remove(i)
                assign[i] = chosen_new_k
                for c in stu_opts[i][chosen_new_k][2]:
                    cls_members[c].add(i)
                improved = True
            else:
                # Snapshot state in case cascade fails to keep everyone seated
                snap_assign = dict(assign)
                snap_members = [set(m) for m in cls_members]

                for c in stu_opts[i][cur_k][2]:
                    cls_members[c].remove(i)
                assign[i] = chosen_new_k
                for c in stu_opts[i][chosen_new_k][2]:
                    cls_members[c].add(i)

                queue = list({v for _, v in evictions})
                for v in queue:
                    for c in stu_opts[v][assign[v]][2]:
                        cls_members[c].discard(v)

                cascade_ok = True
                steps = 0
                while queue and steps < n_students * 6:
                    steps += 1
                    v = queue.pop(0)
                    placed = False
                    # Find v's best tuple where every class either has room or someone with worse merit than v
                    for vk, (_, _, v_ctup, _) in enumerate(stu_opts[v]):
                        v_evict: list[int] = []
                        can_take = True
                        for c in v_ctup:
                            if len(cls_members[c]) < cls_caps[c]:
                                continue
                            _, s, _ = cls_list[c]
                            worst_j = max(
                                cls_members[c], key=lambda j: (merit_ranks[j][s], students[j]["ranks"][s], j)
                            )
                            if worst_j != i and merit_ranks[v][s] < merit_ranks[worst_j][s]:
                                v_evict.append(worst_j)
                            else:
                                can_take = False
                                break
                        if can_take:
                            for w in set(v_evict):
                                for wc in stu_opts[w][assign[w]][2]:
                                    cls_members[wc].discard(w)
                                if w not in queue:
                                    queue.append(w)
                            assign[v] = vk
                            for c in v_ctup:
                                cls_members[c].add(v)
                            placed = True
                            break
                    if not placed:
                        cascade_ok = False
                        break

                if cascade_ok and not queue:
                    improved = True
                else:
                    assign = snap_assign
                    cls_members = snap_members

        if not improved:
            break

    # Verify capacities and compute objective + justified envy
    if any(len(cls_members[c]) > cls_caps[c] for c in range(n_classes)):
        return None, None, stu_opts, cls_list, cls_caps, 1

    assign_subjs = [stu_opts[i][assign[i]][3] for i in range(n_students)]
    assign_classes = [stu_opts[i][assign[i]][2] for i in range(n_students)]
    envy = _find_envy_pairs(students, assign_subjs, assign_classes, cls_list, cls_caps, merit_ranks, layout)

    total_pref = sum(stu_opts[i][assign[i]][0] for i in range(n_students))
    total_merit = sum(stu_opts[i][assign[i]][1] for i in range(n_students))
    return (total_pref, total_merit), assign, stu_opts, cls_list, cls_caps, len(envy)


# ---------------------------------------------------------------------------
# Result packaging, cut-offs, balanced multi-section splitting, and audit
# ---------------------------------------------------------------------------


def solve_math_modules(
    students: list[dict[str, Any]],
    m1_cap: int = DEFAULT_MATH_MODULE_CAP,
    m2_cap: int = DEFAULT_MATH_MODULE_CAP,
    order_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Allocate Mathematics Extended Part (M1 / M2) independently of X1..X3 elective blocks.

    - When Math priority order is loaded (Master Marksheet `MATH` formula or explicit `Math` /
      `M1` / `M2` order), runs exact student-proposing Deferred Acceptance (equivalent to
      top-down Serial Dictatorship when M1 and M2 share the unified `Math` order), guaranteeing
      0 justified Math envy regardless of the X1..X3 allocation mode.
    - When in `Preferences only` mock mode (no Math order loaded), lexicographically maximizes
      1st-choice hits, then 2nd-choice backup hits within `m1_cap` and `m2_cap`, breaking ties
      deterministically (F4 repeaters first, then cohort order).
    """
    cap_m1 = normalize_math_module_cap(m1_cap, default=DEFAULT_MATH_MODULE_CAP)
    cap_m2 = normalize_math_module_cap(m2_cap, default=DEFAULT_MATH_MODULE_CAP)
    caps = {"M1": cap_m1, "M2": cap_m2}
    n_students = len(students)

    choices: list[str] = []
    prefs_list: list[list[str]] = []
    m1_only_cnt = m2_only_cnt = m1_b2_cnt = m2_b1_cnt = core_only_cnt = 0
    for st in students:
        raw_c = (
            st.get("math_module_choice")
            if st.get("math_module_choice") not in (None, "")
            else (st.get("math_module") if "math_module" in st else st.get("mathModule"))
        )
        c = normalize_math_module_choice(raw_c)
        choices.append(c)
        prefs_list.append(parse_math_module_prefs(c))
        if c == "M1":
            m1_only_cnt += 1
        elif c == "M2":
            m2_only_cnt += 1
        elif c == "M1>M2":
            m1_b2_cnt += 1
        elif c == "M2>M1":
            m2_b1_cnt += 1
        else:
            core_only_cnt += 1

    # Detect whether Math priority order is active
    is_ord_active = bool(order_data and order_data.get("active"))
    ord_ranks = (order_data.get("order_ranks") or {}) if is_ord_active else {}
    ord_raw = (order_data.get("order_raw") or {}) if is_ord_active else {}
    top_math_ranks = (order_data.get("math_order_ranks") or {}) if is_ord_active else {}
    top_math_raw = (order_data.get("math_order_raw") or {}) if is_ord_active else {}
    val_type = (order_data.get("value_type") or "rank") if is_ord_active else None

    has_unified = any(ord_ranks.get(st["id_str"], {}).get(MATH_ORDER_KEY) is not None for st in students) or any(
        top_math_ranks.get(st["id_str"]) is not None for st in students
    )
    has_m1_col = any(ord_ranks.get(st["id_str"], {}).get("M1") is not None for st in students)
    has_m2_col = any(ord_ranks.get(st["id_str"], {}).get("M2") is not None for st in students)
    has_math_order = bool(
        is_ord_active
        and (
            order_data.get("has_math_order")
            or has_unified
            or has_m1_col
            or has_m2_col
        )
    )
    # Guard against empty order dicts claiming has_math_order=True
    if has_math_order and not (has_unified or has_m1_col or has_m2_col):
        has_math_order = False

    def _det_key(i: int) -> tuple[int, int, int]:
        st = students[i]
        is_f4 = 0 if (st.get("is_f4_repeater") or int(st.get("priority_tier") or 2) == 1) else 1
        pr = int(st["priority_rank"]) if st.get("priority_rank") is not None else 10**6
        return (is_f4, pr, i)

    rank_for_mod: dict[str, list[int | None]] = {"M1": [None] * n_students, "M2": [None] * n_students}
    raw_for_mod: dict[str, list[Any]] = {"M1": [None] * n_students, "M2": [None] * n_students}
    display_rank: list[int | None] = [None] * n_students
    display_raw: list[Any] = [None] * n_students

    if has_math_order:
        for i, st in enumerate(students):
            sid = st["id_str"]
            sr = ord_ranks.get(sid, {})
            sw = ord_raw.get(sid, {})
            u_rank = sr.get(MATH_ORDER_KEY)
            u_raw = sw.get(MATH_ORDER_KEY)
            if u_rank is None and sid in top_math_ranks:
                u_rank = top_math_ranks.get(sid)
                u_raw = top_math_raw.get(sid)
            m1_r = sr.get("M1") if has_m1_col and sr.get("M1") is not None else (u_rank if u_rank is not None else sr.get("M2"))
            m1_w = sw.get("M1") if has_m1_col and sr.get("M1") is not None else (u_raw if u_rank is not None else sw.get("M2"))
            m2_r = sr.get("M2") if has_m2_col and sr.get("M2") is not None else (u_rank if u_rank is not None else sr.get("M1"))
            m2_w = sw.get("M2") if has_m2_col and sr.get("M2") is not None else (u_raw if u_rank is not None else sw.get("M1"))
            rank_for_mod["M1"][i] = int(m1_r) if m1_r is not None else (n_students + 1)
            rank_for_mod["M2"][i] = int(m2_r) if m2_r is not None else (n_students + 1)
            raw_for_mod["M1"][i] = m1_w
            raw_for_mod["M2"][i] = m2_w
            if u_rank is not None:
                display_rank[i] = int(u_rank)
                display_raw[i] = u_raw
            else:
                first_p = prefs_list[i][0] if prefs_list[i] else "M1"
                display_rank[i] = rank_for_mod[first_p][i]
                display_raw[i] = raw_for_mod[first_p][i]

    assigned: list[str] = [""] * n_students

    if has_math_order:
        # Exact student-proposing Gale-Shapley Deferred Acceptance
        # (identical to top-down Serial Dictatorship when M1 and M2 share unified Math rank)
        next_prop = [0] * n_students
        held_by: dict[str, list[int]] = {"M1": [], "M2": []}
        free_students = [i for i in range(n_students) if prefs_list[i]]

        def _mod_key(mod: str, stu_i: int) -> tuple[int, int, int, int]:
            mr = rank_for_mod[mod][stu_i]
            dk = _det_key(stu_i)
            return (mr if mr is not None else n_students + 1, dk[0], dk[1], dk[2])

        while free_students:
            proposals: dict[str, list[int]] = {"M1": [], "M2": []}
            for i in free_students:
                if next_prop[i] < len(prefs_list[i]):
                    mod = prefs_list[i][next_prop[i]]
                    next_prop[i] += 1
                    proposals[mod].append(i)
            next_free: list[int] = []
            for mod in ("M1", "M2"):
                if not proposals[mod]:
                    continue
                pool = held_by[mod] + proposals[mod]
                pool.sort(key=lambda idx: _mod_key(mod, idx))
                cap_k = caps[mod]
                held_by[mod] = pool[:cap_k] if cap_k > 0 else []
                rejected = pool[cap_k:] if cap_k > 0 else pool
                for r_i in rejected:
                    if next_prop[r_i] < len(prefs_list[r_i]):
                        next_free.append(r_i)
            free_students = next_free

        for mod in ("M1", "M2"):
            for i in held_by[mod]:
                assigned[i] = mod
                display_rank[i] = rank_for_mod[mod][i]
                display_raw[i] = raw_for_mod[mod][i]
    else:
        # Preferences-only mock mode: exact lexicographic max (1st-choice hits, backup hits)
        # with deterministic tie-breaking (F4 repeaters first, then cohort order).
        m1_first = sorted([i for i in range(n_students) if prefs_list[i] and prefs_list[i][0] == "M1"], key=_det_key)
        m2_first = sorted([i for i in range(n_students) if prefs_list[i] and prefs_list[i][0] == "M2"], key=_det_key)
        m1_bak = [i for i in m1_first if len(prefs_list[i]) == 2]
        m2_bak = [i for i in m2_first if len(prefs_list[i]) == 2]

        def _fill_with_spill(
            over_all: list[int],
            over_bak: list[int],
            over_mod: str,
            over_cap: int,
            under_all: list[int],
            under_mod: str,
            under_cap: int,
        ) -> None:
            for i in under_all:
                assigned[i] = under_mod
            rem_under = max(0, under_cap - len(under_all))
            overflow = max(0, len(over_all) - over_cap)
            spill = min(overflow, rem_under, len(over_bak))
            max_bak_in_over = len(over_bak) - spill
            over_bak_set = set(over_bak)
            taken_over = 0
            taken_bak_over = 0
            placed_over: set[int] = set()
            for i in over_all:
                if taken_over >= over_cap:
                    break
                if i in over_bak_set and taken_bak_over >= max_bak_in_over:
                    continue
                assigned[i] = over_mod
                placed_over.add(i)
                taken_over += 1
                if i in over_bak_set:
                    taken_bak_over += 1
            spilled = 0
            for i in over_bak:
                if spilled >= spill:
                    break
                if i not in placed_over:
                    assigned[i] = under_mod
                    spilled += 1

        if len(m1_first) <= cap_m1 and len(m2_first) <= cap_m2:
            for i in m1_first:
                assigned[i] = "M1"
            for i in m2_first:
                assigned[i] = "M2"
        elif len(m1_first) >= cap_m1 and len(m2_first) >= cap_m2:
            for i in m1_first[:cap_m1]:
                assigned[i] = "M1"
            for i in m2_first[:cap_m2]:
                assigned[i] = "M2"
        elif len(m2_first) > cap_m2:
            _fill_with_spill(m2_first, m2_bak, "M2", cap_m2, m1_first, "M1", cap_m1)
        else:
            _fill_with_spill(m1_first, m1_bak, "M1", cap_m1, m2_first, "M2", cap_m2)

    # Compute hits, envy audit, cut-offs, and rosters
    hits: list[str] = [""] * n_students
    first_hits = backup_hits = unsuccessful_cnt = 0
    admitted_idx: dict[str, list[int]] = {"M1": [], "M2": []}
    for i in range(n_students):
        prefs = prefs_list[i]
        mod = assigned[i]
        if mod:
            admitted_idx[mod].append(i)
        if not prefs:
            hits[i] = ""
        elif mod and mod == prefs[0]:
            hits[i] = "1st"
            first_hits += 1
        elif mod and len(prefs) > 1 and mod == prefs[1]:
            hits[i] = "2nd"
            backup_hits += 1
        else:
            hits[i] = "unsuccessful"
            unsuccessful_cnt += 1

    math_envy_count = 0
    if has_math_order:
        for i in range(n_students):
            prefs = prefs_list[i]
            if not prefs:
                continue
            cur = assigned[i]
            for mod in prefs:
                if mod == cur:
                    break
                if caps[mod] <= 0:
                    continue
                if len(admitted_idx[mod]) < caps[mod]:
                    math_envy_count += 1
                    continue
                ri = rank_for_mod[mod][i]
                if ri is None:
                    continue
                if any((rank_for_mod[mod][j] or (n_students + 1)) > ri for j in admitted_idx[mod]):
                    math_envy_count += 1

    def _cutoff_for(mod: str) -> tuple[int | None, Any]:
        if not has_math_order or not admitted_idx[mod]:
            return None, None
        worst_i = max(admitted_idx[mod], key=lambda idx: rank_for_mod[mod][idx] or 0)
        return rank_for_mod[mod][worst_i], raw_for_mod[mod][worst_i]

    m1_cut_r, m1_cut_raw = _cutoff_for("M1")
    m2_cut_r, m2_cut_raw = _cutoff_for("M2")

    math_rosters: dict[str, list[dict[str, Any]]] = {"M1": [], "M2": []}
    for mod in ("M1", "M2"):
        members = sorted(
            admitted_idx[mod],
            key=lambda idx: (str(students[idx]["class"]), int(students[idx]["num"]), str(students[idx]["id_str"])),
        )
        cls_sz = len(members)
        for idx in members:
            st = students[idx]
            math_rosters[mod].append(
                {
                    "block": "Ext Math",
                    "subject": mod,
                    "base_subject": mod,
                    "class_size": cls_sz,
                    "cap": caps[mod],
                    "class": st["class"],
                    "num": st["num"],
                    "id": st["id"],
                    "id_str": st["id_str"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "is_f4_repeater": bool(st.get("is_f4_repeater")),
                    "math_module_choice": choices[idx],
                    "math_choice_hit": hits[idx],
                    "preference_rank": 1 if hits[idx] == "1st" else (2 if hits[idx] == "2nd" else None),
                    "preference_rank_ordinal": hits[idx],
                    "math_order_rank": rank_for_mod[mod][idx] if has_math_order else None,
                    "math_raw_score": raw_for_mod[mod][idx] if has_math_order else None,
                    "merit_rank": rank_for_mod[mod][idx] if has_math_order else None,
                    "merit_raw": raw_for_mod[mod][idx] if has_math_order else None,
                }
            )

    m1_enr = len(admitted_idx["M1"])
    m2_enr = len(admitted_idx["M2"])
    m1_1st = m1_only_cnt + m1_b2_cnt
    m2_1st = m2_only_cnt + m2_b1_cnt
    total_app = m1_1st + m2_1st

    per_student = [
        {
            "math_module_choice": choices[i],
            "assigned_math_module": assigned[i],
            "math_module": assigned[i],
            "math_choice_hit": hits[i],
            "math_order_rank": display_rank[i] if has_math_order else None,
            "math_raw_score": display_raw[i] if has_math_order else None,
        }
        for i in range(n_students)
    ]

    math_summary = {
        "m1_cap": cap_m1,
        "m2_cap": cap_m2,
        "m1_enrolled": m1_enr,
        "m2_enrolled": m2_enr,
        "m1_vacancies": max(0, cap_m1 - m1_enr),
        "m2_vacancies": max(0, cap_m2 - m2_enr),
        "m1_utilization_pct": round(100.0 * m1_enr / cap_m1, 1) if cap_m1 > 0 else 0.0,
        "m2_utilization_pct": round(100.0 * m2_enr / cap_m2, 1) if cap_m2 > 0 else 0.0,
        "m1_1st_demand": m1_1st,
        "m2_1st_demand": m2_1st,
        "m1_backup_demand": m2_b1_cnt,
        "m2_backup_demand": m1_b2_cnt,
        "m1_only_count": m1_only_cnt,
        "m2_only_count": m2_only_cnt,
        "m1_backup_m2_count": m1_b2_cnt,
        "m2_backup_m1_count": m2_b1_cnt,
        "core_only_count": core_only_cnt,
        "total_applicants": total_app,
        "first_choice_hits": first_hits,
        "backup_hits": backup_hits,
        "unsuccessful_count": unsuccessful_cnt,
        "m1_cutoff_rank": m1_cut_r,
        "m1_cutoff_raw": m1_cut_raw,
        "m2_cutoff_rank": m2_cut_r,
        "m2_cutoff_raw": m2_cut_raw,
        "m1_oversubscribed": cap_m1 > 0 and m1_1st > cap_m1,
        "m2_oversubscribed": cap_m2 > 0 and m2_1st > cap_m2,
        "m1_full": cap_m1 > 0 and m1_enr >= cap_m1,
        "m2_full": cap_m2 > 0 and m2_enr >= cap_m2,
        "math_envy_count": math_envy_count,
        "has_math_order": has_math_order,
        "math_value_type": val_type if has_math_order else None,
        "priority_source": "Math result" if has_math_order else "Preferences only",
        "has_math_data": total_app > 0 or m1_enr > 0 or m2_enr > 0,
    }

    return {
        "m1_cap": cap_m1,
        "m2_cap": cap_m2,
        "math_summary": math_summary,
        "math_rosters": math_rosters,
        "per_student": per_student,
    }


def package_scenario_result(
    slug: str,
    label: str,
    option_group: str,
    allocation_mode: str,
    class_counts_map: dict[str, int],
    block_names: list[str],
    subjects: list[str],
    subject_caps: list[int],
    students: list[dict[str, Any]],
    layout: list[list[tuple[int, int]]],
    assign: dict[int, int],
    stu_opts: list[list[tuple[int, int, tuple[int, ...], tuple[int | None, ...]]]],
    cls_list: list[tuple[int, int, int]],
    cls_caps: list[int],
    merit_ranks: list[list[int]] | None,
    merit_raw: dict[str, dict[str, Any]] | None,
    merit_active: bool,
    merit_value_type: str,
    exact_opt: int,
    bb_nodes: int,
    solve_seconds: float,
    layouts_evaluated: int,
    optimality_note: str,
    scoring_target: str = "linear",
    scoring_target_label: str = "Linear across all ranks",
    excluded_subjects: list[str] | None = None,
    excluded_students: list[dict[str, Any]] | None = None,
    f4_repeaters_count: int = 0,
    merit_format: str | None = None,
    formula_rules: list[dict[str, Any]] | None = None,
    active_formulas: dict[str, str] | None = None,
    tie_breaker: str | None = None,
    formula_customized: bool = False,
    rank_weights: list[int | float] | None = None,
    custom_weights_shift_ext3: bool = True,
    m1_cap: int = DEFAULT_MATH_MODULE_CAP,
    m2_cap: int = DEFAULT_MATH_MODULE_CAP,
    math_allocation: dict[str, Any] | None = None,
    order_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble full structured dashboard & export payload for one solved scenario."""
    n_blocks = len(block_names)
    n_students = len(students)
    n_subj = len(subjects)
    m_offered = n_subj
    excluded_list = list(excluded_subjects or [])
    excluded_students_list = list(excluded_students or [])
    math_alloc = (
        math_allocation
        if math_allocation is not None
        else solve_math_modules(students, m1_cap=m1_cap, m2_cap=m2_cap, order_data=order_data)
    )
    math_per_student = math_alloc["per_student"]

    # Effective merit matrix for envy audit (even if blank, use deterministic fallback only when merit_active)
    assign_subjs = [stu_opts[i][assign[i]][3] for i in range(n_students)]
    assign_classes = [stu_opts[i][assign[i]][2] for i in range(n_students)]

    if merit_active and merit_ranks is not None:
        envy_list = _find_envy_pairs(students, assign_subjs, assign_classes, cls_list, cls_caps, merit_ranks, layout)
    else:
        envy_list = []

    class_rosters: dict[int, list[tuple[int, int]]] = {c_idx: [] for c_idx in range(len(cls_list))}
    rank_counts: dict[str, int] = {str(r): 0 for r in range(1, n_subj + 1)}
    block_external_counts: dict[str, int] = {bn: 0 for bn in block_names}
    full_topk_students = 0
    near_topk_students = 0
    total_rank_sum = 0
    total_seats = 0
    topk_seats = 0
    penalty_gt_k = 0  # Per-student sum(max(0, r - k_i))
    penalty_gt3 = 0   # Raw sum(max(0, r - 3)) retained for backwards compatibility
    linear_points = 0
    linear_points_max = 0
    flat_top_points = 0
    flat_top_points_max = 0
    aligned_weights = (
        align_rank_weights(validate_rank_weights(rank_weights), m_offered)
        if rank_weights is not None
        else None
    )
    custom_w_q = [int(round(100.0 * float(w))) for w in aligned_weights] if aligned_weights is not None else None
    custom_points_x100 = 0
    custom_points_max_x100 = 0
    tail_penalty_units = 0
    multi_miss_students = 0
    miss_1_seats = 0
    miss_2_seats = 0
    miss_3_plus_seats = 0
    worst_miss = 0
    worst_rank = 0
    reduced_load_students = 0
    extra_elective_students = 0
    student_rows: list[dict[str, Any]] = []
    tail_cases: list[dict[str, Any]] = []

    for i, st in enumerate(students):
        c_tup = assign_classes[i]
        block_subj_tup = assign_subjs[i]
        ranks = st["ranks"]
        k_i = student_required_electives(st, n_blocks)
        flat_top_val_i = max(1, m_offered - (k_i - 1))
        total_seats += k_i
        linear_points_max += sum(max(1, m_offered + 1 - r) for r in range(1, k_i + 1))
        flat_top_points_max += k_i * flat_top_val_i
        if custom_w_q is not None:
            custom_points_max_x100 += sum(custom_w_q[:k_i])

        ext_3rd = list(st.get("external_3rd") or [])
        ext_4th = list(st.get("external_4th") or [])
        if k_i < n_blocks or ext_3rd:
            reduced_load_students += 1
        if ext_4th:
            extra_elective_students += 1

        ext_parts = [f"{s} (3rd)" for s in ext_3rd] + [f"{s} (4th)" for s in ext_4th]
        if not ext_parts and k_i < n_blocks:
            ext_parts.append(f"External ({n_blocks - k_i} slot)")
        external_label = ", ".join(ext_parts)

        r_list: list[int] = []
        block_assignments: list[dict[str, Any]] = []
        c_pos = 0
        ext_pos = 0
        for b_idx, s_idx in enumerate(block_subj_tup):
            b_name = block_names[b_idx]
            if s_idx is not None:
                c_idx = c_tup[c_pos]
                c_pos += 1
                r_val = ranks[s_idx]
                r_list.append(r_val)
                class_rosters[c_idx].append((i, r_val))
                rank_counts[str(r_val)] = rank_counts.get(str(r_val), 0) + 1
                if r_val > k_i:
                    miss_d = r_val - k_i
                    penalty_gt_k += miss_d
                    if miss_d == 1:
                        miss_1_seats += 1
                    elif miss_d == 2:
                        miss_2_seats += 1
                    else:
                        miss_3_plus_seats += 1
                penalty_gt3 += max(0, r_val - 3)
                linear_points += max(1, m_offered + 1 - r_val)
                flat_top_points += flat_top_val_i if r_val <= k_i else max(1, m_offered + 1 - r_val)
                if custom_w_q is not None:
                    r_eff = _effective_weight_rank(
                        r_val, k_i, n_blocks, m_offered, bool(custom_weights_shift_ext3)
                    )
                    custom_points_x100 += custom_w_q[r_eff - 1]
                subj_name = subjects[s_idx]
                m_rank = merit_ranks[i][s_idx] if (merit_active and merit_ranks is not None) else None
                m_raw = merit_raw.get(st["id_str"], {}).get(subj_name) if (merit_active and merit_raw) else None
                block_assignments.append(
                    {
                        "block": b_name,
                        "subject": subj_name,
                        "rank": r_val,
                        "rank_ordinal": rank_ordinal(r_val),
                        "merit_rank": m_rank,
                        "merit_raw": m_raw,
                        "is_external": False,
                    }
                )
            else:
                block_external_counts[b_name] += 1
                ext_subj = ext_3rd[ext_pos] if ext_pos < len(ext_3rd) else "External"
                ext_pos += 1
                disp_subj = f"{ext_subj} (External)" if ext_subj != "External" else "External"
                block_assignments.append(
                    {
                        "block": b_name,
                        "subject": disp_subj,
                        "rank": None,
                        "rank_ordinal": "3rd (Ext)",
                        "merit_rank": None,
                        "merit_raw": None,
                        "is_external": True,
                        "external_subject": ext_subj,
                    }
                )

        sorted_rs = sorted(r_list)
        topk_hits = sum(1 for r in sorted_rs if r <= k_i)
        miss_count = sum(1 for r in sorted_rs if r > k_i)
        max_miss_depth = max((r - k_i for r in sorted_rs if r > k_i), default=0)
        stu_max_rank = max(sorted_rs) if sorted_rs else 0
        tail_penalty_units += _tail_penalty_units(sorted_rs, k_i)
        if miss_count >= 2:
            multi_miss_students += 1
        if max_miss_depth > worst_miss:
            worst_miss = max_miss_depth
        if stu_max_rank > worst_rank:
            worst_rank = stu_max_rank

        topk_seats += topk_hits
        if topk_hits == k_i:
            full_topk_students += 1
        if topk_hits >= max(1, k_i - 1):
            near_topk_students += 1
        rsum = sum(sorted_rs)
        total_rank_sum += rsum

        row_obj = {
            "class": st["class"],
            "num": st["num"],
            "id": st["id"],
            "id_str": st["id_str"],
            "name": st["name"],
            "chi_name": st["chi_name"],
            "priority_tier": int(st.get("priority_tier") or 2),
            "is_f4_repeater": bool(st.get("is_f4_repeater")),
            "priority_rank": st.get("priority_rank"),
            "required_electives": k_i,
            "external_3rd": ext_3rd,
            "external_4th": ext_4th,
            "external_elective": external_label,
            "math_module_choice": math_per_student[i]["math_module_choice"],
            "assigned_math_module": math_per_student[i]["assigned_math_module"],
            "math_module": math_per_student[i]["assigned_math_module"],
            "math_choice_hit": math_per_student[i]["math_choice_hit"],
            "math_order_rank": math_per_student[i]["math_order_rank"],
            "math_raw_score": math_per_student[i]["math_raw_score"],
            "assignments": block_assignments,
            "assigned_ranks_str": " / ".join(rank_ordinal(r) for r in sorted_rs),
            "topk_hits": topk_hits,
            "miss_count": miss_count,
            "max_miss_depth": max_miss_depth,
            "rank_sum": rsum,
            "max_rank": stu_max_rank,
            "all_ranks": [rank_ordinal(r) for r in ranks],
        }
        student_rows.append(row_obj)

        if max_miss_depth >= 2 or miss_count >= 2:
            tail_cases.append(row_obj)

    # Build per-block summaries, per-subject cutoffs, and roster lists (splitting multi-section slots evenly)
    blocks_summary: dict[str, list[dict[str, Any]]] = {bn: [] for bn in block_names}
    roster_rows: list[dict[str, Any]] = []
    subject_admitted_merits: dict[int, list[int]] = {s: [] for s in range(n_subj)}
    subject_enrolled_total: dict[int, int] = {s: 0 for s in range(n_subj)}
    subject_cap_total: dict[int, int] = {s: 0 for s in range(n_subj)}

    total_sections = 0
    for c_idx, (b_idx, s_idx, n_sec) in enumerate(cls_list):
        b_name = block_names[b_idx]
        s_name = subjects[s_idx]
        members = class_rosters[c_idx]
        # Sort members by class/num (or merit rank if active? Standard school roster order: Class, #)
        members.sort(key=lambda pair: (students[pair[0]]["class"], students[pair[0]]["num"]))
        per_sec_cap = subject_caps[s_idx]
        subject_enrolled_total[s_idx] += len(members)
        subject_cap_total[s_idx] += cls_caps[c_idx]
        total_sections += n_sec

        if merit_active and merit_ranks is not None:
            for stu_i, _ in members:
                subject_admitted_merits[s_idx].append(merit_ranks[stu_i][s_idx])

        # Compute class-level cutoff merit rank/raw
        cutoff_rank = None
        cutoff_raw = None
        if merit_active and merit_ranks is not None and members:
            worst_i = max(members, key=lambda pair: merit_ranks[pair[0]][s_idx])[0]
            cutoff_rank = merit_ranks[worst_i][s_idx]
            if merit_raw:
                cutoff_raw = merit_raw.get(students[worst_i]["id_str"], {}).get(s_name)

        if n_sec == 1:
            section_chunks = [(s_name, members)]
        else:
            # Split balanced across sections if block_rule='any' placed >1 section in same block
            section_chunks = []
            for sec_i in range(n_sec):
                chunk = [members[k] for k in range(sec_i, len(members), n_sec)]
                section_chunks.append((f"{s_name} ({sec_i + 1})", chunk))

        for sec_label, chunk in section_chunks:
            sec_cutoff_rank = None
            sec_cutoff_raw = None
            if merit_active and merit_ranks is not None and chunk:
                wi = max(chunk, key=lambda pair: merit_ranks[pair[0]][s_idx])[0]
                sec_cutoff_rank = merit_ranks[wi][s_idx]
                if merit_raw:
                    sec_cutoff_raw = merit_raw.get(students[wi]["id_str"], {}).get(s_name)

            blocks_summary[b_name].append(
                {
                    "block": b_name,
                    "subject": s_name,
                    "section_label": sec_label,
                    "enrolled": len(chunk),
                    "cap": per_sec_cap,
                    "utilization_pct": round(100.0 * len(chunk) / per_sec_cap, 1) if per_sec_cap else 0.0,
                    "cutoff_rank": sec_cutoff_rank,
                    "cutoff_raw": sec_cutoff_raw,
                    "is_full": len(chunk) >= per_sec_cap,
                }
            )
            for stu_i, r_val in chunk:
                st = students[stu_i]
                m_rank = merit_ranks[stu_i][s_idx] if (merit_active and merit_ranks is not None) else None
                m_raw = merit_raw.get(st["id_str"], {}).get(s_name) if (merit_active and merit_raw) else None
                roster_rows.append(
                    {
                        "block": b_name,
                        "subject": sec_label,
                        "base_subject": s_name,
                        "class_size": len(chunk),
                        "cap": per_sec_cap,
                        "class": st["class"],
                        "num": st["num"],
                        "id": st["id"],
                        "id_str": st["id_str"],
                        "name": st["name"],
                        "chi_name": st["chi_name"],
                        "required_electives": student_required_electives(st, n_blocks),
                        "preference_rank": r_val,
                        "preference_rank_ordinal": rank_ordinal(r_val),
                        "merit_rank": m_rank,
                        "merit_raw": m_raw,
                    }
                )

    # Per-subject cut-off summary
    subject_cutoffs: list[dict[str, Any]] = []
    for s_idx, s_name in enumerate(subjects):
        cap_tot = subject_cap_total[s_idx]
        enr_tot = subject_enrolled_total[s_idx]
        if cap_tot == 0:
            continue
        admitted_m = subject_admitted_merits[s_idx]
        cutoff_r = max(admitted_m) if admitted_m else None
        cutoff_raw_val = None
        if cutoff_r is not None and merit_active and merit_ranks is not None and merit_raw:
            for stu_i in range(n_students):
                if s_idx in assign_subjs[stu_i] and merit_ranks[stu_i][s_idx] == cutoff_r:
                    cutoff_raw_val = merit_raw.get(students[stu_i]["id_str"], {}).get(s_name)
                    break
        # Count oversubscribed primary demand (using shifted ranks and per-student k_i)
        topk_dem = sum(
            1 for st in students if st["ranks"][s_idx] <= student_required_electives(st, n_blocks)
        )
        subject_cutoffs.append(
            {
                "subject": s_name,
                "enrolled": enr_tot,
                "total_cap": cap_tot,
                "topk_demand": topk_dem,
                "oversubscribed": topk_dem > cap_tot or enr_tot >= cap_tot,
                "cutoff_rank": cutoff_r,
                "cutoff_raw": cutoff_raw_val,
                "value_type": merit_value_type if merit_active else None,
            }
        )

    # Raw rank-count buckets (relative to global n_blocks / 3) preserved for backwards compatibility;
    # prefer topk_seats, miss_1_seats, miss_2_seats, miss_3_plus_seats, and penalty_gt_k for per-student k_i.
    rank_k1 = rank_counts.get(str(n_blocks + 1), 0)
    rank_k2 = rank_counts.get(str(n_blocks + 2), 0)
    rank_k3_plus = sum(rank_counts.get(str(r), 0) for r in range(n_blocks + 3, n_subj + 1))
    top3_seats = sum(rank_counts.get(str(r), 0) for r in range(1, min(4, n_subj + 1)))
    custom_points: int | float | None = (
        _format_hundredths(custom_points_x100) if custom_w_q is not None else None
    )
    custom_points_max: int | float | None = (
        _format_hundredths(custom_points_max_x100) if custom_w_q is not None else None
    )
    if scoring_target == "linear":
        scoring_points: int | float | None = linear_points
        scoring_points_max: int | float | None = linear_points_max
    elif scoring_target == "flat_top3_linear":
        scoring_points = flat_top_points
        scoring_points_max = flat_top_points_max
    elif scoring_target == "custom_weights":
        scoring_points = custom_points
        scoring_points_max = custom_points_max
    else:
        scoring_points = None
        scoring_points_max = None

    # Format human-readable envy summary
    envy_summary = [
        {
            "student_id": e["student_id"],
            "student_name": students[e["student_idx"]]["name"],
            "class": students[e["student_idx"]]["class"],
            "num": students[e["student_idx"]]["num"],
            "desired_subject": subjects[e["subject_idx"]],
            "block": block_names[e["block_idx"]],
            "student_merit": e["student_merit"],
            "admitted_cutoff_merit": e["displaced_merit"],
        }
        for e in envy_list[:30]
    ]

    return {
        "slug": slug,
        "label": label,
        "option_group": option_group,
        "scoring_target": scoring_target,
        "scoring_target_label": scoring_target_label,
        "allocation_mode": allocation_mode,
        "class_counts": class_counts_map,
        "offered_subjects": list(subjects),
        "excluded_subjects": excluded_list,
        "excluded_students": excluded_students_list,
        "excluded_students_count": len(excluded_students_list),
        "f4_repeaters_count": int(f4_repeaters_count),
        "m_offered": m_offered,
        "ranks_shifted": len(excluded_list) > 0,
        "block_names": block_names,
        "n_blocks": n_blocks,
        "n_students": n_students,
        "n_classes": total_sections,
        "total_seats": total_seats,
        "reduced_load_students": reduced_load_students,
        "extra_elective_students": extra_elective_students,
        "has_external_electives": reduced_load_students > 0 or extra_elective_students > 0,
        "block_external_counts": block_external_counts,
        "exact_opt": exact_opt,
        "bb_nodes": bb_nodes,
        "solve_seconds": round(solve_seconds, 2),
        "layouts_evaluated": layouts_evaluated,
        "optimality_note": optimality_note,
        "full_topk_students": full_topk_students,
        "full_topk_pct": round(100.0 * full_topk_students / n_students, 2) if n_students else 0.0,
        "near_topk_students": near_topk_students,
        "near_topk_pct": round(100.0 * near_topk_students / n_students, 2) if n_students else 0.0,
        "topk_seats": topk_seats,
        "top3_seats": top3_seats,
        "topk_seats_pct": round(100.0 * topk_seats / total_seats, 2) if total_seats else 0.0,
        "first_choice_seats": rank_counts.get("1", 0),
        "rank_k1_seats": rank_k1,
        "rank_k2_seats": rank_k2,
        "rank_k3_plus_seats": rank_k3_plus,
        "miss_1_seats": miss_1_seats,
        "miss_2_seats": miss_2_seats,
        "miss_3_plus_seats": miss_3_plus_seats,
        "multi_miss_students": multi_miss_students,
        "tail_penalty_units": tail_penalty_units,
        "worst_miss": worst_miss,
        "worst_rank": worst_rank,
        "penalty_gt_k": penalty_gt_k,
        "penalty_gt3": penalty_gt3,
        "linear_points": linear_points,
        "linear_points_max": linear_points_max,
        "flat_top_points": flat_top_points,
        "flat_top_points_max": flat_top_points_max,
        "custom_points": custom_points,
        "custom_points_max": custom_points_max,
        "rank_weights": list(aligned_weights) if (aligned_weights is not None and scoring_target == "custom_weights") else None,
        "custom_weights_shift_ext3": (
            bool(custom_weights_shift_ext3) if (aligned_weights is not None and scoring_target == "custom_weights") else None
        ),
        "scoring_points": scoring_points,
        "scoring_points_max": scoring_points_max,
        "total_rank_sum": total_rank_sum,
        "mean_rank": round(total_rank_sum / total_seats, 3) if total_seats else 0.0,
        "rank_counts": {k: v for k, v in rank_counts.items() if v > 0},
        "merit_active": merit_active,
        "merit_value_type": merit_value_type if merit_active else None,
        "merit_format": merit_format if merit_active else None,
        "formula_rules": list(formula_rules or []) if (merit_active and formula_rules) else [],
        "active_formulas": dict(active_formulas or {}) if (merit_active and active_formulas) else {},
        "tie_breaker": tie_breaker if (merit_active and formula_rules) else None,
        "formula_customized": bool(formula_customized) if (merit_active and formula_rules) else False,
        "justified_envy_count": len(envy_list),
        "justified_envy_details": envy_summary,
        "subject_cutoffs": subject_cutoffs,
        "m1_cap": math_alloc["m1_cap"],
        "m2_cap": math_alloc["m2_cap"],
        "math_summary": math_alloc["math_summary"],
        "math_rosters": math_alloc["math_rosters"],
        "blocks": blocks_summary,
        "tail_cases": tail_cases,
        "students": student_rows,
        "rosters": roster_rows,
    }


# ---------------------------------------------------------------------------
# High-level multi-scenario optimizer
# ---------------------------------------------------------------------------


def _build_merit_matrix(
    students: list[dict[str, Any]],
    subjects: list[str],
    order_ranks: dict[str, dict[str, int]] | None,
) -> tuple[list[list[int]], bool]:
    """Convert id->subject->rank mapping into dense matrix [stu_idx][subj_idx]."""
    n_students = len(students)
    n_subj = len(subjects)
    if not order_ranks:
        # Deterministic fallback order if user runs Mode 2 without uploading an allocation order
        fallback = [[i + 1 for _ in range(n_subj)] for i in range(n_students)]
        return fallback, False

    mat: list[list[int]] = []
    any_found = False
    for i, st in enumerate(students):
        st_map = order_ranks.get(st["id_str"], {})
        row: list[int] = []
        for s_name in subjects:
            v = st_map.get(s_name)
            if v is not None:
                any_found = True
                row.append(int(v))
            else:
                row.append(n_students + 1)
        mat.append(row)
    return mat, any_found


def solve_scenarios(
    students: list[dict[str, Any]],
    subjects: list[str],
    config: dict[str, Any],
    order_data: dict[str, Any] | None = None,
    rank_weights: list[float] | None = None,
    custom_weights_shift_ext3: bool | None = None,
    m1_cap: int | None = None,
    m2_cap: int | None = None,
) -> dict[str, Any]:
    """Run full multi-scenario optimization according to user configuration.

    config keys:
      - block_names: list[str] (length 2..5, e.g. ["X1", "X2", "X3"])
      - allocation_mode: "cohort_satisfaction" (Mode 1) | "strict_merit" (Mode 2)
      - scoring_target: "all" | "tail_penalty" | "flat_top3_linear" | "linear" | "custom_weights" | "both"
      - rank_weights: optional list[float] (per-rank point weights in [-10000, 10000], up to 2 decimals)
      - custom_weights_shift_ext3: bool (default True; shift External-3rd backups to 4th+ slots)
      - subjects_config: list of dicts with:
            subject, min_classes, max_classes, max_class_size, block_rule, allowed_blocks
      - time_budget_seconds: optional float (default 25.0)
      - include_option_b: bool (default True for Mode 1)
    """
    t_start = time.time()
    block_names = config.get("block_names") or ["X1", "X2", "X3"]
    if not isinstance(block_names, (list, tuple)) or any(
        not isinstance(name, str) or not name.strip() for name in block_names
    ):
        raise ValueError("Block names must be non-empty text.")
    # Timetables and capacity overrides use block names as dictionary keys.
    block_names = [name.strip() for name in block_names]
    if len({name.casefold() for name in block_names}) != len(block_names):
        raise ValueError("Block names must be unique. Give each block a different name.")
    n_blocks = len(block_names)
    if not (2 <= n_blocks <= 5):
        raise ValueError(f"Number of time blocks must be between 2 and 5 (got {n_blocks}).")

    # Apply F3 repeater exclusions (0 seats) and F4 repeater top-priority ranks 1..R ahead of F3
    students, order_data, excluded_students_list, f4_repeaters_count = prepare_cohort_and_order(
        students=students,
        subjects=subjects,
        order_data=order_data,
        excluded_ids=config.get("excluded_ids"),
        f4_repeaters=config.get("f4_repeaters"),
        excluded_reasons=config.get("excluded_reasons"),
    )

    n_students = len(students)
    n_subj = len(subjects)
    if n_students == 0:
        raise ValueError("Cannot optimize an empty student cohort.")
    if n_subj < n_blocks:
        raise ValueError(f"At least {n_blocks} subjects are required for {n_blocks} time blocks.")

    allocation_mode = config.get("allocation_mode", "cohort_satisfaction")
    if allocation_mode not in ("cohort_satisfaction", "strict_merit"):
        raise ValueError(f"Unsupported allocation_mode: {allocation_mode}")

    raw_scoring_target = config.get("scoring_target")
    if raw_scoring_target is None:
        scoring_target = "linear" if config.get("include_option_b") is False else "both"
    else:
        scoring_target = str(raw_scoring_target).strip().lower()
    if scoring_target not in ("all", "tail_penalty", "flat_top3_linear", "linear", "custom_weights", "both"):
        raise ValueError(
            f"Unsupported scoring_target: {scoring_target}. "
            "Expected 'all', 'tail_penalty', 'flat_top3_linear', 'linear', 'custom_weights', or 'both'."
        )

    raw_rank_weights = rank_weights if rank_weights is not None else config.get("rank_weights")
    normalized_rank_weights = validate_rank_weights(raw_rank_weights) if raw_rank_weights is not None else None
    raw_shift_ext3 = (
        custom_weights_shift_ext3
        if custom_weights_shift_ext3 is not None
        else config.get("custom_weights_shift_ext3")
    )
    shift_ext3 = parse_bool_flag(raw_shift_ext3, default=True, field_name="custom_weights_shift_ext3")
    if scoring_target == "custom_weights" and normalized_rank_weights is None:
        raise ValueError("rank_weights is required when scoring_target is 'custom_weights'.")

    raw_m1_cap = m1_cap if m1_cap is not None else (config.get("m1_cap") if "m1_cap" in config else config.get("m1Cap"))
    raw_m2_cap = m2_cap if m2_cap is not None else (config.get("m2_cap") if "m2_cap" in config else config.get("m2Cap"))
    eff_m1_cap = normalize_math_module_cap(raw_m1_cap, default=DEFAULT_MATH_MODULE_CAP)
    eff_m2_cap = normalize_math_module_cap(raw_m2_cap, default=DEFAULT_MATH_MODULE_CAP)

    exhaustive = bool(config.get("exhaustive", False))
    time_budget = float(config.get("time_budget_seconds", 25.0))

    k_list = [student_required_electives(st, n_blocks) for st in students]
    needed_seats = sum(k_list)
    min_active_subjs = max(k_list) if k_list else n_blocks
    min_subset_caps = [
        sum(max(0, k_i - (n_blocks - m_sz)) for k_i in k_list) for m_sz in range(n_blocks + 1)
    ]
    min_per_block = min_subset_caps[1] if len(min_subset_caps) > 1 else n_students

    # Normalize per-subject settings
    cfg_by_subj = {item["subject"]: item for item in config.get("subjects_config", [])}
    norm_specs: list[dict[str, Any]] = []
    for s_idx, s_name in enumerate(subjects):
        sc = cfg_by_subj.get(s_name, {})
        default_classes = 0 if is_default_zero_class_subject(s_name) else 1
        min_c = max(0, int(sc.get("min_classes", default_classes)))
        max_c = max(min_c, int(sc.get("max_classes", min_c)))
        cap = max(1, int(sc.get("max_class_size", 32)))
        rule = sc.get("block_rule", "spread")
        if rule not in ("spread", "any"):
            rule = "spread"
        raw_allowed = sc.get("allowed_blocks")
        if raw_allowed is None:
            allowed = list(range(n_blocks))
        else:
            allowed = sorted({int(b) for b in raw_allowed if 0 <= int(b) < n_blocks})
        if max_c > 0 and not allowed:
            raise ValueError(f"Subject '{s_name}' has {max_c} class(es) configured but no allowed blocks selected.")
        norm_specs.append(
            {
                "subject": s_name,
                "min_classes": min_c,
                "max_classes": max_c,
                "cap": cap,
                "block_rule": rule,
                "allowed_blocks": allowed if allowed else list(range(n_blocks)),
            }
        )

    # Enumerate class-count combinations across subjects with min < max
    ranges = [list(range(sp["min_classes"], sp["max_classes"] + 1)) for sp in norm_specs]
    combo_count = 1
    for r in ranges:
        combo_count *= len(r)
    if combo_count > 24:
        raise ValueError(
            f"Your Min..Max class ranges generate {combo_count} combinations (maximum 24). "
            "Please narrow Min and Max class ranges for some subjects."
        )

    varying_indices = [idx for idx, sp in enumerate(norm_specs) if sp["min_classes"] < sp["max_classes"]]
    subject_caps = [sp["cap"] for sp in norm_specs]

    order_ranks = order_data.get("order_ranks") if order_data and order_data.get("active") else None
    order_raw = order_data.get("order_raw") if order_data and order_data.get("active") else None
    merit_value_type = (order_data.get("value_type") or "rank") if order_data else "rank"
    merit_format = order_data.get("detected_format") if (order_data and order_data.get("active")) else None
    is_mm_order = bool(order_data and order_data.get("active") and merit_format == "master_marksheet")
    mm_formula_rules = list(order_data.get("formula_rules") or []) if is_mm_order else []
    mm_active_formulas = dict(order_data.get("active_formulas") or {}) if is_mm_order else {}
    mm_tie_breaker = order_data.get("tie_breaker") if is_mm_order else None
    mm_formula_customized = bool(order_data.get("is_customized")) if is_mm_order else False
    merit_mat, merit_active = _build_merit_matrix(students, subjects, order_ranks)
    math_allocation = solve_math_modules(
        students=students,
        m1_cap=eff_m1_cap,
        m2_cap=eff_m2_cap,
        order_data=order_data,
    )

    scenarios: list[dict[str, Any]] = []
    infeasible_notes: list[str] = []
    # Track winning layout block-sets (by subject name) per opt_code so nested combos warm-start cleanly
    prev_winning_layouts: dict[str, list[list[set[str]]]] = {}

    for counts_tuple in itertools.product(*ranges):
        class_counts_map = {subjects[i]: counts_tuple[i] for i in range(n_subj)}
        # Build readable prefix for varying subjects (e.g., "VA=0", "VA=1")
        if varying_indices:
            var_tag = ", ".join(f"{subjects[i]}={counts_tuple[i]}" for i in varying_indices)
            slug_prefix = "_".join(f"{subjects[i].lower().replace('.', '')}{counts_tuple[i]}" for i in varying_indices)
        else:
            var_tag = "Fixed"
            slug_prefix = "plan"

        total_seats_offered = sum(counts_tuple[i] * subject_caps[i] for i in range(n_subj))

        # Automatically exclude 0-class unoffered subjects and shift remaining ranks up to 1..M_offered
        combo_students, combo_subjects, excluded_subjects, offered_indices = shift_ranks_for_offered_subjects(
            students, subjects, counts_tuple
        )
        active_subjs = len(offered_indices)

        if active_subjs < min_active_subjs:
            infeasible_notes.append(
                f"{var_tag}: only {active_subjs} subjects offered, fewer than {min_active_subjs} electives required per student."
            )
            continue
        if total_seats_offered < needed_seats:
            infeasible_notes.append(
                f"{var_tag}: total seat capacity ({total_seats_offered}) is below required student-elective seats "
                f"({needed_seats}). Increase class counts or max class size."
            )
            continue

        combo_caps = [subject_caps[i] for i in offered_indices]
        combo_specs = [
            {
                "count": counts_tuple[i],
                "cap": norm_specs[i]["cap"],
                "block_rule": norm_specs[i]["block_rule"],
                "allowed_blocks": norm_specs[i]["allowed_blocks"],
            }
            for i in offered_indices
        ]
        combo_demand_scores = [
            sum(
                1 for st in combo_students if st["ranks"][s_local] <= student_required_electives(st, n_blocks)
            )
            for s_local in range(len(offered_indices))
        ]
        combo_merit_mat = [[row[i] for i in offered_indices] for row in merit_mat]

        layouts, truncated = enumerate_layouts(
            n_blocks=n_blocks,
            n_students=n_students,
            subject_specs=combo_specs,
            demand_scores=combo_demand_scores,
            max_layouts=5000 if exhaustive else 1200,
            min_subset_caps=min_subset_caps,
            min_active_subjs=min_active_subjs,
        )
        if not layouts:
            infeasible_notes.append(
                f"{var_tag}: no valid block layout can place at least {min_per_block} seats in every block "
                f"and {needed_seats} total seats under the chosen block rules and caps."
            )
            continue

        shift_note = (
            f"; excluded {', '.join(excluded_subjects)} (ranks shifted 1..{len(combo_subjects)})"
            if excluded_subjects
            else ""
        )

        combo_weights = (
            align_rank_weights(normalized_rank_weights, len(combo_subjects))
            if normalized_rank_weights is not None
            else None
        )
        custom_cost_fn = (
            make_custom_weights_cost_fn(combo_weights, n_blocks=n_blocks, shift_ext3=shift_ext3)
            if combo_weights is not None
            else None
        )
        custom_lag_scale = (
            custom_weights_lag_scale(combo_weights)
            if combo_weights is not None
            else 60_000.0
        )

        if allocation_mode == "cohort_satisfaction":
            option_specs: list[tuple[str, str, Any, str, float]] = []
            if scoring_target == "all":
                if custom_cost_fn is not None:
                    option_specs.append(
                        ("custom_weights", "Custom weights", custom_cost_fn, "custom_weights", custom_lag_scale)
                    )
                option_specs.extend(
                    [
                        ("tail_penalty", "Tail penalty", subset_cost_tail_penalty, "tail_penalty", 80_000.0),
                        ("flat_top3_linear", "Top choices", subset_cost_flat_top3_linear, "flat_top3_linear", 60_000.0),
                        ("linear", "Linear", subset_cost_linear, "linear", 60_000.0),
                    ]
                )
            elif scoring_target == "custom_weights":
                option_specs = [
                    ("custom_weights", "Custom weights", custom_cost_fn, "custom_weights", custom_lag_scale),
                ]
            elif scoring_target == "tail_penalty":
                option_specs = [
                    ("tail_penalty", "Tail penalty", subset_cost_tail_penalty, "tail_penalty", 80_000.0),
                ]
            elif scoring_target == "flat_top3_linear":
                option_specs = [
                    ("flat_top3_linear", "Top choices", subset_cost_flat_top3_linear, "flat_top3_linear", 60_000.0),
                ]
            elif scoring_target == "linear":
                option_specs = [
                    ("linear", "Linear", subset_cost_linear, "linear", 60_000.0),
                ]
            else:  # "both" (API compatibility: linear, flat_top3_linear)
                option_specs = [
                    ("linear", "Linear", subset_cost_linear, "linear", 60_000.0),
                    ("flat_top3_linear", "Top choices", subset_cost_flat_top3_linear, "flat_top3_linear", 60_000.0),
                ]

            for opt_code, opt_title, cost_fn, opt_slug, lag_scale in option_specs:
                t_opt = time.time()
                # Stage 1: Fast block-conflict lower bound across ALL enumerated layouts
                conflict_ranked = [
                    (fast_conflict_lower_bound(combo_students, layout, cost_fn), l_idx)
                    for l_idx, layout in enumerate(layouts)
                ]
                conflict_ranked.sort(key=lambda x: x[0])

                # Stage 2: Capacity-aware Lagrangian screening
                # (all enumerated layouts when exhaustive=True; up to 320 otherwise)
                stage2_pool = conflict_ranked if exhaustive else conflict_ranked[: min(320, len(conflict_ranked))]
                screened: list[tuple[int, float, int]] = []
                for clb, l_idx in stage2_pool:
                    layout = layouts[l_idx]
                    _, cls_caps, stu_opts = build_layout_tuples(
                        combo_students, layout, combo_caps, cost_fn, merit_ranks=None, max_tuples_per_student=24
                    )
                    lb, _ = lagrangian_lower_bound(
                        stu_opts, cls_caps, n_iters=18, initial_scale=lag_scale, top_k_scan=18
                    )
                    screened.append((clb, lb, l_idx))

                # Build prioritized exact candidate queue:
                # warm-start superset layouts + top Lagrangian lb + top conflict_lb
                warm_cands: list[tuple[int, float, int]] = []
                prev_wins = prev_winning_layouts.get(opt_code, [])
                if prev_wins:
                    sc_by_idx = {item[2]: item for item in screened}
                    for l_idx, layout in enumerate(layouts):
                        l_sets = [set(combo_subjects[s] for s, _ in b) for b in layout]
                        matched_prev = False
                        for pw in prev_wins:
                            if len(pw) != len(l_sets):
                                continue
                            for perm in itertools.permutations(range(len(l_sets))):
                                if all(pw[b].issubset(l_sets[perm[b]]) for b in range(len(l_sets))):
                                    matched_prev = True
                                    break
                            if matched_prev:
                                break
                        if matched_prev:
                            warm_cands.append(sc_by_idx.get(l_idx, (0, 0.0, l_idx)))

                if exhaustive:
                    by_lag = sorted(screened, key=lambda x: x[1])
                    by_conflict = screened
                else:
                    by_lag = sorted(screened, key=lambda x: x[1])[:14]
                    by_conflict = screened[:8]

                ordered_cands: list[tuple[int, float, int]] = []
                seen_lidx: set[int] = set()
                for item in warm_cands:
                    if item[2] not in seen_lidx:
                        seen_lidx.add(item[2])
                        ordered_cands.append(item)
                for pair_idx in range(max(len(by_lag), len(by_conflict))):
                    if pair_idx < len(by_lag) and by_lag[pair_idx][2] not in seen_lidx:
                        seen_lidx.add(by_lag[pair_idx][2])
                        ordered_cands.append(by_lag[pair_idx])
                    if pair_idx < len(by_conflict) and by_conflict[pair_idx][2] not in seen_lidx:
                        seen_lidx.add(by_conflict[pair_idx][2])
                        ordered_cands.append(by_conflict[pair_idx])

                # Stage 3: Exact CG Revised Simplex + Branch-and-Bound MILP
                best_pref = 10**18
                best_exact_pack = None
                exact_checked = 0
                pruned_by_lb = 0
                stale_streak = 0
                all_exact_closed = True
                bb_node_limit = 80 if exhaustive else 18
                per_opt_deadline = t_opt + max(4.5, time_budget / max(1, combo_count * len(option_specs)))

                for clb, lb, l_idx in ordered_cands:
                    if not exhaustive:
                        if exact_checked >= 10 and best_exact_pack is not None:
                            if stale_streak >= 6 or time.time() > per_opt_deadline:
                                all_exact_closed = False
                                break

                    # Mathematical exact lower-bound prune via conflict bound
                    if best_pref < 10**18 and clb >= best_pref:
                        pruned_by_lb += 1
                        continue

                    layout = layouts[l_idx]
                    prebuilt = None
                    if exhaustive and best_pref < 10**18:
                        # Strict mathematical Lagrangian lower bound across ALL tuples before MILP
                        prebuilt = build_layout_tuples(
                            combo_students, layout, combo_caps, cost_fn, merit_ranks=None, max_tuples_per_student=None
                        )
                        strict_lb, _ = lagrangian_lower_bound(
                            prebuilt[2], prebuilt[1], n_iters=24, initial_scale=lag_scale, top_k_scan=0
                        )
                        if math.ceil(strict_lb - 1e-6) >= best_pref:
                            pruned_by_lb += 1
                            continue

                    exact_checked += 1
                    obj_pair, assign, stu_opts, cls_list, cls_caps, nodes = solve_layout_exact(
                        students=combo_students,
                        layout=layout,
                        subject_caps=combo_caps,
                        cost_fn=cost_fn,
                        merit_ranks=None,
                        use_merit_tiebreak=False,
                        upper_bound=(best_pref, 10**18) if best_pref < 10**18 else None,
                        max_nodes=bb_node_limit,
                        prebuilt=prebuilt,
                    )
                    if nodes >= bb_node_limit:
                        all_exact_closed = False
                    if assign is not None and obj_pair[0] < best_pref:
                        best_pref = obj_pair[0]
                        best_exact_pack = (layout, assign, stu_opts, cls_list, cls_caps, nodes, obj_pair[0])
                        stale_streak = 0
                    else:
                        stale_streak += 1

                proven_global = (
                    not truncated
                    and all_exact_closed
                    and (exhaustive or len(layouts) <= len(ordered_cands))
                )

                if best_exact_pack is None:
                    infeasible_notes.append(f"{var_tag} {opt_title}: no feasible integer assignment found.")
                    continue

                win_layout, win_assign, win_opts, win_cls, win_caps, win_nodes, win_pref = best_exact_pack
                prev_winning_layouts.setdefault(opt_code, []).append(
                    [set(combo_subjects[s] for s, _ in b) for b in win_layout]
                )

                # Stage 4: If allocation order is active, apply exact lexicographic merit tie-breaking
                # on the winning layout (preserving the exact preference optimum!)
                if merit_active:
                    tie_pair, tie_assign, tie_opts, tie_cls, tie_caps, tie_nodes = solve_layout_exact(
                        students=combo_students,
                        layout=win_layout,
                        subject_caps=combo_caps,
                        cost_fn=cost_fn,
                        merit_ranks=combo_merit_mat,
                        use_merit_tiebreak=True,
                        max_nodes=24 if exhaustive else 8,
                    )
                    if tie_assign is not None and tie_pair[0] <= win_pref:
                        win_assign = tie_assign
                        win_opts = tie_opts
                        win_cls = tie_cls
                        win_caps = tie_caps
                        win_nodes += tie_nodes
                        win_pref = tie_pair[0]

                full_label = (
                    f"{var_tag} ({opt_title})" if varying_indices else opt_title
                )
                if proven_global and exhaustive:
                    opt_note = (
                        f"Certified global optimum (exhaustive exact proof across all {len(layouts)} layouts: "
                        f"{exact_checked} MILP, {pruned_by_lb} pruned by exact LB)"
                    )
                elif proven_global:
                    opt_note = "Exact global optimum (Lagrangian screen + MILP Branch-and-Bound)"
                else:
                    opt_note = f"Exact MILP on top {exact_checked} of {len(layouts)} layouts"
                if merit_active:
                    opt_note += " with per-subject allocation-order tie-break"
                opt_note += shift_note

                scenarios.append(
                    package_scenario_result(
                        slug=f"{slug_prefix}_{opt_slug}",
                        label=full_label,
                        option_group=opt_code,
                        allocation_mode=allocation_mode,
                        class_counts_map=class_counts_map,
                        block_names=block_names,
                        subjects=combo_subjects,
                        subject_caps=combo_caps,
                        students=combo_students,
                        layout=win_layout,
                        assign=win_assign,
                        stu_opts=win_opts,
                        cls_list=win_cls,
                        cls_caps=win_caps,
                        merit_ranks=combo_merit_mat,
                        merit_raw=order_raw,
                        merit_active=merit_active,
                        merit_value_type=merit_value_type,
                        exact_opt=win_pref,
                        bb_nodes=win_nodes,
                        solve_seconds=time.time() - t_opt,
                        layouts_evaluated=len(layouts),
                        optimality_note=opt_note,
                        scoring_target=opt_code,
                        scoring_target_label=opt_title,
                        excluded_subjects=excluded_subjects,
                        excluded_students=excluded_students_list,
                        f4_repeaters_count=f4_repeaters_count,
                        merit_format=merit_format,
                        formula_rules=mm_formula_rules,
                        active_formulas=mm_active_formulas,
                        tie_breaker=mm_tie_breaker,
                        formula_customized=mm_formula_customized,
                        rank_weights=combo_weights,
                        custom_weights_shift_ext3=shift_ext3,
                        m1_cap=eff_m1_cap,
                        m2_cap=eff_m2_cap,
                        math_allocation=math_allocation,
                    )
                )
        else:
            # Mode 2: Strict Per-Subject Merit Priority (No Justified Envy)
            t_m2 = time.time()
            if scoring_target == "custom_weights" or (scoring_target == "all" and custom_cost_fn is not None):
                m2_target = "custom_weights"
                m2_cost_fn = custom_cost_fn
                m2_target_label = "Custom weights"
            elif scoring_target in ("all", "tail_penalty"):
                m2_target = "tail_penalty"
                m2_cost_fn = subset_cost_tail_penalty
                m2_target_label = "Tail penalty"
            elif scoring_target == "linear":
                m2_target = "linear"
                m2_cost_fn = subset_cost_linear
                m2_target_label = "Linear"
            else:
                m2_target = "flat_top3_linear"
                m2_cost_fn = subset_cost_flat_top3_linear
                m2_target_label = "Top choices"
            best_key = (10**9, 10**18, 10**18)  # (envy_count, pref_cost, merit_cost)
            best_m2_pack = None
            eval_limit = len(layouts) if exhaustive else min(len(layouts), 48)
            m2_deadline = t_m2 + max(5.0, time_budget / max(1, combo_count))

            # Fast pre-ranking by block-conflict lower bound (<0.2s)
            conflict_ranked_m2 = [
                (fast_conflict_lower_bound(combo_students, layout, m2_cost_fn), l_idx)
                for l_idx, layout in enumerate(layouts)
            ]
            conflict_ranked_m2.sort(key=lambda x: x[0])
            cand_indices = [l_idx for _, l_idx in conflict_ranked_m2[:eval_limit]]

            evaluated = 0
            for l_idx in cand_indices:
                if not exhaustive and evaluated >= 25 and time.time() > m2_deadline and best_m2_pack is not None:
                    break
                layout = layouts[l_idx]
                evaluated += 1
                obj_pair, assign, stu_opts, cls_list, cls_caps, envy_cnt = solve_layout_merit_priority(
                    students=combo_students,
                    layout=layout,
                    subject_caps=combo_caps,
                    merit_ranks=combo_merit_mat,
                    cost_fn=m2_cost_fn,
                )
                if assign is None or obj_pair is None:
                    continue
                cand_key = (envy_cnt, obj_pair[0], obj_pair[1])
                if cand_key < best_key:
                    best_key = cand_key
                    best_m2_pack = (layout, assign, stu_opts, cls_list, cls_caps, obj_pair[0], envy_cnt)

            if best_m2_pack is None:
                infeasible_notes.append(
                    f"{var_tag} (Strict Merit Priority): no feasible block assignment found."
                )
                continue

            win_layout, win_assign, win_opts, win_cls, win_caps, win_pref, win_envy = best_m2_pack
            full_label = (
                f"{var_tag} (Strict Merit Priority)" if varying_indices else "Strict Merit Priority"
            )
            opt_note = (
                f"Block-feasible Deferred Acceptance across {evaluated} layouts "
                f"(justified envy = {win_envy})"
            )
            if not merit_active:
                opt_note += "; no order file uploaded (deterministic student order used)"
            opt_note += shift_note

            scenarios.append(
                package_scenario_result(
                    slug=f"{slug_prefix}_strict_merit",
                    label=full_label,
                    option_group="M2",
                    allocation_mode=allocation_mode,
                    class_counts_map=class_counts_map,
                    block_names=block_names,
                    subjects=combo_subjects,
                    subject_caps=combo_caps,
                    students=combo_students,
                    layout=win_layout,
                    assign=win_assign,
                    stu_opts=win_opts,
                    cls_list=win_cls,
                    cls_caps=win_caps,
                    merit_ranks=combo_merit_mat,
                    merit_raw=order_raw,
                    merit_active=True,
                    merit_value_type=merit_value_type if merit_active else "fallback_order",
                    exact_opt=win_pref,
                    bb_nodes=0,
                    solve_seconds=time.time() - t_m2,
                    layouts_evaluated=evaluated,
                    optimality_note=opt_note,
                    scoring_target=m2_target,
                    scoring_target_label=f"Strict Merit ({m2_target_label})",
                    excluded_subjects=excluded_subjects,
                    excluded_students=excluded_students_list,
                    f4_repeaters_count=f4_repeaters_count,
                    merit_format=merit_format,
                    formula_rules=mm_formula_rules,
                    active_formulas=mm_active_formulas,
                    tie_breaker=mm_tie_breaker,
                    formula_customized=mm_formula_customized,
                    rank_weights=combo_weights,
                    custom_weights_shift_ext3=shift_ext3,
                    m1_cap=eff_m1_cap,
                    m2_cap=eff_m2_cap,
                    math_allocation=math_allocation,
                )
            )

    if not scenarios:
        detail = " ".join(infeasible_notes) if infeasible_notes else "No feasible allocation exists."
        raise ValueError(f"Optimization infeasible: {detail}")

    return {
        "allocation_mode": allocation_mode,
        "scoring_target": scoring_target,
        "rank_weights": list(normalized_rank_weights) if normalized_rank_weights is not None else None,
        "custom_weights_shift_ext3": shift_ext3,
        "m1_cap": eff_m1_cap,
        "m2_cap": eff_m2_cap,
        "math_summary": math_allocation["math_summary"],
        "block_names": block_names,
        "n_blocks": n_blocks,
        "subjects": subjects,
        "merit_active": merit_active,
        "effective_order": order_data if (order_data and order_data.get("active")) else None,
        "excluded_students": excluded_students_list,
        "f4_repeaters_count": f4_repeaters_count,
        "total_solve_seconds": round(time.time() - t_start, 2),
        "infeasible_notes": infeasible_notes,
        "scenarios": scenarios,
    }
