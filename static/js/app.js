/**
 * Subject Allocator frontend application (vanilla ES module, zero dependencies).
 */

const state = {
  cohort: null,         // Parsed cohort from /api/parse or /api/sample
  order: null,          // Parsed allocation order from /api/parse-order or /api/sample
  orderRawFile: null,   // { filename, base64 } or { filename, text } so changing format/type re-parses cleanly
  blockNames: ["X1", "X2", "X3"],
  allocationMode: "cohort_satisfaction", // "cohort_satisfaction" | "strict_merit"
  scoringTarget: "both",                 // "both" | "linear" | "flat_top3_linear"
  subjectsConfig: [],
  results: null,        // Response from /api/solve
  activeScenarioSlug: null,
  activeTab: "summary",
  setupCollapsed: false,
  solving: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function readFileAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const res = String(reader.result || "");
      const idx = res.indexOf(",");
      resolve(idx >= 0 ? res.slice(idx + 1) : res);
    };
    reader.onerror = () => reject(new Error("Could not read file."));
    reader.readAsDataURL(file);
  });
}

async function apiJson(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `Request failed with status ${resp.status}`);
  }
  return data;
}

function showAlert(title, message) {
  $("globalAlertTitle").textContent = title;
  $("globalAlertMessage").textContent = message;
  $("globalAlert").hidden = false;
}

function clearAlert() {
  $("globalAlert").hidden = true;
}

function syncUrlState() {
  const url = new URL(window.location.href);
  if (state.activeTab) {
    url.searchParams.set("tab", state.activeTab);
  }
  if (state.activeScenarioSlug) {
    url.searchParams.set("scenario", state.activeScenarioSlug);
  } else {
    url.searchParams.delete("scenario");
  }
  window.history.replaceState({}, "", url.toString());
}

function readInitialUrlState() {
  const params = new URLSearchParams(window.location.search);
  const tab = params.get("tab");
  if (tab === "summary" || tab === "students" || tab === "rosters") {
    state.activeTab = tab;
  }
  const scen = params.get("scenario");
  if (scen) {
    state.activeScenarioSlug = scen;
  }
}

function formatOrderValue(rank, raw, valueType) {
  if (rank === null || rank === undefined) return "";
  if (raw !== null && raw !== undefined && valueType === "mark") {
    return `#${rank} (${raw})`;
  }
  return `#${rank}`;
}

function rankOrdinal(n) {
  if (n % 100 >= 11 && n % 100 <= 13) return `${n}th`;
  const last = n % 10;
  if (last === 1) return `${n}st`;
  if (last === 2) return `${n}nd`;
  if (last === 3) return `${n}rd`;
  return `${n}th`;
}

function studentRequiredElectives(st, k) {
  if (st && st.in_school_electives !== null && st.in_school_electives !== undefined) {
    return Math.max(1, Math.min(k, Number(st.in_school_electives)));
  }
  const ext3 = st && Array.isArray(st.external_3rd) ? st.external_3rd.length : 0;
  return Math.max(1, k - ext3);
}

// ---------------------------------------------------------------------------
// Cohort & Order loading
// ---------------------------------------------------------------------------

function applyCohort(cohortData) {
  state.cohort = cohortData;
  state.results = null;
  state.activeScenarioSlug = null;
  state.order = null;
  state.orderRawFile = null;

  const nBlocks = state.blockNames.length;
  state.subjectsConfig = buildSuggestedSubjectsConfig(cohortData, nBlocks, Number($("defaultCapInput").value) || 32);

  // Update header badge
  const clsSummary = Object.entries(cohortData.class_counts)
    .map(([cls, cnt]) => `${cls} ${cnt}`)
    .join(", ");
  $("cohortStatusBadge").textContent = `${cohortData.total_students} students (${cohortData.subjects.length} subjects)`;
  $("setupSummaryLine").textContent = `${cohortData.filename}: ${cohortData.total_students} students across ${clsSummary}.`;

  // Render choices meta tags
  const metaParts = [
    `<span class="tag tag--accent">${escapeHtml(cohortData.filename)}</span>`,
    `<span class="tag">${cohortData.total_students} students</span>`,
    ...Object.entries(cohortData.class_counts).map(
      ([c, n]) => `<span class="tag">${escapeHtml(c)}: ${n}</span>`
    ),
  ];
  $("choicesMeta").innerHTML = metaParts.join("");

  // External-elective summary badge
  const extMetaEl = $("externalSummaryMeta");
  const extSum = cohortData.external_summary || {};
  const reducedCnt = Number(extSum.reduced_load_students ?? cohortData.reduced_load_students ?? 0);
  const extraCnt = Number(extSum.extra_elective_students ?? cohortData.extra_elective_students ?? 0);
  if (reducedCnt > 0 || extraCnt > 0) {
    const ext3Subjs = Object.keys(extSum.external_3rd_counts || {}).join("/");
    const parts = [];
    if (reducedCnt > 0) {
      const subjHint = ext3Subjs ? ` (${ext3Subjs} as 3rd)` : "";
      parts.push(
        `${reducedCnt} student${reducedCnt === 1 ? "" : "s"} taking 2 in-school electives${subjHint}`
      );
    }
    if (extraCnt > 0) {
      parts.push(`${extraCnt} taking a 4th external elective`);
    }
    const seats3 = extSum.required_in_school_seats ?? cohortData.required_in_school_seats;
    extMetaEl.innerHTML =
      `<span class="tag tag--accent">${escapeHtml(parts.join("; "))}</span>` +
      (seats3 ? `<span class="tag">${seats3} in-school seats required (3 blocks)</span>` : "");
    extMetaEl.hidden = false;
  } else {
    extMetaEl.innerHTML = "";
    extMetaEl.hidden = true;
  }

  // Validation box
  const val = cohortData.validation;
  if (val && (val.error_count > 0 || val.warning_count > 0 || val.skipped_rows > 0)) {
    $("validationBox").hidden = false;
    $("validationBox").classList.toggle("alert--info", val.error_count === 0);
    $("validationTitle").textContent =
      val.error_count > 0
        ? `${val.error_count} ranking error(s) and ${val.warning_count} warning(s)`
        : `${val.warning_count} validation note(s), ${val.skipped_rows} blank row(s) skipped`;
    const sampleMsgs = (val.issues || []).slice(0, 4).map((x) => `${x.sheet} row ${x.row}: ${x.message}`);
    $("validationDetails").textContent = sampleMsgs.join(" ") || "Empty rows were skipped cleanly.";
  } else {
    $("validationBox").hidden = true;
  }

  $("configBand").hidden = false;
  $("emptyState").hidden = false;
  $("resultsSection").hidden = true;
  $("btnToggleSetup").hidden = true;
  setSetupCollapsed(false);

  renderOrderMeta();
  renderBlockNameInputs();
  renderSubjectsConfigTable();
  updateScoringTargetLabels();
  updateCapacitySummary();
}

