"""Annual student handout. Only public settings and teacher-authored copy enter a draft."""
from __future__ import annotations

import re
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone

from . import selection_cycle as cycle

HKT = timezone(timedelta(hours=8))
DATES = ("mockOpens", "stage1Deadline", "officialOpens", "officialDeadline", "appealOpens", "stage2Deadline")
SUBJECTS = {
    "Phy": "Physics", "Chem": "Chemistry", "Bio": "Biology", "Econ": "Economics",
    "BAFS": "Business, Accounting and Financial Studies (BAFS)", "Geog": "Geography",
    "Hist": "History", "C.Hist": "Chinese History", "ICT": "Information and Communication Technology (ICT)",
}
POLICIES = {
    "core": "Each student must enrol in four core subjects.",
    "dropping": "Dropping elective subjects is not permitted until the end of the second term of F.5, except in special circumstances.",
    "applied": "To take Applied Learning as an elective, apply to the Chairperson of the Life Planning and University Counselling Committee in the second term of F.4. The course will begin in F.5.",
    "languages": "You may study an additional language independently and sit the relevant international examination. Examples include French, German, Japanese, Korean, Spanish and Urdu.",
    "criteria": "When demand exceeds the places available, the College gives priority according to F.3 academic merit in the relevant subjects. Economics and BAFS use English and Mathematics results. Selection for M1 and M2 depends on F.3 Mathematics results. These modules begin in the second term of F.4.",
    "decision": "The College reserves the right to make the final decision in allocating students to classes and subjects.",
}
TABLE = [
    ["Core", "Chinese Language", "7/8"], ["Core", "English Language", "6/7"],
    ["Core", "Mathematics / M1 or M2", "6/2"], ["Core", "Citizenship and Social Development", "3"],
    ["Electives", "X1   Physics / Chemistry / Biology / Economics / Chinese History", "5"],
    ["Electives", "X2   Physics / Chemistry / Biology / History / Business, Accounting and Financial Studies", "5"],
    ["Electives", "X3   Physics / Chemistry / Economics / Geography / Information and Communication Technology", "5"],
    ["Other learning experiences", "Physical Education", "2"],
    ["Other learning experiences", "Ignatian Values Education", "2"],
    ["Other learning experiences", "Homeroom Period", "6"],
    ["Other learning experiences", "Aesthetic Education", "2"],
    ["Other learning experiences", "Values Formation (Religious Formation / Life Education)", "1"],
]
JULY_ACTION = "Check your allocated subjects in the portal."
EVENTS = [
    ("talk", "Selection talk", "Attend with your parent or guardian."),
    ("mock", "Mock result", "Review your timetable. It does not reserve a place."),
    ("july", "July allocation", JULY_ACTION),
    ("final", "Confirmed result", "Check your final timetable in the portal."),
]
VA = re.compile(r"\b(?:V\.?\s*A|visual[\s-]*arts?)\b", re.I)


def start_year(year):
    if not isinstance(year, str) or not re.fullmatch(r"20[0-9]{2}-[0-9]{4}", year) or int(year[5:]) != int(year[:4])+1:
        raise ValueError("Use a consecutive school year such as 2026-2027.")
    return int(year[:4])


def school_year(n):
    return f"{n}-{n+1}"


def _names(items):
    return [s.strip() for s in items if isinstance(s, str) and s.strip() and not VA.search(s)]


def portal_snapshot(config, year):
    """Do not include announcements, enrolment, roster data or credentials."""
    cfg = config if config and config.get("schoolYear") == year else {}
    def local(key):
        if not cfg.get(key):
            return ""
        t = cycle.instant(cfg[key])
        if t.tzinfo is None:
            raise ValueError("Portal times require a time zone.")
        return t.astimezone(HKT).isoformat(timespec="minutes")[:16]
    return {
        "saved": bool(cfg.get("mockOpens")),
        "dates": {k: local(k) for k in DATES},
        "subjects": _names(cfg.get("offeredSubjects", list(SUBJECTS))),
        "third": [s for s in cfg.get("external3rdOptions", cycle.EXTERNAL_THIRD) if s in cycle.EXTERNAL_THIRD],
        "fourth": [s for s in cfg.get("external4thOptions", cycle.EXTERNAL_FOURTH) if s in cycle.EXTERNAL_FOURTH],
        "modules": [m.upper() for m in ("m1", "m2") if cfg.get("askMathModule", True) and cfg.get(m+"Cap") not in (0, "0")],
    }


