# Subject Allocator · Wah Yan College, Hong Kong

Form 3 students rank their Form 4 electives, view their allocations and request changes through the [Elective Subject Portal](https://wyhk-electives-allocator.web.app/). The allocation committee uses a desktop-only workbench to estimate staffing, allocate places, review appeals and publish results.

## Current application architecture

| Component | Runtime | Responsibilities |
| --- | --- | --- |
| Student portal | [Firebase Hosting](firebase/firebase.json), HTML, CSS and JavaScript | Google sign-in through Firebase Authentication, individual choices, results and appeals through the Firestore SDK |
| Teacher workbench | Local browser and Python 3.10+ standard library | File imports, allocation, appeals, reports and teacher-authorised Firestore sync through the REST API |
| Command-line interface | Python | Batch allocation and appeals using local files |

The student portal operates while the teacher's computer is off. For live sync, the teacher signs in separately. The workbench passes a Firebase ID token to the local Python server for Firestore requests.

The local server defaults to `127.0.0.1:8765`. It assumes one trusted operator and holds recent calculation results in memory. The local `/student` preview and `/api/student-portal/*` routes use a simulator that permits student selection by ID.

## Source map

| Function | Files and entry points |
| --- | --- |
| Student interface and data access | [Student HTML](firebase/public/index.html) and [student.js](firebase/public/js/student.js) — `initFirebaseSdk`, `portalConfig`, `recordPath`, `readStudentRecords` |
| Access control and submission periods | [firestore.rules](firebase/firestore.rules) — `isTeacher`, `isOwnStudent`, `choiceWindow`, `changeWindow` |
| Desktop interface and local endpoints | [Teacher HTML](static/index.html), [app.js](static/js/app.js) and [app.py](app.py) — `SubjectAllocatorHandler` |
| Calendar, synchronisation and publication | [selection_cycle.py](allocator/selection_cycle.py) and [firebase_sync.py](allocator/firebase_sync.py) — `current`, `publication_target`, `_check_result_coverage` |
| Student guidelines | [Editor](static/js/guidelines.js), [annual content and checks](allocator/guidelines.py), [revision storage](allocator/guideline_store.py) and [two-page Word and PDF layout](allocator/guideline_export.py) |
| File formats and allocation | [Parsers](allocator/parsers.py), [initial solver](allocator/solver.py), [appeals solver](allocator/appeals.py), [saved results](allocator/publication.py) and [exports](allocator/exporter.py) |
| Batch processing | [cli.py](cli.py) |

### Workbench endpoints

| Operation | Local POST endpoints |
| --- | --- |
| Prepare student guidelines | `/api/guidelines/` with `open`, `shared`, `context`, `preview`, `save`, `sync`, `history`, `version` or `export` |
| Generate and review a timetable | `/api/portal/pull-stage1` → `/api/parse-order` → `/api/solve` → `/api/portal/status` |
| Publish a mock or July allocation | `/api/portal/publish-round1` |
| Process and confirm appeals | `/api/portal/pull-stage2` → `/api/stage2/solve` → `/api/portal/status` → `/api/portal/publish-final` |

Portal requests distinguish the local simulator from live Firebase through the `target` field. Live publication writes individual results and updates the published milestone.

## Annual workflow

| When | Committee workflow | Student experience |
| --- | --- | --- |
| Oct–Nov | **1. Collect choices** sets the school year, roster and dates. | Students submit or revise mock choices. |
| November | **2. Plan & allocate → Estimate staffing** uses preferences without marks and produces an anonymous staffing workbook. | The staffing trial stays local. |
| January | Mid-year marks or ranks determine the mock allocation. | Students see an indicative timetable. |
| May | The workbench collects a fresh set of official choices. | Students submit a new ranking. Mock choices do not carry over. |
| July | Approved academic marks or ranks determine the initial allocation. Class reports are available for form teachers. | Students view their allocation and can appeal during the scheduled period. |
| After appeals close | **3. Review appeals** collects requests, **4. Finalise results** calculates outcomes and **5. Publish & export** checks coverage before release. | Students see the confirmed timetable and their own appeal outcome. |

### Preparing the annual handout

Open **1. Collect choices → Student guidelines** and select the year in which the students are in F.3. The two-page preview shows their F.4 entry year separately.

1. **Portal dates** reads the saved schedule in Hong Kong time. Change dates in **Student portal**. Editing the guideline never changes a collection window.
2. **School events** covers the talk, mock result, July allocation, confirmed result and any additional events. Each new year starts with blank event dates. Policy wording, contact details and timetable periods carry forward.
3. **Reference timetable** uses the previous cohort’s confirmed elective blocks when available. The supplied school timetable is the starting point for the first year without results. Check the reference year and periods before confirming.
4. **Save locally** keeps revisions in `guideline_archive/` beside the local portal configuration. **Save & sync** also writes to the selected simulator or teacher-only Firebase archive. Local and Firebase projects have separate histories. If two versions differ, compare them and choose the changes to keep.
5. Download a **Draft** at any time while it fits two A4 pages. Confirm the annual details and choose **Final** for distribution. The workbench checks the saved dates again before creating the editable Word document or PDF.

### Allocation rules

- Published allocations and official appeals follow academic merit. The ICT formula is **4 × Computer Literacy + English + Mathematics**. Mathematics priority applies to M1 and M2.
- Students may take three school electives, two school electives plus an external third, or three school electives plus an external fourth. Music, ERS and PE can be third or fourth. Existing Visual Arts receipts remain available for teacher review. New choices exclude Visual Arts.
- Publication requires a complete result for every eligible student. The review shows missing results and explicit exclusions by class. Missing marks do not automatically exclude a student.
- A saved Final audit workbook with intact decision history supports republication. CSV imports in **Publish & export** support roster export only.

## Firebase data and identity

Students sign in with verified school Google accounts. Firestore rules require an existing roster record and match the signed-in email to the roster email or `s{studentId}@wahyan.edu.hk`. The browser infers the ID from the email where possible or asks for it separately. The ID alone grants no access.

| Firestore path | Purpose |
| --- | --- |
| `config/public` | School year, published milestone, subjects, dates and notice |
| `config/admins` | Committee email addresses in addition to the teacher account defined in `isTeacher()` |
| `guidelines/{year}` and `guidelines/{year}/versions/{version}` | Teacher-only guideline and append-only revision history, saved together |
| `students/{studentId}` | Roster shared across phases, with student IDs stored as strings |
| `selection/{year}/settings/subjects` | Fixed subject order for an academic year such as `2026-2027`. The positions in `ranks` follow this order. |
| `selection/{year}/{form}/{studentId}` | Separate mock and official rankings in `formA` and `formB` |
| `selection/{year}/{resultType}/{studentId}` | Individual timetables in `mockResults` (January), `results` (July) and `finalResults` (confirmed) |
| `selection/{year}/appeals/{studentId}` | Student change request |
| `auditLogs/{logId}` | Append-only submission and appeal events |

### Schedule and notices

The workbench displays dates in 24-hour Hong Kong time.

| Period | Opens | Deadline |
| --- | --- | --- |
| Mock choices | `mockOpens` | `stage1Deadline` |
| Official choices | `officialOpens` | `officialDeadline` |
| Appeals | `appealOpens` or July publication if blank | `stage2Deadline` |

Appeals require a published July allocation. The portal derives the official choice phase (`form_b`) and appeal phase (`form_c`) from the dates and published milestones.

The optional `announcementPhase` field in `config/public` controls notice visibility. It normally matches the stored milestone. Official choices can use `form_b` while the stored milestone is still `form_a` or `mock_results`. Appeals share the `allocated` notice. This field grants no submission rights.

### Local data

Marks, academic ranks, cut-offs, solver diagnostics and committee audits stay on the teacher's computer. Pulling choices saves a CSV backup in `portal_backups/`. The **Workfile** menu saves and restores committee work in `*.allocator.json` files. The class report ZIP contains a separate workbook for each form teacher.

## Local development

The simulator runs without Firebase credentials. The repository includes Windows and macOS launchers, `Start Subject Allocator.bat` and `Start Subject Allocator.command`. The equivalent command from the repository root is available below.

```sh
python app.py --host 127.0.0.1 --port 8765 --no-browser
```

Default local addresses are the [teacher workbench](http://127.0.0.1:8765/), [student simulator](http://127.0.0.1:8765/student) and [health check](http://127.0.0.1:8765/api/health). The server prints the actual address if the preferred port is occupied. **Load sample** provides a demonstration cohort. `python cli.py --help` lists the batch options.

## Tests

The Python suite uses the standard library. Two optional tests use a local Numbers workbook specified by `SUBJECT_ALLOCATOR_FORM_A`. The browser suite uses Node.js, Playwright and Chromium with an isolated simulator.

```sh
python -m unittest discover -s tests -v
node tests/browser_workflow.cjs
```

The [annual browser scenario](tests/annual_selection.cjs) covers the calendar and publication workflow. The [Firestore scenario](tests/firestore_workflow.cjs) runs against a disposable emulator project with synthetic accounts and requires the Firebase CLI and a compatible Java runtime.

```sh
cd firebase
firebase emulators:exec --only firestore --project demo-subject-allocator "node ../tests/browser_workflow.cjs"
```