function buildSuggestedSubjectsConfig(cohortData, nBlocks, defaultCap) {
  const topKey = `top_${nBlocks}`;
  const threshold = Math.max(2, Math.floor(defaultCap * 0.22));
  const lowDem = cohortData.subjects
    .map((s) => {
      const d = cohortData.demand[s] || {};
      return { s, v: d[topKey] !== undefined ? d[topKey] : (d.top_3 || 0) };
    })
    .filter((x) => x.v <= threshold)
    .sort((a, b) => a.v - b.v)
    .slice(0, 2);
  const flexSet = new Set(lowDem.map((x) => x.s));

  return cohortData.subjects.map((subj) => {
    const d = cohortData.demand[subj] || {};
    const topDem = d[topKey] !== undefined ? d[topKey] : (d.top_3 || 0);
    let minC = 1;
    let maxC = 1;
    if (flexSet.has(subj)) {
      minC = 0;
      maxC = 1;
    } else {
      const est = Math.max(1, Math.min(nBlocks, Math.round(topDem / defaultCap)));
      minC = est;
      maxC = est;
    }
    return {
      subject: subj,
      min_classes: minC,
      max_classes: maxC,
      max_class_size: defaultCap,
      block_rule: "spread",
      allowed_blocks: Array.from({ length: nBlocks }, (_, i) => i),
    };
  });
}

function applyOrder(orderData) {
  state.order = orderData;
  renderOrderMeta();
}

function renderOrderMeta() {
  const el = $("orderMeta");
  const clearBtn = $("btnClearOrder");
  if (!state.order || !state.order.active) {
    el.innerHTML = `<span class="tag">Blank mock mode (pure preference optimization)</span>`;
    clearBtn.disabled = true;
    return;
  }

  clearBtn.disabled = false;
  const fmtNames = {
    matrix_rank: "Matrix (Ranks)",
    matrix_mark: "Matrix (Marks)",
    ordered_lists: "Ordered Lists",
    blank: "Blank",
  };
  const fmtLabel = fmtNames[state.order.detected_format] || state.order.detected_format;
  const totalStu = state.cohort ? state.cohort.total_students : 0;
  const matchedPerSubj = state.order.matched_per_subject || {};
  const subjTags = Object.entries(matchedPerSubj)
    .map(([s, cnt]) => `<span class="tag">${escapeHtml(s)}: ${cnt}</span>`)
    .join("");

  let html = `
    <span class="tag tag--accent">${escapeHtml(state.order.filename || "Pasted order")}</span>
    <span class="tag">${escapeHtml(fmtLabel)}</span>
    <span class="tag">${state.order.total_matched_students}/${totalStu} students matched</span>
  `;
  if (state.order.has_overall_fallback) {
    html += `<span class="tag">Overall fallback active</span>`;
  }
  if (state.order.unmatched_id_count > 0) {
    const preview = (state.order.unmatched_ids || []).slice(0, 5).join(", ");
    html += `<span class="tag tag--error">${state.order.unmatched_id_count} unmatched IDs (${escapeHtml(preview)})</span>`;
  }
  html += subjTags;
  el.innerHTML = html;
}

async function handleChoicesUpload(file) {
  clearAlert();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/parse", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: b64 }),
    });
    applyCohort(data);
  } catch (err) {
    showAlert("Could not parse student choices file", err.message);
  }
}

async function parseOrderFromSource(source) {
  if (!state.cohort) {
    showAlert("Load student choices first", "Upload a student choices file or load the sample cohort before applying an allocation order.");
    return;
  }
  clearAlert();
  try {
    const payload = {
      filename: source.filename,
      students: state.cohort.students,
      subjects: state.cohort.subjects,
      format_hint: $("orderFormatSelect").value,
      value_type: $("orderValueTypeSelect").value,
    };
    if (source.base64) payload.content_base64 = source.base64;
    if (source.text !== undefined) payload.text = source.text;

    const data = await apiJson("/api/parse-order", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.orderRawFile = source;
    applyOrder(data);
  } catch (err) {
    showAlert("Could not parse allocation order", err.message);
  }
}

async function handleOrderUpload(file) {
  try {
    const b64 = await readFileAsBase64(file);
    await parseOrderFromSource({ filename: file.name, base64: b64 });
  } catch (err) {
    showAlert("Could not read allocation order file", err.message);
  }
}

async function handleLoadSample() {
  clearAlert();
  try {
    const data = await apiJson("/api/sample");
    applyCohort(data.cohort);
    if (data.order && data.order.active) {
      $("orderFormatSelect").value = "matrix";
      $("orderValueTypeSelect").value = "mark";
      applyOrder(data.order);
    }
  } catch (err) {
    showAlert("Could not load sample cohort", err.message);
  }
}

// ---------------------------------------------------------------------------
// Configuration table & block controls
// ---------------------------------------------------------------------------

function renderBlockNameInputs() {
  const row = $("blockNamesRow");
  row.innerHTML = state.blockNames
    .map(
      (bn, idx) =>
        `<input type="text" class="input block-name-input" data-block-idx="${idx}" value="${escapeHtml(bn)}" aria-label="Block ${idx + 1} name" maxlength="8">`
    )
    .join("");
  row.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("input", () => {
      const i = Number(inp.dataset.blockIdx);
      state.blockNames[i] = inp.value.trim() || `X${i + 1}`;
      renderSubjectsConfigTable();
    });
  });
}

