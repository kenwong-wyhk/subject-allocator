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

from .parsers import parse_allocation_order, parse_student_choices, rank_ordinal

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

    choices_buf = io.StringIO()
    cw = csv.writer(choices_buf)
    cw.writerow(["Class", "#", "ID", "Name", "姓名", *SAMPLE_SUBJECTS, *SAMPLE_EXTERNAL_SUBJECTS])

    order_buf = io.StringIO()
    ow = csv.writer(order_buf)
    ow.writerow(["Class", "#", "ID", "Overall", *SAMPLE_SUBJECTS])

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

            cw.writerow([cls_name, num, stu_id, eng_name, chi_name, *[rank_ordinal(r) for r in ranks], *ext_cells])

            # Synthetic marks (45..98) correlated slightly with preference affinity
            base_ability = rng.gauss(72.0, 10.5)
            subj_marks = []
            for s_idx in range(len(SAMPLE_SUBJECTS)):
                affinity_bonus = max(0.0, (4 - ranks[s_idx])) * 1.8
                mark = min(99.0, max(35.0, round(base_ability + affinity_bonus + rng.gauss(0.0, 6.5), 1)))
                subj_marks.append(mark)
            overall = round(sum(subj_marks) / len(subj_marks), 1)
            ow.writerow([cls_name, num, stu_id, overall, *subj_marks])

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