def confirmed_blocks(client, year):
    """Only expose the previous cohort's distinct subject groups, never student records."""
    prev = school_year(start_year(year)-1)
    groups = {}
    for record in client.list_docs(f"selection/{prev}/finalResults"):
        for item in record.get("finalAssignments") or []:
            block, subj = item.get("block"), item.get("subject")
            if block and subj and not item.get("isExternal") and not VA.search(subj):
                groups.setdefault(block, set()).add(subj)
    short = {"BAFS": "Business, Accounting and Financial Studies", "ICT": "Information and Communication Technology"}
    return [block + "   " + " / ".join(short.get(s, SUBJECTS.get(s, s)) for s in sorted(subjects))
            for block, subjects in sorted(groups.items())]


def current_wording(draft):
    """Update only the original July prompt, preserving custom copy and saved revisions."""
    for i, event in enumerate(draft["events"]):
        if event["kind"] == "july" and event["action"] == "Discuss your result with your parents and teachers.":
            draft = deepcopy(draft)
            draft["events"][i]["action"] = JULY_ACTION
            draft["reviewed"] = False
            break
    return draft


def new_draft(year, previous=None, blocks=None):
    start_year(year)
    if previous:
        draft = deepcopy(current_wording(previous))
        for e in draft["events"]:
            e["date"] = e["time"] = ""
    else:
        draft = {
            "policy": POLICIES.copy(), "contact": "Mr Thomas Hung, Assistant Principal  |  kshung@wahyan.edu.hk",
            "timetable": deepcopy(TABLE), "referenceYear": "2026-2027", "source": "School guideline",
            "events": [dict(kind=k, name=n, date="", time="", action=a) for k, n, a in EVENTS],
        }
    if blocks:
        replace_blocks(draft, blocks, year)
    draft.update(portal=portal_snapshot(None, year), reviewed=False)
    return draft


def replace_blocks(draft, blocks, year):
    rows = draft["timetable"]
    periods = [r[2] for r in rows if r[0] == "Electives"]
    draft["timetable"] = ([r for r in rows if r[0] == "Core"] +
                          [["Electives", b, periods[i] if i < len(periods) else "5"] for i, b in enumerate(blocks)] +
                          [r for r in rows if r[0] == "Other learning experiences"])
    # A cohort selecting in 2025-26 enters F.4 in 2026-27.
    draft.update(referenceYear=year, source="Confirmed allocation")


