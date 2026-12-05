"""Synthetic anonymized sample cohort generator (zero real student PII).

Generates a realistic 120-student Hong Kong secondary school S3->S4 cohort
across 4 classes (3A, 3B, 3C, 3D) and 10 elective subjects, plus a matching
synthetic per-subject mark/rank allocation order dataset for testing & demoing.
"""

from __future__ import annotations

import csv
import io
import random
from typing import Any

from .parsers import (
    ADD_EXTERNAL_3RD,
    DROP_NONE,
    baseline_from_stage1_scenario,
    parse_allocation_order,
    parse_student_choices,
    rank_ordinal,
    validate_appeals,
)

SAMPLE_SUBJECTS = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"]
SAMPLE_EXTERNAL_SUBJECTS = ["Music", "ERS", "PE"]
SAMPLE_CLASSES = ["3A", "3B", "3C", "3D"]

SURNAMES_EN = [
    "Chan", "Wong", "Lee", "Cheung", "Lau", "Lam", "Ng", "Ho", "Kwok", "Yip",
    "Tam", "Tsang", "Leung", "Cheng", "Tse", "Chow", "Lo", "Fung", "Mak", "Chiu",
]
GIVEN_EN = [
    "Ho Yin", "Tsz Hin", "Ka Hei", "Wing Chun", "Lok Tin", "Chun Hei", "Sze Chai", "Cheuk Nam",
    "Pak Him", "Yat Long", "Hau Yin", "Man Fung", "Siu Hang", "Kwan Ho", "Tsz Long", "Wing Kit",
    "Long Yin", "Cheuk Yin", "Chi Hin", "Shing Hin", "Hoi Fung", "Yik Hei", "Chun Kit", "Ka Ming",
]
SURNAMES_ZH = [
    "陳", "黃", "李", "張", "劉", "林", "吳", "何", "郭", "葉",
    "譚", "曾", "梁", "鄭", "謝", "周", "羅", "馮", "麥", "趙",
]
GIVEN_ZH = [
    "浩賢", "梓軒", "嘉熙", "永俊", "樂天", "俊熙", "思齊", "卓男",
    "柏謙", "逸朗", "厚賢", "文峰", "兆恒", "君豪", "梓朗", "永傑",
    "朗賢", "卓賢", "志軒", "承軒", "海峰", "奕熙", "俊傑", "家明",
]

# Archetype preference profiles to create realistic subject correlations & oversubscription
ARCHETYPES: list[tuple[float, list[float]]] = [
    # Pure science (Phy, Chem, Bio, ICT)
    (0.28, [9.5, 9.2, 8.2, 4.5, 2.5, 2.0, 1.8, 1.5, 5.2, 1.2]),
    # Science + Econ (Phy, Chem, Econ, ICT)
    (0.24, [8.8, 8.6, 5.0, 8.2, 4.8, 2.4, 2.0, 1.6, 4.5, 1.4]),
    # Commerce (Econ, BAFS, Geog/Chem/Bio)
    (0.20, [3.2, 5.5, 4.8, 9.4, 8.9, 5.2, 3.8, 3.0, 4.6, 2.2]),
    # Humanities (Geog, Hist, C.Hist, Econ)
    (0.16, [2.2, 2.8, 4.0, 6.2, 4.5, 8.5, 8.1, 7.8, 3.2, 3.5]),
    # Tech / Creative mix (ICT, VA, Phy, Econ)
    (0.12, [6.0, 4.8, 3.5, 6.0, 4.0, 4.2, 3.4, 2.8, 8.6, 7.2]),
]


def _pick_archetype(rng: random.Random) -> list[float]:
    u = rng.random()
    acc = 0.0
    for weight, profile in ARCHETYPES:
        acc += weight
        if u <= acc:
            return profile
    return ARCHETYPES[-1][1]