function handleBlockCountChange() {
  const n = Number($("blockCountSelect").value);
  const nextNames = [];
  for (let i = 0; i < n; i++) {
    nextNames.push(state.blockNames[i] || `X${i + 1}`);
  }
  state.blockNames = nextNames;
  if (state.cohort) {
    state.subjectsConfig = state.subjectsConfig.map((sc) => ({
      ...sc,
      allowed_blocks: Array.from({ length: n }, (_, i) => i),
    }));
  }
  renderBlockNameInputs();
  renderSubjectsConfigTable();
  updateScoringTargetLabels();
  updateCapacitySummary();
}

function renderSubjectsConfigTable() {
  if (!state.cohort) return;
  const k = state.blockNames.length;
  $("thTopK").textContent = `Top-${k}`;
  const topKey = `top_${k}`;
  const tbody = $("subjectsConfigBody");

  tbody.innerHTML = state.subjectsConfig
    .map((sc, idx) => {
      const d = state.cohort.demand[sc.subject] || {};
      const topVal = d[topKey] !== undefined ? d[topKey] : 0;
      const blkChecks = state.blockNames
        .map((bn, bIdx) => {
          const checked = sc.allowed_blocks.includes(bIdx) ? "checked" : "";
          return `<label class="blk-check"><input type="checkbox" data-subj-idx="${idx}" data-blk-idx="${bIdx}" ${checked}>${escapeHtml(bn)}</label>`;
        })
        .join("");

      return `
        <tr>
          <td class="subj-name">${escapeHtml(sc.subject)}</td>
          <td class="num">${d["1st"] ?? 0}</td>
          <td class="num">${d["2nd"] ?? 0}</td>
          <td class="num">${d["3rd"] ?? 0}</td>
          <td class="num"><strong>${topVal}</strong></td>
          <td class="num">${d["4th"] ?? 0}</td>
          <td class="num">${d["5th"] ?? 0}</td>
          <td>
            <input type="number" class="input input--num" min="0" max="15" value="${sc.min_classes}"
              aria-label="${escapeHtml(sc.subject)} minimum classes" data-field="min_classes" data-subj-idx="${idx}">
          </td>
          <td>
            <input type="number" class="input input--num" min="0" max="15" value="${sc.max_classes}"
              aria-label="${escapeHtml(sc.subject)} maximum classes" data-field="max_classes" data-subj-idx="${idx}">
          </td>
          <td>
            <input type="number" class="input input--num" min="1" max="200" value="${sc.max_class_size}"
              aria-label="${escapeHtml(sc.subject)} max class size" data-field="max_class_size" data-subj-idx="${idx}">
          </td>
          <td>
            <select class="select" aria-label="${escapeHtml(sc.subject)} block rule" data-field="block_rule" data-subj-idx="${idx}">
              <option value="spread" ${sc.block_rule === "spread" ? "selected" : ""}>Spread across blocks</option>
              <option value="any" ${sc.block_rule === "any" ? "selected" : ""}>Any allowed block</option>
            </select>
          </td>
          <td><div class="allowed-blocks">${blkChecks}</div></td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("input[data-field], select[data-field]").forEach((el) => {
    el.addEventListener("change", () => {
      const idx = Number(el.dataset.subjIdx);
      const field = el.dataset.field;
      const sc = state.subjectsConfig[idx];
      if (field === "block_rule") {
        sc.block_rule = el.value;
      } else {
        const val = Math.max(field === "max_class_size" ? 1 : 0, parseInt(el.value, 10) || 0);
        sc[field] = val;
        if (field === "min_classes" && sc.max_classes < val) {
          sc.max_classes = val;
          const maxInp = tbody.querySelector(`input[data-field="max_classes"][data-subj-idx="${idx}"]`);
          if (maxInp) maxInp.value = String(val);
        }
        if (field === "max_classes" && sc.min_classes > val) {
          sc.min_classes = val;
          const minInp = tbody.querySelector(`input[data-field="min_classes"][data-subj-idx="${idx}"]`);
          if (minInp) minInp.value = String(val);
        }
      }
      updateCapacitySummary();
    });
  });

  tbody.querySelectorAll('input[type="checkbox"][data-blk-idx]').forEach((cb) => {
    cb.addEventListener("change", () => {
      const idx = Number(cb.dataset.subjIdx);
      const bIdx = Number(cb.dataset.blkIdx);
      const sc = state.subjectsConfig[idx];
      const set = new Set(sc.allowed_blocks);
      if (cb.checked) set.add(bIdx);
      else set.delete(bIdx);
      sc.allowed_blocks = Array.from(set).sort((a, b) => a - b);
      updateCapacitySummary();
    });
  });
}

function updateCapacitySummary() {
  if (!state.cohort) return;
  const k = state.blockNames.length;
  const students = state.cohort.students || [];
  let needed = 0;
  let reducedCnt = 0;
  for (const st of students) {
    const ki = studentRequiredElectives(st, k);
    needed += ki;
    if (ki < k) reducedCnt += 1;
  }
  const fullCnt = students.length - reducedCnt;
  const minSeats = state.subjectsConfig.reduce((acc, sc) => acc + sc.min_classes * sc.max_class_size, 0);
  const maxSeats = state.subjectsConfig.reduce((acc, sc) => acc + sc.max_classes * sc.max_class_size, 0);
  const combos = state.subjectsConfig.reduce((acc, sc) => acc * (sc.max_classes - sc.min_classes + 1), 1);
  const seatRange = minSeats === maxSeats ? `${minSeats}` : `${minSeats} to ${maxSeats}`;
  const detail =
    reducedCnt > 0
      ? `${fullCnt} x ${k} + ${reducedCnt} reduced-load`
      : `${state.cohort.total_students} x ${k}`;
  let msg = `Required in-school seats: ${needed} (${detail}). Offered seats: ${seatRange}. Class-count combinations: ${combos}.`;
  if (maxSeats < needed) {
    msg += " Warning: offered seats are below required seats.";
  }
  $("capacityCheckMeta").textContent = msg;
}

function updateScoringTargetLabels() {
  const k = state.blockNames.length;
  const sel = $("scoringTargetSelect");
  if (!sel) return;
  const flatOpt = sel.querySelector('option[value="flat_top3_linear"]');
  if (flatOpt) {
    flatOpt.textContent = `Flat Top-${k} + Linear Tail`;
  }
  updateModeDescription();
}

function updateModeDescription() {
  const k = state.blockNames.length;
  const shiftNote = " Any subject set to 0 classes is automatically excluded and remaining student ranks shift up to 1..M.";
  if (state.allocationMode === "strict_merit") {
    $("modeDescription").textContent =
      "Mode 2 enforces strict per-subject merit priority (zero justified envy) via block-feasible Deferred Acceptance, choosing the block layout with highest cohort satisfaction." +
      shiftNote;
    return;
  }
  if (state.scoringTarget === "linear") {
    $("modeDescription").textContent =
      `Linear across all ranks: points per seat = M + 1 - r (minimizes total rank sum with >Top-${k} tail tie-break and optional allocation-order tie-break).` +
      shiftNote;
  } else if (state.scoringTarget === "flat_top3_linear") {
    $("modeDescription").textContent =
      `Flat Top-${k} + Linear Tail: equal points across Top-${k}, then -1 per step (minimizes >Top-${k} tail penalty with linear rank-sum tie-break and optional allocation-order tie-break).` +
      shiftNote;
  } else {
    $("modeDescription").textContent =
      `Mode 1 compares both Linear across all ranks (minimize rank sum) and Flat Top-${k} + Linear Tail (minimize >Top-${k} penalty with rank-sum tie-break) side-by-side.` +
      shiftNote;
  }
}

function setAllocationMode(mode) {
  state.allocationMode = mode;
  $("btnModeCohort").setAttribute("aria-pressed", String(mode === "cohort_satisfaction"));
  $("btnModeMerit").setAttribute("aria-pressed", String(mode === "strict_merit"));
  updateModeDescription();
}

function setSetupCollapsed(collapsed) {
  state.setupCollapsed = collapsed;
  $("setupContent").hidden = collapsed;
  $("btnToggleSetup").setAttribute("aria-expanded", String(!collapsed));
  $("btnToggleSetup").textContent = collapsed ? "Edit configuration" : "Collapse setup";
}

// ---------------------------------------------------------------------------
// Optimization runner
// ---------------------------------------------------------------------------

async function handleRunOptimize() {
  if (!state.cohort || state.solving) return;
  clearAlert();
  state.solving = true;

  const btn = $("btnRunOptimize");
  btn.disabled = true;
  btn.innerHTML = `<span class="btn__spinner" aria-hidden="true"></span>Optimizing...`;

  const exhaustive = Boolean($("exhaustiveProofCheck") && $("exhaustiveProofCheck").checked);

  $("emptyState").hidden = true;
  $("resultsSection").hidden = true;
  $("loadingState").hidden = false;
  $("loadingMessage").textContent =
    state.allocationMode === "cohort_satisfaction"
      ? exhaustive
        ? "Running exhaustive global optimality proof across all candidate block layouts..."
        : "Screening candidate block layouts and running exact MILP Branch-and-Bound optimization..."
      : "Evaluating candidate block layouts under strict per-subject merit priority (Deferred Acceptance)...";

  try {
    const payload = {
      students: state.cohort.students,
      subjects: state.cohort.subjects,
      config: {
        block_names: state.blockNames,
        allocation_mode: state.allocationMode,
        scoring_target: state.scoringTarget,
        subjects_config: state.subjectsConfig,
        exhaustive,
      },
      order: state.order && state.order.active ? state.order : null,
    };

    const result = await apiJson("/api/solve", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    state.results = result;
    const validSlugs = result.scenarios.map((s) => s.slug);
    if (!state.activeScenarioSlug || !validSlugs.includes(state.activeScenarioSlug)) {
      state.activeScenarioSlug = result.scenarios[0].slug;
    }

    if (result.infeasible_notes && result.infeasible_notes.length > 0) {
      showAlert("Some class-count combinations were infeasible", result.infeasible_notes.join(" "));
    }

    $("btnToggleSetup").hidden = false;
    setSetupCollapsed(true);
    renderResults();
    syncUrlState();
  } catch (err) {
    $("emptyState").hidden = Boolean(state.results);
    showAlert("Optimization could not complete", err.message);
  } finally {
    state.solving = false;
    btn.disabled = false;
    btn.textContent = "Run optimization";
    $("loadingState").hidden = true;
  }
}

// ---------------------------------------------------------------------------
// Results rendering (Scenario Switcher, Summary, Students, Rosters)
// ---------------------------------------------------------------------------

function getActiveScenario() {
  if (!state.results || !state.results.scenarios.length) return null;
  return (
    state.results.scenarios.find((s) => s.slug === state.activeScenarioSlug) ||
    state.results.scenarios[0]
  );
}

function renderResults() {
  const sc = getActiveScenario();
  if (!sc) return;

  $("emptyState").hidden = true;
  $("resultsSection").hidden = false;

  renderScenarioStrip();
  renderActiveScenarioViews(sc);
  setActiveTab(state.activeTab, false);
}

function renderScenarioStrip() {
  const strip = $("scenarioStrip");
  const scenarios = state.results.scenarios;
  const k = state.results.n_blocks;

  strip.innerHTML = scenarios
    .map((sc) => {
      const active = sc.slug === state.activeScenarioSlug;
      const pen = sc.penalty_gt_k ?? sc.penalty_gt3 ?? 0;
      const excl = (sc.excluded_subjects || []).length
        ? ` · ${sc.excluded_subjects.join(",")} excl (1..${sc.m_offered})`
        : "";
      return `
        <button type="button" class="scenario-btn" data-slug="${escapeHtml(sc.slug)}" aria-pressed="${active}">
          <span class="scenario-btn__title">${escapeHtml(sc.label)}</span>
          <span class="scenario-btn__metrics">
            <span>Top-${k}: ${sc.topk_seats}/${sc.total_seats} (${sc.topk_seats_pct}%)</span>
            <span>Sum: ${sc.total_rank_sum}</span>
          </span>
          <span class="scenario-btn__sub">
            Pen &gt;${k}: ${pen} · ${k + 1}th ${sc.rank_k1_seats} · ${k + 2}th+ ${sc.rank_k2_seats + sc.rank_k3_plus_seats} · Envy ${sc.justified_envy_count}${escapeHtml(excl)}
          </span>
        </button>
      `;
    })
    .join("");

  strip.querySelectorAll("button[data-slug]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeScenarioSlug = btn.dataset.slug;
      renderScenarioStrip();
      renderActiveScenarioViews(getActiveScenario());
      syncUrlState();
    });
  });
}

function renderComparisonTable(activeSc) {
  const panel = $("comparisonPanel");
  const scenarios = (state.results && state.results.scenarios) || [];
  if (scenarios.length <= 1) {
    panel.hidden = true;
    return;
  }
  const k = activeSc.n_blocks;
  $("thCompTopK").textContent = `Top-${k} seats`;
  $("thCompTail").textContent = `${k + 1}th / ${k + 2}th+`;
  $("thCompPen").textContent = `Penalty (>${k})`;

  $("comparisonBody").innerHTML = scenarios
    .map((sc) => {
      const rc = sc.rank_counts || {};
      const topBreakdown = `${rc["1"] || 0} / ${rc["2"] || 0} / ${rc["3"] || 0}`;
      const tailBreakdown = `${sc.rank_k1_seats} / ${sc.rank_k2_seats + sc.rank_k3_plus_seats}`;
      const pen = sc.penalty_gt_k ?? sc.penalty_gt3 ?? 0;
      const pts =
        sc.scoring_points !== undefined && sc.scoring_points_max !== undefined
          ? `${sc.scoring_points}/${sc.scoring_points_max}`
          : "";
      const rowCls = sc.slug === activeSc.slug ? ' class="is-active-row"' : "";
      const exclNote = (sc.excluded_subjects || []).length
        ? ` <span class="merit-note">(${escapeHtml(sc.excluded_subjects.join(","))} excl)</span>`
        : "";
      return `
        <tr${rowCls} data-comp-slug="${escapeHtml(sc.slug)}">
          <td class="subj-name">${escapeHtml(sc.label)}${exclNote}</td>
          <td>${escapeHtml(sc.scoring_target_label || sc.scoring_target || "")}</td>
          <td class="num">${sc.n_classes}</td>
          <td class="num">${sc.topk_seats}/${sc.total_seats}</td>
          <td class="num">${topBreakdown}</td>
          <td class="num">${tailBreakdown}</td>
          <td class="num">${pen}</td>
          <td class="num">${sc.total_rank_sum}</td>
          <td class="num">${escapeHtml(pts)}</td>
          <td class="num">${sc.justified_envy_count}</td>
        </tr>
      `;
    })
    .join("");

  panel.hidden = false;
}

function renderActiveScenarioViews(sc) {
  if (!sc) return;
  const k = sc.n_blocks;
  const rc = sc.rank_counts || {};
  const pen = sc.penalty_gt_k ?? sc.penalty_gt3 ?? 0;
  $("optimalityNote").textContent = `${sc.optimality_note} (solved in ${sc.solve_seconds}s across ${sc.layouts_evaluated} candidate layouts).`;

  // 1. KPI stat row
  const topBreakdown = Array.from({ length: Math.min(k, 3) }, (_, idx) => `${rankOrdinal(idx + 1)} ${rc[String(idx + 1)] || 0}`).join(" · ");
  const ptsVal =
    sc.scoring_points !== undefined && sc.scoring_points_max !== undefined
      ? `${sc.scoring_points}/${sc.scoring_points_max}`
      : `${sc.first_choice_seats}`;
  const ptsDetail = sc.scoring_target_label || `${sc.topk_seats_pct}% granted`;

  $("kpiRow").innerHTML = `
    <div class="kpi-item">
      <span class="kpi-item__label">Full top-${k} students</span>
      <span class="kpi-item__value">${sc.full_topk_students}/${sc.n_students}</span>
      <span class="kpi-item__detail">${sc.full_topk_pct}% of cohort</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Top-${k} seats</span>
      <span class="kpi-item__value">${sc.topk_seats}/${sc.total_seats}</span>
      <span class="kpi-item__detail">${topBreakdown}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Total rank sum</span>
      <span class="kpi-item__value">${sc.total_rank_sum}</span>
      <span class="kpi-item__detail">Mean rank ${sc.mean_rank}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Tail penalty (&gt;${k})</span>
      <span class="kpi-item__value">${pen}</span>
      <span class="kpi-item__detail">${k + 1}th ${sc.rank_k1_seats} · ${k + 2}th ${sc.rank_k2_seats} · ${k + 3}th+ ${sc.rank_k3_plus_seats}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Scoring points</span>
      <span class="kpi-item__value">${escapeHtml(ptsVal)}</span>
      <span class="kpi-item__detail">${escapeHtml(ptsDetail)}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Justified envy</span>
      <span class="kpi-item__value">${sc.justified_envy_count}</span>
      <span class="kpi-item__detail">${sc.merit_active ? "Audited per subject" : "No order file"}</span>
    </div>
  `;

  // 1b. Side-by-side target/scenario comparison table
  renderComparisonTable(sc);

  // 2. Signature Block Timetable Columns
  const blkExtCounts = sc.block_external_counts || {};
  $("blocksGrid").innerHTML = sc.block_names
    .map((bn, bIdx) => {
      const classes = sc.blocks[bn] || [];
      const totalEnrolled = classes.reduce((a, c) => a + c.enrolled, 0);
      const totalCap = classes.reduce((a, c) => a + c.cap, 0);
      const extCount = Number(blkExtCounts[bn] || 0);
      const headSummary = sc.has_external_electives
        ? `${totalEnrolled} in-school · ${extCount} external`
        : `${classes.length} classes, ${totalEnrolled}/${totalCap} seats`;

      const rowsHtml = classes
        .map((c) => {
          const ratio = Math.min(1, c.cap ? c.enrolled / c.cap : 0);
          const cutoffTxt =
            sc.merit_active && c.cutoff_rank !== null
              ? `<span class="block-row__cutoff">Cut-off ${escapeHtml(formatOrderValue(c.cutoff_rank, c.cutoff_raw, sc.merit_value_type))}</span>`
              : "";
          return `
            <div class="block-row">
              <div class="block-row__top">
                <span class="block-row__subj">${escapeHtml(c.section_label)}</span>
                <span class="block-row__size">${c.enrolled}/${c.cap} (${c.utilization_pct}%)</span>
              </div>
              <div class="cap-bar" aria-hidden="true">
                <div class="cap-bar__fill" style="transform: scaleX(${ratio.toFixed(4)})"></div>
              </div>
              ${cutoffTxt}
            </div>
          `;
        })
        .join("");

      const extRowHtml =
        sc.has_external_electives && extCount > 0
          ? `
            <div class="block-row block-row--external">
              <div class="block-row__top">
                <span class="block-row__subj">External / Free</span>
                <span class="block-row__size">${extCount} student${extCount === 1 ? "" : "s"}</span>
              </div>
            </div>
          `
          : "";

      return `
        <div class="block-col block-col--b${bIdx % 5}">
          <div class="block-col__head">
            <span class="block-col__name">${escapeHtml(bn)}</span>
            <span class="block-col__count">${escapeHtml(headSummary)}</span>
          </div>
          <div class="block-rows">${rowsHtml}${extRowHtml}</div>
        </div>
      `;
    })
    .join("");

  // 3. Per-subject cut-offs table
  $("thCutoffDemand").textContent = `Top-${k} demand`;
  $("cutoffsBody").innerHTML = (sc.subject_cutoffs || [])
    .map((item) => {
      const statusTag = item.oversubscribed
        ? `<span class="tag tag--accent">Oversubscribed / Full</span>`
        : `<span class="tag">Open</span>`;
      const cutoffStr = sc.merit_active
        ? formatOrderValue(item.cutoff_rank, item.cutoff_raw, item.value_type) || "N/A"
        : "Mock mode";
      return `
        <tr>
          <td class="subj-name">${escapeHtml(item.subject)}</td>
          <td class="num">${item.enrolled}</td>
          <td class="num">${item.total_cap}</td>
          <td class="num">${item.topk_demand}</td>
          <td>${statusTag}</td>
          <td class="num">${escapeHtml(cutoffStr)}</td>
        </tr>
      `;
    })
    .join("");

  // 4. Justified-envy audit table (shown transparently when count > 0)
  const envyPanel = $("envyAuditPanel");
  if (sc.justified_envy_count > 0 && sc.justified_envy_details && sc.justified_envy_details.length > 0) {
    envyPanel.hidden = false;
    $("envyAuditBody").innerHTML = sc.justified_envy_details
      .map(
        (e) => `
          <tr>
            <td>${escapeHtml(e.class)}</td>
            <td class="num">${e.num}</td>
            <td class="num">${escapeHtml(e.student_id)}</td>
            <td>${escapeHtml(e.student_name)}</td>
            <td class="subj-name">${escapeHtml(e.desired_subject)}</td>
            <td>${escapeHtml(e.block)}</td>
            <td class="num">#${e.student_merit}</td>
            <td class="num">${e.admitted_cutoff_merit ? "#" + e.admitted_cutoff_merit : "Open seat"}</td>
          </tr>
        `
      )
      .join("");
  } else {
    envyPanel.hidden = true;
  }

  // Populate Student Allocations filters & table
  populateStudentFilters(sc);
  renderStudentsTable(sc);

  // Populate Class Rosters filters & table
  populateRosterFilters(sc);
  renderRostersTable(sc);
}

function populateStudentFilters(sc) {
  const clsSel = $("filterClassSelect");
  const prevCls = clsSel.value;
  const classes = Array.from(new Set(sc.students.map((s) => s.class)));
  clsSel.innerHTML = `<option value="all">All classes</option>` + classes.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  if (classes.includes(prevCls)) clsSel.value = prevCls;

  const k = sc.n_blocks;
  const rankSel = $("filterRankSelect");
  const prevRank = rankSel.value;
  const extOpt = sc.has_external_electives
    ? `<option value="ext">External elective students</option>`
    : "";
  rankSel.innerHTML = `
    <option value="all">All students</option>
    <option value="miss">Any missed top choice</option>
    <option value="tail">Any ${rankOrdinal(k + 2)}+ tail choice</option>
    ${extOpt}
  `;
  const validOpts = sc.has_external_electives ? ["all", "miss", "tail", "ext"] : ["all", "miss", "tail"];
  if (validOpts.includes(prevRank)) rankSel.value = prevRank;
}

function renderStudentsTable(sc) {
  if (!sc) return;
  const k = sc.n_blocks;
  const clsFilter = $("filterClassSelect").value;
  const rankFilter = $("filterRankSelect").value;
  const query = ($("searchStudentInput").value || "").trim().toLowerCase();

  const filtered = sc.students.filter((st) => {
    const stK = st.required_electives || k;
    if (clsFilter !== "all" && st.class !== clsFilter) return false;
    if (rankFilter === "miss" && st.max_rank < k + 1) return false;
    if (rankFilter === "tail" && st.max_rank < k + 2) return false;
    if (rankFilter === "ext" && !st.external_elective && stK >= k) return false;
    if (query) {
      const hay = `${st.id_str} ${st.name} ${st.chi_name} ${st.class} ${st.external_elective || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const shiftEl = $("studentsShiftNote");
  if (shiftEl) {
    if (sc.ranks_shifted && (sc.excluded_subjects || []).length) {
      shiftEl.textContent = `Unoffered subject(s) excluded (${sc.excluded_subjects.join(", ")}): preference ranks shown below are automatically shifted up to 1..${sc.m_offered}.`;
      shiftEl.hidden = false;
    } else {
      shiftEl.hidden = true;
    }
  }

  $("studentsFilterCount").textContent = `Showing ${filtered.length} of ${sc.n_students} students`;

  $("studentsTableHead").innerHTML = `
    <tr>
      <th scope="col">Class</th>
      <th scope="col" class="num">#</th>
      <th scope="col">ID</th>
      <th scope="col">Name</th>
      <th scope="col">姓名</th>
      ${sc.block_names.map((bn) => `<th scope="col">${escapeHtml(bn)}</th>`).join("")}
      <th scope="col">External elective</th>
      <th scope="col" class="num">Top-${k}</th>
      <th scope="col" class="num">Rank sum</th>
    </tr>
  `;

  $("studentsTableBody").innerHTML = filtered
    .map((st) => {
      const stK = st.required_electives || k;
      const blkCells = st.assignments
        .map((a) => {
          if (a.is_external) {
            return `
              <td>
                <span class="subj-cell">
                  <span>${escapeHtml(a.subject)}</span>
                  <span class="rank-pill rank-pill--ext">${escapeHtml(a.rank_ordinal)}</span>
                </span>
              </td>
            `;
          }
          const pillCls = a.rank <= k ? "rank-pill--top" : a.rank === k + 1 ? "rank-pill--miss" : "rank-pill--tail";
          const meritHtml =
            sc.merit_active && a.merit_rank !== null
              ? `<span class="merit-note">${escapeHtml(formatOrderValue(a.merit_rank, a.merit_raw, sc.merit_value_type))}</span>`
              : "";
          return `
            <td>
              <span class="subj-cell">
                <span>${escapeHtml(a.subject)}</span>
                <span class="rank-pill ${pillCls}">${escapeHtml(a.rank_ordinal)}</span>
                ${meritHtml}
              </span>
            </td>
          `;
        })
        .join("");

      const extCell = st.external_elective
        ? `<span class="tag">${escapeHtml(st.external_elective)}</span>`
        : "";

      return `
        <tr>
          <td>${escapeHtml(st.class)}</td>
          <td class="num">${st.num}</td>
          <td class="num">${escapeHtml(st.id_str)}</td>
          <td>${escapeHtml(st.name)}</td>
          <td>${escapeHtml(st.chi_name)}</td>
          ${blkCells}
          <td>${extCell}</td>
          <td class="num">${st.topk_hits}/${stK}</td>
          <td class="num">${st.rank_sum}</td>
        </tr>
      `;
    })
    .join("");
}

function populateRosterFilters(sc) {
  const blkSel = $("rosterBlockSelect");
  const prevBlk = blkSel.value;
  blkSel.innerHTML =
    `<option value="all">All blocks</option>` +
    sc.block_names.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("");
  if (sc.block_names.includes(prevBlk)) blkSel.value = prevBlk;

  const subjSel = $("rosterSubjectSelect");
  const prevSubj = subjSel.value;
  const subjs = Array.from(new Set(sc.rosters.map((r) => r.subject)));
  subjSel.innerHTML =
    `<option value="all">All subjects</option>` +
    subjs.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`).join("");
  if (subjs.includes(prevSubj)) subjSel.value = prevSubj;
}

function renderRostersTable(sc) {
  if (!sc) return;
  const blkFilter = $("rosterBlockSelect").value;
  const subjFilter = $("rosterSubjectSelect").value;
  const k = sc.n_blocks;

  const filtered = sc.rosters.filter((r) => {
    if (blkFilter !== "all" && r.block !== blkFilter) return false;
    if (subjFilter !== "all" && r.subject !== subjFilter) return false;
    return true;
  });

  $("rostersFilterCount").textContent = `Showing ${filtered.length} class enrollments`;

  $("rostersTableBody").innerHTML = filtered
    .map((r) => {
      const pillCls =
        r.preference_rank <= k
          ? "rank-pill--top"
          : r.preference_rank === k + 1
            ? "rank-pill--miss"
            : "rank-pill--tail";
      const orderTxt = sc.merit_active
        ? formatOrderValue(r.merit_rank, r.merit_raw, sc.merit_value_type) || ""
        : "";
      return `
        <tr>
          <td>${escapeHtml(r.block)}</td>
          <td class="subj-name">${escapeHtml(r.subject)} <span class="merit-note">(${r.class_size}/${r.cap})</span></td>
          <td>${escapeHtml(r.class)}</td>
          <td class="num">${r.num}</td>
          <td class="num">${escapeHtml(r.id_str)}</td>
          <td>${escapeHtml(r.name)}</td>
          <td>${escapeHtml(r.chi_name)}</td>
          <td><span class="rank-pill ${pillCls}">${escapeHtml(r.preference_rank_ordinal)}</span></td>
          <td class="num">${escapeHtml(orderTxt)}</td>
        </tr>
      `;
    })
    .join("");
}

function setActiveTab(tabName, shouldSync = true) {
  state.activeTab = tabName;
  const map = {
    summary: { btn: "tabSummary", panel: "panelSummary" },
    students: { btn: "tabStudents", panel: "panelStudents" },
    rosters: { btn: "tabRosters", panel: "panelRosters" },
  };
  Object.entries(map).forEach(([key, ids]) => {
    const active = key === tabName;
    $(ids.btn).setAttribute("aria-selected", String(active));
    $(ids.panel).hidden = !active;
  });
  if (shouldSync) syncUrlState();
}

// ---------------------------------------------------------------------------
// Downloads
// ---------------------------------------------------------------------------

function triggerExportDownload(endpoint, extraParams = {}) {
  const sc = getActiveScenario();
  if (!state.results || !sc) return;
  const qs = new URLSearchParams({
    run_id: state.results.run_id,
    scenario: sc.slug,
    ...extraParams,
  });
  window.location.href = `${endpoint}?${qs.toString()}`;
}

// ---------------------------------------------------------------------------
// Drag-and-drop & event wiring
// ---------------------------------------------------------------------------

function wireDropzone(zoneEl, inputEl, onFile) {
  inputEl.addEventListener("change", () => {
    if (inputEl.files && inputEl.files[0]) {
      onFile(inputEl.files[0]);
      inputEl.value = "";
    }
  });
  ["dragenter", "dragover"].forEach((ev) => {
    zoneEl.addEventListener(ev, (e) => {
      e.preventDefault();
      zoneEl.classList.add("is-dragover");
    });
  });
  ["dragleave", "drop"].forEach((ev) => {
    zoneEl.addEventListener(ev, (e) => {
      e.preventDefault();
      zoneEl.classList.remove("is-dragover");
    });
  });
  zoneEl.addEventListener("drop", (e) => {
    const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
    if (file) onFile(file);
  });
}

function init() {
  readInitialUrlState();

  $("btnDismissAlert").addEventListener("click", clearAlert);
  $("btnLoadSampleTop").addEventListener("click", handleLoadSample);
  $("btnLoadSampleEmpty").addEventListener("click", handleLoadSample);
  $("btnToggleSetup").addEventListener("click", () => setSetupCollapsed(!state.setupCollapsed));

  wireDropzone($("choicesDropzone"), $("choicesFileInput"), handleChoicesUpload);
  wireDropzone($("orderDropzone"), $("orderFileInput"), handleOrderUpload);

  $("orderFormatSelect").addEventListener("change", () => {
    if (state.orderRawFile) parseOrderFromSource(state.orderRawFile);
  });
  $("orderValueTypeSelect").addEventListener("change", () => {
    if (state.orderRawFile) parseOrderFromSource(state.orderRawFile);
  });
  $("btnApplyPasteOrder").addEventListener("click", () => {
    const text = $("orderPasteInput").value.trim();
    if (!text) {
      $("orderPasteHelper").textContent = "Paste at least a header row and one data row.";
      return;
    }
    $("orderPasteHelper").textContent = "";
    parseOrderFromSource({ filename: "pasted_order.csv", text });
  });
  $("btnClearOrder").addEventListener("click", () => {
    state.order = null;
    state.orderRawFile = null;
    $("orderPasteInput").value = "";
    renderOrderMeta();
  });

  $("blockCountSelect").addEventListener("change", handleBlockCountChange);
  $("btnApplyDefaultCap").addEventListener("click", () => {
    const cap = Math.max(1, parseInt($("defaultCapInput").value, 10) || 32);
    state.subjectsConfig.forEach((sc) => {
      sc.max_class_size = cap;
    });
    renderSubjectsConfigTable();
    updateCapacitySummary();
  });
  $("btnResetSuggested").addEventListener("click", () => {
    if (!state.cohort) return;
    const cap = Math.max(1, parseInt($("defaultCapInput").value, 10) || 32);
    state.subjectsConfig = buildSuggestedSubjectsConfig(state.cohort, state.blockNames.length, cap);
    renderSubjectsConfigTable();
    updateCapacitySummary();
  });

  $("btnModeCohort").addEventListener("click", () => setAllocationMode("cohort_satisfaction"));
  $("btnModeMerit").addEventListener("click", () => setAllocationMode("strict_merit"));
  $("scoringTargetSelect").addEventListener("change", (e) => {
    state.scoringTarget = e.target.value;
    updateModeDescription();
  });
  $("btnRunOptimize").addEventListener("click", handleRunOptimize);

  document.querySelectorAll(".tab-btn[data-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setActiveTab(btn.dataset.tab, true));
  });

  $("filterClassSelect").addEventListener("change", () => renderStudentsTable(getActiveScenario()));
  $("filterRankSelect").addEventListener("change", () => renderStudentsTable(getActiveScenario()));
  $("searchStudentInput").addEventListener("input", () => renderStudentsTable(getActiveScenario()));
  $("rosterBlockSelect").addEventListener("change", () => renderRostersTable(getActiveScenario()));
  $("rosterSubjectSelect").addEventListener("change", () => renderRostersTable(getActiveScenario()));

  $("btnDownloadXlsx").addEventListener("click", () => triggerExportDownload("/api/export/xlsx"));
  $("btnDownloadZip").addEventListener("click", () => triggerExportDownload("/api/export/zip"));
  $("btnDownloadStudentsCsv").addEventListener("click", () => triggerExportDownload("/api/export/csv", { kind: "students" }));
  $("btnDownloadRostersCsv").addEventListener("click", () => triggerExportDownload("/api/export/csv", { kind: "rosters" }));
  $("btnDownloadComparisonCsv").addEventListener("click", () => triggerExportDownload("/api/export/csv", { kind: "comparison" }));
}

init();
