# Subject Allocator

Local web application and CLI for secondary school subject allocation and elective block timetabling. Runs on **Python 3 standard library only** (zero third-party packages required).

## Quick Start

### macOS Double-Click Launcher
Double-click `Start Subject Allocator.command` to start the local server on port `8765` and open your browser automatically.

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

## Capabilities
- **Student Subject Choices**: Parses multi-sheet or single-sheet `.numbers` (Snappy `.iwa`), `.xlsx` (`sharedStrings.xml` and `inlineStr`), and `.csv` / `.tsv` (UTF-8 / UTF-8-BOM), auto-detecting student identity columns (`Class`, `#`, `ID`, `Name`, `姓名`) and ordinal/numeric subject preference columns, with live demand summaries and validation checks.
- **Per-Subject Allocation Order**: Supports Format A (`Student × Subject` rank or mark matrix with optional `Overall` fallback), Format B (ordered student ID lists per subject), and Format C (blank mock mode).
- **Configurable Blocks & Subjects**: 2 to 5 time blocks (`X1..X5`), per-subject `Min..Max` class ranges (scenario comparison), per-subject max class size, and block placement rules (`Spread across blocks`, `Any allowed block`, allowed-block checkboxes).
- **Dual Exact Optimization Modes**:
  1. **Mode 1 — Max Cohort Satisfaction + Per-Subject Order Tie-Break**: Canonical symmetry-breaking layout enumeration, block-conflict + Lagrangian dual screening, and exact Column-Generation Revised Simplex + Branch-and-Bound MILP for both **Option A (Max Top-K Hits)** and **Option B (Min Worst Rank / Fairness)**, with exact lexicographic merit tie-breaking.
  2. **Mode 2 — Strict Per-Subject Merit Priority (Zero Justified Envy)**: Block-feasible Student-Proposing Deferred Acceptance with vacancy/envy repair across candidate layouts, guaranteeing zero justified envy while maximizing cohort satisfaction.
- **Formatted Exports**: Multi-sheet `.xlsx` workbooks (`Summary`, per-class tabs, `All Students`, `X1..XK Rosters`) with CJK column-width calculation, plus UTF-8 BOM `.csv` and `.zip` bundles.

## Running Tests
```bash
python3 -m unittest discover -s tests -v
```
