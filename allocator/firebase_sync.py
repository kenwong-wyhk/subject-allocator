"""Option A Split-Architecture Firebase Firestore REST client & Privacy Firewall.

Zero exam marks online: all outbound payloads to Cloud Firestore pass through strict
field whitelists and recursive forbidden-key checks so marks, averages, merit ranks,
cut-offs, justified-envy records, repeater flags/tiers, and classmate PII can never
leave the teacher's local machine.

Pure Python 3 standard library only (zero third-party packages).
"""

from __future__ import annotations

import base64
import copy
import csv
import io
import json
import os
import re
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import selection_cycle as cycle
from .parsers import (
    ADD_EXTERNAL_3RD,
    DEFAULT_MATH_MODULE_CAP,
    DROP_NONE,
    VALID_MATH_APPEALS,
    format_math_appeal_display,
    is_explicit_math_none,
    normalize_assigned_math_module,
    normalize_math_appeal,
    normalize_math_module_cap,
    normalize_math_module_choice,
    parse_student_choices,
    rank_ordinal,
    student_required_electives,
    suggest_subject_config,
    summarize_math_demand,
    validate_appeals,
)

DEFAULT_SCHOOL_DOMAIN = "wahyan.edu.hk"
DEFAULT_BOOTSTRAP_ADMIN = "kenwong@wahyan.edu.hk"

VALID_PORTAL_STAGES = (
    *cycle.PHASES,
    "closed",
    "stage1_open",
    "round1_published",
    "stage2_open",
    "final_published",
)

STAGE_LABELS = {
    **cycle.PHASES,
    "closed": "Closed",
    "stage1_open": "Stage 1 · Preference Collection Open",
    "round1_published": "Round 1 Results Published",
    "stage2_open": "Stage 2 · Drop/Add Appeals Open",
    "final_published": "Final Results Published",
}

DEFAULT_OFFERED_SUBJECTS = [
    "Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT",
]
DEFAULT_EXTERNAL_3RD_OPTIONS = list(cycle.EXTERNAL_THIRD)
DEFAULT_EXTERNAL_4TH_OPTIONS = list(cycle.EXTERNAL_FOURTH)
VALID_MATH_MODULES = ("", "M1", "M2", "M1>M2", "M2>M1", "Neither", "Prefer M1", "Prefer M2")

# Strictly whitelisted outbound Firestore document schemas
ALLOWED_PUBLIC_CONFIG_KEYS = frozenset(
    {
        "schoolYear",
        "offeredSubjects",
        "external3rdOptions",
        "external4thOptions",
        "askMathModule",
        "m1Cap",
        "m2Cap",
        "stage",
        "stage1Deadline",
        "stage2Deadline",
        "announcement",
    }
)
ALLOWED_ADMIN_CONFIG_KEYS = frozenset({"emails", "updatedAt"})
ALLOWED_ROSTER_KEYS = frozenset({"studentId", "class", "num", "name", "chiName", "email"})
ALLOWED_RESULT_KEYS = frozenset(
    {
        "studentId",
        "round1Assignments",
        "round1FreeBlock",
        "round1ExternalLabel",
        "round1MathModule",
        "finalAssignments",
        "finalFreeBlock",
        "finalMathModule",
        "appealStatus",
        "appealExplanation",
        "publishedAt",
    }
)
ALLOWED_ASSIGNMENT_KEYS = frozenset({"block", "subject", "isExternal"})
ALLOWED_SUBMISSION_KEYS = frozenset(
    {
        "studentId",
        "email",
        "ranks",
        "mathModule",
        "external3rd",
        "external4th",
        "inSchoolBlocks",
        "parentDiscussed",
        "submittedAt",
        "updatedAt",
        "clientNote",
    }
)
ALLOWED_APPEAL_KEYS = frozenset(
    {
        "studentId",
        "email",
        "dropSubject",
        "addSubject",
        "backupAdd",
        "dropSubject2",
        "addSubject2",
        "mathAppeal",
        "note",
        "parentDiscussed",
        "submittedAt",
        "updatedAt",
    }
)
ALLOWED_AUDIT_LOG_KEYS = frozenset(
    {"studentId", "email", "action", "stage", "summary", "createdAt"}
)

# Forbidden sensitive keys blocked anywhere inside outbound Firestore payloads
FORBIDDEN_SENSITIVE_KEYS = frozenset(
    {
        "marks",
        "mark",
        "score",
        "scores",
        "component_scores",
        "componentscores",
        "average_score",
        "averagescore",
        "avg_score",
        "avgscore",
        "overall",
        "overall_mark",
        "overall_rank",
        "merit_rank",
        "meritrank",
        "merit_raw",
        "meritraw",
        "merit_display",
        "meritdisplay",
        "add_merit_rank",
        "add_merit_raw",
        "add_merit_display",
        "order_ranks",
        "orderranks",
        "order_raw",
        "orderraw",
        "cutoff_rank",
        "cutoffrank",
        "cutoff_raw",
        "cutoffraw",
        "add_r1_cutoff_rank",
        "add_r1_cutoff_raw",
        "add_r1_cutoff_display",
        "subject_cutoffs",
        "subjectcutoffs",
        "met_r1_cutoff",
        "justified_envy",
        "justified_envy_count",
        "justified_envy_details",
        "appellant_envy_count",
        "appellant_envy_details",
        "excluded_candidates",
        "excludedcandidates",
        "is_f4_repeater",
        "isf4repeater",
        "f4_repeaters",
        "f4_repeater_ids",
        "priority_tier",
        "prioritytier",
        "priority_rank",
        "priorityrank",
        "formula_rules",
        "formula_overrides",
        "default_formulas",
        "active_formulas",
        "available_columns",
        "tie_breaker",
        "default_tie_breaker",
        "formula_customized",
        "order_source_id",
        "rank_sum",
        "max_rank",
        "topk_hits",
        "all_ranks",
        "swap_chains",
        "rosters",
        "math_order_rank",
        "mathorderrank",
        "math_raw_score",
        "mathrawscore",
        "math_order_ranks",
        "mathorderranks",
        "math_order_raw",
        "mathorderraw",
        "m1_cutoff_rank",
        "m1cutoffrank",
        "m1_cutoff_raw",
        "m1cutoffraw",
        "m2_cutoff_rank",
        "m2cutoffrank",
        "m2_cutoff_raw",
        "m2cutoffraw",
        "math_envy_count",
        "mathenvycount",
        "math_appellant_envy_count",
        "math_rosters",
    }
)

SCHEDULE_KEYS = frozenset({"mockOpens", "officialOpens", "officialDeadline", "appealOpens"})
TIMESTAMP_FIELD_NAMES = SCHEDULE_KEYS | frozenset(
    {
        "stage1Deadline",
        "stage2Deadline",
        "publishedAt",
        "submittedAt",
        "updatedAt",
        "createdAt",
    }
)

# Keys permitted in local .portal_config.json (never stores tokens or marks)
ALLOWED_FIREBASE_WEB_CONFIG_KEYS = (
    "apiKey",
    "authDomain",
    "projectId",
    "storageBucket",
    "messagingSenderId",
    "appId",
    "measurementId",
)


class PrivacyViolationError(ValueError):
    """Raised when an outbound payload contains forbidden academic or PII fields."""


