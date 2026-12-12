# Subject Allocator

Local web application and CLI for secondary school subject allocation and elective block timetabling. Runs on **Python 3 standard library only** (zero third-party packages required).

## Quick Start

### macOS Double-Click Launcher
Double-click `Start Subject Allocator.command` to start the local server on port `8765` and open your browser automatically.

### Windows Double-Click Launcher
Double-click `Start Subject Allocator.bat` to start the local server on port `8765` and open your browser automatically (requires **Python 3.10+** from [python.org/downloads](https://www.python.org/downloads/) with **"Add python.exe to PATH"** checked).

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
  --classes VA=0..1 \
  --mode cohort_satisfaction \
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

For the optional browser regression test, use Node.js with the `playwright` package and its Chromium browser installed. Run `node tests/browser_workflow.cjs` from the project directory. Set `PYTHON` to the Python executable if needed.

The check starts a fresh local simulator on a temporary port and uses sample data. It covers the five workbench stages, Excel export and reimport, Hong Kong deadlines, outdated results, and student ranking and submission. It does not require a Firebase account.