def validate_draft(draft):
    def check(b):
        if not b:
            raise ValueError("Invalid guideline data. Reopen a saved version.")
    def fields(obj, keys):
        check(isinstance(obj, dict) and obj.keys() == set(keys))
    def line(x, size=240):
        check(isinstance(x, str) and len(x) <= size and not re.search(r"[\x00-\x08\x0b-\x1f]", x))
        if VA.search(x):
            raise ValueError("Remove Visual Arts from the student guideline.")
    fields(draft, ("policy", "contact", "timetable", "referenceYear", "source", "events", "portal", "reviewed"))
    fields(draft["policy"], POLICIES)
    for value in draft["policy"].values():
        line(value, 1800)
    line(draft["contact"])
    start_year(draft["referenceYear"])
    check(draft["source"] in ("School guideline", "Confirmed allocation", "Edited timetable"))
    check(type(draft["reviewed"]) is bool)
    rows = draft["timetable"]
    check(isinstance(rows, list) and 1 <= len(rows) <= 30)
    for row in rows:
        check(isinstance(row, list) and len(row) == 3 and row[0] in ("Core", "Electives", "Other learning experiences"))
        line(row[1], 480)
        line(row[2], 24)
    events = draft["events"]
    check(isinstance(events, list) and len(events) <= 20)
    kinds = []
    for e in events:
        fields(e, ("kind", "name", "date", "time", "action"))
        for s in e.values():
            line(s)
        check(e["kind"] in {k for k, _, _ in EVENTS} | {"custom"})
        if e["kind"] != "custom":
            check(e["kind"] not in kinds)
            kinds.append(e["kind"])
    p = draft["portal"]
    fields(p, ("dates", "subjects", "third", "fourth", "modules", "saved"))
    fields(p["dates"], DATES)
    check(type(p["saved"]) is bool)
    for v in p["dates"].values():
        line(v, 16)
    for key in ("subjects", "third", "fourth", "modules"):
        check(isinstance(p[key], list) and len(p[key]) <= 20)
        for s in p[key]:
            line(s, 64)
    return draft


def date_label(t, timed=True):
    return f"{t.day} {t.strftime('%b %Y')}" + (t.strftime(", %H:%M") if timed else "")


def external_names(codes):
    full = {"ERS": "Ethics and Religious Studies (ERS)", "PE": "Physical Education (PE)"}
    names = [full.get(s, s) for s in codes]
    return ", ".join(names[:-1]) + " or " + names[-1] if len(names) > 1 else names[0]


def calendar(draft, year):
    start = start_year(year)
    portal = draft["portal"]
    issues, events, moments = [], [], {}
    if not portal["saved"]:
        issues.append("Save the annual dates in Student portal, then refresh the guideline.")
    for k, raw in portal["dates"].items():
        if raw:
            moments[k] = datetime.strptime(raw, "%Y-%m-%dT%H:%M")
    if portal["saved"]:
        try:
            if not all(k in moments for k in DATES if k != "appealOpens"):
                raise ValueError("Complete the opening times and deadlines in Student portal.")
            cycle.calendar_dates({"schoolYear": year, **{k: v.replace(tzinfo=HKT).isoformat() for k, v in moments.items()}})
        except ValueError as ex:
            issues.append(str(ex))
    for idx, (name, action) in enumerate([
        ("Mock choices", "Discuss your choices with your parent or guardian and teachers, then submit your mock ranking."),
        ("Official choices", "Discuss your choices again before submitting a new ranking. Mock choices do not carry over."),
        ("Appeals", "Request a change after the July allocation is published."),
    ]):
        begin, end = (moments.get(k) for k in DATES[idx*2:idx*2+2])
        when = "Dates to be confirmed"
        if end and (begin or idx == 2):
            when = (date_label(begin) if begin else "On July publication") + " to\n" + date_label(end)
        events.append((idx*2+1, begin or end, [name, when, action]))

    order = {"talk": 0, "mock": 2, "july": 4, "final": 6, "custom": 7}
    for e in draft["events"]:
        name = e["name"].strip()
        when, instant = "Date to be confirmed", None
        if not name or not e["action"].strip():
            issues.append("Complete the event name and instructions, or remove the event.")
        try:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", e["date"]) or (e["time"] and not re.fullmatch(r"[0-2]\d:[0-5]\d", e["time"])):
                raise ValueError
            instant = datetime.strptime(e["date"] + "T" + (e["time"] or "00:00"), "%Y-%m-%dT%H:%M")
            when = date_label(instant, bool(e["time"]))
            if not date(start, 1, 1) <= instant.date() < date(start+1, 10, 1):
                issues.append(f"{name} falls outside {year}.")
            moments[e["kind"]] = instant
        except ValueError:
            issues.append(f"Set a valid date for {name or 'the event'} and use 24-hour time (HH:mm).")
        events.append((order[e["kind"]], instant, [name or "Event", when, e["action"]]))
    for lo, hi, msg in [
        ("stage1Deadline", "mock", "Release mock results after mock choices close."),
        ("mock", "officialOpens", "Release mock results before official choices open."),
        ("officialDeadline", "july", "Release the July allocation after official choices close."),
        ("july", "stage2Deadline", "Release the July allocation before appeals close."),
        ("stage2Deadline", "final", "Confirm results after appeals close."),
    ]:
        if lo in moments and hi in moments and moments[lo] >= moments[hi]:
            issues.append(msg)
    if "july" in moments and "appealOpens" in moments and moments["july"] > moments["appealOpens"]:
        issues.append("Appeals cannot start before the July allocation is published.")
    if not any(e["kind"] == "july" for e in draft["events"]):
        issues.append("Add a July allocation event to check when appeals can start.")
    if all(t or (i == 5 and "july" in moments) for i, t, _ in events):
        events.sort(key=lambda item: (item[1] if item[0] != 5 else moments.get("appealOpens", moments.get("july") or item[1]), item[0]))
    else:
        events.sort(key=lambda item: item[0])
    return [e for _, _, e in events], list(dict.fromkeys(issues))