def generate_sample_csvs(seed: int = 2627, students_per_class: int = 30) -> tuple[bytes, bytes]:
    """Return (choices_csv_bytes, marks_order_csv_bytes) for a synthetic demo cohort."""
    rng = random.Random(seed)
    math_rng = random.Random(seed ^ 0x4D3132)

    choices_buf = io.StringIO()
    cw = csv.writer(choices_buf)
    cw.writerow(["Class", "#", "ID", "Name", "姓名", *SAMPLE_SUBJECTS, *SAMPLE_EXTERNAL_SUBJECTS, "Math Module"])

    order_buf = io.StringIO()
    ow = csv.writer(order_buf)
    ow.writerow(["Class", "#", "ID", "Overall", "Math", *SAMPLE_SUBJECTS])

    stu_counter = 1
    for c_idx, cls_name in enumerate(SAMPLE_CLASSES):
        for num in range(1, students_per_class + 1):
            stu_id = 260000 + stu_counter
            sn_idx = (stu_counter * 7 + c_idx * 3) % len(SURNAMES_EN)
            gn_idx = (stu_counter * 5 + c_idx * 11) % len(GIVEN_EN)
            eng_name = f"{SURNAMES_EN[sn_idx]} {GIVEN_EN[gn_idx]}"
            chi_name = f"{SURNAMES_ZH[sn_idx]}{GIVEN_ZH[gn_idx]}"

            profile = _pick_archetype(rng)
            scored = [(profile[s] + rng.gauss(0.0, 1.7), s) for s in range(len(SAMPLE_SUBJECTS))]
            scored.sort(reverse=True)
            ranks = [0] * len(SAMPLE_SUBJECTS)
            for rank_pos, (_, s_idx) in enumerate(scored, start=1):
                ranks[s_idx] = rank_pos

            # Assign a realistic small subset of external 3rd-elective and 4th-elective students
            ext_cells = ["", "", ""]  # Music, ERS, PE
            rem = stu_counter % 40
            if rem == 3:
                ext_cells[1] = "Yes, ERS as a 3rd elective"
            elif rem == 15:
                ext_cells[0] = "Yes, Music as a 3rd elective"
            elif rem == 29:
                ext_cells[2] = "Yes, PE as a 3rd elective"
            elif rem == 7:
                ext_cells[0] = "Yes, Music as a 4th elective"
            elif rem == 21:
                ext_cells[1] = "Yes, ERS as a 4th elective"
            elif rem == 35:
                ext_cells[2] = "Yes, PE as a 4th elective"

            # Realistic M1/M2 preferences correlated with Physics/Econ/ICT affinity
            # (~42 M2 1st-choice incl. backups so M2 oversubscribes 36 cap & spills into M1!)
            phy_top = ranks[0] <= 3
            econ_top = ranks[3] <= 3
            ict_top = ranks[8] <= 3
            u_m = math_rng.random()
            if phy_top:
                if u_m < 0.34:
                    math_choice = "M2"
                elif u_m < 0.62:
                    math_choice = "M2>M1"
                elif u_m < 0.76:
                    math_choice = "M1>M2"
                elif u_m < 0.88:
                    math_choice = "M1"
                else:
                    math_choice = ""
            elif econ_top or ict_top:
                if u_m < 0.24:
                    math_choice = "M1"
                elif u_m < 0.38:
                    math_choice = "M1>M2"
                elif u_m < 0.50:
                    math_choice = "M2>M1"
                elif u_m < 0.60:
                    math_choice = "M2"
                else:
                    math_choice = ""
            else:
                if u_m < 0.14:
                    math_choice = "M1"
                elif u_m < 0.20:
                    math_choice = "M1>M2"
                elif u_m < 0.25:
                    math_choice = "M2>M1"
                else:
                    math_choice = ""

            cw.writerow([cls_name, num, stu_id, eng_name, chi_name, *[rank_ordinal(r) for r in ranks], *ext_cells, math_choice])

            # Synthetic marks (45..98) correlated slightly with preference affinity
            base_ability = rng.gauss(72.0, 10.5)
            subj_marks = []
            for s_idx in range(len(SAMPLE_SUBJECTS)):
                affinity_bonus = max(0.0, (4 - ranks[s_idx])) * 1.8
                mark = min(99.0, max(35.0, round(base_ability + affinity_bonus + rng.gauss(0.0, 6.5), 1)))
                subj_marks.append(mark)
            overall = round(sum(subj_marks) / len(subj_marks), 1)
            math_bonus = 6.0 if math_choice.startswith("M2") else (3.0 if math_choice.startswith("M1") else -2.0)
            math_mark = min(99.5, max(32.0, round(base_ability + math_bonus + math_rng.gauss(0.0, 7.5), 1)))
            ow.writerow([cls_name, num, stu_id, overall, math_mark, *subj_marks])

            stu_counter += 1

    return (
        choices_buf.getvalue().encode("utf-8-sig"),
        order_buf.getvalue().encode("utf-8-sig"),
    )