class FirestoreError(RuntimeError):
    """Raised when a Cloud Firestore REST API call returns an HTTP error."""

    def __init__(self, message: str, status_code: int = 0, body: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class FirestoreTimestamp:
    """Explicit wrapper serialized to Firestore REST timestampValue (RFC 3339 UTC)."""

    def __init__(self, iso_utc: str) -> None:
        self.iso_utc = normalize_iso_timestamp(iso_utc)

    def __str__(self) -> str:
        return self.iso_utc

    def __repr__(self) -> str:
        return f"FirestoreTimestamp({self.iso_utc!r})"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, FirestoreTimestamp):
            return self.iso_utc == other.iso_utc
        if isinstance(other, str):
            return self.iso_utc == other
        return False


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted as RFC 3339 Z string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def normalize_iso_timestamp(value: Any) -> str:
    """Normalize a datetime or ISO-8601 string into RFC 3339 UTC 'YYYY-MM-DDTHH:MM:SSZ'."""
    if isinstance(value, FirestoreTimestamp):
        return value.iso_utc
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    text = str(value or "").strip()
    if not text:
        raise ValueError("Empty timestamp value.")
    # Support HTML datetime-local strings like "2026-06-15T23:59" (assume Asia/Hong_Kong +08:00 if naive? Use UTC if Z/offset else parse cleanly)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        text = f"{text}T23:59:59+08:00"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", text):
        text = f"{text}:00+08:00"
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", text):
        text = f"{text}+08:00"
    elif text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    if dt_utc.microsecond:
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_dt(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    try:
        iso = normalize_iso_timestamp(value)
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None


def _clean_student_id(raw: Any) -> str:
    s = str(raw if raw is not None else "").strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


def _derive_student_email(student_id: str, raw_email: Any = "", domain: str = DEFAULT_SCHOOL_DOMAIN) -> str:
    email = str(raw_email or "").strip().lower()
    if email and "@" in email:
        return email
    sid = _clean_student_id(student_id).lower()
    if not sid:
        return ""
    prefix = sid if sid.startswith("s") else f"s{sid}"
    return f"{prefix}@{domain.strip().lower()}"


def assert_outbound_safe(payload: Any, context: str = "Firestore payload") -> None:
    """Recursively assert that no forbidden sensitive academic keys exist in payload."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            kl = str(k).strip().lower()
            if kl in FORBIDDEN_SENSITIVE_KEYS:
                raise PrivacyViolationError(
                    f"Privacy firewall blocked forbidden key '{k}' in {context}."
                )
            assert_outbound_safe(v, context=f"{context}.{k}")
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            assert_outbound_safe(item, context=f"{context}[{idx}]")


def strip_for_json(payload: Any) -> Any:
    """Convert FirestoreTimestamp instances into plain ISO strings for JSON responses."""
    if isinstance(payload, FirestoreTimestamp):
        return payload.iso_utc
    if isinstance(payload, dict):
        return {k: strip_for_json(v) for k, v in payload.items()}
    if isinstance(payload, list):
        return [strip_for_json(v) for v in payload]
    return payload


# ---------------------------------------------------------------------------
# Firestore REST JSON Value Conversion
# ---------------------------------------------------------------------------


def py_to_firestore_value(value: Any, field_name: str = "") -> dict[str, Any]:
    """Convert a Python value into a Cloud Firestore REST Value object."""
    if value is None:
        return {"nullValue": None}
    if isinstance(value, FirestoreTimestamp):
        return {"timestampValue": value.iso_utc}
    if isinstance(value, datetime):
        return {"timestampValue": normalize_iso_timestamp(value)}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, str):
        if field_name in TIMESTAMP_FIELD_NAMES and value.strip():
            return {"timestampValue": normalize_iso_timestamp(value)}
        return {"stringValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [py_to_firestore_value(v) for v in value]}}
    if isinstance(value, dict):
        return {"mapValue": {"fields": py_to_firestore_fields(value)}}
    return {"stringValue": str(value)}


def py_to_firestore_fields(doc: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Convert a Python dict to Firestore REST `fields` map."""
    return {str(k): py_to_firestore_value(v, field_name=str(k)) for k, v in doc.items()}


def firestore_value_to_py(fval: dict[str, Any]) -> Any:
    """Convert a Cloud Firestore REST Value object back into native Python data."""
    if not isinstance(fval, dict):
        return fval
    if "nullValue" in fval:
        return None
    if "booleanValue" in fval:
        return bool(fval["booleanValue"])
    if "integerValue" in fval:
        return int(fval["integerValue"])
    if "doubleValue" in fval:
        return float(fval["doubleValue"])
    if "timestampValue" in fval:
        return str(fval["timestampValue"])
    if "stringValue" in fval:
        return str(fval["stringValue"])
    if "bytesValue" in fval:
        return str(fval["bytesValue"])
    if "referenceValue" in fval:
        return str(fval["referenceValue"])
    if "arrayValue" in fval:
        arr = fval["arrayValue"] or {}
        vals = arr.get("values") or []
        return [firestore_value_to_py(v) for v in vals]
    if "mapValue" in fval:
        mp = fval["mapValue"] or {}
        fields = mp.get("fields") or {}
        return {k: firestore_value_to_py(v) for k, v in fields.items()}
    return None


def firestore_doc_to_py(doc_obj: dict[str, Any]) -> dict[str, Any]:
    """Convert a Firestore REST Document object to a Python dict with `_id` metadata removed cleanly."""
    fields = doc_obj.get("fields") or {}
    out = {k: firestore_value_to_py(v) for k, v in fields.items()}
    return out


def extract_doc_id(doc_obj: dict[str, Any]) -> str:
    """Extract the trailing document ID segment from a Firestore REST document `name`."""
    name = str(doc_obj.get("name") or "")
    return name.rsplit("/", 1)[-1] if "/" in name else name


# ---------------------------------------------------------------------------
# Strict Outbound Privacy Firewall Sanitizers
# ---------------------------------------------------------------------------


def normalize_offered_subjects(raw_subjects: Any) -> list[str]:
    """Return trimmed, deduplicated subject names preserving canonical order."""
    if not isinstance(raw_subjects, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_subjects:
        name = str(item or "").strip()[:48]
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def derive_offered_subjects(
    subjects_config: list[dict[str, Any]] | None,
    fallback_subjects: list[str] | None = None,
) -> list[str]:
    """Derive offered subject names from Stage 1 configs where max_classes > 0."""
    if isinstance(subjects_config, list) and len(subjects_config) > 0:
        active: list[str] = []
        for sc in subjects_config:
            if not isinstance(sc, dict):
                continue
            subj = str(sc.get("subject") or "").strip()[:48]
            if not subj:
                continue
            raw_max = sc.get("max_classes")
            if raw_max is None:
                raw_max = sc.get("maxClasses", sc.get("classes", 1))
            try:
                max_c = int(raw_max)
            except (TypeError, ValueError):
                max_c = 0
            if max_c > 0:
                active.append(subj)
        return normalize_offered_subjects(active)
    return normalize_offered_subjects(fallback_subjects or [])


def remap_ranks_for_offered_subjects(
    ranks: Any,
    old_offered: list[str],
    new_offered: list[str],
) -> list[int] | None:
    """Remap a positional 1..N rank permutation from old_offered to new_offered.

    Retains previously ranked subjects present in new_offered in their existing
    relative order (shifting ranks up when a subject like VA is removed), strips
    unoffered subjects, and appends newly offered subjects at the end in
    canonical order. Returns None if `ranks` is not a valid permutation of
    `old_offered` or `new_offered` is empty.
    """
    old_norm = normalize_offered_subjects(old_offered)
    new_norm = normalize_offered_subjects(new_offered)
    n_old = len(old_norm)
    n_new = len(new_norm)
    if n_old == 0 or n_new == 0 or not isinstance(ranks, list) or len(ranks) != n_old:
        return None
    int_ranks: list[int] = []
    for r in ranks:
        if isinstance(r, bool) or not isinstance(r, int) or r < 1 or r > n_old:
            return None
        int_ranks.append(r)
    if len(set(int_ranks)) != n_old:
        return None

    ordered_old = [subj for _, subj in sorted(zip(int_ranks, old_norm), key=lambda pair: pair[0])]
    canonical_new = {s.lower(): s for s in new_norm}
    ordered_new: list[str] = []
    seen: set[str] = set()
    for subj in ordered_old:
        canon = canonical_new.get(subj.lower())
        if canon and canon not in seen:
            seen.add(canon)
            ordered_new.append(canon)
    for subj in new_norm:
        if subj not in seen:
            seen.add(subj)
            ordered_new.append(subj)

    pos_map = {subj: idx + 1 for idx, subj in enumerate(ordered_new)}
    return [pos_map[subj] for subj in new_norm]


def validate_choice_submission(
    payload: dict[str, Any],
    offered_subjects: list[str],
) -> list[int]:
    """Validate a Stage 1 student submission dynamically against offered_subjects.

    Accepts positional `ranks` (a complete permutation of 1..M aligned to
    `offered_subjects`) and/or an ordered `choices` list of subject names
    (`len(choices) == len(offered)` and `set(choices) == set(offered)`).
    Returns normalized positional integer `ranks` aligned to `offered_subjects`.
    """
    offered = normalize_offered_subjects(offered_subjects)
    m = len(offered)
    if m == 0:
        raise ValueError("No offered subjects are configured.")

    canonical_by_lower = {s.lower(): s for s in offered}
    has_ranks = payload.get("ranks") is not None
    has_choices = payload.get("choices") is not None

    choices_ranks: list[int] | None = None
    if has_choices:
        raw_choices = payload.get("choices")
        if not isinstance(raw_choices, list) or len(raw_choices) != m:
            raise ValueError(f"Expected exactly {m} ranked choices matching offered subjects.")
        cleaned_choices: list[str] = []
        seen_choices: set[str] = set()
        for item in raw_choices:
            raw_name = str(item or "").strip()
            canon = canonical_by_lower.get(raw_name.lower())
            if not canon:
                raise ValueError(f"Subject '{raw_name}' is not currently offered.")
            if canon in seen_choices:
                raise ValueError(f"Duplicate subject '{canon}' in choices.")
            seen_choices.add(canon)
            cleaned_choices.append(canon)
        if len(seen_choices) != m:
            raise ValueError(f"Choices must match all {m} offered subjects exactly.")
        pos_map = {subj: idx + 1 for idx, subj in enumerate(cleaned_choices)}
        choices_ranks = [pos_map[subj] for subj in offered]
        if not has_ranks:
            return choices_ranks

    ranks = payload.get("ranks")
    if not isinstance(ranks, list) or len(ranks) != m:
        raise ValueError(f"Expected exactly {m} preference ranks matching offered subjects.")
    int_ranks: list[int] = []
    for r in ranks:
        if isinstance(r, bool) or not isinstance(r, int) or r < 1 or r > m:
            raise ValueError(f"Every rank must be an integer between 1 and {m}.")
        int_ranks.append(r)
    if len(set(int_ranks)) != m:
        raise ValueError(f"Ranks must be a complete permutation of 1..{m} with no duplicates.")
    if choices_ranks is not None and int_ranks != choices_ranks:
        raise ValueError("Submitted choices order does not match ranks permutation.")
    return int_ranks


def sanitize_public_config_doc(config: dict[str, Any]) -> dict[str, Any]:
    """Whitelist-sanitize `/config/public` document for Firestore."""
    stage = str(config.get("stage") or "closed").strip()
    if stage not in VALID_PORTAL_STAGES:
        raise ValueError(
            f"Invalid portal stage '{stage}'. Expected one of: {', '.join(VALID_PORTAL_STAGES)}."
        )

    raw_subjects = config.get("offeredSubjects")
    if raw_subjects is None:
        raw_subjects = config.get("offered_subjects")
    offered_subjects = (
        normalize_offered_subjects(raw_subjects)
        if raw_subjects is not None
        else list(DEFAULT_OFFERED_SUBJECTS)
    )

    raw_ext3 = config.get("external3rdOptions")
    if raw_ext3 is None:
        raw_ext3 = config.get("external_3rd_options")
    ext3_opts = (
        [str(s).strip()[:48] for s in raw_ext3 if str(s).strip() and not cycle.is_visual_arts(s)]
        if raw_ext3 is not None
        else list(DEFAULT_EXTERNAL_3RD_OPTIONS)
    )

    raw_ext4 = config.get("external4thOptions")
    if raw_ext4 is None:
        raw_ext4 = config.get("external_4th_options")
    ext4_opts = (
        [str(s).strip()[:48] for s in raw_ext4 if str(s).strip() and not cycle.is_visual_arts(s)]
        if raw_ext4 is not None
        else list(DEFAULT_EXTERNAL_4TH_OPTIONS)
    )

    s1_raw = config.get("stage1Deadline") if "stage1Deadline" in config else config.get("stage1_deadline")
    s2_raw = config.get("stage2Deadline") if "stage2Deadline" in config else config.get("stage2_deadline")

    s1_ts = FirestoreTimestamp(normalize_iso_timestamp(s1_raw)) if s1_raw not in (None, "") else None
    s2_ts = FirestoreTimestamp(normalize_iso_timestamp(s2_raw)) if s2_raw not in (None, "") else None

    school_year = str(config.get("schoolYear") or config.get("school_year") or "2026-2027").strip()[:32]
    ask_math = bool(
        config.get("askMathModule")
        if "askMathModule" in config
        else config.get("ask_math_module", True)
    )
    raw_m1_cap = config.get("m1Cap") if "m1Cap" in config else config.get("m1_cap")
    raw_m2_cap = config.get("m2Cap") if "m2Cap" in config else config.get("m2_cap")
    m1_cap = normalize_math_module_cap(raw_m1_cap, default=DEFAULT_MATH_MODULE_CAP)
    m2_cap = normalize_math_module_cap(raw_m2_cap, default=DEFAULT_MATH_MODULE_CAP)
    announcement = str(config.get("announcement") or "").strip()[:600]

    doc = {
        "schoolYear": school_year,
        "offeredSubjects": offered_subjects,
        "external3rdOptions": ext3_opts,
        "external4thOptions": ext4_opts,
        "askMathModule": ask_math,
        "m1Cap": m1_cap,
        "m2Cap": m2_cap,
        "stage": stage,
        "stage1Deadline": s1_ts,
        "stage2Deadline": s2_ts,
        "announcement": announcement,
    }
    cycle.validate_config(doc)
    if config.get("mockOpens") or config.get("annualSchedule"):
        if stage not in ("form_a", "mock_results", "allocated", "completed"):
            raise ValueError("Invalid publication milestone for the annual schedule.")
        for key in SCHEDULE_KEYS:
            if key in config:
                doc[key] = FirestoreTimestamp(config[key]) if config[key] else None
        for key, value in cycle.calendar_dates(doc).items():
            doc[key] = FirestoreTimestamp(value)
    if doc.get("mockOpens"):
        phase = config.get("announcementPhase") or stage
        doc["announcementPhase"] = phase if phase in cycle.PHASES else stage
    if set(doc.keys()) - ALLOWED_PUBLIC_CONFIG_KEYS - SCHEDULE_KEYS - {"announcementPhase"}:
        raise PrivacyViolationError("Unexpected key in public config document.")
    assert_outbound_safe(doc, context="config/public")
    return doc


def sanitize_student_roster_doc(
    student: dict[str, Any],
    domain: str = DEFAULT_SCHOOL_DOMAIN,
    include_excluded: bool = False,
) -> dict[str, Any] | None:
    """Whitelist-sanitize a single student record into `/students/{studentId}`.

    Returns None when the student is marked excluded (e.g. F3 repeater) unless
    `include_excluded=True`. Strips ALL marks, ranks, preferences, and repeater flags.
    """
    if not include_excluded and bool(student.get("excluded")):
        return None

    sid = _clean_student_id(
        student.get("studentId")
        if student.get("studentId") not in (None, "")
        else (student.get("id_str") if student.get("id_str") not in (None, "") else student.get("id"))
    )
    if not sid:
        raise ValueError("Cannot sanitize student roster document without a studentId.")

    cls_name = str(student.get("class") or student.get("class_name") or "").strip()[:16]
    raw_num = student.get("num") if student.get("num") not in (None, "") else student.get("class_no")
    try:
        num_val = int(raw_num or 0)
    except (TypeError, ValueError):
        num_val = 0
    eng_name = str(student.get("name") or "").strip()[:120]
    chi_name = str(student.get("chiName") if "chiName" in student else (student.get("chi_name") or "")).strip()[:60]
    email = _derive_student_email(sid, student.get("email"), domain=domain)[:120]

    doc = {
        "studentId": sid,
        "class": cls_name,
        "num": num_val,
        "name": eng_name,
        "chiName": chi_name,
        "email": email,
    }
    if set(doc.keys()) != ALLOWED_ROSTER_KEYS:
        raise PrivacyViolationError("Roster document keys do not match whitelist.")
    assert_outbound_safe(doc, context=f"students/{sid}")
    return doc


def _sanitize_assignment_list(
    raw_assignments: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], str | None, str]:
    """Strip an assignment list down to strictly `{block, subject, isExternal}` items."""
    clean_list: list[dict[str, Any]] = []
    free_block: str | None = None
    ext_labels: list[str] = []

    for item in raw_assignments or []:
        if not isinstance(item, dict):
            continue
        block = str(item.get("block") or "").strip()[:16]
        is_ext = bool(item.get("isExternal") if "isExternal" in item else item.get("is_external"))
        subj = str(item.get("subject") or "").strip()[:64]
        ext_subj = str(item.get("external_subject") or "").strip()[:48]
        subj_low = subj.lower()
        if is_ext or subj_low.startswith("free") or subj_low == "external" or "(external)" in subj_low:
            is_ext = True
            if free_block is None and block:
                free_block = block
            if ext_subj:
                if "external" in ext_subj.lower():
                    display_subj = f"Free ({ext_subj})"
                else:
                    ext_labels.append(ext_subj)
                    display_subj = f"Free ({ext_subj} External)"
            elif subj:
                display_subj = subj if ("free" in subj_low or "external" in subj_low) else f"Free ({subj})"
            else:
                display_subj = "Free (External 3rd)"
        else:
            display_subj = subj

        clean_item = {
            "block": block,
            "subject": display_subj,
            "isExternal": is_ext,
        }
        if set(clean_item.keys()) != ALLOWED_ASSIGNMENT_KEYS:
            raise PrivacyViolationError("Assignment item keys do not match whitelist.")
        clean_list.append(clean_item)

    return clean_list, free_block, ", ".join(dict.fromkeys(ext_labels))


def sanitize_appeal_explanation(audit_items: list[dict[str, Any]] | None) -> tuple[str, str]:
    """Build student-safe `(appealStatus, appealExplanation)` stripping classmate PII and marks/ranks.

    Never copies raw solver swap-chain strings (which name other students) or merit ranks /
    raw marks / Round 1 cut-off figures into Firestore.
    """
    if not audit_items:
        return "", ""

    statuses: list[str] = []
    notes: list[str] = []

    for item in audit_items:
        status_raw = str(item.get("status") or "").strip().lower()
        drop_disp = str(item.get("drop_display") or item.get("drop_subject") or "").strip()
        add_disp = str(item.get("add_display") or item.get("add_subject") or "").strip()
        granted_subj = str(item.get("granted_subject") or add_disp).strip()
        backup_disp = str(item.get("backup_display") or item.get("backup_add") or "").strip()
        if drop_disp == DROP_NONE:
            drop_disp = "Free block"
        if add_disp == ADD_EXTERNAL_3RD:
            add_disp = "External 3rd (Free block)"
        if granted_subj == ADD_EXTERNAL_3RD:
            granted_subj = "External 3rd (Free block)"

        is_math_item = str(item.get("appeal_kind") or "").strip().lower() == "math"
        if is_math_item:
            m_req_lbl = str(
                item.get("math_appeal_display")
                or format_math_appeal_display(str(item.get("math_appeal") or ""), str(item.get("math_from") or ""))
                or f"{drop_disp} to {add_disp}"
            ).strip()
            m_from_lbl = str(item.get("math_from") or "").strip() or "Core Mathematics"
            m_to_lbl = str(item.get("math_to") or "").strip() or "Core Mathematics"
            if status_raw in ("granted", "granted_direct", "direct", "approved", "force_approved", "forced"):
                statuses.append("Granted")
                notes.append(f"Math module approved: {m_from_lbl} to {m_to_lbl}.")
            elif status_raw in ("swapped", "granted_swap", "swap_chain"):
                statuses.append("Swapped")
                notes.append(f"Math module approved via coordinated swap: {m_from_lbl} to {m_to_lbl}.")
            elif status_raw in ("backup_granted", "granted_backup", "backup"):
                statuses.append("Backup Granted")
                notes.append(
                    f"Primary math request ({add_disp}) was unavailable; backup approved ({m_from_lbl} to {m_to_lbl})."
                )
            elif status_raw in ("declined", "rejected", "force_rejected", "unmet") or not item.get("granted"):
                statuses.append("Declined")
                override_raw = str(item.get("override") or "").strip().lower()
                if status_raw == "force_rejected" or override_raw in ("force_reject", "force_rejected"):
                    notes.append(f"Math module request ({m_req_lbl}) was not approved.")
                else:
                    notes.append(
                        f"Math module request ({m_req_lbl}) could not be accommodated due to module capacity constraints."
                    )
            else:
                statuses.append("Granted")
                notes.append(f"Math module approved: {m_from_lbl} to {m_to_lbl}.")
            continue

        if status_raw in ("granted", "granted_direct", "direct", "approved", "force_approved"):
            statuses.append("Granted")
            notes.append(f"Approved: {drop_disp} -> {granted_subj}.")
        elif status_raw in ("swapped", "granted_swap", "swap_chain"):
            statuses.append("Swapped")
            notes.append(f"Approved via coordinated timetable swap: {drop_disp} -> {granted_subj}.")
        elif status_raw in ("backup_granted", "granted_backup", "backup"):
            statuses.append("Backup Granted")
            target = granted_subj or backup_disp
            notes.append(
                f"Primary request ({add_disp}) was unavailable; backup request approved ({drop_disp} -> {target})."
            )
        elif status_raw in ("declined", "rejected", "force_rejected", "unmet"):
            statuses.append("Declined")
            override_raw = str(item.get("override") or "").strip().lower()
            if status_raw == "force_rejected" or override_raw in ("force_reject", "force_rejected"):
                notes.append(f"Request ({drop_disp} -> {add_disp}) was not approved.")
            else:
                notes.append(
                    f"Request ({drop_disp} -> {add_disp}) could not be accommodated due to class capacity or timetable block constraints."
                )
        elif item.get("granted"):
            statuses.append("Granted")
            notes.append(f"Approved: {drop_disp} -> {granted_subj}.")
        else:
            statuses.append("Declined")
            notes.append(
                f"Request ({drop_disp} -> {add_disp}) could not be accommodated due to class capacity or timetable block constraints."
            )

    if len(statuses) == 1:
        combined_status = statuses[0]
    elif all(s in ("Granted", "Swapped", "Backup Granted") for s in statuses):
        combined_status = "Swapped" if "Swapped" in statuses and "Granted" not in statuses else "Granted"
    elif any(s in ("Granted", "Swapped", "Backup Granted") for s in statuses):
        combined_status = "Partially Granted"
    else:
        combined_status = "Declined"

    explanation = " ".join(notes)[:400]
    return combined_status, explanation


def _parse_slots_str_to_assignments(slots_str: str) -> list[dict[str, Any]]:
    """Parse 'X1: Phy · X2: Free (ERS) · X3: ICT' back into stripped assignment items."""
    out: list[dict[str, Any]] = []
    for part in re.split(r"\s*[·|]\s*", str(slots_str or "").strip()):
        if ":" not in part:
            continue
        blk, subj = part.split(":", 1)
        blk = blk.strip()
        subj = subj.strip()
        is_ext = "free" in subj.lower() or "external" in subj.lower()
        out.append({"block": blk, "subject": subj, "isExternal": is_ext})
    return out


def sanitize_result_doc(
    student_result: dict[str, Any],
    *,
    is_final: bool = False,
    round1_student: dict[str, Any] | None = None,
    existing_result_doc: dict[str, Any] | None = None,
    appeal_audit_items: list[dict[str, Any]] | None = None,
    published_at: str | None = None,
) -> dict[str, Any]:
    """Whitelist-sanitize a student's published assignment doc for `/results/{studentId}`.

    Strictly contains ONLY the 9 allowed fields and strips ALL marks, preference ranks,
    merit ranks, cut-offs, repeater flags, and classmate names.
    """
    sid = _clean_student_id(
        student_result.get("studentId")
        if student_result.get("studentId") not in (None, "")
        else (
            student_result.get("id_str")
            if student_result.get("id_str") not in (None, "")
            else student_result.get("id")
        )
    )
    if not sid:
        raise ValueError("Cannot sanitize result document without a studentId.")

    ts = FirestoreTimestamp(published_at or utc_now_iso())

    if not is_final:
        raw_r1 = (
            student_result.get("round1Assignments")
            or student_result.get("round1_assignments")
            or student_result.get("assignments")
            or []
        )
        r1_list, r1_free, ext_inferred = _sanitize_assignment_list(raw_r1)
        r1_ext_label = str(
            student_result.get("round1ExternalLabel")
            if "round1ExternalLabel" in student_result
            else (student_result.get("external_elective") or ext_inferred or "")
        ).strip()[:80]
        if not r1_ext_label and student_result.get("external_3rd"):
            r1_ext_label = ", ".join(f"{x} (3rd)" for x in student_result["external_3rd"])[:80]

        r1_math_raw = (
            student_result.get("round1MathModule")
            if "round1MathModule" in student_result
            else (
                student_result.get("assigned_math_module")
                if "assigned_math_module" in student_result
                else (
                    student_result.get("mathModule")
                    if "mathModule" in student_result
                    else student_result.get("math_module")
                )
            )
        )
        r1_math_mod = normalize_assigned_math_module(r1_math_raw)

        doc = {
            "studentId": sid,
            "round1Assignments": r1_list,
            "round1FreeBlock": r1_free,
            "round1ExternalLabel": r1_ext_label,
            "round1MathModule": r1_math_mod,
            "finalAssignments": None,
            "finalFreeBlock": None,
            "finalMathModule": None,
            "appealStatus": "",
            "appealExplanation": "",
            "publishedAt": ts,
        }
    else:
        # Preserve Round 1 assignments from round1_student, existing Firestore doc, or round1_slots_str
        raw_r1 = None
        r1_ext_label = ""
        r1_math_mod = ""
        if round1_student is not None:
            raw_r1 = (
                round1_student.get("round1_assignments")
                or round1_student.get("round1Assignments")
                or round1_student.get("assignments")
            )
            r1_ext_label = str(round1_student.get("external_elective") or "").strip()[:80]
            r1_math_mod = normalize_assigned_math_module(
                round1_student.get("assigned_math_module")
                if "assigned_math_module" in round1_student
                else (
                    round1_student.get("round1MathModule")
                    if "round1MathModule" in round1_student
                    else round1_student.get("math_module")
                )
            )
        elif existing_result_doc and existing_result_doc.get("round1Assignments"):
            raw_r1 = existing_result_doc.get("round1Assignments")
            r1_ext_label = str(existing_result_doc.get("round1ExternalLabel") or "").strip()[:80]
            r1_math_mod = normalize_assigned_math_module(existing_result_doc.get("round1MathModule"))
        elif student_result.get("round1_slots_str"):
            raw_r1 = _parse_slots_str_to_assignments(student_result["round1_slots_str"])
        elif student_result.get("round1Assignments") or student_result.get("round1_assignments"):
            raw_r1 = student_result.get("round1Assignments") or student_result.get("round1_assignments")

        if not r1_math_mod and ("round1_math_module" in student_result or "round1MathModule" in student_result):
            r1_math_mod = normalize_assigned_math_module(
                student_result.get("round1MathModule")
                if "round1MathModule" in student_result
                else student_result.get("round1_math_module")
            )

        r1_list, r1_free, r1_ext_inferred = _sanitize_assignment_list(raw_r1 or [])
        if not r1_ext_label:
            r1_ext_label = str(
                student_result.get("external_elective") or r1_ext_inferred or ""
            ).strip()[:80]

        raw_final = (
            student_result.get("finalAssignments")
            or student_result.get("assignments")
            or []
        )
        final_list, final_free, _ = _sanitize_assignment_list(raw_final)
        fin_math_raw = (
            student_result.get("finalMathModule")
            if "finalMathModule" in student_result
            else (
                student_result.get("assigned_math_module")
                if "assigned_math_module" in student_result
                else (
                    student_result.get("mathModule")
                    if "mathModule" in student_result
                    else student_result.get("math_module")
                )
            )
        )
        fin_math_mod = normalize_assigned_math_module(fin_math_raw)
        if not r1_math_mod and "round1_math_module" not in student_result and round1_student is None and existing_result_doc is None:
            r1_math_mod = fin_math_mod

        if appeal_audit_items is not None:
            ap_status, ap_expl = sanitize_appeal_explanation(appeal_audit_items)
        else:
            ap_status = str(student_result.get("appealStatus") or "").strip()[:48]
            ap_expl = str(student_result.get("appealExplanation") or "").strip()[:400]

        # Note silent block re-slot safely without exposing classmate/appeal details
        change_status = str(student_result.get("change_status") or "").strip()
        if not ap_status:
            if change_status == "Silent Block Re-slot":
                ap_status = "No Appeal"
                ap_expl = "All subjects unchanged; one or more subjects moved to a different timetable block."
            else:
                ap_status = "No Appeal"
                ap_expl = "Your Round 1 subject allocation is confirmed as final."

        doc = {
            "studentId": sid,
            "round1Assignments": r1_list,
            "round1FreeBlock": r1_free,
            "round1ExternalLabel": r1_ext_label,
            "round1MathModule": r1_math_mod,
            "finalAssignments": final_list,
            "finalFreeBlock": final_free,
            "finalMathModule": fin_math_mod,
            "appealStatus": ap_status,
            "appealExplanation": ap_expl,
            "publishedAt": ts,
        }

    if set(doc.keys()) != ALLOWED_RESULT_KEYS:
        raise PrivacyViolationError("Result document keys do not match whitelist.")
    assert_outbound_safe(doc, context=f"results/{sid}")
    return doc


# ---------------------------------------------------------------------------
# Cloud Firestore REST Client (Pure Stdlib)
# ---------------------------------------------------------------------------


_SYSTEM_CA_BUNDLE_PATHS: tuple[str, ...] = (
    "/etc/ssl/cert.pem",  # macOS
    "/etc/ssl/certs/ca-certificates.crt",  # Debian/Ubuntu
    "/etc/pki/tls/certs/ca-bundle.crt",  # RHEL/Fedora
    "/etc/ssl/ca-bundle.pem",  # openSUSE
)


def _build_verified_ssl_context() -> ssl.SSLContext:
    """Build a strictly verified TLS context with OS/certifi CA bundle fallback.

    Python.org macOS installers lack a default OpenSSL cert.pem until
    "Install Certificates.command" is run, leaving `ssl.create_default_context()`
    with zero root CAs. When that occurs, probe `SSL_CERT_FILE`, `certifi`, and
    standard OS CA bundle paths while preserving strict certificate and hostname
    verification.
    """
    ctx = ssl.create_default_context()
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.check_hostname = True
    if not ctx.get_ca_certs():
        candidates: list[str] = []
        env_ca = (os.environ.get("SSL_CERT_FILE") or "").strip()
        if env_ca:
            candidates.append(env_ca)
        try:
            import certifi  # type: ignore[import-not-found]
        except ImportError:
            pass
        else:
            try:
                certifi_ca = str(certifi.where() or "").strip()
            except Exception:
                certifi_ca = ""
            if certifi_ca:
                candidates.append(certifi_ca)
        candidates.extend(_SYSTEM_CA_BUNDLE_PATHS)

        seen: set[str] = set()
        for raw_path in candidates:
            if not raw_path or raw_path in seen:
                continue
            seen.add(raw_path)
            try:
                ca_path = Path(raw_path)
                if not ca_path.is_file() or not os.access(ca_path, os.R_OK):
                    continue
                ctx.load_verify_locations(cafile=str(ca_path))
            except (OSError, ValueError, ssl.SSLError):
                continue
            if ctx.get_ca_certs():
                break
    return ctx


class FirestoreRestClient:
    """Minimal Cloud Firestore v1 REST client using Python stdlib `urllib.request`."""

    def __init__(
        self,
        project_id: str,
        id_token: str = "",
        base_url: str | None = None,
        timeout: float = 20.0,
        use_batch_commit: bool = True,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self.project_id = str(project_id or "").strip()
        if not self.project_id:
            raise ValueError("Firebase projectId is required.")
        self.id_token = str(id_token or "").strip()
        default_base = (
            f"https://firestore.googleapis.com/v1/projects/{urllib.parse.quote(self.project_id)}"
            "/databases/(default)/documents"
        )
        self.base_url = (base_url or default_base).rstrip("/")
        self.doc_name_prefix = f"projects/{self.project_id}/databases/(default)/documents"
        self.timeout = float(timeout)
        self.use_batch_commit = bool(use_batch_commit)
        self._ssl_context = ssl_context if ssl_context is not None else _build_verified_ssl_context()

    def _headers(self, has_body: bool = False) -> dict[str, str]:
        hdrs: dict[str, str] = {"Accept": "application/json"}
        if has_body:
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        if self.id_token:
            hdrs["Authorization"] = f"Bearer {self.id_token}"
        return hdrs

    def _request_json(
        self,
        method: str,
        url: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            url,
            data=raw,
            headers=self._headers(has_body=(raw is not None)),
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl_context) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body) if body.strip() else {}
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            detail = err_body
            try:
                parsed = json.loads(err_body)
                if isinstance(parsed, dict) and "error" in parsed:
                    eobj = parsed["error"]
                    detail = eobj.get("message") if isinstance(eobj, dict) else str(eobj)
            except Exception:
                pass
            raise FirestoreError(
                f"Firestore {method} failed ({exc.code}): {detail}",
                status_code=exc.code,
                body=err_body,
            ) from exc
        except urllib.error.URLError as exc:
            raise FirestoreError(f"Could not reach Firestore: {exc.reason}") from exc

    def _doc_url(self, doc_path: str) -> str:
        clean = "/".join(urllib.parse.quote(seg, safe="") for seg in doc_path.strip("/").split("/") if seg)
        return f"{self.base_url}/{clean}"

    def get_doc(self, doc_path: str) -> dict[str, Any] | None:
        try:
            raw_doc = self._request_json("GET", self._doc_url(doc_path))
            return firestore_doc_to_py(raw_doc)
        except FirestoreError as exc:
            if exc.status_code == 404:
                return None
            raise

    def patch_doc(
        self,
        doc_path: str,
        data: dict[str, Any],
        update_mask: list[str] | None = None,
    ) -> dict[str, Any]:
        assert_outbound_safe(data, context=doc_path)
        url = self._doc_url(doc_path)
        if update_mask:
            qs = "&".join(
                f"updateMask.fieldPaths={urllib.parse.quote(f, safe='')}" for f in update_mask
            )
            url = f"{url}?{qs}"
        body = {"fields": py_to_firestore_fields(data)}
        raw_doc = self._request_json("PATCH", url, body)
        return firestore_doc_to_py(raw_doc) if raw_doc else strip_for_json(data)

    def create_doc(
        self,
        collection_path: str,
        data: dict[str, Any],
        document_id: str | None = None,
    ) -> dict[str, Any]:
        assert_outbound_safe(data, context=collection_path)
        url = self._doc_url(collection_path)
        if document_id:
            url = f"{url}?documentId={urllib.parse.quote(str(document_id), safe='')}"
        body = {"fields": py_to_firestore_fields(data)}
        raw_doc = self._request_json("POST", url, body)
        return firestore_doc_to_py(raw_doc) if raw_doc else strip_for_json(data)

    def delete_doc(self, doc_path: str) -> bool:
        try:
            self._request_json("DELETE", self._doc_url(doc_path))
            return True
        except FirestoreError as exc:
            if exc.status_code == 404:
                return False
            raise

    def list_docs(self, collection_path: str, page_size: int = 300) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        page_token: str | None = None
        base = self._doc_url(collection_path)
        while True:
            params = {"pageSize": str(page_size)}
            if page_token:
                params["pageToken"] = page_token
            url = f"{base}?{urllib.parse.urlencode(params)}"
            try:
                resp = self._request_json("GET", url)
            except FirestoreError as exc:
                if exc.status_code == 404:
                    return []
                raise
            for raw_doc in resp.get("documents") or []:
                item = firestore_doc_to_py(raw_doc)
                doc_id = extract_doc_id(raw_doc)
                if doc_id and "studentId" not in item and collection_path in (
                    "students",
                    "submissions",
                    "results",
                    "appeals",
                ):
                    item["studentId"] = doc_id
                results.append(item)
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return results

    def list_doc_ids(self, collection_path: str, page_size: int = 300) -> list[str]:
        """Return every document ID present in `collection_path` (paginated)."""
        doc_ids: list[str] = []
        page_token: str | None = None
        base = self._doc_url(collection_path)
        while True:
            params = {"pageSize": str(page_size)}
            if page_token:
                params["pageToken"] = page_token
            url = f"{base}?{urllib.parse.urlencode(params)}"
            try:
                resp = self._request_json("GET", url)
            except FirestoreError as exc:
                if exc.status_code == 404:
                    return []
                raise
            for raw_doc in resp.get("documents") or []:
                doc_id = extract_doc_id(raw_doc)
                if doc_id:
                    doc_ids.append(doc_id)
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return doc_ids

    # Cloud Firestore Security Rules cap cross-document exists()/get() reads at 20
    # per :commit batch. Co-teachers in /config/admins trigger 2 lookups per doc
    # inside isTeacher(), so 8 docs/sub-batch (16 <= 20) stays safely under the cap.
    RULES_READ_SAFE_BATCH_SIZE = 8

    def batch_write_docs(
        self,
        items: list[tuple[str, dict[str, Any]]],
        chunk_size: int = 200,
    ) -> int:
        if not items:
            return 0
        for doc_path, data in items:
            assert_outbound_safe(data, context=doc_path)

        if self.use_batch_commit:
            commit_url = f"{self.base_url}:commit"
            safe_sub_size = self.RULES_READ_SAFE_BATCH_SIZE
            active_chunk_size = max(1, int(chunk_size))
            written = 0
            start = 0
            try:
                while start < len(items):
                    chunk = items[start : start + active_chunk_size]
                    writes = []
                    for doc_path, data in chunk:
                        clean_path = doc_path.strip("/")
                        writes.append(
                            {
                                "update": {
                                    "name": f"{self.doc_name_prefix}/{clean_path}",
                                    "fields": py_to_firestore_fields(data),
                                }
                            }
                        )
                    try:
                        self._request_json("POST", commit_url, {"writes": writes})
                        written += len(chunk)
                    except FirestoreError as chunk_exc:
                        if chunk_exc.status_code != 403 or len(chunk) <= safe_sub_size:
                            raise
                        for sub_start in range(0, len(writes), safe_sub_size):
                            sub_writes = writes[sub_start : sub_start + safe_sub_size]
                            self._request_json("POST", commit_url, {"writes": sub_writes})
                            written += len(sub_writes)
                        active_chunk_size = safe_sub_size
                    start += len(chunk)
                return written
            except FirestoreError as exc:
                if exc.status_code not in (404, 405, 501):
                    raise
                # Fall back to sequential PATCH for mock servers without :commit
                self.use_batch_commit = False

        written = 0
        for doc_path, data in items:
            self.patch_doc(doc_path, data)
            written += 1
        return written


# ---------------------------------------------------------------------------
# Local In-Memory Simulator Store (mirrors Firestore collections + rules)
# ---------------------------------------------------------------------------


class LocalPortalStore:
    """Thread-safe local simulator matching FirestoreRestClient interface & rules."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._collections: dict[str, dict[str, dict[str, Any]]] = {
            "config": {},
            "students": {},
            "submissions": {},
            "results": {},
            "appeals": {},
            "auditLogs": {},
        }
        self._initialized = False

    @property
    def is_initialized(self) -> bool:
        with self._lock:
            return self._initialized

    def reset(self) -> None:
        with self._lock:
            for col in self._collections.values():
                col.clear()
            self._initialized = False

    def _split_path(self, doc_path: str) -> tuple[str, str]:
        parts = [p for p in doc_path.strip("/").split("/") if p]
        if len(parts) == 4 and parts[0] == "selection":
            return "/".join(parts[:-1]), parts[-1]
        if len(parts) != 2:
            raise ValueError(f"Expected 'collection/docId' path, got '{doc_path}'.")
        return parts[0], parts[1]

    def get_doc(self, doc_path: str) -> dict[str, Any] | None:
        col, doc_id = self._split_path(doc_path)
        with self._lock:
            doc = self._collections.get(col, {}).get(doc_id)
            return copy.deepcopy(doc) if doc is not None else None

    def patch_doc(
        self,
        doc_path: str,
        data: dict[str, Any],
        update_mask: list[str] | None = None,
    ) -> dict[str, Any]:
        assert_outbound_safe(data, context=doc_path)
        col, doc_id = self._split_path(doc_path)
        plain = strip_for_json(copy.deepcopy(data))
        with self._lock:
            bucket = self._collections.setdefault(col, {})
            if update_mask and doc_id in bucket:
                merged = copy.deepcopy(bucket[doc_id])
                for key in update_mask:
                    if key in plain:
                        merged[key] = plain[key]
                bucket[doc_id] = merged
            else:
                bucket[doc_id] = plain
            if col in ("config", "students"):
                self._initialized = True
            return copy.deepcopy(bucket[doc_id])

    def create_doc(
        self,
        collection_path: str,
        data: dict[str, Any],
        document_id: str | None = None,
    ) -> dict[str, Any]:
        assert_outbound_safe(data, context=collection_path)
        col = collection_path.strip("/")
        doc_id = str(document_id or uuid.uuid4().hex[:16])
        plain = strip_for_json(copy.deepcopy(data))
        with self._lock:
            bucket = self._collections.setdefault(col, {})
            bucket[doc_id] = plain
            return copy.deepcopy(plain)

    def delete_doc(self, doc_path: str) -> bool:
        col, doc_id = self._split_path(doc_path)
        with self._lock:
            bucket = self._collections.get(col, {})
            return bucket.pop(doc_id, None) is not None

    def list_docs(self, collection_path: str, page_size: int = 300) -> list[dict[str, Any]]:
        col = collection_path.strip("/")
        with self._lock:
            bucket = self._collections.get(col, {})
            return [copy.deepcopy(v) for v in bucket.values()]

    def list_doc_ids(self, collection_path: str, page_size: int = 300) -> list[str]:
        col = collection_path.strip("/")
        with self._lock:
            bucket = self._collections.get(col, {})
            return list(bucket.keys())

    def batch_write_docs(
        self,
        items: list[tuple[str, dict[str, Any]]],
        chunk_size: int = 200,
    ) -> int:
        for doc_path, data in items:
            self.patch_doc(doc_path, data)
        return len(items)

    def normalize_submissions_for_offered(
        self,
        old_offered: list[str],
        new_offered: list[str],
    ) -> int:
        """Remap stored simulator Stage 1 submissions when offeredSubjects changes."""
        old_norm = normalize_offered_subjects(old_offered)
        new_norm = normalize_offered_subjects(new_offered)
        if not old_norm or not new_norm or old_norm == new_norm:
            return 0
        updated = 0
        with self._lock:
            subs = self._collections.get("submissions", {})
            for doc in subs.values():
                remapped = remap_ranks_for_offered_subjects(doc.get("ranks"), old_norm, new_norm)
                if remapped is not None:
                    doc["ranks"] = remapped
                    updated += 1
        return updated

    def sync_offered_subjects(
        self,
        offered_subjects: list[str],
        *,
        school_year: str | None = None,
        default_stage: str = "stage1_open",
        normalize_submissions: bool = True,
    ) -> dict[str, Any]:
        """Update local `/config/public.offeredSubjects` and normalize stored submissions."""
        new_offered = normalize_offered_subjects(offered_subjects)
        existing = self.get_doc("config/public")
        if cycle.is_cycle(existing):
            return {"ok": True, "config": existing, "offeredSubjects": existing["offeredSubjects"],
                    "previousOfferedSubjects": existing["offeredSubjects"], "normalized_submissions": 0}
        old_offered = normalize_offered_subjects((existing or {}).get("offeredSubjects") or [])
        base: dict[str, Any] = (
            dict(existing)
            if existing is not None
            else {
                "schoolYear": str(school_year or "2026-2027").strip() or "2026-2027",
                "external3rdOptions": list(DEFAULT_EXTERNAL_3RD_OPTIONS),
                "external4thOptions": list(DEFAULT_EXTERNAL_4TH_OPTIONS),
                "askMathModule": True,
                "stage": default_stage,
                "stage1Deadline": None,
                "stage2Deadline": None,
                "announcement": "",
            }
        )
        if school_year and str(school_year).strip() and existing is None:
            base["schoolYear"] = str(school_year).strip()
        base["offeredSubjects"] = new_offered
        saved = self.patch_doc("config/public", sanitize_public_config_doc(base))
        norm_count = (
            self.normalize_submissions_for_offered(old_offered, new_offered)
            if normalize_submissions and old_offered and new_offered and old_offered != new_offered
            else 0
        )
        return {
            "ok": True,
            "config": strip_for_json(saved),
            "offeredSubjects": list(saved.get("offeredSubjects") or []),
            "previousOfferedSubjects": old_offered,
            "normalized_submissions": norm_count,
            "synced_at": utc_now_iso(),
        }

    # --- Student-scoped simulator operations enforcing firestore.rules invariants ---

    def _require_student(self, student_id: str, email: str | None = None) -> dict[str, Any]:
        sid = _clean_student_id(student_id)
        stu = self.get_doc(f"students/{sid}")
        if stu is None:
            raise PermissionError(f"Student '{sid}' not found in portal roster.")
        if email:
            em = email.strip().lower()
            expected = str(stu.get("email") or "").strip().lower()
            fallback = f"s{sid.lower()}@{DEFAULT_SCHOOL_DOMAIN}"
            if em != expected and em != fallback:
                raise PermissionError("PERMISSION_DENIED: Email does not match student record.")
        return stu

    def _check_window(self, expected_stage: str, deadline_field: str) -> dict[str, Any]:
        pub = cycle.current(self.get_doc("config/public"))
        if not pub:
            raise PermissionError("Portal configuration is not initialized.")
        allowed = cycle.CHOICES if expected_stage == "stage1_open" else ("form_c",)
        if pub.get("stage") not in (expected_stage, *allowed):
            raise PermissionError(
                f"Portal window is currently '{STAGE_LABELS.get(pub.get('stage', 'closed'), pub.get('stage'))}'."
            )
        if pub.get("mockOpens"):
            cycle.check_date(pub)
            return pub
        dl = _parse_iso_dt(pub.get(deadline_field))
        if dl is not None and datetime.now(timezone.utc) > dl:
            raise PermissionError("The submission deadline has passed.")
        return pub

    def student_submit_stage1(
        self,
        student_id: str,
        payload: dict[str, Any],
        email: str | None = None,
    ) -> dict[str, Any]:
        stu = self._require_student(student_id, email=email)
        pub = self._check_window("stage1_open", "stage1Deadline")
        subjects = normalize_offered_subjects(pub.get("offeredSubjects") or [])
        if any(cycle.is_visual_arts(s) for s in subjects):
            raise ValueError("Ask your teacher to update the list of school electives before submitting.")
        m = len(subjects)
        int_ranks = validate_choice_submission(payload, subjects)

        raw_math_mod = str(payload.get("mathModule") or "").strip()[:120]
        if raw_math_mod not in VALID_MATH_MODULES:
            math_mod = normalize_math_module_choice(raw_math_mod)
            if raw_math_mod and not math_mod and not is_explicit_math_none(raw_math_mod):
                raise ValueError(f"Unsupported mathModule choice '{raw_math_mod}'.")
        else:
            math_mod = raw_math_mod
        canon_math = normalize_math_module_choice(math_mod)
        pub_m1_cap = normalize_math_module_cap(pub.get("m1Cap"), default=DEFAULT_MATH_MODULE_CAP)
        pub_m2_cap = normalize_math_module_cap(pub.get("m2Cap"), default=DEFAULT_MATH_MODULE_CAP)
        if pub.get("askMathModule") is not False:
            if "M1" in canon_math and pub_m1_cap == 0:
                raise ValueError("M1 is not currently offered (capacity is 0).")
            if "M2" in canon_math and pub_m2_cap == 0:
                raise ValueError("M2 is not currently offered (capacity is 0).")
        ext3 = str(payload.get("external3rd") or "").strip()[:120]
        ext4 = str(payload.get("external4th") or "").strip()[:120]
        note = str(payload.get("clientNote") or "").strip()[:120]

        if ext3.lower() == "none":
            ext3 = ""
        if ext4.lower() == "none":
            ext4 = ""
        if ext3 and ext4 and ext3.lower() == ext4.lower():
            raise ValueError(f"Cannot select '{ext3}' as both External 3rd and External 4th elective.")

        has_parent_flag = "parentDiscussed" in payload
        if has_parent_flag and payload.get("parentDiscussed") is not True:
            raise ValueError(
                "Confirm that you have discussed your choices with your parent or guardian before submitting."
            )

        now = utc_now_iso()
        cycle.validate_combination(pub, ext3, ext4)
        collection = cycle.collection(pub, "submissions")
        if cycle.is_cycle(pub):
            if not payload.get("parentDiscussed"):
                raise ValueError("Confirm the discussion with your parent or guardian.")
            if payload.get("phase") != pub["stage"] or payload.get("schoolYear") != pub["schoolYear"]:
                raise ValueError("The form has changed. Refresh before submitting.")
            if pub["stage"] == "amendment":
                if not self.get_doc(f"{collection}/{stu['studentId']}"):
                    raise ValueError("An amendment requires an existing official submission.")
                collection = cycle.collection(pub, "amendments")
        path = f"{collection}/{stu['studentId']}"
        existing = self.get_doc(path)
        doc: dict[str, Any] = {
            "studentId": stu["studentId"],
            "email": stu["email"],
            "ranks": int_ranks,
            "mathModule": math_mod,
            "external3rd": ext3,
            "external4th": ext4,
            "clientNote": note,
            "submittedAt": existing["submittedAt"] if existing and existing.get("submittedAt") else now,
            "updatedAt": now,
        }
        if has_parent_flag:
            doc["parentDiscussed"] = True
        elif existing and isinstance(existing.get("parentDiscussed"), bool):
            doc["parentDiscussed"] = existing["parentDiscussed"]
        self.patch_doc(path, doc)

        base_blocks_raw = pub.get("inSchoolBlocks") or pub.get("blockCount") or 3
        try:
            base_blocks = int(base_blocks_raw)
        except (TypeError, ValueError):
            base_blocks = 3
        if base_blocks < 1 or base_blocks > 5:
            base_blocks = 3
        primary_k = min(m, max(1, base_blocks - 1) if ext3 else base_blocks)
        top_choices = [
            subjects[idx]
            for r in range(1, primary_k + 1)
            for idx, val in enumerate(int_ranks)
            if val == r
        ]
        self.create_doc(
            "auditLogs",
            {
                "studentId": stu["studentId"],
                "email": stu["email"],
                "action": "stage1_update" if existing else "stage1_submit",
                "stage": pub["stage"],
                "summary": f"Top {primary_k} in-school: {', '.join(top_choices)}"
                + (f" | Ext3: {ext3}" if ext3 else "")
                + (f" | Ext4: {ext4}" if ext4 else ""),
                "createdAt": now,
            },
        )
        return doc

    def student_submit_appeal(
        self,
        student_id: str,
        payload: dict[str, Any],
        email: str | None = None,
    ) -> dict[str, Any]:
        if "override" in payload:
            raise PermissionError("PERMISSION_DENIED: Students cannot set override flags.")
        stu = self._require_student(student_id, email=email)
        pub = self._check_window("stage2_open", "stage2Deadline")
        offered_set = set(normalize_offered_subjects(pub.get("offeredSubjects") or []))

        drop_s = str(payload.get("dropSubject") or "").strip()[:80]
        add_s = str(payload.get("addSubject") or "").strip()[:80]
        backup_s = str(payload.get("backupAdd") or "").strip()[:80] or None
        drop_2 = str(payload.get("dropSubject2") or "").strip()[:80] or None
        add_2 = str(payload.get("addSubject2") or "").strip()[:80] or None
        if any(cycle.is_visual_arts(s) for s in (add_s, backup_s, add_2)):
            raise ValueError("Visual Arts is not currently offered.")
        raw_math_ap = str(payload.get("mathAppeal") or "").strip()[:40]
        note = str(payload.get("note") or "").strip()

        has_elec = bool(drop_s or add_s)
        if (drop_s and not add_s) or (add_s and not drop_s):
            raise ValueError("Both Drop and Add subjects are required for an elective change.")

        math_ap = ""
        res_doc = self.get_doc(f"{cycle.collection(pub, 'results')}/{stu['studentId']}")
        if cycle.is_cycle(pub):
            if not res_doc or payload.get("phase") != pub["stage"] or payload.get("schoolYear") != pub["schoolYear"]:
                raise ValueError("Refresh your July allocation before applying for a change.")
            if ADD_EXTERNAL_3RD in (add_s, add_2):
                submission = cycle.student_records(self, pub, stu["studentId"])["submission"] or {}
                if submission.get("external4th"):
                    raise ValueError("A fourth external elective cannot be combined with an external third.")
            if payload.get("parentDiscussed") is not True:
                raise ValueError("Confirm the discussion with your parent or guardian.")
        r1_math = normalize_assigned_math_module(res_doc.get("round1MathModule") if res_doc else "")
        if raw_math_ap:
            if res_doc is not None and "round1MathModule" in res_doc:
                math_ap, err_m = normalize_math_appeal(raw_math_ap, current_module=r1_math)
                if err_m:
                    raise ValueError(err_m)
            else:
                if raw_math_ap not in VALID_MATH_APPEALS:
                    raise ValueError(f"Unsupported Math module appeal '{raw_math_ap}'.")
                math_ap = raw_math_ap
            pub_m1_cap = normalize_math_module_cap(pub.get("m1Cap"), default=DEFAULT_MATH_MODULE_CAP)
            pub_m2_cap = normalize_math_module_cap(pub.get("m2Cap"), default=DEFAULT_MATH_MODULE_CAP)
            if math_ap in ("add_m1", "add_m1_b2", "add_m2_b1", "switch_m2_m1") and pub_m1_cap == 0:
                raise ValueError("M1 is closed (capacity is 0).")
            if math_ap in ("add_m2", "add_m1_b2", "add_m2_b1", "switch_m1_m2") and pub_m2_cap == 0:
                raise ValueError("M2 is closed (capacity is 0).")

        if not has_elec and not math_ap:
            raise ValueError("Select a Drop and Add subject pair or a Mathematics module appeal.")

        if has_elec:
            if drop_s == add_s:
                raise ValueError("Drop subject and Add subject must be different.")
            if drop_s == DROP_NONE and add_s == ADD_EXTERNAL_3RD:
                raise ValueError("Cannot drop a free block and add External 3rd (free block).")
            if offered_set:
                if add_s != ADD_EXTERNAL_3RD and add_s not in offered_set:
                    raise ValueError(f"Add subject '{add_s}' is not currently offered.")
                if backup_s and backup_s not in offered_set:
                    raise ValueError(f"Backup Add subject '{backup_s}' is not currently offered.")
                if add_2 and add_2 != ADD_EXTERNAL_3RD and add_2 not in offered_set:
                    raise ValueError(f"Second pair Add subject '{add_2}' is not currently offered.")
            if backup_s and backup_s in (drop_s, add_s):
                raise ValueError("Backup Add subject must differ from Drop and primary Add.")
            if (drop_2 and not add_2) or (add_2 and not drop_2):
                raise ValueError("Second appeal pair must specify both Drop and Add subjects.")
            if drop_2 and add_2 and drop_2 == add_2:
                raise ValueError("Second pair Drop and Add subjects must be different.")
        else:
            if backup_s or drop_2 or add_2:
                raise ValueError("Backup Add and second pair require a primary Drop and Add subject pair.")
        if not note:
            raise ValueError("Enter a justification for your appeal before submitting.")
        if len(note) > 300:
            raise ValueError("Justification must be 300 characters or fewer.")

        has_parent_flag = "parentDiscussed" in payload
        if has_parent_flag and payload.get("parentDiscussed") is not True:
            raise ValueError(
                "Confirm that you have discussed this appeal with your parent or guardian before submitting."
            )

        now = utc_now_iso()
        path = f"{cycle.collection(pub, 'appeals')}/{stu['studentId']}"
        existing = self.get_doc(path)
        doc: dict[str, Any] = {
            "studentId": stu["studentId"],
            "email": stu["email"],
            "dropSubject": drop_s,
            "addSubject": add_s,
            "backupAdd": backup_s,
            "dropSubject2": drop_2,
            "addSubject2": add_2,
            "mathAppeal": math_ap,
            "note": note,
            "submittedAt": existing["submittedAt"] if existing and existing.get("submittedAt") else now,
            "updatedAt": now,
        }
        if has_parent_flag:
            doc["parentDiscussed"] = True
        elif existing and isinstance(existing.get("parentDiscussed"), bool):
            doc["parentDiscussed"] = existing["parentDiscussed"]
        self.patch_doc(path, doc)
        sum_parts: list[str] = []
        if has_elec:
            e_part = f"{drop_s} -> {add_s}"
            if backup_s:
                e_part += f" (backup: {backup_s})"
            if drop_2 and add_2:
                e_part += f"; {drop_2} -> {add_2}"
            sum_parts.append(e_part)
        if math_ap:
            sum_parts.append(f"Math: {format_math_appeal_display(math_ap, r1_math)}")
        self.create_doc(
            "auditLogs",
            {
                "studentId": stu["studentId"],
                "email": stu["email"],
                "action": "stage2_update" if existing else "stage2_submit",
                "stage": pub["stage"],
                "summary": " | ".join(sum_parts)[:400],
                "createdAt": now,
            },
        )
        return doc

    def student_withdraw_appeal(self, student_id: str, email: str | None = None) -> bool:
        stu = self._require_student(student_id, email=email)
        pub = self._check_window("stage2_open", "stage2Deadline")
        deleted = self.delete_doc(f"{cycle.collection(pub, 'appeals')}/{stu['studentId']}")
        if deleted:
            self.create_doc(
                "auditLogs",
                {
                    "studentId": stu["studentId"],
                    "email": stu["email"],
                    "action": "stage2_withdraw",
                    "stage": pub["stage"],
                    "summary": "Withdrew Stage 2 drop/add appeal.",
                    "createdAt": utc_now_iso(),
                },
            )
        return deleted


# ---------------------------------------------------------------------------
# High-Level Teacher Sync Orchestrators
# ---------------------------------------------------------------------------


def push_portal_config(
    client: FirestoreRestClient | LocalPortalStore,
    config: dict[str, Any],
    admin_emails: list[str] | None = None,
) -> dict[str, Any]:
    """Push sanitized `/config/public` (and optionally `/config/admins`) to Firestore."""
    if config.get("annualSchedule"):
        previous = client.get_doc("config/public") or {}
        same_year = previous.get("schoolYear") == config.get("schoolYear")
        stage = "form_a"
        if same_year and cycle.is_cycle(previous):
            stage = previous["stage"]
            if stage == "form_c":
                stage = "allocated"
            elif stage in ("form_b", "amendment"):
                if stage == "amendment" or client.list_doc_ids(cycle.collection(previous, "amendments")):
                    raise ValueError("Finish the existing amended allocation before scheduling another year.")
                stage = "mock_results" if client.list_doc_ids(cycle.collection(previous, "mockResults")) else "form_a"
        # Older workbenches only send deadlines. Keep any custom opening times.
        if same_year and previous.get("mockOpens"):
            opening_keys = ("mockOpens", "officialOpens", "appealOpens")
            config = {key: previous[key] for key in opening_keys if key in previous} | config
        config = {**config, "stage": stage}
    clean_pub = sanitize_public_config_doc(config)
    if config.get("annualSchedule"):
        current_phase = cycle.current(clean_pub)["stage"]
        clean_pub["announcementPhase"] = "allocated" if current_phase == "form_c" else current_phase
    old_offered = (
        normalize_offered_subjects((client.get_doc("config/public") or {}).get("offeredSubjects") or [])
        if isinstance(client, LocalPortalStore)
        else []
    )
    cycle.prepare_phase(client, clean_pub)
    saved_pub = client.patch_doc("config/public", clean_pub)
    if (
        isinstance(client, LocalPortalStore)
        and not cycle.is_cycle(clean_pub)
        and old_offered
        and clean_pub["offeredSubjects"]
        and old_offered != clean_pub["offeredSubjects"]
    ):
        client.normalize_submissions_for_offered(old_offered, clean_pub["offeredSubjects"])

    saved_admins: dict[str, Any] | None = None
    if admin_emails is not None:
        cleaned_emails = sorted(
            {
                str(e).strip().lower()
                for e in [*admin_emails, DEFAULT_BOOTSTRAP_ADMIN]
                if str(e).strip() and "@" in str(e)
            }
        )
        admin_doc = {"emails": cleaned_emails, "updatedAt": FirestoreTimestamp(utc_now_iso())}
        assert_outbound_safe(admin_doc, context="config/admins")
        saved_admins = client.patch_doc("config/admins", admin_doc)

    return {
        "ok": True,
        "config": strip_for_json(saved_pub),
        "admins": strip_for_json(saved_admins) if saved_admins is not None else None,
        "synced_at": utc_now_iso(),
    }


def push_roster(
    client: FirestoreRestClient | LocalPortalStore,
    students: list[dict[str, Any]],
    *,
    excluded_ids: list[str] | set[str] | None = None,
    domain: str = DEFAULT_SCHOOL_DOMAIN,
    include_excluded: bool = False,
) -> dict[str, Any]:
    """Push sanitized `/students/{studentId}` roster documents (ZERO marks or ranks)."""
    excl_set = {_clean_student_id(x) for x in (excluded_ids or []) if _clean_student_id(x)}
    items: list[tuple[str, dict[str, Any]]] = []
    skipped_excluded = 0
    seen_ids: set[str] = set()

    for st in students or []:
        sid = _clean_student_id(
            st.get("studentId")
            if st.get("studentId") not in (None, "")
            else (st.get("id_str") if st.get("id_str") not in (None, "") else st.get("id"))
        )
        if not sid or sid in seen_ids:
            continue
        if not include_excluded and (sid in excl_set or bool(st.get("excluded"))):
            skipped_excluded += 1
            continue
        clean_doc = sanitize_student_roster_doc(st, domain=domain, include_excluded=include_excluded)
        if clean_doc is None:
            skipped_excluded += 1
            continue
        seen_ids.add(sid)
        items.append((f"students/{sid}", clean_doc))

    written = client.batch_write_docs(items)
    return {
        "ok": True,
        "pushed_count": written,
        "skipped_excluded": skipped_excluded,
        "synced_at": utc_now_iso(),
    }


def _extract_first_external(student: dict[str, Any], camel_key: str, snake_key: str) -> str:
    raw = student.get(camel_key)
    if raw is None:
        raw = student.get(snake_key)
    val = ""
    if isinstance(raw, (list, tuple)):
        for item in raw:
            cleaned = str(item or "").strip()
            if cleaned and cleaned.lower() != "none":
                val = cleaned
                break
    else:
        cleaned = str(raw or "").strip()
        if cleaned and cleaned.lower() != "none":
            val = cleaned
    return val[:120]


def push_submissions_from_cohort(
    client: FirestoreRestClient | LocalPortalStore,
    students: list[dict[str, Any]],
    *,
    offered_subjects: list[str],
    all_subjects: list[str] | None = None,
    excluded_ids: list[str] | set[str] | None = None,
    domain: str = DEFAULT_SCHOOL_DOMAIN,
    overwrite_existing: bool = False,
) -> dict[str, Any]:
    """Seed sanitized `/submissions/{studentId}` documents from local cohort rankings.

    Skips excluded students, rows without a valid complete rank permutation, and
    (by default, `overwrite_existing=False`) any student who already has a submission.
    Remaps rank permutations via `remap_ranks_for_offered_subjects` whenever
    `offered_subjects` differs from `all_subjects` (e.g. when a 0-class subject is off).
    """
    offered = normalize_offered_subjects(offered_subjects)
    if not offered:
        raise ValueError("At least one offered subject is required to push file choices.")
    source_subjects = (
        normalize_offered_subjects(all_subjects)
        if all_subjects is not None
        else list(offered)
    )
    excl_set = {_clean_student_id(x) for x in (excluded_ids or []) if _clean_student_id(x)}

    config = cycle.current(client.get_doc("config/public")) or {}
    cycle.check_date(config)
    destination = cycle.collection(config, "submissions")
    if cycle.is_cycle(config) and config["stage"] not in ("form_a", "form_b"):
        raise ValueError("Import file choices only while choices are open.")
    existing_ids: set[str] = set()
    if not overwrite_existing:
        if hasattr(client, "list_doc_ids"):
            for doc_id in client.list_doc_ids(destination):
                esid = _clean_student_id(doc_id)
                if esid:
                    existing_ids.add(esid)
        else:
            for existing_doc in client.list_docs(destination):
                esid = _clean_student_id(existing_doc.get("studentId"))
                if esid:
                    existing_ids.add(esid)

    now_ts = FirestoreTimestamp(utc_now_iso())
    items: list[tuple[str, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    skipped_excluded = 0
    skipped_existing = 0
    skipped_invalid = 0
    remapped_count = 0

    for st in students or []:
        if not isinstance(st, dict):
            skipped_invalid += 1
            continue
        sid = _clean_student_id(
            st.get("studentId")
            if st.get("studentId") not in (None, "")
            else (st.get("id_str") if st.get("id_str") not in (None, "") else st.get("id"))
        )
        if not sid or sid in seen_ids:
            continue
        if sid in excl_set or bool(st.get("excluded")):
            skipped_excluded += 1
            continue
        if not overwrite_existing and sid in existing_ids:
            skipped_existing += 1
            seen_ids.add(sid)
            continue

        raw_ranks = st.get("ranks")
        if not isinstance(raw_ranks, list) or len(raw_ranks) == 0:
            skipped_invalid += 1
            continue
        int_ranks: list[int] = []
        ranks_ok = True
        for r in raw_ranks:
            if isinstance(r, bool) or not isinstance(r, int):
                ranks_ok = False
                break
            int_ranks.append(r)
        if not ranks_ok:
            skipped_invalid += 1
            continue

        final_ranks: list[int] | None = None
        needs_remap = (
            len(source_subjects) > 0
            and len(int_ranks) == len(source_subjects)
            and [s.lower() for s in source_subjects] != [s.lower() for s in offered]
        )
        if needs_remap:
            final_ranks = remap_ranks_for_offered_subjects(int_ranks, source_subjects, offered)
            if final_ranks is not None:
                remapped_count += 1
        elif len(int_ranks) == len(offered):
            try:
                final_ranks = validate_choice_submission({"ranks": int_ranks}, offered)
            except ValueError:
                final_ranks = None

        if final_ranks is None:
            skipped_invalid += 1
            continue

        ext3 = _extract_first_external(st, "external3rd", "external_3rd")
        ext4 = _extract_first_external(st, "external4th", "external_4th")
        try:
            cycle.validate_combination(config, ext3, ext4)
        except ValueError:
            skipped_invalid += 1
            continue
        raw_math = (
            st.get("mathModule")
            if st.get("mathModule") not in (None, "")
            else (
                st.get("math_module_choice")
                if st.get("math_module_choice") not in (None, "")
                else st.get("math_module")
            )
        )
        math_mod = normalize_math_module_choice(raw_math) or "Neither"
        in_school_blocks = 2 if ext3 else min(3, len(offered))
        email = _derive_student_email(sid, st.get("email"), domain=domain)[:120]

        doc: dict[str, Any] = {
            "studentId": sid,
            "email": email,
            "ranks": final_ranks,
            "mathModule": math_mod,
            "external3rd": ext3,
            "external4th": ext4,
            "inSchoolBlocks": in_school_blocks,
            "submittedAt": now_ts,
            "updatedAt": now_ts,
        }
        if set(doc.keys()) - ALLOWED_SUBMISSION_KEYS:
            raise PrivacyViolationError("Submission document keys do not match whitelist.")
        assert_outbound_safe(doc, context=f"submissions/{sid}")
        seen_ids.add(sid)
        items.append((f"{destination}/{sid}", doc))

    written = client.batch_write_docs(items)
    return {
        "ok": True,
        "pushed_count": written,
        "skipped_existing": skipped_existing,
        "skipped_excluded": skipped_excluded,
        "skipped_invalid": skipped_invalid,
        "remapped_count": remapped_count,
        "offered_subjects": offered,
        "synced_at": utc_now_iso(),
    }


def clear_portal_data(
    client: FirestoreRestClient | LocalPortalStore,
    *,
    clear_results: bool = True,
    close_stage: bool = False,
) -> dict[str, Any]:
    """Delete documents in `students`, `submissions`, `results`, and `appeals`.

    Strictly preserves `/auditLogs` (append-only) and `/config/admins`.
    """
    if cycle.is_cycle(client.get_doc("config/public")):
        raise ValueError("Clear portal is unavailable during an annual selection cycle. Use a new school year to start fresh.")
    target_collections = ["students", "submissions", "appeals"]
    if clear_results:
        target_collections.insert(2, "results")

    deleted_counts: dict[str, int] = {
        "students": 0,
        "submissions": 0,
        "results": 0,
        "appeals": 0,
    }
    for col in target_collections:
        if hasattr(client, "list_doc_ids"):
            doc_ids = list(client.list_doc_ids(col))
        else:
            doc_ids = [
                sid
                for d in client.list_docs(col)
                if (sid := _clean_student_id(d.get("studentId")))
            ]
        removed = 0
        for doc_id in doc_ids:
            if client.delete_doc(f"{col}/{doc_id}"):
                removed += 1
        deleted_counts[col] = removed

    stage_after: str | None = None
    if close_stage:
        existing_cfg = client.get_doc("config/public")
        if existing_cfg is not None:
            existing_cfg["stage"] = "closed"
            saved = client.patch_doc("config/public", sanitize_public_config_doc(existing_cfg))
            stage_after = str(saved.get("stage") or "closed")

    return {
        "ok": True,
        "deleted": deleted_counts,
        "deleted_total": sum(deleted_counts.values()),
        "stage": stage_after,
        "cleared_at": utc_now_iso(),
    }


def fetch_submission_status(
    client: FirestoreRestClient | LocalPortalStore,
    roster_students: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return per-class submitted vs pending counts and missing students list."""
    pub_cfg = cycle.current(client.get_doc("config/public"))
    if roster_students is not None:
        roster = [
            d
            for st in roster_students
            if (d := sanitize_student_roster_doc(st)) is not None
        ]
    else:
        roster = client.list_docs("students")

    submissions = cycle.submissions(client, pub_cfg)
    appeals = client.list_docs(cycle.collection(pub_cfg, "appeals"))

    sub_by_id: dict[str, dict[str, Any]] = {}
    for sub in submissions:
        sid = _clean_student_id(sub.get("studentId"))
        if sid:
            sub_by_id[sid] = sub

    roster_by_id: dict[str, dict[str, Any]] = {}
    by_class: dict[str, dict[str, Any]] = {}
    missing_students: list[dict[str, Any]] = []
    submitted_ids: list[str] = []

    sorted_roster = sorted(
        roster,
        key=lambda r: (str(r.get("class") or ""), int(r.get("num") or 0), str(r.get("studentId") or "")),
    )

    for st in sorted_roster:
        sid = _clean_student_id(st.get("studentId"))
        if not sid:
            continue
        roster_by_id[sid] = st
        cls_name = str(st.get("class") or "Unassigned")
        entry = by_class.setdefault(
            cls_name,
            {"class": cls_name, "total": 0, "submitted": 0, "pending": 0, "pct": 0.0},
        )
        entry["total"] += 1
        if sid in sub_by_id:
            entry["submitted"] += 1
            submitted_ids.append(sid)
        else:
            entry["pending"] += 1
            missing_students.append(
                {
                    "studentId": sid,
                    "class": cls_name,
                    "num": int(st.get("num") or 0),
                    "name": str(st.get("name") or ""),
                    "chiName": str(st.get("chiName") or ""),
                    "email": str(st.get("email") or ""),
                }
            )

    class_rows = []
    for cls_name in sorted(by_class.keys()):
        row = by_class[cls_name]
        row["pct"] = round((row["submitted"] / row["total"]) * 100.0, 1) if row["total"] else 0.0
        class_rows.append(row)

    extra_ids = sorted(sid for sid in sub_by_id if sid not in roster_by_id)
    va_review = []
    for sid in [*submitted_ids, *extra_ids]:
        sub = sub_by_id[sid]
        for slot in ("3rd", "4th"):
            if cycle.is_visual_arts(sub.get("external" + slot)):
                st = roster_by_id.get(sid, {})
                va_review.append({
                    "studentId": sid, "class": st.get("class"), "num": st.get("num"),
                    "name": st.get("name"), "slot": slot,
                })
    total_roster = len(roster_by_id)
    total_submitted = len(submitted_ids)

    return {
        "ok": True,
        "stage": (pub_cfg or {}).get("stage", "closed"),
        "config": strip_for_json(pub_cfg) if pub_cfg else None,
        "total_roster": total_roster,
        "roster_classes": {sid: str(st.get("class") or "Unassigned") for sid, st in roster_by_id.items()},
        "submitted_count": total_submitted,
        "pending_count": max(0, total_roster - total_submitted),
        "submitted_pct": round((total_submitted / total_roster) * 100.0, 1) if total_roster else 0.0,
        "by_class": class_rows,
        "missing_students": missing_students,
        "va_review": va_review,
        "submitted_ids": submitted_ids,
        "extra_submission_ids": extra_ids,
        "appeals_count": len(appeals),
        "checked_at": utc_now_iso(),
    }


def build_stage1_submissions_csv_bytes(
    roster_rows: list[dict[str, Any]],
    submissions_by_id: dict[str, dict[str, Any]],
    subjects: list[str],
    external_options: list[str] | None = None,
) -> bytes:
    """Serialize verified Stage 1 Firestore submissions to a UTF-8 BOM backup CSV.

    Compatible directly with `allocator.parsers.parse_student_choices`.
    """
    offered_lower = {str(s).strip().lower() for s in subjects}
    ext_cols = [c for c in (external_options or []) if str(c).strip().lower() not in offered_lower]
    for sub in submissions_by_id.values():
        for field in ("external3rd", "external4th"):
            val = str(sub.get(field) or "").strip()
            if (
                val
                and val.lower() != "none"
                and val.lower() not in offered_lower
                and val not in ext_cols
            ):
                ext_cols.append(val)

    buf = io.StringIO()
    writer = csv.writer(buf)
    header = [
        "Class",
        "#",
        "ID",
        "Name",
        "姓名",
        "Email",
        *subjects,
        *ext_cols,
        "Math Module",
        "Submitted At",
    ]
    writer.writerow(header)

    for st in roster_rows:
        sid = _clean_student_id(st.get("studentId"))
        sub = submissions_by_id.get(sid)
        if not sub:
            continue
        ranks = sub.get("ranks") or []
        if len(ranks) != len(subjects):
            continue
        ext3 = str(sub.get("external3rd") or "").strip()
        ext4 = str(sub.get("external4th") or "").strip()
        ext_cells: list[str] = []
        for col in ext_cols:
            if ext3 and ext3.lower() == col.lower():
                ext_cells.append(f"Yes, {col} as a 3rd elective")
            elif ext4 and ext4.lower() == col.lower():
                ext_cells.append(f"Yes, {col} as a 4th elective")
            else:
                ext_cells.append("")

        writer.writerow(
            [
                st.get("class") or "",
                st.get("num") or "",
                sid,
                st.get("name") or "",
                st.get("chiName") or "",
                sub.get("email") or st.get("email") or "",
                *[rank_ordinal(int(r)) for r in ranks],
                *ext_cells,
                str(sub.get("mathModule") or "").strip(),
                str(sub.get("updatedAt") or sub.get("submittedAt") or ""),
            ]
        )

    return buf.getvalue().encode("utf-8-sig")


def pull_stage1_submissions(
    client: FirestoreRestClient | LocalPortalStore,
    *,
    subjects: list[str] | None = None,
    roster_students: list[dict[str, Any]] | None = None,
    filename: str | None = None,
    backup_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Pull Stage 1 choices from Firestore and build a clean Stage 1 cohort + backup CSV."""
    pub_cfg = cycle.current(client.get_doc("config/public")) or {}
    pub_offered = normalize_offered_subjects(pub_cfg.get("offeredSubjects") or [])
    offered = normalize_offered_subjects(subjects if subjects is not None else pub_offered)
    if not offered:
        raise ValueError("No offeredSubjects found in /config/public or request.")

    if roster_students is not None:
        roster = [
            d
            for st in roster_students
            if (d := sanitize_student_roster_doc(st)) is not None
        ]
    else:
        roster = client.list_docs("students")

    roster_sorted = sorted(
        roster,
        key=lambda r: (str(r.get("class") or ""), int(r.get("num") or 0), str(r.get("studentId") or "")),
    )
    roster_by_id = {_clean_student_id(r.get("studentId")): r for r in roster_sorted if _clean_student_id(r.get("studentId"))}

    if cycle.is_cycle(pub_cfg) and pub_offered != offered:
        raise ValueError("Subject order differs from the active form. Restore the portal subject order first.")
    raw_subs = cycle.submissions(client, pub_cfg)
    valid_subs: dict[str, dict[str, Any]] = {}
    invalid_subs: list[dict[str, Any]] = []
    m = len(offered)

    for sub in raw_subs:
        sid = _clean_student_id(sub.get("studentId"))
        if not sid:
            invalid_subs.append({"studentId": "", "reason": "Missing studentId"})
            continue
        if sid not in roster_by_id:
            invalid_subs.append({"studentId": sid, "reason": "Not found in portal roster"})
            continue
        try:
            cycle.validate_combination(pub_cfg, sub.get("external3rd"), sub.get("external4th"), historical=True)
        except ValueError as exc:
            invalid_subs.append({"studentId": sid, "reason": str(exc)})
            continue
        int_ranks: list[int] | None = None
        err_reason = ""
        try:
            int_ranks = validate_choice_submission(sub, offered)
        except ValueError as exc:
            err_reason = str(exc)
            ranks = sub.get("ranks")
            sub_offered = normalize_offered_subjects(sub.get("offeredSubjects") or [])
            if sub_offered and isinstance(ranks, list) and len(ranks) == len(sub_offered):
                int_ranks = remap_ranks_for_offered_subjects(ranks, sub_offered, offered)
            elif (
                pub_offered
                and pub_offered != offered
                and isinstance(ranks, list)
                and len(ranks) == len(pub_offered)
            ):
                int_ranks = remap_ranks_for_offered_subjects(ranks, pub_offered, offered)
        if int_ranks is None:
            invalid_subs.append({"studentId": sid, "reason": err_reason or f"Expected {m} valid ranks"})
            continue
        sub_copy = dict(sub)
        sub_copy["ranks"] = int_ranks
        valid_subs[sid] = sub_copy

    if not valid_subs:
        raise ValueError("No valid Stage 1 student submissions found in portal yet.")

    ext_pool: list[str] = []
    for opt in [*(pub_cfg.get("external3rdOptions") or []), *(pub_cfg.get("external4thOptions") or [])]:
        o = str(opt).strip()
        # Exclude subjects already in offered in-school subject list from external column headers
        if o and o not in ext_pool and o.lower() not in {s.lower() for s in offered}:
            ext_pool.append(o)

    csv_bytes = build_stage1_submissions_csv_bytes(roster_sorted, valid_subs, offered, ext_pool)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    school_year = re.sub(r"[^A-Za-z0-9_-]+", "_", str(pub_cfg.get("schoolYear") or "portal"))
    out_filename = filename or f"Firebase_Stage1_Choices_{school_year}_{stamp}.csv"

    cohort = parse_student_choices(csv_bytes, out_filename)
    # Attach exact math_module, email, and submission timestamps for teacher review
    ext_patched = False
    for st in cohort["students"]:
        sub = valid_subs.get(st["id_str"])
        if sub:
            st["email"] = str(sub.get("email") or st.get("email") or "")
            canon_mm = normalize_math_module_choice(sub.get("mathModule") or st.get("math_module") or "")
            st["math_module"] = canon_mm
            st["math_module_choice"] = canon_mm
            st["submitted_at"] = str(sub.get("updatedAt") or sub.get("submittedAt") or "")
            # Also handle edge case where student chose an in-school subject (e.g. VA) as external 3rd/4th
            ext4 = str(sub.get("external4th") or "").strip()
            existing_ext4_low = {str(x).strip().lower() for x in st.get("external_4th", [])}
            if ext4 and ext4.lower() != "none" and ext4.lower() not in existing_ext4_low:
                st["external_4th"] = [*st.get("external_4th", []), ext4]
                ext_patched = True
            ext3 = str(sub.get("external3rd") or "").strip()
            existing_ext3_low = {str(x).strip().lower() for x in st.get("external_3rd", [])}
            if ext3 and ext3.lower() != "none" and ext3.lower() not in existing_ext3_low:
                st["external_3rd"] = [*st.get("external_3rd", []), ext3]
                ext_patched = True

    cohort["math_demand"] = summarize_math_demand(
        [st for st in cohort["students"] if not st.get("excluded")] or cohort["students"],
        m1_cap=normalize_math_module_cap(pub_cfg.get("m1Cap"), default=DEFAULT_MATH_MODULE_CAP),
        m2_cap=normalize_math_module_cap(pub_cfg.get("m2Cap"), default=DEFAULT_MATH_MODULE_CAP),
    )

    if ext_patched:
        active_for_stats = [st for st in cohort["students"] if not st.get("excluded")] or cohort["students"]
        c_subjs = cohort["subjects"]
        n_subj_c = len(c_subjs)
        for s_idx, subj in enumerate(c_subjs):
            entry = cohort["demand"].get(subj)
            if entry is not None:
                for k_val in range(2, min(6, n_subj_c + 1)):
                    entry[f"top_{k_val}"] = sum(
                        1 for st in active_for_stats if st["ranks"][s_idx] <= student_required_electives(st, k_val)
                    )
        ext_3rd_counts: dict[str, int] = {}
        ext_4th_counts: dict[str, int] = {}
        reduced_cnt = 0
        extra_cnt = 0
        req_seats = 0
        for st in active_for_stats:
            k_def = student_required_electives(st, n_blocks=3)
            req_seats += k_def
            if k_def < 3 or st.get("external_3rd"):
                reduced_cnt += 1
            if st.get("external_4th"):
                extra_cnt += 1
            for lbl in st.get("external_3rd") or []:
                ext_3rd_counts[lbl] = ext_3rd_counts.get(lbl, 0) + 1
            for lbl in st.get("external_4th") or []:
                ext_4th_counts[lbl] = ext_4th_counts.get(lbl, 0) + 1
        cohort["required_in_school_seats"] = req_seats
        cohort["reduced_load_students"] = reduced_cnt
        cohort["extra_elective_students"] = extra_cnt
        cohort["external_summary"]["required_in_school_seats"] = req_seats
        cohort["external_summary"]["reduced_load_students"] = reduced_cnt
        cohort["external_summary"]["extra_elective_students"] = extra_cnt
        cohort["external_summary"]["external_3rd_counts"] = ext_3rd_counts
        cohort["external_summary"]["external_4th_counts"] = ext_4th_counts
        cohort["validation"]["required_in_school_seats"] = req_seats
        cohort["validation"]["reduced_load_students"] = reduced_cnt
        cohort["validation"]["extra_elective_students"] = extra_cnt
        cohort["suggested_config"] = suggest_subject_config(c_subjs, cohort["demand"], n_blocks=3, default_cap=32)

    if cycle.is_cycle(pub_cfg):
        cohort["selection_version"] = cycle.receipt_version(pub_cfg, raw_subs)
        cohort["selection_phase"] = pub_cfg["stage"]
        cohort["scheduled"] = bool(pub_cfg.get("mockOpens"))
        cohort["selection_year"] = pub_cfg["schoolYear"]
        out_filename = f"{pub_cfg['schoolYear']}_{pub_cfg['stage']}_{out_filename}"
    backup_path_str: str | None = None
    if backup_dir is not None:
        bdir = Path(backup_dir)
        bdir.mkdir(parents=True, exist_ok=True)
        bpath = bdir / out_filename
        bpath.write_bytes(csv_bytes)
        backup_path_str = str(bpath)

    missing = [
        {
            "studentId": r["studentId"],
            "class": r.get("class") or "",
            "num": int(r.get("num") or 0),
            "name": r.get("name") or "",
            "chiName": r.get("chiName") or "",
            "email": r.get("email") or "",
        }
        for r in roster_sorted
        if _clean_student_id(r.get("studentId")) not in valid_subs
    ]

    return {
        "ok": True,
        "cohort": cohort,
        "submitted_count": len(valid_subs),
        "total_roster": len(roster_by_id),
        "missing_count": len(missing),
        "missing_students": missing,
        "invalid_submissions": invalid_subs,
        "backup_filename": out_filename,
        "backup_csv_base64": base64.b64encode(csv_bytes).decode("ascii"),
        "backup_path": backup_path_str,
        "pulled_at": utc_now_iso(),
    }


def ensure_roster_for_students(
    client: FirestoreRestClient | LocalPortalStore,
    students: list[dict[str, Any]],
    *,
    email_map: dict[str, str] | None = None,
    domain: str = DEFAULT_SCHOOL_DOMAIN,
) -> int:
    """Create sanitized `/students/{studentId}` docs for any published students missing from the roster.

    Covers file-import workflows where Stage 1 preferences came from a spreadsheet instead of
    the Student Portal (so `/students` is still empty), as well as F4 repeaters added after
    the initial roster push. Never overwrites existing roster docs and sends zero marks/ranks.
    """
    if not students:
        return 0
    norm_emails: dict[str, str] = {}
    if isinstance(email_map, dict):
        for k, v in email_map.items():
            ks = _clean_student_id(k)
            vs = str(v or "").strip().lower()
            if ks and vs and "@" in vs:
                norm_emails[ks] = vs

    existing_ids: set[str] = set()
    for doc in client.list_docs("students"):
        eid = _clean_student_id(doc.get("studentId"))
        if eid:
            existing_ids.add(eid)

    missing: list[dict[str, Any]] = []
    seen: set[str] = set()
    for st in students:
        if not isinstance(st, dict):
            continue
        sid = _clean_student_id(
            st.get("studentId")
            if st.get("studentId") not in (None, "")
            else (st.get("id_str") if st.get("id_str") not in (None, "") else st.get("id"))
        )
        if not sid or sid in existing_ids or sid in seen:
            continue
        seen.add(sid)
        raw_em = str(st.get("email") or "").strip()
        if raw_em and "@" in raw_em:
            missing.append(st)
        elif sid in norm_emails:
            missing.append({**st, "email": norm_emails[sid]})
        else:
            missing.append(st)

    if not missing:
        return 0
    res = push_roster(client, missing, domain=domain)
    return int(res.get("pushed_count") or 0)


def _check_result_coverage(client, items, result, *, final=False, annual=False):
    """Check actual portal membership and sanitised assignments before any writes."""
    key = "finalAssignments" if final else "round1Assignments"
    ids = set()
    for _, doc in items:
        sid = doc["studentId"]
        if sid in ids:
            raise ValueError(f"Duplicate timetable for {sid}. Check the student list.")
        ids.add(sid)
        slots = doc[key]
        if (not slots or any(not slot["subject"] for slot in slots)
                or annual and (len(slots) != 3 or len({slot["block"] for slot in slots if slot["block"]}) != 3)):
            raise ValueError(f"Incomplete timetable for {sid}. Generate the allocation again.")

    # A submitted subset is never the roster. Only recorded allocation exclusions
    # (e.g. pupils repeating F3) remove students from the eligible cohort.
    roster = set(client.list_doc_ids("students"))
    excluded = {_clean_student_id(st.get("id_str") or st.get("id") or st.get("studentId"))
                for st in result.get("excluded_students") or []}
    if ids & excluded:
        raise ValueError("An excluded student has a timetable. Check repeaters and exclusions.")
    if annual and not roster:
        raise ValueError("Load the school roster before publishing.")
    missing = sorted(roster - excluded - ids)
    if missing:
        raise ValueError(f"Publication blocked. Missing results for {len(missing)} students "
                         f"({', '.join(missing[:8])}). Check the roster and pull all choices before generating again.")


def publish_round1_results(
    client: FirestoreRestClient | LocalPortalStore,
    scenario: dict[str, Any],
    *,
    flip_stage: str | None = "round1_published",
    published_at: str | None = None,
    ensure_roster: bool = True,
    email_map: dict[str, str] | None = None,
    school_domain: str = DEFAULT_SCHOOL_DOMAIN,
) -> dict[str, Any]:
    """Publish strictly sanitized Round 1 individual assignments to `/results/{studentId}`.

    When `ensure_roster=True` (default), automatically pushes sanitized `/students/{studentId}`
    entries for any published students not yet on the portal roster so students can sign in
    immediately even when Stage 1 choices were imported from a file.
    """
    students = scenario.get("students") or []
    if not students:
        raise ValueError("Scenario contains no student assignments to publish.")
    config = cycle.current(client.get_doc("config/public")) or {}
    if cycle.is_cycle(config) or scenario.get("selection_version"):
        cycle.check_source(client, config, scenario.get("selection_version"))
        flip_stage = cycle.publication_target(config, scenario)
        if scenario.get("n_blocks") != 3:
            raise ValueError("The school cycle requires three elective blocks.")
    destination = cycle.collection(config, "results")

    pub_ts = normalize_iso_timestamp(published_at or utc_now_iso())
    items: list[tuple[str, dict[str, Any]]] = []
    for st in students:
        clean_doc = sanitize_result_doc(st, is_final=False, published_at=pub_ts)
        items.append((f"{destination}/{clean_doc['studentId']}", clean_doc))

    _check_result_coverage(client, items, scenario, annual=cycle.is_cycle(config))
    roster_synced = (
        ensure_roster_for_students(client, students, email_map=email_map, domain=school_domain)
        if ensure_roster
        else 0
    )

    written = client.batch_write_docs(items)

    stage_updated: str | None = None
    if flip_stage:
        if flip_stage not in VALID_PORTAL_STAGES:
            raise ValueError(f"Invalid flip_stage '{flip_stage}'.")
        existing_cfg = client.get_doc("config/public")
        scen_offered = normalize_offered_subjects(scenario.get("offered_subjects") or [])
        scen_ms = scenario.get("math_summary") or {}
        scen_m1_cap = scenario.get("m1_cap") if scenario.get("m1_cap") is not None else scen_ms.get("m1_cap")
        scen_m2_cap = scenario.get("m2_cap") if scenario.get("m2_cap") is not None else scen_ms.get("m2_cap")
        if existing_cfg is not None:
            old_offered = normalize_offered_subjects(existing_cfg.get("offeredSubjects") or [])
            existing_cfg["stage"] = flip_stage
            if existing_cfg.get("mockOpens"):
                existing_cfg.update(announcement="", announcementPhase=flip_stage)
            if scen_offered and not cycle.is_cycle(config):
                existing_cfg["offeredSubjects"] = scen_offered
            if scen_m1_cap is not None:
                existing_cfg["m1Cap"] = normalize_math_module_cap(scen_m1_cap, default=DEFAULT_MATH_MODULE_CAP)
            if scen_m2_cap is not None:
                existing_cfg["m2Cap"] = normalize_math_module_cap(scen_m2_cap, default=DEFAULT_MATH_MODULE_CAP)
            client.patch_doc("config/public", sanitize_public_config_doc(existing_cfg))
            if (
                isinstance(client, LocalPortalStore)
                and old_offered
                and scen_offered
                and old_offered != scen_offered
            ):
                client.normalize_submissions_for_offered(old_offered, scen_offered)
        else:
            new_cfg_pub: dict[str, Any] = {
                "stage": flip_stage,
                "offeredSubjects": scen_offered,
            }
            if scen_m1_cap is not None:
                new_cfg_pub["m1Cap"] = normalize_math_module_cap(scen_m1_cap, default=DEFAULT_MATH_MODULE_CAP)
            if scen_m2_cap is not None:
                new_cfg_pub["m2Cap"] = normalize_math_module_cap(scen_m2_cap, default=DEFAULT_MATH_MODULE_CAP)
            client.patch_doc(
                "config/public",
                sanitize_public_config_doc(new_cfg_pub),
            )
        stage_updated = flip_stage

    return {
        "ok": True,
        "published_count": written,
        "roster_synced_count": roster_synced,
        "scenario_label": str(scenario.get("label") or scenario.get("slug") or ""),
        "stage": stage_updated,
        "published_at": pub_ts,
    }


def pull_stage2_appeals(
    client: FirestoreRestClient | LocalPortalStore,
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Pull student appeals from `/appeals/*` and validate against local Round 1 baseline.

    Defense-in-depth: ALWAYS resets `override` to `'auto'` regardless of remote doc contents.
    """
    if not baseline or not baseline.get("students"):
        raise ValueError("Load a Round 1 baseline before pulling Stage 2 appeals.")

    docs = client.list_docs(cycle.collection(client.get_doc("config/public"), "appeals"))
    docs_sorted = sorted(
        docs,
        key=lambda d: (str(d.get("submittedAt") or ""), str(d.get("studentId") or "")),
    )

    raw_appeals: list[dict[str, Any]] = []
    for idx, doc in enumerate(docs_sorted, start=1):
        sid = _clean_student_id(doc.get("studentId"))
        raw_appeals.append(
            {
                "row": idx,
                "appeal_id": f"FB-{idx:03d}",
                "student_id": sid,
                "drop_subject": doc.get("dropSubject") or "",
                "add_subject": doc.get("addSubject") or "",
                "backup_add": doc.get("backupAdd") or None,
                "drop_subject_2": doc.get("dropSubject2") or None,
                "add_subject_2": doc.get("addSubject2") or None,
                "math_appeal": doc.get("mathAppeal") or "",
                "override": "auto",  # Never trust student-side override field
                "note": str(doc.get("note") or "")[:300],
            }
        )

    validated = validate_appeals(raw_appeals, baseline)
    return {
        "ok": True,
        "raw_count": len(docs),
        "appeals": validated["appeals"],
        "validation": validated,
        "pulled_at": utc_now_iso(),
    }


def check_portal_appeal_decisions(
    client: FirestoreRestClient | LocalPortalStore,
    baseline: dict[str, Any] | None,
    decisions: list[dict[str, Any]],
) -> None:
    """Recheck every valid portal request before writing the roster or any result."""
    originals = (baseline or {}).get("students") or []
    if originals and "round1_assignments" in originals[0]:
        # Apply the same validation as Pull appeals. A rejected row (e.g. a
        # subject that isn't offered) cannot be turned into a solver decision.
        submitted = pull_stage2_appeals(client, baseline)["appeals"]
        electives, maths = set(), set()
        for row in decisions:
            if not row.get("status"):
                continue
            sid = row.get("student_id")
            if row.get("appeal_kind") == "math":
                maths.add((sid, row.get("math_appeal")))
            else:
                electives.add((sid, row.get("drop_subject"), row.get("add_subject"), row.get("backup_add") or None))

        def resolved(ap: dict[str, Any]) -> bool:
            # A student can change a request or add a second pair or maths
            # after the teacher's last pull. Their ID alone is insufficient.
            sid = ap["student_id"]
            if ap.get("math_appeal") and (sid, ap["math_appeal"]) not in maths:
                return False
            if ap.get("drop_subject") and (
                sid, ap["drop_subject"], ap["add_subject"], ap.get("backup_add") or None
            ) not in electives:
                return False
            return not ap.get("drop_subject_2") or (
                sid, ap["drop_subject_2"], ap["add_subject_2"], None
            ) in electives

        pending = sum(not resolved(ap) for ap in submitted)
    else:
        # A bare Round 1 scenario cannot account for any outstanding appeals.
        pending = len(client.list_docs(cycle.collection(client.get_doc("config/public"), "appeals")))
    if pending:
        raise ValueError(
            f"{pending} portal appeal(s) have no matching decision. Pull appeals and generate Final before publishing."
        )


def publish_final_results(
    client: FirestoreRestClient | LocalPortalStore,
    stage2_result: dict[str, Any],
    *,
    baseline: dict[str, Any] | None = None,
    flip_stage: str | None = "final_published",
    published_at: str | None = None,
    ensure_roster: bool = True,
    email_map: dict[str, str] | None = None,
    school_domain: str = DEFAULT_SCHOOL_DOMAIN,
) -> dict[str, Any]:
    """Publish strictly sanitized Stage 2 final assignments & appeal outcomes.

    When `ensure_roster=True` (default), automatically creates sanitized `/students/{studentId}`
    entries for any students missing from the portal roster.
    """
    students = stage2_result.get("students") or []
    if not students:
        raise ValueError("Stage 2 result contains no student assignments to publish.")
    config = cycle.current(client.get_doc("config/public")) or {}
    version = stage2_result.get("selection_version") or (baseline or {}).get("selection_version")
    if cycle.is_cycle(config):
        flip_stage = cycle.publication_target(config, stage2_result, final=True)
    if version or (baseline or {}).get("selection_phase"):
        cycle.check_source(client, config, version)
    destination = cycle.collection({**config, "stage": flip_stage} if cycle.is_cycle(config) else config, "results")
    ids = {_clean_student_id(st.get("id_str") or st.get("id") or st.get("studentId")) for st in students}
    if not all(ids) or len(ids) != len(students):
        raise ValueError("Every final timetable must have a unique student ID.")
    if baseline and baseline.get("students"):
        original_ids = {_clean_student_id(st.get("id_str") or st.get("id")) for st in baseline["students"]}
        if original_ids != ids or len(baseline["students"]) != len(ids):
            raise ValueError("The original and final student lists do not match. Check the baseline.")
    if any(_clean_student_id(item.get("student_id")) not in ids for item in stage2_result.get("appeal_audit") or []):
        raise ValueError("An appeal decision is missing its student's final timetable.")
    if flip_stage and flip_stage not in VALID_PORTAL_STAGES:
        raise ValueError(f"Invalid flip_stage '{flip_stage}'.")

    pub_ts = normalize_iso_timestamp(published_at or utc_now_iso())

    r1_by_id: dict[str, dict[str, Any]] = {}
    if baseline and baseline.get("students"):
        for bs in baseline["students"]:
            bid = _clean_student_id(bs.get("id_str") or bs.get("id"))
            if bid:
                r1_by_id[bid] = bs

    existing_by_id: dict[str, dict[str, Any]] = {}
    if not r1_by_id:
        for ex in client.list_docs(cycle.collection({**config, "stage": "allocated"}, "results")
                                   if cycle.is_cycle(config) else "results"):
            eid = _clean_student_id(ex.get("studentId"))
            if eid:
                existing_by_id[eid] = ex

    audit_by_id: dict[str, list[dict[str, Any]]] = {}
    for item in stage2_result.get("appeal_audit") or []:
        aid = _clean_student_id(item.get("student_id"))
        if aid:
            audit_by_id.setdefault(aid, []).append(item)

    items: list[tuple[str, dict[str, Any]]] = []
    for st in students:
        sid = _clean_student_id(st.get("id_str") or st.get("id") or st.get("studentId"))
        clean_doc = sanitize_result_doc(
            st,
            is_final=True,
            round1_student=r1_by_id.get(sid),
            existing_result_doc=existing_by_id.get(sid),
            appeal_audit_items=audit_by_id.get(sid),
            published_at=pub_ts,
        )
        items.append((f"{destination}/{clean_doc['studentId']}", clean_doc))

    if cycle.is_cycle(config):
        cycle.check_july_assignments(client, config, items)
    _check_result_coverage(client, items, stage2_result, final=True, annual=cycle.is_cycle(config))
    roster_synced = (
        ensure_roster_for_students(client, students, email_map=email_map, domain=school_domain)
        if ensure_roster
        else 0
    )
    written = client.batch_write_docs(items)

    stage_updated: str | None = None
    if flip_stage:
        existing_cfg = client.get_doc("config/public")
        if existing_cfg is not None:
            existing_cfg["stage"] = flip_stage
            if existing_cfg.get("mockOpens"):
                existing_cfg.update(announcement="", announcementPhase=flip_stage)
            client.patch_doc("config/public", sanitize_public_config_doc(existing_cfg))
        else:
            client.patch_doc(
                "config/public",
                sanitize_public_config_doc(
                    {
                        "stage": flip_stage,
                        "offeredSubjects": list(stage2_result.get("subjects") or []),
                    }
                ),
            )
        stage_updated = flip_stage

    return {
        "ok": True,
        "published_count": written,
        "roster_synced_count": roster_synced,
        "appeals_notified": len(audit_by_id),
        "stage": stage_updated,
        "published_at": pub_ts,
    }


# ---------------------------------------------------------------------------
# Local .portal_config.json Persistence (Gitignored, never stores ID tokens)
# ---------------------------------------------------------------------------


def parse_firebase_config_input(raw: Any) -> dict[str, str]:
    """Parse either a dict, pure JSON, or pasted JS `const firebaseConfig = { ... };` snippet."""
    if isinstance(raw, dict):
        obj = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return {}
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            # Handle pasted Firebase Console JS snippet with unquoted keys / single quotes / trailing commas
            m = re.search(r"\{[\s\S]*\}", text)
            if not m:
                raise ValueError("Could not locate a JSON object in firebaseConfig input.")
            snippet = m.group(0)
            snippet = re.sub(r"//.*", "", snippet)
            snippet = re.sub(r"'([^']*)'", r'"\1"', snippet)
            snippet = re.sub(r"([{\[,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:", r'\1"\2":', snippet)
            snippet = re.sub(r",\s*([}\]])", r"\1", snippet)
            obj = json.loads(snippet)

    if not isinstance(obj, dict):
        raise ValueError("firebaseConfig must be a JSON object.")

    cleaned: dict[str, str] = {}
    for key in ALLOWED_FIREBASE_WEB_CONFIG_KEYS:
        if key in obj and obj[key] not in (None, ""):
            cleaned[key] = str(obj[key]).strip()
    return cleaned


def _remove_retired_external_options(settings: dict[str, Any]) -> None:
    for key in ("external3rdOptions", "external4thOptions"):
        if isinstance(settings.get(key), list):
            settings[key] = [s for s in settings[key] if not cycle.is_visual_arts(s)]


def load_local_portal_config(config_path: Path) -> dict[str, Any]:
    """Read local `.portal_config.json` safely with defaults."""
    default: dict[str, Any] = {
        "firebaseConfig": {},
        "schoolDomain": DEFAULT_SCHOOL_DOMAIN,
        "adminEmails": [DEFAULT_BOOTSTRAP_ADMIN],
        "portalSettings": {
            "schoolYear": "2026-2027",
            "offeredSubjects": list(DEFAULT_OFFERED_SUBJECTS),
            "external3rdOptions": list(DEFAULT_EXTERNAL_3RD_OPTIONS),
            "external4thOptions": list(DEFAULT_EXTERNAL_4TH_OPTIONS),
            "askMathModule": True,
            "stage": "closed",
            "stage1Deadline": "",
            "stage2Deadline": "",
            "announcement": "",
        },
        "hostingUrl": "",
    }
    if not config_path.is_file():
        return default
    try:
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            return default
        out = copy.deepcopy(default)
        if isinstance(loaded.get("firebaseConfig"), dict):
            out["firebaseConfig"] = parse_firebase_config_input(loaded["firebaseConfig"])
        if loaded.get("schoolDomain"):
            out["schoolDomain"] = str(loaded["schoolDomain"]).strip().lower()
        if isinstance(loaded.get("adminEmails"), list):
            out["adminEmails"] = [
                str(e).strip().lower() for e in loaded["adminEmails"] if str(e).strip()
            ] or [DEFAULT_BOOTSTRAP_ADMIN]
        if isinstance(loaded.get("portalSettings"), dict):
            out["portalSettings"].update(loaded["portalSettings"])
            _remove_retired_external_options(out["portalSettings"])
        if loaded.get("hostingUrl"):
            out["hostingUrl"] = str(loaded["hostingUrl"]).strip()
        return out
    except Exception:
        return default


def save_local_portal_config(
    config_path: Path,
    payload: dict[str, Any],
    *,
    firebase_public_dir: Path | None = None,
) -> dict[str, Any]:
    """Save `.portal_config.json` locally (and optionally update gitignored firebase-config.js)."""
    current = load_local_portal_config(config_path)

    if "firebaseConfig" in payload:
        current["firebaseConfig"] = parse_firebase_config_input(payload["firebaseConfig"])
    if "schoolDomain" in payload and str(payload["schoolDomain"]).strip():
        current["schoolDomain"] = str(payload["schoolDomain"]).strip().lower()
    if "adminEmails" in payload:
        raw_admins = payload["adminEmails"]
        if isinstance(raw_admins, str):
            raw_list = [x.strip() for x in re.split(r"[,;\n]+", raw_admins) if x.strip()]
        elif isinstance(raw_admins, list):
            raw_list = [str(x).strip() for x in raw_admins if str(x).strip()]
        else:
            raw_list = []
        current["adminEmails"] = sorted({e.lower() for e in [*raw_list, DEFAULT_BOOTSTRAP_ADMIN] if "@" in e})
    if isinstance(payload.get("portalSettings"), dict):
        ps = dict(current["portalSettings"])
        ps.update(payload["portalSettings"])
        _remove_retired_external_options(ps)
        current["portalSettings"] = ps
    if "hostingUrl" in payload:
        current["hostingUrl"] = str(payload["hostingUrl"] or "").strip()
    elif current["firebaseConfig"].get("projectId") and not current["hostingUrl"]:
        current["hostingUrl"] = f"https://{current['firebaseConfig']['projectId']}.web.app"

    config_path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Optionally write gitignored firebase/public/firebase-config.js for one-click deploy
    if firebase_public_dir is not None and payload.get("writeHostingConfig") and current["firebaseConfig"].get("projectId"):
        firebase_public_dir.mkdir(parents=True, exist_ok=True)
        cfg_js = (
            "// Auto-generated by Subject Allocator (gitignored — do not commit).\n"
            f"window.__FIREBASE_CONFIG__ = {json.dumps(current['firebaseConfig'], indent=2)};\n"
            f"window.__PORTAL_SCHOOL_DOMAIN__ = {json.dumps(current['schoolDomain'])};\n"
        )
        (firebase_public_dir / "firebase-config.js").write_text(cfg_js, encoding="utf-8")

        rc_path = firebase_public_dir.parent / ".firebaserc"
        rc_obj = {"projects": {"default": current["firebaseConfig"]["projectId"]}}
        rc_path.write_text(json.dumps(rc_obj, indent=2) + "\n", encoding="utf-8")

    return current
