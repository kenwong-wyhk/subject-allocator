/**
 * Subject Allocator frontend application (vanilla ES module, zero dependencies).
 */

const DROP_NONE = "__NONE__";
const ADD_EXTERNAL_3RD = "__EXTERNAL_3RD__";
const PORTAL_BROADCAST_CHANNEL = "subject-allocator-portal";
const CUSTOM_WEIGHT_MIN = -10000;
const CUSTOM_WEIGHT_MAX = 10000;
const DEFAULT_WEIGHT_PRESET = "steep_tail";
export const DEFAULT_OFFERED_SUBJECTS = [
  "Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT",
];
const DEFAULT_CLASS_OFFERINGS = [
  { subject: "Phy", classes: 3 },
  { subject: "Chem", classes: 3 },
  { subject: "Bio", classes: 2 },
  { subject: "Econ", classes: 2 },
  { subject: "BAFS", classes: 1 },
  { subject: "Geog", classes: 1 },
  { subject: "Hist", classes: 1 },
  { subject: "C.Hist", classes: 1 },
  { subject: "ICT", classes: 1 },
  { subject: "VA", classes: 0 },
];
const DEFAULT_ZERO_CLASS_ALIASES = new Set(["va", "visual arts", "visual art"]);

function buildDefaultOfferingsConfig(nBlocks = 3, defaultCap = 32) {
  const k = Math.max(1, Number(nBlocks) || 3);
  const cap = Math.max(1, Number(defaultCap) || 32);
  const allBlocks = Array.from({ length: k }, (_, i) => i);
  return DEFAULT_CLASS_OFFERINGS.map((item) => ({
    subject: item.subject,
    min_classes: item.classes,
    max_classes: item.classes,
    max_class_size: cap,
    block_rule: "spread",
    allowed_blocks: [...allBlocks],
  }));
}

function mergeCustomizedOfferings(suggested, existing, nBlocks) {
  const byKey = new Map();
  for (const row of existing || []) {
    const key = String(row.subject || "").trim().toLowerCase();
    if (key) byKey.set(key, row);
  }
  const allBlocks = Array.from({ length: nBlocks }, (_, i) => i);
  return (suggested || []).map((row) => {
    const prev = byKey.get(String(row.subject || "").trim().toLowerCase());
    if (!prev) return row;
    const allowed = Array.isArray(prev.allowed_blocks)
      ? prev.allowed_blocks.filter((b) => b >= 0 && b < nBlocks)
      : [...allBlocks];
    return {
      ...row,
      min_classes: Math.max(0, Number(prev.min_classes) || 0),
      max_classes: Math.max(0, Number(prev.max_classes) || 0),
      max_class_size: Math.max(1, Number(prev.max_class_size) || row.max_class_size || 32),
      block_rule: prev.block_rule === "any" ? "any" : "spread",
      allowed_blocks: allowed.length ? allowed : [...allBlocks],
    };
  });
}

export function isDefaultZeroClassSubject(subject) {
  let raw = String(subject ?? "").trim();
  if (!raw) return false;
  const br = raw.match(/\[([^\[\]]+)\]\s*$/);
  if (br) {
    const inner = br[1].trim();
    if (inner && !/^\d+$/.test(inner) && inner.toUpperCase() !== "F") {
      raw = inner;
    }
  }
  const key = raw.replace(/\s+/g, " ").toLowerCase();
  if (DEFAULT_ZERO_CLASS_ALIASES.has(key)) return true;
  const compact = key.replace(/[^a-z0-9\u4e00-\u9fff]+/g, "");
  return compact === "va" || compact === "visualarts" || compact === "visualart";
}

function createEmptyFormulaDraft() {
  return {
    formulas: {},
    tieBreaker: "AVG",
    error: "",
    errorSubject: "",
    lastSubject: null,
    selStart: null,
    selEnd: null,
    busy: false,
  };
}

const state = {
  activeStage: "stage-1", // "stage-1" | "stage-2" | "stage-3" | "stage-4" | "stage-5"
  offeringsCustomized: false,
  quickOfferingsOpen: false,
  cohort: null,           // Parsed cohort from /api/parse or /api/sample
  order: null,            // Parsed allocation order from /api/parse-order or /api/sample
  orderRawFile: null,     // { filename, base64 } or { filename, text } so changing format/type re-parses cleanly
  orderFormulaDraft: createEmptyFormulaDraft(),
  excludedMap: {},        // id_str -> { id_str, class, num, name, chi_name, reason, excluded: bool }
  f4Repeaters: [],        // Array of F4 repeater / Tier-1 priority entrant student objects
  editingF4Id: null,
  f4DraftOrder: [],       // Full relative subject order preserving off subjects across 0 <-> >0 toggles
  blockNames: ["X1", "X2", "X3"],
  allocationMode: "cohort_satisfaction", // "cohort_satisfaction" | "strict_merit"
  scoringTarget: "all",                  // "all" | "tail_penalty" | "flat_top3_linear" | "linear" | "custom_weights"
  customWeightsRaw: [],                  // Raw per-rank weight strings preserved by index across m_offered tweaks
  customWeightsPreset: DEFAULT_WEIGHT_PRESET, // "steep_tail" | "top_flat" | "linear" | "quadratic" | null
  customWeightsCustomized: false,        // Included automatically in Compare all when true
  customWeightsShiftExt3: true,          // Map External-3rd 3rd+ choices to 4th+ backup weights
  subjectsConfig: buildDefaultOfferingsConfig(3, 32),
  m1Cap: 36,
  m2Cap: 36,
  results: null,          // Response from /api/solve
  resultsStale: false,
  solvedInputs: null,
  activeScenarioSlug: null,
  activeTab: "summary",
  setupCollapsed: false,
  solving: false,
  stage2: {
    baseline: null,
    orderRawFile: null,
    orderFormulaDraft: createEmptyFormulaDraft(),
    capsOverride: {},
    m1Cap: 36,
    m2Cap: 36,
    blockSwapMode: "allow_block_swaps", // "allow_block_swaps" | "strict_lock"
    appealPriorityMode: "max_appeals",  // "max_appeals" | "merit_priority"
    appeals: [],
    editingAppeal: null,
    queueTask: null,
    importUndo: null,
    results: null,
    solvedInputs: null,
    baselineScenario: null,
    activeTab: "audit",                 // "audit" | "changes" | "enrollment" | "students"
    auditFilter: "all",                 // "all" | "granted" | "declined"
    changesFilter: "all",               // "all" | "appeal_subject_change" | "silent_block_reslot"
    setupCollapsed: false,
    solving: false,
    autoCarryPromise: null,
  },
  stage5: {
    sourcePref: "auto",     // "auto" | "final" | "round1" | "upload"
    activeTab: "groups",    // "groups" | "master"
    selectedBlock: "all",
    selectedGroup: "all",
    savedUpload: null,
    publishedSource: null,
  },
  portal: {
    target: "simulator", // "simulator" | "firebase"
    publishing: false,
    localConfig: null,   // Loaded from /api/portal/config
    firebaseAuth: null,  // { app, auth, authMod }
    teacherUser: null,   // Firebase User object when signed in
    roster: null,        // Optional roster-only upload held inside Student portal
    status: null,        // Latest fetch_submission_status payload
    loadedOnce: false,
    openOnInit: false,
    lastSyncedLocalOfferedKey: null,
    localSyncTimer: null,
    localSyncSeq: 0,
    remoteOfferedSubjects: null,
  },
};

export function buildCustomWeightPreset(presetId, mOffered, nBlocks = 3) {
  const m = Math.max(0, Math.floor(Number(mOffered) || 0));
  const k = Math.max(1, Math.min(5, Math.floor(Number(nBlocks) || 3)));
  if (m === 0) return [];
  const clamp = (v) => Math.max(CUSTOM_WEIGHT_MIN, Math.min(CUSTOM_WEIGHT_MAX, v));
  const out = [];
  if (presetId === "top_flat") {
    const flatVal = Math.max(1, m - (k - 1));
    for (let r = 1; r <= m; r++) {
      out.push(r <= k ? flatVal : Math.max(1, m + 1 - r));
    }
    return out;
  }
  if (presetId === "linear") {
    for (let r = 1; r <= m; r++) {
      out.push(m + 1 - r);
    }
    return out;
  }
  if (presetId === "quadratic") {
    const pLast = 10 - (k - 1);
    for (let r = 1; r <= m; r++) {
      if (r <= k) {
        out.push(10 - (r - 1));
      } else {
        const d = r - k;
        out.push(clamp(pLast - d * d));
      }
    }
    return out;
  }
  // Default: "steep_tail" -> [10, 9, 8, 5, 1, -5, -15, -35, -75, ...] for k=3
  const baseDrops = [3, 4, 6, 10, 20, 40];
  let cur = 10 - (k - 1);
  for (let r = 1; r <= m; r++) {
    if (r <= k) {
      out.push(10 - (r - 1));
    } else {
      const d = r - k;
      const drop = d <= baseDrops.length ? baseDrops[d - 1] : 40 * (2 ** (d - baseDrops.length));
      cur = clamp(cur - drop);
      out.push(cur);
    }
  }
  return out;
}

export function deriveOfferedSubjects(subjectsConfig, fallbackSubjects = []) {
  const dedupe = (list) => {
    const out = [];
    const seen = new Set();
    for (const raw of list || []) {
      const name = String(raw ?? "").trim();
      if (!name) continue;
      const key = name.toLowerCase();
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(name);
    }
    return out;
  };
  if (Array.isArray(subjectsConfig) && subjectsConfig.length > 0) {
    const active = subjectsConfig
      .filter((sc) => sc && Number(sc.max_classes) > 0)
      .map((sc) => sc.subject);
    return dedupe(active);
  }
  return dedupe(fallbackSubjects);
}

export function subjectListsEqual(a, b) {
  if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (String(a[i] ?? "").trim() !== String(b[i] ?? "").trim()) return false;
  }
  return true;
}

export function hasRemoteOfferedSubjectDrift({ isRemoteConnected, stage1Offered, remoteOffered }) {
  if (!isRemoteConnected || !Array.isArray(stage1Offered) || !Array.isArray(remoteOffered)) {
    return false;
  }
  return !subjectListsEqual(stage1Offered, remoteOffered);
}

export function buildFullF4Order(allSubjects, prevFullOrder = [], activeRankEntries = []) {
  const all = Array.isArray(allSubjects) ? allSubjects.map((s) => String(s ?? "").trim()).filter(Boolean) : [];
  if (all.length === 0) return [];
  const allSet = new Set(all);
  const baseOrder = [];
  const seen = new Set();
  for (const s of prevFullOrder || []) {
    if (allSet.has(s) && !seen.has(s)) {
      seen.add(s);
      baseOrder.push(s);
    }
  }
  for (const s of all) {
    if (!seen.has(s)) {
      seen.add(s);
      baseOrder.push(s);
    }
  }
  if (!Array.isArray(activeRankEntries) || activeRankEntries.length === 0) {
    return baseOrder;
  }
  const activeSet = new Set(activeRankEntries.map((e) => e.subject).filter((s) => allSet.has(s)));
  if (activeSet.size === 0) return baseOrder;
  const basePos = new Map(baseOrder.map((s, i) => [s, i]));
  const sortedActive = [...activeRankEntries]
    .filter((e) => activeSet.has(e.subject))
    .sort((a, b) => {
      const ra = Number.isFinite(a.rank) ? a.rank : Number.MAX_SAFE_INTEGER;
      const rb = Number.isFinite(b.rank) ? b.rank : Number.MAX_SAFE_INTEGER;
      if (ra !== rb) return ra - rb;
      return (basePos.get(a.subject) ?? 0) - (basePos.get(b.subject) ?? 0);
    })
    .map((e) => e.subject);

  let cursor = 0;
  return baseOrder.map((subj) => (activeSet.has(subj) ? sortedActive[cursor++] : subj));
}

export function computeVisibleF4Ranks(allSubjects, offeredSubjects, fullOrder = []) {
  const normalizedFull = buildFullF4Order(allSubjects, fullOrder, []);
  const offeredSet = new Set(offeredSubjects || []);
  const visibleOrdered = normalizedFull.filter((s) => offeredSet.has(s));
  const rankBySubject = new Map();
  visibleOrdered.forEach((subj, idx) => {
    rankBySubject.set(subj, idx + 1);
  });
  return rankBySubject;
}

export function computePreviewRowChoices(student, allSubjects, offeredSubjects, nBlocks = 3) {
  const all = Array.isArray(allSubjects) ? allSubjects : [];
  const offered = Array.isArray(offeredSubjects) ? offeredSubjects : all;
  const offeredLower = new Set(offered.map((s) => String(s ?? "").trim().toLowerCase()).filter(Boolean));
  const rawRanks = student && Array.isArray(student.ranks) ? student.ranks : [];
  const entries = [];
  for (let i = 0; i < all.length; i++) {
    const subj = String(all[i] ?? "").trim();
    if (!subj || !offeredLower.has(subj.toLowerCase())) continue;
    const raw = Number(rawRanks[i]);
    if (!Number.isFinite(raw)) continue;
    entries.push({ subject: subj, originalRank: raw, idx: i });
  }
  entries.sort((a, b) => (a.originalRank !== b.originalRank ? a.originalRank - b.originalRank : a.idx - b.idx));
  const shifted = entries.map((item, pos) => ({
    rank: pos + 1,
    subject: item.subject,
    originalRank: item.originalRank,
  }));
  const blocks = Math.max(1, Number(nBlocks) || 3);
  const reqCount = studentRequiredElectives(student, blocks);
  const primaryCount = Math.min(shifted.length, reqCount);
  const ext3 = student && Array.isArray(student.external_3rd) ? student.external_3rd.filter(Boolean) : [];
  const ext4 = student && Array.isArray(student.external_4th) ? student.external_4th.filter(Boolean) : [];
  const external = [
    ...ext3.map((s) => `3rd: ${s}`),
    ...ext4.map((s) => `4th: ${s}`),
  ];
  return {
    primary: shifted.slice(0, primaryCount),
    backups: shifted.slice(primaryCount),
    external,
    primaryCount,
    totalOffered: shifted.length,
  };
}

function isCohortRosterOnly(cohort) {
  return Boolean(
    cohort &&
      (cohort.roster_only ||
        cohort.has_choices === false ||
        !Array.isArray(cohort.subjects) ||
        cohort.subjects.length === 0)
  );
}

function countRankedStudents(cohort) {
  if (!cohort || isCohortRosterOnly(cohort)) return 0;
  return (cohort.students || []).filter(
    (st) => st && Array.isArray(st.ranks) && st.ranks.length >= 2
  ).length;
}

function getStage1OfferedSubjects() {
  if (!Array.isArray(state.subjectsConfig) || state.subjectsConfig.length === 0) {
    return null;
  }
  return deriveOfferedSubjects(state.subjectsConfig, []).filter(s => !isDefaultZeroClassSubject(s));
}

function broadcastPortalChange(reason = "update", extra = {}) {
  if (typeof BroadcastChannel === "undefined") return;
  try {
    const ch = new BroadcastChannel(PORTAL_BROADCAST_CHANNEL);
    ch.postMessage({ type: "portal-updated", reason, timestamp: Date.now(), ...extra });
    ch.close();
  } catch (_) {
    // Ignore BroadcastChannel errors in restricted contexts
  }
}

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
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.error || `Request failed with status ${resp.status}`);
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

function showAlert(title, message) {
  if ($("portalWorkspace").open) {
    const box = $("portalModalFeedback");
    box.classList.remove("alert--info");
    box.setAttribute("role", "alert");
    $("portalModalFeedbackTitle").textContent = title;
    $("portalModalFeedbackMessage").textContent = message;
    box.hidden = false;
    return;
  }
  $("globalAlertTitle").textContent = title;
  $("globalAlertMessage").textContent = message;
  $("globalAlert").hidden = false;
  $("globalAlert").scrollIntoView({ block: "nearest" });
}

function clearAlert() {
  $("globalAlert").hidden = true;
  if ($("portalModalFeedback").getAttribute("role") === "alert") $("portalModalFeedback").hidden = true;
}

const VALID_STAGES = ["stage-1", "stage-2", "stage-3", "stage-4", "stage-5"];

function normalizeStageId(raw) {
  const s = String(raw || "").trim().toLowerCase().replace(/^#/, "");
  if (VALID_STAGES.includes(s)) return s;
  if (s === "initial" || s === "choices" || s === "1") return "stage-1";
  if (s === "round1" || s === "round-1" || s === "2") return "stage-2";
  if (s === "appeals" || s === "3") return "stage-3";
  if (s === "final" || s === "4") return "stage-4";
  if (s === "rosters" || s === "5") return "stage-5";
  return "stage-1";
}

function syncUrlState() {
  const url = new URL(window.location.href);
  url.searchParams.delete("stage");
  if (state.activeTab && state.activeTab !== "summary") {
    url.searchParams.set("tab", state.activeTab);
  } else {
    url.searchParams.delete("tab");
  }
  if (state.activeScenarioSlug) {
    url.searchParams.set("scenario", state.activeScenarioSlug);
  } else {
    url.searchParams.delete("scenario");
  }
  if (state.stage2.activeTab && state.stage2.activeTab !== "audit") {
    url.searchParams.set("s2tab", state.stage2.activeTab);
  } else {
    url.searchParams.delete("s2tab");
  }
  url.hash = state.activeStage;
  window.history.replaceState({}, "", url.toString());
}

function readInitialUrlState() {
  const hashVal = String(window.location.hash || "").replace(/^#/, "").trim();
  const params = new URLSearchParams(window.location.search);
  const stg = params.get("stage");
  if (hashVal) {
    if (hashVal === "portal") {
      state.activeStage = "stage-1";
      state.portal.openOnInit = true;
    } else {
      state.activeStage = normalizeStageId(hashVal);
    }
  } else if (stg) {
    if (stg === "portal") {
      state.activeStage = "stage-1";
      state.portal.openOnInit = true;
    } else {
      state.activeStage = normalizeStageId(stg);
    }
  }
  const tab = params.get("tab");
  if (tab === "summary" || tab === "students" || tab === "rosters") {
    state.activeTab = tab;
  }
  const s2tab = params.get("s2tab");
  if (s2tab === "audit" || s2tab === "changes" || s2tab === "enrollment" || s2tab === "students") {
    state.stage2.activeTab = s2tab;
  }
  const scen = params.get("scenario");
  if (scen) {
    state.activeScenarioSlug = scen;
  }
}

function studentCount(n) {
  return `${n} student${n === 1 ? "" : "s"}`;
}

function appealWindow() {
  const cfg = state.portal.status?.config;
  if (!cfg?.mockOpens || !cfg.stage2Deadline) return null;
  const deadline = Date.parse(cfg.stage2Deadline);
  const closed = Date.now() > deadline;
  const opens = cfg.appealOpens;
  const label = closed ? "Closed" : opens && Date.now() < Date.parse(opens) ? "Scheduled" :
    ["allocated", "form_c"].includes(state.portal.status.stage) ? "Open" : "Awaiting July results";
  return { closed, deadline, label, end: scheduleTime(cfg.stage2Deadline),
    start: opens ? scheduleTime(opens) : "July publication" };
}

function showAppealWindow() {
  const w = appealWindow();
  const pulled = state.stage2.lastPull;
  $("btnRefreshFinalStatus").hidden = !w;
  for (const id of ["appealTiming", "rulesTiming", "finalTiming"]) {
    const el = $(id);
    el.hidden = !w;
    if (w) el.textContent = `Appeals · ${w.label} · ${w.start} to ${w.end} · ${pulled ? "Last pulled " + scheduleTime(pulled) : "Not pulled yet"}`;
  }
}

function updateStepperCompletion() {
  const hasRanked = Boolean(state.cohort && !isCohortRosterOnly(state.cohort) && countRankedStudents(state.cohort) > 0);
  const hasR1 = Boolean(!state.resultsStale && state.results?.scenarios?.length);
  const hasBaseline = Boolean(state.stage2.baseline);
  const hasFinal = Boolean(state.stage2.results && !isFinalOutdated());
  const hasPublishedFinal = isCurrentSourcePublished();
  const map = {
    btnStage1: hasRanked,
    btnStage2: hasR1,
    btnStage3: hasBaseline && (appealWindow()
      ? appealWindow().closed && (hasPublishedFinal || (state.stage2.lastPull > appealWindow().deadline &&
          !state.stage2.queueTask && !state.stage2.editingAppeal))
      : state.stage2.appeals.length > 0 || hasFinal),
    btnStage4: hasFinal,
    btnStage5: hasPublishedFinal,
  };
  Object.entries(map).forEach(([id, done]) => {
    const el = $(id);
    if (el) {
      el.classList.toggle("is-complete", Boolean(done));
      el.setAttribute("aria-description", done ? "Complete" : "Not complete");
    }
  });
}

function updateHeaderStatus() {
  const badge = $("cohortStatusBadge");
  const topSampleBtn = $("btnLoadSampleTop");
  if (!badge) return;

  if (state.activeStage === "stage-3" || state.activeStage === "stage-4") {
    const b = state.stage2.baseline;
    if (b) {
      const nAp = state.stage2.appeals.length;
      badge.textContent = `${b.total_students} students, ${nAp} appeal${nAp === 1 ? "" : "s"}`;
    } else if (state.cohort) {
      const part = getActiveParticipants();
      badge.textContent = `${part.activeAll.length} students`;
    } else {
      badge.textContent = "No cohort";
    }
    if (topSampleBtn) topSampleBtn.textContent = "Load sample";
  } else if (state.activeStage === "stage-5") {
    const src = getStage5ActiveSource();
    if (src) {
      const n = (src.payload.students || []).length;
      badge.textContent = `${n} ${src.kind === "final" ? "final" : src.kind === "upload" ? "roster only" : "Round 1"}`;
    } else {
      const count = state.stage2.baseline?.total_students ?? state.cohort?.total_students;
      badge.textContent = count ? studentCount(count) : "No cohort";
    }
    if (topSampleBtn) topSampleBtn.textContent = "Load sample";
  } else {
    if (state.cohort) {
      const part = getActiveParticipants();
      if (isCohortRosterOnly(state.cohort)) {
        badge.textContent = `${part.activeAll.length} roster only`;
      } else {
        const offered = getStage1OfferedSubjects() || [];
        badge.textContent = `${part.activeAll.length} student${part.activeAll.length === 1 ? "" : "s"}, ${offered.length} subj`;
      }
    } else {
      badge.textContent = "No cohort";
    }
    if (topSampleBtn) topSampleBtn.textContent = "Load sample";
  }
  updateStepperCompletion();
}

function openPortalSettingsModal() {
  const dlg = $("portalWorkspace");
  if (!dlg) return;
  const mf = $("portalModalFeedback");
  if (mf) mf.hidden = true;
  refreshPortalBridgeUI();
  if (!state.portal.loadedOnce) {
    loadPortalLocalConfig();
  }
  if (!dlg.open) {
    if (typeof dlg.showModal === "function") dlg.showModal();
    else dlg.setAttribute("open", "");
  }
  if ($("btnStagePortal")) $("btnStagePortal").setAttribute("aria-expanded", "true");
}

function closePortalSettingsModal() {
  const dlg = $("portalWorkspace");
  if (!dlg) return;
  if (dlg.open) {
    if (typeof dlg.close === "function") dlg.close();
    else dlg.removeAttribute("open");
  }
  if ($("btnStagePortal")) $("btnStagePortal").setAttribute("aria-expanded", "false");
}

let guidelines;
async function showGuidelines() {
  try {
    const { createGuidelines } = await import("./guidelines.js");
    if (!state.portal.loadedOnce) await loadPortalLocalConfig();
    guidelines ??= createGuidelines({
      context: () => ({
        target: state.portal.target,
        project_id: state.portal.target === "firebase" ? state.portal.localConfig?.firebaseConfig?.projectId : "",
        year: state.portal.status?.config?.schoolYear || $("portalYearInput").value.trim() || "2026-2027",
      }),
      getPortalRequestAuth, escapeHtml, openPortal: () => selectCollectionTab("btnSourcePortal", true),
    });
    await guidelines.open();
  } catch (err) {
    $("guideLoading").textContent = err.message;
    $("guideLoading").hidden = false;
  }
}

function selectCollectionTab(id, focus = false) {
  for (const tab of $("collectionTabs").querySelectorAll('[role="tab"]')) {
    const selected = tab.id === id;
    tab.tabIndex = selected ? 0 : -1;
    tab.setAttribute("aria-selected", String(selected));
    $(tab.getAttribute("aria-controls")).hidden = !selected;
  }
  if (focus) $(id).focus();
  if (id === "btnGuidelines") showGuidelines();
  if (id === "btnSourcePortal") {
    refreshPortalBridgeUI();
    if (!state.portal.loadedOnce) {
      loadPortalLocalConfig();
    } else if (state.portal.target === "simulator") {
      handlePortalRefreshStatus(true);
    }
  }
}

// A baseline belongs to one scenario. Reopening it must not erase saved appeals.
function confirmBaselineReplacement({ sample = false } = {}) {
  const s = state.stage2;
  if (sample && (state.cohort || s.baseline || state.stage5.savedUpload)) {
    return window.confirm("Load sample data? This replaces the current allocation, appeals and final result in this workbench.");
  }
  const changedMath = s.baseline && (s.m1Cap !== baselineMathCap("m1") || s.m2Cap !== baselineMathCap("m2"));
  return !(s.appeals.length || s.results || s.editingAppeal || s.queueTask || Object.keys(s.capsOverride).length || changedMath)
    || window.confirm("Replace the Round 1 baseline? This clears the current appeals, class overrides and final result in this workbench.");
}

function resetBaseline() {
  const s = state.stage2;
  s.baseline = null;
  s.lastPull = null;
  $("appealSource").open = true;
  $("manualAppeal").open = false;
  s.baselineScenario = null;
  s.orderRawFile = null;
  s.orderFormulaDraft = createEmptyFormulaDraft();
  s.capsOverride = {};
  s.appeals = [];
  s.editingAppeal = null;
  s.importUndo = null;
  s.results = null;
  s.solvedInputs = null;
  s.autoCarryPromise = null;
  state.stage5.savedUpload = null;
  state.stage5.sourcePref = "auto";
  state.stage5.publishedSource = null;
  state.stage5._lastData = null;
  for (const id of ["s2SetupSummaryLine", "s4SummaryLine", "s2BaselineWarnings", "s2AppealsBand",
    "btnS2ToggleSetup", "s2ResultsSection", "s2AppealValidationBox", "s4Outdated"]) {
    $(id).hidden = true;
  }
  $("s2BaselineMeta").innerHTML = '<span class="tag">No baseline loaded</span>';
  $("s2EmptyState").hidden = false;
  renderStage4Setup();
}

async function ensureAutoBaselineFromStage2() {
  if (state.stage2.baseline) return true;
  const sc = getActiveScenario();
  if (!sc || state.resultsStale) return false;
  if (state.stage2.autoCarryPromise) return state.stage2.autoCarryPromise;

  const request = (async () => {
    try {
      const effectiveOrder = state.results.effective_order?.active
        ? state.results.effective_order
        : state.order?.active ? state.order : null;
      const data = await apiJson("/api/stage2/baseline-from-scenario", {
        method: "POST",
        body: JSON.stringify({ scenario: sc, order: effectiveOrder, cohort: state.cohort }),
      });
      if (state.stage2.baseline || sc !== getActiveScenario() || state.resultsStale) return false;
      state.stage2.orderRawFile =
        effectiveOrder?.detected_format === "master_marksheet" && state.orderRawFile
          ? { ...state.orderRawFile }
          : null;
      state.stage2.orderFormulaDraft = createEmptyFormulaDraft();
      applyStage2Baseline(data.baseline, [], { scenario: sc });
      return true;
    } catch (err) {
      if (sc === getActiveScenario() && !state.stage2.baseline) {
        showAlert("Could not load the Round 1 baseline", err.message);
      }
      return false;
    }
  })();
  state.stage2.autoCarryPromise = request;
  try {
    return await request;
  } finally {
    if (state.stage2.autoCarryPromise === request) state.stage2.autoCarryPromise = null;
  }
}

function setActiveStage(stageName, shouldSync = true) {
  if (stageName === "portal") {
    openPortalSettingsModal();
    return;
  }
  const next = normalizeStageId(stageName);
  const changed = next !== state.activeStage;
  if (changed) clearPortalFeedback();
  state.activeStage = next;
  if (["stage-3", "stage-4", "stage-5"].includes(next)) showAppealWindow();

  const panels = [
    ["stage-1", "stage1Workspace", "btnStage1"],
    ["stage-2", "stage2Round1Workspace", "btnStage2"],
    ["stage-3", "stage3Workspace", "btnStage3"],
    ["stage-4", "stage4Workspace", "btnStage4"],
    ["stage-5", "stage5Workspace", "btnStage5"],
  ];
  for (const [key, wsId, btnId] of panels) {
    const isAct = next === key;
    if ($(wsId)) $(wsId).hidden = !isAct;
    if ($(btnId)) $(btnId).setAttribute("aria-pressed", String(isAct));
  }

  if (next === "stage-1") {
    if (!$("s1PortalPanel").hidden && !state.portal.loadedOnce) loadPortalLocalConfig();
    renderSubjectsConfigTable();
    renderS1DemandSummary();
  } else if (next === "stage-2") {
    renderR1OfferingsBar();
    updateR1CohortBanner();
  } else if (next === "stage-3") {
    refreshPortalBridgeUI();
    if (!state.stage2.baseline && getActiveScenario()) {
      ensureAutoBaselineFromStage2();
    }
    if (!state.portal.loadedOnce) {
      loadPortalLocalConfig();
    } else if (state.portal.target === "simulator") {
      handlePortalRefreshStatus(true);
    }
  } else if (next === "stage-4") {
    if (!state.stage2.baseline && getActiveScenario()) {
      ensureAutoBaselineFromStage2().then(() => renderStage4Setup());
    } else {
      renderStage4Setup();
    }
  } else if (next === "stage-5") {
    refreshPortalBridgeUI();
    if (!state.portal.loadedOnce) {
      loadPortalLocalConfig();
    }
    renderStage5();
  }

  updateHeaderStatus();
  if (shouldSync) syncUrlState();
  if (changed) {
    window.scrollTo(0, 0);
    const title = document.querySelector(".stage-workspace:not([hidden]) .stage-head__title");
    title.tabIndex = -1;
    title.focus({ preventScroll: true });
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

function getActiveParticipants() {
  if (!state.cohort) {
    return { activeF3: [], f4List: [], activeAll: [], excludedIds: [], excludedReasons: {} };
  }
  const excludedIds = [];
  const excludedReasons = {};
  Object.values(state.excludedMap).forEach((entry) => {
    if (entry && entry.excluded) {
      excludedIds.push(entry.id_str);
      excludedReasons[entry.id_str] = entry.reason || "F3 Repeater / Excluded";
    }
  });
  const exclSet = new Set(excludedIds);
  const f4IdSet = new Set(state.f4Repeaters.map((r) => r.id_str));
  const f4List = state.f4Repeaters.filter((r) => !exclSet.has(r.id_str));
  const activeF3 = (state.cohort.students || []).filter(
    (st) => !exclSet.has(st.id_str) && !f4IdSet.has(st.id_str)
  );
  return {
    activeF3,
    f4List,
    activeAll: [...f4List, ...activeF3],
    excludedIds,
    excludedReasons,
  };
}

function computeLiveDemand(studentsList, subjects) {
  const nSubj = subjects.length;
  const demand = {};
  subjects.forEach((subj, sIdx) => {
    const byRank = {};
    for (let r = 1; r <= nSubj; r++) {
      byRank[String(r)] = studentsList.filter((st) => st.ranks && st.ranks[sIdx] === r).length;
    }
    const entry = {
      "1st": byRank["1"] || 0,
      "2nd": byRank["2"] || 0,
      "3rd": byRank["3"] || 0,
      "4th": byRank["4"] || 0,
      "5th": byRank["5"] || 0,
      by_rank: byRank,
    };
    for (let k = 2; k <= Math.min(5, nSubj); k++) {
      let tot = 0;
      for (const st of studentsList) {
        if (st.ranks && st.ranks[sIdx] <= studentRequiredElectives(st, k)) {
          tot += 1;
        }
      }
      entry[`top_${k}`] = tot;
    }
    demand[subj] = entry;
  });
  return demand;
}

// ---------------------------------------------------------------------------
// Cohort & Order loading
// ---------------------------------------------------------------------------

function applyCohort(cohortData, { sample = false, confirmed = false } = {}) {
  if (!confirmed && !confirmBaselineReplacement({ sample })) return false;
  resetBaseline();
  const rosterOnly = isCohortRosterOnly(cohortData);
  state.cohort = cohortData;
  $("btnModeCohort").disabled = $("btnS2PrioMax").disabled = officialCohort();
  state.portal.roster = null;
  state.results = null;
  state.solvedInputs = null;
  state.activeScenarioSlug = null;
  state.order = null;
  state.orderRawFile = null;
  state.orderFormulaDraft = createEmptyFormulaDraft();
  const s1Disc = $("orderFormulaDisclosure");
  if (s1Disc) {
    s1Disc.hidden = true;
    s1Disc.open = false;
  }
  state.excludedMap = {};
  state.f4Repeaters = [];
  state.editingF4Id = null;
  state.f4DraftOrder = [...(cohortData.subjects || [])];
  state.customWeightsRaw = [];
  state.customWeightsPreset = DEFAULT_WEIGHT_PRESET;
  state.customWeightsCustomized = false;
  state.customWeightsShiftExt3 = true;
  state.portal.lastSyncedLocalOfferedKey = null;
  if (cohortData.selection_phase) {
    setAllocationMode("strict_merit");
    setS2AppealPriorityMode("merit_priority");
  }
  setStage1ResultsStale(false);

  // Populate pre-marked excluded F3 repeaters and F4 priority repeaters from choices/roster file
  const rawExcluded = cohortData.excluded_candidates || cohortData.excluded_students || [];
  rawExcluded.forEach((cand) => {
    state.excludedMap[cand.id_str] = {
      id_str: cand.id_str,
      class: cand.class || cand.class_name || "",
      num: cand.num ?? cand.class_no ?? 0,
      name: cand.name || "",
      chi_name: cand.chi_name || "",
      reason: cand.reason || "Marked Excluded",
      excluded: true,
    };
  });
  (cohortData.f4_repeaters || []).forEach((rep, idx) => {
    state.f4Repeaters.push({
      ...rep,
      priority_tier: 1,
      is_f4_repeater: true,
      priority_rank: rep.priority_rank || idx + 1,
    });
  });

  const nBlocks = state.blockNames.length;
  const defCap = Math.min(200, Math.max(1, Math.trunc(Number($("defaultCapInput").value)) || 32));
  $("defaultCapInput").value = String(defCap);
  if (rosterOnly) {
    if (!state.subjectsConfig.length) {
      state.subjectsConfig = buildDefaultOfferingsConfig(nBlocks, defCap);
    }
  } else {
    const suggested = buildSuggestedSubjectsConfig(cohortData, nBlocks, defCap);
    state.subjectsConfig = state.offeringsCustomized
      ? mergeCustomizedOfferings(suggested, state.subjectsConfig, nBlocks)
      : suggested;
  }

  // Update header badge & summary line
  const classCounts = cohortData.class_counts || {};
  const clsSummary = Object.entries(classCounts)
    .map(([cls, cnt]) => `${cls} ${cnt}`)
    .join(", ");
  updateHeaderStatus();
  const pull = cohortData.portal_pull;
  const source = pull
    ? [pull.schoolYear, officialCohort() ? "Official choices" : "Mock choices",
      pull.target === "firebase" ? "Live portal" : "Simulator"].filter(Boolean).join(" · ")
    : cohortData.filename;
  const sumTxt = `${source} · ${studentCount(cohortData.total_students)}${rosterOnly ? " · roster only" : ""} (${clsSummary})`;
  $("r1CohortSummaryLine").title = cohortData.filename || "";
  if ($("setupSummaryLine")) {
    $("setupSummaryLine").textContent = sumTxt;
    $("setupSummaryLine").hidden = false;
  }
  if ($("r1CohortSummaryLine")) {
    $("r1CohortSummaryLine").textContent = sumTxt;
    $("r1CohortSummaryLine").hidden = false;
  }

  // Render choices meta tags
  const rankedCount = countRankedStudents(cohortData);
  const metaParts = [`<span class="tag tag--accent">${escapeHtml(cohortData.filename)}</span>`];
  if (rosterOnly) {
    metaParts.push(`<span class="tag tag--backup">${cohortData.total_students} roster only</span>`);
  } else if (rankedCount === cohortData.total_students) {
    metaParts.push(`<span class="tag tag--success">${rankedCount} ranked</span>`);
  } else {
    metaParts.push(`<span class="tag">${cohortData.total_students} students</span>`);
    metaParts.push(`<span class="tag tag--success">${rankedCount} ranked</span>`);
  }
  Object.entries(classCounts).forEach(([c, n]) => {
    metaParts.push(`<span class="tag">${escapeHtml(c)} ${n}</span>`);
  });
  if (cohortData.deduplicated_submissions > 0) {
    metaParts.push(`<span class="tag">${cohortData.deduplicated_submissions} duplicate${cohortData.deduplicated_submissions === 1 ? "" : "s"} merged</span>`);
  }
  const pullMeta = cohortData.portal_pull;
  if (pullMeta && pullMeta.missing_count > 0) {
    metaParts.push(
      `<span class="tag tag--backup" title="Students on portal roster who have not submitted yet">${pullMeta.missing_count} pending (${pullMeta.submitted_count}/${pullMeta.total_roster})</span>`
    );
  }
  $("choicesMeta").innerHTML = metaParts.join("");

  // External-elective summary badge
  const extMetaEl = $("externalSummaryMeta");
  const extSum = cohortData.external_summary || {};
  const reducedCnt = Number(extSum.reduced_load_students ?? cohortData.reduced_load_students ?? 0);
  const extraCnt = Number(extSum.extra_elective_students ?? cohortData.extra_elective_students ?? 0);
  if (!rosterOnly && (reducedCnt > 0 || extraCnt > 0)) {
    const ext3Subjs = Object.keys(extSum.external_3rd_counts || {}).join("/");
    const tags = [];
    if (reducedCnt > 0) {
      const subjHint = ext3Subjs ? ` (${ext3Subjs})` : "";
      tags.push(`<span class="tag tag--accent">${reducedCnt} external 3rd${escapeHtml(subjHint)}</span>`);
    }
    if (extraCnt > 0) {
      tags.push(`<span class="tag">${extraCnt} external 4th</span>`);
    }
    extMetaEl.innerHTML = tags.join("");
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
        ? `${val.error_count} error(s), ${val.warning_count} warning(s)`
        : `${val.warning_count} note(s), ${val.skipped_rows} blank row(s) skipped`;
    const sampleMsgs = (val.issues || []).slice(0, 4).map((x) => `${x.sheet} row ${x.row}: ${x.message}`);
    $("validationDetails").textContent = sampleMsgs.join(" ") || "";
  } else {
    $("validationBox").hidden = true;
  }

  $("emptyState").hidden = !rosterOnly;
  $("resultsSection").hidden = true;
  $("btnToggleSetup").hidden = true;
  setSetupCollapsed(false);

  const runBtn = $("btnRunOptimize");
  if (runBtn) {
    runBtn.disabled = rosterOnly;
    runBtn.title = rosterOnly
      ? "Upload ranked choices or pull submissions from Student portal before running"
      : "";
  }

  const incCheck = $("portalIncludeChoicesCheck");
  if (incCheck) incCheck.checked = false;

  resetChoicesPreviewFilters();
  renderOrderMeta();
  renderBlockNameInputs();
  renderRepeatersUI();
  renderSubjectsConfigTable();
  renderChoicesPreview();
  updateScoringTargetLabels();
  renderCustomWeightsBand();
  updateCapacitySummary();
  renderS1DemandSummary();
  renderR1OfferingsBar();
  updateR1CohortBanner();
  refreshPortalBridgeUI();
  if (!rosterOnly) {
    scheduleLocalOfferedSubjectsSync({ immediate: true, force: true });
  }
  return true;
}

function resetChoicesPreviewFilters() {
  const disc = $("choicesPreviewDisclosure");
  if (disc) disc.open = false;
  const clsSel = $("choicesPreviewClassSelect");
  if (clsSel) clsSel.value = "all";
  const searchInp = $("choicesPreviewSearchInput");
  if (searchInp) searchInp.value = "";
  populateChoicesPreviewClasses();
}

function populateChoicesPreviewClasses() {
  const sel = $("choicesPreviewClassSelect");
  if (!sel) return;
  const prev = sel.value || "all";
  const classes = [];
  const seen = new Set();
  if (state.cohort && !isCohortRosterOnly(state.cohort)) {
    const allStudents = [...state.f4Repeaters, ...(state.cohort.students || [])];
    for (const st of allStudents) {
      const c = String(st.class || st.class_name || "").trim();
      if (c && !seen.has(c)) {
        seen.add(c);
        classes.push(c);
      }
    }
  }
  sel.innerHTML = [
    `<option value="all">All classes</option>`,
    ...classes.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`),
  ].join("");
  sel.value = prev === "all" || seen.has(prev) ? prev : "all";
}

const DEFAULT_MATH_CAP = 36;

function parseMathCapInput(raw, fallback = DEFAULT_MATH_CAP) {
  if (raw === undefined || raw === null || String(raw).trim() === "") return fallback;
  const n = parseInt(String(raw), 10);
  if (Number.isNaN(n) || n < 0) return fallback;
  return Math.min(500, n);
}

function normalizeMathChoiceClient(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  const c = s.replace(/\s+/g, "").toUpperCase();
  if (c === "M1" || c === "M2" || c === "M1>M2" || c === "M2>M1") return c;
  const low = s.toLowerCase();
  if (low === "prefer m1") return "M1>M2";
  if (low === "prefer m2") return "M2>M1";
  return "";
}

function formatMathChoiceShort(raw) {
  const c = normalizeMathChoiceClient(raw);
  if (c === "M1") return "M1 only";
  if (c === "M2") return "M2 only";
  if (c === "M1>M2") return "M1 (bak M2)";
  if (c === "M2>M1") return "M2 (bak M1)";
  return "";
}

function formatMathAppealText(mathAppeal, r1Mod) {
  const cur = r1Mod === "M1" || r1Mod === "M2" ? r1Mod : "";
  if (mathAppeal === "add_m1") return "Add M1";
  if (mathAppeal === "add_m2") return "Add M2";
  if (mathAppeal === "add_m1_b2") return "Add M1 (backup M2)";
  if (mathAppeal === "add_m2_b1") return "Add M2 (backup M1)";
  if (mathAppeal === "drop") return cur ? `Drop ${cur}` : "Drop module";
  if (mathAppeal === "switch_m1_m2") return "Switch M1 to M2";
  if (mathAppeal === "switch_m2_m1") return "Switch M2 to M1";
  return "";
}

function buildS2MathAppealOptionsHtml(r1Mod, m1Cap, m2Cap) {
  const cur = r1Mod === "M1" || r1Mod === "M2" ? r1Mod : "";
  const m1Open = Number(m1Cap) > 0;
  const m2Open = Number(m2Cap) > 0;
  const opts = [`<option value="">No change</option>`];
  if (cur === "M1") {
    if (m2Open) opts.push(`<option value="switch_m1_m2">Switch M1 to M2</option>`);
    opts.push(`<option value="drop">Drop M1</option>`);
  } else if (cur === "M2") {
    if (m1Open) opts.push(`<option value="switch_m2_m1">Switch M2 to M1</option>`);
    opts.push(`<option value="drop">Drop M2</option>`);
  } else {
    if (m1Open) opts.push(`<option value="add_m1">Add M1</option>`);
    if (m2Open) opts.push(`<option value="add_m2">Add M2</option>`);
    if (m1Open && m2Open) {
      opts.push(`<option value="add_m1_b2">Add M1 (backup M2)</option>`);
      opts.push(`<option value="add_m2_b1">Add M2 (backup M1)</option>`);
    }
  }
  return opts.join("");
}

function renderChoicesPreview() {
  const disc = $("choicesPreviewDisclosure");
  if (!disc) return;
  if (!state.cohort || isCohortRosterOnly(state.cohort)) {
    disc.hidden = true;
    disc.open = false;
    const body = $("choicesPreviewBody");
    if (body) body.innerHTML = "";
    return;
  }

  const allSubjects = state.cohort.subjects || [];
  const offered = getStage1OfferedSubjects() || allSubjects;
  const offSubjects = (state.subjectsConfig || [])
    .filter((sc) => sc && Number(sc.max_classes) === 0 && !isDefaultZeroClassSubject(sc.subject))
    .map((sc) => sc.subject);
  const f4IdSet = new Set(state.f4Repeaters.map((r) => r.id_str));
  const exclSet = new Set(
    Object.values(state.excludedMap)
      .filter((e) => e && e.excluded)
      .map((e) => e.id_str)
  );
  const rows = [
    ...state.f4Repeaters.map((st) => ({ st, isF4: true, isExcluded: exclSet.has(st.id_str) })),
    ...(state.cohort.students || [])
      .filter((st) => !f4IdSet.has(st.id_str))
      .map((st) => ({ st, isF4: false, isExcluded: exclSet.has(st.id_str) })),
  ];

  const rankedTotal = rows.filter((r) => r.st && Array.isArray(r.st.ranks) && r.st.ranks.length >= 2).length;
  if (rankedTotal === 0) {
    disc.hidden = true;
    disc.open = false;
    return;
  }

  disc.hidden = false;
  const countBadge = $("choicesPreviewCountBadge");
  if (countBadge) countBadge.textContent = String(rows.length);
  const offBadge = $("choicesPreviewOffBadge");
  if (offBadge) {
    if (offSubjects.length > 0) {
      offBadge.textContent = offSubjects.length === 1 ? `${offSubjects[0]} off` : `${offSubjects.length} off`;
      offBadge.hidden = false;
    } else {
      offBadge.textContent = "";
      offBadge.hidden = true;
    }
  }

  populateChoicesPreviewClasses();
  const clsFilter = ($("choicesPreviewClassSelect") && $("choicesPreviewClassSelect").value) || "all";
  const query = (($("choicesPreviewSearchInput") && $("choicesPreviewSearchInput").value) || "")
    .trim()
    .toLowerCase();

  const filtered = rows.filter(({ st }) => {
    const cls = String(st.class || st.class_name || "");
    if (clsFilter !== "all" && cls !== clsFilter) return false;
    if (!query) return true;
    const hay = `${cls} #${st.num ?? st.class_no ?? ""} ${st.id_str || st.id || ""} ${st.name || ""} ${st.chi_name || ""}`.toLowerCase();
    return hay.includes(query);
  });

  const filterCountEl = $("choicesPreviewFilterCount");
  if (filterCountEl) {
    filterCountEl.textContent =
      filtered.length === rows.length ? `${rows.length} students` : `${filtered.length} of ${rows.length}`;
  }

  const mathMetaEl = $("choicesPreviewMathMeta");
  if (mathMetaEl) {
    let m1First = 0;
    let m2First = 0;
    let m1Bak = 0;
    let m2Bak = 0;
    rows.forEach(({ st, isExcluded }) => {
      if (isExcluded) return;
      const mc = normalizeMathChoiceClient(st.math_module_choice || st.math_module);
      if (mc === "M1") m1First += 1;
      else if (mc === "M2") m2First += 1;
      else if (mc === "M1>M2") {
        m1First += 1;
        m2Bak += 1;
      } else if (mc === "M2>M1") {
        m2First += 1;
        m1Bak += 1;
      }
    });
    if (m1First + m2First > 0) {
      mathMetaEl.innerHTML = [
        `<span class="tag">M1: ${m1First} 1st, ${m1Bak} backup</span>`,
        `<span class="tag">M2: ${m2First} 1st, ${m2Bak} backup</span>`,
      ].join("");
      mathMetaEl.hidden = false;
    } else {
      mathMetaEl.innerHTML = "";
      mathMetaEl.hidden = true;
    }
  }

  const tbody = $("choicesPreviewBody");
  if (!tbody) return;
  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="8" class="muted-cell">No matching students.</td></tr>`;
    return;
  }

  const nBlocks = state.blockNames.length;
  tbody.innerHTML = filtered
    .map(({ st, isF4, isExcluded }) => {
      const cls = st.class || st.class_name || "";
      const num = st.num ?? st.class_no ?? "";
      const sid = st.id_str || st.id || "";
      const preview = computePreviewRowChoices(st, allSubjects, offered, nBlocks);
      const primaryHtml =
        preview.primary.length > 0
          ? `<div class="choices-pill-list choices-pill-list--primary">${preview.primary
              .map(
                (item) =>
                  `<span class="rank-pill rank-pill--top">${rankOrdinal(item.rank)} ${escapeHtml(item.subject)}</span>`
              )
              .join("")}</div>`
          : `<span class="merit-note">—</span>`;
      const backupsHtml =
        preview.backups.length > 0
          ? preview.backups
              .map((item) => `${rankOrdinal(item.rank)} ${escapeHtml(item.subject)}`)
              .join(", ")
          : "—";
      const extHtml =
        preview.external.length > 0
          ? `<div class="choices-pill-list">${preview.external
              .map((lbl) => `<span class="rank-pill rank-pill--ext">${escapeHtml(lbl)}</span>`)
              .join("")}</div>`
          : `<span class="merit-note">—</span>`;
      const chiPart = st.chi_name
        ? ` <span class="choices-name-chi">${escapeHtml(st.chi_name)}</span>`
        : "";
      const roleTag = isExcluded
        ? ` <span class="tag tag--off">Excluded</span>`
        : isF4
          ? ` <span class="tag tag--accent">F4</span>`
          : "";
      const mathShort = formatMathChoiceShort(st.math_module_choice || st.math_module);
      const mathHtml = mathShort
        ? `<span class="tag">${escapeHtml(mathShort)}</span>`
        : `<span class="merit-note">—</span>`;
      return `
        <tr class="${isExcluded ? "is-row-excluded" : ""}">
          <td>${escapeHtml(cls)}</td>
          <td class="num">${escapeHtml(num)}</td>
          <td class="num">${escapeHtml(sid)}</td>
          <td>${escapeHtml(st.name || "")}${chiPart}${roleTag}</td>
          <td>${primaryHtml}</td>
          <td class="choices-backups-cell">${backupsHtml}</td>
          <td>${extHtml}</td>
          <td>${mathHtml}</td>
        </tr>
      `;
    })
    .join("");
}

export function buildSuggestedSubjectsConfig(cohortData, nBlocks, defaultCap) {
  const subjects = (cohortData && cohortData.subjects) || [];
  const demand = (cohortData && cohortData.demand) || {};
  const topKey = `top_${nBlocks}`;
  const threshold = Math.max(2, Math.floor(defaultCap * 0.22));
  const defaultZeroSet = new Set(subjects.filter((s) => isDefaultZeroClassSubject(s)));
  const lowDem = subjects
    .filter((s) => !defaultZeroSet.has(s))
    .map((s) => {
      const d = demand[s] || {};
      return { s, v: d[topKey] !== undefined ? d[topKey] : (d.top_3 || 0) };
    })
    .filter((x) => x.v <= threshold)
    .sort((a, b) => a.v - b.v || (a.s < b.s ? -1 : (a.s > b.s ? 1 : 0)))
    .slice(0, 2);
  const flexSet = new Set(lowDem.map((x) => x.s));

  return subjects.map((subj) => {
    const d = demand[subj] || {};
    const topDem = d[topKey] !== undefined ? d[topKey] : (d.top_3 || 0);
    let minC = 1;
    let maxC = 1;
    if (defaultZeroSet.has(subj)) {
      minC = 0;
      maxC = 0;
    } else if (flexSet.has(subj)) {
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

export function insertFormulaToken(currentValue, token, start, end) {
  const val = String(currentValue ?? "");
  const tok = String(token ?? "").trim();
  const s = typeof start === "number" && start >= 0 && start <= val.length ? start : val.length;
  const e = typeof end === "number" && end >= s && end <= val.length ? end : s;
  const before = val.slice(0, s);
  const after = val.slice(e);
  const isLeadingUnary = (before === "-" || before === "+");
  const needSpaceBefore = before.length > 0 && !isLeadingUnary && !/[\s([]$/.test(before);
  const needSpaceAfter = after.length > 0 && !/^[\s),\]+\-*/]/.test(after);
  const chunk = `${needSpaceBefore ? " " : ""}${tok}${needSpaceAfter ? " " : ""}`;
  const nextVal = `${before}${chunk}${after}`;
  const cursor = before.length + (needSpaceBefore ? 1 : 0) + tok.length;
  return { value: nextVal, cursor };
}

function normalizeFormulaClient(expr) {
  const raw = String(expr ?? "").trim();
  if (!raw) return "";
  let out = "";
  let i = 0;
  while (i < raw.length) {
    const ch = raw[i];
    if (ch === "[") {
      let depth = 0;
      const start = i;
      while (i < raw.length) {
        if (raw[i] === "[") depth += 1;
        else if (raw[i] === "]") {
          depth -= 1;
          if (depth === 0) {
            i += 1;
            break;
          }
        }
        i += 1;
      }
      out += raw.slice(start, i).replace(/\s+/g, " ").trim().toLowerCase();
      continue;
    }
    if (/\s/.test(ch)) {
      i += 1;
      continue;
    }
    out += ch.toUpperCase();
    i += 1;
  }
  return out;
}

function getStage1OffSubjectsSet() {
  const off = new Set();
  for (const sc of state.subjectsConfig || []) {
    if (sc && Number(sc.max_classes) === 0) off.add(sc.subject);
  }
  return off;
}

function setStage1ResultsStale(isStale) {
  // Undoing all edits makes both the original solution and its linked appeals usable again.
  state.resultsStale = Boolean(isStale && state.results && !matchesRound1Inputs(state.solvedInputs));
  const tag = $("resultsStaleTag");
  if (tag) tag.hidden = !state.resultsStale;
  document.querySelectorAll("#resultsSection .export-bar button, #scenarioStrip button").forEach((btn) => {
    btn.disabled = state.resultsStale;
  });
  if (state.resultsStale) setSetupCollapsed(false);
  refreshResultValidity();
}

function syncFormulaDraftFromOrder(draft, order) {
  const nextFormulas = {};
  if (order && order.detected_format === "master_marksheet") {
    const rules = order.formula_rules || [];
    const actives = order.active_formulas || {};
    const defaults = order.default_formulas || {};
    const keys = rules.length > 0 ? rules.map((r) => r.subject) : Object.keys(defaults);
    for (const subj of keys) {
      nextFormulas[subj] = actives[subj] !== undefined ? String(actives[subj]) : String(defaults[subj] ?? "");
    }
    draft.formulas = nextFormulas;
    draft.tieBreaker = String(order.tie_breaker || order.default_tie_breaker || "none");
  } else {
    draft.formulas = {};
    draft.tieBreaker = "AVG";
    draft.lastSubject = null;
    draft.selStart = null;
    draft.selEnd = null;
  }
  draft.error = "";
  draft.errorSubject = "";
}

function getFormulaEditedCount(order) {
  if (!order || order.detected_format !== "master_marksheet") return 0;
  const rules = order.formula_rules || [];
  let count = rules.filter((r) => Boolean(r.is_custom)).length;
  const defTb = String(order.default_tie_breaker || ((order.available_columns || []).some((c) => c.token === "AVG") ? "AVG" : "none"));
  const curTb = String(order.tie_breaker || defTb);
  if (curTb !== defTb) count += 1;
  return count;
}

function extractFormulaErrorSubject(message, subjects) {
  const txt = String(message || "").trim();
  const colonIdx = txt.indexOf(":");
  if (colonIdx <= 0) return "";
  const head = txt.slice(0, colonIdx).trim().toLowerCase();
  const match = (subjects || []).find((s) => String(s).trim().toLowerCase() === head);
  return match || "";
}

function buildFormulaOverridesPayload(order, draft) {
  const rules = order.formula_rules || [];
  const defaults = order.default_formulas || {};
  const subjects = rules.length > 0 ? rules.map((r) => r.subject) : Object.keys(defaults);
  const overrides = {};
  for (const subj of subjects) {
    const rawVal = String(draft.formulas[subj] ?? "").trim();
    const defVal = String(defaults[subj] ?? "").trim();
    if (!rawVal && defVal) {
      overrides[subj] = "";
    } else if (rawVal && normalizeFormulaClient(rawVal) !== normalizeFormulaClient(defVal)) {
      overrides[subj] = rawVal;
    }
  }
  const defTb = String(order.default_tie_breaker || "none");
  const tieBreaker = String(draft.tieBreaker || defTb);
  return { overrides, tieBreaker };
}

function isFormulaDraftAtDefaults(order, draft) {
  const rules = order.formula_rules || [];
  const defaults = order.default_formulas || {};
  const subjects = rules.length > 0 ? rules.map((r) => r.subject) : Object.keys(defaults);
  for (const subj of subjects) {
    const rawVal = String(draft.formulas[subj] ?? "").trim();
    const defVal = String(defaults[subj] ?? "").trim();
    if (normalizeFormulaClient(rawVal) !== normalizeFormulaClient(defVal)) {
      return false;
    }
  }
  const defTb = String(order.default_tie_breaker || "none");
  return String(draft.tieBreaker || defTb) === defTb;
}

function renderFormulaEditor({
  scope,
  disclosureEl,
  statusEl,
  bodyEl,
  order,
  draft,
  canEdit,
  offSubjects = new Set(),
  preserveOpen = false,
  onApply,
  onReset,
}) {
  if (!disclosureEl || !bodyEl) return;
  const rules = (order && order.formula_rules) || [];
  const isMarksheet = Boolean(order && order.active && order.detected_format === "master_marksheet" && rules.length > 0);
  if (!isMarksheet) {
    disclosureEl.hidden = true;
    disclosureEl.open = false;
    bodyEl.innerHTML = "";
    if (statusEl) {
      statusEl.textContent = "Default";
      statusEl.className = "tag";
    }
    return;
  }

  const wasHidden = disclosureEl.hidden;
  disclosureEl.hidden = false;
  if (wasHidden && !preserveOpen) {
    disclosureEl.open = false;
  }

  const editedCount = getFormulaEditedCount(order);
  if (statusEl) {
    if (order.is_customized && editedCount > 0) {
      statusEl.textContent = `${editedCount} edited`;
      statusEl.className = "tag tag--accent";
    } else if (order.is_customized) {
      statusEl.textContent = "Custom";
      statusEl.className = "tag tag--accent";
    } else {
      statusEl.textContent = "Default";
      statusEl.className = "tag";
    }
  }

  const availCols = order.available_columns || [];
  const defaults = order.default_formulas || {};
  const defTb = String(order.default_tie_breaker || (availCols.some((c) => c.token === "AVG") ? "AVG" : "none"));
  const curDraftTb = String(draft.tieBreaker || order.tie_breaker || defTb);
  const subjects = rules.map((r) => r.subject);

  const chipsHtml = availCols.length > 0
    ? `<div class="formula-chips" role="group" aria-label="Marksheet columns">
        ${availCols
          .map(
            (col) =>
              `<button type="button" class="formula-chip" data-formula-token="${escapeHtml(col.token)}" title="${escapeHtml(col.header || col.token)}" ${!canEdit || draft.busy ? "disabled" : ""}>${escapeHtml(col.token)}</button>`
          )
          .join("")}
      </div>`
    : "";

  const rowsHtml = subjects
    .map((subj, idx) => {
      const inpId = `${scope}FormulaInput_${idx}`;
      const defVal = String(defaults[subj] ?? "");
      const curVal = draft.formulas[subj] !== undefined ? String(draft.formulas[subj]) : String((order.active_formulas || {})[subj] ?? defVal);
      const isOff = offSubjects.has(subj);
      const isEdited = normalizeFormulaClient(curVal) !== normalizeFormulaClient(defVal);
      const isInvalid = Boolean(draft.errorSubject && draft.errorSubject === subj);
      const ruleMeta = rules[idx] || {};
      const dispSubj = ruleMeta.is_math_module ? "Math (M1/M2)" : subj;
      const offTag = isOff ? `<span class="tag tag--off">Off</span>` : "";
      return `
        <div class="formula-grid__row ${isOff ? "is-subject-off" : ""}" data-formula-subj="${escapeHtml(subj)}">
          <label class="formula-grid__subj" for="${inpId}">
            <span class="formula-grid__subj-name" title="${escapeHtml(dispSubj)}">${escapeHtml(dispSubj)}</span>
            <span data-formula-off-slot="${escapeHtml(subj)}">${offTag}</span>
          </label>
          <input
            id="${inpId}"
            type="text"
            class="input formula-grid__input ${isEdited ? "is-edited" : ""}"
            data-formula-input="${escapeHtml(subj)}"
            value="${escapeHtml(curVal)}"
            placeholder="${escapeHtml(defVal || "AVG")}"
            spellcheck="false"
            autocomplete="off"
            autocapitalize="off"
            aria-invalid="${isInvalid ? "true" : "false"}"
            ${!canEdit || draft.busy ? "disabled" : ""}
          >
        </div>
      `;
    })
    .join("");

  const tieOptions = [];
  const hasAvg = availCols.some((c) => c.token === "AVG");
  if (hasAvg) {
    const avgCol = availCols.find((c) => c.token === "AVG");
    tieOptions.push({ value: "AVG", label: "AVG", title: avgCol.header || "Average Score" });
  }
  tieOptions.push({ value: "none", label: "None", title: "Spreadsheet row order" });
  for (const col of availCols) {
    if (col.token === "AVG") continue;
    tieOptions.push({ value: col.token, label: col.token, title: col.header || col.token });
  }
  const tieSelectId = `${scope}FormulaTieSelect`;
  const tieSelectHtml = `
    <select id="${tieSelectId}" class="select select--compact formula-footer__select" data-formula-tie ${!canEdit || draft.busy ? "disabled" : ""}>
      ${tieOptions
        .map(
          (opt) =>
            `<option value="${escapeHtml(opt.value)}" title="${escapeHtml(opt.title)}" ${curDraftTb === opt.value ? "selected" : ""}>${escapeHtml(opt.label)}</option>`
        )
        .join("")}
    </select>
  `;

  const resetDisabled = !canEdit || draft.busy || (!order.is_customized && isFormulaDraftAtDefaults(order, draft));
  const applyDisabled = !canEdit || draft.busy;
  const errHidden = draft.error ? "" : "hidden";

  bodyEl.innerHTML = `
    ${chipsHtml}
    <div class="formula-grid">${rowsHtml}</div>
    <div class="formula-error" data-formula-error role="alert" ${errHidden}>${escapeHtml(draft.error || "")}</div>
    <div class="formula-footer">
      <div class="formula-footer__tie">
        <label for="${tieSelectId}">Tie-break</label>
        ${tieSelectHtml}
      </div>
      <div class="formula-footer__actions">
        <button type="button" class="btn btn--sm" data-formula-reset ${resetDisabled ? "disabled" : ""}>Reset</button>
        <button type="button" class="btn btn--sm btn--primary" data-formula-apply ${applyDisabled ? "disabled" : ""}>${draft.busy ? "Applying…" : "Apply"}</button>
      </div>
    </div>
  `;

  const resetBtn = bodyEl.querySelector("[data-formula-reset]");
  const applyBtn = bodyEl.querySelector("[data-formula-apply]");
  const errorBox = bodyEl.querySelector("[data-formula-error]");
  const tieSel = bodyEl.querySelector("[data-formula-tie]");
  const inputs = Array.from(bodyEl.querySelectorAll("input[data-formula-input]"));

  const syncControlStates = () => {
    if (resetBtn) {
      resetBtn.disabled = !canEdit || draft.busy || (!order.is_customized && isFormulaDraftAtDefaults(order, draft));
    }
  };

  const clearInlineError = () => {
    if (!draft.error && !draft.errorSubject) return;
    draft.error = "";
    draft.errorSubject = "";
    if (errorBox) {
      errorBox.textContent = "";
      errorBox.hidden = true;
    }
    inputs.forEach((inp) => inp.setAttribute("aria-invalid", "false"));
  };

  const trackSelection = (inp) => {
    draft.lastSubject = inp.dataset.formulaInput;
    draft.selStart = inp.selectionStart;
    draft.selEnd = inp.selectionEnd;
  };

  const triggerApply = () => {
    if (!canEdit || draft.busy || typeof onApply !== "function") return;
    const { overrides, tieBreaker } = buildFormulaOverridesPayload(order, draft);
    onApply(overrides, tieBreaker);
  };

  inputs.forEach((inp) => {
    const subj = inp.dataset.formulaInput;
    const defVal = String(defaults[subj] ?? "");
    inp.addEventListener("focus", () => trackSelection(inp));
    inp.addEventListener("click", () => trackSelection(inp));
    inp.addEventListener("keyup", () => trackSelection(inp));
    inp.addEventListener("select", () => trackSelection(inp));
    inp.addEventListener("input", () => {
      draft.formulas[subj] = inp.value;
      trackSelection(inp);
      inp.classList.toggle("is-edited", normalizeFormulaClient(inp.value) !== normalizeFormulaClient(defVal));
      clearInlineError();
      syncControlStates();
    });
    inp.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        triggerApply();
      }
    });
  });

  bodyEl.querySelectorAll("button[data-formula-token]").forEach((chip) => {
    chip.addEventListener("mousedown", (e) => {
      e.preventDefault();
    });
    chip.addEventListener("click", () => {
      if (!canEdit || draft.busy) return;
      const tok = chip.dataset.formulaToken;
      let targetInp = inputs.find((inp) => inp.dataset.formulaInput === draft.lastSubject && !inp.disabled);
      if (!targetInp) {
        targetInp = inputs.find((inp) => !inp.disabled && !inp.closest(".is-subject-off")) || inputs.find((inp) => !inp.disabled);
      }
      if (!targetInp) return;
      const subj = targetInp.dataset.formulaInput;
      const isFocused = document.activeElement === targetInp;
      const start = isFocused ? targetInp.selectionStart : (draft.lastSubject === subj ? draft.selStart : targetInp.value.length);
      const end = isFocused ? targetInp.selectionEnd : (draft.lastSubject === subj ? draft.selEnd : targetInp.value.length);
      const inserted = insertFormulaToken(targetInp.value, tok, start, end);
      targetInp.value = inserted.value;
      draft.formulas[subj] = inserted.value;
      draft.lastSubject = subj;
      draft.selStart = inserted.cursor;
      draft.selEnd = inserted.cursor;
      targetInp.focus();
      try {
        targetInp.setSelectionRange(inserted.cursor, inserted.cursor);
      } catch (_) {
        // Ignore selection range errors on unsupported inputs
      }
      const defVal = String(defaults[subj] ?? "");
      targetInp.classList.toggle("is-edited", normalizeFormulaClient(inserted.value) !== normalizeFormulaClient(defVal));
      clearInlineError();
      syncControlStates();
    });
  });

  if (tieSel) {
    tieSel.addEventListener("change", () => {
      draft.tieBreaker = tieSel.value;
      clearInlineError();
      syncControlStates();
    });
  }

  if (applyBtn) {
    applyBtn.addEventListener("click", triggerApply);
  }

  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      if (!canEdit || draft.busy || typeof onReset !== "function") return;
      onReset();
    });
  }
}

function updateStage1FormulaOffStates() {
  const bodyEl = $("orderFormulaBody");
  if (!bodyEl) return;
  const offSet = getStage1OffSubjectsSet();
  bodyEl.querySelectorAll(".formula-grid__row[data-formula-subj]").forEach((row) => {
    const subj = row.dataset.formulaSubj;
    const isOff = offSet.has(subj);
    row.classList.toggle("is-subject-off", isOff);
    const slot = row.querySelector("[data-formula-off-slot]");
    if (slot) {
      slot.innerHTML = isOff ? `<span class="tag tag--off">Off</span>` : "";
    }
  });
}

function applyOrder(orderData, { preserveFormulaOpen = false, markStale = false } = {}) {
  state.order = orderData;
  if (orderData?.active || state.cohort?.scheduled) setAllocationMode("strict_merit");
  syncFormulaDraftFromOrder(state.orderFormulaDraft, orderData);
  if (markStale) {
    setStage1ResultsStale(true);
  }

  // Automatically surface choices students absent from Master Marksheet / Allocation Order as excluded candidates
  if (orderData && orderData.active && Array.isArray(orderData.excluded_candidates)) {
    orderData.excluded_candidates.forEach((cand) => {
      if (!state.excludedMap[cand.id_str]) {
        state.excludedMap[cand.id_str] = {
          id_str: cand.id_str,
          class: cand.class || "",
          num: cand.num || 0,
          name: cand.name || "",
          chi_name: cand.chi_name || "",
          reason: cand.reason || "Absent from Marksheet / Order",
          // A missing mark is not an agreed exclusion in the annual cycle.
          excluded: !state.cohort?.scheduled,
        };
      }
    });
  }

  renderOrderMeta({ preserveFormulaOpen });
  renderRepeatersUI();
  renderSubjectsConfigTable();
  updateCapacitySummary();
  updateHeaderStatus();
}

function renderStage1FormulaEditor({ preserveOpen = false } = {}) {
  const canEdit = Boolean(state.orderRawFile || (state.order && state.order.order_source_id));
  renderFormulaEditor({
    scope: "s1",
    disclosureEl: $("orderFormulaDisclosure"),
    statusEl: $("orderFormulaStatus"),
    bodyEl: $("orderFormulaBody"),
    order: state.order,
    draft: state.orderFormulaDraft,
    canEdit,
    offSubjects: getStage1OffSubjectsSet(),
    preserveOpen,
    onApply: handleApplyStage1Formulas,
    onReset: handleResetStage1Formulas,
  });
}

async function handleApplyStage1Formulas(formulaOverrides, tieBreaker) {
  if (!state.cohort || !state.order) return;
  const source = state.orderRawFile;
  const sourceId = state.order.order_source_id;
  if (!source && !sourceId) return;

  state.orderFormulaDraft.busy = true;
  state.orderFormulaDraft.error = "";
  state.orderFormulaDraft.errorSubject = "";
  renderStage1FormulaEditor({ preserveOpen: true });

  try {
    const payload = {
      filename: (source && source.filename) || state.order.filename || "marksheet.xlsx",
      students: state.cohort.students,
      subjects: state.cohort.subjects,
      format_hint: $("orderFormatSelect").value,
      value_type: $("orderValueTypeSelect").value,
      formula_overrides: formulaOverrides,
      tie_breaker: tieBreaker,
    };
    if (source && source.base64) payload.content_base64 = source.base64;
    else if (source && source.text !== undefined) payload.text = source.text;
    else if (sourceId) payload.order_source_id = sourceId;

    const data = await apiJson("/api/parse-order", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.orderFormulaDraft.busy = false;
    applyOrder(data, { preserveFormulaOpen: true, markStale: true });
    const disc = $("orderFormulaDisclosure");
    if (disc) disc.open = true;
  } catch (err) {
    state.orderFormulaDraft.busy = false;
    const msg = err && err.message ? err.message : "Invalid formula.";
    state.orderFormulaDraft.error = msg;
    state.orderFormulaDraft.errorSubject = extractFormulaErrorSubject(
      msg,
      (state.order.formula_rules || []).map((r) => r.subject)
    );
    renderStage1FormulaEditor({ preserveOpen: true });
    const disc = $("orderFormulaDisclosure");
    if (disc) disc.open = true;
  }
}

async function handleResetStage1Formulas() {
  if (!state.order) return;
  const defTb = String(state.order.default_tie_breaker || "none");
  if (state.order.is_customized) {
    await handleApplyStage1Formulas({}, defTb);
    return;
  }
  const defaults = state.order.default_formulas || {};
  const next = {};
  for (const r of state.order.formula_rules || []) {
    next[r.subject] = String(defaults[r.subject] ?? "");
  }
  state.orderFormulaDraft.formulas = next;
  state.orderFormulaDraft.tieBreaker = defTb;
  state.orderFormulaDraft.error = "";
  state.orderFormulaDraft.errorSubject = "";
  renderStage1FormulaEditor({ preserveOpen: true });
}

function renderOrderMeta({ preserveFormulaOpen = false } = {}) {
  const el = $("orderMeta");
  const clearBtn = $("btnClearOrder");

  if (!state.order || !state.order.active) {
    el.innerHTML = officialCohort()
      ? '<span class="tag tag--backup">Required for July</span>'
      : '<span class="tag">Preferences only</span>';
    clearBtn.disabled = true;
    renderStage1FormulaEditor({ preserveOpen: false });
    return;
  }

  clearBtn.disabled = false;
  const fmtNames = {
    master_marksheet: "Master Marksheet",
    matrix_rank: "Ranks",
    matrix_mark: "Marks",
    ordered_lists: "Ordered lists",
    blank: "Blank",
  };
  const fmtLabel = fmtNames[state.order.detected_format] || state.order.detected_format;
  const totalStu = state.cohort ? state.cohort.total_students : 0;
  const matchedPerSubj = state.order.matched_per_subject || {};
  const subjTooltip = Object.entries(matchedPerSubj)
    .map(([s, cnt]) => `${s}: ${cnt}`)
    .join(", ");

  let html = `
    <span class="tag tag--accent">${escapeHtml(state.order.filename || "Pasted order")}</span>
    <span class="tag">${escapeHtml(fmtLabel)}</span>
    <span class="tag" title="${escapeHtml(subjTooltip)}">${state.order.total_matched_students}/${totalStu} matched</span>
  `;
  if (state.order.missing_from_order_ids && state.order.missing_from_order_ids.length > 0) {
    html += `<span class="tag tag--backup" title="Flagged under Repeaters & exclusions">${state.order.missing_from_order_ids.length} absent</span>`;
  }
  if (state.order.detected_format === "master_marksheet") {
    if (state.order.is_customized) {
      html += `<span class="tag tag--accent">Custom formulas</span>`;
    }
    const tb = state.order.tie_breaker;
    if (tb && tb !== "none") {
      html += `<span class="tag">Tie-break: ${escapeHtml(tb)}</span>`;
    }
  } else if (state.order.has_overall_fallback) {
    html += `<span class="tag">Overall fallback</span>`;
  }
  if (state.order.unmatched_id_count > 0) {
    const preview = (state.order.unmatched_ids || []).slice(0, 5).join(", ");
    html += `<span class="tag tag--error" title="${escapeHtml(preview)}">${state.order.unmatched_id_count} extra IDs</span>`;
  }
  el.innerHTML = html;

  renderStage1FormulaEditor({ preserveOpen: preserveFormulaOpen });
  updateR1CohortBanner();
}

// ---------------------------------------------------------------------------
// Repeaters & Cohort Adjustments (F3 Excluded / F4 Priority Entrants)
// ---------------------------------------------------------------------------

function renderRepeatersUI() {
  $("s1RepeatersEmpty").hidden = Boolean(state.cohort);
  $("s1RepeatersGrid").hidden = !state.cohort;
  if (!state.cohort) {
    $("s1AdjustmentCount").textContent = "";
    $("repeatersSummaryBadges").replaceChildren();
    return;
  }
  const part = getActiveParticipants();

  // Badges on summary bar & column headers
  const exclCnt = part.excludedIds.length;
  const f4Cnt = state.f4Repeaters.length;
  const total = exclCnt + f4Cnt;
  $("s1AdjustmentCount").textContent = total ? ` (${total})` : "";
  $("excludedCountBadge").textContent = String(exclCnt);
  $("f4CountBadge").textContent = String(f4Cnt);
  const badges = [];
  if (exclCnt > 0) badges.push(`<span class="tag tag--error">${exclCnt} excluded</span>`);
  if (f4Cnt > 0) badges.push(`<span class="tag tag--accent">${f4Cnt} F4 priority</span>`);
  $("repeatersSummaryBadges").innerHTML = badges.join("");

  renderExcludedChecklist();
  renderExcludeStudentPicker();
  renderF4RanksGrid();
  renderF4Table();
  renderOrderPriorityHint();
  renderChoicesPreview();
  renderPortalRosterControls();
}

function renderExcludedChecklist() {
  const el = $("excludedChecklist");
  const entries = Object.values(state.excludedMap);
  if (!entries.length) {
    el.innerHTML = `<span class="merit-note">None flagged.</span>`;
    return;
  }
  el.innerHTML = entries
    .map(
      (item) => `
        <div class="excluded-item">
          <label>
            <input type="checkbox" data-excl-id="${escapeHtml(item.id_str)}" ${item.excluded ? "checked" : ""}>
            <span><strong>${escapeHtml(item.class)} #${item.num}</strong> (${escapeHtml(item.id_str)}) ${escapeHtml(item.name)} ${escapeHtml(item.chi_name || "")}</span>
          </label>
          <span class="tag">${escapeHtml(item.reason || "Excluded")}</span>
        </div>
      `
    )
    .join("");

  el.querySelectorAll("input[data-excl-id]").forEach((cb) => {
    cb.addEventListener("change", () => {
      const id = cb.dataset.exclId;
      if (state.excludedMap[id]) {
        state.excludedMap[id].excluded = cb.checked;
      }
      if (state.results) setStage1ResultsStale(true);
      renderRepeatersUI();
      renderSubjectsConfigTable();
      updateCapacitySummary();
      updateHeaderStatus();
    });
  });
}

function renderExcludeStudentPicker() {
  const sel = $("excludeStudentSelect");
  if (!state.cohort) return;
  const q = ($("excludeSearchInput").value || "").trim().toLowerCase();
  const f4Ids = new Set(state.f4Repeaters.map((r) => r.id_str));
  const candidates = (state.cohort.students || []).filter((st) => {
    if (f4Ids.has(st.id_str)) return false;
    if (state.excludedMap[st.id_str] && state.excludedMap[st.id_str].excluded) return false;
    if (!q) return true;
    const hay = `${st.class} #${st.num} ${st.id_str} ${st.name} ${st.chi_name || ""}`.toLowerCase();
    return hay.includes(q);
  });
  if (!candidates.length) {
    sel.innerHTML = `<option value="">No matching students</option>`;
    return;
  }
  sel.innerHTML = candidates
    .map(
      (st) =>
        `<option value="${escapeHtml(st.id_str)}">${escapeHtml(`${st.class} #${st.num} (${st.id_str}) ${st.name}${st.chi_name ? " " + st.chi_name : ""}`)}</option>`
    )
    .join("");
}

function handleAddExcludedStudent() {
  if (!state.cohort) return;
  const sid = $("excludeStudentSelect").value;
  if (!sid) return;
  const st = (state.cohort.students || []).find((s) => s.id_str === sid);
  if (!st) return;
  const reason = $("excludeReasonInput").value.trim() || "F3 Repeater / Leaving";
  state.excludedMap[sid] = {
    id_str: st.id_str,
    class: st.class,
    num: st.num,
    name: st.name,
    chi_name: st.chi_name || "",
    reason,
    excluded: true,
  };
  if (state.results) setStage1ResultsStale(true);
  renderRepeatersUI();
  renderSubjectsConfigTable();
  updateCapacitySummary();
  updateHeaderStatus();
}

function getF4PrimaryCount() {
  const k = Math.max(1, (state.blockNames && state.blockNames.length) || 3);
  const ext3Raw = ($("f4Ext3Input") ? $("f4Ext3Input").value : "").trim();
  const ext3Items = ext3Raw
    ? ext3Raw
        .split(/[,;]+/)
        .map((x) => x.trim())
        .filter((x) => x && !/^none$/i.test(x))
    : [];
  const offered = getStage1OfferedSubjects();
  const rawPrimary = Math.max(1, k - ext3Items.length);
  const primaryCount = offered && offered.length > 0 ? Math.min(rawPrimary, offered.length) : rawPrimary;
  return {
    primaryCount,
    ext3Items,
  };
}

function snapshotF4DraftOrderFromGrid() {
  if (!state.cohort) return;
  const grid = $("f4RanksGrid");
  if (!grid) return;
  const subjs = state.cohort.subjects || [];
  const entries = [];
  grid.querySelectorAll("input[data-f4-subj-idx]").forEach((inp) => {
    const idx = Number(inp.dataset.f4SubjIdx);
    const subj = subjs[idx];
    if (!subj) return;
    const rv = parseInt(inp.value, 10);
    if (Number.isInteger(rv) && rv >= 1) {
      entries.push({ subject: subj, rank: rv });
    }
  });
  if (entries.length > 0) {
    state.f4DraftOrder = buildFullF4Order(subjs, state.f4DraftOrder, entries);
  }
}

function updateF4RankHighlights() {
  const grid = $("f4RanksGrid");
  if (!grid) return;
  const { primaryCount, ext3Items } = getF4PrimaryCount();
  const label = $("f4RanksLabel");
  if (label) {
    label.textContent = ext3Items.length
      ? `Subject ranks (Top ${primaryCount} + ${ext3Items.join(", ")})`
      : `Subject ranks (Top ${primaryCount} highlighted)`;
  }
  grid.querySelectorAll(".f4-rank-cell").forEach((cell) => {
    const inp = cell.querySelector("input[data-f4-subj-idx]");
    const rv = inp ? parseInt(inp.value, 10) : NaN;
    const isPrimary = Number.isInteger(rv) && rv >= 1 && rv <= primaryCount;
    cell.classList.toggle("f4-rank-cell--primary", isPrimary);
    cell.dataset.tier = isPrimary ? "primary" : "reserve";
  });
}

function renderF4RanksGrid(presetRanks = null) {
  if (!state.cohort) return;
  const grid = $("f4RanksGrid");
  const subjs = state.cohort.subjects || [];
  const offered = getStage1OfferedSubjects() || subjs;
  const offeredSet = new Set(offered);

  if (Array.isArray(presetRanks) && presetRanks.length === subjs.length) {
    const entries = subjs.map((s, idx) => ({
      subject: s,
      rank: Number.isFinite(Number(presetRanks[idx])) ? Number(presetRanks[idx]) : idx + 1,
    }));
    state.f4DraftOrder = buildFullF4Order(subjs, subjs, entries);
  } else {
    snapshotF4DraftOrderFromGrid();
    state.f4DraftOrder = buildFullF4Order(subjs, state.f4DraftOrder, []);
  }

  if (offered.length === 0) {
    grid.innerHTML = `<span class="merit-note">No offered subjects.</span>`;
    updateF4RankHighlights();
    return;
  }

  const visibleRanks = computeVisibleF4Ranks(subjs, offered, state.f4DraftOrder);
  grid.innerHTML = subjs
    .map((s, idx) => {
      if (!offeredSet.has(s)) return "";
      const val = visibleRanks.get(s) ?? 1;
      return `
        <label class="f4-rank-cell">
          <span>${escapeHtml(s)}</span>
          <input type="number" class="input input--num" min="1" max="${offered.length}" value="${val}"
            aria-label="F4 repeater rank for ${escapeHtml(s)}" data-f4-subj-idx="${idx}" data-f4-subj-name="${escapeHtml(s)}">
        </label>
      `;
    })
    .join("");
  grid.querySelectorAll("input[data-f4-subj-idx]").forEach((inp) => {
    inp.addEventListener("input", () => {
      updateF4RankHighlights();
    });
    inp.addEventListener("change", () => {
      snapshotF4DraftOrderFromGrid();
      updateF4RankHighlights();
    });
  });
  updateF4RankHighlights();
}

function renderOrderPriorityHint() {
  const hintBox = $("orderPriorityHint");
  const bodyEl = $("orderPriorityHintBody");
  const btnsEl = $("orderPriorityPrefillBtns");
  const entrants = (state.order && state.order.detected_priority_entrants) || [];
  const f4Ids = new Set(state.f4Repeaters.map((r) => r.id_str.toLowerCase()));
  const missingEntrants = entrants.filter((p) => !p.in_choices && !f4Ids.has(String(p.id_str).toLowerCase()));
  if (!missingEntrants.length) {
    hintBox.hidden = true;
    return;
  }
  hintBox.hidden = false;
  bodyEl.textContent = `${missingEntrants.length} priority row(s) not yet in choices file.`;
  btnsEl.innerHTML = missingEntrants
    .map(
      (p, idx) =>
        `<button type="button" class="btn btn--sm" data-prefill-prio="${idx}">Prefill #${p.priority_rank} ${escapeHtml(p.class || "")} ${escapeHtml(p.id_str)} ${escapeHtml(p.name || "")}</button>`
    )
    .join("");
  btnsEl.querySelectorAll("button[data-prefill-prio]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = missingEntrants[Number(btn.dataset.prefillPrio)];
      if (!p) return;
      $("f4IdInput").value = p.id_str || "";
      $("f4ClassInput").value = p.class || "4H";
      $("f4NumInput").value = String(p.num || 1);
      $("f4NameInput").value = p.name || "";
      $("f4BuilderHelper").textContent = `Prefilled #${p.priority_rank} (${p.id_str}); set subject ranks and click Add F4 repeater.`;
    });
  });
}

function cancelF4Edit() {
  state.editingF4Id = null;
  $("btnAddF4Repeater").textContent = "Add F4 repeater";
  $("btnCancelF4Edit").hidden = true;
  $("f4IdInput").value = "";
  $("f4ClassInput").value = "4H";
  $("f4NumInput").value = String(state.f4Repeaters.length + 1);
  $("f4NameInput").value = "";
  $("f4ChiNameInput").value = "";
  $("f4Ext3Input").value = "";
  $("f4Ext4Input").value = "";
  if ($("f4MathModuleSelect")) $("f4MathModuleSelect").value = "";
  if (state.cohort) {
    renderF4RanksGrid(state.cohort.subjects.map((_, i) => i + 1));
  }
}

function handleSaveF4Repeater() {
  if (!state.cohort) return;
  const helper = $("f4BuilderHelper");
  helper.classList.remove("field__helper--error");
  helper.textContent = "";

  const subjs = state.cohort.subjects || [];
  const offered = getStage1OfferedSubjects() || subjs;
  if (offered.length === 0) {
    helper.classList.add("field__helper--error");
    helper.textContent = "Enable at least one offered subject before adding an F4 repeater.";
    return;
  }
  const clsVal = $("f4ClassInput").value.trim() || "4H";
  const numVal = Math.max(1, parseInt($("f4NumInput").value, 10) || 1);
  const idStr = $("f4IdInput").value.trim() || `${clsVal}-${String(numVal).padStart(2, "0")}`;
  const editing = state.editingF4Id !== null;
  const editIndex = state.f4Repeaters.findIndex(rep => rep.id_str === state.editingF4Id);
  if (editing && editIndex < 0) {
    cancelF4Edit();
    helper.textContent = "This student was removed. Select a repeater to edit.";
    return;
  }
  if (state.f4Repeaters.some((rep, i) => i !== editIndex && rep.id_str === idStr)
      || (idStr !== state.editingF4Id && state.cohort.students.some(st => st.id_str === idStr))) {
    helper.classList.add("field__helper--error");
    helper.textContent = `Student ID ${idStr} already exists. Edit that student or use a different ID.`;
    $("f4IdInput").focus();
    return;
  }
  const nameVal = $("f4NameInput").value.trim() || `F4 Repeater ${idStr}`;
  const chiVal = $("f4ChiNameInput").value.trim();
  const ext3Raw = $("f4Ext3Input").value.trim();
  const ext4Raw = $("f4Ext4Input").value.trim();
  const ext3 = ext3Raw ? ext3Raw.split(/[,;]+/).map((x) => x.trim()).filter(Boolean) : [];
  const ext4 = ext4Raw ? ext4Raw.split(/[,;]+/).map((x) => x.trim()).filter(Boolean) : [];
  if (ext3.some(isDefaultZeroClassSubject) || ext4.some(isDefaultZeroClassSubject)) {
    helper.classList.add("field__helper--error");
    helper.textContent = "Visual Arts is no longer available. Choose another external elective.";
    $(ext3.some(isDefaultZeroClassSubject) ? "f4Ext3Input" : "f4Ext4Input").focus();
    return;
  }
  const f4Math = $("f4MathModuleSelect")
    ? normalizeMathChoiceClient($("f4MathModuleSelect").value)
    : "";

  const activeEntries = [];
  const rawByIdx = new Map();
  let badRank = null;
  $("f4RanksGrid")
    .querySelectorAll("input[data-f4-subj-idx]")
    .forEach((inp) => {
      const idx = Number(inp.dataset.f4SubjIdx);
      const rv = Number(inp.value);
      if (!Number.isInteger(rv) || rv < 1 || rv > offered.length) badRank ||= inp;
      const clamped = Math.min(Math.max(rv || offered.length, 1), offered.length);
      rawByIdx.set(idx, clamped);
      activeEntries.push({ subject: subjs[idx], rank: clamped });
    });
  if (badRank || activeEntries.length !== offered.length) {
    helper.classList.add("field__helper--error");
    helper.textContent = `Enter ranks 1 to ${offered.length} for every offered subject.`;
    badRank?.focus();
    return;
  }

  let ranks;
  const distinctActive = new Set(activeEntries.map((e) => e.rank)).size === offered.length;
  if (distinctActive) {
    const fullOrder = buildFullF4Order(subjs, state.f4DraftOrder, activeEntries);
    const posMap = new Map(fullOrder.map((s, i) => [s, i + 1]));
    ranks = subjs.map((s) => posMap.get(s) || subjs.length);
  } else {
    let tailRank = offered.length + 1;
    ranks = subjs.map((_, idx) => (rawByIdx.has(idx) ? rawByIdx.get(idx) : tailRank++));
  }

  const entry = {
    id: /^\d+$/.test(idStr) ? Number(idStr) : idStr,
    id_str: idStr,
    class: clsVal,
    num: numVal,
    name: nameVal,
    chi_name: chiVal,
    ranks,
    external_3rd: ext3,
    external_4th: ext4,
    math_module: f4Math,
    math_module_choice: f4Math,
    in_school_electives: null,
    excluded: false,
    priority_tier: 1,
    is_f4_repeater: true,
    priority_rank: editing ? editIndex + 1 : state.f4Repeaters.length + 1,
  };

  if (editing) {
    state.f4Repeaters[editIndex] = entry;
    helper.textContent = `Updated F4 repeater ${idStr}.`;
  } else {
    state.f4Repeaters.push(entry);
    helper.textContent = `Added ${clsVal} ${nameVal} (${idStr}) at top priority #${state.f4Repeaters.length}.`;
  }
  cancelF4Edit();
  if (state.results) setStage1ResultsStale(true);
  renderRepeatersUI();
  renderSubjectsConfigTable();
  updateCapacitySummary();
  updateHeaderStatus();
  if (editing) document.querySelector(`[data-edit-f4="${editIndex}"]`)?.focus();
}

function renderF4Table() {
  const wrap = $("f4TableWrap");
  const tbody = $("f4TableBody");
  if (!state.cohort || !state.f4Repeaters.length) {
    wrap.hidden = true;
    tbody.innerHTML = "";
    return;
  }
  wrap.hidden = false;
  const subjs = state.cohort.subjects || [];
  const offered = getStage1OfferedSubjects() || subjs;
  const offeredSet = new Set(offered);
  tbody.innerHTML = state.f4Repeaters
    .map((rep, idx) => {
      const top3 = subjs
        .map((s, si) => ({ s, r: rep.ranks[si] }))
        .filter((x) => offeredSet.has(x.s))
        .sort((a, b) => a.r - b.r)
        .slice(0, 3)
        .map((x, rankIdx) => `${rankIdx + 1}.${x.s}`)
        .join(", ");
      const extParts = [
        ...(rep.external_3rd || []).map((x) => `${x} (3rd)`),
        ...(rep.external_4th || []).map((x) => `${x} (4th)`),
      ].join(", ");
      const f4MathShort = formatMathChoiceShort(rep.math_module_choice || rep.math_module);
      return `
        <tr>
          <td class="num"><span class="tag tag--accent">#${idx + 1}</span></td>
          <td>
            <div class="subj-name">${escapeHtml(rep.class)} #${rep.num} ${escapeHtml(rep.name)}</div>
            <div class="merit-note">${escapeHtml(rep.id_str)} ${escapeHtml(rep.chi_name || "")}</div>
          </td>
          <td class="s2-slots-mono">${escapeHtml(top3)}</td>
          <td>${extParts ? `<span class="tag">${escapeHtml(extParts)}</span>` : "—"}</td>
          <td>${f4MathShort ? `<span class="tag">${escapeHtml(f4MathShort)}</span>` : "—"}</td>
          <td>
            <div class="s2-actions-cell">
              <button type="button" class="btn btn--sm" data-edit-f4="${idx}">Edit</button>
              <button type="button" class="btn btn--sm btn--ghost" data-remove-f4="${idx}">Remove</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("button[data-edit-f4]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.editF4);
      const rep = state.f4Repeaters[idx];
      if (!rep) return;
      state.editingF4Id = rep.id_str;
      $("f4IdInput").value = rep.id_str;
      $("f4ClassInput").value = rep.class;
      $("f4NumInput").value = String(rep.num);
      $("f4NameInput").value = rep.name;
      $("f4ChiNameInput").value = rep.chi_name || "";
      $("f4Ext3Input").value = (rep.external_3rd || []).join(", ");
      if ($("f4MathModuleSelect")) {
        $("f4MathModuleSelect").value = normalizeMathChoiceClient(rep.math_module_choice || rep.math_module);
      }
      $("f4Ext4Input").value = (rep.external_4th || []).join(", ");
      renderF4RanksGrid(rep.ranks);
      $("btnAddF4Repeater").textContent = "Update F4 repeater";
      $("btnCancelF4Edit").hidden = false;
      $("f4IdInput").focus();
    });
  });

  tbody.querySelectorAll("button[data-remove-f4]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.removeF4);
      const [removed] = state.f4Repeaters.splice(idx, 1);
      state.f4Repeaters.forEach((r, i) => {
        r.priority_rank = i + 1;
      });
      if (state.editingF4Id === removed.id_str) cancelF4Edit();
      if (state.results) setStage1ResultsStale(true);
      renderRepeatersUI();
      renderSubjectsConfigTable();
      updateCapacitySummary();
      updateHeaderStatus();
    });
  });
}

async function handleF4FileUpload(file) {
  if (!state.cohort) {
    showAlert("Load student choices first", "Upload student subject choices before importing F4 repeaters.");
    return;
  }
  const cohort = state.cohort;
  const previous = JSON.stringify(state.f4Repeaters);
  clearAlert();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/parse-repeaters", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        content_base64: b64,
        subjects: state.cohort.subjects,
      }),
    });
    if (cohort !== state.cohort || previous !== JSON.stringify(state.f4Repeaters)) {
      throw new Error("The student list changed during import. Check the list and try again.");
    }
    const byId = new Map(state.f4Repeaters.map((r, i) => [r.id_str, i]));
    const imported = new Set();
    for (const rep of data.repeaters || []) {
      if (imported.has(rep.id_str)) throw new Error(`Duplicate F4 student ID ${rep.id_str}.`);
      if (!byId.has(rep.id_str) && cohort.students.some(st => st.id_str === rep.id_str)) {
        throw new Error(`Student ID ${rep.id_str} already belongs to the cohort. Check the repeater file.`);
      }
      imported.add(rep.id_str);
    }
    cancelF4Edit();
    (data.repeaters || []).forEach((rep) => {
      if (byId.has(rep.id_str)) {
        state.f4Repeaters[byId.get(rep.id_str)] = rep;
      } else {
        byId.set(rep.id_str, state.f4Repeaters.length);
        state.f4Repeaters.push(rep);
      }
    });
    state.f4Repeaters.forEach((r, i) => {
      r.priority_rank = i + 1;
    });
    $("f4BuilderHelper").textContent = `Imported ${data.count} F4 repeater(s) from ${file.name}.`;
    if (state.results) setStage1ResultsStale(true);
    renderRepeatersUI();
    renderSubjectsConfigTable();
    updateCapacitySummary();
    updateHeaderStatus();
  } catch (err) {
    showAlert("Could not parse F4 repeaters file", err.message);
  }
}

async function handleChoicesUpload(file) {
  clearAlert();
  try {
    const b64 = await readFileAsBase64(file);
    try {
      const data = await apiJson("/api/parse", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: b64 }),
      });
      applyCohort(data);
    } catch (parseErr) {
      if (parseErr && parseErr.status === 400) {
        try {
          const rosterData = await apiJson("/api/portal/parse-roster", {
            method: "POST",
            body: JSON.stringify({ filename: file.name, content_base64: b64 }),
          });
          applyCohort(rosterData);
          return;
        } catch (_) {
          // Fall through to report original choices parse error
        }
      }
      throw parseErr;
    }
  } catch (err) {
    showAlert("Could not parse student choices file", err.message);
  }
}

async function parseOrderFromSource(source, { resetFormulas = true } = {}) {
  if (!state.cohort || isCohortRosterOnly(state.cohort)) {
    showAlert("Load ranked student choices first", "Upload a student choices file (with ranks) or load the sample cohort before applying an allocation order.");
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
    if (
      !resetFormulas
      && state.order
      && state.order.detected_format === "master_marksheet"
      && state.order.is_customized
      && (payload.format_hint === "auto" || payload.format_hint === "master_marksheet")
    ) {
      const { overrides, tieBreaker } = buildFormulaOverridesPayload(state.order, state.orderFormulaDraft);
      payload.formula_overrides = overrides;
      payload.tie_breaker = tieBreaker;
    }

    const data = await apiJson("/api/parse-order", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.orderRawFile = source;
    if (resetFormulas) {
      state.orderFormulaDraft = createEmptyFormulaDraft();
    }
    applyOrder(data, { preserveFormulaOpen: !resetFormulas, markStale: Boolean(state.results) });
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
    if (!applyCohort(data.cohort, { sample: true })) return false;
    if (data.order && data.order.active) {
      $("orderFormatSelect").value = "matrix";
      $("orderValueTypeSelect").value = "mark";
      applyOrder(data.order);
    }
    if (state.activeStage === "stage-1") selectCollectionTab("btnReviewDemand", true);
    return true;
  } catch (err) {
    showAlert("Could not load sample cohort", err.message);
  }
}

// ---------------------------------------------------------------------------
// Configuration table & block controls
// ---------------------------------------------------------------------------

function setOfferingColumns(columns) {
  const table = $("subjectsConfigBody").closest("table");
  table.dataset.columns = columns;
  table.parentElement.scrollLeft = 0;
  $("offeringColumns").querySelectorAll("button").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.columns === columns));
  });
}

function renderBlockNameInputs() {
  const row = $("blockNamesRow");
  row.innerHTML = state.blockNames
    .map(
      (bn, idx) =>
        `<input type="text" class="input block-name-input" data-block-idx="${idx}" value="${escapeHtml(bn)}" aria-label="Block ${idx + 1} name" maxlength="8">`
    )
    .join("");
  row.querySelectorAll("input").forEach((inp) => {
    inp.addEventListener("change", () => { inp.value = state.blockNames[Number(inp.dataset.blockIdx)]; });
    inp.addEventListener("input", () => {
      inp.setCustomValidity("");
      const i = Number(inp.dataset.blockIdx);
      const nextName = inp.value.trim() || `X${i + 1}`;
      if (state.blockNames[i] !== nextName) {
        state.blockNames[i] = nextName;
        if (state.results) setStage1ResultsStale(true);
      }
      renderSubjectsConfigTable();
    });
  });
}

function handleBlockCountChange() {
  const n = Number($("blockCountSelect").value);
  const previousCount = state.blockNames.length;
  const nextNames = [];
  for (let i = 0; i < n; i++) {
    nextNames.push(state.blockNames[i] || `X${i + 1}`);
  }
  state.blockNames = nextNames;
  state.subjectsConfig = state.subjectsConfig.map((sc) => ({
    ...sc,
    allowed_blocks: Array.from({ length: n }, (_, i) => i)
      .filter((i) => i >= previousCount || sc.allowed_blocks.includes(i)),
  }));
  state.offeringsCustomized = true;
  renderBlockNameInputs();
  renderSubjectsConfigTable();
  renderChoicesPreview();
  updateScoringTargetLabels();
  renderCustomWeightsBand();
  updateCapacitySummary();
  updateF4RankHighlights();
  if (state.results) setStage1ResultsStale(true);
}

function baselineMathCap(which) {
  const b = state.stage2.baseline;
  const key = which + "_cap";
  return parseMathCapInput(b?.[key] ?? b?.math_summary?.[key], state[which + "Cap"]);
}

// Appeal overrides belong to the loaded baseline, including when it came from a workbook.
function setFinalMathCap(which, rawVal) {
  const value = parseMathCapInput(rawVal, baselineMathCap(which));
  state.stage2[which + "Cap"] = value;
  $("s2" + which.toUpperCase() + "CapInput").value = String(value);
  if (state.stage2.baseline) {
    renderS2SelectedStudentDetails();
    refreshResultValidity();
  }
}

function setMathCapSynced(which, rawVal) {
  const value = parseMathCapInput(rawVal);
  const key = which + "Cap";
  const id = which.toUpperCase() + "CapInput";
  state[key] = value;
  $(which + "CapInput").value = String(value);
  $("r1Quick" + id).value = String(value);
  $("portal" + id).value = String(value);
  if (!state.stage2.baseline) setFinalMathCap(which, value);
  if (state.results) setStage1ResultsStale(true);
  renderS1OfferingsSummaryMeta();
  renderS1DemandSummary();
  renderR1OfferingsBar();
}

function resetNotices() {
  for (const id of ["portalAnnouncementInput", "s3AnnouncementInput", "s5AnnouncementInput"]) $(id).value = "";
  state.portal.noticeKey = "";
}

function showNoticeForPhase(data) {
  const cfg = data.config;
  if (!cfg) return;
  const phase = data.stage === "form_c" ? "allocated" : data.stage;
  const key = [state.portal.target, cfg.schoolYear, phase].join("/");
  if (state.portal.noticeKey === key) return;
  resetNotices();
  state.portal.noticeKey = key;
  const notice = !cfg.announcementPhase || cfg.announcementPhase === phase ? cfg.announcement || "" : "";
  $("portalAnnouncementInput").value = notice;
  if (phase === "completed") $("s5AnnouncementInput").value = notice;
}

function dialogChoice(dialog) {
  return new Promise(resolve => {
    dialog.returnValue = "cancel";
    dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true });
    dialog.showModal();
  });
}

async function reviewPublication(result, title, notice, target) {
  const status = await portalApiPost("/api/portal/status", {});
  if (target !== state.portal.target) throw new Error("The portal changed. Review the destination again.");
  renderPortalStatus(status, target);
  const cfg = status.config || {};
  const students = result.students || [];
  const idOf = s => String(s.id_str || s.studentId || s.id);
  const roster = new Map(Object.entries(status.roster_classes || {}));
  const excluded = new Set((result.excluded_students || []).map(idOf));
  const ids = new Set(students.map(idOf));
  const missing = [];
  const groups = new Map();
  function group(name) {
    const key = name || "Unassigned";
    if (!groups.has(key)) groups.set(key, { ready: 0, missing: 0, excluded: 0 });
    return groups.get(key);
  }
  for (const [id, cls] of roster) {
    if (!ids.has(id) && !excluded.has(id)) {
      missing.push(id);
      group(cls).missing++;
    }
  }
  for (const row of result.excluded_students || []) group(roster.get(idOf(row)) || row.class).excluded++;
  for (const row of students) group(roster.get(idOf(row)) || row.class).ready++;
  const destination = target === "firebase" ? "Live portal" : "Local simulator";
  $("reviewTitle").textContent = title;
  $("reviewContext").textContent = [destination, cfg.schoolYear || $("portalYearInput").value,
    result.scenario_label || result.label || result.filename, studentCount(students.length)].filter(Boolean).join(" · ");
  $("reviewCoverage").innerHTML = `<table class="data-table"><thead><tr><th>Class</th>
    <th class="num">Results</th><th class="num">Excluded</th><th class="num">Missing</th></tr></thead>
    <tbody>${[...groups].sort(([a], [b]) => a.localeCompare(b)).map(([cls, g]) =>
      `<tr><td>${escapeHtml(cls)}</td><td class="num">${g.ready}</td><td class="num">${g.excluded}</td><td class="num">${g.missing}</td></tr>`).join("")}</tbody></table>`;
  const problem = missing.length ? `Publication blocked. Missing results for ${studentCount(missing.length)} (${missing.slice(0, 8).join(", ")}). Check the roster and regenerate.`
    : !ids.size || ids.size !== students.length ? "Each student must have exactly one result."
    : roster.size !== status.total_roster || (cfg.mockOpens && !roster.size) ? "Refresh the portal roster before publishing."
    : "";
  $("reviewProblem").textContent = problem;
  $("reviewNotice").value = notice;
  $("confirmRelease").disabled = Boolean(problem);
  $("confirmRelease").textContent = target === "firebase" ? "Publish to students" : "Publish in simulator";
  if (await dialogChoice($("releaseReview")) !== "publish" || problem) return null;
  if (target !== state.portal.target) throw new Error("The portal changed. Review the destination again.");
  return $("reviewNotice").value.trim();
}

function syncGlobalBlockRuleButtons() {
  const spreadBtn = $("btnLayoutSpread");
  const flexBtn = $("btnLayoutFlexible");
  if (!spreadBtn || !flexBtn) return;
  const active = (state.subjectsConfig || []).filter((sc) => Number(sc.max_classes) > 0);
  const allFlexible = active.length > 0 && active.every((sc) => sc.block_rule === "any");
  const allSpread = active.length === 0 || active.every((sc) => sc.block_rule !== "any");
  spreadBtn.setAttribute("aria-pressed", String(allSpread));
  flexBtn.setAttribute("aria-pressed", String(allFlexible));
  const blkRange = state.blockNames.length > 1
    ? `${state.blockNames[0]} to ${state.blockNames[state.blockNames.length - 1]}`
    : (state.blockNames[0] || "X1");
  spreadBtn.textContent = `Spread multi-class (${blkRange})`;
}

function renderS1OfferingsSummaryMeta() {
  const el = $("s1OfferingsSummaryMeta");
  if (!el) return;
  const cfgs = state.subjectsConfig || [];
  const minClasses = cfgs.reduce((acc, sc) => acc + sc.min_classes, 0);
  const maxClasses = cfgs.reduce((acc, sc) => acc + sc.max_classes, 0);
  const minSeats = cfgs.reduce((acc, sc) => acc + sc.min_classes * sc.max_class_size, 0);
  const maxSeats = cfgs.reduce((acc, sc) => acc + sc.max_classes * sc.max_class_size, 0);
  const offSubjs = cfgs.filter((sc) => sc.max_classes === 0 && !isDefaultZeroClassSubject(sc.subject)).map((sc) => sc.subject);
  const clsTxt = minClasses === maxClasses ? `${minClasses}` : `${minClasses}–${maxClasses}`;
  const seatTxt = minSeats === maxSeats ? `${minSeats}` : `${minSeats}–${maxSeats}`;
  const tags = [
    `<span class="tag">${clsTxt} classes</span>`,
    `<span class="tag">${seatTxt} seats</span>`,
    `<span class="tag">M1 ${state.m1Cap}, M2 ${state.m2Cap}</span>`,
  ];
  if (offSubjs.length > 0) {
    tags.push(`<span class="tag tag--off">${escapeHtml(offSubjs.join(", "))} off</span>`);
  }
  el.innerHTML = tags.join("");
}

function renderVaReview(container, rows = []) {
  container.hidden = rows.length === 0;
  container.replaceChildren();
  if (container.hidden) return;
  const summary = document.createElement("summary");
  summary.textContent = `Review ${rows.length} saved Visual Arts choice${rows.length === 1 ? "" : "s"}`;
  const hint = document.createElement("p");
  hint.textContent = "Visual Arts is no longer offered. These choices are unchanged. Check with each student before allocating.";
  const list = document.createElement("ul");
  for (const row of rows) {
    const item = document.createElement("li");
    item.textContent = [row.class, row.num && `#${row.num}`, row.name, row.studentId, `External ${row.slot}`]
      .filter(Boolean).join(" · ");
    list.append(item);
  }
  container.append(summary, hint, list);
}

function renderS1DemandSummary() {
  const emptyEl = $("emptyState");
  const contentEl = $("s1DemandContent");
  const btnCont = $("btnContinueStage2");
  const fwdMeta = $("s1ForwardMeta");
  const hasRanked = Boolean(state.cohort && !isCohortRosterOnly(state.cohort) && countRankedStudents(state.cohort) > 0);

  if (emptyEl) emptyEl.hidden = hasRanked;
  if (contentEl) contentEl.hidden = !hasRanked;
  if (btnCont) {
    btnCont.disabled = !hasRanked;
  }
  $("s1NextStep").hidden = !state.cohort;

  if (!hasRanked) {
    const rosterOnly = isCohortRosterOnly(state.cohort);
    $("emptyHeading").textContent = rosterOnly ? "Roster loaded" : "No choices loaded yet";
    $("emptyDesc").textContent = rosterOnly
      ? "Open the student portal to collect ranked choices, or import a preferences file."
      : "Import a preferences file, pull submissions from the Student portal, or load the sample cohort.";
    if (fwdMeta) {
      fwdMeta.textContent = state.cohort && isCohortRosterOnly(state.cohort)
        ? "Pull ranked choices from the student portal to continue"
        : "Load ranked choices to continue";
    }
    return;
  }

  const part = getActiveParticipants();
  const activeStudents = part.activeAll;
  const k = state.blockNames.length;
  let neededSeats = 0;
  let m1First = 0;
  let m2First = 0;
  let m1Bak = 0;
  let m2Bak = 0;
  const ext3Counts = {};
  const ext4Counts = {};
  const vaReview = [];
  let ext3Students = 0;
  let ext4Students = 0;

  for (const st of activeStudents) {
    neededSeats += studentRequiredElectives(st, k);
    const mc = normalizeMathChoiceClient(st.math_module_choice || st.math_module);
    if (mc === "M1") m1First += 1;
    else if (mc === "M2") m2First += 1;
    else if (mc === "M1>M2") {
      m1First += 1;
      m2Bak += 1;
    } else if (mc === "M2>M1") {
      m2First += 1;
      m1Bak += 1;
    }
    const e3 = Array.isArray(st.external_3rd) ? st.external_3rd.filter(Boolean) : [];
    const e4 = Array.isArray(st.external_4th) ? st.external_4th.filter(Boolean) : [];
    for (const [slot, choices] of [["3rd", e3], ["4th", e4]]) {
      if (choices.some(isDefaultZeroClassSubject)) {
        vaReview.push({ ...st, studentId: st.id_str, slot });
      }
    }
    if (e3.length > 0) {
      ext3Students += 1;
      e3.forEach((s) => { ext3Counts[s] = (ext3Counts[s] || 0) + 1; });
    }
    if (e4.length > 0) {
      ext4Students += 1;
      e4.forEach((s) => { ext4Counts[s] = (ext4Counts[s] || 0) + 1; });
    }
  }

  const maxSeats = state.subjectsConfig.reduce((acc, sc) => acc + sc.max_classes * sc.max_class_size, 0);
  const offSubjs = state.subjectsConfig.filter((sc) => sc.max_classes === 0 && !isDefaultZeroClassSubject(sc.subject)).map((sc) => sc.subject);
  renderVaReview($("cohortVaReview"), vaReview);
  const kpiEl = $("s1ChoiceKpiRow");
  if (kpiEl) {
    const seatDetail = maxSeats < neededSeats ? `Short ${neededSeats - maxSeats}` : `${maxSeats - neededSeats} spare`;
    kpiEl.innerHTML = `
      <div class="kpi-item">
        <span class="kpi-item__label">Active students</span>
        <span class="kpi-item__value">${activeStudents.length}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Excluded</span>
        <span class="kpi-item__value">${part.excludedIds.length}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">F4 repeaters</span>
        <span class="kpi-item__value">${part.f4List.length}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Seats needed / cap</span>
        <span class="kpi-item__value">${neededSeats}/${maxSeats}</span>
        <span class="kpi-item__detail">${escapeHtml(seatDetail)}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Unoffered</span>
        <span class="kpi-item__value kpi-item__value--text">${offSubjs.length ? escapeHtml(offSubjs.join(", ")) : "None"}</span>
      </div>
    `;
  }

  const mathBody = $("s1MathDemandBody");
  if (mathBody) {
    const mathRows = [
      { mod: "M1", first: m1First, bak: m1Bak, cap: state.m1Cap },
      { mod: "M2", first: m2First, bak: m2Bak, cap: state.m2Cap },
    ];
    mathBody.innerHTML = mathRows
      .map((r) => {
        let statusHtml = `<span class="tag tag--success">Within cap</span>`;
        if (r.cap === 0) statusHtml = `<span class="tag tag--off">Closed</span>`;
        else if (r.first > r.cap) statusHtml = `<span class="tag tag--backup">+${r.first - r.cap} over cap</span>`;
        else if (r.first === 0 && r.bak === 0) statusHtml = `<span class="tag tag--muted">No requests</span>`;
        return `
          <tr>
            <td class="subj-name">${r.mod}</td>
            <td class="num">${r.first}</td>
            <td class="num">${r.bak}</td>
            <td class="num">${r.cap}</td>
            <td>${statusHtml}</td>
          </tr>
        `;
      })
      .join("");
  }

  const extMeta = $("s1ExternalDemandMeta");
  if (extMeta) {
    const extTags = [];
    if (ext3Students > 0) {
      const detail = Object.entries(ext3Counts).map(([s, n]) => `${s} ${n}`).join(", ");
      extTags.push(`<span class="tag tag--accent">External 3rd: ${ext3Students} (${escapeHtml(detail)})</span>`);
    } else {
      extTags.push(`<span class="tag tag--muted">External 3rd: 0</span>`);
    }
    if (ext4Students > 0) {
      const detail = Object.entries(ext4Counts).map(([s, n]) => `${s} ${n}`).join(", ");
      extTags.push(`<span class="tag">External 4th: ${ext4Students} (${escapeHtml(detail)})</span>`);
    } else {
      extTags.push(`<span class="tag tag--muted">External 4th: 0</span>`);
    }
    extMeta.innerHTML = extTags.join("");
  }

  if (fwdMeta) {
    const srcLabel = state.cohort.portal_pull ? "Student portal" : escapeHtml(state.cohort.filename || "Imported file");
    fwdMeta.innerHTML = `${activeStudents.length} active students ready (${srcLabel})`;
  }
}

function requiredMarksHint() {
  if (!state.order?.active) return officialCohort() ? "Approved July marks or ranks required. Import the priority file above." : "";
  if (!state.cohort?.scheduled && !officialCohort()) return "";
  const subjects = getStage1OfferedSubjects() || [];
  const missing = getActiveParticipants().activeAll.find(st => !st.is_f4_repeater &&
    subjects.some(sub => state.order.order_raw?.[st.id_str]?.[sub] == null));
  return missing ? `Missing marks or ranks for ${missing.id_str}. Check the priority file.` : "";
}

function updateR1CohortBanner() {
  const banner = $("r1NoCohortBanner");
  const hasRanked = Boolean(state.cohort && !isCohortRosterOnly(state.cohort) && countRankedStudents(state.cohort) > 0);
  if (banner) banner.hidden = hasRanked;
  const runBtn = $("btnRunOptimize");
  const marksHint = requiredMarksHint();
  $("priorityHeading").textContent = officialCohort() ? "Approved July marks or ranks (required)" :
    state.cohort?.scheduled ? "Mid-year marks or ranks for January" : "Academic priority (optional)";
  if (runBtn && !state.solving) runBtn.disabled = !hasRanked || Boolean(marksHint);
  const hint = $("r1RunHint");
  if (hint) {
    if (!hasRanked) {
      hint.textContent = "Load rankings in Collect choices first";
    } else {
      const ordTxt = state.order && state.order.active ? "Marksheet active" : "Preferences only";
      const part = getActiveParticipants();
      hint.textContent = `${studentCount(part.activeAll.length)} · ${marksHint || ordTxt}`;
    }
  }
}

function renderR1OfferingsBar() {
  const chipsEl = $("r1OfferingsChips");
  const totalsEl = $("r1OfferingsTotals");
  const gridEl = $("r1QuickSubjectsGrid");
  if (!chipsEl) return;

  const cfgs = state.subjectsConfig || [];
  const minClasses = cfgs.reduce((acc, sc) => acc + sc.min_classes, 0);
  const maxClasses = cfgs.reduce((acc, sc) => acc + sc.max_classes, 0);
  const minSeats = cfgs.reduce((acc, sc) => acc + sc.min_classes * sc.max_class_size, 0);
  const maxSeats = cfgs.reduce((acc, sc) => acc + sc.max_classes * sc.max_class_size, 0);
  if (totalsEl) {
    const cStr = minClasses === maxClasses ? `${minClasses}` : `${minClasses}–${maxClasses}`;
    const sStr = minSeats === maxSeats ? `${minSeats}` : `${minSeats}–${maxSeats}`;
    totalsEl.textContent = `${cStr} classes, ${sStr} seats`;
  }

  const allSameCap = cfgs.length > 0 && cfgs.every((sc) => sc.max_class_size === cfgs[0].max_class_size);
  const capText = allSameCap && cfgs[0] ? `Cap ${cfgs[0].max_class_size}` : "Mixed caps";

  const subjChips = cfgs.map((sc) => {
    if (isDefaultZeroClassSubject(sc.subject)) return "";
    if (sc.max_classes === 0) {
      return `<span class="offering-chip offering-chip--off"><span>${escapeHtml(sc.subject)}</span><span class="offering-chip__count">off</span></span>`;
    }
    const cnt = sc.min_classes === sc.max_classes ? `${sc.max_classes}` : `${sc.min_classes}–${sc.max_classes}`;
    return `<span class="offering-chip"><span>${escapeHtml(sc.subject)}</span><span class="offering-chip__count">${cnt}</span></span>`;
  });
  subjChips.push(`<span class="offering-chip offering-chip--meta">${escapeHtml(capText)}</span>`);
  subjChips.push(`<span class="offering-chip offering-chip--meta">M1 ${state.m1Cap}</span>`);
  subjChips.push(`<span class="offering-chip offering-chip--meta">M2 ${state.m2Cap}</span>`);
  chipsEl.innerHTML = subjChips.join("");

  $("r1QuickCapInput").value = allSameCap ? String(cfgs[0].max_class_size) : "";
  $("r1QuickCapInput").placeholder = allSameCap ? "" : "Mixed";
  if ($("r1QuickM1CapInput")) $("r1QuickM1CapInput").value = String(state.m1Cap);
  if ($("r1QuickM2CapInput")) $("r1QuickM2CapInput").value = String(state.m2Cap);

  // Keep controls mounted when one quantity changes so keyboard focus can advance.
  const inputs = gridEl.querySelectorAll("input[data-quick-subj-idx]");
  if (inputs.length === cfgs.length && cfgs.every((sc, i) => inputs[i].dataset.subject === sc.subject)) {
    inputs.forEach((input, i) => {
      if (input !== document.activeElement) input.value = String(cfgs[i].max_classes);
      input.closest("label").classList.toggle("is-off", cfgs[i].max_classes === 0);
    });
  } else {
    gridEl.innerHTML = cfgs
      .map(
        (sc, idx) => `
          <label ${isDefaultZeroClassSubject(sc.subject) ? "hidden" : ""} class="quick-subj-cell${sc.max_classes === 0 ? " is-off" : ""}">
            <span>${escapeHtml(sc.subject)}</span>
            <input type="number" class="input input--num" min="0" max="15" value="${sc.max_classes}"
              data-quick-subj-idx="${idx}" data-subject="${escapeHtml(sc.subject)}" aria-label="${escapeHtml(sc.subject)} classes" inputmode="numeric">
          </label>
        `
      )
      .join("");
    gridEl.querySelectorAll("input[data-quick-subj-idx]").forEach((inp) => {
      inp.addEventListener("change", () => {
        const idx = Number(inp.dataset.quickSubjIdx);
        const sc = state.subjectsConfig[idx];
        if (!sc) return;
        const wasOff = sc.max_classes === 0;
        const val = Math.max(0, Math.min(15, parseInt(inp.value, 10) || 0));
        inp.value = String(val);
        if (sc.min_classes !== val || sc.max_classes !== val) {
          sc.min_classes = val;
          sc.max_classes = val;
          state.offeringsCustomized = true;
          if (state.results) setStage1ResultsStale(true);
        }
        const nowOff = sc.max_classes === 0;
        renderSubjectsConfigTable();
        updateCapacitySummary();
        renderS1DemandSummary();
        if (wasOff !== nowOff) {
          renderChoicesPreview();
          renderCustomWeightsBand();
          renderF4RanksGrid();
          renderF4Table();
          updateStage1FormulaOffStates();
          scheduleLocalOfferedSubjectsSync({ immediate: false });
        }
      });
    });
  }
}

function renderSubjectsConfigTable() {
  const k = state.blockNames.length;
  const topKey = `top_${k}`;
  const tbody = $("subjectsConfigBody");
  if (!tbody) return;
  if (!state.subjectsConfig.length) {
    state.subjectsConfig = buildDefaultOfferingsConfig(k, Number($("defaultCapInput") && $("defaultCapInput").value) || 32);
  }
  const hasRanked = Boolean(state.cohort && !isCohortRosterOnly(state.cohort) && countRankedStudents(state.cohort) > 0);
  const part = hasRanked ? getActiveParticipants() : { activeAll: [] };
  tbody.closest("table").classList.toggle("has-demand", hasRanked);
  $("offeringColumns").querySelector('[data-columns="demand"]').hidden = !hasRanked;
  if (!hasRanked && tbody.closest("table").dataset.columns === "demand") setOfferingColumns("classes");
  const hasReduced = hasRanked && part.activeAll.some((st) => studentRequiredElectives(st, k) < k);
  const thTopK = $("thTopK");
  if (thTopK) {
    thTopK.textContent = hasRanked ? (hasReduced ? "Primary" : `Top-${k}`) : "Primary";
    thTopK.title = hasReduced
      ? `1st–${rankOrdinal(k)} (1st–${rankOrdinal(Math.max(1, k - 1))} for External-3rd)`
      : `1st–${rankOrdinal(k)}`;
  }
  const liveDemand = hasRanked ? computeLiveDemand(part.activeAll, state.cohort.subjects || []) : {};

  tbody.innerHTML = state.subjectsConfig
    .map((sc, idx) => {
      if (isDefaultZeroClassSubject(sc.subject)) return "";
      const d = hasRanked ? (liveDemand[sc.subject] || (state.cohort.demand && state.cohort.demand[sc.subject]) || {}) : null;
      const topVal = d && d[topKey] !== undefined ? d[topKey] : 0;
      const blkChecks = state.blockNames
        .map((bn, bIdx) => {
          const checked = sc.allowed_blocks.includes(bIdx) ? "checked" : "";
          return `<label class="blk-check"><input type="checkbox" aria-label="${escapeHtml(sc.subject)} in ${escapeHtml(bn)}" data-subj-idx="${idx}" data-blk-idx="${bIdx}" ${checked}>${escapeHtml(bn)}</label>`;
        })
        .join("");

      const isOff = sc.max_classes === 0;
      const isOptional = sc.min_classes === 0 && sc.max_classes > 0;
      const statusBadge = isOff
        ? ` <span class="tag tag--off" title="Unoffered in school; student ranks shift up automatically">Off</span>`
        : isOptional
          ? ` <span class="tag tag--muted" title="May run 0 to ${sc.max_classes} classes">Optional</span>`
          : "";
      const minSeat = sc.min_classes * sc.max_class_size;
      const maxSeat = sc.max_classes * sc.max_class_size;
      const seatsText = isOff ? "0" : (minSeat === maxSeat ? String(maxSeat) : `${minSeat}–${maxSeat}`);

      return `
        <tr class="${isOff ? "is-subject-off" : ""}" data-subj-row="${idx}">
          <td class="subj-name"><span class="subj-cell"><span>${escapeHtml(sc.subject)}</span><span data-subj-badge="${idx}">${statusBadge}</span></span></td>
          <td class="num">${d ? (d["1st"] ?? 0) : "—"}</td>
          <td class="num">${d ? (d["2nd"] ?? 0) : "—"}</td>
          <td class="num">${d ? (d["3rd"] ?? 0) : "—"}</td>
          <td class="num">${d ? `<strong>${topVal}</strong>` : "—"}</td>
          <td class="num">${d ? (d["4th"] ?? 0) : "—"}</td>
          <td class="num">${d ? (d["5th"] ?? 0) : "—"}</td>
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
          <td class="num" data-subj-seats="${idx}">${seatsText}</td>
          <td>
            <select class="select select--compact" aria-label="${escapeHtml(sc.subject)} placement" data-field="block_rule" data-subj-idx="${idx}">
              <option value="spread" ${sc.block_rule === "spread" ? "selected" : ""}>Spread</option>
              <option value="any" ${sc.block_rule === "any" ? "selected" : ""}>Any block</option>
            </select>
          </td>
          <td><div class="allowed-blocks">${blkChecks}</div></td>
        </tr>
      `;
    })
    .join("");

  const applyFieldUpdate = (el, { isLiveInput = false } = {}) => {
    const idx = Number(el.dataset.subjIdx);
    const field = el.dataset.field;
    const sc = state.subjectsConfig[idx];
    if (!sc) return;
    if (field === "block_rule") {
      if (sc.block_rule !== el.value) {
        sc.block_rule = el.value;
        state.offeringsCustomized = true;
        if (state.results) setStage1ResultsStale(true);
      }
      syncGlobalBlockRuleButtons();
      updateCapacitySummary();
      renderR1OfferingsBar();
      return;
    }
    const rawStr = String(el.value ?? "").trim();
    if (isLiveInput && !/^\d+$/.test(rawStr)) {
      return;
    }
    const prevMin = sc.min_classes;
    const prevMax = sc.max_classes;
    const prevCap = sc.max_class_size;
    const wasOff = sc.max_classes === 0;
    const val = Math.min(Number(el.max), Math.max(Number(el.min), Math.trunc(Number(rawStr)) || 0));
    sc[field] = val;
    if (!isLiveInput && String(val) !== rawStr) {
      el.value = String(val);
    }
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
    if (sc.min_classes !== prevMin || sc.max_classes !== prevMax || sc.max_class_size !== prevCap) {
      state.offeringsCustomized = true;
      if (state.results) setStage1ResultsStale(true);
    }
    const row = tbody.querySelector(`tr[data-subj-row="${idx}"]`);
    const badgeSlot = tbody.querySelector(`span[data-subj-badge="${idx}"]`);
    const seatsSlot = tbody.querySelector(`td[data-subj-seats="${idx}"]`);
    const nowOff = sc.max_classes === 0;
    const nowOpt = sc.min_classes === 0 && sc.max_classes > 0;
    if (row) row.classList.toggle("is-subject-off", nowOff);
    if (badgeSlot) {
      badgeSlot.innerHTML = nowOff
        ? `<span class="tag tag--off" title="Unoffered in school; student ranks shift up automatically">Off</span>`
        : nowOpt
          ? `<span class="tag tag--muted" title="May run 0 to ${sc.max_classes} classes">Optional</span>`
          : "";
    }
    if (seatsSlot) {
      const mn = sc.min_classes * sc.max_class_size;
      const mx = sc.max_classes * sc.max_class_size;
      seatsSlot.textContent = nowOff ? "0" : (mn === mx ? String(mx) : `${mn}–${mx}`);
    }
    syncGlobalBlockRuleButtons();
    updateCapacitySummary();
    renderS1DemandSummary();
    renderR1OfferingsBar();
    if (wasOff !== nowOff) {
      renderChoicesPreview();
      renderCustomWeightsBand();
      renderF4RanksGrid();
      renderF4Table();
      updateStage1FormulaOffStates();
      scheduleLocalOfferedSubjectsSync({ immediate: false });
    }
  };

  tbody.querySelectorAll("input[data-field], select[data-field]").forEach((el) => {
    el.addEventListener("change", () => applyFieldUpdate(el, { isLiveInput: false }));
    if (el.tagName === "INPUT" && (el.dataset.field === "min_classes" || el.dataset.field === "max_classes")) {
      el.addEventListener("input", () => applyFieldUpdate(el, { isLiveInput: true }));
    }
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
      state.offeringsCustomized = true;
      if (state.results) setStage1ResultsStale(true);
      updateCapacitySummary();
      renderR1OfferingsBar();
    });
  });

  syncGlobalBlockRuleButtons();
  renderS1OfferingsSummaryMeta();
  renderR1OfferingsBar();
}

function updateCapacitySummary() {
  renderS1OfferingsSummaryMeta();
  updateHeaderStatus();
  const capEl = $("capacityCheckMeta");
  const r1CapEl = $("r1CapacityMeta");
  const runBtn = $("btnRunOptimize");
  if (!state.cohort) {
    if (capEl) capEl.innerHTML = "";
    if (r1CapEl) r1CapEl.innerHTML = "";
    if (runBtn && !state.solving) runBtn.disabled = true;
    return;
  }
  const part = getActiveParticipants();
  const students = part.activeAll;
  if (isCohortRosterOnly(state.cohort)) {
    const tags = [
      `<span class="tag">${studentCount(students.length)}</span>`,
      `<span class="tag tag--backup">Roster only</span>`,
    ];
    if (part.excludedIds.length > 0) tags.push(`<span class="tag">-${part.excludedIds.length} excluded</span>`);
    const html = tags.join("");
    if (capEl) capEl.innerHTML = html;
    if (r1CapEl) r1CapEl.innerHTML = html;
    if (runBtn && !state.solving) runBtn.disabled = true;
    return;
  }
  if (runBtn && !state.solving) runBtn.disabled = Boolean(requiredMarksHint());
  const k = state.blockNames.length;
  let needed = 0;
  for (const st of students) {
    needed += studentRequiredElectives(st, k);
  }
  const minSeats = state.subjectsConfig.reduce((acc, sc) => acc + sc.min_classes * sc.max_class_size, 0);
  const maxSeats = state.subjectsConfig.reduce((acc, sc) => acc + sc.max_classes * sc.max_class_size, 0);
  const minClasses = state.subjectsConfig.reduce((acc, sc) => acc + sc.min_classes, 0);
  const maxClasses = state.subjectsConfig.reduce((acc, sc) => acc + sc.max_classes, 0);
  const offCount = state.subjectsConfig.filter((sc) => sc.max_classes === 0 && !isDefaultZeroClassSubject(sc.subject)).length;
  const seatRange = minSeats === maxSeats ? `${minSeats}` : `${minSeats}–${maxSeats}`;
  const classRange = minClasses === maxClasses ? `${minClasses}` : `${minClasses}–${maxClasses}`;

  const tags = [
    `<span class="tag">${studentCount(students.length)}</span>`,
    `<span class="tag">${needed} seats needed</span>`,
    `<span class="tag">${seatRange} offered</span>`,
    `<span class="tag">${classRange} classes</span>`,
  ];
  if (offCount > 0) tags.push(`<span class="tag tag--off">${offCount} off</span>`);
  if (part.f4List.length > 0) tags.push(`<span class="tag tag--accent">+${part.f4List.length} F4</span>`);
  if (part.excludedIds.length > 0) tags.push(`<span class="tag">-${part.excludedIds.length} excluded</span>`);
  if (maxSeats < needed) {
    tags.push(`<span class="tag tag--error">Short ${needed - maxSeats} seats</span>`);
  }
  const html = tags.join("");
  if (capEl) capEl.innerHTML = html;
  if (r1CapEl) r1CapEl.innerHTML = html;
  renderS1DemandSummary();
  updateR1CohortBanner();
}

function getOfferedSubjectCount() {
  if (!state.cohort || isCohortRosterOnly(state.cohort)) return 0;
  if (Array.isArray(state.subjectsConfig) && state.subjectsConfig.length > 0) {
    return state.subjectsConfig.filter((sc) => Number(sc.max_classes) > 0).length;
  }
  return (state.cohort.subjects || []).length;
}

function formatWeightDisplay(num) {
  const q = Math.round(Number(num) * 100);
  if (q === 0) return "0";
  if (q % 100 === 0) return String(q / 100);
  return String(Number((q / 100).toFixed(2)));
}

function parseCustomWeightToken(rawStr) {
  const txt = String(rawStr ?? "").trim();
  if (!txt) return { ok: false, reason: "cannot be blank" };
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)$/.test(txt)) {
    return { ok: false, reason: "must be a number" };
  }
  const v = Number(txt);
  if (!Number.isFinite(v)) return { ok: false, reason: "must be finite" };
  if (v < CUSTOM_WEIGHT_MIN || v > CUSTOM_WEIGHT_MAX) {
    return { ok: false, reason: `must be between ${CUSTOM_WEIGHT_MIN} and ${CUSTOM_WEIGHT_MAX}` };
  }
  const q = Math.round(v * 100);
  const normalized = q === 0 ? 0 : q % 100 === 0 ? q / 100 : Number((q / 100).toFixed(2));
  return { ok: true, value: normalized };
}

function syncCustomWeightsLength() {
  const m = getOfferedSubjectCount();
  const k = state.blockNames.length;
  if (m <= 0) return;
  if (!state.customWeightsCustomized || state.customWeightsRaw.length === 0) {
    const presetId = state.customWeightsPreset || DEFAULT_WEIGHT_PRESET;
    state.customWeightsRaw = buildCustomWeightPreset(presetId, m, k).map(formatWeightDisplay);
    return;
  }
  if (state.customWeightsRaw.length < m) {
    const validNums = state.customWeightsRaw
      .map((s) => parseCustomWeightToken(s))
      .filter((r) => r.ok)
      .map((r) => Math.round(r.value * 100));
    if (validNums.length === 0) {
      const fallback = buildCustomWeightPreset(DEFAULT_WEIGHT_PRESET, m, k);
      while (state.customWeightsRaw.length < m) {
        state.customWeightsRaw.push(formatWeightDisplay(fallback[state.customWeightsRaw.length]));
      }
      return;
    }
    const step = validNums.length >= 2 ? validNums[validNums.length - 1] - validNums[validNums.length - 2] : -100;
    let lastQ = validNums[validNums.length - 1];
    while (state.customWeightsRaw.length < m) {
      lastQ = Math.max(CUSTOM_WEIGHT_MIN * 100, Math.min(CUSTOM_WEIGHT_MAX * 100, lastQ + step));
      state.customWeightsRaw.push(formatWeightDisplay(lastQ / 100));
    }
  }
}

function detectMatchingWeightPreset(m, k) {
  if (m <= 0 || state.customWeightsRaw.length < m) return null;
  const parsed = [];
  for (let i = 0; i < m; i++) {
    const res = parseCustomWeightToken(state.customWeightsRaw[i]);
    if (!res.ok) return null;
    parsed.push(Math.round(res.value * 100));
  }
  for (const id of ["steep_tail", "top_flat", "linear", "quadratic"]) {
    const preset = buildCustomWeightPreset(id, m, k);
    if (preset.length === m && preset.every((w, i) => Math.round(w * 100) === parsed[i])) {
      return id;
    }
  }
  return null;
}

function showCustomWeightsError(msg) {
  const box = $("customWeightsError");
  if (!box) return;
  if (msg) {
    box.textContent = msg;
    box.hidden = false;
  } else {
    box.textContent = "";
    box.hidden = true;
  }
}

function updateWeightPresetButtons() {
  const grp = $("customWeightPresets");
  if (!grp) return;
  grp.querySelectorAll("button[data-weight-preset]").forEach((btn) => {
    btn.setAttribute("aria-pressed", String(btn.dataset.weightPreset === state.customWeightsPreset));
  });
}

function updateCustomWeightsVisibility() {
  const hasRanked = Boolean(state.cohort && !isCohortRosterOnly(state.cohort));
  const band = $("customWeightsBand");
  if (band) {
    band.hidden = !(hasRanked && state.scoringTarget === "custom_weights");
  }
  const tag = $("customWeightsActiveTag");
  if (tag) {
    tag.hidden = !(hasRanked && state.scoringTarget === "all" && state.customWeightsCustomized);
  }
}

function renderCustomWeightsBand() {
  const grid = $("customWeightsGrid");
  const shiftCb = $("customWeightsShiftExt3");
  if (shiftCb) shiftCb.checked = Boolean(state.customWeightsShiftExt3);
  updateCustomWeightsVisibility();
  if (!grid) return;

  const m = getOfferedSubjectCount();
  const k = state.blockNames.length;
  if (m <= 0) {
    grid.innerHTML = "";
    showCustomWeightsError("");
    updateWeightPresetButtons();
    return;
  }

  syncCustomWeightsLength();
  state.customWeightsPreset = detectMatchingWeightPreset(m, k);
  updateWeightPresetButtons();

  const cells = [];
  for (let i = 0; i < m; i++) {
    const r = i + 1;
    const isPrimary = r <= k;
    const rawVal = state.customWeightsRaw[i] ?? "0";
    const parsed = parseCustomWeightToken(rawVal);
    const isNeg = parsed.ok && parsed.value < 0;
    const ord = rankOrdinal(r);
    cells.push(`
      <div class="weight-cell${isPrimary ? " weight-cell--primary" : ""}">
        <label class="weight-cell__label" for="customWeightInp_${i}">${escapeHtml(ord)}</label>
        <input id="customWeightInp_${i}" class="input weight-cell__input${isNeg ? " is-negative" : ""}"
          type="number" step="any" min="${CUSTOM_WEIGHT_MIN}" max="${CUSTOM_WEIGHT_MAX}" inputmode="decimal"
          data-weight-idx="${i}" value="${escapeHtml(rawVal)}"
          aria-label="${escapeHtml(ord)} choice weight"
          aria-invalid="${parsed.ok ? "false" : "true"}">
      </div>
    `);
  }
  grid.innerHTML = cells.join("");

  grid.querySelectorAll("input[data-weight-idx]").forEach((inp) => {
    inp.addEventListener("input", () => {
      const idx = Number(inp.dataset.weightIdx);
      state.customWeightsRaw[idx] = inp.value;
      state.customWeightsCustomized = true;
      const res = parseCustomWeightToken(inp.value);
      inp.classList.toggle("is-negative", Boolean(res.ok && res.value < 0));
      inp.setAttribute("aria-invalid", res.ok ? "false" : "true");
      state.customWeightsPreset = detectMatchingWeightPreset(getOfferedSubjectCount(), state.blockNames.length);
      updateWeightPresetButtons();
      updateCustomWeightsVisibility();
      if (res.ok) {
        const allOk = Array.from(grid.querySelectorAll("input[data-weight-idx]")).every(
          (el) => parseCustomWeightToken(el.value).ok
        );
        if (allOk) showCustomWeightsError("");
      }
      if (state.results) setStage1ResultsStale(true);
    });
    inp.addEventListener("change", () => {
      const idx = Number(inp.dataset.weightIdx);
      const res = parseCustomWeightToken(inp.value);
      if (res.ok) {
        const formatted = formatWeightDisplay(res.value);
        state.customWeightsRaw[idx] = formatted;
        if (inp.value !== formatted) inp.value = formatted;
        inp.classList.toggle("is-negative", res.value < 0);
        inp.setAttribute("aria-invalid", "false");
      }
    });
  });
}

function applyCustomWeightPreset(presetId) {
  const m = getOfferedSubjectCount();
  const k = state.blockNames.length;
  if (m <= 0) return;
  state.customWeightsRaw = buildCustomWeightPreset(presetId, m, k).map(formatWeightDisplay);
  state.customWeightsPreset = presetId;
  state.customWeightsCustomized = true;
  showCustomWeightsError("");
  renderCustomWeightsBand();
  if (state.results) setStage1ResultsStale(true);
}

function resetCustomWeights() {
  const m = getOfferedSubjectCount();
  const k = state.blockNames.length;
  state.customWeightsPreset = DEFAULT_WEIGHT_PRESET;
  state.customWeightsShiftExt3 = true;
  state.customWeightsCustomized = false;
  state.customWeightsRaw = m > 0 ? buildCustomWeightPreset(DEFAULT_WEIGHT_PRESET, m, k).map(formatWeightDisplay) : [];
  showCustomWeightsError("");
  renderCustomWeightsBand();
  if (state.results) setStage1ResultsStale(true);
}

function validateCustomWeightsForSolve() {
  const m = getOfferedSubjectCount();
  if (m <= 0) {
    return { ok: false, error: "Enable at least one offered subject before solving." };
  }
  syncCustomWeightsLength();
  let firstBadIdx = -1;
  let firstErr = "";
  const grid = $("customWeightsGrid");
  for (let i = 0; i < m; i++) {
    const res = parseCustomWeightToken(state.customWeightsRaw[i]);
    const inp = grid ? grid.querySelector(`input[data-weight-idx="${i}"]`) : null;
    if (inp) inp.setAttribute("aria-invalid", res.ok ? "false" : "true");
    if (!res.ok) {
      if (firstBadIdx === -1) {
        firstBadIdx = i;
        firstErr = `${rankOrdinal(i + 1)} choice weight ${res.reason}.`;
      }
    }
  }
  if (firstBadIdx !== -1) {
    showCustomWeightsError(firstErr);
    return { ok: false, error: firstErr, firstBadIdx };
  }
  showCustomWeightsError("");
  return { ok: true };
}

function setScoringTarget(val) {
  const validTargets = new Set(["all", "tail_penalty", "flat_top3_linear", "linear", "custom_weights"]);
  const clean = validTargets.has(val) ? val : "all";
  const changed = state.scoringTarget !== clean;
  state.scoringTarget = clean;
  const sel = $("scoringTargetSelect");
  if (sel && sel.value !== clean) sel.value = clean;
  const grp = $("scoringTargetToggle");
  if (grp) {
    grp.querySelectorAll("button[data-target-val]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.targetVal === clean));
    });
  }
  renderCustomWeightsBand();
  updateModeDescription();
  if (changed && state.results) setStage1ResultsStale(true);
}

function updateScoringTargetLabels() {
  const sel = $("scoringTargetSelect");
  if (sel) {
    const flatOpt = sel.querySelector('option[value="flat_top3_linear"]');
    if (flatOpt) flatOpt.textContent = "Top choices";
  }
  const topBtn = $("btnTargetTopK");
  if (topBtn) {
    topBtn.textContent = "Top choices";
    topBtn.title = "Maximize primary-choice placements";
  }
  updateModeDescription();
}

function planningTrial() {
  return state.cohort?.scheduled && !officialCohort() && !state.order?.active;
}

function solveLabel() {
  if (!state.cohort?.scheduled) return "Generate allocation";
  return planningTrial() ? "Estimate staffing" : officialCohort() ? "Generate July result" : "Generate mock result";
}

function updateModeDescription() {
  $("btnModeMerit").closest(".field").hidden = Boolean(state.cohort?.scheduled);
  if (!state.solving) $("btnRunOptimize").textContent = solveLabel();
  if (state.cohort?.scheduled) {
    $("modeDescription").textContent = planningTrial()
      ? "November planning uses preferences only. Import mid-year marks or ranks in January to generate mock results."
      : officialCohort() ? "July uses the approved marks or ranks you import. Academic merit takes priority."
      : "The mock allocation uses mid-year academic merit. Clear the marksheet to return to staffing estimates.";
    return;
  }
  const scoring = $("scoringTargetToggle").querySelector('[aria-pressed="true"]');
  const priority = state.allocationMode === "strict_merit"
    ? "Strict merit follows the priority order for each subject."
    : "Cohort satisfaction uses subject priority to break ties.";
  $("modeDescription").textContent = `${scoring.title}. ${priority}`;
}

function setAllocationMode(mode) {
  if (state.cohort?.scheduled) mode = planningTrial() ? "cohort_satisfaction" : "strict_merit";
  else if (officialCohort()) mode = "strict_merit";
  const changed = state.allocationMode !== mode;
  state.allocationMode = mode;
  $("btnModeCohort").setAttribute("aria-pressed", String(mode === "cohort_satisfaction"));
  $("btnModeMerit").setAttribute("aria-pressed", String(mode === "strict_merit"));
  updateModeDescription();
  if (changed && state.results) setStage1ResultsStale(true);
}

function setSetupCollapsed(collapsed) {
  state.setupCollapsed = collapsed;
  $("setupContent").hidden = collapsed;
  $("btnToggleSetup").setAttribute("aria-expanded", String(!collapsed));
  $("btnToggleSetup").textContent = collapsed ? "Edit setup" : "Collapse setup";
}

// ---------------------------------------------------------------------------
// Optimization runner
// ---------------------------------------------------------------------------

function usesCustomWeights() {
  return state.scoringTarget === "custom_weights" ||
    (state.scoringTarget === "all" && state.customWeightsCustomized);
}

function round1Config() {
  const part = getActiveParticipants();
  const config = {
    block_names: state.blockNames,
    allocation_mode: state.allocationMode,
    scoring_target: state.scoringTarget,
    subjects_config: state.subjectsConfig,
    m1_cap: state.m1Cap,
    m2_cap: state.m2Cap,
    exhaustive: $("exhaustiveProofCheck").checked,
    excluded_ids: part.excludedIds,
    excluded_reasons: part.excludedReasons,
    f4_repeaters: state.f4Repeaters,
  };
  if (usesCustomWeights()) {
    config.rank_weights = state.customWeightsRaw.slice(0, getOfferedSubjectCount())
      .map(token => parseCustomWeightToken(token).value);
    config.custom_weights_shift_ext3 = state.customWeightsShiftExt3;
  }
  return config;
}

// A newly parsed order replaces the entire object. Avoid serializing marks on each edit.
function matchesRound1Inputs(snapshot) {
  return snapshot && snapshot.order === state.order && snapshot.config === JSON.stringify(round1Config());
}

async function handleRunOptimize() {
  if (!state.cohort || isCohortRosterOnly(state.cohort) || state.solving) return;
  clearAlert();

  if (officialCohort() && !state.order?.active) {
    showAlert("Academic merit required", "Load the approved F.3 marksheet or subject ranks for July.");
    return;
  }
  const names = state.blockNames.map((name) => name.toLowerCase());
  const duplicate = names.findIndex((name, i) => names.indexOf(name) !== i);
  const missing = state.subjectsConfig.findIndex((sc) => sc.max_classes > 0 && !sc.allowed_blocks.length);
  if (duplicate !== -1 || missing !== -1) {
    setActiveStage("stage-1");
    selectCollectionTab("btnS1Offerings");
    if (missing !== -1) setOfferingColumns("blocks");
    const field = duplicate !== -1
      ? document.querySelector(`[data-block-idx="${duplicate}"]`)
      : document.querySelector(`[data-subj-row="${missing}"] input[data-blk-idx]`);
    field.focus();
    field.setCustomValidity(duplicate !== -1 ? "Use a different name for each block." : "Select at least one block for this subject.");
    field.reportValidity();
    field.addEventListener("blur", () => field.setCustomValidity(""), { once: true });
    return;
  }
  if (usesCustomWeights()) {
    const cwCheck = validateCustomWeightsForSolve();
    if (!cwCheck.ok) {
      const band = $("customWeightsBand");
      if (band && band.hidden) {
        setScoringTarget("custom_weights");
        validateCustomWeightsForSolve();
      }
      if (cwCheck.firstBadIdx >= 0) {
        const badInp = $(`customWeightInp_${cwCheck.firstBadIdx}`);
        if (badInp) badInp.focus();
      }
      return;
    }
  }

  const cohort = state.cohort;
  const config = round1Config();
  const expected = getActiveParticipants().activeAll.map(st => st.id_str);
  const ids = new Set(expected);
  if (ids.size !== expected.length || expected.some(id => !id)) {
    showAlert("Check student IDs", "Each participating student needs a unique ID before allocation.");
    return;
  }
  const submittedInputs = { order: state.order, config: JSON.stringify(config) };
  state.solving = true;

  const btn = $("btnRunOptimize");
  btn.disabled = true;
  btn.innerHTML = `<span class="btn__spinner" aria-hidden="true"></span>Solving…`;

  $("emptyState").hidden = true;
  $("resultsSection").hidden = true;
  $("loadingState").hidden = false;
  $("loadingMessage").textContent =
    state.allocationMode === "cohort_satisfaction"
      ? config.exhaustive
        ? "Checking all candidate block layouts…"
        : "Finding best block timetable…"
      : "Solving strict merit allocation…";

  try {
    const payload = {
      students: cohort.students,
      subjects: cohort.subjects,
      selection_version: cohort.selection_version,
      selection_phase: cohort.selection_phase,
      scheduled: cohort.scheduled,
      config,
      order: state.order && state.order.active ? state.order : null,
    };

    const result = await apiJson("/api/solve", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    if (cohort !== state.cohort) return;
    if (!matchesRound1Inputs(submittedInputs)) {
      throw new Error("Inputs changed while solving. Generate the allocation again to use the new settings.");
    }
    for (const scenario of result.scenarios) {
      const allocated = scenario.students.map(st => st.id_str);
      if (allocated.length !== ids.size || new Set(allocated).size !== ids.size || allocated.some(id => !ids.has(id))) {
        throw new Error("Allocated students differ from the eligible list. Check IDs and exclusions before retrying.");
      }
    }
    if (!confirmBaselineReplacement()) {
      $("resultsSection").hidden = !state.results;
      return;
    }
    resetBaseline();
    state.results = result;
    state.solvedInputs = submittedInputs;
    state.stage5.savedUpload = null;
    setStage1ResultsStale(false);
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
    if (state.activeStage === "stage-2" && $("globalAlert").hidden) {
      $("resultsHeading").setAttribute("aria-description", getActiveScenario()?.label || "Allocation generated");
      $("resultsHeading").focus({ preventScroll: true });
      $("resultsSection").scrollIntoView({ block: "start" });
    }
    if (state.activeStage === "stage-5") renderStage5();
    updateHeaderStatus();
    syncUrlState();
  } catch (err) {
    if (cohort !== state.cohort) return;
    $("resultsSection").hidden = !state.results;
    showAlert("Allocation failed", err.message);
  } finally {
    state.solving = false;
    updateR1CohortBanner();
    btn.textContent = solveLabel();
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

  renderStaffing(sc);
  renderScenarioStrip();
  renderActiveScenarioViews(sc);
  setActiveTab(state.activeTab, false);
  refreshPortalBridgeUI();
}

function formatScoringLabel(raw) {
  const txt = String(raw || "");
  return txt
    .replace(/Flat Top-(\d+)\s*\+\s*Linear Tail/gi, "Top choices")
    .replace(/Linear across all ranks/gi, "Linear")
    .replace(/custom_weights/gi, "Custom weights")
    .replace(/tail_penalty/gi, "Tail penalty")
    .replace(/flat_top3_linear/gi, "Top choices")
    .replace(/Strict Merit Priority/gi, "Strict merit");
}

function getScenarioMissStats(sc) {
  const m1 = sc.miss_1_seats ?? sc.rank_k1_seats ?? 0;
  const m2 = sc.miss_2_seats ?? sc.rank_k2_seats ?? 0;
  const m3p = sc.miss_3_plus_seats ?? sc.rank_k3_plus_seats ?? 0;
  const tail2Plus = m2 + m3p;
  const multi = sc.multi_miss_students ?? 0;
  const tailUnits = sc.tail_penalty_units ?? 0;
  const worstRank = sc.worst_rank ?? 0;
  const worstMiss = sc.worst_miss ?? 0;
  const worstText = worstRank
    ? worstMiss > 0
      ? `${rankOrdinal(worstRank)} (+${worstMiss})`
      : rankOrdinal(worstRank)
    : "—";
  return { m1, m2, m3p, tail2Plus, multi, tailUnits, worstRank, worstMiss, worstText };
}

function formatOptimalityNote(sc) {
  const raw = String(sc.optimality_note || "");
  let head = `Best of ${sc.layouts_evaluated} layouts`;
  if (sc.allocation_mode === "strict_merit") {
    head = `Strict merit across ${sc.layouts_evaluated} layouts`;
  } else if (/certified global optimum/i.test(raw)) {
    head = `Verified optimal across all ${sc.layouts_evaluated} layouts`;
  } else if (/global optimum/i.test(raw)) {
    head = `Optimal layout (${sc.layouts_evaluated} checked)`;
  }
  const parts = [head, `${sc.solve_seconds}s`];
  if (sc.scoring_target === "custom_weights" && sc.custom_points != null && sc.custom_points_max != null) {
    parts.push(`${sc.custom_points}/${sc.custom_points_max} pts`);
  }
  if ((sc.excluded_subjects || []).length) {
    parts.push(`off: ${sc.excluded_subjects.join(", ")}`);
  }
  return parts.join(", ");
}

function renderStaffing(sc) {
  const planning = Boolean(sc.planning_only);
  const details = $("scenarioDetails");
  const count = state.results.scenarios.length;
  if (details.dataset.run !== state.results.run_id || details.dataset.plan !== String(planning)) {
    details.open = !planning;
    details.dataset.run = state.results.run_id;
    details.dataset.plan = String(planning);
  }
  details.hidden = count < 2;
  $("scenarioSummary").textContent = `Compare ${count} timetables · ${formatScoringLabel(sc.label)} selected`;
  $("staffingForecast").hidden = !planning;
  if (!planning) return;
  const active = getActiveParticipants().activeAll;
  const demand = computeLiveDemand(active, state.cohort.subjects);
  const groups = sc.block_names.flatMap(block => sc.blocks[block]);
  const sum = (list, key) => list.reduce((n, item) => n + item[key], 0);
  $("staffingTotal").textContent = `${groups.length} classes · ${sum(groups, "cap")} seats · ${studentCount(active.length)}`;
  $("staffingRows").innerHTML = state.cohort.subjects.filter(subject => !isDefaultZeroClassSubject(subject)).map(subject => {
    const classes = groups.filter(group => group.subject === subject);
    const seats = sum(classes, "cap");
    const requested = demand[subject]?.[`top_${sc.n_blocks}`] || 0;
    return { subject, requested, classes: classes.length, seats, allocated: sum(classes, "enrolled"),
      gap: Math.max(0, requested - seats) };
  }).sort((a, b) => b.gap - a.gap || b.requested - a.requested).map(row => `
    <tr><th scope="row">${escapeHtml(row.subject)}</th>
      <td class="num">${row.requested}</td><td class="num">${row.classes}</td>
      <td class="num">${row.seats}</td><td class="num">${row.allocated}</td>
      <td class="num">${row.gap ? `<strong>${row.gap} short</strong>` : "—"}</td></tr>`).join("");
}

function renderScenarioStrip() {
  const strip = $("scenarioStrip");
  const scenarios = state.results.scenarios;

  strip.innerHTML = scenarios
    .map((sc) => {
      const active = sc.slug === state.activeScenarioSlug;
      const ms = getScenarioMissStats(sc);
      const exclBadge = (sc.excluded_subjects || []).length
        ? `<span class="tag tag--off">${escapeHtml(sc.excluded_subjects.join(", "))} off</span>`
        : "";
      const ptsBadge =
        sc.scoring_target === "custom_weights" && sc.custom_points != null && sc.custom_points_max != null
          ? `<span class="tag tag--accent">${escapeHtml(String(sc.custom_points))}/${escapeHtml(String(sc.custom_points_max))} pts</span>`
          : "";
      const headBadges = ptsBadge || exclBadge ? `<span class="file-meta">${ptsBadge}${exclBadge}</span>` : "";
      const cleanLabel = formatScoringLabel(sc.label);
      const tailWarn = ms.tail2Plus > 0 ? " scenario-stat--warn" : "";
      const multiWarn = ms.multi > 0 ? " scenario-stat--warn" : "";
      return `
        <div class="scenario-card" data-active="${active}">
          <button type="button" class="scenario-btn" data-slug="${escapeHtml(sc.slug)}" aria-pressed="${active}">
            <span class="scenario-btn__head">
              <span class="scenario-btn__title">${escapeHtml(cleanLabel)}</span>
              ${headBadges}
            </span>
            <span class="scenario-btn__stats">
              <span class="scenario-stat">
                <span class="scenario-stat__label">Primary seats</span>
                <span class="scenario-stat__val">${sc.topk_seats}/${sc.total_seats}</span>
              </span>
              <span class="scenario-stat">
                <span class="scenario-stat__label">All primary choices</span>
                <span class="scenario-stat__val">${sc.full_topk_students}/${sc.n_students}</span>
              </span>
              <span class="scenario-stat">
                <span class="scenario-stat__label">+1 miss</span>
                <span class="scenario-stat__val">${ms.m1}</span>
              </span>
              <span class="scenario-stat${tailWarn}">
                <span class="scenario-stat__label">2nd or later backup</span>
                <span class="scenario-stat__val">${ms.tail2Plus}</span>
              </span>
              <span class="scenario-stat${multiWarn}">
                <span class="scenario-stat__label">Multiple backups</span>
                <span class="scenario-stat__val">${ms.multi}</span>
              </span>
              <span class="scenario-stat">
                <span class="scenario-stat__label">Worst choice</span>
                <span class="scenario-stat__val">${escapeHtml(ms.worstText)}</span>
              </span>
              <span class="scenario-stat">
                <span class="scenario-stat__label">Rank sum</span>
                <span class="scenario-stat__val">${sc.total_rank_sum}</span>
              </span>
              <span class="scenario-stat">
                <span class="scenario-stat__label">Merit conflicts</span>
                <span class="scenario-stat__val">${sc.justified_envy_count}</span>
              </span>
            </span>
          </button>
        </div>
      `;
    })
    .join("");

  strip.querySelectorAll("button[data-slug]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const slug = btn.dataset.slug;
      if (selectRound1Scenario(slug)) {
        strip.querySelector('button[aria-pressed="true"]').focus({ preventScroll: true });
      }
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

  const showCustomPts = scenarios.some((sc) => sc.custom_points != null);
  const thCustom = $("thCompCustomPts");
  if (thCustom) thCustom.hidden = !showCustomPts;

  $("comparisonBody").innerHTML = scenarios
    .map((sc) => {
      const ms = getScenarioMissStats(sc);
      const rowCls = sc.slug === activeSc.slug ? ' class="is-active-row"' : "";
      const exclNote = (sc.excluded_subjects || []).length
        ? ` <span class="merit-note">(${escapeHtml(sc.excluded_subjects.join(", "))} off)</span>`
        : "";
      const customPtsCell = showCustomPts
        ? `<td class="num">${sc.custom_points != null ? `${escapeHtml(String(sc.custom_points))}/${escapeHtml(String(sc.custom_points_max))}` : "—"}</td>`
        : "";
      return `
        <tr${rowCls} data-comp-slug="${escapeHtml(sc.slug)}">
          <td class="subj-name">${escapeHtml(formatScoringLabel(sc.label))}${exclNote}</td>
          <td>${escapeHtml(formatScoringLabel(sc.scoring_target_label || sc.scoring_target || ""))}</td>
          <td class="num">${sc.n_classes}</td>
          <td class="num">${sc.full_topk_students}/${sc.n_students}</td>
          <td class="num">${sc.topk_seats}/${sc.total_seats}</td>
          <td class="num">${ms.m1}</td>
          <td class="num">${ms.tail2Plus}</td>
          <td class="num">${ms.multi}</td>
          <td class="num">${escapeHtml(ms.worstText)}</td>
          <td class="num">${sc.total_rank_sum}</td>
          ${customPtsCell}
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
  const ms = getScenarioMissStats(sc);
  $("optimalityNote").textContent = formatOptimalityNote(sc);
  const scheduled = Boolean(state.cohort?.scheduled);
  $("resultsHeading").textContent = !scheduled ? "Initial allocation" : sc.planning_only ? "Staffing estimate" :
    officialCohort() ? "July allocation" : "Mock allocation";
  $("schoolReport").hidden = !scheduled;
  $("schoolReport").textContent = sc.planning_only ? "Staffing report (.xlsx)" : "Class reports (.zip)";
  $("publishTimetables").hidden = !scheduled || sc.planning_only;
  $("btnProceedStage2").hidden = scheduled && !officialCohort();

  // 1. KPI stat row
  const worstDetail = ms.worstMiss > 0 ? `+${ms.worstMiss} miss` : "All primary";

  $("kpiRow").innerHTML = `
    <div class="kpi-item">
      <span class="kpi-item__label">Primary seats</span>
      <span class="kpi-item__value">${sc.topk_seats}/${sc.total_seats}</span>
      <span class="kpi-item__detail">${sc.topk_seats_pct}%</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">All primary choices</span>
      <span class="kpi-item__value">${sc.full_topk_students}/${sc.n_students}</span>
      <span class="kpi-item__detail">${sc.full_topk_pct}%</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">+1 miss</span>
      <span class="kpi-item__value">${ms.m1}</span>
      <span class="kpi-item__detail">Multiple backups ${ms.multi}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">2nd or later backup</span>
      <span class="kpi-item__value">${ms.tail2Plus}</span>
      <span class="kpi-item__detail">+2: ${ms.m2}, +3+: ${ms.m3p}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Worst choice</span>
      <span class="kpi-item__value">${ms.worstRank ? escapeHtml(rankOrdinal(ms.worstRank)) : "—"}</span>
      <span class="kpi-item__detail">${escapeHtml(worstDetail)}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Rank sum</span>
      <span class="kpi-item__value">${sc.total_rank_sum}</span>
      <span class="kpi-item__detail">Mean ${sc.mean_rank}, merit conflicts ${sc.justified_envy_count}</span>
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
        ? `${totalEnrolled} in-school, ${extCount} external`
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

  // 2b. Extended Mathematics (M1 / M2) summary panel (outside elective blocks)
  const mathPanel = $("mathSummaryPanel");
  const mathSum = sc.math_summary || null;
  if (mathPanel && mathSum && (mathSum.has_math_data || mathSum.m1_cap !== DEFAULT_MATH_CAP || mathSum.m2_cap !== DEFAULT_MATH_CAP)) {
    const mValType = mathSum.math_value_type || sc.merit_value_type;
    const prioLbl = mathSum.priority_source || "Preferences only";
    const metaTags = [
      `<span class="tag ${mathSum.has_math_order ? "tag--accent" : ""}">${escapeHtml(prioLbl)}</span>`,
      `<span class="tag">1st: ${mathSum.first_choice_hits || 0}</span>`,
      `<span class="tag">Backup: ${mathSum.backup_hits || 0}</span>`,
    ];
    if ((mathSum.unsuccessful_count || 0) > 0) {
      metaTags.push(`<span class="tag tag--error">Unsuccessful: ${mathSum.unsuccessful_count}</span>`);
    }
    if (mathSum.has_math_order) {
      metaTags.push(`<span class="tag tag--success">Merit conflicts: ${mathSum.math_envy_count || 0}</span>`);
    }
    $("mathSummaryMeta").innerHTML = metaTags.join("");
    const modRows = [
      { mod: "M1", key: "m1" },
      { mod: "M2", key: "m2" },
    ];
    $("mathSummaryBody").innerHTML = modRows
      .map(({ mod, key }) => {
        const capV = Number(mathSum[`${key}_cap`] ?? DEFAULT_MATH_CAP);
        const enrV = Number(mathSum[`${key}_enrolled`] ?? 0);
        const d1 = Number(mathSum[`${key}_1st_demand`] ?? 0);
        const db = Number(mathSum[`${key}_backup_demand`] ?? 0);
        const vac = Math.max(0, capV - enrV);
        const statusHtml =
          capV === 0
            ? `<span class="tag tag--off">Closed</span>`
            : enrV >= capV
              ? `<span class="tag tag--accent">Full</span>`
              : `<span class="tag">${vac} open</span>`;
        const cutR = mathSum[`${key}_cutoff_rank`];
        const cutW = mathSum[`${key}_cutoff_raw`];
        const cutStr =
          mathSum.has_math_order && cutR !== null && cutR !== undefined
            ? formatOrderValue(cutR, cutW, mValType) || "—"
            : "—";
        return `
          <tr>
            <td class="subj-name">${mod}</td>
            <td class="num">${enrV}</td>
            <td class="num">${capV}</td>
            <td class="num">${d1}</td>
            <td class="num">${db}</td>
            <td>${statusHtml}</td>
            <td class="num">${escapeHtml(cutStr)}</td>
          </tr>
        `;
      })
      .join("");
    mathPanel.hidden = false;
  } else if (mathPanel) {
    mathPanel.hidden = true;
  }

  // 3. Per-subject cut-offs table
  const thCutoff = $("thCutoffDemand");
  thCutoff.textContent = sc.reduced_load_students > 0 ? "Primary demand" : `Top-${k} demand`;
  thCutoff.title =
    sc.reduced_load_students > 0
      ? `1st–${rankOrdinal(k)} (1st–${rankOrdinal(Math.max(1, k - 1))} for External-3rd)`
      : `1st–${rankOrdinal(k)}`;
  $("cutoffsBody").innerHTML = (sc.subject_cutoffs || [])
    .map((item) => {
      const statusTag = item.oversubscribed
        ? `<span class="tag tag--accent">Full</span>`
        : `<span class="tag">Open</span>`;
      const cutoffStr = sc.merit_active
        ? formatOrderValue(item.cutoff_rank, item.cutoff_raw, item.value_type) || "—"
        : "—";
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

  // 5. Excluded Students informational panel (0 seats occupied)
  const exclPanel = $("excludedSummaryPanel");
  const exclList = sc.excluded_students || [];
  if (exclPanel) {
    if (exclList.length > 0) {
      exclPanel.hidden = false;
      $("excludedSummaryBody").innerHTML = exclList
        .map(
          (ex) => `
            <tr>
              <td>${escapeHtml(ex.class)}</td>
              <td class="num">${ex.num || ""}</td>
              <td class="num">${escapeHtml(ex.id_str || ex.id)}</td>
              <td>${escapeHtml(ex.name)}</td>
              <td>${escapeHtml(ex.chi_name || "")}</td>
              <td><span class="tag">${escapeHtml(ex.reason || "Excluded")}</span></td>
            </tr>
          `
        )
        .join("");
    } else {
      exclPanel.hidden = true;
    }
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
    <option value="miss">Any missed primary</option>
    <option value="tail">Tail or multi-miss</option>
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
    const missCount = st.miss_count ?? Math.max(0, stK - (st.topk_hits ?? 0));
    const maxMissDepth = st.max_miss_depth ?? Math.max(0, (st.max_rank ?? 0) - stK);
    if (clsFilter !== "all" && st.class !== clsFilter) return false;
    if (rankFilter === "miss" && missCount < 1) return false;
    if (rankFilter === "tail" && maxMissDepth < 2 && missCount < 2) return false;
    if (rankFilter === "ext" && !st.external_elective && stK >= k) return false;
    if (query) {
      const hay = `${st.id_str} ${st.name} ${st.chi_name} ${st.class} ${st.external_elective || ""} ${st.math_module || ""} ${st.math_module_choice || ""} ${st.math_choice_hit || ""}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const shiftEl = $("studentsShiftNote");
  if (shiftEl) {
    if (sc.ranks_shifted && (sc.excluded_subjects || []).length) {
      shiftEl.textContent = `Excluded: ${sc.excluded_subjects.join(", ")} (remaining ranks shifted up).`;
      shiftEl.hidden = false;
    } else {
      shiftEl.hidden = true;
    }
  }

  $("studentsFilterCount").textContent = `Showing ${filtered.length} of ${sc.n_students} students`;

  const primaryColLabel = sc.reduced_load_students > 0 ? "Primary" : `Top-${k}`;
  const hasMath = sc.students.some((s) =>
    Boolean(String(s.assigned_math_module || s.math_module || s.math_module_choice || "").trim())
  );
  $("studentsTableHead").innerHTML = `
    <tr>
      <th scope="col">Class</th>
      <th scope="col" class="num">#</th>
      <th scope="col">ID</th>
      <th scope="col">Name</th>
      <th scope="col">姓名</th>
      ${sc.block_names.map((bn) => `<th scope="col">${escapeHtml(bn)}</th>`).join("")}
      <th scope="col">External elective</th>
      ${hasMath ? `<th scope="col">Math</th>` : ""}
      <th scope="col" class="num">${primaryColLabel}</th>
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
          const pillCls = a.rank <= stK ? "rank-pill--top" : a.rank === stK + 1 ? "rank-pill--miss" : "rank-pill--tail";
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
      let mathCell = "";
      if (hasMath) {
        const assignedM = String(st.assigned_math_module ?? st.math_module ?? "").trim();
        const choiceM = String(st.math_module_choice || "").trim();
        const hitM = String(st.math_choice_hit || "").trim().toLowerCase();
        const mOrdTxt =
          st.math_order_rank !== null && st.math_order_rank !== undefined
            ? formatOrderValue(
                st.math_order_rank,
                st.math_raw_score,
                (sc.math_summary && sc.math_summary.math_value_type) || sc.merit_value_type
              )
            : "";
        if (assignedM) {
          const hitCls = hitM === "2nd" ? "rank-pill--miss" : "rank-pill--top";
          const hitPill = hitM ? `<span class="rank-pill ${hitCls}">${escapeHtml(hitM)}</span>` : "";
          const ordHtml = mOrdTxt ? `<span class="merit-note">${escapeHtml(mOrdTxt)}</span>` : "";
          mathCell = `<td><span class="subj-cell"><span>${escapeHtml(assignedM)}</span>${hitPill}${ordHtml}</span></td>`;
        } else if (hitM === "unsuccessful" && choiceM) {
          const ordHtml = mOrdTxt ? `<span class="merit-note">${escapeHtml(mOrdTxt)}</span>` : "";
          mathCell = `<td><span class="subj-cell"><span class="merit-note">Core</span><span class="rank-pill rank-pill--tail" title="Requested ${escapeHtml(choiceM)}">Missed ${escapeHtml(choiceM)}</span>${ordHtml}</span></td>`;
        } else {
          mathCell = `<td></td>`;
        }
      }
      const f4Badge = st.is_f4_repeater ? ` <span class="tag tag--accent">F4</span>` : "";

      return `
        <tr>
          <td>${escapeHtml(st.class)}${f4Badge}</td>
          <td class="num">${st.num}</td>
          <td class="num">${escapeHtml(st.id_str)}</td>
          <td>${escapeHtml(st.name)}</td>
          <td>${escapeHtml(st.chi_name)}</td>
          ${blkCells}
          <td>${extCell}</td>
          ${mathCell}
          <td class="num">${st.topk_hits}/${stK}</td>
          <td class="num">${st.rank_sum}</td>
        </tr>
      `;
    })
    .join("");
}

function getCombinedScenarioRosters(sc) {
  const base = Array.isArray(sc.rosters) ? sc.rosters : [];
  const mr = sc.math_rosters || {};
  const m1 = Array.isArray(mr.M1) ? mr.M1 : [];
  const m2 = Array.isArray(mr.M2) ? mr.M2 : [];
  return [...base, ...m1, ...m2];
}

function populateRosterFilters(sc) {
  const combined = getCombinedScenarioRosters(sc);
  const hasMathRoster = combined.some((r) => r.block === "Ext Math");
  const blkOptions = [...sc.block_names, ...(hasMathRoster ? ["Ext Math"] : [])];
  const blkSel = $("rosterBlockSelect");
  const prevBlk = blkSel.value;
  blkSel.innerHTML =
    `<option value="all">All blocks</option>` +
    blkOptions.map((b) => `<option value="${escapeHtml(b)}">${escapeHtml(b)}</option>`).join("");
  if (blkOptions.includes(prevBlk)) blkSel.value = prevBlk;

  const subjSel = $("rosterSubjectSelect");
  const prevSubj = subjSel.value;
  const subjs = Array.from(new Set(combined.map((r) => r.subject)));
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
  const combined = getCombinedScenarioRosters(sc);

  const filtered = combined.filter((r) => {
    if (blkFilter !== "all" && r.block !== blkFilter) return false;
    if (subjFilter !== "all" && r.subject !== subjFilter) return false;
    return true;
  });

  $("rostersFilterCount").textContent = `Showing ${filtered.length} class enrollments`;

  const mValType = (sc.math_summary && sc.math_summary.math_value_type) || sc.merit_value_type;
  const mHasOrd = Boolean(sc.math_summary && sc.math_summary.has_math_order);
  $("rostersTableBody").innerHTML = filtered
    .map((r) => {
      const isMathRow = r.block === "Ext Math";
      let pillCls = "rank-pill--top";
      let choiceLbl = r.preference_rank_ordinal || "";
      if (isMathRow) {
        const hit = String(r.math_choice_hit || r.preference_rank_ordinal || "").toLowerCase();
        pillCls = hit === "2nd" ? "rank-pill--miss" : "rank-pill--top";
        choiceLbl = r.math_choice_hit || choiceLbl;
      } else {
        const rK = r.required_electives || k;
        pillCls =
          r.preference_rank <= rK
            ? "rank-pill--top"
            : r.preference_rank === rK + 1
              ? "rank-pill--miss"
              : "rank-pill--tail";
      }
      const orderTxt = isMathRow
        ? (mHasOrd ? formatOrderValue(r.math_order_rank ?? r.merit_rank, r.math_raw_score ?? r.merit_raw, mValType) || "" : "")
        : (sc.merit_active ? formatOrderValue(r.merit_rank, r.merit_raw, sc.merit_value_type) || "" : "");
      return `
        <tr>
          <td>${escapeHtml(r.block)}</td>
          <td class="subj-name">${escapeHtml(r.subject)} <span class="merit-note">(${r.class_size}/${r.cap})</span></td>
          <td>${escapeHtml(r.class)}</td>
          <td class="num">${r.num}</td>
          <td class="num">${escapeHtml(r.id_str)}</td>
          <td>${escapeHtml(r.name)}</td>
          <td>${escapeHtml(r.chi_name)}</td>
          <td><span class="rank-pill ${pillCls}">${escapeHtml(choiceLbl)}</span></td>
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
    $(ids.btn).tabIndex = active ? 0 : -1;
    $(ids.panel).hidden = !active;
  });
  if (shouldSync) syncUrlState();
}

// ---------------------------------------------------------------------------
// Downloads
// ---------------------------------------------------------------------------

function downloadFile(href, filename = "") {
  const link = document.createElement("a");
  link.href = href;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  if (href.startsWith("blob:")) window.setTimeout(() => URL.revokeObjectURL(href), 10000);
}

async function downloadExport(endpoint, body, fallback) {
  const resp = await fetch(endpoint, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const info = await resp.json().catch(() => ({}));
    throw new Error(info.error || `Export failed (${resp.status})`);
  }
  const filename = resp.headers.get("Content-Disposition")?.match(/filename="?([^"]+)"?/i)?.[1] || fallback;
  downloadFile(URL.createObjectURL(await resp.blob()), filename);
}

function triggerExportDownload(endpoint, extraParams = {}) {
  const sc = getActiveScenario();
  if (!state.results || !sc || state.resultsStale) return;
  if (!state.results.run_id) {
    return downloadExport(endpoint, {
      scenario: sc, subjects: state.results.subjects, scenarios: state.results.scenarios, ...extraParams,
    }, "Round_1").catch(err => showAlert("Export failed", err.message));
  }
  const qs = new URLSearchParams({
    run_id: state.results.run_id,
    scenario: sc.slug,
    ...extraParams,
  });
  downloadFile(`${endpoint}?${qs.toString()}`);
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

// ---------------------------------------------------------------------------
// Stage 2: Post-Result Appeals Workspace Logic
// ---------------------------------------------------------------------------

function formatAppealSubjectDisplay(val) {
  if (!val) return "";
  if (val === DROP_NONE) return "None (add 3rd in-school)";
  if (val === ADD_EXTERNAL_3RD) return "External 3rd (free block)";
  return String(val);
}

function getS2StudentById(idStr) {
  const b = state.stage2.baseline;
  if (!b) return null;
  return (b.students || []).find((s) => s.id_str === String(idStr)) || null;
}

function getS2MeritInfo(studentId, subjectName) {
  const b = state.stage2.baseline;
  if (!b || !b.merit_active || !subjectName || subjectName === ADD_EXTERNAL_3RD || subjectName === DROP_NONE) {
    return null;
  }
  const order = b.order;
  const rank = order && order.order_ranks && order.order_ranks[studentId] ? order.order_ranks[studentId][subjectName] : null;
  const raw = order && order.order_raw && order.order_raw[studentId] ? order.order_raw[studentId][subjectName] : null;
  const cut = (b.subject_cutoffs && b.subject_cutoffs[subjectName]) || null;
  const cutoffRank = cut ? cut.cutoff_rank : null;
  const cutoffRaw = cut ? cut.cutoff_raw : null;
  let met = null;
  if (rank !== null && rank !== undefined) {
    if (cut && !cut.oversubscribed && cutoffRank === null) met = true;
    else if (cutoffRank !== null && cutoffRank !== undefined) {
      met = rank <= cutoffRank || !(cut && cut.oversubscribed);
    }
  }
  return { rank, raw, cutoffRank, cutoffRaw, met, valueType: b.merit_value_type };
}

function setS2SetupCollapsed(collapsed) {
  state.stage2.setupCollapsed = collapsed;
  if ($("s2SetupContent")) $("s2SetupContent").hidden = collapsed;
  if ($("btnS2ToggleSetup")) {
    $("btnS2ToggleSetup").setAttribute("aria-expanded", String(!collapsed));
    $("btnS2ToggleSetup").textContent = collapsed ? (officialAppeals() ? "Edit rules" : "Edit rules & overrides") : "Collapse setup";
  }
}

function setS2BlockSwapMode(mode) {
  state.stage2.blockSwapMode = mode === "strict_lock" ? "strict_lock" : "allow_block_swaps";
  refreshResultValidity();
  $("btnS2SwapAllow").setAttribute("aria-pressed", String(state.stage2.blockSwapMode === "allow_block_swaps"));
  $("btnS2SwapStrict").setAttribute("aria-pressed", String(state.stage2.blockSwapMode === "strict_lock"));
}

function officialAppeals() {
  const phase = state.stage2.baseline?.selection_phase;
  return phase ? !["form_a", "mock_results"].includes(phase) : officialCohort();
}

function setS2AppealPriorityMode(mode) {
  if (officialAppeals()) mode = "merit_priority";
  $("btnS2PrioMax").disabled = officialAppeals();
  state.stage2.appealPriorityMode = mode === "merit_priority" ? "merit_priority" : "max_appeals";
  refreshResultValidity();
  $("btnS2PrioMax").setAttribute("aria-pressed", String(state.stage2.appealPriorityMode === "max_appeals"));
  $("btnS2PrioMerit").setAttribute("aria-pressed", String(state.stage2.appealPriorityMode === "merit_priority"));
}

function selectRound1Scenario(slug) {
  const sc = state.results?.scenarios.find((s) => s.slug === slug);
  if (!sc || state.resultsStale) return false;
  if (state.stage2.baseline && state.stage2.baselineScenario !== sc) {
    if (!confirmBaselineReplacement()) {
      refreshPortalBridgeUI();
      return false;
    }
    resetBaseline();
  }
  state.activeScenarioSlug = sc.slug;
  renderStaffing(sc);
  renderScenarioStrip();
  renderActiveScenarioViews(sc);
  refreshPortalBridgeUI();
  updateHeaderStatus();
  syncUrlState();
  return true;
}

async function proceedToStage2FromScenario(slug) {
  if (!selectRound1Scenario(slug)) return;
  clearAlert();
  if (await ensureAutoBaselineFromStage2()) setActiveStage("stage-3");
}

function normalizeAppealSource(raw, fallback = "manual") {
  const s = String(raw || "").trim().toLowerCase();
  if (s === "portal" || s === "firebase" || s === "student_portal") return "portal";
  if (s === "file" || s === "csv" || s === "xlsx" || s === "spreadsheet" || s === "sample") return "file";
  if (s === "manual") return "manual";
  return fallback;
}

function appealSourceBadgeHtml(src) {
  const norm = normalizeAppealSource(src);
  if (norm === "portal") return `<span class="tag tag--source-portal">Portal</span>`;
  if (norm === "file") return `<span class="tag tag--source-file">File</span>`;
  return `<span class="tag tag--source-manual">Manual</span>`;
}

function appealMatchKey(ap) {
  return `${ap.student_id || ""}|${ap.drop_subject || ""}|${ap.add_subject || ""}|${ap.math_appeal || ""}`;
}

function mergeAppealsWithSource(existing, incoming, source, { replace = false, replaceSource = false } = {}) {
  const srcNorm = normalizeAppealSource(source);
  const incomingTagged = (incoming || []).map((ap) => ({
    ...ap,
    source: srcNorm,
    override: ap.override || "auto",
  }));

  if (replace) {
    return { merged: incomingTagged, added: incomingTagged.length, updated: 0, skippedDup: 0 };
  }

  // Preserve overrides from previous rows of the same key
  const prevOverrideByKey = new Map();
  for (const ap of existing || []) {
    if (ap.override && ap.override !== "auto") {
      prevOverrideByKey.set(appealMatchKey(ap), ap.override);
    }
  }

  const base = replaceSource
    ? (existing || []).filter((ap) => normalizeAppealSource(ap.source) !== srcNorm)
    : [...(existing || [])];

  const idxByKey = new Map();
  base.forEach((ap, i) => idxByKey.set(appealMatchKey(ap), i));

  let added = 0;
  let updated = 0;
  let skippedDup = 0;
  for (const ap of incomingTagged) {
    const k = appealMatchKey(ap);
    const savedOv = prevOverrideByKey.get(k);
    if (savedOv && (!ap.override || ap.override === "auto")) {
      ap.override = savedOv;
      ap.math_override = savedOv;
    }
    if (idxByKey.has(k)) {
      if (replaceSource) {
        const ei = idxByKey.get(k);
        base[ei] = { ...ap, override: base[ei].override || ap.override || "auto" };
        updated += 1;
      } else {
        skippedDup += 1;
      }
    } else {
      idxByKey.set(k, base.length);
      base.push(ap);
      added += 1;
    }
  }
  return { merged: base, added, updated, skippedDup };
}

function applyStage2Baseline(baseline, initialAppeals = null, { preserveFormulaOpen = false, scenario = null } = {}) {
  // Attaching an order or original choices updates the same baseline. Keep the
  // staff overrides and invalidate the previous solve instead of falling back to Round 1.
  const replacing = initialAppeals !== null;
  if (replacing) {
    state.stage2.lastPull = null;
    $("manualAppeal").open = false;
    $("appealSource").open = !baseline || baseline.source === "file_upload";
    state.stage2.baselineScenario = scenario;
    state.stage2.results = null;
    state.stage2.capsOverride = {};
    $("s2AppealValidationBox").hidden = true;
    $("s2AppealsPasteInput").value = "";
  }
  state.stage2.solvedInputs = null;
  state.stage5.sourcePref = "auto";
  state.stage5.publishedSource = null;
  state.stage2.baseline = baseline;
  if (baseline?.order?.active || officialCohort()) setS2AppealPriorityMode("merit_priority");
  const bMs = (baseline && baseline.math_summary) || {};
  if (replacing) {
    setFinalMathCap("m1", baselineMathCap("m1"));
    setFinalMathCap("m2", baselineMathCap("m2"));
  }
  state.stage2.editingAppeal = null;
  state.stage2.importUndo = null;
  state.stage5.savedUpload = null;
  syncFormulaDraftFromOrder(state.stage2.orderFormulaDraft, baseline ? baseline.order : null);
  if (initialAppeals !== null) {
    const defaultSrc = baseline && baseline.source === "sample" ? "file" : "manual";
    state.stage2.appeals = (initialAppeals || []).map((ap) => ({
      ...ap,
      source: normalizeAppealSource(ap.source, defaultSrc),
    }));
  }

  const srcLabels = {
    stage1_live: "From Plan & allocate",
    file_upload: "Uploaded file",
    sample: "Sample cohort",
  };
  const srcTag = srcLabels[baseline.source] || baseline.source;
  const cleanLabel = formatScoringLabel(baseline.scenario_label || baseline.filename, baseline.n_blocks);

  const summaryText = `${cleanLabel}: ${baseline.total_students} students (${baseline.block_names.join(", ")})`;
  if ($("s2SetupSummaryLine")) {
    $("s2SetupSummaryLine").textContent = summaryText;
    $("s2SetupSummaryLine").hidden = false;
  }
  if ($("s4SummaryLine")) {
    $("s4SummaryLine").textContent = summaryText;
    $("s4SummaryLine").hidden = false;
  }

  const metaTags = [
    `<span class="tag tag--accent">${escapeHtml(srcTag)}</span>`,
    `<span class="tag">${baseline.total_students} students</span>`,
    `<span class="tag">${escapeHtml(baseline.block_names.join(", "))}</span>`,
    `<span class="tag">${baseline.subjects.length} subjects</span>`,
  ];
  if (baseline.f4_repeaters_count > 0) {
    metaTags.push(`<span class="tag tag--accent">${baseline.f4_repeaters_count} F4 priority</span>`);
  }
  if ((baseline.excluded_students || []).length > 0) {
    metaTags.push(`<span class="tag">${baseline.excluded_students.length} excluded</span>`);
  }
  if (baseline.has_external_electives) {
    metaTags.push(`<span class="tag">${baseline.reduced_load_students} external 3rd</span>`);
  }
  if (bMs.has_math_data || (bMs.m1_enrolled || 0) > 0 || (bMs.m2_enrolled || 0) > 0) {
    metaTags.push(
      `<span class="tag">M1 ${bMs.m1_enrolled || 0}/${state.stage2.m1Cap}, M2 ${bMs.m2_enrolled || 0}/${state.stage2.m2Cap}</span>`
    );
  }
  if (baseline.order && baseline.order.active) {
    metaTags.push(`<span class="tag tag--accent">Merit order active</span>`);
  } else if (baseline.merit_active) {
    metaTags.push(`<span class="tag">R1 cut-offs loaded</span>`);
  }
  const metaHtml = metaTags.join("");
  $("s2BaselineMeta").innerHTML = metaHtml;
  if ($("s4BaselineMeta")) $("s4BaselineMeta").innerHTML = metaHtml;

  const warns = baseline.warnings || [];
  if (warns.length > 0) {
    $("s2BaselineWarnings").hidden = false;
    $("s2BaselineWarningsBody").textContent = warns.join(" ");
  } else {
    $("s2BaselineWarnings").hidden = true;
  }

  renderS2OrderMeta({ preserveFormulaOpen });
  renderS2CapsTable();
  $("s2CapsDisclosure").hidden = false;
  $("s2AppealsBand").hidden = false;
  $("s2EmptyState").hidden = true;
  $("s2ResultsSection").hidden = true;
  $("btnS2ToggleSetup").hidden = true;
  setS2SetupCollapsed(false);

  cancelS2Edit();
  renderS2StudentPicker();
  renderS2QueueTable();
  renderStage4Setup();
  updateHeaderStatus();
  refreshPortalBridgeUI();
  if (state.activeStage === "stage-5") renderStage5();
}

function renderStage2FormulaEditor({ preserveOpen = false } = {}) {
  const b = state.stage2.baseline;
  const ord = b && b.order ? b.order : null;
  const canEdit = Boolean(state.stage2.orderRawFile || (ord && ord.order_source_id));
  renderFormulaEditor({
    scope: "s2",
    disclosureEl: $("s2OrderFormulaDisclosure"),
    statusEl: $("s2OrderFormulaStatus"),
    bodyEl: $("s2OrderFormulaBody"),
    order: ord,
    draft: state.stage2.orderFormulaDraft,
    canEdit,
    offSubjects: new Set(),
    preserveOpen,
    onApply: handleApplyStage2Formulas,
    onReset: handleResetStage2Formulas,
  });
}

async function handleApplyStage2Formulas(formulaOverrides, tieBreaker) {
  const b = state.stage2.baseline;
  const ord = b && b.order ? b.order : null;
  if (!b || !ord) return;
  const source = state.stage2.orderRawFile;
  const sourceId = ord.order_source_id;
  if (!source && !sourceId) return;

  state.stage2.orderFormulaDraft.busy = true;
  state.stage2.orderFormulaDraft.error = "";
  state.stage2.orderFormulaDraft.errorSubject = "";
  renderStage2FormulaEditor({ preserveOpen: true });

  try {
    const payload = {
      baseline: b,
      filename: (source && source.filename) || ord.filename || "marksheet.xlsx",
      format_hint: $("s2OrderFormatSelect").value,
      value_type: $("s2OrderValueTypeSelect").value,
      formula_overrides: formulaOverrides,
      tie_breaker: tieBreaker,
    };
    if (source && source.base64) payload.content_base64 = source.base64;
    else if (source && source.text !== undefined) payload.text = source.text;
    else if (sourceId) payload.order_source_id = sourceId;

    const data = await apiJson("/api/stage2/attach-order", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.stage2.orderFormulaDraft.busy = false;
    applyStage2Baseline(data.baseline, null, { preserveFormulaOpen: true });
    const disc = $("s2OrderFormulaDisclosure");
    if (disc) disc.open = true;
  } catch (err) {
    state.stage2.orderFormulaDraft.busy = false;
    const msg = err && err.message ? err.message : "Invalid formula.";
    state.stage2.orderFormulaDraft.error = msg;
    state.stage2.orderFormulaDraft.errorSubject = extractFormulaErrorSubject(
      msg,
      (ord.formula_rules || []).map((r) => r.subject)
    );
    renderStage2FormulaEditor({ preserveOpen: true });
    const disc = $("s2OrderFormulaDisclosure");
    if (disc) disc.open = true;
  }
}

async function handleResetStage2Formulas() {
  const b = state.stage2.baseline;
  const ord = b && b.order ? b.order : null;
  if (!b || !ord) return;
  const defTb = String(ord.default_tie_breaker || "none");
  if (ord.is_customized) {
    await handleApplyStage2Formulas({}, defTb);
    return;
  }
  const defaults = ord.default_formulas || {};
  const next = {};
  for (const r of ord.formula_rules || []) {
    next[r.subject] = String(defaults[r.subject] ?? "");
  }
  state.stage2.orderFormulaDraft.formulas = next;
  state.stage2.orderFormulaDraft.tieBreaker = defTb;
  state.stage2.orderFormulaDraft.error = "";
  state.stage2.orderFormulaDraft.errorSubject = "";
  renderStage2FormulaEditor({ preserveOpen: true });
}

function renderS2OrderMeta({ preserveFormulaOpen = false } = {}) {
  const b = state.stage2.baseline;
  const el = $("s2OrderMeta");
  const clearBtn = $("btnS2ClearOrder");
  if (!b || !b.order || !b.order.active) {
    el.innerHTML = `<span class="tag">No order attached</span>`;
    clearBtn.disabled = true;
    renderStage2FormulaEditor({ preserveOpen: false });
    return;
  }
  clearBtn.disabled = false;
  const ord = b.order;
  const fmtNames = {
    master_marksheet: "Master Marksheet",
    matrix_rank: "Ranks",
    matrix_mark: "Marks",
    ordered_lists: "Ordered lists",
    f4_priority_only: "F4 priority",
  };
  const fmtLabel = fmtNames[ord.detected_format] || ord.detected_format;
  let html = `
    <span class="tag tag--accent">${escapeHtml(ord.filename || "Allocation order")}</span>
    <span class="tag">${escapeHtml(fmtLabel)}</span>
    <span class="tag">${ord.total_matched_students}/${b.total_students} matched</span>
  `;
  if (ord.detected_format === "master_marksheet") {
    if (ord.is_customized) {
      html += `<span class="tag tag--accent">Custom formulas</span>`;
    }
    if (ord.tie_breaker && ord.tie_breaker !== "none") {
      html += `<span class="tag">Tie-break: ${escapeHtml(ord.tie_breaker)}</span>`;
    }
  }
  el.innerHTML = html;
  renderStage2FormulaEditor({ preserveOpen: preserveFormulaOpen });
}

function renderS2CapsTable() {
  const b = state.stage2.baseline;
  if (!b) return;
  const tbody = $("s2CapsBody");
  tbody.innerHTML = (b.block_classes || [])
    .map((bc) => {
      const key = `${bc.block}::${bc.subject}`;
      const curCap = state.stage2.capsOverride[key] ?? bc.cap;
      const lbl = bc.sections > 1 ? `${bc.subject} (${bc.sections} classes)` : bc.subject;
      return `
        <tr>
          <td>${escapeHtml(bc.block)}</td>
          <td class="subj-name">${escapeHtml(lbl)}</td>
          <td class="num">${bc.enrolled}</td>
          <td class="num">
            <input type="number" class="input input--num" min="1" max="300" value="${curCap}"
              aria-label="${escapeHtml(bc.block)} ${escapeHtml(bc.subject)} max size"
              data-cap-key="${escapeHtml(key)}" data-default-cap="${bc.cap}">
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("input[data-cap-key]").forEach((inp) => {
    inp.addEventListener("change", () => {
      const key = inp.dataset.capKey;
      const defCap = Number(inp.dataset.defaultCap);
      const val = Math.min(Number(inp.max), Math.max(1, Math.trunc(Number(inp.value)) || defCap));
      inp.value = String(val);
      if (val === defCap) {
        delete state.stage2.capsOverride[key];
      } else {
        state.stage2.capsOverride[key] = val;
      }
      refreshResultValidity();
    });
  });
}

function renderS2StudentPicker(preferredId = null) {
  const b = state.stage2.baseline;
  if (!b) return;
  const q = ($("s2StudentSearch").value || "").trim().toLowerCase();
  const sel = $("s2StudentSelect");
  const prevId = preferredId || sel.value;

  const matches = (b.students || []).filter((st) => {
    if (!q) return true;
    const hay = `${st.class} #${st.num} ${st.class}-${st.num} ${st.id_str} ${st.name} ${st.chi_name}`.toLowerCase();
    return hay.includes(q);
  });

  if (!matches.length) {
    sel.innerHTML = `<option value="">No matching students</option>`;
    $("s2StudentTimetable").innerHTML = `<span class="merit-note">No students match your filter.</span>`;
    return;
  }

  sel.innerHTML = matches
    .map((st) => {
      const chi = st.chi_name ? ` ${st.chi_name}` : "";
      const f4Tag = st.is_f4_repeater ? " [F4 Priority]" : "";
      const extTag = st.required_electives < b.n_blocks ? " [Ext 3rd]" : "";
      return `<option value="${escapeHtml(st.id_str)}">${escapeHtml(`${st.class} #${st.num} (${st.id_str}) ${st.name}${chi}${f4Tag}${extTag}`)}</option>`;
    })
    .join("");

  if (prevId && matches.some((st) => st.id_str === prevId)) {
    sel.value = prevId;
  }
  renderS2SelectedStudentDetails();
}

function renderS2SelectedStudentDetails(preset = null) {
  const b = state.stage2.baseline;
  if (!b) return;
  const stuId = $("s2StudentSelect").value;
  const st = getS2StudentById(stuId);
  if (!st) return;

  // Render Round 1 timetable strip
  const slotTags = st.round1_assignments
    .map((a) => {
      if (a.is_external) {
        return `<span class="tag">${escapeHtml(a.block)}: ${escapeHtml(a.subject)} (3rd Ext)</span>`;
      }
      const rk = a.rank_ordinal ? ` (${a.rank_ordinal})` : "";
      const mr = b.merit_active && a.merit_rank !== null && a.merit_rank !== undefined
        ? `, ${formatOrderValue(a.merit_rank, a.merit_raw, b.merit_value_type)}`
        : "";
      return `<span class="tag tag--accent">${escapeHtml(a.block)}: ${escapeHtml(a.subject + rk + mr)}</span>`;
    })
    .join("");

  const f4Tag = st.is_f4_repeater
    ? `<span class="tag tag--accent">F4 Priority (Tier 1)</span>`
    : "";
  const ext4 = (st.external_4th || []).length
    ? `<span class="tag">4th Ext: ${escapeHtml(st.external_4th.join(", "))}</span>`
    : "";
  const stR1Math =
    st.assigned_math_module === "M1" || st.assigned_math_module === "M2"
      ? st.assigned_math_module
      : st.math_module === "M1" || st.math_module === "M2"
        ? st.math_module
        : "";
  const mathOrdNote =
    st.math_order_rank !== null && st.math_order_rank !== undefined
      ? `, ${formatOrderValue(st.math_order_rank, st.math_raw_score, (b.math_summary && b.math_summary.math_value_type) || b.merit_value_type)}`
      : "";
  const mathTag = `<span class="tag${stR1Math ? " tag--accent" : ""}">Math: ${escapeHtml((stR1Math || "Core") + mathOrdNote)}</span>`;
  $("s2StudentTimetable").innerHTML = `<span class="field__label">Round 1:</span> ${f4Tag} ${slotTags} ${mathTag} ${ext4}`;

  const r1InSchool = st.round1_assignments.filter((a) => !a.is_external).map((a) => a.subject);
  const r1Set = new Set(r1InSchool);
  const hasFreeBlock = r1InSchool.length < b.n_blocks;

  // Populate Drop 1 & Drop 2 (include blank option so standalone Math module appeals are easy)
  const dropOptions = r1InSchool.map((s) => `<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  if (hasFreeBlock) {
    dropOptions.push(`<option value="${DROP_NONE}">None (add 3rd in-school)</option>`);
  }
  $("s2DropSelect").innerHTML = `<option value="">No elective change</option>` + dropOptions.join("");
  $("s2Drop2Select").innerHTML = `<option value="">None</option>` + dropOptions.join("");

  // Populate Add 1, Backup Add, and Add 2 (annotate with shifted rank & merit vs R1 cut-off)
  const availSubjs = b.subjects.filter((s) => !r1Set.has(s));
  const addOptionHtml = (s) => {
    const hints = [];
    if (st.ranks && st.ranks.length === b.subjects.length) {
      const idx = b.subjects.indexOf(s);
      if (idx >= 0) hints.push(rankOrdinal(st.ranks[idx]));
    }
    const mi = getS2MeritInfo(st.id_str, s);
    if (mi && mi.rank !== null && mi.rank !== undefined) {
      let mStr = formatOrderValue(mi.rank, mi.raw, mi.valueType);
      if (mi.cutoffRank !== null && mi.cutoffRank !== undefined) {
        mStr += mi.met ? ` <= cut #${mi.cutoffRank}` : ` > cut #${mi.cutoffRank}`;
      }
      hints.push(mStr);
    }
    const suffix = hints.length ? ` (${hints.join(", ")})` : "";
    return `<option value="${escapeHtml(s)}">${escapeHtml(s + suffix)}</option>`;
  };

  const addOpts = availSubjs.map(addOptionHtml);
  if (r1InSchool.length >= 2) {
    addOpts.push(`<option value="${ADD_EXTERNAL_3RD}">External 3rd (free block)</option>`);
  }
  $("s2AddSelect").innerHTML = `<option value="">No elective change</option>` + addOpts.join("");
  $("s2BackupSelect").innerHTML = `<option value="">None</option>` + addOpts.join("");
  $("s2Add2Select").innerHTML = `<option value="">None</option>` + addOpts.join("");

  const s2MathSel = $("s2MathAppealSelect");
  if (s2MathSel) {
    const curM1Cap = parseMathCapInput($("s2M1CapInput") ? $("s2M1CapInput").value : state.stage2.m1Cap, DEFAULT_MATH_CAP);
    const curM2Cap = parseMathCapInput($("s2M2CapInput") ? $("s2M2CapInput").value : state.stage2.m2Cap, DEFAULT_MATH_CAP);
    s2MathSel.innerHTML = buildS2MathAppealOptionsHtml(stR1Math, curM1Cap, curM2Cap);
    s2MathSel.value = "";
  }

  if (preset) {
    $("s2DropSelect").value = preset.drop_subject || "";
    $("s2AddSelect").value = preset.add_subject || "";
    $("s2BackupSelect").value = preset.backup_add || "";
    if (s2MathSel) s2MathSel.value = preset.math_appeal || "";
    $("s2NoteInput").value = preset.note || "";
    $("s2Drop2Select").value = preset.drop_subject_2 || "";
    $("s2Add2Select").value = preset.add_subject_2 || "";
    $("s2Pair2Disclosure").open = Boolean(preset.drop_subject_2 || preset.add_subject_2);
  }
  $("s2BuilderHelper").textContent = "";
}

// The same queue position or appeal ID can be reused after an import. Keep the
// exact row, the baseline and a snapshot of the queue until validation returns.
function startQueueTask(message) {
  const s = state.stage2;
  if (s.queueTask || !s.baseline) return null;
  const task = { baseline: s.baseline, rows: s.appeals, snapshot: JSON.stringify(s.appeals), edit: s.editingAppeal };
  s.queueTask = task;
  $("s2QueueProgress").textContent = message;
  $("s2AppealsBand").inert = true;
  $("btnS2SaveAppeal").disabled = true;
  $("btnS2RunOptimize").disabled = true;
  refreshPortalBridgeUI();
  return task;
}

function checkQueueTask(task) {
  const s = state.stage2;
  if (task !== s.queueTask || task.baseline !== s.baseline || task.rows !== s.appeals ||
      task.edit !== s.editingAppeal || task.snapshot !== JSON.stringify(s.appeals)) {
    throw new Error("The appeals list changed. No changes from this request were applied. Review the list and try again.");
  }
}

function finishQueueTask(task) {
  if (task !== state.stage2.queueTask) return;
  state.stage2.queueTask = null;
  $("s2QueueProgress").textContent = "";
  $("s2AppealsBand").inert = false;
  $("btnS2SaveAppeal").disabled = false;
  refreshResultValidity();
}

function focusAppealRow(appeal) {
  if (state.activeStage !== "stage-3" || !appeal) return;
  const row = state.stage2.appeals.indexOf(appeal);
  document.querySelector(`[data-edit-idx="${row}"]`)?.focus();
}

function cancelS2Edit() {
  state.stage2.editingAppeal = null;
  $("s2StudentSearch").disabled = false;
  $("s2StudentSelect").disabled = false;
  if ($("s2EditingBadge")) $("s2EditingBadge").hidden = true;
  if ($("btnS2SaveAppeal")) $("btnS2SaveAppeal").textContent = "Add appeal";
  if ($("btnS2CancelEdit")) $("btnS2CancelEdit").hidden = true;
  if ($("s2DropSelect")) $("s2DropSelect").value = "";
  if ($("s2AddSelect")) $("s2AddSelect").value = "";
  if ($("s2BackupSelect")) $("s2BackupSelect").value = "";
  if ($("s2MathAppealSelect")) $("s2MathAppealSelect").value = "";
  if ($("s2NoteInput")) $("s2NoteInput").value = "";
  if ($("s2Drop2Select")) $("s2Drop2Select").value = "";
  if ($("s2Add2Select")) $("s2Add2Select").value = "";
  if ($("s2Pair2Disclosure")) $("s2Pair2Disclosure").open = false;
  if ($("s2BuilderHelper")) $("s2BuilderHelper").textContent = "";
}

async function handleS2SaveAppeal() {
  const b = state.stage2.baseline;
  if (!b || state.stage2.queueTask) return;
  const studentId = $("s2StudentSelect").value;
  const drop1 = $("s2DropSelect").value;
  const add1 = $("s2AddSelect").value;
  const backup1 = $("s2BackupSelect").value || null;
  const mathAppeal = $("s2MathAppealSelect") ? $("s2MathAppealSelect").value : "";
  const existingEdit = state.stage2.editingAppeal;
  const override = existingEdit && existingEdit.override ? existingEdit.override : "auto";
  const sourceTag = existingEdit && existingEdit.source ? existingEdit.source : "manual";
  const note = $("s2NoteInput").value.trim();
  const drop2 = $("s2Drop2Select").value || null;
  const add2 = $("s2Add2Select").value || null;

  const helper = $("s2BuilderHelper");
  helper.classList.remove("field__helper--error");
  helper.textContent = "";

  const usedIds = new Set(state.stage2.appeals.map(ap => ap.appeal_id));
  let next = state.stage2.appeals.length + 1;
  while (usedIds.has(`AP-${String(next).padStart(3, "0")}`)) next++;
  const candidate = {
    appeal_id: existingEdit?.appeal_id || `AP-${String(next).padStart(3, "0")}`,
    student_id: studentId,
    drop_subject: drop1,
    add_subject: add1,
    backup_add: backup1,
    drop_subject_2: drop2,
    add_subject_2: add2,
    math_appeal: mathAppeal,
    override,
    note,
  };

  const task = startQueueTask("Checking appeal…");
  let savedRow = null;
  try {
    const res = await apiJson("/api/stage2/validate-appeals", {
      method: "POST",
      body: JSON.stringify({ baseline: b, appeals: [candidate] }),
    });
    checkQueueTask(task);
    if (res.validation.error_count > 0) {
      helper.classList.add("field__helper--error");
      helper.textContent = res.validation.errors[0].message;
      return;
    }
    const cleanItem = { ...res.appeals[0], source: sourceTag };
    if (existingEdit) {
      const idx = state.stage2.appeals.indexOf(existingEdit);
      if (idx < 0 || cleanItem.student_id !== existingEdit.student_id) {
        throw new Error("The original request is no longer selected. Reopen that student’s appeal.");
      }
      state.stage2.appeals[idx] = cleanItem;
      savedRow = cleanItem;
      cancelS2Edit();
      helper.textContent = `Updated appeal for ${cleanItem.student_id}.`;
    } else {
      // Avoid exact duplicate (student_id, drop_subject, add_subject, math_appeal)
      const dupIdx = state.stage2.appeals.findIndex(
        (a) =>
          a.student_id === cleanItem.student_id &&
          (a.drop_subject || "") === (cleanItem.drop_subject || "") &&
          (a.add_subject || "") === (cleanItem.add_subject || "") &&
          (a.math_appeal || "") === (cleanItem.math_appeal || "")
      );
      if (dupIdx >= 0) {
        const prevOv = state.stage2.appeals[dupIdx].override || "auto";
        const previous = state.stage2.appeals[dupIdx];
        state.stage2.appeals[dupIdx] = { ...cleanItem, appeal_id: previous.appeal_id, source: previous.source, override: prevOv, math_override: prevOv };
        helper.textContent = "Updated existing matching appeal.";
      } else {
        state.stage2.appeals.push(cleanItem);
        helper.textContent = "Appeal added to list.";
      }
      $("s2DropSelect").value = "";
      $("s2AddSelect").value = "";
      $("s2BackupSelect").value = "";
      if ($("s2MathAppealSelect")) $("s2MathAppealSelect").value = "";
      $("s2NoteInput").value = "";
      $("s2Drop2Select").value = "";
      $("s2Add2Select").value = "";
      $("s2Pair2Disclosure").open = false;
    }
    if (res.validation.warning_count > 0) {
      helper.textContent = res.validation.warnings[0].message;
    }
    renderS2QueueTable();
    updateHeaderStatus();
  } catch (err) {
    helper.classList.add("field__helper--error");
    helper.textContent = err.message;
  } finally {
    finishQueueTask(task);
    if (savedRow) focusAppealRow(savedRow);
    else if (state.activeStage === "stage-3" && b === state.stage2.baseline) {
      $(helper.classList.contains("field__helper--error") ? "s2DropSelect" : "s2StudentSearch").focus();
    }
  }
}

function buildAppealRequestCells(ap, b) {
  const st = getS2StudentById(ap.student_id);
  const stMath = st
    ? (st.assigned_math_module === "M1" || st.assigned_math_module === "M2"
        ? st.assigned_math_module
        : st.math_module === "M1" || st.math_module === "M2"
          ? st.math_module
          : "")
    : (ap.round1_math_module || "");
  const r1TextBase = st
    ? st.round1_assignments.map((a) => `${a.block}: ${a.is_external ? "Free" : a.subject}`).join(", ")
    : "";
  const r1Text = ap.math_appeal ? `${r1TextBase}${r1TextBase ? "; " : ""}Math: ${stMath || "Core"}` : r1TextBase;
  const hasElec = Boolean(ap.drop_subject && ap.add_subject);
  const mainMoveHtml = hasElec
    ? `<div class="subj-name">${escapeHtml(`${formatAppealSubjectDisplay(ap.drop_subject)} to ${formatAppealSubjectDisplay(ap.add_subject)}`)}</div>`
    : "";
  const bakHtml = ap.backup_add
    ? `<div class="merit-note">Backup: ${escapeHtml(formatAppealSubjectDisplay(ap.backup_add))}</div>`
    : "";
  const pair2Html =
    ap.drop_subject_2 && ap.add_subject_2
      ? `<div class="merit-note">2nd change: ${escapeHtml(formatAppealSubjectDisplay(ap.drop_subject_2))} to ${escapeHtml(formatAppealSubjectDisplay(ap.add_subject_2))}</div>`
      : "";
  const mathApLbl = ap.math_appeal
    ? (ap.math_appeal_display || formatMathAppealText(ap.math_appeal, stMath))
    : "";
  const mathApHtml = mathApLbl
    ? `<div class="${hasElec ? "merit-note" : "subj-name"}"><span class="tag tag--accent">Math</span> ${escapeHtml(mathApLbl)}</div>`
    : "";

  let meritCell = "—";
  if (hasElec && b && b.merit_active) {
    const mi = getS2MeritInfo(ap.student_id, ap.add_subject);
    if (mi && mi.rank !== null && mi.rank !== undefined) {
      const rankStr = formatOrderValue(mi.rank, mi.raw, mi.valueType);
      const cutStr =
        mi.cutoffRank !== null && mi.cutoffRank !== undefined
          ? ` / cut ${formatOrderValue(mi.cutoffRank, mi.cutoffRaw, mi.valueType)}`
          : "";
      const badge =
        mi.met === true
          ? `<span class="tag tag--success">Met R1</span>`
          : mi.met === false
            ? `<span class="tag tag--error">Below R1</span>`
            : "";
      meritCell = `${escapeHtml(rankStr + cutStr)} ${badge}`;
    }
  } else if (ap.math_appeal && st && st.math_order_rank !== null && st.math_order_rank !== undefined) {
    const mvt = (b && b.math_summary && b.math_summary.math_value_type) || (b && b.merit_value_type);
    meritCell = escapeHtml(`Math ${formatOrderValue(st.math_order_rank, st.math_raw_score, mvt)}`);
  }

  return { r1Text, moveHtml: `${mainMoveHtml}${bakHtml}${pair2Html}${mathApHtml}`, meritCell };
}

function renderS2QueueTable() {
  refreshResultValidity();
  updateImportUndo();
  const b = state.stage2.baseline;
  const tbody = $("s2QueueBody");
  const appeals = state.stage2.appeals;
  const clearBtn = $("btnS2ClearQueue");
  if (clearBtn) clearBtn.disabled = appeals.length === 0;

  // Source counts & per-student duplicate counts
  const srcCounts = { portal: 0, manual: 0, file: 0 };
  const stuCounts = {};
  appeals.forEach((a) => {
    const s = normalizeAppealSource(a.source);
    srcCounts[s] += 1;
    stuCounts[a.student_id] = (stuCounts[a.student_id] || 0) + 1;
  });

  const breakdownEl = $("s3SourceBreakdown");
  if (breakdownEl) {
    const bTags = [];
    if (srcCounts.portal) bTags.push(`<span class="tag tag--source-portal">${srcCounts.portal} portal</span>`);
    if (srcCounts.manual) bTags.push(`<span class="tag tag--source-manual">${srcCounts.manual} manual</span>`);
    if (srcCounts.file) bTags.push(`<span class="tag tag--source-file">${srcCounts.file} file</span>`);
    breakdownEl.innerHTML = bTags.join("");
  }

  if (!appeals.length) {
    if (tbody) {
      tbody.innerHTML = `
        <tr>
          <td colspan="6" class="muted-cell">No appeals collected yet. Pull from Student portal, add inline, or import a file.</td>
        </tr>
      `;
    }
    if ($("s2QueueMeta")) $("s2QueueMeta").textContent = "0 appeals collected";
    renderS4OverridesTable();
    return;
  }

  const distinctStu = new Set(appeals.map((a) => a.student_id)).size;
  const totalPairs = appeals.reduce(
    (acc, a) =>
      acc +
      (a.drop_subject && a.add_subject ? 1 : 0) +
      (a.drop_subject_2 && a.add_subject_2 ? 1 : 0) +
      (a.math_appeal ? 1 : 0),
    0
  );
  if ($("s2QueueMeta")) {
    $("s2QueueMeta").textContent = `${totalPairs} appeal request${totalPairs === 1 ? "" : "s"} across ${distinctStu} student${distinctStu === 1 ? "" : "s"}`;
  }

  if (tbody) {
    tbody.innerHTML = appeals
      .map((ap, idx) => {
        const { r1Text, moveHtml } = buildAppealRequestCells(ap, b);
        const dupTag = (stuCounts[ap.student_id] || 0) > 1
          ? ` <span class="tag tag--dup" title="This student has multiple entries in the appeals list">Duplicate</span>`
          : "";
        const rowCls = state.stage2.editingAppeal === ap ? ' class="is-active-row"' : "";
        return `
          <tr${rowCls}>
            <td>
              <div class="subj-name">${escapeHtml(ap.class)} #${ap.num} ${escapeHtml(ap.name)}</div>
              <div class="merit-note">${escapeHtml(ap.student_id)} ${escapeHtml(ap.chi_name || "")}</div>
            </td>
            <td>${appealSourceBadgeHtml(ap.source)}${dupTag}</td>
            <td class="s2-slots-mono">${escapeHtml(r1Text)}</td>
            <td>${moveHtml}</td>
            <td class="s2-reason-cell">${escapeHtml(ap.note || "")}</td>
            <td>
              <div class="s2-actions-cell">
                <button type="button" class="btn btn--sm" data-edit-idx="${idx}">Edit</button>
                <button type="button" class="btn btn--sm btn--ghost" data-remove-idx="${idx}">Remove</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll("button[data-edit-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.editIdx);
        const ap = state.stage2.appeals[idx];
        if (!ap) return;
        state.stage2.editingAppeal = ap;
        $("manualAppeal").open = true;
        $("s2StudentSearch").value = "";
        renderS2StudentPicker(ap.student_id);
        renderS2SelectedStudentDetails(ap);
        $("s2EditingBadge").hidden = false;
        $("btnS2SaveAppeal").textContent = "Update appeal";
        $("btnS2CancelEdit").hidden = false;
        $("s2StudentSearch").disabled = true;
        $("s2StudentSelect").disabled = true;
        renderS2QueueTable();
        $("s2DropSelect").focus();
        $("s2DropSelect").scrollIntoView({ block: "center" });
      });
    });

    tbody.querySelectorAll("button[data-remove-idx]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.removeIdx);
        const [removed] = state.stage2.appeals.splice(idx, 1);
        if (state.stage2.editingAppeal === removed) cancelS2Edit();
        renderS2QueueTable();
        updateHeaderStatus();
        focusAppealRow(state.stage2.appeals[idx] || state.stage2.appeals[idx - 1]);
      });
    });
  }

  renderS4OverridesTable();
}

function renderStage4Setup() {
  const hasBaseline = Boolean(state.stage2.baseline);
  if ($("s4EmptyState")) $("s4EmptyState").hidden = hasBaseline;
  if ($("s4SetupPanel")) $("s4SetupPanel").hidden = !hasBaseline;
  if (!hasBaseline) {
    if ($("s2ResultsSection")) $("s2ResultsSection").hidden = true;
    return;
  }
  renderS4OverridesTable();
}

function renderS4OverridesTable() {
  const b = state.stage2.baseline;
  const tbody = $("s4OverridesBody");
  const appeals = state.stage2.appeals;
  const countTag = $("s4OverrideCountTag");
  const metaEl = $("s4OverrideMeta");
  const skipBtn = $("btnS4SkipToRosters");
  const locked = officialAppeals();
  $("s4RulesHeading").textContent = locked ? "Rules & academic merit" : "Rules & per-appeal overrides";
  $("decisionRuleHeading").textContent = locked ? "Appeals in academic merit order" : "Per-appeal overrides";
  $("btnS2PrioMax").disabled = locked;
  tbody.closest("table").querySelector("th:nth-child(6)").textContent = locked ? "Priority" : "Override";

  if (countTag) {
    countTag.textContent = `${appeals.length} appeal${appeals.length === 1 ? "" : "s"}`;
  }
  if (skipBtn) {
    skipBtn.hidden = appeals.length > 0 || !b;
  }

  if (!tbody) return;
  if (!appeals.length) {
    tbody.innerHTML = `
      <tr>
        <td colspan="7" class="muted-cell">No appeals in the queue. Generate the final result to confirm the original allocation. Exporting rosters alone does not confirm it.</td>
      </tr>
    `;
    if (metaEl) metaEl.textContent = "0 appeals queued";
    return;
  }

  const stuCounts = {};
  appeals.forEach((a) => {
    stuCounts[a.student_id] = (stuCounts[a.student_id] || 0) + 1;
  });

  const forcedAppr = locked ? 0 : appeals.filter((a) => a.override === "force_approve").length;
  const forcedRej = locked ? 0 : appeals.filter((a) => a.override === "force_reject").length;
  const distinctStu = new Set(appeals.map((a) => a.student_id)).size;
  const forcedNote =
    forcedAppr || forcedRej ? `, ${forcedAppr} force approve, ${forcedRej} force reject` : "";
  if (metaEl) {
    metaEl.textContent = `${appeals.length} appeal${appeals.length === 1 ? "" : "s"} across ${distinctStu} student${distinctStu === 1 ? "" : "s"}${forcedNote}`;
  }

  tbody.innerHTML = appeals
    .map((ap, idx) => {
      const { r1Text, moveHtml, meritCell } = buildAppealRequestCells(ap, b);
      const dupTag = (stuCounts[ap.student_id] || 0) > 1
        ? ` <span class="tag tag--dup">Duplicate</span>`
        : "";
      return `
        <tr>
          <td>
            <div class="subj-name">${escapeHtml(ap.class)} #${ap.num} ${escapeHtml(ap.name)}</div>
            <div class="merit-note">${escapeHtml(ap.student_id)} ${escapeHtml(ap.chi_name || "")}</div>
          </td>
          <td>${appealSourceBadgeHtml(ap.source)}${dupTag}</td>
          <td class="s2-slots-mono">${escapeHtml(r1Text)}</td>
          <td>${moveHtml}</td>
          <td class="num">${meritCell}</td>
          <td>
              ${locked ? "Academic merit" : `<select class="select s2-override-select" aria-label="Override for ${escapeHtml(ap.name)}" data-override-idx="${idx}">
              <option value="auto" ${ap.override === "auto" || !ap.override ? "selected" : ""}>Auto</option>
              <option value="force_approve" ${ap.override === "force_approve" ? "selected" : ""}>Force approve</option>
              <option value="force_reject" ${ap.override === "force_reject" ? "selected" : ""}>Force reject</option>
              </select>`}
          </td>
          <td class="s2-reason-cell">${escapeHtml(ap.note || "")}</td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll("select[data-override-idx]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const idx = Number(sel.dataset.overrideIdx);
      state.stage2.appeals[idx].override = sel.value;
      state.stage2.appeals[idx].math_override = sel.value;
      updateImportUndo();
      refreshResultValidity();
      renderS4OverridesTable();
      tbody.querySelector(`[data-override-idx="${idx}"]`).focus({ preventScroll: true });
    });
  });
}

async function handleS2Round1Upload(file) {
  clearAlert();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/stage2/parse-round1", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: b64 }),
    });
    if (!confirmBaselineReplacement()) return;
    state.stage2.orderRawFile = null;
    state.stage2.orderFormulaDraft = createEmptyFormulaDraft();
    applyStage2Baseline(data.baseline, []);
  } catch (err) {
    showAlert("Could not parse Round 1 result file", err.message);
  }
}

async function handleS2ChoicesUpload(file) {
  if (!state.stage2.baseline) {
    showAlert("Load Round 1 baseline first", "Select a timetable in Plan & allocate or upload a Round 1 workbook before attaching choices.");
    return;
  }
  clearAlert();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/stage2/attach-choices", {
      method: "POST",
      body: JSON.stringify({ baseline: state.stage2.baseline, filename: file.name, content_base64: b64 }),
    });
    applyStage2Baseline(data.baseline, null);
  } catch (err) {
    showAlert("Could not attach student choices", err.message);
  }
}

async function parseS2OrderFromSource(source, { resetFormulas = true } = {}) {
  if (!state.stage2.baseline) {
    showAlert("Load Round 1 baseline first", "Select a timetable in Plan & allocate or upload a Round 1 workbook before attaching allocation order.");
    return;
  }
  clearAlert();
  try {
    const payload = {
      baseline: state.stage2.baseline,
      filename: source.filename,
      format_hint: $("s2OrderFormatSelect").value,
      value_type: $("s2OrderValueTypeSelect").value,
    };
    if (source.base64) payload.content_base64 = source.base64;
    if (source.text !== undefined) payload.text = source.text;
    const prevOrd = state.stage2.baseline.order;
    if (
      !resetFormulas
      && prevOrd
      && prevOrd.detected_format === "master_marksheet"
      && prevOrd.is_customized
      && (payload.format_hint === "auto" || payload.format_hint === "master_marksheet")
    ) {
      const { overrides, tieBreaker } = buildFormulaOverridesPayload(prevOrd, state.stage2.orderFormulaDraft);
      payload.formula_overrides = overrides;
      payload.tie_breaker = tieBreaker;
    }
    const data = await apiJson("/api/stage2/attach-order", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.stage2.orderRawFile = source;
    if (resetFormulas) {
      state.stage2.orderFormulaDraft = createEmptyFormulaDraft();
    }
    applyStage2Baseline(data.baseline, null, { preserveFormulaOpen: !resetFormulas });
  } catch (err) {
    showAlert("Could not attach allocation order", err.message);
  }
}

async function handleS2OrderUpload(file) {
  try {
    const b64 = await readFileAsBase64(file);
    await parseS2OrderFromSource({ filename: file.name, base64: b64 });
  } catch (err) {
    showAlert("Could not read allocation order file", err.message);
  }
}

function updateImportUndo() {
  const s = state.stage2;
  if (s.importUndo && s.importUndo.after !== JSON.stringify(s.appeals)) s.importUndo = null;
  $("btnS2UndoImport").hidden = !s.importUndo;
}

function undoAppealImport() {
  updateImportUndo();
  const s = state.stage2;
  if (!s.importUndo || s.queueTask) return;
  s.appeals = s.importUndo.before;
  s.importUndo = null;
  cancelS2Edit();
  renderS2QueueTable();
  $("s2AppealValidationBox").hidden = false;
  $("s2AppealValidationBox").classList.add("alert--info");
  $("s2AppealValidationTitle").textContent = "Import undone";
  $("s2AppealValidationBody").textContent = "The previous appeals and overrides have been restored.";
  $("s2AppealValidationBox").focus();
}

async function handleS2ImportAppealsSource(source) {
  const b = state.stage2.baseline;
  if (!b) {
    showAlert("Load Round 1 baseline first", "Load a Round 1 baseline before importing appeals.");
    return;
  }
  const task = startQueueTask("Checking the import…");
  if (!task) return;
  const replace = $("s2ImportReplaceCheck").checked;
  const box = $("s2AppealValidationBox");
  box.hidden = true;
  clearAlert();
  try {
    const payload = { baseline: b, filename: source.filename };
    if (source.file) payload.content_base64 = await readFileAsBase64(source.file);
    if (source.text !== undefined) payload.text = source.text;
    const res = await apiJson("/api/stage2/parse-appeals", {
      method: "POST",
      body: JSON.stringify(payload),
    });

    checkQueueTask(task);
    const incoming = res.appeals || [];
    const mergedRes = mergeAppealsWithSource(task.rows, incoming, "file", { replace });
    const val = res.validation || {};
    const rejected = val.error_count || 0;
    const count = task.rows.length;
    if (incoming.length && (rejected || (replace && (count || task.edit)))) {
      const message = [
        replace
          ? `Replace ${count} existing appeal rows with ${mergedRes.added} valid rows?`
          : `Keep ${count} existing appeal rows and add ${mergedRes.added} valid rows?`,
        `${rejected} invalid rows will be skipped.`,
        replace ? "Existing overrides and open edits will be removed." : `${mergedRes.skippedDup} duplicates will be skipped.`,
        "Cancel to keep the current list.",
      ];
      if (!window.confirm(message.join("\n"))) return;
    }
    if (incoming.length && (replace || mergedRes.added)) {
      state.stage2.importUndo = { before: structuredClone(task.rows), after: JSON.stringify(mergedRes.merged) };
      state.stage2.appeals = mergedRes.merged;
      if (replace) cancelS2Edit();
      $("s2ImportReplaceCheck").checked = false;
    }
    const dupNote = mergedRes.skippedDup ? `, ${mergedRes.skippedDup} duplicate(s) skipped` : "";
    if (!incoming.length || val.error_count > 0 || val.warning_count > 0) {
      box.hidden = false;
      box.classList.toggle("alert--info", incoming.length > 0 && !rejected);
      $("s2AppealValidationTitle").textContent = !incoming.length
        ? `No valid appeals. All ${count} existing rows kept.`
        : `Imported ${mergedRes.added} valid appeal(s)` +
        dupNote +
        (val.error_count ? `, ${val.error_count} invalid row(s) skipped` : "") +
        (val.warning_count ? `, ${val.warning_count} warning(s)` : "");
      const msgs = [
        ...(val.errors || []).slice(0, 6).map((e) => `Row ${e.row} (${e.student}): ${e.message}`),
        ...(val.warnings || []).slice(0, 4).map((w) => `Row ${w.row} (${w.student}): ${w.message}`),
      ];
      $("s2AppealValidationBody").textContent = msgs.join(" ");
    } else {
      box.hidden = false;
      box.classList.add("alert--info");
      $("s2AppealValidationTitle").textContent = `Imported ${mergedRes.added} appeal(s)${dupNote}`;
      $("s2AppealValidationBody").textContent = "All appeal rows passed strict Round 1 validation.";
    }

    renderS2QueueTable();
    updateHeaderStatus();
  } catch (err) {
    showAlert("Could not import appeals", err.message);
  } finally {
    finishQueueTask(task);
    if (!box.hidden && state.activeStage === "stage-3") box.focus();
  }
}

async function handleS2LoadSample() {
  clearAlert();
  const btn = $("btnS2LoadSample");
  const origTxt = btn ? btn.textContent : "Sample appeals";
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = `<span class="btn__spinner" aria-hidden="true"></span>Loading sample...`;
  }
  try {
    const data = await apiJson("/api/stage2/sample");
    if (!confirmBaselineReplacement({ sample: true })) return;
    state.stage2.orderRawFile = null;
    state.stage2.orderFormulaDraft = createEmptyFormulaDraft();
    const stayStage4 = state.activeStage === "stage-4";
    applyStage2Baseline(data.baseline, data.appeals || []);
    setActiveStage(stayStage4 ? "stage-4" : "stage-3", true);
  } catch (err) {
    showAlert("Could not load sample appeals", err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = origTxt;
    }
  }
}

// Only the editable inputs need a snapshot. A baseline replacement always resets the solve.
function appealInputs() {
  const s = state.stage2;
  return {
    appeals: officialAppeals() ? s.appeals.map(ap => ({ ...ap, override: "auto", math_override: "auto" })) : s.appeals,
    block_swap_mode: s.blockSwapMode,
    appeal_priority_mode: s.appealPriorityMode,
    class_caps_override: s.capsOverride,
    m1_cap: s.m1Cap,
    m2_cap: s.m2Cap,
  };
}

function isRound1Outdated() {
  return state.resultsStale && (!state.stage2.baseline || Boolean(state.stage2.baselineScenario));
}

function isFinalOutdated() {
  return Boolean(state.stage2.results && (isRound1Outdated()
    || state.stage2.solvedInputs !== JSON.stringify(appealInputs())));
}

function refreshResultValidity() {
  const staleRound1 = isRound1Outdated();
  const staleFinal = isFinalOutdated();
  $("s3Outdated").hidden = !staleRound1;
  $("s4Outdated").hidden = !(staleRound1 || staleFinal);
  $("s4Outdated").querySelector("button").hidden = !staleRound1;
  $("s4OutdatedText").textContent = staleRound1
    ? "The inputs changed. Generate the allocation again before processing appeals."
    : "Appeals or rules changed. Generate the final result again to update the rosters.";
  $("btnS2RunOptimize").disabled = state.stage2.solving || Boolean(state.stage2.queueTask) || staleRound1;
  if (staleFinal) setS2SetupCollapsed(false);
  $("s2ResultsSection").hidden = !state.stage2.results || staleFinal || state.stage2.solving;
  updateHeaderStatus();
  refreshPortalBridgeUI();
  if (state.activeStage === "stage-5") renderStage5();
}

async function handleS2RunOptimize() {
  const b = state.stage2.baseline;
  if (!b || state.stage2.solving || state.stage2.queueTask || isRound1Outdated()) return;
  clearAlert();
  state.stage2.solving = true;

  const btn = $("btnS2RunOptimize");
  btn.disabled = true;
  btn.innerHTML = `<span class="btn__spinner" aria-hidden="true"></span>Solving…`;

  $("s2ResultsSection").hidden = true;
  $("s2LoadingState").hidden = false;
  $("s2LoadingMessage").textContent = "Solving appeals…";

  try {
    const inputs = appealInputs();
    const snapshot = JSON.stringify(inputs);
    const res = await apiJson("/api/stage2/solve", {
      method: "POST",
      body: JSON.stringify({ baseline: b, ...inputs }),
    });
    if (b !== state.stage2.baseline) return;
    if (isRound1Outdated() || snapshot !== JSON.stringify(appealInputs())) {
      throw new Error("Appeals or rules changed while solving. Generate the final result again.");
    }
    state.stage2.solvedInputs = snapshot;
    state.stage2.results = res;
    state.stage5.publishedSource = null;
    state.stage5.savedUpload = null;
    state.stage5.sourcePref = "auto";
    $("btnS2ToggleSetup").hidden = false;
    setS2SetupCollapsed(true);
    renderStage2Results();
    if (state.activeStage === "stage-4") {
      $("s2ResultsHeading").setAttribute("aria-description", `${res.appeal_audit.length} appeal decisions`);
      $("s2ResultsHeading").focus({ preventScroll: true });
      $("s2ResultsSection").scrollIntoView({ block: "start" });
    }
    updateHeaderStatus();
    syncUrlState();
  } catch (err) {
    if (b !== state.stage2.baseline) return;
    const title = err.status === 409 ? "Conflicting Force Approve overrides or class capacity" : "Final appeal optimization failed";
    showAlert(title, err.message);
  } finally {
    state.stage2.solving = false;
    refreshResultValidity();
    btn.textContent = "Generate final result";
    $("s2LoadingState").hidden = true;
  }
}

function renderStage2Results() {
  const res = state.stage2.results;
  if (!res) return;
  const sm = res.summary;
  const k = res.n_blocks;

  $("s2EmptyState").hidden = true;
  $("s2ResultsSection").hidden = false;
  refreshPortalBridgeUI();

  const swapTxt = res.block_swap_mode === "allow_block_swaps" ? "Allow block swaps" : "Lock blocks";
  const prioTxt = res.appeal_priority_mode === "merit_priority" ? "Merit order" : "Most appeals";
  $("s2SolveNote").textContent =
    `${swapTxt}, ${prioTxt}, ${res.solve_seconds}s (${sm.total_changed_students} student${sm.total_changed_students === 1 ? "" : "s"} updated)`;

  // 1. KPI Strip
  const topDelta = sm.topk_seats_delta;
  const topDeltaStr = topDelta > 0 ? `+${topDelta}` : String(topDelta);
  $("s2KpiRow").innerHTML = `
    <div class="kpi-item">
      <span class="kpi-item__label">Granted appeals</span>
      <span class="kpi-item__value">${sm.granted_appeals}/${sm.total_appeals}</span>
      <span class="kpi-item__detail">${sm.granted_pct}%, ${sm.granted_primary} primary, ${sm.granted_backup} backup${sm.granted_forced ? `, ${sm.granted_forced} forced` : ""}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Direct vs swap chains</span>
      <span class="kpi-item__value">${sm.direct_fills} / ${sm.swap_chains}</span>
      <span class="kpi-item__detail">${sm.direct_fills} direct, ${sm.swap_chains} via swap chain</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Non-appealing kept</span>
      <span class="kpi-item__value">${sm.non_appealing_kept_pct}%</span>
      <span class="kpi-item__detail">${sm.non_appealing_subjects_kept}/${sm.non_appealing_students} subjects unchanged</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Block moves only</span>
      <span class="kpi-item__value">${sm.silent_block_shifts_students}</span>
      <span class="kpi-item__detail">${sm.silent_block_shifts_slots} period slot${sm.silent_block_shifts_slots === 1 ? "" : "s"} moved</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Top-${k} (R1 to Final)</span>
      <span class="kpi-item__value">${sm.round1_topk_seats} to ${sm.final_topk_seats}</span>
      <span class="kpi-item__detail">${topDeltaStr} seats (${sm.round1_topk_pct}% to ${sm.final_topk_pct}%)</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Appeal merit conflicts</span>
      <span class="kpi-item__value">${sm.appellant_envy_count}</span>
      <span class="kpi-item__detail">${res.appeal_priority_mode === "merit_priority" ? "Merit checked" : "Audited swap-outs"}</span>
    </div>
  `;

  // Update filter button counts
  const allCnt = (res.appeal_audit || []).length;
  const grantCnt = (res.appeal_audit || []).filter((a) => a.granted).length;
  const declCnt = allCnt - grantCnt;
  $("s2KpiRow").hidden = !allCnt;
  $("s2PanelAudit").querySelector(".filter-bar").hidden = !allCnt;
  $("s2AuditBody").closest(".table-wrap").hidden = !allCnt;
  $("emptyAudit").hidden = Boolean(allCnt);
  $("emptyAudit").textContent = allCnt ? "" :
    `${appealWindow() && !state.stage2.lastPull ? "No appeals loaded. Pull requests from Review appeals." : "No appeals received."} Allocations unchanged for ${studentCount(res.students.length - (sm.total_changed_students || 0))}.`;
  $("btnS2FilterAll").textContent = `All (${allCnt})`;
  $("btnS2FilterGranted").textContent = `Granted (${grantCnt})`;
  $("btnS2FilterDeclined").textContent = `Declined (${declCnt})`;

  renderS2AuditTable();
  renderS2ChangesTable();
  renderS2EnrollmentViews();
  populateS2StudentFilters();
  renderS2StudentsTable();
  setActiveS2Tab(state.stage2.activeTab, false);
}

function statusBadgeHtml(item) {
  const clsMap = {
    granted: "tag--success",
    swapped: "tag--swap",
    backup_granted: "tag--backup",
    forced: "tag--forced",
    declined: "tag--error",
  };
  const cls = clsMap[item.status] || "";
  return `<span class="tag ${cls}">${escapeHtml(item.status_label)}</span>`;
}

function renderS2AuditTable() {
  const res = state.stage2.results;
  if (!res) return;
  const f = state.stage2.auditFilter;
  if (!res.appeal_audit?.length) {
    $("s2AuditBody").replaceChildren();
    $("s2AuditCount").textContent = "";
    return;
  }
  const q = ($("s2AuditSearch").value || "").trim().toLowerCase();

  const rows = (res.appeal_audit || []).filter((item) => {
    if (f === "granted" && !item.granted) return false;
    if (f === "declined" && item.granted) return false;
    if (q) {
      const hay = `${item.class} #${item.num} ${item.student_id} ${item.name} ${item.chi_name} ${item.drop_display} ${item.add_display} ${item.backup_display} ${item.status_label} ${item.explanation}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  $("s2AuditCount").textContent = `Showing ${rows.length} of ${(res.appeal_audit || []).length} appeal requests`;

  if (!rows.length) {
    $("s2AuditBody").innerHTML = `<tr><td colspan="7"><span class="merit-note">No appeal rows match this filter.</span></td></tr>`;
    return;
  }

  $("s2AuditBody").innerHTML = rows
    .map((item) => {
      const isMathAp = item.appeal_kind === "math";
      const reqMove = isMathAp
        ? (item.math_appeal_display || `${item.drop_display} to ${item.add_display}`)
        : `${item.drop_display} to ${item.add_display}`;
      const kindBadge = isMathAp ? `<span class="tag tag--accent">Math</span> ` : "";
      const bakLine = item.backup_display ? `<div class="merit-note">Backup: ${escapeHtml(item.backup_display)}</div>` : "";
      const ovLine = item.override !== "auto" ? `<div class="merit-note">Override: ${escapeHtml(item.override)}</div>` : "";

      const showMerit = isMathAp
        ? Boolean((res.math_summary && res.math_summary.has_math_order) && item.add_merit_display)
        : Boolean(res.merit_active && item.add_merit_display);
      let meritHtml = "—";
      if (showMerit) {
        const cutLine = item.add_r1_cutoff_display
          ? `<span class="s2-merit-cut">cut ${escapeHtml(item.add_r1_cutoff_display)}</span>`
          : "";
        const metBadge =
          item.met_r1_cutoff === true
            ? `<div class="tag tag--success">Met R1 cut-off</div>`
            : item.met_r1_cutoff === false
              ? `<div class="tag tag--error">Below R1 cut-off</div>`
              : "";
        meritHtml = `<div><span class="s2-merit-line">${escapeHtml(item.add_merit_display)}</span>${cutLine}</div>${metBadge}`;
      } else if (item.drop_pref_rank && item.add_pref_rank) {
        meritHtml = `<span class="merit-note">${rankOrdinal(item.drop_pref_rank)} to ${rankOrdinal(item.add_pref_rank)}</span>`;
      }
      const r1Slots = String(item.round1_slots_str || "").replace(/\s*·\s*/g, ", ");
      const finalSlots = String(item.final_slots_str || "").replace(/\s*·\s*/g, ", ");
      const explanationText = String(item.explanation || "").replace(/\s*->\s*/g, " to ");

      return `
        <tr>
          <td>
            <div class="subj-name">${escapeHtml(item.class)} #${item.num} ${escapeHtml(item.name)}</div>
            <div class="merit-note">${escapeHtml(item.student_id)} ${escapeHtml(item.chi_name || "")}</div>
          </td>
          <td class="s2-slots-mono">${escapeHtml(r1Slots)}</td>
          <td>
            <div class="subj-name">${kindBadge}${escapeHtml(reqMove)}</div>
            ${bakLine}
            ${ovLine}
          </td>
          <td class="num">${meritHtml}</td>
          <td>${statusBadgeHtml(item)}</td>
          <td class="s2-slots-mono">${escapeHtml(finalSlots)}</td>
          <td class="s2-reason-cell">${escapeHtml(explanationText)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderS2ChangesTable() {
  const res = state.stage2.results;
  if (!res) return;
  const f = state.stage2.changesFilter;
  const allChg = res.timetable_changes || [];
  const isAppealChg = (c) => c.change_type === "appeal_subject_change" || c.change_type === "math_module_change";
  const rows = allChg.filter((c) => {
    if (f === "all") return true;
    if (f === "appeal_subject_change") return isAppealChg(c);
    return c.change_type === f;
  });

  const appealCnt = allChg.filter(isAppealChg).length;
  const silentCnt = allChg.filter((c) => c.change_type === "silent_block_reslot").length;
  $("btnS2ChgAll").textContent = `All (${allChg.length})`;
  $("btnS2ChgAppeals").textContent = `Subject changes (${appealCnt})`;
  $("btnS2ChgSilent").textContent = `Block moves (${silentCnt})`;
  $("s2ChangesCount").textContent = `Showing ${rows.length} of ${allChg.length} changed student${allChg.length === 1 ? "" : "s"}`;

  if (!rows.length) {
    $("s2ChangesBody").innerHTML = `<tr><td colspan="6"><span class="merit-note">No timetable changes in this category.</span></td></tr>`;
    return;
  }

  $("s2ChangesBody").innerHTML = rows
    .map((ch) => {
      const badgeCls =
        ch.change_type === "appeal_subject_change"
          ? "tag--success"
          : ch.change_type === "math_module_change"
            ? "tag--accent"
            : "tag--swap";
      const chgLabel = String(ch.subject_change_str || "").replace(/\s*->\s*/g, " to ");
      const r1Slots = String(ch.round1_slots_str || "").replace(/\s*·\s*/g, ", ");
      const finalSlots = String(ch.final_slots_str || "").replace(/\s*·\s*/g, ", ");
      const reasonTxt = String(ch.reason || "").replace(/\s*->\s*/g, " to ");
      return `
        <tr>
          <td><span class="tag ${badgeCls}">${escapeHtml(ch.change_label)}</span></td>
          <td>
            <div class="subj-name">${escapeHtml(ch.class)} #${ch.num} ${escapeHtml(ch.name)}</div>
            <div class="merit-note">${escapeHtml(ch.student_id)} ${escapeHtml(ch.chi_name || "")}</div>
          </td>
          <td class="subj-name">${escapeHtml(chgLabel)}</td>
          <td class="s2-slots-mono">${escapeHtml(r1Slots)}</td>
          <td class="s2-slots-mono">${escapeHtml(finalSlots)}</td>
          <td class="s2-reason-cell">${escapeHtml(reasonTxt)}</td>
        </tr>
      `;
    })
    .join("");
}

function renderS2EnrollmentViews() {
  const res = state.stage2.results;
  if (!res) return;

  // Visual block columns with Round 1 -> Final delta & remaining vacancies
  const blkExtCounts = res.block_external_counts || {};
  $("s2BlocksGrid").innerHTML = res.block_names
    .map((bn, bIdx) => {
      const classes = (res.blocks && res.blocks[bn]) || [];
      const totalEnr = classes.reduce((a, c) => a + c.enrolled, 0);
      const totalCap = classes.reduce((a, c) => a + c.cap, 0);
      const extCnt = Number(blkExtCounts[bn] || 0);
      const headSummary = res.has_external_electives
        ? `${totalEnr} in-school, ${extCnt} external`
        : `${classes.length} classes, ${totalEnr}/${totalCap} seats`;

      const rowsHtml = classes
        .map((c) => {
          const ratio = Math.min(1, c.cap ? c.enrolled / c.cap : 0);
          let deltaHtml = "";
          if (c.delta !== null && c.delta !== undefined) {
            const dStr = c.delta > 0 ? `+${c.delta}` : String(c.delta);
            const dCls = c.delta > 0 ? "delta-pos" : c.delta < 0 ? "delta-neg" : "merit-note";
            deltaHtml = ` <span class="${dCls}">(${dStr})</span>`;
          }
          const vacTxt = c.vacancies > 0 ? `${c.vacancies} open` : "Full";
          return `
            <div class="block-row">
              <div class="block-row__top">
                <span class="block-row__subj">${escapeHtml(c.section_label)}</span>
                <span class="block-row__size">${c.enrolled}/${c.cap}${deltaHtml}, ${vacTxt}</span>
              </div>
              <div class="cap-bar" aria-hidden="true">
                <div class="cap-bar__fill" style="transform: scaleX(${ratio.toFixed(4)})"></div>
              </div>
            </div>
          `;
        })
        .join("");

      const extRow =
        res.has_external_electives && extCnt > 0
          ? `<div class="block-row block-row--external"><div class="block-row__top"><span class="block-row__subj">External / Free</span><span class="block-row__size">${extCnt} student${extCnt === 1 ? "" : "s"}</span></div></div>`
          : "";

      return `
        <div class="block-col block-col--b${bIdx % 5}">
          <div class="block-col__head">
            <span class="block-col__name">${escapeHtml(bn)}</span>
            <span class="block-col__count">${escapeHtml(headSummary)}</span>
          </div>
          <div class="block-rows">${rowsHtml}${extRow}</div>
        </div>
      `;
    })
    .join("");

  // Extended Mathematics (M1 / M2) updated enrollment & cut-offs
  const s2MathPanel = $("s2MathSummaryPanel");
  const s2Ms = res.math_summary || null;
  if (s2MathPanel && s2Ms && (s2Ms.has_math_data || s2Ms.m1_cap !== DEFAULT_MATH_CAP || s2Ms.m2_cap !== DEFAULT_MATH_CAP)) {
    const mvt = s2Ms.math_value_type || res.merit_value_type;
    const mTags = [
      `<span class="tag ${s2Ms.has_math_order ? "tag--accent" : ""}">${escapeHtml(s2Ms.priority_source || "Preferences only")}</span>`,
    ];
    if ((s2Ms.appeals_total || 0) > 0) {
      mTags.push(`<span class="tag">Math appeals: ${s2Ms.appeals_granted || 0}/${s2Ms.appeals_total}</span>`);
      if ((s2Ms.swap_chains || 0) > 0) {
        mTags.push(`<span class="tag tag--swap">${s2Ms.swap_chains} swapped</span>`);
      }
      if (s2Ms.has_math_order) {
        mTags.push(`<span class="tag tag--success">Math envy: ${s2Ms.math_appellant_envy_count || 0}</span>`);
      }
    }
    $("s2MathSummaryMeta").innerHTML = mTags.join("");
    $("s2MathSummaryBody").innerHTML = [
      { mod: "M1", key: "m1" },
      { mod: "M2", key: "m2" },
    ]
      .map(({ mod, key }) => {
        const capV = Number(s2Ms[`${key}_cap`] ?? DEFAULT_MATH_CAP);
        const r1E = Number(s2Ms[`r1_${key}_enrolled`] ?? 0);
        const finE = Number(s2Ms[`${key}_enrolled`] ?? 0);
        const dV = finE - r1E;
        const dStr = dV > 0 ? `+${dV}` : String(dV);
        const dCls = dV > 0 ? "delta-pos" : dV < 0 ? "delta-neg" : "";
        const vac = Math.max(0, capV - finE);
        const fillStr = capV === 0 ? "Closed" : `${s2Ms[`${key}_utilization_pct`] ?? 0}%`;
        const r1Cut =
          s2Ms.has_math_order && s2Ms[`r1_${key}_cutoff_rank`] !== null && s2Ms[`r1_${key}_cutoff_rank`] !== undefined
            ? formatOrderValue(s2Ms[`r1_${key}_cutoff_rank`], s2Ms[`r1_${key}_cutoff_raw`], mvt)
            : "—";
        const finCut =
          s2Ms.has_math_order && s2Ms[`${key}_cutoff_rank`] !== null && s2Ms[`${key}_cutoff_rank`] !== undefined
            ? formatOrderValue(s2Ms[`${key}_cutoff_rank`], s2Ms[`${key}_cutoff_raw`], mvt)
            : "—";
        return `
          <tr>
            <td class="subj-name">${mod}</td>
            <td class="num">${r1E}</td>
            <td class="num">${finE}</td>
            <td class="num ${dCls}">${dStr}</td>
            <td class="num">${capV}</td>
            <td class="num">${vac}</td>
            <td class="num">${escapeHtml(fillStr)}</td>
            <td class="num">${escapeHtml(r1Cut)}</td>
            <td class="num">${escapeHtml(finCut)}</td>
          </tr>
        `;
      })
      .join("");
    s2MathPanel.hidden = false;
  } else if (s2MathPanel) {
    s2MathPanel.hidden = true;
  }

  // Tabular enrollment delta
  $("s2EnrollmentBody").innerHTML = (res.class_enrollment || [])
    .map((item) => {
      const dStr = item.delta > 0 ? `+${item.delta}` : String(item.delta);
      const dCls = item.delta > 0 ? "delta-pos" : item.delta < 0 ? "delta-neg" : "";
      const cutStr =
        res.merit_active && item.final_cutoff_rank !== null && item.final_cutoff_rank !== undefined
          ? formatOrderValue(item.final_cutoff_rank, item.final_cutoff_raw, res.merit_value_type)
          : "—";
      return `
        <tr>
          <td>${escapeHtml(item.block)}</td>
          <td class="subj-name">${escapeHtml(item.section_label)}</td>
          <td class="num">${item.round1_enrolled}</td>
          <td class="num">${item.final_enrolled}</td>
          <td class="num ${dCls}">${dStr}</td>
          <td class="num">${item.cap}</td>
          <td class="num">${item.vacancies}</td>
          <td class="num">${item.utilization_pct}%</td>
          <td class="num">${escapeHtml(cutStr)}</td>
        </tr>
      `;
    })
    .join("");
}

function populateS2StudentFilters() {
  const res = state.stage2.results;
  if (!res) return;
  const clsSel = $("s2FilterClassSelect");
  const prev = clsSel.value;
  const classes = Array.from(new Set((res.students || []).map((s) => s.class)));
  clsSel.innerHTML = `<option value="all">All classes</option>` + classes.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
  if (classes.includes(prev)) clsSel.value = prev;
}

function renderS2StudentsTable() {
  const res = state.stage2.results;
  if (!res) return;
  const k = res.n_blocks;
  const clsF = $("s2FilterClassSelect").value;
  const chgF = $("s2FilterChangeSelect").value;
  const q = ($("s2SearchStudentInput").value || "").trim().toLowerCase();

  const filtered = (res.students || []).filter((st) => {
    if (clsF !== "all" && st.class !== clsF) return false;
    if (chgF === "changed" && st.change_status === "Unchanged") return false;
    else if (chgF === "Math Module Changed" && !st.math_changed && st.change_status !== "Math Module Changed") return false;
    else if (chgF !== "all" && chgF !== "changed" && chgF !== "Math Module Changed" && st.change_status !== chgF) return false;
    if (q) {
      const hay = `${st.id_str} ${st.name} ${st.chi_name} ${st.class} ${st.change_status} ${st.math_module || ""} ${st.round1_math_module || ""} ${st.math_module_choice || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  $("s2StudentsCount").textContent = `Showing ${filtered.length} of ${res.n_students} students`;

  const s2Students = res.students || [];
  const hasMath = s2Students.some((s) =>
    Boolean(String(s.assigned_math_module || s.round1_math_module || s.math_module || s.math_module_choice || "").trim())
  );
  const hasReduced = s2Students.some((s) => (s.required_electives || k) < k);
  const primaryColLabel = hasReduced ? "Primary" : `Top-${k}`;

  $("s2StudentsHead").innerHTML = `
    <tr>
      <th scope="col">Class</th>
      <th scope="col" class="num">#</th>
      <th scope="col">ID</th>
      <th scope="col">Name</th>
      <th scope="col">姓名</th>
      <th scope="col">Status</th>
      ${res.block_names.map((bn) => `<th scope="col">${escapeHtml(bn)}</th>`).join("")}
      <th scope="col">External</th>
      ${hasMath ? `<th scope="col">Math</th>` : ""}
      <th scope="col" class="num">${primaryColLabel}</th>
    </tr>
  `;

  $("s2StudentsBody").innerHTML = filtered
    .map((st) => {
      const stK = st.required_electives || k;
      const statusBadge =
        st.change_status === "Appeal Changed" || st.change_status === "Appeal + Math"
          ? `<span class="tag tag--success">${escapeHtml(st.change_status)}</span>`
          : st.change_status === "Math Module Changed"
            ? `<span class="tag tag--accent">Math Changed</span>`
            : st.change_status === "Silent Block Re-slot" || st.change_status === "Math + Re-slot"
              ? `<span class="tag tag--swap">${escapeHtml(st.change_status === "Silent Block Re-slot" ? "Silent Re-slot" : st.change_status)}</span>`
              : `<span class="merit-note">Unchanged</span>`;
      const blkCells = st.assignments
        .map((a) => {
          const tdCls = a.changed ? ' class="is-changed-slot"' : "";
          if (a.is_external) {
            return `<td${tdCls}><span class="subj-cell"><span>${escapeHtml(a.subject)}</span><span class="rank-pill rank-pill--ext">${escapeHtml(a.rank_ordinal)}</span></span></td>`;
          }
          const pillCls =
            a.rank === null || a.rank === undefined
              ? ""
              : a.rank <= stK
                ? "rank-pill--top"
                : a.rank === stK + 1
                  ? "rank-pill--miss"
                  : "rank-pill--tail";
          const rkHtml = a.rank_ordinal ? `<span class="rank-pill ${pillCls}">${escapeHtml(a.rank_ordinal)}</span>` : "";
          return `<td${tdCls}><span class="subj-cell"><span>${escapeHtml(a.subject)}</span>${rkHtml}</span></td>`;
        })
        .join("");

      return `
        <tr>
          <td>${escapeHtml(st.class)}</td>
          <td class="num">${st.num}</td>
          <td class="num">${escapeHtml(st.id_str)}</td>
          <td>${escapeHtml(st.name)}</td>
          <td>${escapeHtml(st.chi_name)}</td>
          <td>${statusBadge}</td>
          ${blkCells}
          <td>${st.external_elective ? `<span class="tag">${escapeHtml(st.external_elective)}</span>` : ""}</td>
          ${
            hasMath
              ? (() => {
                  const fm = String(st.assigned_math_module ?? st.math_module ?? "").trim();
                  const rm = String(st.round1_math_module || "").trim();
                  const tdCls = st.math_changed ? ' class="is-changed-slot"' : "";
                  if (st.math_changed) {
                    return `<td${tdCls}><span class="subj-cell"><span class="tag tag--accent">${escapeHtml(fm || "Core")}</span><span class="merit-note">was ${escapeHtml(rm || "Core")}</span></span></td>`;
                  }
                  return `<td>${fm ? `<span class="tag">${escapeHtml(fm)}</span>` : ""}</td>`;
                })()
              : ""
          }
          <td class="num">${st.topk_hits}/${stK}</td>
        </tr>
      `;
    })
    .join("");
}

function setActiveS2Tab(tabName, shouldSync = true) {
  state.stage2.activeTab = tabName;
  const map = {
    audit: { btn: "s2TabAudit", panel: "s2PanelAudit" },
    changes: { btn: "s2TabChanges", panel: "s2PanelChanges" },
    enrollment: { btn: "s2TabEnrollment", panel: "s2PanelEnrollment" },
    students: { btn: "s2TabStudents", panel: "s2PanelStudents" },
  };
  Object.entries(map).forEach(([key, ids]) => {
    const active = key === tabName;
    $(ids.btn).setAttribute("aria-selected", String(active));
    $(ids.btn).tabIndex = active ? 0 : -1;
    $(ids.panel).hidden = !active;
  });
  if (shouldSync) syncUrlState();
}

function triggerStage2ExportDownload(endpoint, extraParams = {}) {
  const res = state.stage2.results;
  if (!res || isFinalOutdated()) return;
  if (!res.run_id) {
    return downloadExport(endpoint, { result: res, ...extraParams }, "Final_audit")
      .catch(err => showAlert("Export failed", err.message));
  }
  const qs = new URLSearchParams({ run_id: res.run_id, ...extraParams });
  downloadFile(`${endpoint}?${qs.toString()}`);
}

// ---------------------------------------------------------------------------
// Student Portal · Firebase Sync (Option A: Zero Exam Marks Online)
// ---------------------------------------------------------------------------

const PORTAL_FB_SDK_VERSION = "10.14.1";

function showPortalFeedback(title, message, linksHtml = "") {
  if ($("portalFeedbackTitle")) $("portalFeedbackTitle").textContent = title;
  if ($("portalFeedbackMessage")) $("portalFeedbackMessage").textContent = message;
  if ($("portalFeedbackLinks")) $("portalFeedbackLinks").innerHTML = linksHtml;
  if ($("portalFeedbackBox")) $("portalFeedbackBox").hidden = false;
  const dlg = $("portalWorkspace");
  if (dlg && dlg.open && $("portalModalFeedback")) {
    $("portalModalFeedback").classList.add("alert--info");
    $("portalModalFeedback").setAttribute("role", "status");
    $("portalModalFeedbackTitle").textContent = title;
    $("portalModalFeedbackMessage").textContent = message;
    $("portalModalFeedback").hidden = false;
  } else {
    $("portalFeedbackBox").scrollIntoView({ block: "nearest" });
  }
}

function clearPortalFeedback() {
  if ($("portalFeedbackBox")) $("portalFeedbackBox").hidden = true;
  if ($("portalModalFeedback")) $("portalModalFeedback").hidden = true;
}

function setPortalTarget(target) {
  const next = target === "firebase" ? "firebase" : "simulator";
  const changed = state.portal.target !== next;
  if (changed) {
    // Don't display a simulator schedule as a live one, or lose an unfinished edit on sign-in.
    if (datesEdited) {
      scheduleDrafts[state.portal.target] = Array.from(
        document.querySelectorAll("#portalYearInput, .portal-schedule input"), el => [el.id, el.value]
      );
    }
    datesEdited = false;
    statusRequest++;
    loadDeadlines({ schoolYear: state.portal.localConfig?.portalSettings?.schoolYear || "2026-2027" });
    if (scheduleDrafts[next]) {
      for (const [id, value] of scheduleDrafts[next]) $(id).value = value;
      delete scheduleDrafts[next];
      datesEdited = true;
    }
    state.portal.status = null;
    state.stage5.publishedSource = null;
    clearPortalFeedback();
    $("portalKpiRow").replaceChildren();
    renderVaReview($("portalVaReview"));
    $("portalMissingBody").replaceChildren();
    $("portalMissingCountTag").hidden = true;
    $("btnPortalCopyMissingEmails").disabled = true;
    $("portalClassProgressBody").innerHTML = '<tr><td colspan="4" class="muted-cell">Refresh to load portal progress.</td></tr>';
    $("s3PortalAppealStats").textContent = "Refresh to load appeal counts.";
    updatePublishStatus();
  }
  if (changed) {
    state.stage2.lastPull = null;
    state.stage5.receipt = null;
    resetNotices();
  }
  state.portal.target = next;
  if (changed && guidelines && !$("s1GuidelinesPanel").hidden) showGuidelines();
  if (changed) renderSchoolRelease();
  const isFb = state.portal.target === "firebase";
  $("btnPortalTargetSim").setAttribute("aria-pressed", String(!isFb));
  $("btnPortalTargetFirebase").setAttribute("aria-pressed", String(isFb));
  $("portalSimTools").hidden = isFb;
  const pid =
    state.portal.localConfig &&
    state.portal.localConfig.firebaseConfig &&
    state.portal.localConfig.firebaseConfig.projectId;
  const modePill = isFb ? (pid ? `Live Firebase (${pid})` : "Live Firebase") : "Simulator";
  ["s1PortalModeTag", "s3PortalModeTag", "s5PortalModeTag"].forEach((id) => {
    const el = $(id);
    if (!el) return;
    el.textContent = modePill;
    el.className = isFb ? "tag tag--success" : "tag tag--backup";
  });
  const sumEl = $("portalTargetSummary");
  if (sumEl) {
    sumEl.textContent = isFb ? (pid || "Not configured") : "Offline simulator";
    sumEl.hidden = true;
  }
  const disc = $("portalConfigDisclosure");
  if (disc && isFb && !pid) {
    disc.open = true;
  }
  updatePortalSubjectDriftBadge();
  updateHeaderStatus();
}

function syncPortalSubjectsField() {
  const input = $("portalSubjectsInput");
  if (!input) return;
  const stage1Offered = getStage1OfferedSubjects();
  if (stage1Offered !== null) {
    input.value = stage1Offered.join(", ");
    input.readOnly = true;
    input.title = "Includes subjects with at least one possible class in Collect choices";
  } else {
    input.readOnly = false;
    input.title = "";
  }
}

function updatePortalSubjectDriftBadge() {
  const badge = $("portalSubjectDriftBadge");
  if (!badge) return;
  const stage1Offered = getStage1OfferedSubjects();
  const isRemoteConnected = Boolean(
    state.portal.target === "firebase" || state.portal.teacherUser
  );
  const remoteOffered = state.portal.remoteOfferedSubjects;
  const hasDrift = hasRemoteOfferedSubjectDrift({
    isRemoteConnected,
    stage1Offered,
    remoteOffered,
  });
  badge.hidden = !hasDrift;
  if (hasDrift) {
    const s1Set = new Set(stage1Offered);
    const remSet = new Set(remoteOffered);
    const removed = remoteOffered.filter((s) => !s1Set.has(s));
    const added = stage1Offered.filter((s) => !remSet.has(s));
    const parts = [];
    if (removed.length) parts.push(`Off: ${removed.join(", ")}`);
    if (added.length) parts.push(`Added: ${added.join(", ")}`);
    badge.title = parts.length
      ? `${parts.join(", ")}. Click Update stage to publish.`
      : "Offered subject order differs from live Firebase. Click Update stage to publish.";
  } else {
    badge.title = "";
  }
}

async function flushLocalOfferedSubjectsSync(offered, seq, force = false) {
  const key = JSON.stringify(offered);
  if (!force && key === state.portal.lastSyncedLocalOfferedKey) {
    return;
  }
  try {
    const yearEl = $("portalYearInput");
    const schoolYear = (yearEl && yearEl.value.trim()) || "2026-2027";
    // Strictly local endpoint — never auto-pushes to remote Cloud Firestore
    const res = await apiJson("/api/portal/local-offered-subjects", {
      method: "POST",
      body: JSON.stringify({ offeredSubjects: offered, schoolYear }),
    });
    if (seq !== state.portal.localSyncSeq) return;
    const syncedList = Array.isArray(res.offeredSubjects) ? res.offeredSubjects : offered;
    state.portal.lastSyncedLocalOfferedKey = JSON.stringify(syncedList);
    if (
      state.portal.target === "simulator" &&
      state.portal.status &&
      state.portal.status.config
    ) {
      state.portal.status.config.offeredSubjects = [...syncedList];
    }
    broadcastPortalChange("offered_subjects", { offeredSubjects: syncedList });
  } catch (_) {
    // Silent fallback; explicit Update stage / Refresh surfaces server errors
  }
}

function scheduleLocalOfferedSubjectsSync({ immediate = false, force = false } = {}) {
  const offered = getStage1OfferedSubjects();
  syncPortalSubjectsField();
  updatePortalSubjectDriftBadge();
  updateHeaderStatus();
  if (offered === null) return;

  if (state.portal.localSyncTimer) {
    window.clearTimeout(state.portal.localSyncTimer);
    state.portal.localSyncTimer = null;
  }
  const key = JSON.stringify(offered);
  if (!force && key === state.portal.lastSyncedLocalOfferedKey) {
    return;
  }
  const seq = ++state.portal.localSyncSeq;
  if (immediate) {
    flushLocalOfferedSubjectsSync(offered, seq, force);
    return;
  }
  state.portal.localSyncTimer = window.setTimeout(() => {
    state.portal.localSyncTimer = null;
    flushLocalOfferedSubjectsSync(offered, seq, force);
  }, 120);
}

function splitCsvList(str) {
  return String(str || "")
    .split(/[,;\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function isoToDatetimeLocal(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  // All deadline fields are labelled HKT, even when the browser is elsewhere.
  return new Date(d.getTime() + 8 * 60 * 60 * 1000).toISOString().slice(0, 16);
}

// Native datetime-local controls choose a 12/24-hour clock from the OS locale.
// Keep the calendar picker, and accept either 17:30 or 1730 in the time field.
function normaliseClock(value) {
  const parts = value.trim().match(/^(\d{1,2}):?([0-5]\d)$/);
  if (!parts || Number(parts[1]) > 23) return "";
  return parts[1].padStart(2, "0") + ":" + parts[2];
}

function setScheduleDate(id, local) {
  const [date, time = ""] = local.split("T");
  $(id).value = date;
  $(id + "Time").value = time;
  $(id + "Time").setCustomValidity("");
}

function scheduleDate(id) {
  const date = $(id).value;
  const time = normaliseClock($(id + "Time").value);
  return date && time ? date + "T" + time : "";
}

function validScheduleDate(id) {
  const date = $(id);
  const time = $(id + "Time");
  const clock = normaliseClock(time.value);
  const empty = !date.value && !time.value && !date.required;
  if (!date.reportValidity()) return false;
  if (!date.value && !empty) {
    showAlert("Missing date", "Choose a date for this time.");
    date.focus();
    return false;
  }
  time.setCustomValidity(clock || empty ? "" : "Enter a 24-hour time from 00:00 to 23:59.");
  if (!time.reportValidity()) return false;
  time.value = clock;
  return true;
}

function scheduleIso(id) {
  const txt = scheduleDate(id);
  if (!txt) return null;
  const d = new Date(`${txt}+08:00`);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

const PHASE_HELP = {
  form_a: "Mock choices", mock_results: "Mock results published", form_b: "Official choices",
  amendment: "Choice amendments", allocated: "July allocation published", form_c: "Appeals",
  completed: "Confirmed allocation",
};

function officialCohort() {
  const phase = state.cohort?.selection_phase;
  return Boolean(phase && !["form_a", "mock_results"].includes(phase));
}

let datesEdited = false;
let scheduleRevision = 0;
let statusRequest = 0;
const scheduleDrafts = {};

function openingDefaults() {
  const [start, end] = $("portalYearInput").value.trim().split("-");
  return { mockOpens: start + "-10-01T00:00", officialOpens: end + "-05-01T00:00" };
}

function scheduleTime(iso) {
  return new Date(iso).toLocaleString("en-GB", {
    timeZone: "Asia/Hong_Kong", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }) + " HKT";
}

function loadDeadlines(config) {
  if (datesEdited) return;
  if (config.schoolYear) $("portalYearInput").value = config.schoolYear;
  for (const [id, fallback] of Object.entries(openingDefaults())) {
    setScheduleDate(id, isoToDatetimeLocal(config[id]) || fallback);
    $(id).defaultValue = fallback.slice(0, 10);
  }
  setScheduleDate("portalS1DeadlineInput", isoToDatetimeLocal(config.stage1Deadline));
  setScheduleDate("officialDeadline", isoToDatetimeLocal(config.officialDeadline));
  setScheduleDate("appealOpens", isoToDatetimeLocal(config.appealOpens));
  setScheduleDate("appealDeadline", isoToDatetimeLocal(config.stage2Deadline));
  setScheduleDate("portalS2DeadlineInput", isoToDatetimeLocal(config.stage2Deadline));
}

function renderSchoolRelease() {
  const phase = state.portal.status?.stage;
  const config = state.portal.status?.config || {};
  const annual = Boolean(PHASE_HELP[phase]);
  const scheduled = Boolean(config.mockOpens);
  const mock = ["form_a", "mock_results"].includes(phase);
  let hint = "Appeals require a published July allocation and cannot start before the scheduled opening time.";
  if (scheduled) {
    const t = Date.now();
    if (phase === "form_a" && t < Date.parse(config.mockOpens)) {
      hint = "Mock choices open on " + scheduleTime(config.mockOpens) + ".";
    } else if (phase === "form_a" && t > Date.parse(config.stage1Deadline)) {
      hint = "Mock choices closed. Estimate staffing now, then import mid-year results in January.";
    } else if (phase === "mock_results") {
      hint = "Students can see their mock timetable. Official choices open on " + scheduleTime(config.officialOpens) + ".";
    } else if (phase === "form_b") {
      hint = t > Date.parse(config.officialDeadline)
        ? "Official choices closed. Pull choices and import approved July marks or ranks."
        : "Students can update their official choices until the deadline.";
    } else if (phase === "form_c") {
      hint = "Students can appeal their July allocation until the appeal deadline.";
    } else if (phase === "allocated") {
      hint = config.appealOpens && t < Date.parse(config.appealOpens)
        ? `July results are visible. Appeals open on ${scheduleTime(config.appealOpens)}.`
        : "Appeals closed. Pull the requests and review decisions before confirming results.";
    } else if (phase === "completed") {
      hint = "Students can view their confirmed allocation.";
    }
    hint = config.schoolYear + " · " + hint;
  }
  if (!scheduled && phase === "closed" && (config.stage1Deadline || config.stage2Deadline)) {
    hint = "The portal is closed. Only the previous deadlines were saved. Check the suggested opening times and complete the schedule before saving.";
  } else if (!state.portal.status && state.portal.target === "firebase") {
    hint = "Sign in and refresh to load the live schedule.";
  }
  $("phaseHelp").textContent = datesEdited ? "Unsaved changes. Save the schedule to apply the dates." : hint;
  $("btnPortalPullStage1").textContent = !scheduled ? "Pull choices" : mock ? "Pull mock choices" : "Pull official choices";
  $("portalFlipRound1Check").closest("label").hidden = annual;
  $("portalFlipFinalCheck").closest("label").hidden = annual;
  $("releaseHeading").textContent = scheduled ? "Appeals" : !annual ? "Release Round 1 & accept appeals" :
    mock ? "Mock allocation" : "July allocation and appeals";
  $("btnPortalPublishRound1").hidden = scheduled;
  $("s3AnnouncementInput").closest(".field").hidden = scheduled;
  $("releaseHeading").parentElement.hidden = scheduled;
  $("btnPortalPublishRound1").textContent = !annual ? "Publish Round 1" :
    mock ? "Publish mock results" : "Publish July allocation";
  $("btnPortalPullStage2").textContent = annual ? "Pull appeals" : "Pull portal appeals";

  $("portalS2DeadlineInput").closest(".field").hidden = scheduled || mock;
  $("btnPortalClear").disabled = annual;
}

function markScheduleEdited() {
  datesEdited = true;
  scheduleRevision++;
  $("phaseHelp").textContent = "Unsaved changes. Save the schedule to apply the dates.";
}

function initDeadlines() {
  for (const time of document.querySelectorAll(".schedule-time")) {
    time.addEventListener("input", () => time.setCustomValidity(""));
    time.addEventListener("blur", () => {
      const clock = normaliseClock(time.value);
      if (clock) time.value = clock;
    });
  }
  loadDeadlines({});
  $("portalYearInput").addEventListener("input", () => {
    markScheduleEdited();
    if (!/^\d{4}-\d{4}$/.test($("portalYearInput").value.trim())) return;
    for (const [id, fallback] of Object.entries(openingDefaults())) {
      if ($(id).value === $(id).defaultValue) $(id).value = fallback.slice(0, 10);
      $(id).defaultValue = fallback.slice(0, 10);
    }
  });
  for (const input of document.querySelectorAll(".portal-schedule input")) {
    input.addEventListener("input", markScheduleEdited);
  }
  renderSchoolRelease();
}

function collectPortalSettingsFromForm() {
  const stage1Offered = getStage1OfferedSubjects();
  let offered;
  if (stage1Offered !== null) {
    offered = [...stage1Offered];
    if ($("portalSubjectsInput")) {
      $("portalSubjectsInput").value = offered.join(", ");
    }
  } else {
    offered = splitCsvList($("portalSubjectsInput").value);
  }
  return {
    schoolYear: $("portalYearInput").value.trim() || "2026-2027",
    offeredSubjects: offered,
    external3rdOptions: splitCsvList($("portalExt3Input").value),
    external4thOptions: splitCsvList($("portalExt4Input").value),
    askMathModule: Boolean($("portalAskMathCheck").checked),
    m1Cap: parseMathCapInput($("portalM1CapInput") ? $("portalM1CapInput").value : state.m1Cap, DEFAULT_MATH_CAP),
    m2Cap: parseMathCapInput($("portalM2CapInput") ? $("portalM2CapInput").value : state.m2Cap, DEFAULT_MATH_CAP),
    annualSchedule: true,
    mockOpens: scheduleIso("mockOpens"),
    officialOpens: scheduleIso("officialOpens"),
    officialDeadline: scheduleIso("officialDeadline"),
    stage1Deadline: scheduleIso("portalS1DeadlineInput"),
    appealOpens: scheduleIso("appealOpens"),
    stage2Deadline: scheduleIso("appealDeadline"),
    announcement: $("portalAnnouncementInput").value.trim(),
  };
}

function applyPortalConfigToForm(cfg) {
  if (!cfg) return;
  state.portal.localConfig = cfg;
  if (guidelines && !$("s1GuidelinesPanel").hidden) showGuidelines();
  const fb = cfg.firebaseConfig || {};
  if (Object.keys(fb).length > 0) {
    $("portalConfigInput").value = JSON.stringify(fb, null, 2);
  }
  if (cfg.schoolDomain) {
    $("portalDomainInput").value = cfg.schoolDomain;
  }
  if (Array.isArray(cfg.adminEmails) && cfg.adminEmails.length > 0) {
    $("portalAdminsInput").value = cfg.adminEmails.join(", ");
  }

  const ps = cfg.portalSettings || {};
  // Connection settings are shared by both targets and can predate the last save.
  if (!state.portal.status && state.portal.target === "simulator" && !datesEdited && ps.schoolYear) {
    loadDeadlines({ schoolYear: ps.schoolYear });
  }
  if (getStage1OfferedSubjects() !== null) {
    syncPortalSubjectsField();
  } else if (Array.isArray(ps.offeredSubjects) && ps.offeredSubjects.length > 0) {
    $("portalSubjectsInput").value = ps.offeredSubjects.join(", ");
  } else if (Array.isArray(cfg.simulatorOfferedSubjects) && cfg.simulatorOfferedSubjects.length > 0) {
    $("portalSubjectsInput").value = cfg.simulatorOfferedSubjects.join(", ");
  } else {
    $("portalSubjectsInput").value = DEFAULT_OFFERED_SUBJECTS.join(", ");
  }
  if (Array.isArray(ps.external3rdOptions)) {
    $("portalExt3Input").value = ps.external3rdOptions.filter(s => !isDefaultZeroClassSubject(s)).join(", ");
  }
  if (Array.isArray(ps.external4thOptions)) {
    $("portalExt4Input").value = ps.external4thOptions.filter(s => !isDefaultZeroClassSubject(s)).join(", ");
  }
  $("portalAskMathCheck").checked = ps.askMathModule !== false;
  if ($("portalM1CapInput")) {
    $("portalM1CapInput").value = String(parseMathCapInput(ps.m1Cap, state.m1Cap ?? DEFAULT_MATH_CAP));
  }
  if ($("portalM2CapInput")) {
    $("portalM2CapInput").value = String(parseMathCapInput(ps.m2Cap, state.m2Cap ?? DEFAULT_MATH_CAP));
  }
  // Notices come from the selected portal and milestone, never a local settings file.

  const tags = [];
  if (fb.projectId) {
    tags.push(`<span class="tag tag--accent">${escapeHtml(fb.projectId)}</span>`);
    const liveUrl = cfg.hostingUrl || `https://${fb.projectId}.web.app`;
    $("linkOpenLivePortal").href = liveUrl;
    $("linkOpenLivePortal").hidden = false;
  } else {
    tags.push(`<span class="tag">Not configured</span>`);
    $("linkOpenLivePortal").hidden = true;
  }
  if (cfg.hasHostingConfigJs) tags.push(`<span class="tag tag--success">Ready</span>`);
  if (state.portal.teacherUser && state.portal.teacherUser.email) {
    tags.push(`<span class="tag tag--success">${escapeHtml(state.portal.teacherUser.email)}</span>`);
  }
  $("portalConfigMeta").innerHTML = tags.join("");

  const disc = $("portalConfigDisclosure");
  if (disc) {
    // Auto-collapse once Firebase is configured (and stay collapsed in simulator mode)
    disc.open = !fb.projectId && state.portal.target === "firebase";
  }

  $("btnPortalTeacherSignIn").textContent = "Sign in with Google";
  setPortalTarget(state.portal.target);
}

async function loadPortalLocalConfig() {
  try {
    const cfg = await apiJson("/api/portal/config");
    state.portal.loadedOnce = true;
    applyPortalConfigToForm(cfg);
    if (state.portal.target === "simulator") {
      await handlePortalRefreshStatus(true);
    }
  } catch (err) {
    showAlert("Could not load portal config", err.message);
  }
}

async function handlePortalSaveConfig() {
  clearAlert();
  clearPortalFeedback();
  try {
    const rawText = $("portalConfigInput").value.trim();
    const payload = {
      firebaseConfig: rawText,
      schoolDomain: $("portalDomainInput").value.trim() || "wahyan.edu.hk",
      adminEmails: splitCsvList($("portalAdminsInput").value),
      portalSettings: collectPortalSettingsFromForm(),
      writeHostingConfig: Boolean($("portalWriteHostingCheck").checked),
    };
    const saved = await apiJson("/api/portal/config", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.portal.firebaseAuth = null; // Re-initialize SDK if project changed
    applyPortalConfigToForm(saved);
    showPortalFeedback(
      "Config saved",
      saved.hasHostingConfigJs ? "Saved local and hosting config." : "Saved local config."
    );
  } catch (err) {
    showAlert("Invalid Firebase config", err.message);
  }
}

async function ensureTeacherFirebaseAuth() {
  const cfg = state.portal.localConfig && state.portal.localConfig.firebaseConfig;
  if (!cfg || !cfg.apiKey || !cfg.projectId) {
    throw new Error("Paste and save a valid firebaseConfig (with apiKey and projectId) before signing in.");
  }
  if (state.portal.firebaseAuth) return state.portal.firebaseAuth;
  const base = `https://www.gstatic.com/firebasejs/${PORTAL_FB_SDK_VERSION}`;
  const [appMod, authMod] = await Promise.all([
    import(`${base}/firebase-app.js`),
    import(`${base}/firebase-auth.js`),
  ]);
  const appName = `teacher-${cfg.projectId}`;
  const existing = appMod.getApps().find((a) => a.name === appName);
  const app = existing || appMod.initializeApp(cfg, appName);
  const auth = authMod.getAuth(app);
  state.portal.firebaseAuth = { app, auth, authMod };
  authMod.onAuthStateChanged(auth, (user) => {
    state.portal.teacherUser = user;
    renderPortalAuthMeta();
  });
  return state.portal.firebaseAuth;
}

function renderPortalAuthMeta() {
  const u = state.portal.teacherUser;
  if (u) {
    $("portalAuthMeta").innerHTML =
      `<span class="tag tag--success">${escapeHtml(u.email || u.displayName || "Signed in")}</span>`;
    $("btnPortalTeacherSignOut").hidden = false;
  } else {
    $("portalAuthMeta").innerHTML = `<span class="tag">Not signed in</span>`;
    $("btnPortalTeacherSignOut").hidden = true;
  }
  if (state.portal.localConfig) {
    const fb = state.portal.localConfig.firebaseConfig || {};
    const tags = [];
    if (fb.projectId) tags.push(`<span class="tag tag--accent">${escapeHtml(fb.projectId)}</span>`);
    else tags.push(`<span class="tag">Not configured</span>`);
    if (state.portal.localConfig.hasHostingConfigJs) tags.push(`<span class="tag tag--success">Ready</span>`);
    if (u && u.email) tags.push(`<span class="tag tag--success">${escapeHtml(u.email)}</span>`);
    $("portalConfigMeta").innerHTML = tags.join("");
  }
  updatePortalSubjectDriftBadge();
}

async function handlePortalTeacherSignIn() {
  clearAlert();
  try {
    const { auth, authMod } = await ensureTeacherFirebaseAuth();
    const domain = $("portalDomainInput").value.trim() || "wahyan.edu.hk";
    const provider = new authMod.GoogleAuthProvider();
    provider.setCustomParameters({ hd: domain, prompt: "select_account" });
    const cred = await authMod.signInWithPopup(auth, provider);
    state.portal.teacherUser = cred.user;
    renderPortalAuthMeta();
    setPortalTarget("firebase");
    handlePortalRefreshStatus(false);
    showPortalFeedback(
      "Teacher signed in",
      `Authenticated as ${cred.user.email}. Switched active target to Live Firebase.`
    );
  } catch (err) {
    if (err && err.code === "auth/popup-closed-by-user") return;
    showAlert("Teacher sign-in failed", err.message || String(err));
  }
}

async function handlePortalTeacherSignOut() {
  if (state.portal.firebaseAuth) {
    await state.portal.firebaseAuth.authMod.signOut(state.portal.firebaseAuth.auth);
  }
  state.portal.teacherUser = null;
  renderPortalAuthMeta();
}

async function getPortalRequestAuth() {
  if (state.portal.target !== "firebase") {
    return { target: "simulator", headers: {} };
  }
  const manual = $("portalManualTokenInput").value.trim();
  let token = manual;
  if (!token && state.portal.teacherUser) {
    token = await state.portal.teacherUser.getIdToken(false);
  }
  if (!token) {
    throw new Error("Sign in with Google (@wahyan.edu.hk) or switch target to Local simulator.");
  }
  const fb = (state.portal.localConfig && state.portal.localConfig.firebaseConfig) || {};
  if (!fb.projectId) {
    throw new Error("Save your firebaseConfig (with projectId) first.");
  }
  return {
    target: "firebase",
    project_id: fb.projectId,
    headers: { Authorization: `Bearer ${token}` },
  };
}

async function portalApiPost(endpoint, body = {}) {
  const authInfo = await getPortalRequestAuth();
  const payload = {
    ...body,
    target: authInfo.target,
    ...(authInfo.project_id ? { project_id: authInfo.project_id } : {}),
  };
  return apiJson(endpoint, {
    method: "POST",
    headers: authInfo.headers,
    body: JSON.stringify(payload),
  });
}

function renderPortalStatus(data, statusTarget = state.portal.target) {
  if (statusTarget !== state.portal.target) return;
  state.portal.status = data;
  if (
    statusTarget === "firebase" &&
    data &&
    data.config &&
    Array.isArray(data.config.offeredSubjects)
  ) {
    state.portal.remoteOfferedSubjects = [...data.config.offeredSubjects];
  }
  updatePortalSubjectDriftBadge();
  updateHeaderStatus();

  const stageNames = {
    ...PHASE_HELP,
    closed: "Closed",
    stage1_open: "Choices open",
    round1_published: "Round 1 Published",
    stage2_open: "Appeals open",
    final_published: "Final Published",
  };

  if (data.config && data.config.stage) {
    loadDeadlines(data.config);
  }
  showNoticeForPhase(data);
  renderSchoolRelease();
  refreshPortalBridgeUI();
  const s3StatsEl = $("s3PortalAppealStats");
  if (s3StatsEl) {
    const apCnt = Number(data.appeals_count || 0);
    const stgLabel = stageNames[data.stage] || data.stage || "Closed";
    const rCnt = Number(data.total_roster || 0);
    s3StatsEl.innerHTML = [
      `<span class="tag">${escapeHtml(stgLabel)}</span>`,
      `<span class="tag${apCnt > 0 ? " tag--accent" : ""}">${apCnt} portal appeal${apCnt === 1 ? "" : "s"}</span>`,
      rCnt > 0 ? `<span class="tag">${rCnt} on roster</span>` : "",
    ].join("");
  }
  updatePublishStatus();

  $("portalKpiRow").innerHTML = `
    <div class="kpi-item">
      <span class="kpi-item__label">Stage</span>
      <span class="kpi-item__value kpi-item__value--text">${escapeHtml(stageNames[data.stage] || data.stage || "Closed")}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Roster</span>
      <span class="kpi-item__value">${data.total_roster}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Submitted</span>
      <span class="kpi-item__value">${data.submitted_count}</span>
      <span class="kpi-item__detail">${data.submitted_pct}%</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Pending</span>
      <span class="kpi-item__value">${data.pending_count}</span>
    </div>
    <div class="kpi-item">
      <span class="kpi-item__label">Appeals</span>
      <span class="kpi-item__value">${data.appeals_count || 0}</span>
    </div>
  `;

  renderVaReview($("portalVaReview"), data.va_review);
  const classBody = $("portalClassProgressBody");
  if (!data.by_class || data.by_class.length === 0) {
    classBody.innerHTML = `<tr><td colspan="4" class="muted-cell">No roster loaded.</td></tr>`;
  } else {
    classBody.innerHTML = data.by_class
      .map(
        (row) => `
        <tr>
          <td><strong>${escapeHtml(row.class)}</strong></td>
          <td class="num">${row.submitted} / ${row.total}</td>
          <td class="num">${row.pending}</td>
          <td>
            <div class="portal-bar-cell">
              <div class="portal-bar" aria-hidden="true">
                <div class="portal-bar__fill" style="transform: scaleX(${(Math.max(0, Math.min(100, row.pct)) / 100).toFixed(4)})"></div>
              </div>
              <span class="num">${row.pct}%</span>
            </div>
          </td>
        </tr>`
      )
      .join("");
  }

  const missing = data.missing_students || [];
  const missingTag = $("portalMissingCountTag");
  if (missingTag) {
    missingTag.textContent = String(missing.length);
    missingTag.hidden = missing.length === 0;
  }
  $("btnPortalCopyMissingEmails").disabled = missing.length === 0;
  const missBody = $("portalMissingBody");
  if (missing.length === 0) {
    missBody.innerHTML =
      data.total_roster > 0
        ? `<tr><td colspan="5" class="muted-cell">All ${data.total_roster} students have submitted!</td></tr>`
        : `<tr><td colspan="5" class="muted-cell">No roster loaded.</td></tr>`;
  } else {
    missBody.innerHTML = missing
      .map(
        (m) => `
        <tr>
          <td>${escapeHtml(m.class)}</td>
          <td class="num">${escapeHtml(m.num)}</td>
          <td class="num">${escapeHtml(m.studentId)}</td>
          <td>${escapeHtml(m.name)}${m.chiName ? ` (${escapeHtml(m.chiName)})` : ""}</td>
          <td class="s2-slots-mono">${escapeHtml(m.email)}</td>
        </tr>`
      )
      .join("");
  }
}

function getActivePortalRosterSource() {
  if (state.portal.roster) {
    const r = state.portal.roster;
    const allStudents = Array.isArray(r.students) ? r.students : [];
    const activeStudents = allStudents.filter((st) => st && !st.excluded);
    const excludedIds = allStudents
      .filter((st) => st && st.excluded)
      .map((st) => String(st.id_str ?? st.id ?? ""))
      .filter(Boolean);
    return {
      filename: r.filename || "roster.csv",
      students: allStudents,
      activeStudents,
      excludedIds,
      totalCount: allStudents.length,
      activeCount: activeStudents.length,
      excludedCount: excludedIds.length,
      hasChoices: false,
      rosterOnly: true,
      sourceKind: r.source_kind || "namelist",
      allSubjects: [],
    };
  }
  if (state.cohort) {
    const part = getActiveParticipants();
    const hasChoices =
      !isCohortRosterOnly(state.cohort) && countRankedStudents(state.cohort) > 0;
    return {
      filename: state.cohort.filename || "choices.csv",
      students: state.cohort.students || [],
      activeStudents: part.activeAll,
      excludedIds: part.excludedIds,
      totalCount: (state.cohort.students || []).length + part.f4List.length,
      activeCount: part.activeAll.length,
      excludedCount: part.excludedIds.length,
      hasChoices,
      rosterOnly: !hasChoices,
      sourceKind: state.cohort.source_kind || (hasChoices ? "choices" : "namelist"),
      allSubjects: [...(state.cohort.subjects || [])],
    };
  }
  return null;
}

function renderPortalRosterControls() {
  const metaEl = $("portalRosterMeta");
  const checkEl = $("portalIncludeChoicesCheck");
  const source = getActivePortalRosterSource();
  if (metaEl) {
    if (!source) {
      metaEl.innerHTML = `<span class="tag">No roster file</span>`;
    } else if (source.hasChoices) {
      const tags = [
        `<span class="tag tag--accent">${escapeHtml(source.filename)}</span>`,
        `<span class="tag tag--success">${source.activeCount} ranked</span>`,
      ];
      if (source.excludedCount > 0) {
        tags.push(`<span class="tag">-${source.excludedCount} excluded</span>`);
      }
      metaEl.innerHTML = tags.join("");
    } else {
      const tags = [
        `<span class="tag tag--accent">${escapeHtml(source.filename)}</span>`,
        `<span class="tag tag--backup">${source.activeCount} roster only</span>`,
      ];
      if (source.sourceKind === "master_marksheet") {
        tags.push(`<span class="tag">Marks stripped</span>`);
      }
      if (source.excludedCount > 0) {
        tags.push(`<span class="tag">-${source.excludedCount} excluded</span>`);
      }
      metaEl.innerHTML = tags.join("");
    }
  }
  if (checkEl) {
    const canInclude = Boolean(source && source.hasChoices);
    checkEl.disabled = !canInclude;
    if (!canInclude) {
      checkEl.checked = false;
    }
  }
}

async function handlePortalRosterUpload(file) {
  clearAlert();
  clearPortalFeedback();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/portal/parse-roster", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: b64 }),
    });
    if (data.has_choices) {
      if (!applyCohort(data)) return;
      const exclNote =
        data.excluded_candidates && data.excluded_candidates.length > 0
          ? ` (${data.excluded_candidates.length} excluded)`
          : "";
      showPortalFeedback(
        "Choices loaded",
        `${data.active_students_count} ranked students ready${exclNote}.`
      );
    } else {
      if (!state.cohort || isCohortRosterOnly(state.cohort)) {
        if (!applyCohort(data)) return;
      } else {
        state.portal.roster = data;
        renderPortalRosterControls();
      }
      const exclNote = data.excluded_count ? `, ${data.excluded_count} excluded` : "";
      const marksNote = data.source_kind === "master_marksheet" ? " Marks stripped in memory." : "";
      showPortalFeedback(
        "Roster loaded",
        `${data.active_students_count} students (roster only${exclNote}).${marksNote}`
      );
    }
  } catch (err) {
    showAlert("Could not parse roster file", err.message);
  }
}

async function handlePortalClear() {
  clearAlert();
  clearPortalFeedback();
  const reqTarget = state.portal.target;
  const targetLabel = reqTarget === "firebase" ? "Live Firebase" : "Simulator";
  const confirmed = window.confirm(
    `Clear all students, submissions, results, and appeals from ${targetLabel}?\n\nActivity logs and admin emails are kept.`
  );
  if (!confirmed) return;

  const btn = $("btnPortalClear");
  const prevText = btn ? btn.textContent : "Clear portal";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Clearing…";
  }
  try {
    const res = await portalApiPost("/api/portal/clear", {
      clear_results: true,
      close_stage: false,
    });
    if (reqTarget === state.portal.target) state.stage5.publishedSource = null;
    if (res.status) {
      renderPortalStatus(res.status, reqTarget);
    } else {
      await handlePortalRefreshStatus(true);
    }
    if (reqTarget === "simulator") {
      broadcastPortalChange("cleared");
    }
    const del = res.deleted || {};
    const parts = [
      del.students ? `${del.students} students` : "",
      del.submissions ? `${del.submissions} submissions` : "",
      del.results ? `${del.results} results` : "",
      del.appeals ? `${del.appeals} appeals` : "",
    ].filter(Boolean);
    showPortalFeedback(
      "Portal cleared",
      parts.length > 0
        ? `Removed ${parts.join(", ")} from ${targetLabel}.`
        : `${targetLabel} is already empty.`
    );
  } catch (err) {
    showAlert("Could not clear portal", err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }
}

function refreshPortalBridgeUI() {
  showAppealWindow();
  syncPortalSubjectsField();
  updatePortalSubjectDriftBadge();
  renderPortalRosterControls();

  const sel = $("portalScenarioSelect");
  const wrap = $("s3ScenarioPickerWrap");
  const scenarios = state.resultsStale ? [] : (state.results?.scenarios || []);
  const hasBaseline = Boolean(state.stage2.baseline);
  if (sel) {
    if (scenarios.length === 0) {
      sel.innerHTML = `<option value="">Generate an allocation first</option>`;
      sel.disabled = true;
      if (wrap) wrap.hidden = true;
    } else {
      sel.innerHTML = scenarios
        .map((s) => `<option value="${escapeHtml(s.slug)}">${escapeHtml(formatScoringLabel(s.label, s.n_blocks))}</option>`)
        .join("");
      sel.disabled = false;
      if (hasBaseline && !state.stage2.baselineScenario) {
        sel.prepend(new Option(state.stage2.baseline.scenario_label || "Loaded baseline", ""));
        sel.value = "";
      } else {
        sel.value = state.activeScenarioSlug || scenarios[0].slug;
      }
      if (wrap) wrap.hidden = false;
    }
  }
  if ($("btnPortalPublishRound1")) {
    $("btnPortalPublishRound1").disabled = state.portal.publishing || isRound1Outdated() || (!scenarios.length && !hasBaseline);
  }

  if ($("btnPortalPullStage2")) $("btnPortalPullStage2").disabled = !hasBaseline || Boolean(state.stage2.queueTask);
  if ($("bridgeS2PullMeta")) {
    $("bridgeS2PullMeta").textContent = hasBaseline
      ? `${state.stage2.baseline.total_students} students ready`
      : "Needs Round 1 baseline";
  }

  const selected = getActiveScenario();
  const phase = state.portal.status?.stage;
  const released = ["allocated", "form_c", "completed"].includes(phase);
  if (state.cohort?.scheduled) {
    $("publishTimetables").hidden = !selected || selected.planning_only || released;
    const action = officialCohort() ? "Publish July allocation" : "Publish mock results";
    $("publishTimetables").textContent = action + (state.portal.target === "firebase" ? " to students" : " in simulator");
    $("publishTimetables").disabled = state.portal.publishing || state.resultsStale;
    $("btnProceedStage2").hidden = !officialCohort() || !released;
  }
  const s5Src = getStage5ActiveSource();
  $("finalClassReports").hidden = !s5Src?.payload?.selection_version || s5Src.kind !== "final";
  const blocker = finalPublishBlocker(s5Src);
  $("btnPortalPublishFinal").textContent = isCurrentSourcePublished() || phase === "completed"
    ? "Review republication" : "Review & publish";
  $("finalClassReports").disabled = Boolean(blocker);
  if ($("btnPortalPublishFinal")) $("btnPortalPublishFinal").disabled = state.portal.publishing || Boolean(blocker);
  if ($("bridgeS2PubMeta")) {
    $("bridgeS2PubMeta").classList.toggle("field__helper--error", Boolean(blocker && s5Src));
    if (!s5Src && (isRound1Outdated() || isFinalOutdated())) {
      $("bridgeS2PubMeta").textContent = "";
    } else if (blocker) {
      $("bridgeS2PubMeta").textContent = blocker;
    } else if (s5Src.kind === "final") {
      const sm = s5Src.payload.summary || {};
      $("bridgeS2PubMeta").textContent = `${studentCount(s5Src.payload.students.length)} · ${sm.total_appeals} decision${sm.total_appeals === 1 ? "" : "s"} · ${sm.granted_appeals} granted`;
    } else {
      $("bridgeS2PubMeta").textContent = `${s5Src.payload.students.length} students (Round 1, no appeals)`;
    }
  }
}

async function handlePortalRefreshStatus(silent = false) {
  if (!silent) clearAlert();
  const reqTarget = state.portal.target;
  const request = ++statusRequest;
  try {
    const data = await portalApiPost("/api/portal/status", {});
    if (request === statusRequest) renderPortalStatus(data, reqTarget);
  } catch (err) {
    if (!silent && request === statusRequest) showAlert("Could not fetch portal progress", err.message);
  }
}

function validSchedule() {
  const fields = ["mockOpens", "portalS1DeadlineInput", "officialOpens", "officialDeadline"];
  const messages = [
    "Mock choices must open before the mock deadline.",
    "Official choices must open after the mock deadline.",
    "Official choices must open before the official deadline.",
  ];
  if ($("appealOpens").value || $("appealOpensTime").value || $("appealOpens").validity.badInput) {
    fields.push("appealOpens");
    messages.push("Appeals must open after the official deadline.", "Appeals must open before the appeal deadline.");
  } else {
    messages.push("The appeal deadline must follow the official deadline.");
  }
  fields.push("appealDeadline");
  for (const [index, id] of fields.entries()) {
    const input = $(id);
    if (!validScheduleDate(id)) return false;
    if (index && scheduleDate(id) <= scheduleDate(fields[index - 1])) {
      showAlert("Check the schedule", messages[index - 1]);
      input.focus();
      return false;
    }
  }
  return true;
}

async function savePortalSchedule(endpoint, body, target) {
  // The desktop Python process can be older than the files it serves. Check
  // before either write, since older versions silently drop annual fields.
  const revision = scheduleRevision;
  const server = await apiJson("/api/portal/config", { cache: "no-store" });
  if (target !== state.portal.target) throw new Error("Portal changed. Check the selected portal and save again.");
  if (!(server.scheduleVersion >= 1)) {
    throw new Error("Keep this tab open, restart the Subject Allocator desktop server, then save again. This server cannot save all six dates.");
  }
  const res = await portalApiPost(endpoint, body);
  const saved = res.config_result?.config ?? res.config;
  const keys = ["mockOpens", "stage1Deadline", "officialOpens", "officialDeadline", "appealOpens", "stage2Deadline"];
  if (saved?.schoolYear !== body.config.schoolYear || !keys.every(key =>
    body.config[key] ? Date.parse(saved[key]) === Date.parse(body.config[key]) : !saved[key]
  )) {
    throw new Error("Could not confirm all schedule dates. Your entries are still here. Check the selected portal before retrying.");
  }
  if (target === state.portal.target && revision === scheduleRevision) {
    statusRequest++; // Ignore reads started before this save.
    datesEdited = false;
    loadDeadlines(saved);
    $("phaseHelp").textContent = "Schedule saved. Refresh to check portal progress.";
  }
  return res;
}

async function handlePortalPushConfigOnly() {
  if (!validSchedule()) return;
  clearAlert();
  clearPortalFeedback();
  const reqTarget = state.portal.target;
  try {
    const settings = collectPortalSettingsFromForm();
    const admins = splitCsvList($("portalAdminsInput").value);
    const res = await savePortalSchedule("/api/portal/push-config", {
      config: settings,
      admin_emails: admins,
    }, reqTarget);
    const pushedOffered = Array.isArray(res.config && res.config.offeredSubjects)
      ? [...res.config.offeredSubjects]
      : [...(settings.offeredSubjects || [])];
    if (reqTarget === "firebase") {
      state.portal.remoteOfferedSubjects = pushedOffered;
      updatePortalSubjectDriftBadge();
    } else {
      state.portal.lastSyncedLocalOfferedKey = JSON.stringify(pushedOffered);
      broadcastPortalChange("stage_config", {
        stage: res.config.stage,
        offeredSubjects: pushedOffered,
      });
    }
    showPortalFeedback(
      reqTarget === "firebase" ? "Live schedule saved" : "Simulator schedule saved",
      reqTarget === "firebase"
        ? `Live Firebase will follow the ${settings.schoolYear} schedule for ${pushedOffered.length} subjects.`
        : "Saved for this simulator session only. The live portal is unchanged."
    );
    await handlePortalRefreshStatus(true);
  } catch (err) {
    showAlert("Could not update portal config", err.message);
  }
}

async function handlePortalPushRosterAndConfig() {
  clearAlert();
  clearPortalFeedback();
  const source = getActivePortalRosterSource();
  if (!source) {
    showAlert("No roster loaded", "Upload a namelist or choices file before pushing the roster.");
    return;
  }
  if (!validSchedule()) return;
  const reqTarget = state.portal.target;
  const settings = collectPortalSettingsFromForm();
  if (settings.offeredSubjects.length === 0) {
    showAlert("No offered subjects", "Enable at least one subject (max classes > 0) or enter offered subjects before pushing.");
    return;
  }
  const includeCheck = $("portalIncludeChoicesCheck");
  const includeChoices = Boolean(includeCheck && includeCheck.checked && source.hasChoices);
  const btn = $("btnPortalPushRoster");
  const prevText = btn ? btn.textContent : "Push roster & config";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Pushing…";
  }
  try {
    const res = await savePortalSchedule("/api/portal/push-roster", {
      students: source.activeStudents,
      excluded_ids: source.excludedIds,
      school_domain: $("portalDomainInput").value.trim() || "wahyan.edu.hk",
      config: settings,
      admin_emails: splitCsvList($("portalAdminsInput").value),
      include_choices: includeChoices,
      overwrite_choices: false,
      ...(includeChoices
        ? {
            all_subjects: source.allSubjects,
            offered_subjects: settings.offeredSubjects,
          }
        : {}),
    }, reqTarget);
    const pushedOffered = [...settings.offeredSubjects];
    if (reqTarget === "firebase") {
      state.portal.remoteOfferedSubjects = pushedOffered;
      updatePortalSubjectDriftBadge();
    } else {
      state.portal.lastSyncedLocalOfferedKey = JSON.stringify(pushedOffered);
      broadcastPortalChange("roster_config", {
        stage: res.config_result.config.stage,
        offeredSubjects: pushedOffered,
      });
    }
    const destination = reqTarget === "firebase" ? "Live Firebase" : "this simulator session";
    const rosterNote = `${res.pushed_count} student${res.pushed_count === 1 ? "" : "s"}${res.skipped_excluded ? ` (${res.skipped_excluded} excluded skipped)` : ""}`;
    if (includeChoices && res.choices_result) {
      const cr = res.choices_result;
      const skips = [];
      if (cr.skipped_existing) skips.push(`${cr.skipped_existing} existing skipped`);
      if (cr.skipped_invalid) skips.push(`${cr.skipped_invalid} invalid skipped`);
      const choiceNote = `${cr.pushed_count} choice${cr.pushed_count === 1 ? "" : "s"}${skips.length ? ` (${skips.join(", ")})` : ""}`;
      showPortalFeedback("Roster, choices and schedule saved", `Saved ${rosterNote} and ${choiceNote} to ${destination}.`);
    } else {
      showPortalFeedback("Roster and schedule saved", `Saved ${rosterNote} and the schedule to ${destination}.`);
    }
    await handlePortalRefreshStatus(true);
  } catch (err) {
    showAlert("Could not push roster & config", err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prevText;
    }
  }
}

async function handlePortalPullStage1() {
  if (state.cohort || state.order || state.results || state.stage2.baseline || state.stage5.savedUpload ||
      state.f4Repeaters.length || Object.keys(state.excludedMap).length) {
    const action = await dialogChoice($("replaceChoices"));
    if (action === "save") {
      $("btnWorkfile").click();
      await manageWorkfile(null);
      return;
    }
    if (action !== "replace") return;
  }
  clearAlert();
  clearPortalFeedback();
  try {
    const snapshot = JSON.stringify(captureWork());
    const target = state.portal.target;
    const stage1Offered = getStage1OfferedSubjects();
    const subjList = stage1Offered !== null ? stage1Offered : splitCsvList($("portalSubjectsInput").value);
    const res = await portalApiPost("/api/portal/pull-stage1", {
      subjects: subjList.length > 0 ? subjList : null,
      save_backup: true,
    });
    if (target !== state.portal.target || snapshot !== JSON.stringify(captureWork())) {
      throw new Error("The workbench changed while loading. Your current work was kept. Pull choices again.");
    }
    const hadOrder = Boolean(state.order && state.order.active);
    const pulledCohort = {
      ...res.cohort,
      portal_pull: {
        target, schoolYear: state.portal.status?.config?.schoolYear || $("portalYearInput").value,
        submitted_count: Number(res.submitted_count || 0),
        total_roster: Number(res.total_roster || 0),
        missing_count: Number(res.missing_count || 0),
      },
    };
    applyCohort(pulledCohort, { confirmed: true });
    refreshPortalBridgeUI();
    await handlePortalRefreshStatus(true);

    const dlLink = res.backup_download_url
      ? `<a class="btn btn--sm" href="${escapeHtml(res.backup_download_url)}">Download backup CSV (${escapeHtml(res.backup_filename)})</a>`
      : "";
    const invNote = res.invalid_submissions.length
      ? ` Skipped ${res.invalid_submissions.length} invalid submission(s).`
      : "";
    const ordNote = hadOrder ? " Reattach your marksheet in Plan & allocate if needed." : "";
    showPortalFeedback(
      "Choices loaded",
      `Pulled ${res.submitted_count}/${res.total_roster} submissions (${res.missing_count} pending).${invNote}${ordNote}`,
      `${dlLink} <button id="btnJumpToStage2AfterPull" type="button" class="btn btn--sm">Plan &amp; allocate</button>`
    );
    const jumpBtn = $("btnJumpToStage2AfterPull");
    if (jumpBtn) {
      jumpBtn.addEventListener("click", () => setActiveStage("stage-2", true));
    }
  } catch (err) {
    showAlert("Could not pull student choices", err.message);
  }
}

async function handlePortalPublishRound1(event) {
  const direct = event?.currentTarget?.id === "publishTimetables";
  if (state.portal.publishing) return;
  clearAlert();
  clearPortalFeedback();
  const bl = direct ? null : state.stage2.baseline;
  const sc = bl ? state.stage2.baselineScenario : getActiveScenario();
  if (isRound1Outdated() || (!sc && !bl)) {
    showAlert("No Round 1 result", "Generate an allocation or upload a Round 1 workbook before publishing.");
    return;
  }
  const reqTarget = state.portal.target;
  const targetLabel = reqTarget === "firebase" ? "Live Firebase" : "local Simulator";
  const openAppeals = $("portalFlipRound1Check") ? $("portalFlipRound1Check").checked : true;
  const flip = openAppeals ? "stage2_open" : "round1_published";
  if (!direct && !$("portalS2DeadlineInput").closest(".field").hidden && !validScheduleDate("portalS2DeadlineInput")) return;
  const deadlineIso = scheduleIso("portalS2DeadlineInput");
  const btn = $(direct ? "publishTimetables" : "btnPortalPublishRound1");
  state.portal.publishing = true;
  const prevTxt = btn.textContent;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Publishing…";
  }
  try {
    const result = sc || bl;
    const title = direct ? (officialCohort() ? "Review July allocation" : "Review mock results") : "Review initial allocation";
    const announce = await reviewPublication(result, title, direct ? "" : $("s3AnnouncementInput").value, reqTarget);
    if (announce === null) return;
    if (isRound1Outdated() || (direct && result !== getActiveScenario())) throw new Error("Review the updated result first.");
    const payload = {
      ...(sc ? { scenario: sc } : { baseline: bl }),
      flip_stage: flip,
      stage2_deadline: deadlineIso,
      announcement: announce,
      ensure_roster: true,
      emails: buildClientEmailMap(),
      school_domain: ($("portalDomainInput") && $("portalDomainInput").value.trim()) || "wahyan.edu.hk",
      school_year: ($("portalYearInput") && $("portalYearInput").value.trim()) || "2026-2027",
      ask_math_module: Boolean($("portalAskMathCheck") ? $("portalAskMathCheck").checked : true),
      external_3rd_options: splitCsvList($("portalExt3Input") ? $("portalExt3Input").value : ""),
      external_4th_options: splitCsvList($("portalExt4Input") ? $("portalExt4Input").value : ""),
    };
    const res = await portalApiPost("/api/portal/publish-round1", payload);
    if (reqTarget === state.portal.target) state.stage5.publishedSource = null;
    const pubOffered = (sc && Array.isArray(sc.offered_subjects) && sc.offered_subjects) || (bl && Array.isArray(bl.subjects) && bl.subjects) || [];
    if (reqTarget === "firebase" && pubOffered.length > 0) {
      state.portal.remoteOfferedSubjects = [...pubOffered];
      updatePortalSubjectDriftBadge();
    } else if (reqTarget === "simulator") {
      if (pubOffered.length > 0) {
        state.portal.lastSyncedLocalOfferedKey = JSON.stringify(pubOffered);
      }
      broadcastPortalChange("round1_published", { stage: flip });
    }
    const syncedN = Number(res.roster_synced_count || 0);
    const rosterNote = syncedN > 0 ? ` (synced ${syncedN} student${syncedN === 1 ? "" : "s"} to roster)` : "";
    const opens = state.portal.status?.config?.appealOpens;
    const appealMessage = opens && Date.now() < Date.parse(opens)
      ? "Appeals open on " + scheduleTime(opens) + "."
      : "Appeals are open until the saved deadline.";
    const stgMsg = res.stage === "mock_results" ? "" : direct && res.stage === "allocated" ? appealMessage :
      PHASE_HELP[res.stage] || (flip === "stage2_open" ? "Students can now submit appeals." : "Portal set to Round 1 published.");
    const simHint = reqTarget === "simulator" ? " Switch to Live Firebase in Portal settings to publish online." : "";
    showPortalFeedback(
      res.stage === "mock_results" ? "Mock results published" : res.stage === "allocated" ? "July allocation published" : "Round 1 published",
      `Published ${res.published_count} timetable${res.published_count === 1 ? "" : "s"} to ${targetLabel}${rosterNote}.${stgMsg ? " " + stgMsg.replace(/[.]+$/, "") + "." : ""}${simHint}`
    );
    state.portal.noticeKey = "";
    await handlePortalRefreshStatus(true);
    updateHeaderStatus();
  } catch (err) {
    showAlert("Could not publish Round 1 results", err.message);
  } finally {
    state.portal.publishing = false;
    if (btn) btn.textContent = prevTxt;
    renderSchoolRelease();
    refreshPortalBridgeUI();
  }
}

async function handlePortalPullStage2() {
  clearAlert();
  clearPortalFeedback();
  if (!state.stage2.baseline) {
    showAlert("No Round 1 baseline", "Select a timetable in Plan & allocate or upload a Round 1 workbook first.");
    return;
  }
  const task = startQueueTask("Checking portal appeals…");
  if (!task) return;
  try {
    const res = await portalApiPost("/api/portal/pull-stage2", {
      baseline: state.stage2.baseline,
    });
    checkQueueTask(task);
    const validation = res.validation?.validation || res.validation || {};
    if (validation.error_count && !res.appeals?.length) {
      throw new Error("No valid portal requests. The current list was kept. Check the Round 1 baseline.");
    }
    const portalCount = task.rows.filter(ap => ap.source === "portal").length;
    const incoming = res.appeals || [];
    if (validation.error_count || (portalCount && !incoming.length) || task.edit) {
      const question = [
        `Replace ${portalCount} portal entries with ${incoming.length} valid appeals?`,
        `${validation.error_count || 0} invalid entries will be skipped.`,
        task.edit ? "This closes the current edit." : "Cancel to keep the current list.",
      ];
      if (!window.confirm(question.join("\n"))) return;
    }
    const mergedRes = mergeAppealsWithSource(state.stage2.appeals, res.appeals || [], "portal", {
      replace: false,
      replaceSource: true,
    });
    const after = JSON.stringify(mergedRes.merged);
    if (after !== task.snapshot) {
      state.stage2.importUndo = { before: structuredClone(task.rows), after };
      state.stage2.appeals = mergedRes.merged;
    }
    if (task.edit) cancelS2Edit();
    state.stage2.lastPull = validation.error_count ? null : Date.now();
    renderS2QueueTable();
    updateHeaderStatus();
    const errNote = validation.error_count ? ` (${validation.error_count} invalid row(s) skipped)` : "";
    const keepNote = mergedRes.merged.length > (res.appeals || []).length
      ? ` Merged with ${mergedRes.merged.length - (res.appeals || []).length} manual/file appeal(s).`
      : "";
    showPortalFeedback(
      "Portal appeals pulled",
      `Loaded ${(res.appeals || []).length} portal appeal(s)${errNote}.${keepNote}`
    );
    await handlePortalRefreshStatus(true);
  } catch (err) {
    showAlert("Could not pull portal appeals", err.message);
  } finally {
    finishQueueTask(task);
  }
}

function finalPublishBlocker(src) {
  if (state.stage5.loading) return "Checking the saved file…";
  if (!src) return "Needs Round 1 or Final result";
  if (src.kind === "upload") return "Roster export only. This file has no verifiable appeal history. Load a new Final audit workbook or generate Final.";
  const phase = state.portal.status?.stage;
  if (PHASE_HELP[phase]) {
    if (!["allocated", "form_c", "completed"].includes(phase)) return "Publish the July allocation first.";
    const w = appealWindow();
    if (w && !w.closed) return `Confirm after appeals close on ${w.end}. Refresh after the deadline.`;
    if (src.kind !== "final" || !src.payload.merit_active || src.payload.appeal_priority_mode !== "merit_priority") {
      return "Open Finalise results and generate the allocation with academic merit priority to confirm appeals.";
    }
  }
  const pending = state.stage2.appeals.length;
  if (state.stage2.queueTask || state.stage2.solving) return "Wait for the appeals update to finish.";
  if (src.kind !== "final" && pending) {
    return `${pending} appeal request${pending === 1 ? "" : "s"} in the queue. Generate or select Final before publishing.`;
  }
  if (src.saved && pending && (!state.stage2.results || isFinalOutdated()
      || !sameFinalDecisions(src, state.stage2))) {
    return "This workbook does not match the current appeals. Generate or select Final for this queue.";
  }
  return "";
}

function sameFinalDecisions(saved, current) {
  const decisions = result => (result.appeal_audit || []).map(item => JSON.stringify([
    item.student_id, item.appeal_id, item.pair_index, item.drop_subject, item.add_subject,
    item.backup_add, item.math_appeal, item.status, item.granted_subject, item.override,
  ])).sort();
  const timetables = (result, key) => result.students.map(student => JSON.stringify([
    student.id_str, student.assigned_math_module || "", student.external_elective || "",
    student[key].map(slot => [slot.block, slot.subject, Boolean(slot.is_external), slot.external_subject || ""]),
  ])).sort();
  const signature = (baseline, final) => JSON.stringify([
    timetables(baseline, "round1_assignments"), timetables(final, "assignments"), decisions(final),
  ]);
  return signature(saved.baseline, saved.payload) === signature(current.baseline, current.results);
}

async function handlePortalPublishFinal() {
  if (state.portal.publishing) return;
  clearAlert();
  clearPortalFeedback();
  const s5Src = getStage5ActiveSource();
  const blocker = finalPublishBlocker(s5Src);
  if (blocker) {
    showAlert("Publication paused", blocker);
    return;
  }
  const reqTarget = state.portal.target;
  const targetLabel = reqTarget === "firebase" ? "Live Firebase" : "local Simulator";
  const flip = $("portalFlipFinalCheck") && $("portalFlipFinalCheck").checked ? "final_published" : null;
  const btn = $("btnPortalPublishFinal");
  state.portal.publishing = true;
  const prevTxt = btn.textContent;
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Publishing…";
  }
  try {
    const title = isCurrentSourcePublished() || state.portal.status?.stage === "completed"
      ? "Review republication" : "Review confirmed allocation";
    const announce = await reviewPublication(s5Src.payload, title, $("s5AnnouncementInput").value, reqTarget);
    if (announce === null) return;
    const reason = finalPublishBlocker(getStage5ActiveSource());
    if (reason || s5Src.payload !== getStage5ActiveSource()?.payload) throw new Error(reason || "Review the updated result first.");
    $("s5AnnouncementInput").value = announce;
    const body = {
      flip_stage: flip,
      announcement: announce,
      ensure_roster: true,
      emails: buildClientEmailMap(),
      school_domain: ($("portalDomainInput") && $("portalDomainInput").value.trim()) || "wahyan.edu.hk",
      school_year: ($("portalYearInput") && $("portalYearInput").value.trim()) || "2026-2027",
      ask_math_module: Boolean($("portalAskMathCheck") ? $("portalAskMathCheck").checked : true),
      external_3rd_options: splitCsvList($("portalExt3Input") ? $("portalExt3Input").value : ""),
      external_4th_options: splitCsvList($("portalExt4Input") ? $("portalExt4Input").value : ""),
    };
    if (s5Src.kind === "final") {
      body.stage2_result = s5Src.payload;
      body.baseline = s5Src.saved ? s5Src.baseline : state.stage2.baseline;
    } else if (s5Src.kind === "round1") {
      body.scenario = s5Src.payload;
    } else {
      body.baseline = s5Src.payload;
    }
    body.queued_appeals = state.stage2.appeals.length;
    const res = await portalApiPost("/api/portal/publish-final", body);
    if (reqTarget === state.portal.target) {
      state.stage5.publishedSource = s5Src.payload;
      state.stage5.receipt = `${targetLabel} · ${studentCount(res.published_count)} · ${scheduleTime(res.published_at)}`;
    }
    if (reqTarget === "simulator") {
      broadcastPortalChange("final_published", { stage: flip });
    }
    const syncedN = Number(res.roster_synced_count || 0);
    const rosterNote = syncedN > 0 ? `, synced ${syncedN} student${syncedN === 1 ? "" : "s"} to roster` : "";
    const apNote = s5Src.kind === "final" ? ` (${res.appeals_notified} appeal outcomes${rosterNote})` : ` (Round 1, no appeals${rosterNote})`;
    const simHint = reqTarget === "simulator" ? " Switch to Live Firebase in Portal settings to publish online." : "";
    showPortalFeedback(
      "Final results published",
      `Published ${res.published_count} timetable${res.published_count === 1 ? "" : "s"} to ${targetLabel}${apNote}.${simHint}`
    );
    state.portal.noticeKey = "";
    await handlePortalRefreshStatus(true);
    renderStage5();
    updateHeaderStatus();
  } catch (err) {
    showAlert("Could not publish final results", err.message);
  } finally {
    state.portal.publishing = false;
    if (btn) btn.textContent = prevTxt;
    refreshPortalBridgeUI();
  }
}

async function handlePortalTestConnection() {
  clearAlert();
  clearPortalFeedback();
  const btn = $("btnPortalTestConnection");
  const prev = btn ? btn.textContent : "Test connection";
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Testing…";
  }
  const reqTarget = state.portal.target;
  const request = ++statusRequest;
  try {
    const data = await portalApiPost("/api/portal/status", {});
    if (request !== statusRequest) return;
    renderPortalStatus(data, reqTarget);
    const label = reqTarget === "firebase" ? "Live Firebase" : "Local simulator";
    showPortalFeedback(
      "Connection ok",
      `${label}: ${data.total_roster} roster, ${data.submitted_count} submitted, ${data.appeals_count || 0} appeals.`
    );
  } catch (err) {
    showPortalFeedback("Connection failed", err.message);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = prev;
    }
  }
}

// ---------------------------------------------------------------------------
// Stage 5: Clean Next-Year Roster Pack (strictly rank-, merit-, & score-free)
// ---------------------------------------------------------------------------

function getStage5ActiveSource() {
  const hasFinal = Boolean(state.stage2.results && (state.stage2.results.students || []).length > 0);
  const r1Sc = state.stage2.baseline ? state.stage2.baselineScenario : getActiveScenario();
  const hasR1Sc = Boolean(r1Sc && (r1Sc.students || []).length > 0);
  const hasBaseline = Boolean(state.stage2.baseline && (state.stage2.baseline.students || []).length > 0);
  const saved = state.stage5.savedUpload;
  if (state.stage5.sourcePref === "upload" && saved) return saved;
  if (isRound1Outdated()) return null;
  if (state.stage5.sourcePref === "round1" && (hasR1Sc || hasBaseline)) {
    return hasR1Sc
      ? { kind: "round1", label: "Round 1 result (no appeals)", shortPill: "Round 1 result (no appeals)", payload: r1Sc }
      : { kind: "baseline", label: "Round 1 result (no appeals)", shortPill: "Round 1 result (no appeals)", payload: state.stage2.baseline };
  }
  if (isFinalOutdated()) return null;
  if (hasFinal) {
    return { kind: "final", label: "Final result", shortPill: "Final result", payload: state.stage2.results };
  }
  if (saved) return saved;
  if (hasR1Sc) {
    return { kind: "round1", label: "Round 1 result (no appeals)", shortPill: "Round 1 result (no appeals)", payload: r1Sc };
  }
  if (hasBaseline) {
    return { kind: "baseline", label: "Round 1 result (no appeals)", shortPill: "Round 1 result (no appeals)", payload: state.stage2.baseline };
  }
  return null;
}

function buildClientEmailMap() {
  const map = {};
  const addList = (list) => {
    for (const st of list || []) {
      if (!st) continue;
      const sid = String(st.id_str ?? st.id ?? st.studentId ?? "").trim().replace(/\.0$/, "");
      const em = String(st.email || "").trim().toLowerCase();
      if (sid && em && em.includes("@") && !map[sid]) {
        map[sid] = em;
      }
    }
  };
  if (state.cohort) addList(state.cohort.students);
  if (state.f4Repeaters) addList(state.f4Repeaters);
  if (state.portal.roster) addList(state.portal.roster.students);
  if (state.portal.status) addList(state.portal.status.missing_students);
  return map;
}

function deriveCleanEmail(st, idStr, emailMap, domain) {
  const raw = String(st.email || emailMap[idStr] || "").trim().toLowerCase();
  if (raw && raw.includes("@")) return raw;
  const dom = String(domain || "wahyan.edu.hk").trim().toLowerCase();
  const slug = String(idStr || "").toLowerCase().replace(/[^a-z0-9._-]+/g, "");
  if (!dom || !slug) return "";
  return `${slug.startsWith("s") ? slug : `s${slug}`}@${dom}`;
}

const GENERIC_EXT3_RE = /^(?:external(?:\s*\(?\s*3rd\s*\)?)?|free(?:\s*\/\s*external)?)$/i;
const GENERIC_EXT4_RE = /^(?:external(?:\s*\(?\s*4th\s*\)?)?|extra)$/i;

function formatCleanExternalNote(st) {
  const parts = [];
  const e3 = (st.external_3rd || []).map((x) => String(x || "").trim()).filter(Boolean);
  const e4 = (st.external_4th || []).map((x) => String(x || "").trim()).filter(Boolean);
  e3.forEach((s) => {
    if (GENERIC_EXT3_RE.test(s)) parts.push("External elective");
    else {
      const clean = s.replace(/\(\s*3rd\s*\)/gi, "").trim();
      parts.push(clean ? `${clean} (External elective)` : "External elective");
    }
  });
  e4.forEach((s) => {
    if (GENERIC_EXT4_RE.test(s)) parts.push("Extra elective");
    else {
      const clean = s.replace(/\(\s*4th\s*\)/gi, "").trim();
      parts.push(clean ? `${clean} (Extra elective)` : "Extra elective");
    }
  });
  if (parts.length > 0) return parts.join("; ");
  const raw = String(st.external_elective || "").trim();
  if (!raw) return "";
  if (GENERIC_EXT3_RE.test(raw)) return "External elective";
  return raw
    .replace(/\(\s*3rd\s*\)/gi, "(External elective)")
    .replace(/\(\s*4th\s*\)/gi, "(Extra elective)")
    .replace(/\bexternal\s+3rd\b/gi, "External elective")
    .replace(/\bexternal\s+4th\b/gi, "Extra elective");
}

function isFreeExternalAsgn(asgn) {
  if (!asgn) return true;
  if (asgn.is_external || asgn.isExternal) return true;
  const subj = String(asgn.subject || "").trim();
  if (!subj) return true;
  const low = subj.toLowerCase();
  if (["free", "external", "free / external", "study", "none", "-", "—"].includes(low)) return true;
  return /\s*\(external\)\s*$/i.test(subj);
}

function sortCleanStudents(a, b) {
  const clsCmp = String(a.class || "").localeCompare(String(b.class || ""), undefined, { numeric: true });
  if (clsCmp !== 0) return clsCmp;
  const na = parseInt(String(a.num), 10);
  const nb = parseInt(String(b.num), 10);
  if (!Number.isNaN(na) && !Number.isNaN(nb) && na !== nb) return na - nb;
  return String(a.id_str || "").localeCompare(String(b.id_str || ""), undefined, { numeric: true });
}

function buildCleanRosterDataClient(payload) {
  const domain = ($("portalDomainInput") && $("portalDomainInput").value.trim()) || "wahyan.edu.hk";
  const emailMap = buildClientEmailMap();
  const blockNames = (payload.block_names || []).map((b) => String(b).trim()).filter(Boolean);
  const blocks = blockNames.length ? blockNames : ["X1", "X2", "X3"];

  const sectionMap = new Map();
  for (const r of payload.rosters || []) {
    const rb = String(r.block || "").trim();
    const rs = String(r.subject || "").trim();
    const rid = String(r.id_str ?? r.id ?? "").trim().replace(/\.0$/, "");
    if (rb && rs && rid && !/\s*\(external\)\s*$/i.test(rs)) {
      sectionMap.set(`${rb}::${rid}`, rs);
    }
  }

  const subjOrder = payload.offered_subjects || payload.subjects || [];
  const subjRank = new Map(subjOrder.map((s, i) => [String(s).trim(), i]));
  const cmpSubj = (a, b) => {
    const ba = a.replace(/\s*\(\d+\)\s*$/, "").trim();
    const bb = b.replace(/\s*\(\d+\)\s*$/, "").trim();
    const ra = subjRank.has(ba) ? subjRank.get(ba) : (subjRank.has(a) ? subjRank.get(a) : 9999);
    const rb = subjRank.has(bb) ? subjRank.get(bb) : (subjRank.has(b) ? subjRank.get(b) : 9999);
    if (ra !== rb) return ra - rb;
    return a.localeCompare(b);
  };

  const blockGroups = {};
  const freeGroups = {};
  blocks.forEach((bn) => {
    blockGroups[bn] = {};
    freeGroups[bn] = [];
  });
  const mathGroups = { M1: [], M2: [] };
  const cleanStudents = [];

  for (const st of payload.students || []) {
    const idStr = String(st.id_str ?? st.id ?? st.studentId ?? "").trim().replace(/\.0$/, "");
    const rawMath = "assigned_math_module" in st ? st.assigned_math_module : (st.math_module || "");
    const mm = String(rawMath || "").trim().toUpperCase();
    const mathMod = mm === "M1" || mm === "M2" ? mm : "";
    const ext3 = (st.external_3rd || []).map((x) => String(x || "").trim()).filter(Boolean);
    const externalNote = formatCleanExternalNote(st);
    const rawAsgns = st.assignments || st.round1_assignments || [];
    const byBlock = {};
    rawAsgns.forEach((a, idx) => {
      const bn = String((a && a.block) || blocks[idx] || "").trim();
      if (bn) byBlock[bn] = a;
    });

    const entry = {
      class: String(st.class || st.class_name || "").trim(),
      num: st.num ?? st.class_no ?? "",
      id_str: idStr,
      name: String(st.name || "").trim(),
      chi_name: String(st.chi_name || "").trim(),
      email: deriveCleanEmail(st, idStr, emailMap, domain),
      blocks: {},
      math_module: mathMod,
      external: externalNote,
    };

    for (const bn of blocks) {
      const a = byBlock[bn];
      if (!a || isFreeExternalAsgn(a)) {
        let extName = String((a && a.external_subject) || "").trim();
        if (!extName && a && a.subject && /\s*\(external\)\s*$/i.test(String(a.subject))) {
          extName = String(a.subject).replace(/\s*\(external\)\s*$/i, "").trim();
        }
        if (!extName && ext3.length) {
          extName = ext3.filter((x) => !GENERIC_EXT3_RE.test(x)).join(", ");
        }
        const cleanExtName = extName && !GENERIC_EXT3_RE.test(extName)
          ? extName.replace(/\(\s*3rd\s*\)/gi, "").trim()
          : "";
        entry.blocks[bn] = cleanExtName ? `Free (${cleanExtName})` : "Free / External";
        freeGroups[bn].push(entry);
      } else {
        const subjLbl = sectionMap.get(`${bn}::${idStr}`) || String(a.subject || "").trim();
        entry.blocks[bn] = subjLbl;
        if (!blockGroups[bn][subjLbl]) blockGroups[bn][subjLbl] = [];
        blockGroups[bn][subjLbl].push(entry);
      }
    }

    if (mathMod === "M1" || mathMod === "M2") {
      mathGroups[mathMod].push(entry);
    }
    cleanStudents.push(entry);
  }

  cleanStudents.sort(sortCleanStudents);

  const groups = [];
  for (const bn of blocks) {
    for (const subjLbl of Object.keys(blockGroups[bn]).sort(cmpSubj)) {
      const members = [...blockGroups[bn][subjLbl]].sort(sortCleanStudents);
      groups.push({
        key: `${bn}::${subjLbl}`,
        block: bn,
        subject: subjLbl,
        label: `${bn} - ${subjLbl}`,
        isFree: false,
        students: members,
      });
    }
    if (freeGroups[bn].length > 0) {
      groups.push({
        key: `${bn}::__FREE__`,
        block: bn,
        subject: "Free / External",
        label: `${bn} - Free / External`,
        isFree: true,
        students: [...freeGroups[bn]].sort(sortCleanStudents),
      });
    }
  }
  for (const mod of ["M1", "M2"]) {
    if (mathGroups[mod].length > 0) {
      groups.push({
        key: `Ext Math::${mod}`,
        block: "Ext Math",
        subject: mod,
        label: `Ext Math - ${mod}`,
        isFree: false,
        students: [...mathGroups[mod]].sort(sortCleanStudents),
      });
    }
  }

  return {
    blockNames: blocks,
    students: cleanStudents,
    groups,
    m1Count: mathGroups.M1.length,
    m2Count: mathGroups.M2.length,
    emailMap,
  };
}

function setActiveS5Tab(tabName) {
  state.stage5.activeTab = tabName === "master" ? "master" : "groups";
  const isMaster = state.stage5.activeTab === "master";
  $("s5TabGroups").tabIndex = isMaster ? -1 : 0;
  $("s5TabMaster").tabIndex = isMaster ? 0 : -1;
  if ($("s5TabGroups")) $("s5TabGroups").setAttribute("aria-selected", String(!isMaster));
  if ($("s5TabMaster")) $("s5TabMaster").setAttribute("aria-selected", String(isMaster));
  if ($("s5PanelGroups")) $("s5PanelGroups").hidden = isMaster;
  if ($("s5PanelMaster")) $("s5PanelMaster").hidden = !isMaster;
}

// Portal stage alone cannot establish which local result was published.
function isCurrentSourcePublished() {
  return Boolean(state.stage5.publishedSource && state.stage5.publishedSource === getStage5ActiveSource()?.payload);
}

function updatePublishStatus() {
  const tag = $("s5PublishStatusTag");
  const current = isCurrentSourcePublished();
  tag.className = current ? "tag tag--success" : "tag";
  $("releaseReceipt").hidden = !current || !state.stage5.receipt;
  $("releaseReceipt").textContent = current ? state.stage5.receipt || "" : "";
  if (current) tag.textContent = "Published";
  else if (state.stage5.publishedSource) tag.textContent = "Different result published";
  else if (["final_published", "completed"].includes(state.portal.status?.stage)) tag.textContent = "Portal in final stage";
  else tag.textContent = state.portal.status ? "Not published" : "Status unknown";
}

function renderStage5() {
  const src = getStage5ActiveSource();
  const pill = $("s5SourcePill");
  const meta = $("s5SourceMeta");
  const emptyEl = $("s5EmptyState");
  const panelEl = $("s5RosterPanel");
  const toggleWrap = $("s5SourceToggleWrap");
  const auditBtn = $("btnS5DownloadFullAudit");

  const hasFinal = Boolean(state.stage2.results && (state.stage2.results.students || []).length > 0);
  const hasRound1 = Boolean(getActiveScenario() || state.stage2.baseline);
  if (toggleWrap) {
    const hasSaved = Boolean(state.stage5.savedUpload);
    toggleWrap.hidden = !(hasFinal && hasRound1 || hasSaved && (hasFinal || hasRound1));
    $("btnS5SourceFile").hidden = !hasSaved;
    $("btnS5SourceFile").setAttribute("aria-pressed", String(Boolean(src?.saved)));
    $("btnS5SourceFinal").hidden = !hasFinal;
    $("btnS5SourceFinal").disabled = isFinalOutdated();
    $("btnS5SourceRound1").disabled = isRound1Outdated();
    if ($("btnS5SourceFinal")) $("btnS5SourceFinal").setAttribute("aria-pressed", String(Boolean(src && src.kind === "final" && !src.saved)));
    if ($("btnS5SourceRound1")) $("btnS5SourceRound1").setAttribute("aria-pressed", String(Boolean(src && (src.kind === "round1" || src.kind === "baseline"))));
  }

  updatePublishStatus();

  const outdated = !src && (isRound1Outdated() || isFinalOutdated());
  $("s5Outdated").hidden = !outdated;
  $("btnRegenerate").textContent = isRound1Outdated() ? "Plan & allocate" : "Finalise results";
  if (!src) {
    state.stage5._lastData = null;
    if (pill) {
      pill.textContent = outdated ? "Regeneration required" : "No result loaded";
      pill.className = "tag";
    }
    if (meta) meta.textContent = outdated ? "" : "No result loaded";
    if (emptyEl) emptyEl.hidden = outdated;
    if (panelEl) panelEl.hidden = true;
    refreshPortalBridgeUI();
    return;
  }

  const data = buildCleanRosterDataClient(src.payload);
  state.stage5._lastData = data;
  const year = ($("portalYearInput") && $("portalYearInput").value.trim()) || "2026-2027";

  if (pill) {
    pill.textContent = src.shortPill;
    pill.className = src.kind === "final" ? "tag tag--success" : "tag tag--accent";
  }
  if (meta) {
    const tags = [
      `<span class="tag ${src.kind === "final" ? "tag--success" : "tag--accent"}">${escapeHtml(src.label)}</span>`,
      `<span class="tag">${studentCount(data.students.length)}</span>`,
      `<span class="tag">${data.groups.length} teaching groups</span>`,
      `<span class="tag">${escapeHtml(data.blockNames.join(", "))}</span>`,
    ];
    if (data.m1Count || data.m2Count) {
      tags.push(`<span class="tag">M1 ${data.m1Count}, M2 ${data.m2Count}</span>`);
    }
    meta.innerHTML = tags.join("");
  }

  if ($("s5RosterSubline")) {
    $("s5RosterSubline").textContent = `${year} (${src.label})`;
  }
  if (auditBtn) {
    const canAudit = !src.saved && (src.kind === "final" || (src.kind === "round1" && Boolean(state.results)));
    auditBtn.disabled = !canAudit;
    $("s5AuditUnavailable").hidden = canAudit;
    auditBtn.setAttribute("aria-describedby", "s5CommitteeLabel s5AuditPrivacy" +
      (canAudit ? "" : " s5AuditUnavailable"));
    auditBtn.title = canAudit
      ? "Download full allocation committee audit workbook (includes preference ranks and marks)"
      : "Generate an initial or final allocation here to download the full audit";
  }

  if (emptyEl) emptyEl.hidden = true;
  if (panelEl) panelEl.hidden = false;

  if ($("s5KpiRow")) {
    $("s5KpiRow").innerHTML = `
      <div class="kpi-item">
        <span class="kpi-item__label">Students</span>
        <span class="kpi-item__value">${data.students.length}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Teaching groups</span>
        <span class="kpi-item__value">${data.groups.length}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Blocks</span>
        <span class="kpi-item__value kpi-item__value--text">${escapeHtml(data.blockNames.join(", "))}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Ext Math M1</span>
        <span class="kpi-item__value">${data.m1Count}</span>
      </div>
      <div class="kpi-item">
        <span class="kpi-item__label">Ext Math M2</span>
        <span class="kpi-item__value">${data.m2Count}</span>
      </div>
    `;
  }

  // Populate block filter
  const blkSel = $("s5BlockFilterSelect");
  if (blkSel) {
    const blocksPresent = [...data.blockNames];
    if (data.m1Count || data.m2Count) blocksPresent.push("Ext Math");
    const prevBlk = state.stage5.selectedBlock;
    blkSel.innerHTML = [
      `<option value="all">All blocks</option>`,
      ...blocksPresent.map((bn) => `<option value="${escapeHtml(bn)}">${escapeHtml(bn)}</option>`),
    ].join("");
    state.stage5.selectedBlock = prevBlk === "all" || blocksPresent.includes(prevBlk) ? prevBlk : "all";
    blkSel.value = state.stage5.selectedBlock;
  }

  // Populate master class filter
  const clsSel = $("s5MasterClassSelect");
  if (clsSel) {
    const classes = [];
    const seen = new Set();
    for (const st of data.students) {
      if (st.class && !seen.has(st.class)) {
        seen.add(st.class);
        classes.push(st.class);
      }
    }
    const prevCls = clsSel.value || "all";
    clsSel.innerHTML = [
      `<option value="all">All classes</option>`,
      ...classes.map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`),
    ].join("");
    clsSel.value = prevCls === "all" || seen.has(prevCls) ? prevCls : "all";
  }

  setActiveS5Tab(state.stage5.activeTab);
  renderStage5GroupView(data);
  renderStage5MasterView(data);
  refreshPortalBridgeUI();
}

function renderStage5GroupView(dataArg = null) {
  const data = dataArg || state.stage5._lastData;
  if (!data) return;
  const blkFilter = state.stage5.selectedBlock || "all";
  const visibleGroups = blkFilter === "all"
    ? data.groups
    : data.groups.filter((g) => g.block === blkFilter);

  if (state.stage5.selectedGroup !== "all" && !visibleGroups.some((g) => g.key === state.stage5.selectedGroup)) {
    state.stage5.selectedGroup = "all";
  }

  const grpSel = $("s5GroupSelect");
  if (grpSel) {
    grpSel.innerHTML = [
      `<option value="all">All groups (${visibleGroups.length})</option>`,
      ...visibleGroups.map(
        (g) => `<option value="${escapeHtml(g.key)}">${escapeHtml(g.label)} (${g.students.length})</option>`
      ),
    ].join("");
    grpSel.value = state.stage5.selectedGroup;
  }

  const chipBar = $("s5GroupChipBar");
  if (chipBar) {
    const allChip = `<button type="button" class="group-chip" data-s5-group="all" aria-pressed="${state.stage5.selectedGroup === "all"}">All groups <span class="group-chip__count">${visibleGroups.length}</span></button>`;
    const itemChips = visibleGroups
      .map(
        (g) => `<button type="button" class="group-chip" data-s5-group="${escapeHtml(g.key)}" aria-pressed="${state.stage5.selectedGroup === g.key}">${escapeHtml(g.label)} <span class="group-chip__count">${g.students.length}</span></button>`
      )
      .join("");
    chipBar.innerHTML = allChip + itemChips;
    chipBar.querySelectorAll("button[data-s5-group]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.stage5.selectedGroup = btn.dataset.s5Group;
        renderStage5GroupView(data);
        chipBar.querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
      });
    });
  }

  const activeGroups = state.stage5.selectedGroup === "all"
    ? visibleGroups
    : visibleGroups.filter((g) => g.key === state.stage5.selectedGroup);

  data.groupRows = activeGroups.flatMap(g => g.students.map(st => ({
    g, st,
    search: `${g.label} ${st.class} #${st.num} ${st.id_str} ${st.name} ${st.chi_name} ${st.email}`.toLowerCase(),
  })));
  data.visibleGroups = null;
  filterStage5Groups();
}

function sameRows(rows, previous) {
  return rows.length === previous?.length && rows.every((row, i) => row === previous[i]);
}

function filterStage5Groups() {
  const data = state.stage5._lastData;
  if (!data?.groupRows) return;
  const q = $("s5GroupSearchInput").value.trim().toLowerCase();
  const flatRows = q ? data.groupRows.filter(row => row.search.includes(q)) : data.groupRows;
  if (sameRows(flatRows, data.visibleGroups)) return;
  data.visibleGroups = flatRows;

  if ($("s5GroupCount")) {
    $("s5GroupCount").textContent = `${flatRows.length} seat assignment${flatRows.length === 1 ? "" : "s"}`;
  }

  const tbody = $("s5GroupTableBody");
  if (!tbody) return;
  tbody.closest(".table-wrap").scrollTop = 0;
  if (flatRows.length === 0) {
    tbody.innerHTML = `<tr><td colspan="9" class="muted-cell">No matching teaching group entries.</td></tr>`;
    return;
  }
  tbody.innerHTML = flatRows
    .map(
      ({ g, st }) => `
        <tr>
          <td>${escapeHtml(g.block)}</td>
          <td class="subj-name">${escapeHtml(g.subject)}</td>
          <td>${escapeHtml(st.class)}</td>
          <td class="num">${escapeHtml(st.num)}</td>
          <td class="num">${escapeHtml(st.id_str)}</td>
          <td>${escapeHtml(st.name)}</td>
          <td>${escapeHtml(st.chi_name)}</td>
          <td class="s2-slots-mono">${escapeHtml(st.email)}</td>
          <td>${escapeHtml(g.isFree ? st.external : "")}</td>
        </tr>
      `
    )
    .join("");
}

function renderStage5MasterView(dataArg = null) {
  const data = dataArg || state.stage5._lastData;
  if (!data) return;
  const thead = $("s5MasterTableHead");
  const tbody = $("s5MasterTableBody");
  if (!thead || !tbody) return;

  if (dataArg || !thead.children.length) thead.innerHTML = `
    <tr>
      <th scope="col">Class</th>
      <th scope="col" class="num">#</th>
      <th scope="col" class="num">ID</th>
      <th scope="col">Name</th>
      <th scope="col">姓名</th>
      <th scope="col">Email</th>
      ${data.blockNames.map((bn) => `<th scope="col">${escapeHtml(bn)}</th>`).join("")}
      <th scope="col">Mathematics module</th>
      <th scope="col">External</th>
    </tr>
  `;

  const clsFilter = ($("s5MasterClassSelect") && $("s5MasterClassSelect").value) || "all";
  const q = (($("s5MasterSearchInput") && $("s5MasterSearchInput").value) || "").trim().toLowerCase();
  const filtered = data.students.filter((st) => {
    if (clsFilter !== "all" && st.class !== clsFilter) return false;
    if (!q) return true;
    const hay = `${st.class} #${st.num} ${st.id_str} ${st.name} ${st.chi_name} ${st.email} ${Object.values(st.blocks).join(" ")} ${st.math_module} ${st.external}`.toLowerCase();
    return hay.includes(q);
  });

  if (sameRows(filtered, data.visibleStudents)) return;
  data.visibleStudents = filtered;
  tbody.closest(".table-wrap").scrollTop = 0;
  if ($("s5MasterCount")) {
    $("s5MasterCount").textContent = filtered.length === data.students.length
      ? `${data.students.length} students`
      : `${filtered.length} of ${data.students.length}`;
  }

  const colSpan = 8 + data.blockNames.length;
  if (filtered.length === 0) {
    tbody.innerHTML = `<tr><td colspan="${colSpan}" class="muted-cell">No matching students.</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map(
      (st) => `
        <tr>
          <td>${escapeHtml(st.class)}</td>
          <td class="num">${escapeHtml(st.num)}</td>
          <td class="num">${escapeHtml(st.id_str)}</td>
          <td>${escapeHtml(st.name)}</td>
          <td>${escapeHtml(st.chi_name)}</td>
          <td class="s2-slots-mono">${escapeHtml(st.email)}</td>
          ${data.blockNames.map((bn) => `<td>${escapeHtml(st.blocks[bn] || "")}</td>`).join("")}
          <td>${st.math_module ? `<span class="tag tag--accent">${escapeHtml(st.math_module)}</span>` : ""}</td>
          <td>${escapeHtml(st.external || "")}</td>
        </tr>
      `
    )
    .join("");
}

async function handleS5RosterExport(fmt) {
  const src = getStage5ActiveSource();
  if (!src) {
    showAlert("No result ready", "Load or generate an allocation result before downloading rosters.");
    return;
  }
  clearAlert();
  const schoolYear = ($("portalYearInput") && $("portalYearInput").value.trim()) || "2026-2027";
  const schoolDomain = ($("portalDomainInput") && $("portalDomainInput").value.trim()) || "wahyan.edu.hk";
  const emails = buildClientEmailMap();
  const body = {
    format: fmt,
    school_year: schoolYear,
    school_domain: schoolDomain,
    source_label: src.label,
    emails,
  };
  if (src.kind === "final") body.stage2_result = src.payload;
  else if (src.kind === "round1") body.scenario = src.payload;
  else body.baseline = src.payload;

  try {
    const defaultName = fmt === "zip"
      ? `Next_Year_Teaching_Groups_${schoolYear}.zip`
      : `Next_Year_Roster_Pack_${schoolYear}.xlsx`;
    await downloadExport("/api/rosters/export", body, defaultName);
  } catch (err) {
    showAlert("Roster export failed", err.message);
  }
}

async function handleS5UploadSavedResult(file) {
  if (state.stage5.loading || state.portal.publishing) return;
  clearAlert();
  state.stage5.loading = true;
  refreshPortalBridgeUI();
  try {
    const b64 = await readFileAsBase64(file);
    const data = await apiJson("/api/rosters/parse-result", {
      method: "POST",
      body: JSON.stringify({ filename: file.name, content_base64: b64 }),
    });
    const verified = Boolean(data.stage2_result);
    const shortPill = verified ? "Saved Final" : "Roster only";
    state.stage5.savedUpload = {
      saved: true, kind: verified ? "final" : "upload", shortPill,
      label: `${shortPill} (${file.name})`,
      payload: data.stage2_result || data.baseline,
      baseline: verified ? data.baseline : null,
    };
    state.stage5.sourcePref = "upload";
  } catch (err) {
    showAlert("File not loaded. The selected source is unchanged.", err.message);
  } finally {
    state.stage5.loading = false;
    renderStage5();
    updateHeaderStatus();
  }
}

async function handlePortalLoadAuditLogs() {
  clearAlert();
  try {
    const res = await portalApiPost("/api/portal/audit-logs", { limit: 50 });
    const logs = res.logs || [];
    $("portalAuditMeta").textContent = `${logs.length} of ${res.total} entries`;
    const body = $("portalAuditLogsBody");
    if (logs.length === 0) {
      body.innerHTML = `<tr><td colspan="4" class="muted-cell">No audit log entries recorded yet.</td></tr>`;
      return;
    }
    body.innerHTML = logs
      .map(
        (l) => `
        <tr>
          <td class="s2-slots-mono">${escapeHtml(l.createdAt || "")}</td>
          <td class="num">${escapeHtml(l.studentId || "")}</td>
          <td><span class="tag">${escapeHtml(l.action || "")}</span></td>
          <td class="s2-reason-cell">${escapeHtml(l.summary || "")}</td>
        </tr>`
      )
      .join("");
  } catch (err) {
    showAlert("Could not load audit logs", err.message);
  }
}

async function handleSimSeedDemo(kind) {
  clearAlert();
  clearPortalFeedback();
  try {
    const body = { kind };
    if (kind === "stage1" && state.cohort && !isCohortRosterOnly(state.cohort)) {
      const offered = getStage1OfferedSubjects() || [];
      body.students = getActiveParticipants().activeAll;
      body.subjects = offered;
      body.all_subjects = state.cohort.subjects;
      body.schoolYear = $("portalYearInput").value.trim() || "2026-2027";
    }
    if (kind === "stage2" && state.stage2.baseline) {
      body.baseline = state.stage2.baseline;
    }
    const res = await apiJson("/api/portal/seed-simulator-demo", {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (state.portal.target === "simulator") state.stage5.publishedSource = null;
    if (kind === "stage1") {
      renderPortalStatus(res, "simulator");
      if (res.config && Array.isArray(res.config.offeredSubjects)) {
        state.portal.lastSyncedLocalOfferedKey = JSON.stringify(res.config.offeredSubjects);
      }
      broadcastPortalChange("demo_seeded", { kind: "stage1" });
      showPortalFeedback(
        "Demo choices seeded",
        `${res.submitted_count}/${res.total_roster} submissions ready.`
      );
    } else {
      renderPortalStatus(res.status, "simulator");
      if (res.status && res.status.config && Array.isArray(res.status.config.offeredSubjects)) {
        state.portal.lastSyncedLocalOfferedKey = JSON.stringify(res.status.config.offeredSubjects);
      }
      broadcastPortalChange("demo_seeded", { kind: "stage2" });
      showPortalFeedback(
        "Demo appeals seeded",
        `${res.seeded_appeals} appeal(s) ready.`
      );
    }
  } catch (err) {
    showAlert("Simulator seed error", err.message);
  }
}

// Local committee workfiles use an allowlist. Portal credentials, sign-in state
// and cached server IDs must never be written to the file.
const WORKFILE_FORMAT = "subject-allocator/workfile/1";
const workFields = [
  "cohort", "order", "orderRawFile", "offeringsCustomized", "excludedMap", "f4Repeaters",
  "blockNames", "subjectsConfig", "allocationMode", "scoringTarget", "customWeightsRaw",
  "customWeightsPreset", "customWeightsCustomized", "customWeightsShiftExt3", "m1Cap", "m2Cap",
];
const appealFields = [
  "baseline", "orderRawFile", "appeals", "blockSwapMode", "appealPriorityMode",
  "capsOverride", "m1Cap", "m2Cap", "solvedInputs",
];
const pickFields = (record, names) => Object.fromEntries(names.map(name => [name, record[name]]));
let lastSavedWork = "";
let workfileBusy = false;

function captureWork() {
  const s = state.stage2;
  const resultCopy = data => {
    if (!data) return null;
    const { run_id, ...result } = data;
    return result;
  };
  return {
    ...pickFields(state, workFields),
    exhaustive: $("exhaustiveProofCheck").checked,
    defaultCap: $("defaultCapInput").value,
    results: resultCopy(state.results),
    solvedConfig: state.solvedInputs?.config ?? null,
    sameOrder: !state.results || state.solvedInputs?.order === state.order,
    appeals: {
      ...pickFields(s, appealFields),
      scenario: s.baselineScenario?.slug || null,
      results: resultCopy(s.results),
    },
    savedUpload: state.stage5.savedUpload,
  };
}

function workInProgress() {
  return state.solving || state.stage2.solving || state.stage2.queueTask || state.stage2.autoCarryPromise ||
    state.stage5.loading || state.portal.publishing || state.orderFormulaDraft.busy || state.stage2.orderFormulaDraft.busy;
}

function hasUnappliedFormulas(order, draft) {
  if (order?.detected_format !== "master_marksheet") return false;
  const applied = createEmptyFormulaDraft();
  syncFormulaDraftFromOrder(applied, order);
  return applied.tieBreaker !== draft.tieBreaker ||
    Object.keys(applied.formulas).some(key => applied.formulas[key] !== draft.formulas[key]);
}

function hasOpenEditor() {
  const filled = id => $(id).value.trim();
  return state.editingF4Id !== null || state.stage2.editingAppeal ||
    (state.cohort && ["f4IdInput", "f4NameInput", "f4ChiNameInput", "f4Ext3Input", "f4Ext4Input", "f4MathModuleSelect"].some(filled)) ||
    (state.stage2.baseline && ["s2DropSelect", "s2AddSelect", "s2BackupSelect", "s2Drop2Select", "s2Add2Select",
      "s2MathAppealSelect", "s2NoteInput"].some(filled)) ||
    hasUnappliedFormulas(state.order, state.orderFormulaDraft) ||
    hasUnappliedFormulas(state.stage2.baseline?.order, state.stage2.orderFormulaDraft);
}

function workChanged() {
  return Boolean(hasOpenEditor() || JSON.stringify(captureWork()) !== lastSavedWork);
}

async function workDigest(data) {
  const bytes = new TextEncoder().encode(JSON.stringify(data));
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("");
}

function validateWork(data) {
  const invalid = () => { throw new Error("This workfile is incomplete. Open the original file or a newer copy."); };
  const w = data?.work;
  const a = w?.appeals;
  if (!w || !a || !Array.isArray(w.blockNames) || w.blockNames.length < 2 || w.blockNames.length > 5 ||
      !Array.isArray(w.subjectsConfig) || !Array.isArray(w.f4Repeaters) || !Array.isArray(a.appeals) ||
      !workFields.every(k => Object.hasOwn(w, k)) || !appealFields.every(k => Object.hasOwn(a, k))) invalid();
  const students = rows => {
    if (!Array.isArray(rows) || !rows.length) invalid();
    const ids = new Set(rows.map(row => row.id_str));
    if (ids.size !== rows.length || ids.has("") || ids.has(undefined) || ids.has(null)) invalid();
    return ids;
  };
  const matchRoster = (rows, expected) => {
    const actual = students(rows);
    if (actual.size !== expected.size || [...actual].some(id => !expected.has(id))) invalid();
  };
  const checkFinal = (result, ids) => {
    matchRoster(result.students, ids);
    if (!Array.isArray(result.appeal_audit) ||
        result.appeal_audit.length !== result.summary?.total_appeals ||
        result.appeal_audit.some(ap => !ids.has(ap.student_id) || !ap.status)) invalid();
  };
  const cohortIds = w.cohort && students(w.cohort.students);
  if (w.f4Repeaters.length) students(w.f4Repeaters);
  if (w.results) {
    if (!w.cohort || !w.results.scenarios?.length || !w.results.scenarios.some(sc => sc.slug === data.scenario)) invalid();
    // Edits since the solve can legitimately differ from its eligible list.
    const config = JSON.parse(w.solvedConfig);
    if (!Array.isArray(config?.f4_repeaters) || !Array.isArray(config.excluded_ids)) invalid();
    for (const rep of config.f4_repeaters) cohortIds.add(rep.id_str);
    for (const id of config.excluded_ids) cohortIds.delete(id);
    for (const sc of w.results.scenarios) matchRoster(sc.students, cohortIds);
  }
  if (a.scenario && !w.results?.scenarios.some(sc => sc.slug === a.scenario)) invalid();
  if (!a.baseline && (a.appeals.length || a.results)) invalid();
  if (a.baseline) {
    const ids = students(a.baseline.students);
    if (a.appeals.some(ap => !ids.has(ap.student_id))) invalid();
    if (a.results) checkFinal(a.results, ids);
  }
  const upload = w.savedUpload;
  if (upload) {
    if (!upload.saved || !upload.payload) invalid();
    if (upload.kind === "final") checkFinal(upload.payload, students(upload.baseline?.students));
    else if (upload.kind === "upload" && upload.payload.roster_only) students(upload.payload.students);
    else invalid();
  }
}

function workEnvelope() {
  return {
    work: captureWork(), stage: state.activeStage, scenario: state.activeScenarioSlug,
    source: state.stage5.sourcePref,
  };
}

function restoreWork(data) {
  const w = data.work;
  const a = w.appeals;
  resetBaseline();
  clearAlert();
  clearPortalFeedback();
  state.results = state.solvedInputs = state.cohort = state.order = null;
  state.resultsStale = false;
  state.activeScenarioSlug = null;
  state.editingF4Id = null;
  state.orderFormulaDraft = createEmptyFormulaDraft();
  state.activeTab = "summary";
  state.stage2.activeTab = "audit";
  state.portal.roster = null;
  $("defaultCapInput").value = w.defaultCap;
  $("blockCountSelect").value = String(w.blockNames.length);
  $("exhaustiveProofCheck").checked = w.exhaustive;
  state.blockNames = w.blockNames;
  state.offeringsCustomized = false;
  selectCollectionTab(w.cohort && !isCohortRosterOnly(w.cohort) ? "btnReviewDemand" : "btnSourceFile");
  if (w.cohort) applyCohort(w.cohort);
  else {
    for (const id of ["setupSummaryLine", "r1CohortSummaryLine", "validationBox", "externalSummaryMeta"]) $(id).hidden = true;
    $("choicesMeta").replaceChildren();
    $("emptyState").hidden = false;
  }
  Object.assign(state, pickFields(w, workFields));
  syncFormulaDraftFromOrder(state.orderFormulaDraft, state.order);
  cancelF4Edit();
  renderOrderMeta();
  renderBlockNameInputs();
  renderRepeatersUI();
  renderSubjectsConfigTable();
  renderChoicesPreview();
  setAllocationMode(w.allocationMode);
  setScoringTarget(w.scoringTarget);
  setMathCapSynced("m1", w.m1Cap);
  setMathCapSynced("m2", w.m2Cap);
  updateCapacitySummary();
  updateR1CohortBanner();
  state.results = w.results;
  state.activeScenarioSlug = data.scenario;
  $("resultsSection").hidden = $("btnToggleSetup").hidden = !w.results;
  setSetupCollapsed(Boolean(w.results));
  if (w.results) {
    state.solvedInputs = { config: w.solvedConfig, order: w.sameOrder ? state.order : undefined };
    renderResults();
  }
  setStage1ResultsStale(true);
  if (a.baseline) {
    const scenario = w.results?.scenarios.find(sc => sc.slug === a.scenario);
    state.stage2.orderRawFile = a.orderRawFile;
    applyStage2Baseline(a.baseline, a.appeals, { scenario });
    state.stage2.capsOverride = a.capsOverride;
    setS2BlockSwapMode(a.blockSwapMode);
    setS2AppealPriorityMode(a.appealPriorityMode);
    setFinalMathCap("m1", a.m1Cap);
    setFinalMathCap("m2", a.m2Cap);
    renderS2CapsTable();
    state.stage2.results = a.results;
    state.stage2.solvedInputs = a.solvedInputs;
    if (a.results) {
      $("btnS2ToggleSetup").hidden = false;
      setS2SetupCollapsed(true);
      renderStage2Results();
    }
    renderS2QueueTable();
  }
  state.stage5.savedUpload = w.savedUpload;
  state.stage5.sourcePref = data.source;
  refreshResultValidity();
  setActiveStage(normalizeStageId(data.stage));
}

async function manageWorkfile(file) {
  if (workfileBusy) return;
  const message = $("workfileStatus");
  if (workInProgress()) {
    message.textContent = "Wait for the current operation to finish, then try again.";
    return;
  }
  workfileBusy = true;
  $("btnSaveWorkfile").disabled = $("btnOpenWorkfile").disabled = true;
  message.textContent = file ? "Checking workfile…" : "Preparing workfile…";
  try {
    if (file) {
      const incoming = JSON.parse(await file.text());
      if (incoming.format !== WORKFILE_FORMAT || !incoming.data ||
          incoming.digest !== await workDigest(incoming.data)) {
        throw new Error("This file has changed or is not a Subject Allocator workfile.");
      }
      validateWork(incoming.data);
      if (workChanged() && !window.confirm("Replace the current workbench? Any unsaved changes will be lost.")) {
        message.textContent = "Your current work was kept.";
        return;
      }
      const previous = structuredClone(workEnvelope());
      try {
        restoreWork(incoming.data);
      } catch (error) {
        restoreWork(previous);
        throw error;
      }
      lastSavedWork = JSON.stringify(captureWork());
      $("workfileDialog").close();
      showPortalFeedback("Workfile opened", `${file.name} restored. Check the selected source and portal target before publishing.`);
    } else {
        if (hasOpenEditor()) throw new Error("Finish or clear any open F4 or appeal entry and apply marksheet changes before saving.");
      const data = structuredClone(workEnvelope());
      validateWork(data);
      const contents = { format: WORKFILE_FORMAT, data, digest: await workDigest(data) };
      const blob = new Blob([JSON.stringify(contents)], { type: "application/json" });
      const date = new Date().toLocaleDateString("sv-SE", { timeZone: "Asia/Hong_Kong" });
      downloadFile(URL.createObjectURL(blob), `Committee_${date}.allocator.json`);
      lastSavedWork = JSON.stringify(data.work);
      message.textContent = "Download started. Check that the workfile is on your device before closing.";
    }
  } catch (err) {
    message.textContent = err instanceof SyntaxError ? "Choose an intact .allocator.json workfile." : err.message;
  } finally {
    $("btnSaveWorkfile").disabled = $("btnOpenWorkfile").disabled = false;
    workfileBusy = false;
  }
}

function initWorkfiles() {
  lastSavedWork = JSON.stringify(captureWork());
  $("btnWorkfile").addEventListener("click", () => {
    $("workfileStatus").textContent = workChanged() ? "You have unsaved changes." : "";
    $("workfileDialog").showModal();
  });
  $("btnCloseWorkfile").addEventListener("click", () => $("workfileDialog").close());
  $("btnSaveWorkfile").addEventListener("click", () => manageWorkfile(null));
  $("btnOpenWorkfile").addEventListener("click", () => $("workfileInput").click());
  $("workfileInput").addEventListener("change", event => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) manageWorkfile(file);
  });
  window.addEventListener("beforeunload", event => {
    if (!workfileBusy && !workInProgress() && !workChanged()) return;
    event.preventDefault();
    event.returnValue = true;
  });
}

function init() {
  const masthead = document.querySelector(".app-header");
  new ResizeObserver(() => {
    const height = getComputedStyle(masthead).position === "sticky" ? masthead.offsetHeight : 0;
    document.documentElement.style.setProperty("--masthead-height", `${height}px`);
  }).observe(masthead);
  readInitialUrlState();

  // --- 5-stage free-jump stepper & hash routing ---
  $("btnStage1").addEventListener("click", () => setActiveStage("stage-1", true));
  $("btnStage2").addEventListener("click", () => setActiveStage("stage-2", true));
  $("btnStage3").addEventListener("click", () => setActiveStage("stage-3", true));
  $("btnStage4").addEventListener("click", () => setActiveStage("stage-4", true));
  $("btnStage5").addEventListener("click", () => setActiveStage("stage-5", true));
  window.addEventListener("hashchange", () => {
    const h = String(window.location.hash || "").replace(/^#/, "").trim();
    if (!h) return;
    if (h === "portal") {
      openPortalSettingsModal();
      return;
    }
    const target = normalizeStageId(h);
    if (target !== state.activeStage) {
      setActiveStage(target, false);
    }
  });

  // --- Portal settings native <dialog> ---
  $("btnStagePortal").addEventListener("click", openPortalSettingsModal);
  $("btnClosePortalModal").addEventListener("click", closePortalSettingsModal);
  document.querySelectorAll("[data-open-portal-settings]").forEach((btn) => {
    btn.addEventListener("click", openPortalSettingsModal);
  });
  const portalDlg = $("portalWorkspace");
  if (portalDlg) {
    portalDlg.addEventListener("click", (e) => {
      if (e.target === portalDlg) closePortalSettingsModal();
    });
    portalDlg.addEventListener("close", () => {
      if ($("btnStagePortal")) $("btnStagePortal").setAttribute("aria-expanded", "false");
    });
  }

  // --- Stage forward & back navigation CTAs ---
  $("collectionTabs").querySelectorAll('[role="tab"]').forEach(tab => {
    tab.addEventListener("click", () => selectCollectionTab(tab.id));
  });
  $("offeringColumns").querySelectorAll("button").forEach((btn) => {
    btn.addEventListener("click", () => setOfferingColumns(btn.dataset.columns));
  });
  document.querySelectorAll("[data-return-round1]").forEach((btn) => {
    btn.addEventListener("click", () => setActiveStage("stage-2"));
  });
  $("btnContinueStage2").addEventListener("click", () => {
    setActiveStage("stage-2", true);
  });
  $("btnR1BackToStage1").addEventListener("click", () => setActiveStage("stage-1", true));
  $("btnR1LoadSample").addEventListener("click", handleLoadSample);
  $("btnEditOfferingsStage1").addEventListener("click", () => {
    setActiveStage("stage-1", true);
    selectCollectionTab("btnS1Offerings", true);
  });
  $("btnS2BackToStage1").addEventListener("click", () => setActiveStage("stage-2", true));
  $("btnProceedStage4").addEventListener("click", () => {
    setActiveStage("stage-4", true);
  });
  $("btnS4BackToStage3").addEventListener("click", () => setActiveStage("stage-3", true));
  $("btnS4GoStage3").addEventListener("click", () => setActiveStage("stage-3", true));
  $("btnS4LoadSample").addEventListener("click", handleS2LoadSample);
  $("btnS4SkipToRosters").addEventListener("click", () => {
    state.stage5.sourcePref = "round1";
    setActiveStage("stage-5", true);
  });
  $("btnProceedStage5").addEventListener("click", () => {
    state.stage5.sourcePref = "final";
    setActiveStage("stage-5", true);
  });
  $("btnS5GoStage2").addEventListener("click", () => setActiveStage("stage-2", true));
  const loadSampleForRosters = async () => {
    if (await handleLoadSample()) setActiveStage("stage-2");
  };
  $("btnS5LoadSample").addEventListener("click", loadSampleForRosters);

  $("btnDismissAlert").addEventListener("click", clearAlert);
  $("btnLoadSampleTop").addEventListener("click", () => {
    if (state.activeStage === "stage-3" || state.activeStage === "stage-4") handleS2LoadSample();
    else if (state.activeStage === "stage-5") loadSampleForRosters();
    else handleLoadSample();
  });
  $("btnLoadSampleEmpty").addEventListener("click", handleLoadSample);
  $("btnToggleSetup").addEventListener("click", () => setSetupCollapsed(!state.setupCollapsed));
  for (const id of ["schoolReport", "finalClassReports"]) {
    $(id).addEventListener("click", async () => {
      const result = id === "schoolReport" ? getActiveScenario() : getStage5ActiveSource()?.payload;
      if (!result || $(id).disabled) return;
      try {
        await downloadExport("/api/export/school", { result }, result.planning_only ? "Staffing.xlsx" : "Classes.zip");
      } catch (err) { showAlert("Report unavailable", err.message); }
    });
  }
  $("publishTimetables").addEventListener("click", handlePortalPublishRound1);
  $("btnProceedStage2").addEventListener("click", () => {
    const sc = getActiveScenario();
    if (sc) proceedToStage2FromScenario(sc.slug);
  });

  document.querySelectorAll("[data-collection-tab]").forEach(btn => {
    btn.addEventListener("click", () => selectCollectionTab(btn.dataset.collectionTab, true));
  });

  // --- Stage 1 global block layout toggle ---
  const applyGlobalBlockRule = (rule) => {
    let changed = false;
    state.subjectsConfig.forEach((sc) => {
      if (sc.block_rule !== rule) {
        sc.block_rule = rule;
        changed = true;
      }
    });
    state.offeringsCustomized = true;
    if (changed && state.results) setStage1ResultsStale(true);
    renderSubjectsConfigTable();
    updateCapacitySummary();
  };
  $("btnLayoutSpread").addEventListener("click", () => applyGlobalBlockRule("spread"));
  $("btnLayoutFlexible").addEventListener("click", () => applyGlobalBlockRule("any"));

  // --- Stage 2 compact offerings quick-edit drawer ---
  $("btnToggleQuickOfferings").addEventListener("click", () => {
    state.quickOfferingsOpen = !state.quickOfferingsOpen;
    $("r1QuickOfferingsDrawer").hidden = !state.quickOfferingsOpen;
    $("btnToggleQuickOfferings").setAttribute("aria-expanded", String(state.quickOfferingsOpen));
    $("btnToggleQuickOfferings").textContent = state.quickOfferingsOpen ? "Hide edit" : "Quick edit";
  });
  $("r1QuickCapInput").addEventListener("change", () => {
    if (!$("r1QuickCapInput").value) return renderR1OfferingsBar();
    const cap = Math.max(1, Math.min(200, parseInt($("r1QuickCapInput").value, 10) || 32));
    $("r1QuickCapInput").value = String(cap);
    $("defaultCapInput").value = String(cap);
    state.subjectsConfig.forEach((sc) => {
      sc.max_class_size = cap;
    });
    state.offeringsCustomized = true;
    if (state.results) setStage1ResultsStale(true);
    renderSubjectsConfigTable();
    updateCapacitySummary();
  });

  // --- File dropzones ---
  wireDropzone($("choicesDropzone"), $("choicesFileInput"), handleChoicesUpload);
  wireDropzone($("orderDropzone"), $("orderFileInput"), handleOrderUpload);
  wireDropzone($("f4Dropzone"), $("f4FileInput"), handleF4FileUpload);
  wireDropzone($("portalRosterDropzone"), $("portalRosterFileInput"), handlePortalRosterUpload);
  wireDropzone($("s5UploadDropzone"), $("s5UploadFileInput"), handleS5UploadSavedResult);

  $("choicesPreviewClassSelect").addEventListener("change", renderChoicesPreview);
  $("choicesPreviewSearchInput").addEventListener("input", renderChoicesPreview);
  $("choicesPreviewDisclosure").addEventListener("toggle", () => {
    if ($("choicesPreviewDisclosure").open) renderChoicesPreview();
  });

  $("excludeSearchInput").addEventListener("input", renderExcludeStudentPicker);
  $("btnAddExcluded").addEventListener("click", handleAddExcludedStudent);
  $("btnAddF4Repeater").addEventListener("click", handleSaveF4Repeater);
  $("btnCancelF4Edit").addEventListener("click", () => {
    const index = state.f4Repeaters.findIndex(rep => rep.id_str === state.editingF4Id);
    cancelF4Edit();
    document.querySelector(`[data-edit-f4="${index}"]`)?.focus();
  });
  $("f4Ext3Input").addEventListener("input", updateF4RankHighlights);

  $("orderFormatSelect").addEventListener("change", () => {
    if (state.orderRawFile) parseOrderFromSource(state.orderRawFile, { resetFormulas: false });
  });
  $("orderValueTypeSelect").addEventListener("change", () => {
    if (state.orderRawFile) parseOrderFromSource(state.orderRawFile, { resetFormulas: false });
  });
  $("btnApplyPasteOrder").addEventListener("click", () => {
    const text = $("orderPasteInput").value.trim();
    if (!text) {
      $("orderPasteHelper").textContent = "Paste at least a header row and one data row.";
      return;
    }
    $("orderPasteHelper").textContent = "";
    parseOrderFromSource({ filename: "pasted_order.csv", text }, { resetFormulas: true });
  });
  $("btnClearOrder").addEventListener("click", () => {
    state.order = null;
    if (state.cohort?.scheduled) setAllocationMode("strict_merit");
    state.orderRawFile = null;
    state.orderFormulaDraft = createEmptyFormulaDraft();
    $("orderPasteInput").value = "";
    setStage1ResultsStale(Boolean(state.results));
    renderOrderMeta();
    renderOrderPriorityHint();
  });

  $("blockCountSelect").addEventListener("change", handleBlockCountChange);
  $("btnApplyDefaultCap").addEventListener("click", () => {
    const cap = Math.max(1, Math.min(200, parseInt($("defaultCapInput").value, 10) || 32));
    $("defaultCapInput").value = String(cap);
    state.subjectsConfig.forEach((sc) => {
      sc.max_class_size = cap;
    });
    state.offeringsCustomized = true;
    if (state.results) setStage1ResultsStale(true);
    renderSubjectsConfigTable();
    updateCapacitySummary();
  });
  $("btnResetSuggested").addEventListener("click", () => {
    state.offeringsCustomized = false;
    const cap = Math.min(200, Math.max(1, parseInt($("defaultCapInput").value, 10) || 32));
    $("defaultCapInput").value = String(cap);
    if (state.cohort && !isCohortRosterOnly(state.cohort)) {
      state.subjectsConfig = buildSuggestedSubjectsConfig(state.cohort, state.blockNames.length, cap);
    } else {
      state.blockNames = ["X1", "X2", "X3"];
      $("blockCountSelect").value = "3";
      $("defaultCapInput").value = "32";
      state.subjectsConfig = buildDefaultOfferingsConfig(3, 32);
      setMathCapSynced("m1", DEFAULT_MATH_CAP);
      setMathCapSynced("m2", DEFAULT_MATH_CAP);
      $("portalExt3Input").value = "Music, ERS, PE";
      $("portalExt4Input").value = "Music, ERS, PE";
      renderBlockNameInputs();
    }
    if (state.results) setStage1ResultsStale(true);
    renderSubjectsConfigTable();
    renderChoicesPreview();
    renderCustomWeightsBand();
    renderF4RanksGrid();
    renderF4Table();
    updateStage1FormulaOffStates();
    updateCapacitySummary();
    scheduleLocalOfferedSubjectsSync({ immediate: true });
  });

  ["m1", "m2"].forEach((which) => {
    const id = which.toUpperCase() + "CapInput";
    [which + "CapInput", "r1Quick" + id, "portal" + id].forEach((inputId) => {
      $(inputId).addEventListener("change", e => setMathCapSynced(which, e.target.value));
    });
    $("s2" + id).addEventListener("change", e => setFinalMathCap(which, e.target.value));
  });

  $("btnModeCohort").addEventListener("click", () => setAllocationMode("cohort_satisfaction"));
  $("btnModeMerit").addEventListener("click", () => setAllocationMode("strict_merit"));
  $("scoringTargetSelect").addEventListener("change", (e) => {
    setScoringTarget(e.target.value);
  });
  document.querySelectorAll("#scoringTargetToggle button[data-target-val]").forEach((btn) => {
    btn.addEventListener("click", () => setScoringTarget(btn.dataset.targetVal));
  });
  document.querySelectorAll("#customWeightPresets button[data-weight-preset]").forEach((btn) => {
    btn.addEventListener("click", () => applyCustomWeightPreset(btn.dataset.weightPreset));
  });
  $("customWeightsShiftExt3").addEventListener("change", (e) => {
    state.customWeightsShiftExt3 = Boolean(e.target.checked);
    state.customWeightsCustomized = true;
    updateCustomWeightsVisibility();
    if (state.results) setStage1ResultsStale(true);
  });
  $("btnResetCustomWeights").addEventListener("click", resetCustomWeights);
  $("btnClearCustomWeights").addEventListener("click", resetCustomWeights);
  $("exhaustiveProofCheck").addEventListener("change", () => {
    if (state.results) setStage1ResultsStale(true);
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

  // --- Stage 3 & Stage 4 (Appeals & Final) event wiring ---
  $("btnS2LoadSample").addEventListener("click", handleS2LoadSample);
  $("btnS2LoadSampleEmpty").addEventListener("click", handleS2LoadSample);
  $("btnS2ToggleSetup").addEventListener("click", () => setS2SetupCollapsed(!state.stage2.setupCollapsed));
  $("portalScenarioSelect").addEventListener("change", (e) => {
    if (selectRound1Scenario(e.target.value)) ensureAutoBaselineFromStage2();
  });
  $("btnS3RefreshPortal").addEventListener("click", () => handlePortalRefreshStatus(false));

  wireDropzone($("s2Round1Dropzone"), $("s2Round1FileInput"), handleS2Round1Upload);
  wireDropzone($("s2ChoicesDropzone"), $("s2ChoicesFileInput"), handleS2ChoicesUpload);
  wireDropzone($("s2OrderDropzone"), $("s2OrderFileInput"), handleS2OrderUpload);
  wireDropzone($("s2AppealsDropzone"), $("s2AppealsFileInput"), file =>
    handleS2ImportAppealsSource({ filename: file.name, file }));

  $("s2OrderFormatSelect").addEventListener("change", () => {
    if (state.stage2.orderRawFile) parseS2OrderFromSource(state.stage2.orderRawFile, { resetFormulas: false });
  });
  $("s2OrderValueTypeSelect").addEventListener("change", () => {
    if (state.stage2.orderRawFile) parseS2OrderFromSource(state.stage2.orderRawFile, { resetFormulas: false });
  });
  $("btnS2ClearOrder").addEventListener("click", async () => {
    if (!state.stage2.baseline) return;
    state.stage2.orderRawFile = null;
    state.stage2.orderFormulaDraft = createEmptyFormulaDraft();
    try {
      const data = await apiJson("/api/stage2/attach-order", {
        method: "POST",
        body: JSON.stringify({ baseline: state.stage2.baseline, format_hint: "blank" }),
      });
      applyStage2Baseline(data.baseline, null);
    } catch (err) {
      showAlert("Could not clear allocation order", err.message);
    }
  });

  $("btnS2SwapAllow").addEventListener("click", () => setS2BlockSwapMode("allow_block_swaps"));
  $("btnS2SwapStrict").addEventListener("click", () => setS2BlockSwapMode("strict_lock"));
  $("btnS2PrioMax").addEventListener("click", () => setS2AppealPriorityMode("max_appeals"));
  $("btnS2PrioMerit").addEventListener("click", () => setS2AppealPriorityMode("merit_priority"));

  $("btnS2ResetCaps").addEventListener("click", () => {
    state.stage2.capsOverride = {};
    setFinalMathCap("m1", baselineMathCap("m1"));
    setFinalMathCap("m2", baselineMathCap("m2"));
    renderS2CapsTable();
  });

  $("s2StudentSearch").addEventListener("input", () => renderS2StudentPicker());
  $("s2StudentSelect").addEventListener("change", () => renderS2SelectedStudentDetails());
  $("btnS2SaveAppeal").addEventListener("click", handleS2SaveAppeal);
  $("btnS2CancelEdit").addEventListener("click", () => {
    const original = state.stage2.editingAppeal;
    cancelS2Edit();
    renderS2QueueTable();
    focusAppealRow(original);
  });

  $("btnS2ImportPaste").addEventListener("click", () => {
    const text = $("s2AppealsPasteInput").value.trim();
    if (!text) {
      showAlert("Nothing to import", "Paste at least a header row (ID, Drop, Add) and one appeal row.");
      return;
    }
    handleS2ImportAppealsSource({ filename: "pasted_appeals.csv", text });
  });
  $("btnS2DismissValidation").addEventListener("click", () => {
    $("s2AppealValidationBox").hidden = true;
  });
  $("btnS2UndoImport").addEventListener("click", undoAppealImport);
  $("btnS2ClearQueue").addEventListener("click", () => {
    if (state.stage2.appeals.length && !window.confirm("Clear all appeals and their overrides from this workbench?")) return;
    state.stage2.appeals = [];
    cancelS2Edit();
    renderS2QueueTable();
    updateHeaderStatus();
  });
  $("btnS2RunOptimize").addEventListener("click", handleS2RunOptimize);

  document.querySelectorAll(".tab-btn[data-s2tab]").forEach((btn) => {
    btn.addEventListener("click", () => setActiveS2Tab(btn.dataset.s2tab, true));
  });

  document.querySelectorAll("button[data-audit-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.stage2.auditFilter = btn.dataset.auditFilter;
      document.querySelectorAll("button[data-audit-filter]").forEach((b) => {
        b.setAttribute("aria-pressed", String(b === btn));
      });
      renderS2AuditTable();
    });
  });
  $("s2AuditSearch").addEventListener("input", renderS2AuditTable);

  document.querySelectorAll("button[data-chg-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.stage2.changesFilter = btn.dataset.chgFilter;
      document.querySelectorAll("button[data-chg-filter]").forEach((b) => {
        b.setAttribute("aria-pressed", String(b === btn));
      });
      renderS2ChangesTable();
    });
  });

  $("s2FilterClassSelect").addEventListener("change", renderS2StudentsTable);
  $("s2FilterChangeSelect").addEventListener("change", renderS2StudentsTable);
  $("s2SearchStudentInput").addEventListener("input", renderS2StudentsTable);

  $("btnS2DownloadXlsx").addEventListener("click", () => triggerStage2ExportDownload("/api/stage2/export/xlsx"));
  $("btnS2DownloadZip").addEventListener("click", () => triggerStage2ExportDownload("/api/stage2/export/zip"));
  $("btnS2DownloadAuditCsv").addEventListener("click", () => triggerStage2ExportDownload("/api/stage2/export/csv", { kind: "audit" }));
  $("btnS2DownloadChangesCsv").addEventListener("click", () => triggerStage2ExportDownload("/api/stage2/export/csv", { kind: "changes" }));
  $("btnS2DownloadStudentsCsv").addEventListener("click", () => triggerStage2ExportDownload("/api/stage2/export/csv", { kind: "students" }));

  // --- Stage 5 (Publish & Next-Year Rosters) event wiring ---
  $("btnRegenerate").addEventListener("click", () => setActiveStage(isRound1Outdated() ? "stage-2" : "stage-4"));
  $("btnS5SourceFinal").addEventListener("click", () => {
    state.stage5.sourcePref = "final";
    renderStage5();
    updateHeaderStatus();
  });
  $("btnS5SourceRound1").addEventListener("click", () => {
    state.stage5.sourcePref = "round1";
    renderStage5();
    updateHeaderStatus();
  });
  $("btnS5SourceFile").addEventListener("click", () => {
    state.stage5.sourcePref = "upload";
    renderStage5();
    updateHeaderStatus();
  });
  document.querySelectorAll(".tab-btn[data-s5tab]").forEach((btn) => {
    btn.addEventListener("click", () => setActiveS5Tab(btn.dataset.s5tab));
  });
  $("s5BlockFilterSelect").addEventListener("change", (e) => {
    state.stage5.selectedBlock = e.target.value;
    state.stage5.selectedGroup = "all";
    renderStage5GroupView();
  });
  $("s5GroupSelect").addEventListener("change", (e) => {
    state.stage5.selectedGroup = e.target.value;
    renderStage5GroupView();
  });
  $("s5GroupSearchInput").addEventListener("input", filterStage5Groups);
  $("s5MasterClassSelect").addEventListener("change", () => renderStage5MasterView());
  $("s5MasterSearchInput").addEventListener("input", () => renderStage5MasterView());
  $("btnS5DownloadRosterXlsx").addEventListener("click", () => handleS5RosterExport("xlsx"));
  $("btnS5DownloadRosterZip").addEventListener("click", () => handleS5RosterExport("zip"));
  $("btnS5DownloadFullAudit").addEventListener("click", () => {
    const src = getStage5ActiveSource();
    if (!src) return;
    if (src.kind === "final") triggerStage2ExportDownload("/api/stage2/export/xlsx");
    else if (src.kind === "round1" && state.results) triggerExportDownload("/api/export/xlsx");
  });

  // --- Student Portal / Firebase Sync event wiring ---
  $("btnDismissPortalFeedback").addEventListener("click", clearPortalFeedback);
  $("btnPortalTargetSim").addEventListener("click", () => {
    setPortalTarget("simulator");
    handlePortalRefreshStatus(true);
  });
  $("btnPortalTargetFirebase").addEventListener("click", () => {
    setPortalTarget("firebase");
    if (state.portal.teacherUser || $("portalManualTokenInput").value.trim()) handlePortalRefreshStatus(false);
  });
  $("btnPortalSaveConfig").addEventListener("click", handlePortalSaveConfig);
  $("btnPortalTeacherSignIn").addEventListener("click", handlePortalTeacherSignIn);
  $("btnPortalTeacherSignOut").addEventListener("click", handlePortalTeacherSignOut);
  $("portalPreviewStageSelect").addEventListener("change", (e) => {
    $("linkOpenStudentPreview").href = `/student?stage=${encodeURIComponent(e.target.value)}`;
  });
  $("btnPortalRefreshStatus").addEventListener("click", () => handlePortalRefreshStatus(false));
  $("btnPortalRefreshModal").addEventListener("click", () => handlePortalRefreshStatus(false));
  $("btnPortalTestConnection").addEventListener("click", handlePortalTestConnection);
  $("btnPortalPushConfigOnly").addEventListener("click", () => {
    // The selected school phase controls which submissions are opened.
    handlePortalPushConfigOnly();
  });
  $("btnPortalPushRoster").addEventListener("click", () => {
    handlePortalPushRosterAndConfig();
  });
  $("btnPortalClear").addEventListener("click", async () => {
    await handlePortalClear();
    if (state.activeStage === "stage-5") renderStage5();
    updateHeaderStatus();
  });
  $("btnPortalCopyMissingEmails").addEventListener("click", async () => {
    const missing = (state.portal.status && state.portal.status.missing_students) || [];
    const emails = missing.map((m) => m.email).filter(Boolean).join(", ");
    if (!emails) return;
    try {
      await navigator.clipboard.writeText(emails);
      showPortalFeedback("Copied missing emails", `Copied ${missing.length} email address(es) to clipboard.`);
    } catch (_) {
      showPortalFeedback("Missing student emails", emails);
    }
  });
  $("btnPortalLoadAuditLogs").addEventListener("click", handlePortalLoadAuditLogs);
  $("btnPortalPullStage1").addEventListener("click", handlePortalPullStage1);
  $("btnPortalPublishRound1").addEventListener("click", handlePortalPublishRound1);
  $("btnPortalPullStage2").addEventListener("click", handlePortalPullStage2);
  $("btnRefreshFinalStatus").addEventListener("click", () => handlePortalRefreshStatus(false));
  $("btnPortalPublishFinal").addEventListener("click", handlePortalPublishFinal);
  $("btnSimSeedStage1").addEventListener("click", () => handleSimSeedDemo("stage1"));
  $("btnSimSeedStage2").addEventListener("click", () => handleSimSeedDemo("stage2"));

  // One Tab stop per tablist. Arrows, Home and End activate the destination.
  document.querySelectorAll('[role="tablist"]').forEach((list) => {
    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    list.addEventListener("keydown", (event) => {
      const i = tabs.indexOf(event.target);
      if (i < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
      const index = { ArrowLeft: i - 1, ArrowRight: i + 1, Home: 0, End: tabs.length - 1 }[event.key];
      if (index === undefined) return;
      event.preventDefault();
      const tab = tabs[(index + tabs.length) % tabs.length];
      tab.focus();
      tab.click();
    });
  });

  // Prepare all five views without loading a sample cohort.
  renderBlockNameInputs();
  renderSubjectsConfigTable();
  renderS1DemandSummary();
  renderR1OfferingsBar();
  updateR1CohortBanner();
  renderRepeatersUI();
  updateModeDescription();
  syncPortalSubjectsField();

  // Apply initial stage visibility
  setActiveStage(state.activeStage, false);
  initDeadlines();
  initWorkfiles();
  if (new URLSearchParams(window.location.search).get("tab") === "guidelines") {
    selectCollectionTab("btnGuidelines");
  }
  if (state.portal.openOnInit) {
    state.portal.openOnInit = false;
    openPortalSettingsModal();
  }
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  init();
}
