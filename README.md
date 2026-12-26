# Subject Allocator · Wah Yan College, Hong Kong

Form 3 students rank their Form 4 electives, see their own allocations and request changes. The allocation committee plans staffing, applies academic priority and publishes results from a **desktop-only workbench**.

## Add the student portal to the school web app hub

**Start with a link to [Elective Subject Portal](https://wyhk-electives-allocator.web.app/).** This works with the existing Firebase project and Google sign-in. Adding the link requires no deployment of this repository, database migration or Python server on the hub.

| Hub entry | Value |
| --- | --- |
| Title | Elective Subject Portal |
| Description | Rank your Form 4 electives, check your allocation and submit an appeal. |
| Audience | Form 3 students in the participating cohort |
| Destination | `https://wyhk-electives-allocator.web.app/` |
| Open as | Top-level page or new tab. [Hosting headers](firebase/firebase.json) set `X-Frame-Options: DENY`. |
| Staff access | Allocation committee members run the local workbench. Form teachers receive their own class report. |

### Copy this task into the hub's AI coding agent

```text
Work in the school hub repository. Read its contributor instructions and find
one existing external student app. Follow its registry, role checks, design
and tests. Add “Elective Subject Portal” for the participating Form 3 cohort.
Open https://wyhk-electives-allocator.web.app/ as a top-level page. If the hub
opens a new tab, use its safe external-link component or rel="noopener noreferrer".

Use the hub's existing audience mapping. If no mapping exists, report the
missing decision before expanding access. Pass no student ID, email, token,
school year, stage or simulator flags in the URL. Keep Firebase sign-in in the
portal. Do not embed the teacher app, copy school data, change the schedule,
publish results or deploy Firebase.

Test authorised and unauthorised hub views and the link destination. Report
the files changed, tests run, unresolved assumptions and how to remove the entry.
```

The hub controls who sees the entry. Firebase separately checks who can read or submit data. Students may see a Google account chooser even when signed into the hub. Use the same link all year. To roll back, remove the hub entry. Existing bookmarks and records still work.

### If the school needs more than a link

| Requirement | Implementation |
| --- | --- |
| Serve the student page under a school URL | Follow [Hosting under a school URL](#hosting-under-a-school-url). The student page still uses Firebase Auth and Firestore. |
| Share the hub login or move the database | First identify the hub's identity provider, trusted student identifier, Firebase project and data owner. Agree on account mapping and sign-out behaviour before changing authentication. |
| Offer the teacher workbench online | Treat this as a separate architecture change. The Python server assumes one trusted local operator and keeps sensitive state in process-wide caches. Keep it bound to loopback. |

## How the two applications connect

```text
School hub ──link──► Student browser ──Firebase Auth + Firestore SDK──► Firestore
                                                                         ▲
Committee browser ──localhost──► Python workbench ──Firestore REST────────┘
                                  │
                                  └── local marksheets, solver, workfiles and exports
```

Students can use the hosted portal while the teacher's computer is off. The teacher signs in separately for live sync. The workbench passes a Firebase ID token to the local Python server for Firestore requests. There is no shared hub API in this repository.

| Task | Start here |
| --- | --- |
| Student page, authentication and data reads | [Student HTML](firebase/public/index.html) and [student.js](firebase/public/js/student.js) — `initFirebaseSdk`, `portalConfig`, `recordPath`, `readStudentRecords` |
| Access, deadlines and permitted fields | [firestore.rules](firebase/firestore.rules) — `isTeacher`, `isOwnStudent`, `choiceWindow`, `changeWindow` |
| Desktop UI and local endpoints | [Teacher HTML](static/index.html), [app.js](static/js/app.js) and [app.py](app.py) — `SubjectAllocatorHandler` |
| Annual calendar and publication checks | [selection_cycle.py](allocator/selection_cycle.py) and [firebase_sync.py](allocator/firebase_sync.py) — `current`, `publication_target`, `_check_result_coverage` |
| Files, allocation and reports | [Parsers](allocator/parsers.py), [initial solver](allocator/solver.py), [appeals solver](allocator/appeals.py), [saved results](allocator/publication.py) and [exports](allocator/exporter.py) |

**Keep the local server private.** `/student` and `/api/student-portal/*` are simulator routes. The simulator can select a student by ID. Never proxy these routes or the teacher's `/api/*` endpoints through the hub. A shared staff service would need its own authentication, permissions, isolated workspaces, storage and audit controls.

For a native rewrite, trace one synthetic student through [the annual workflow test](tests/annual_selection.cjs) first. The desktop uses the following local calls. Reuse the Python validation and allocation logic if you build another staff interface.

| Operation | Local POST endpoints in order |
| --- | --- |
| Generate and review a timetable | `/api/portal/pull-stage1` → `/api/parse-order` → `/api/solve` → `/api/portal/status` |
| Publish a mock or July allocation | `/api/portal/publish-round1` after the teacher confirms coverage |
| Process and confirm appeals | `/api/portal/pull-stage2` → `/api/stage2/solve` → `/api/portal/status` → `/api/portal/publish-final` |

These are internal calls. Use `target: "simulator"` for portal tests. A publish call can write records and advance the milestone.

## Run a safe local preview

Use Python 3.10+ with the standard library. Run from the repository root, substituting `python3` if needed.

```sh
python app.py --host 127.0.0.1 --port 8765 --no-browser
```

Alternatively, double-click `Start Subject Allocator.bat` on Windows or `Start Subject Allocator.command` on macOS. Use the port printed by the server if 8765 is occupied.

1. Open [the workbench](http://127.0.0.1:8765/) and confirm **Portal settings → Local simulator**. Use **Load sample** in a fresh session.
2. Open [the student simulator](http://127.0.0.1:8765/student) in another tab. Use sample records only. [Health check](http://127.0.0.1:8765/api/health) should return `"status": "ok"`.
3. For batch processing, run `python cli.py --help`. The [CLI](cli.py) supports initial allocation and appeals. It is independent of the hub.

A fresh clone can run the simulator without Firebase credentials. Keep real data out of development fixtures, screenshots, agent prompts and logs.

## Preserve the school workflow

| When | Committee action | Student experience |
| --- | --- | --- |
| Oct–Nov | Set the school year, roster and dates in **1. Collect choices**. | Submit or revise mock choices. |
| November | Pull mock choices. Use **2. Plan & allocate → Estimate staffing** without marks. Share the anonymous staffing workbook with management. | No trial result is published. |
| January | Import mid-year marks or ranks. Review and publish the mock allocation. | Check the indicative result. |
| May | Collect a fresh official ranking and pull it after the deadline. | Submit official choices. Mock choices do not carry over. |
| July | Import approved marks or ranks. Publish the initial allocation and download class reports. | Check the result and appeal during the permitted period. |
| After appeals close | Pull the latest requests in **3. Review appeals**, generate the final allocation in **4. Finalise results**, then review recipients in **5. Publish & export**. | See the confirmed timetable and individual appeal outcome. |

- Use academic merit for published allocations and official appeals. Keep the ICT formula **4 × Computer Literacy + English + Mathematics**. Use Mathematics priority for M1 and M2.
- Allow three school electives, two school electives plus an external third, or three school electives plus an external fourth. Music, ERS and PE can be third or fourth. Visual Arts is external fourth only.
- Block release until every eligible student has a complete result. Review missing IDs and explicit exclusions by class. A missing mark does not justify automatically excluding a student.
- Save **Workfile → Save workfile** before refreshing, closing or replacing a cohort. To republish from a file, use a Final audit workbook with intact decision history. CSV imports support roster export only.

## Firebase data and identity

Use the existing [rules](firebase/firestore.rules) and [calendar logic](allocator/selection_cycle.py) when adapting storage. The paths below describe the scheduled annual workflow. Older single-round collections remain for compatibility.

| Firestore path | Purpose |
| --- | --- |
| `config/public` | School year, milestone, subjects, schedule and notice. Reads require an authorised signed-in account. |
| `config/admins` | Additional committee email addresses. Review the built-in teacher account in `isTeacher()` too. |
| `students/{studentId}` | Roster shared across phases. Preserve IDs as strings. |
| `selection/{year}/settings/subjects` | Fixed subject order for a year such as `2026-2027`. Each position in `ranks` corresponds to that subject's position. |
| `selection/{year}/{form}/{studentId}` | The collections `formA` and `formB` store mock and official rankings separately. |
| `selection/{year}/{resultType}/{studentId}` | Individual timetables in `mockResults` (January), `results` (July) and `finalResults` (confirmed). |
| `selection/{year}/appeals/{studentId}` | Student change request. |
| `auditLogs/{logId}` | Append-only submission and appeal events. |

Students use verified school Google accounts. Rules require an existing roster record and match the signed-in email to the roster email or `s{studentId}@wahyan.edu.hk`. The browser can infer the ID or request it manually. Treat the ID as a lookup key. Authorisation stays in Firestore rules. Changing the client domain alone cannot change access.

The six schedule fields are `mockOpens`, `stage1Deadline`, `officialOpens`, `officialDeadline`, `appealOpens` and `stage2Deadline`. Display them in 24-hour Hong Kong time. A blank appeal opening means appeals can start upon July publication. Scheduled `form_b` and `form_c` are derived from dates and published milestones. Avoid adding a hub scheduler or duplicating deadlines in the app entry.

**Keep committee data local.** The portal exchanges roster details, preferences, individual results, appeals and audit events. Keep marks, academic ranks, cut-offs, solver diagnostics, full audits, `*.allocator.json` and `portal_backups/` off the hub. Pulling choices saves a local CSV backup. Distribute only the relevant class workbook to each form teacher.

> **Known issue for teacher sync at `d3884af`.** The annual settings writer includes `announcementPhase`, which the checked-in `config/public` rules omit from the allowed fields. A teacher write with that field was rejected in the Firestore emulator. This can affect schedule saves and publication updates. Before enabling these writes in a new deployment, reconcile the writer and rules and test with a teacher identity. A hub link needs no settings write.

## Hosting under a school URL

Skip this section for an external link. For a separate school-hosted page, test with an isolated Firebase project first.

1. Serve [firebase/public/](firebase/public/) as a standalone document, for example at `/electives/`. Keep the trailing slash, relative CSS and module paths, and `./firebase-config.js`. Ensure the hub's catch-all route does not return its own HTML for these files.
2. Generate the client config from the target project's web app settings using [the example](firebase/public/firebase-config.example.js). The file sets `window.__FIREBASE_CONFIG__` and `window.__PORTAL_SCHOOL_DOMAIN__`. The generated file is ignored by Git. Never serve `.portal_config.json`, the repository root or service-account credentials.
3. Check the new host in Firebase Authentication's authorised domains. Preserve the popup and cache headers in [firebase.json](firebase/firebase.json). Check that the school's content policy permits the pinned SDK imports, Google sign-in and Firestore requests.
4. Use a separate page for the portal. `initFirebaseSdk` reuses an existing default Firebase app. Loading it inside a hub that uses a different Firebase project can select the wrong database. Test account switching, local drafts and sign-out on a shared device.
5. If a new Firebase project is required, review [FIREBASE_SETUP.md](FIREBASE_SETUP.md) for setup details. Some examples use legacy screens and collections. Use the annual paths above and check the target project before deploying. Hosting and Firestore rules are separate releases.

## Verify the handoff

For a link-only change, run the hub's own tests. Confirm an eligible student sees the entry, an unrelated role does not, the destination has no personal query parameters, and the portal opens outside an iframe. Check sign-in and sign-out with approved test accounts. Do not submit production choices as a test.

For changes inside this repository, run from the project root.

```sh
python -m unittest discover -s tests -v
node tests/browser_workflow.cjs
```

The browser suite requires Node.js, the `playwright` package and its Chromium browser (`npx playwright install chromium` after installing Playwright). It starts an isolated simulator. Set `PYTHON` if the executable is not on the default path. The optional `SUBJECT_ALLOCATOR_FORM_A` fixture is a local Numbers workbook. Keep it outside Git.

For rules or identity changes, install the Firebase CLI and a compatible Java runtime. Run the suite against the disposable demo project.

```sh
cd firebase
firebase emulators:exec --only firestore --project demo-subject-allocator "node ../tests/browser_workflow.cjs"
```

Use [the annual browser scenario](tests/annual_selection.cjs) for the calendar and release checks and [the Firestore scenario](tests/firestore_workflow.cjs) for access checks. Exercise two distinct students, an unauthorised account and a committee member. Verify cross-student reads fail, deadlines hold, missing results block publication and a teacher can save the actual annual settings payload. Emulator fixture setup alone does not verify teacher permissions.
