# Subject Allocator

Local web application and CLI for secondary school subject allocation and elective block timetabling. Runs on **Python 3 standard library only** (zero third-party packages required).

## Quick Start

### macOS Double-Click Launcher
Double-click `Start Subject Allocator.command` to start the local server on port `8765` and open your browser automatically.

### Windows Double-Click Launcher
Double-click `Start Subject Allocator.bat` to start the local server on port `8765` and open your browser automatically (requires **Python 3.10+** from [python.org/downloads](https://www.python.org/downloads/) with **"Add python.exe to PATH"** checked).

## Annual subject selection

In **1. Collect choices → Student portal**, check the school year and subjects, set the opening times and deadlines for mock choices, official choices and appeals in 24-hour Hong Kong time, and use **Save roster & dates**. If the roster is already on the portal, use **Save schedule**. Mock and official choices default to opening at midnight on 1 October and 1 May respectively. Official choices must open after the mock deadline. Set **Appeals open** after the official deadline and before the appeal deadline, or leave both opening fields blank to accept appeals as soon as you publish the July allocation. The portal follows the calendar with the desktop app closed. Deploying the software alone leaves existing collections unchanged.

1. **October and November** — Mock choices open at the saved time. Students can revise their ranking until the mock deadline.
2. **November** — Use **Pull mock choices**, then choose **Estimate staffing** in **2. Plan & allocate** without a marksheet. The staffing workbook lists group numbers by block, enrolment and capacity without student names. Use it to discuss staffing with management. The preference trial stays local.
3. **January** — With the mock choices loaded, import mid-year marks or ranks. Generate and review the mock allocation and publish it to students. Download **Class reports** and share each form teacher’s own workbook.
4. **May** — Students submit a fresh ranking when official choices open. Students can still refer to published mock results. Mock choices never carry over. Pull the official choices after the deadline.
5. **July** — Import the approved academic marks or ranks for the year. Generate, review and publish the allocation and download the class reports. Students can see published results immediately. They can submit, edit or withdraw an appeal once the allocation is published and the appeal opening time has arrived, up to the appeal deadline. Use **3. Review appeals** to collect and check requests, **4. Finalise results** to resolve them and **5. Publish & export** to release the confirmed timetables and download rosters.

Students can read only their own results. The class ZIP contains separate workbooks and stays on the teacher’s computer. Share only the corresponding class file with each teacher. Save the committee workfile before closing the desktop app.

Official places and changes require academic merit priority. The ICT formula is **4 × Computer Literacy + English + Mathematics**. Students can take three main electives, two main electives plus one external third, or three main electives plus one external fourth. VA is an external fourth elective only. Music, ERS and PE can be external third or fourth electives.

## Saving and publishing from the desktop workbench

- Use **Workfile → Save workfile** before closing or refreshing the desktop browser. Finish entries and apply any marksheet edits first. Check the download completed and keep the `.allocator.json` file in a restricted committee folder. It can include student details, marksheets, decisions and appeal notes.
- Use **Workfile → Open workfile** to resume. Check the active scenario, result source and portal target. The workfile excludes portal credentials and sign-in state. Recalculate any result marked outdated.
- In **Review appeals**, check import counts before replacing appeals. You can undo the import while the queue remains unchanged. Resolve pending requests in **Finalise results** before publishing.
- Use **Publish & export** to publish a saved **Final audit workbook** with intact decision history. Older workbooks, Round 1 files and CSVs loaded directly into **Publish & export** are for rosters only. To continue from a Round 1 workbook, load it in **Review appeals** and process the appeals first.
- Share the **Roster pack** or **Teaching group CSVs** with authorised teaching staff. Keep the full audit and workfile within the allocation committee.

## Transfer to Another Mac or Windows PC
1. Get the app folder using either option:
   - **Option 1 (Git):**
     ```bash
     git clone https://github.com/kenwong-wyhk/subject-allocator.git
     ```
   - **Option 2 (Portable archive):** Extract `Subject-Allocator-Portable.zip`.
2. Start the local workbench:
   - **macOS:** Double-click `Start Subject Allocator.command`.
   - **Windows:** Double-click `Start Subject Allocator.bat` (install Python 3.10+ from `https://www.python.org/downloads/` with `"Add python.exe to PATH"` if prompted).
3. Restore Firebase sync (optional):
   - Copy your local `.portal_config.json` into the project root folder, **or** paste and save `firebaseConfig` once in **`Student portal -> Firebase configuration`**.
   - To redeploy Firebase Hosting or Firestore rules from that computer, install **Node.js LTS** (`https://nodejs.org/`, needed only for redeployment) and double-click `Deploy Firebase Portal.command` (macOS) or `Deploy Firebase Portal.bat` (Windows).

### Terminal (Web App)
```bash
python3 app.py --port 8765
# Or without auto-opening a browser:
python3 app.py --port 8765 --no-browser
```

### Command-Line Interface (Headless / Batch)
```bash
python3 cli.py choices.numbers \
  --blocks X1,X2,X3 \
  --cap 32 \
  --classes Phy=1..2 \
  --mode strict_merit \
  --out-dir ./allocation_output
```
With an optional per-subject allocation order file:
```bash
python3 cli.py choices.xlsx \
  --order subject_marks.csv \
  --order-format matrix \
  --order-type mark \
  --mode strict_merit \
  --out-dir ./allocation_output
```

Stage 2 Post-Result Subject Appeals (Drop & Add):
```bash
python3 cli.py --stage appeals \
  --round1 Subject_Allocation_linear.xlsx \
  --appeals appeals.csv \
  --order subject_marks.csv \
  --block-swaps allow \
  --appeal-priority merit_priority \
  --out-xlsx ./stage2_appeals.xlsx \
  --out-zip ./stage2_appeals_csv.zip
```

## Capabilities
- **Student Subject Choices**: Parses multi-sheet or single-sheet `.numbers` (Snappy `.iwa`), `.xlsx` (`sharedStrings.xml` and `inlineStr`), and `.csv` / `.tsv` (UTF-8 / UTF-8-BOM), auto-detecting student identity columns (`Class`, `#`, `ID`, `Name`, `姓名`) and ordinal/numeric subject preference columns, with live demand summaries and validation checks.
- **Per-Subject Allocation Order**: Supports Format A (`Student × Subject` rank or mark matrix with optional `Overall` fallback), Format B (ordered student ID lists per subject), and Format C (blank mock mode).
- **Configurable Blocks & Subjects**: 2 to 5 time blocks (`X1..X5`), per-subject `Min..Max` class ranges (scenario comparison), per-subject max class size, and block placement rules (`Spread across blocks`, `Any allowed block`, allowed-block checkboxes).
- **Dual Exact Optimization Modes**:
  1. **Mode 1 — Max Cohort Satisfaction + Per-Subject Order Tie-Break**: Canonical symmetry-breaking layout enumeration, block-conflict + Lagrangian dual screening, and exact Column-Generation Revised Simplex + Branch-and-Bound MILP for both **Option A (Max Top-K Hits)** and **Option B (Min Worst Rank / Fairness)**, with exact lexicographic merit tie-breaking.
  2. **Mode 2 — Strict Per-Subject Merit Priority (Zero Justified Envy)**: Block-feasible Student-Proposing Deferred Acceptance with vacancy/envy repair across candidate layouts, guaranteeing zero justified envy while maximizing cohort satisfaction.
- **Formatted Exports**: Multi-sheet `.xlsx` workbooks (`Summary`, per-class tabs, `All Students`, `X1..XK Rosters`) with CJK column-width calculation, plus UTF-8 BOM `.csv` and `.zip` bundles.
- **Stage 2 Post-Result Appeals (Drop & Add)**: Continue live from any solved Stage 1 scenario or reload saved Round 1 `.xlsx` / `students.csv` exports (preserving `Free` external-3rd blocks and shifted ranks). Build appeals interactively or import from `.numbers` / `.xlsx` / `.csv` / pasted text, toggle non-appealing student protection (`Allow silent block swaps` vs `Strict block lock`) and contested-seat priority (`Max granted appeals` vs `Subject merit priority` with zero justified envy among appellants), enforce `Force Approve` / `Force Reject` overrides with conflict diagnostics, and export Stage 2 `.xlsx` (`Appeal_Summary`, `Appeal_Audit`, `Timetable_Changes`, `All_Students_Final`, per-class tabs, `Block_Rosters_Final`) and CSV `.zip` bundles.
- **Google Firebase Student Portal (Option A — Zero Exam Marks Online)**: Deployable Firebase Hosting + zero-trust Firestore Security Rules project under `firebase/` (see `FIREBASE_SETUP.md`, `Deploy Firebase Portal.command`, and `Deploy Firebase Portal.bat`), plus an offline local simulator at `http://127.0.0.1:8765/student` and a **`Student Portal · Firebase Sync`** tab in the teacher app. Strictly enforces a privacy firewall so exam marks, averages, merit ranks, cut-offs, justified-envy records, repeater tiers, and swap-chain classmate names never leave your computer.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```

Set `SUBJECT_ALLOCATOR_FORM_A` to the local path of the mock Form A responses workbook to include the real-format Numbers tests. Keep that file outside the repository. The macOS launcher tests can also run under Git Bash on Windows.

For the browser regression tests, use Node.js with the `playwright` package and its Chromium browser installed. Run `node tests/browser_workflow.cjs` from the project directory. Set `PYTHON` to the Python executable if needed. The suite starts a temporary local simulator with sample records and covers all five workbench stages, keyboard use, desktop text sizes, file recovery, publication, deadlines and student drafts.

To include the Firebase SDK and rules tests, install the Firebase CLI and a compatible Java runtime, then run the following from the project directory. The test fetches the pinned SDK and uses synthetic identities with a disposable loopback Firestore emulator.

```bash
cd firebase
firebase emulators:exec --only firestore --project demo-subject-allocator "node ../tests/browser_workflow.cjs"
```
