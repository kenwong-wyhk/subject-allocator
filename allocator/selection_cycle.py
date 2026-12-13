"""Academic-year storage and school policy for the online Forms A, B and C."""

from __future__ import annotations

import hashlib
import json
import re


PHASES = {
    "form_a": "Form A · Mock choices",
    "mock_results": "Mock results",
    "form_b": "Form B · Official choices",
    "amendment": "Form B · Amendments",
    "allocated": "July allocation",
    "form_c": "Form C · Subject changes",
    "completed": "Confirmed allocation",
}
CHOICES = ("form_a", "form_b", "amendment")
MOCK = ("form_a", "mock_results")
EXTERNAL_THIRD = ("Music", "ERS", "PE")
EXTERNAL_FOURTH = ("VA", *EXTERNAL_THIRD)


def is_cycle(config):
    return (config or {}).get("stage") in PHASES


def collection(config, name):
    """Existing single-round records stay in their original collections."""
    if not is_cycle(config):
        return name
    year = config["schoolYear"]
    if not re.fullmatch(r"[0-9]{4}-[0-9]{4}", year) or int(year[5:]) != int(year[:4]) + 1:
        raise ValueError("Use a school year such as 2026-2027.")
    phase = config["stage"]
    if name == "submissions":
        name = "formA" if phase in MOCK else "formB"
    elif name == "results":
        if phase in MOCK:
            name = "mockResults"
        elif phase == "completed":
            name = "finalResults"
    return f"selection/{year}/{name}"


def validate_config(config):
    if not is_cycle(config):
        return
    collection(config, "submissions")
    offered = config["offeredSubjects"]
    if len(offered) < 3 or any(s.lower() in ("va", "visual art", "visual arts", "music", "ers", "pe") for s in offered):
        raise ValueError("Offer at least three main electives. VA, Music, ERS and PE are external.")
    if (set(config["external3rdOptions"]) - set(EXTERNAL_THIRD)
            or set(config["external4thOptions"]) - set(EXTERNAL_FOURTH)):
        raise ValueError("Use Music, ERS or PE as third or fourth. VA is available as a fourth elective only.")


def validate_combination(config, third, fourth):
    if not is_cycle(config):
        return
    if third and fourth:
        raise ValueError("Choose one external elective at most, as either the third or fourth elective.")
    if third and (third not in EXTERNAL_THIRD or third not in config["external3rdOptions"]):
        raise ValueError("Select an available external third elective. VA is fourth only.")
    if fourth and (fourth not in EXTERNAL_FOURTH or fourth not in config["external4thOptions"]):
        raise ValueError("Select an available external fourth elective.")


def prepare_phase(client, config):
    """Check prerequisites before changing which form students see."""
    if not is_cycle(config):
        return
    phase = config["stage"]
    required = {
        "mock_results": "mockResults", "amendment": "formB",
        "allocated": "results", "form_c": "results", "completed": "finalResults",
    }.get(phase)
    if required and not client.list_doc_ids(collection(config, required)):
        raise ValueError("No records for this phase yet. Submit Form B before amendments and publish results before opening Form C.")
    # A numeric ranking can only be interpreted against the exact original subject order.
    path = collection(config, "settings") + "/subjects"
    existing = client.get_doc(path)
    if existing and existing["offeredSubjects"] != config["offeredSubjects"]:
        raise ValueError("This year's subject order is fixed. Restore the original list before changing phase.")
    if not existing:
        client.patch_doc(path, {"offeredSubjects": config["offeredSubjects"]})


def publication_target(config, result, final=False):
    phase = config["stage"]
    if not final and phase in MOCK:
        return "mock_results"
    if final:
        if phase not in ("allocated", "form_c", "completed"):
            raise ValueError("Publish the July allocation before confirming Form C results.")
        check_merit(result, changes=True)
        return "completed"
    if phase not in ("form_b", "amendment", "allocated"):
        raise ValueError("Only Form B choices can be published as the July allocation.")
    check_merit(result)
    return "allocated"