def load_sample_cohort(include_order: bool = True) -> dict[str, Any]:
    """Build and parse the synthetic demo cohort ready for the web UI."""
    choices_bytes, order_bytes = generate_sample_csvs()
    cohort = parse_student_choices(choices_bytes, "Sample_S3_Cohort_120.csv")
    order_info = (
        parse_allocation_order(
            order_bytes,
            "Sample_S3_Subject_Marks.csv",
            cohort["students"],
            cohort["subjects"],
            format_hint="matrix",
            value_type="mark",
        )
        if include_order
        else parse_allocation_order(None, "", cohort["students"], cohort["subjects"], format_hint="blank")
    )
    return {"cohort": cohort, "order": order_info}


_SAMPLE_STAGE2_CACHE: dict[str, Any] | None = None


def generate_sample_appeals_for_baseline(baseline: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministically generate a realistic set of Stage 2 appeals for any loaded Round 1 baseline.

    Includes direct fills, contested full-class requests, mutual swaps, a backup add, and
    external-3rd transitions (zero real student PII).
    """
    students = baseline.get("students") or []
    subjects = baseline.get("subjects") or []
    n_blocks = int(baseline.get("n_blocks") or len(baseline.get("block_names") or []))
    if not students or len(subjects) < 3:
        return []

    subj_enr: dict[str, int] = {s: 0 for s in subjects}
    subj_cap: dict[str, int] = {s: 0 for s in subjects}
    for bc in baseline.get("block_classes") or []:
        s = bc["subject"]
        subj_enr[s] = subj_enr.get(s, 0) + int(bc["enrolled"])
        subj_cap[s] = subj_cap.get(s, 0) + int(bc["cap"])

    full_subjs = [s for s in subjects if subj_cap.get(s, 0) > 0 and subj_enr.get(s, 0) >= subj_cap.get(s, 0)]
    open_subjs = [s for s in subjects if subj_cap.get(s, 0) - subj_enr.get(s, 0) >= 2]
    if not full_subjs:
        full_subjs = sorted(subjects, key=lambda s: subj_cap.get(s, 0) - subj_enr.get(s, 0))[:2]
    if not open_subjs:
        open_subjs = [s for s in subjects if s not in full_subjs] or subjects[-2:]

    used_ids: set[str] = set()
    raw_appeals: list[dict[str, Any]] = []

    def r1_in_school(st: dict[str, Any]) -> list[str]:
        return [a["subject"] for a in st["round1_assignments"] if not a.get("is_external")]

    def worst_assigned(st: dict[str, Any]) -> str:
        in_s = [a for a in st["round1_assignments"] if not a.get("is_external")]
        in_s.sort(key=lambda a: (a.get("rank") or 99), reverse=True)
        return in_s[0]["subject"]

    def best_unassigned(st: dict[str, Any], pool: list[str] | None = None) -> str | None:
        held = set(r1_in_school(st))
        cands = [s for s in (pool or subjects) if s not in held]
        if not cands:
            return None
        ranks = st.get("ranks")
        if ranks and len(ranks) == len(subjects):
            cands.sort(key=lambda s: ranks[subjects.index(s)])
        return cands[0]

    def add_req(st: dict[str, Any], drop_s: str, add_s: str, backup_s: str | None = None, note: str = "") -> None:
        used_ids.add(st["id_str"])
        raw_appeals.append(
            {
                "appeal_id": f"AP-{len(raw_appeals) + 1:03d}",
                "student_id": st["id_str"],
                "drop_subject": drop_s,
                "add_subject": add_s,
                "backup_add": backup_s,
                "override": "auto",
                "note": note,
            }
        )

    # 1. Mutual swap pair across two tight/full subjects (A: S1->S2, B: S2->S1)
    if len(full_subjs) >= 2:
        s_a, s_b = full_subjs[0], full_subjs[1]
        cand_a = next((st for st in students if st["id_str"] not in used_ids and s_a in r1_in_school(st) and s_b not in r1_in_school(st)), None)
        cand_b = next((st for st in students if st["id_str"] not in used_ids and st is not cand_a and s_b in r1_in_school(st) and s_a not in r1_in_school(st)), None)
        if cand_a and cand_b:
            add_req(cand_a, s_a, s_b, note="Seeking mutual swap into target stream")
            add_req(cand_b, s_b, s_a, note="Seeking mutual swap into target stream")

    # 2. Contested requests into primary full subject (including one with Backup Add and one chain partner)
    if full_subjs:
        hot = full_subjs[0]
        # Pick 3 students not holding `hot` who rank `hot` highly
        hot_cands = [
            st for st in students
            if st["id_str"] not in used_ids and hot not in r1_in_school(st) and len(r1_in_school(st)) >= 2
        ]
        if hot_cands and hot_cands[0].get("ranks"):
            h_idx = subjects.index(hot)
            hot_cands.sort(key=lambda st: st["ranks"][h_idx])
        for idx_c, st in enumerate(hot_cands[:3]):
            d_s = worst_assigned(st)
            bak = best_unassigned(st, [s for s in open_subjs if s != hot]) if idx_c == 1 else None
            note = (
                "Missed top choice in Round 1"
                if idx_c == 0
                else ("Primary request with backup choice" if idx_c == 1 else "Contested appeal for oversubscribed subject")
            )
            add_req(st, d_s, hot, backup_s=bak, note=note)

    # 3. Direct vacancy fills (students who received a 4th+ choice dropping it for an open preferred subject)
    direct_added = 0
    for st in students:
        if direct_added >= 3:
            break
        if st["id_str"] in used_ids:
            continue
        in_s = [a for a in st["round1_assignments"] if not a.get("is_external")]
        if not in_s:
            continue
        worst_a = max(in_s, key=lambda a: a.get("rank") or 0)
        if (worst_a.get("rank") or 0) <= n_blocks and direct_added >= 1:
            continue
        cand_open = best_unassigned(st, open_subjs)
        if cand_open and cand_open != worst_a["subject"]:
            add_req(st, worst_a["subject"], cand_open, note="Switch from lower-ranked Round 1 subject to open elective")
            direct_added += 1

    # 4. External-3rd transition: reduced-load student adding a 3rd in-school subject
    ext_stu = next(
        (st for st in students if st["id_str"] not in used_ids and int(st.get("required_electives", n_blocks)) < n_blocks),
        None,
    )
    if ext_stu is not None:
        add_s = best_unassigned(ext_stu, open_subjs) or best_unassigned(ext_stu)
        if add_s:
            add_req(ext_stu, DROP_NONE, add_s, note="Discontinuing external 3rd to take 3rd in-school elective")

    # 5. External-3rd transition: full-load student dropping 3rd in-school subject to take External 3rd
    if full_subjs:
        drop_ext_stu = next(
            (
                st for st in students
                if st["id_str"] not in used_ids
                and int(st.get("required_electives", n_blocks)) >= n_blocks
                and full_subjs[0] in r1_in_school(st)
            ),
            None,
        )
        if drop_ext_stu is not None:
            add_req(
                drop_ext_stu,
                full_subjs[0],
                ADD_EXTERNAL_3RD,
                note="Enrolled in external DSE elective (frees 1 in-school seat)",
            )

    # 6. Realistic Mathematics Extended Part (M1 / M2) sample appeals when cohort has M1/M2 data
    def _r1_math(st: dict[str, Any]) -> str:
        val = st.get("assigned_math_module") if "assigned_math_module" in st else st.get("math_module")
        return val if val in ("M1", "M2") else ""

    m1_holders = [st for st in students if st["id_str"] not in used_ids and _r1_math(st) == "M1"]
    m2_holders = [st for st in students if st["id_str"] not in used_ids and _r1_math(st) == "M2"]
    core_holders = [st for st in students if st["id_str"] not in used_ids and _r1_math(st) == ""]
    if m1_holders and m2_holders:
        sw_a = m1_holders[0]
        sw_b = m2_holders[0]
        used_ids.add(sw_a["id_str"])
        used_ids.add(sw_b["id_str"])
        raw_appeals.append({
            "appeal_id": f"AP-{len(raw_appeals) + 1:03d}",
            "student_id": sw_a["id_str"],
            "drop_subject": "",
            "add_subject": "",
            "math_appeal": "switch_m1_m2",
            "override": "auto",
            "note": "Requesting switch from M1 to M2",
        })
        raw_appeals.append({
            "appeal_id": f"AP-{len(raw_appeals) + 1:03d}",
            "student_id": sw_b["id_str"],
            "drop_subject": "",
            "add_subject": "",
            "math_appeal": "switch_m2_m1",
            "override": "auto",
            "note": "Requesting switch from M2 to M1",
        })
    if len(m2_holders) >= 2 and core_holders:
        drop_m = m2_holders[1]
        add_m = next(
            (st for st in core_holders if str(st.get("math_module_choice") or "").startswith("M2")),
            core_holders[0],
        )
        used_ids.add(drop_m["id_str"])
        used_ids.add(add_m["id_str"])
        raw_appeals.append({
            "appeal_id": f"AP-{len(raw_appeals) + 1:03d}",
            "student_id": drop_m["id_str"],
            "drop_subject": "",
            "add_subject": "",
            "math_appeal": "drop",
            "override": "auto",
            "note": "Dropping M2 to focus on Core Mathematics",
        })
        raw_appeals.append({
            "appeal_id": f"AP-{len(raw_appeals) + 1:03d}",
            "student_id": add_m["id_str"],
            "drop_subject": "",
            "add_subject": "",
            "math_appeal": "add_m2_b1",
            "override": "auto",
            "note": "Applying for M2 (backup M1) based on Math result",
        })

    validated = validate_appeals(raw_appeals, baseline)
    return validated["appeals"]


def load_sample_stage2_appeals() -> dict[str, Any]:
    """Build (and cache) a complete Stage 2 sample baseline + sample appeals on the synthetic 120-student cohort."""
    global _SAMPLE_STAGE2_CACHE
    if _SAMPLE_STAGE2_CACHE is not None:
        # Return shallow copy of appeals list so callers can mutate freely
        return {
            "baseline": _SAMPLE_STAGE2_CACHE["baseline"],
            "appeals": [dict(a) for a in _SAMPLE_STAGE2_CACHE["appeals"]],
        }

    from .solver import solve_scenarios

    sample = load_sample_cohort(include_order=True)
    cohort = sample["cohort"]
    order = sample["order"]

    # Fixed single-combo fast Round 1 solve (drop lowest-demand VA -> 9 offered subjects, 1..9 shifted ranks)
    subjs_cfg = []
    for c in cohort["suggested_config"]:
        if c["subject"] == "VA":
            subjs_cfg.append({**c, "min_classes": 0, "max_classes": 0})
        else:
            mc = max(1, c["max_classes"])
            subjs_cfg.append({**c, "min_classes": mc, "max_classes": mc})

    cfg = {
        "block_names": ["X1", "X2", "X3"],
        "allocation_mode": "cohort_satisfaction",
        "scoring_target": "linear",
        "subjects_config": subjs_cfg,
    }
    res = solve_scenarios(cohort["students"], cohort["subjects"], cfg, order_data=order)
    sc = res["scenarios"][0]
    baseline = baseline_from_stage1_scenario(sc, order_data=order, cohort_data=cohort)
    baseline["source"] = "sample"
    baseline["scenario_label"] = "Sample S3 Cohort (Round 1 Baseline)"
    appeals = generate_sample_appeals_for_baseline(baseline)

    _SAMPLE_STAGE2_CACHE = {"baseline": baseline, "appeals": appeals}
    return {
        "baseline": baseline,
        "appeals": [dict(a) for a in appeals],
    }