def content(year, draft, is_draft=True):
    draft = current_wording(validate_draft(draft))
    events, issues = calendar(draft, year)
    p, wording = draft["portal"], draft["policy"]
    names = [SUBJECTS.get(s, s) for s in p["subjects"]]
    if len(names) < 3:
        issues.append("Check the school elective list in Student portal.")
    if any(not t.strip() for t in [*wording.values(), draft["contact"]]):
        issues.append("Complete the policy wording and contact details.")
    if any(not s.strip() or not n.strip() for _, s, n in draft["timetable"]):
        issues.append("Complete the timetable subjects and periods.")
    if not draft["reviewed"]:
        issues.append("Confirm the annual details after reviewing the draft.")
    options = "Choose three school electives."
    if p["third"] and p["third"] == p["fourth"]:
        options += (f" You may take {external_names(p['third'])} as an external elective "
                    "in place of your third school elective or as a fourth elective.")
    else:
        if p["third"]:
            options += f" You may replace the third with {external_names(p['third'])} externally."
        if p["fourth"]:
            options += f" With three school electives, you may add {external_names(p['fourth'])} as an external fourth."
    modules = " or ".join(p["modules"])
    maths = f" You may also choose {modules} for the Extended Part of Mathematics." if modules else ""
    external = "Select any external elective separately. " if p["third"] or p["fourth"] else ""
    main = ("Your top two are your main choices if you take an external third. Otherwise, your top three count."
            if p["third"] else "Your top three are your main choices.")
    module_step = "Review your preferences."
    if modules:
        backup = " You may select the other module as a backup." if len(p["modules"]) > 1 else ""
        module_step = f"Choose {modules} if you wish.{backup}"
    instructions = [
        "Discuss your choices with your parent or guardian and teachers. Sign in with your school Google account and choose your elective combination.",
        f"Rank all {len(names)} school electives. {main} The rest are backups.",
        external + module_step,
        "Confirm that your parent or guardian agrees. Submit and check for “Saved”. A draft does not count.",
        "Check results in the portal. To appeal, choose a change, give a reason in up to 300 characters, confirm parent agreement and submit.",
    ]
    data = dict(year=year, draft=is_draft, referenceYear=draft["referenceYear"], contact=draft["contact"],
                timetable=draft["timetable"], events=events, decision=wording["decision"], instructions=instructions,
                sections=[
                    dict(heading="Core subjects and electives (Category A)", paragraphs=[
                        wording["core"] + maths, options, "School electives include " + ", ".join(names) + ".", wording["dropping"]]),
                    dict(heading="Applied Learning (Category B)", paragraphs=[wording["applied"]]),
                    dict(heading="Other Languages (Category C)", paragraphs=[wording["languages"]]),
                    dict(heading="Selection criteria", paragraphs=[wording["criteria"]]),
                ])
    return data, issues