def submissions(client, config):
    """Amendments supersede individual May submissions without rewriting them."""
    original = client.list_docs(collection(config, "submissions"))
    if not is_cycle(config) or config["stage"] in (*MOCK, "form_b"):
        return original
    merged = {row["studentId"]: row for row in original}
    for row in client.list_docs(collection(config, "amendments")):
        if row["studentId"] in merged:
            merged[row["studentId"]] = row
    return list(merged.values())


def receipt_version(config, records):
    # Local comparison only. No student choices, marks or hashes go into public config.
    keys = ("studentId", "ranks", "mathModule", "external3rd", "external4th", "updatedAt")
    rows = [[row.get(k) for k in keys] for row in sorted(records, key=lambda r: r["studentId"])]
    encoded = json.dumps([collection(config, "submissions"), config["offeredSubjects"], rows], default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def check_source(client, config, version):
    if not is_cycle(config):
        raise ValueError("Select the matching school year and form before publishing annual results.")
    if version != receipt_version(config, submissions(client, config)):
        raise ValueError("This result does not match the current online form. Pull choices again and recalculate.")


def student_records(client, config, sid):
    def read(name):
        return client.get_doc(f"{collection(config, name)}/{sid}")

    phase = (config or {}).get("stage")
    original = read("submissions")
    amended = read("amendments") if phase in ("amendment", "allocated", "form_c", "completed") else None
    result = read("results")
    if phase in ("form_b", "amendment"):
        result = read("mockResults")
    return {
        "submission": amended or original, "amended": bool(amended),
        "result": result, "appeal": read("appeals"),
    }


def check_merit(result, *, changes=False):
    mode, expected = ("appeal_priority_mode", "merit_priority") if changes else ("allocation_mode", "strict_merit")
    if result.get(mode) != expected or not result.get("merit_active") or (
            result.get("merit_value_type") == "fallback_order" or result.get("merit_format") == "f4_priority_only"):
        raise ValueError("Official results require academic merit. Load the F.3 marksheet and use strict merit priority.")
    for student in result.get("students", []):
        if len(student.get("external_3rd") or []) + len(student.get("external_4th") or []) > 1:
            raise ValueError("Each student can take at most one external elective.")
    summary = result.get("summary") or {}
    math = result.get("math_summary") or {}
    if (result.get("justified_envy_count") or summary.get("appellant_envy_count")
            or summary.get("math_appellant_envy_count") or math.get("math_envy_count")):
        raise ValueError("Resolve the merit priority conflicts before publishing.")
    if (math.get("total_applicants") or math.get("appeals_total")) and not math.get("has_math_order"):
        raise ValueError("Load F.3 Mathematics priority for M1 and M2 before publishing.")
    formula = (result.get("active_formulas") or {}).get("ICT")
    if formula is not None and re.sub(r"\s+", "", formula).upper() != "4*CL+ENG+MATH":
        raise ValueError("Restore the ICT formula to 4 × Computer Literacy + English + Mathematics.")
    if any(a.get("override") not in (None, "", "auto") for a in result.get("appeal_audit", [])):
        raise ValueError("Remove manual overrides and rerun Form C with academic merit priority.")


def check_order(order, students, subjects):
    if not order or not order.get("active"):
        raise ValueError("Load F.3 academic results before generating official allocations.")
    # The general-purpose solver can fall back to row order. Official places
    # must not be decided that way when a mark or subject rank is missing.
    for student in students:
        if student.get("is_f4_repeater"):
            continue
        sid = student["id_str"]
        raw = (order.get("order_raw") or {}).get(sid, {})
        missing = [s for s in subjects if raw.get(s) is None]
        if missing:
            raise ValueError(f"Missing F.3 marks or ranks for {sid} in {', '.join(missing)}. Check the priority file.")


def check_july_assignments(client, config, documents):
    """Reject stale or unrelated Form C baselines before writing any results."""
    july = {r["studentId"]: r for r in client.list_docs(collection({**config, "stage": "allocated"}, "results"))}
    if set(july) != {doc["studentId"] for _, doc in documents}:
        raise ValueError("Form C students must match the published July allocation.")
    for _, doc in documents:
        original = july[doc["studentId"]]
        if any(original.get(k) != doc.get(k) for k in ("round1Assignments", "round1FreeBlock", "round1MathModule")):
            raise ValueError("The original timetable differs from the July allocation. Load its workfile.")
