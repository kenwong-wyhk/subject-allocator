/**
 * Student Elective Portal — Dual Mode (Firebase Hosting + Local Simulator at /student).
 * Option A ("Zero Exam Marks Online"): reads only the signed-in student's own documents
 * and public portal configuration; never touches marks, averages, merit ranks, or rosters.
 */

const DROP_NONE = "__NONE__";
const ADD_EXTERNAL_3RD = "__EXTERNAL_3RD__";
const FIREBASE_SDK_VERSION = "10.14.1";

const STAGE_TITLES = {
  closed: "Portal Closed",
  stage1_open: "Stage 1 · Subject Preference Collection",
  round1_published: "Round 1 Results Published",
  stage2_open: "Stage 2 · Drop / Add Appeals Open",
  final_published: "Final Elective Results Published",
};

const STAGE_PILLS = {
  closed: { label: "Closed", cls: "pill" },
  stage1_open: { label: "Stage 1 Open", cls: "pill pill--accent" },
  round1_published: { label: "Round 1 Published", cls: "pill pill--success" },
  stage2_open: { label: "Stage 2 Appeals Open", cls: "pill pill--warn" },
  final_published: { label: "Final Results Published", cls: "pill pill--success" },
};

const state = {
  mode: "firebase", // "local" | "firebase"
  schoolDomain: "wahyan.edu.hk",
  firebaseConfig: null,
  fb: null, // { app, auth, db, fns }
  authUser: null,
  simRoster: [],
  simStudentId: null,
  config: null,
  student: null,
  submission: null,
  submissionRawSubmittedAt: null, // Preserves Firestore Timestamp on update
  result: null,
  appeal: null,
  appealRawSubmittedAt: null,
  orderedSubjects: [], // Array of offered subject names ordered from 1st..M
  countdownTimer: null,
  busy: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function rankOrdinal(n) {
  const mod100 = n % 100;
  if (mod100 >= 11 && mod100 <= 13) return `${n}th`;
  const last = n % 10;
  if (last === 1) return `${n}st`;
  if (last === 2) return `${n}nd`;
  if (last === 3) return `${n}rd`;
  return `${n}th`;
}

function toDateObj(val) {
  if (!val) return null;
  if (val instanceof Date) return Number.isNaN(val.getTime()) ? null : val;
  if (typeof val === "object" && typeof val.toDate === "function") {
    return val.toDate();
  }
  const d = new Date(val);
  return Number.isNaN(d.getTime()) ? null : d;
}

function formatDateTime(val) {
  const d = toDateObj(val);
  if (!d) return "—";
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function showAlert(title, message, isInfo = false) {
  const box = $("portalAlert");
  box.classList.toggle("alert--info", Boolean(isInfo));
  $("portalAlertTitle").textContent = title;
  $("portalAlertMessage").textContent = message;
  box.hidden = false;
  box.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function clearAlert() {
  $("portalAlert").hidden = true;
}

function setOnlyView(viewId) {
  ["configMissingView", "loadingView", "signInView", "idLookupView", "studentWorkspace"].forEach((id) => {
    $(id).hidden = id !== viewId;
  });
}

function detectLocalSimulatorMode() {
  const params = new URLSearchParams(window.location.search);
  const forced = params.get("mode");
  if (forced === "local") return true;
  if (forced === "firebase") return false;
  const host = window.location.hostname;
  const isLocalHost = host === "127.0.0.1" || host === "localhost";
  return isLocalHost && window.location.pathname.startsWith("/student");
}

async function apiJson(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    const err = new Error(data.error || `Request failed (${resp.status})`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

// ---------------------------------------------------------------------------
// Firebase Config Discovery & SDK Loader
// ---------------------------------------------------------------------------

async function discoverFirebaseConfig() {
  if (window.__PORTAL_SCHOOL_DOMAIN__) {
    state.schoolDomain = String(window.__PORTAL_SCHOOL_DOMAIN__).trim().toLowerCase();
  }
  if (window.__FIREBASE_CONFIG__ && window.__FIREBASE_CONFIG__.projectId) {
    return window.__FIREBASE_CONFIG__;
  }

  // Try loading firebase-config.js if deployed alongside index.html
  try {
    const resp = await fetch("./firebase-config.js", { cache: "no-store" });
    if (resp.ok) {
      const ctype = (resp.headers.get("Content-Type") || "").toLowerCase();
      const text = await resp.text();
      if (!ctype.includes("text/html") && text.includes("projectId")) {
        await new Promise((resolve, reject) => {
          const s = document.createElement("script");
          s.src = "./firebase-config.js";
          s.onload = resolve;
          s.onerror = reject;
          document.head.appendChild(s);
        });
        if (window.__PORTAL_SCHOOL_DOMAIN__) {
          state.schoolDomain = String(window.__PORTAL_SCHOOL_DOMAIN__).trim().toLowerCase();
        }
        if (window.__FIREBASE_CONFIG__ && window.__FIREBASE_CONFIG__.projectId) {
          return window.__FIREBASE_CONFIG__;
        }
      }
    }
  } catch (_) {
    // Fall through to JSON / meta discovery
  }

  // Try ./firebase-config.json
  try {
    const resp = await fetch("./firebase-config.json", { cache: "no-store" });
    if (resp.ok) {
      const obj = await resp.json();
      if (obj && obj.projectId) return obj;
    }
  } catch (_) {
    // Fall through
  }

  // Try <meta name="firebase-config" content='{...}'>
  const meta = document.querySelector('meta[name="firebase-config"]');
  if (meta && meta.content) {
    try {
      const obj = JSON.parse(meta.content);
      if (obj && obj.projectId) return obj;
    } catch (_) {
      // Ignore invalid meta JSON
    }
  }

  // Try localStorage override (set manually for testing)
  try {
    const raw = window.localStorage.getItem("subject_allocator_firebase_config");
    if (raw) {
      const obj = JSON.parse(raw);
      if (obj && obj.projectId) return obj;
    }
  } catch (_) {
    // Ignore storage errors
  }

  return null;
}

async function initFirebaseSdk(cfg) {
  const base = `https://www.gstatic.com/firebasejs/${FIREBASE_SDK_VERSION}`;
  const [appMod, authMod, fsMod] = await Promise.all([
    import(`${base}/firebase-app.js`),
    import(`${base}/firebase-auth.js`),
    import(`${base}/firebase-firestore.js`),
  ]);
  const app = appMod.getApps().length ? appMod.getApp() : appMod.initializeApp(cfg);
  const auth = authMod.getAuth(app);
  const db = fsMod.getFirestore(app);
  state.fb = {
    app,
    auth,
    db,
    authMod,
    fsMod,
  };
  return state.fb;
}

function inferStudentIdFromEmail(email) {
  const clean = String(email || "").trim().toLowerCase();
  const escapedDomain = state.schoolDomain.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = clean.match(new RegExp(`^s([a-z0-9_-]+)@${escapedDomain}$`, "i"));
  return m ? m[1] : null;
}

// ---------------------------------------------------------------------------
// Data Loading (Local Simulator vs Live Firestore)
// ---------------------------------------------------------------------------

async function initLocalSimulator() {
  state.mode = "local";
  $("simBar").hidden = false;
  $("googleSignInBox").hidden = true;
  $("simSignInBox").hidden = false;

  const params = new URLSearchParams(window.location.search);
  const requestedStage = params.get("stage");
  if (requestedStage && STAGE_TITLES[requestedStage]) {
    await apiJson("/api/student-portal/stage", {
      method: "POST",
      body: JSON.stringify({ stage: requestedStage }),
    }).catch(() => {});
  }

  const picker = await apiJson("/api/student-portal/roster-picker");
  state.simRoster = picker.students || [];
  state.config = picker.config || null;
  populateSimPickers();

  if (state.config && state.config.stage) {
    $("simStageSelect").value = state.config.stage;
  }

  const requestedStudent = params.get("student") || (state.simRoster[0] ? state.simRoster[0].studentId : "");
  if (params.get("signedOut") === "1" || !requestedStudent) {
    $("identityBar").hidden = true;
    setOnlyView("signInView");
    return;
  }

  await loadLocalStudent(requestedStudent);
}

function populateSimPickers() {
  const opts = state.simRoster
    .map(
      (s) =>
        `<option value="${escapeHtml(s.studentId)}">${escapeHtml(s.class)} #${escapeHtml(s.num)} · ${escapeHtml(s.name)} (${escapeHtml(s.studentId)})</option>`
    )
    .join("");
  $("simStudentSelect").innerHTML = opts;
  $("simLoginSelect").innerHTML = opts;
}

async function loadLocalStudent(studentId) {
  clearAlert();
  setOnlyView("loadingView");
  $("loadingViewText").textContent = "Loading simulated student record…";
  try {
    const data = await apiJson(`/api/student-portal/me?student_id=${encodeURIComponent(studentId)}`);
    state.simStudentId = data.student.studentId;
    state.config = data.config;
    state.student = data.student;
    state.submission = data.submission;
    state.submissionRawSubmittedAt = data.submission ? data.submission.submittedAt : null;
    state.result = data.result;
    state.appeal = data.appeal;
    state.appealRawSubmittedAt = data.appeal ? data.appeal.submittedAt : null;

    $("simStudentSelect").value = state.simStudentId;
    $("simLoginSelect").value = state.simStudentId;
    if (state.config && state.config.stage) {
      $("simStageSelect").value = state.config.stage;
    }

    const url = new URL(window.location.href);
    url.searchParams.set("student", state.simStudentId);
    url.searchParams.delete("signedOut");
    window.history.replaceState({}, "", url.toString());

    renderWorkspace();
  } catch (err) {
    showAlert("Unable to load student", err.message);
    setOnlyView("signInView");
  }
}

async function loadFirebaseStudent(user, explicitStudentId = null) {
  clearAlert();
  setOnlyView("loadingView");
  $("loadingViewText").textContent = "Verifying school account and loading your record…";

  const email = String(user.email || "").trim().toLowerCase();
  if (!user.emailVerified) {
    showAlert("Unverified email", "Your Google account email is not verified. Please sign in with your verified school account.");
    setOnlyView("signInView");
    return;
  }
  if (!email.endsWith(`@${state.schoolDomain}`)) {
    showAlert(
      "Wrong account domain",
      `Signed in as ${email}. Please sign out and use your @${state.schoolDomain} school Google account.`
    );
    $("identityBar").hidden = false;
    $("identitySummary").textContent = user.displayName || "Unrecognized account";
    $("identityEmail").textContent = email;
    setOnlyView("signInView");
    return;
  }

  const { db, fsMod } = state.fb;
  const { doc, getDoc } = fsMod;

  try {
    const pubSnap = await getDoc(doc(db, "config", "public"));
    if (!pubSnap.exists()) {
      showAlert("Portal not configured yet", "Your teacher has not pushed the portal configuration yet. Please try again later.");
      setOnlyView("signInView");
      return;
    }
    state.config = pubSnap.data();

    const candidateId = explicitStudentId || inferStudentIdFromEmail(email);
    if (!candidateId) {
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Verified account";
      $("identityEmail").textContent = email;
      $("idLookupEmail").textContent = email;
      setOnlyView("idLookupView");
      return;
    }

    let stuSnap;
    try {
      stuSnap = await getDoc(doc(db, "students", candidateId));
    } catch (permErr) {
      if (explicitStudentId) {
        showAlert(
          "Student ID could not be verified",
          "That Student ID does not match your signed-in school email, or is not on the roster."
        );
      }
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Verified account";
      $("identityEmail").textContent = email;
      $("idLookupEmail").textContent = email;
      setOnlyView("idLookupView");
      return;
    }

    if (!stuSnap.exists()) {
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Verified account";
      $("identityEmail").textContent = email;
      $("idLookupEmail").textContent = email;
      if (explicitStudentId) {
        showAlert("Not found on roster", `Student ID "${candidateId}" was not found on this year's elective roster.`);
      }
      setOnlyView("idLookupView");
      return;
    }

    state.student = stuSnap.data();
    const sid = state.student.studentId || candidateId;

    const [subSnap, resSnap, apSnap] = await Promise.all([
      getDoc(doc(db, "submissions", sid)).catch(() => null),
      getDoc(doc(db, "results", sid)).catch(() => null),
      getDoc(doc(db, "appeals", sid)).catch(() => null),
    ]);

    state.submission = subSnap && subSnap.exists() ? subSnap.data() : null;
    state.submissionRawSubmittedAt = state.submission ? state.submission.submittedAt : null;
    state.result = resSnap && resSnap.exists() ? resSnap.data() : null;
    state.appeal = apSnap && apSnap.exists() ? apSnap.data() : null;
    state.appealRawSubmittedAt = state.appeal ? state.appeal.submittedAt : null;

    renderWorkspace();
  } catch (err) {
    showAlert("Unable to load portal data", err.message || String(err));
    setOnlyView("signInView");
  }
}

// ---------------------------------------------------------------------------
// Workspace Rendering
// ---------------------------------------------------------------------------

function isDeadlinePassed(deadlineVal) {
  const d = toDateObj(deadlineVal);
  if (!d) return false;
  return Date.now() > d.getTime();
}

function updateDeadlineCountdown(deadlineVal) {
  const box = $("deadlineBox");
  const d = toDateObj(deadlineVal);
  if (!d) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  $("deadlineDateText").textContent = d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
  const diffMs = d.getTime() - Date.now();
  if (diffMs <= 0) {
    box.classList.add("deadline-box--expired");
    $("deadlineCountdown").textContent = "Deadline passed — read-only";
    return;
  }
  box.classList.remove("deadline-box--expired");
  const totalSec = Math.floor(diffMs / 1000);
  const days = Math.floor(totalSec / 86400);
  const hrs = Math.floor((totalSec % 86400) / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  const parts = [];
  if (days > 0) parts.push(`${days}d`);
  if (hrs > 0 || days > 0) parts.push(`${hrs}h`);
  parts.push(`${mins}m`);
  if (days === 0) parts.push(`${secs}s`);
  $("deadlineCountdown").textContent = `${parts.join(" ")} remaining`;
}

function startCountdown(deadlineVal) {
  if (state.countdownTimer) {
    window.clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  updateDeadlineCountdown(deadlineVal);
  if (toDateObj(deadlineVal)) {
    state.countdownTimer = window.setInterval(() => {
      updateDeadlineCountdown(deadlineVal);
    }, 1000);
  }
}

function renderWorkspace() {
  const cfg = state.config || {};
  const stu = state.student || {};
  const stage = cfg.stage || "closed";

  // Header identity bar
  $("schoolYearSubtitle").textContent = cfg.schoolYear ? `School Year ${cfg.schoolYear}` : "Elective Portal";
  const chiPart = stu.chiName ? ` (${stu.chiName})` : "";
  $("identitySummary").textContent = `${stu.class || ""} #${stu.num || ""} · ${stu.name || ""}${chiPart}`.trim();
  $("identityEmail").textContent = stu.email || "";
  $("identityBar").hidden = false;

  // Stage banner
  const pillMeta = STAGE_PILLS[stage] || STAGE_PILLS.closed;
  const pillEl = $("stageStatusPill");
  pillEl.textContent = pillMeta.label;
  pillEl.className = pillMeta.cls;
  $("stageYearTag").textContent = cfg.schoolYear ? `Cohort ${cfg.schoolYear}` : "";
  $("stageBannerTitle").textContent = STAGE_TITLES[stage] || STAGE_TITLES.closed;

  const ann = String(cfg.announcement || "").trim();
  $("stageAnnouncement").textContent = ann;
  $("stageAnnouncement").hidden = !ann;

  if (stage === "stage1_open") {
    startCountdown(cfg.stage1Deadline);
  } else if (stage === "stage2_open") {
    startCountdown(cfg.stage2Deadline);
  } else {
    startCountdown(null);
  }

  // Panel visibility
  $("closedPanel").hidden = stage !== "closed";
  $("stage1Panel").hidden = stage !== "stage1_open";
  $("resultsPanel").hidden = !["round1_published", "stage2_open", "final_published"].includes(stage);
  $("appealPanel").hidden = stage !== "stage2_open";

  if (stage === "stage1_open") {
    renderStage1Ranker();
  }
  if (["round1_published", "stage2_open", "final_published"].includes(stage)) {
    renderResultsPanel(stage);
  }
  if (stage === "stage2_open") {
    renderAppealPanel();
  }

  renderReadonlyStage1Receipt(stage);
  setOnlyView("studentWorkspace");
}

// ---------------------------------------------------------------------------
// Stage 1: Error-Proof Preference Ranker
// ---------------------------------------------------------------------------

function initOrderedSubjectsFromState() {
  const offered = Array.isArray(state.config && state.config.offeredSubjects)
    ? [...state.config.offeredSubjects]
    : [];
  const sub = state.submission;
  if (sub && Array.isArray(sub.ranks) && sub.ranks.length === offered.length) {
    const pairs = offered.map((subj, idx) => ({ subj, rank: Number(sub.ranks[idx]) || idx + 1 }));
    const uniqueRanks = new Set(pairs.map((p) => p.rank));
    const allInBounds = pairs.every((p) => Number.isInteger(p.rank) && p.rank >= 1 && p.rank <= offered.length);
    if (uniqueRanks.size === offered.length && allInBounds) {
      pairs.sort((a, b) => a.rank - b.rank);
      state.orderedSubjects = pairs.map((p) => p.subj);
      return;
    }
  }
  state.orderedSubjects = offered;
}

function buildRanksArrayForOffered() {
  const offered = (state.config && state.config.offeredSubjects) || [];
  const posMap = new Map();
  state.orderedSubjects.forEach((subj, idx) => {
    posMap.set(subj, idx + 1);
  });
  return offered.map((subj) => posMap.get(subj) || 0);
}

function validateRankOrder() {
  const offered = (state.config && state.config.offeredSubjects) || [];
  const m = offered.length;
  if (m === 0) return { valid: false, message: "No offered subjects configured." };
  const ranks = buildRanksArrayForOffered();
  const seen = new Set(ranks);
  const ok = ranks.length === m && seen.size === m && ranks.every((r) => Number.isInteger(r) && r >= 1 && r <= m);
  return {
    valid: ok,
    ranks,
    message: ok
      ? `All ${m} subjects ranked (1st to ${rankOrdinal(m)})`
      : `Each subject must have a unique rank from 1st to ${rankOrdinal(m)}.`,
  };
}

function renderStage1Ranker() {
  const cfg = state.config || {};
  const offered = cfg.offeredSubjects || [];
  const m = offered.length;
  const expired = isDeadlinePassed(cfg.stage1Deadline);

  $("maxRankLabel").textContent = m > 0 ? rankOrdinal(m) : "last";
  initOrderedSubjectsFromState();

  // Populate optional selectors
  const askMath = cfg.askMathModule !== false;
  $("mathModuleField").hidden = !askMath;
  $("mathModuleSelect").value = (state.submission && state.submission.mathModule) || "";
  $("mathModuleSelect").disabled = expired;

  const ext3Opts = Array.isArray(cfg.external3rdOptions) ? cfg.external3rdOptions : ["Music", "ERS", "PE"];
  $("ext3Select").innerHTML =
    `<option value="">None (take 3 in-school electives)</option>` +
    ext3Opts.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)} (as 3rd elective — 1 free block)</option>`).join("");
  $("ext3Select").value = (state.submission && state.submission.external3rd) || "";
  $("ext3Select").disabled = expired;

  const ext4Opts = Array.isArray(cfg.external4thOptions) ? cfg.external4thOptions : ["VA", "Music", "ERS", "PE"];
  $("ext4Select").innerHTML =
    `<option value="">None</option>` +
    ext4Opts.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)} (as extra 4th elective)</option>`).join("");
  $("ext4Select").value = (state.submission && state.submission.external4th) || "";
  $("ext4Select").disabled = expired;

  // Receipt banner
  if (state.submission) {
    const ts = state.submission.updatedAt || state.submission.submittedAt;
    const origTs = state.submission.submittedAt;
    const updatedPart = origTs && ts !== origTs ? ` (first submitted ${formatDateTime(origTs)})` : "";
    $("s1ReceiptMeta").textContent = `Timestamp: ${formatDateTime(ts)}${updatedPart}. Reference ID: ${state.student.studentId}.`;
    $("s1ReceiptBanner").hidden = false;
    $("btnSubmitStage1").textContent = "Update choices";
  } else {
    $("s1ReceiptBanner").hidden = true;
    $("btnSubmitStage1").textContent = "Submit choices";
  }

  $("btnResetDefaultOrder").disabled = expired;
  renderRankRows();
}

function renderRankRows() {
  const listEl = $("rankList");
  const m = state.orderedSubjects.length;
  const expired = isDeadlinePassed(state.config && state.config.stage1Deadline);

  const rankOptions = Array.from({ length: m }, (_, i) => i + 1)
    .map((r) => `<option value="${r}">${rankOrdinal(r)}</option>`)
    .join("");

  listEl.innerHTML = state.orderedSubjects
    .map((subj, idx) => {
      const rankNum = idx + 1;
      const isTop3 = rankNum <= 3;
      const tierBadge = isTop3 ? `<span class="rank-row__tier">Top 3</span>` : "";
      return `
        <li class="rank-row${isTop3 ? " rank-row--top3" : ""}" data-index="${idx}">
          <select class="select rank-row__select" data-rank-idx="${idx}" aria-label="Rank for ${escapeHtml(subj)}" ${expired ? "disabled" : ""}>
            ${rankOptions}
          </select>
          <div class="rank-row__subject">
            <span>${escapeHtml(subj)}</span>
            ${tierBadge}
          </div>
          <div class="rank-row__arrows">
            <button type="button" class="btn btn--icon" data-move-up="${idx}" aria-label="Move ${escapeHtml(subj)} up" ${idx === 0 || expired ? "disabled" : ""}>
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M4 10l4-4 4 4"></path>
              </svg>
            </button>
            <button type="button" class="btn btn--icon" data-move-down="${idx}" aria-label="Move ${escapeHtml(subj)} down" ${idx === m - 1 || expired ? "disabled" : ""}>
              <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M4 6l4 4 4-4"></path>
              </svg>
            </button>
          </div>
        </li>
      `;
    })
    .join("");

  listEl.querySelectorAll("select[data-rank-idx]").forEach((sel) => {
    const idx = Number(sel.dataset.rankIdx);
    sel.value = String(idx + 1);
    sel.addEventListener("change", () => {
      const targetIdx = Math.max(0, Math.min(m - 1, Number(sel.value) - 1));
      if (targetIdx === idx) return;
      // Direct swap automatically resolves duplicates with zero invalid states
      const copy = [...state.orderedSubjects];
      const temp = copy[idx];
      copy[idx] = copy[targetIdx];
      copy[targetIdx] = temp;
      state.orderedSubjects = copy;
      renderRankRows();
    });
  });

  listEl.querySelectorAll("button[data-move-up]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.moveUp);
      if (idx <= 0) return;
      const copy = [...state.orderedSubjects];
      [copy[idx - 1], copy[idx]] = [copy[idx], copy[idx - 1]];
      state.orderedSubjects = copy;
      renderRankRows();
    });
  });

  listEl.querySelectorAll("button[data-move-down]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.moveDown);
      if (idx >= m - 1) return;
      const copy = [...state.orderedSubjects];
      [copy[idx], copy[idx + 1]] = [copy[idx + 1], copy[idx]];
      state.orderedSubjects = copy;
      renderRankRows();
    });
  });

  const check = validateRankOrder();
  const badge = $("rankValidityBadge");
  badge.textContent = check.message;
  badge.className = check.valid ? "pill pill--success" : "pill pill--error";
  $("btnSubmitStage1").disabled = !check.valid || expired || state.busy;
  if (expired) {
    $("s1SubmitHelper").textContent = "The Stage 1 submission deadline has passed. Choices are now read-only.";
  } else {
    $("s1SubmitHelper").textContent = "You may update your ranking any time before the deadline. Every save is timestamped and audited.";
  }
}

async function handleSubmitStage1() {
  clearAlert();
  const check = validateRankOrder();
  if (!check.valid) {
    showAlert("Invalid ranking", check.message);
    return;
  }
  const ext3 = $("ext3Select").value.trim();
  const ext4 = $("ext4Select").value.trim();
  if (ext3 && ext4 && ext3.toLowerCase() === ext4.toLowerCase()) {
    showAlert("Duplicate external elective", `You cannot select ${ext3} as both your External 3rd and External 4th elective.`);
    return;
  }
  const mathModule = state.config.askMathModule === false ? "" : $("mathModuleSelect").value.trim();

  state.busy = true;
  const btn = $("btnSubmitStage1");
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Saving…";

  try {
    const isUpdate = Boolean(state.submission);
    if (state.mode === "local") {
      const resp = await apiJson("/api/student-portal/submit-stage1", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          email: state.student.email,
          ranks: check.ranks,
          mathModule,
          external3rd: ext3,
          external4th: ext4,
        }),
      });
      state.submission = resp.submission;
      state.submissionRawSubmittedAt = resp.submission.submittedAt;
    } else {
      const { db, fsMod } = state.fb;
      const { doc, setDoc, addDoc, collection, getDoc, serverTimestamp } = fsMod;
      const sid = state.student.studentId;
      const email = state.authUser.email;

      const payload = {
        studentId: sid,
        email,
        ranks: check.ranks,
        mathModule,
        external3rd: ext3,
        external4th: ext4,
        submittedAt: isUpdate && state.submissionRawSubmittedAt ? state.submissionRawSubmittedAt : serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      await setDoc(doc(db, "submissions", sid), payload);

      const top3 = state.orderedSubjects.slice(0, 3).join(", ");
      const summary =
        `Top choices: ${top3}` +
        (ext3 ? ` | Ext3: ${ext3}` : "") +
        (ext4 ? ` | Ext4: ${ext4}` : "");
      await addDoc(collection(db, "auditLogs"), {
        studentId: sid,
        email,
        action: isUpdate ? "stage1_update" : "stage1_submit",
        stage: "stage1_open",
        summary: summary.slice(0, 400),
        createdAt: serverTimestamp(),
      });

      const fresh = await getDoc(doc(db, "submissions", sid));
      state.submission = fresh.exists() ? fresh.data() : { ...payload, submittedAt: new Date(), updatedAt: new Date() };
      state.submissionRawSubmittedAt = state.submission.submittedAt;
    }

    renderStage1Ranker();
    showAlert(
      isUpdate ? "Choices updated" : "Choices submitted",
      "Your elective ranking has been saved and logged. Print the choice slip if a parent signature is required.",
      true
    );
  } catch (err) {
    showAlert("Could not save choices", err.message || String(err));
    btn.textContent = prevText;
  } finally {
    state.busy = false;
    renderRankRows();
  }
}

// ---------------------------------------------------------------------------
// Results & Timetable Display (Round 1 & Final)
// ---------------------------------------------------------------------------

function renderSlotTiles(containerEl, assignments, compareMap = null) {
  const list = Array.isArray(assignments) ? assignments : [];
  containerEl.innerHTML = list
    .map((slot) => {
      const blk = slot.block || "";
      const subj = slot.subject || "";
      const isExt = Boolean(slot.isExternal || String(subj).toLowerCase().startsWith("free"));
      let changedNote = "";
      let isChanged = false;
      if (compareMap && compareMap.has(blk)) {
        const prevSubj = compareMap.get(blk);
        if (prevSubj !== subj) {
          isChanged = true;
          changedNote = `Previously: ${prevSubj}`;
        }
      }
      const cls = [
        "slot-tile",
        isExt ? "slot-tile--free" : "",
        isChanged ? "slot-tile--changed" : "",
      ]
        .filter(Boolean)
        .join(" ");
      return `
        <div class="${cls}">
          <div class="slot-tile__block">
            <span>Block ${escapeHtml(blk)}</span>
            ${isExt ? `<span class="pill">Free / External</span>` : ""}
            ${isChanged ? `<span class="pill pill--accent">Updated</span>` : ""}
          </div>
          <div class="slot-tile__subject">${escapeHtml(subj)}</div>
          ${changedNote ? `<div class="slot-tile__note">${escapeHtml(changedNote)}</div>` : ""}
        </div>
      `;
    })
    .join("");
}

function renderResultsPanel(stage) {
  const res = state.result;
  const isFinal = stage === "final_published";

  $("resultsHeading").textContent = isFinal
    ? "Your final elective allocation"
    : "Your Round 1 elective allocation";
  $("resultsSubline").textContent = isFinal
    ? "Confirmed final timetable after Stage 2 appeal resolution. Only your own record is shown."
    : "Individual Round 1 timetable blocks. No classmate information or merit ranks are stored online.";

  if (!res || (!Array.isArray(res.round1Assignments) && !Array.isArray(res.finalAssignments))) {
    $("resultMissingNote").hidden = false;
    $("finalOutcomeBanner").hidden = true;
    $("finalSlotsWrap").hidden = true;
    $("round1SlotsWrap").hidden = true;
    $("resultPublishedAt").textContent = "";
    $("btnPrintResultSlip").hidden = true;
    return;
  }

  $("resultMissingNote").hidden = true;
  $("btnPrintResultSlip").hidden = false;
  $("resultPublishedAt").textContent = res.publishedAt ? `Published ${formatDateTime(res.publishedAt)}` : "";

  const r1List = Array.isArray(res.round1Assignments) ? res.round1Assignments : [];
  const finalList = Array.isArray(res.finalAssignments) ? res.finalAssignments : null;

  if (isFinal && finalList && finalList.length > 0) {
    const r1Map = new Map(r1List.map((a) => [a.block, a.subject]));
    renderSlotTiles($("finalSlotsGrid"), finalList, r1Map);
    $("finalSlotsWrap").hidden = false;

    const status = String(res.appealStatus || "Confirmed").trim();
    const sl = status.toLowerCase();
    let pillCls = "pill pill--accent";
    if (sl.includes("granted")) pillCls = "pill pill--success";
    else if (sl.includes("swapped")) pillCls = "pill pill--swap";
    else if (sl.includes("declined")) pillCls = "pill pill--error";
    else if (sl.includes("no appeal")) pillCls = "pill";

    const pillEl = $("finalAppealStatusPill");
    pillEl.textContent = status;
    pillEl.className = pillCls;
    $("finalOutcomeTitle").textContent =
      sl === "no appeal" ? "No Stage 2 appeal submitted" : `Appeal outcome: ${status}`;
    $("finalAppealExplanation").textContent =
      res.appealExplanation || "Your final elective timetable is listed below.";
    $("finalOutcomeBanner").hidden = false;

    if (r1List.length > 0) {
      $("round1SlotsHeading").textContent = "Previous Round 1 timetable (for reference)";
      renderSlotTiles($("round1SlotsGrid"), r1List);
      $("round1SlotsWrap").hidden = false;
    } else {
      $("round1SlotsWrap").hidden = true;
    }
  } else {
    $("finalOutcomeBanner").hidden = true;
    $("finalSlotsWrap").hidden = true;
    $("round1SlotsHeading").textContent = "Round 1 timetable blocks";
    renderSlotTiles($("round1SlotsGrid"), r1List);
    $("round1SlotsWrap").hidden = r1List.length === 0;
  }

  const extLabel = String(res.round1ExternalLabel || "").trim();
  if (extLabel) {
    $("round1ExternalNote").textContent = `External elective recorded: ${extLabel}.`;
    $("round1ExternalNote").hidden = false;
  } else {
    $("round1ExternalNote").hidden = true;
  }
}

// ---------------------------------------------------------------------------
// Stage 2: Drop / Add Appeal Form
// ---------------------------------------------------------------------------

function getRound1InSchoolSubjects() {
  const r1 = (state.result && state.result.round1Assignments) || [];
  return r1
    .filter((a) => !a.isExternal && !String(a.subject || "").toLowerCase().startsWith("free"))
    .map((a) => a.subject);
}

function studentHasFreeBlock() {
  if (!state.result) return false;
  if (state.result.round1FreeBlock) return true;
  const r1 = state.result.round1Assignments || [];
  return r1.some((a) => a.isExternal || String(a.subject || "").toLowerCase().startsWith("free"));
}

function formatAppealToken(tok) {
  if (tok === DROP_NONE) return "None (add 3rd in-school)";
  if (tok === ADD_EXTERNAL_3RD) return "External 3rd (free block)";
  return tok || "—";
}

function renderAppealPanel() {
  const cfg = state.config || {};
  const expired = isDeadlinePassed(cfg.stage2Deadline);
  const held = getRound1InSchoolSubjects();
  const hasFree = studentHasFreeBlock();
  const offered = Array.isArray(cfg.offeredSubjects) ? cfg.offeredSubjects : [];
  const otherOffered = offered.filter((s) => !held.includes(s));
  const noResult = !state.result || (held.length === 0 && !hasFree);

  $("withdrawConfirmBox").hidden = true;

  // Populate Drop dropdown strictly from actual Round 1 subjects (+ None if free block)
  const dropOpts = [`<option value="">Select subject to drop…</option>`];
  held.forEach((s) => {
    dropOpts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  if (hasFree) {
    dropOpts.push(`<option value="${DROP_NONE}">None (add 3rd in-school subject)</option>`);
  }
  $("appealDropSelect").innerHTML = dropOpts.join("");

  // Populate Add dropdown from other offered subjects (+ External 3rd if full load)
  const addOpts = [`<option value="">Select subject to add…</option>`];
  otherOffered.forEach((s) => {
    addOpts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  if (!hasFree) {
    addOpts.push(`<option value="${ADD_EXTERNAL_3RD}">External 3rd (free study block)</option>`);
  }
  $("appealAddSelect").innerHTML = addOpts.join("");

  // Backup Add
  const backupOpts = [`<option value="">None</option>`];
  otherOffered.forEach((s) => {
    backupOpts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  $("appealBackupSelect").innerHTML = backupOpts.join("");

  // Optional 2nd pair
  const drop2Opts = [`<option value="">None</option>`];
  held.forEach((s) => {
    drop2Opts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  $("appealDrop2Select").innerHTML = drop2Opts.join("");

  const add2Opts = [`<option value="">None</option>`];
  otherOffered.forEach((s) => {
    add2Opts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  $("appealAdd2Select").innerHTML = add2Opts.join("");

  const ap = state.appeal;
  if (ap) {
    $("appealDropSelect").value = ap.dropSubject || "";
    $("appealAddSelect").value = ap.addSubject || "";
    $("appealBackupSelect").value = ap.backupAdd || "";
    $("appealDrop2Select").value = ap.dropSubject2 || "";
    $("appealAdd2Select").value = ap.addSubject2 || "";
    $("appealNoteInput").value = ap.note || "";
    $("appealPair2Disclosure").open = Boolean(ap.dropSubject2 && ap.addSubject2);

    const pair1 = `${formatAppealToken(ap.dropSubject)} → ${formatAppealToken(ap.addSubject)}`;
    const bak = ap.backupAdd ? ` (backup: ${ap.backupAdd})` : "";
    const pair2 = ap.dropSubject2 && ap.addSubject2 ? `; ${ap.dropSubject2} → ${ap.addSubject2}` : "";
    $("appealReceiptSummary").textContent = `${pair1}${bak}${pair2}`;
    const ts = ap.updatedAt || ap.submittedAt;
    $("appealReceiptMeta").textContent = `Timestamp: ${formatDateTime(ts)}. Logged in immutable audit trail.`;
    $("appealReceiptBanner").hidden = false;

    const badge = $("appealStatusBadge");
    badge.textContent = "Appeal submitted";
    badge.className = "pill pill--success";
    $("btnSubmitAppeal").textContent = "Update appeal";
  } else {
    $("appealNoteInput").value = "";
    $("appealPair2Disclosure").open = false;
    $("appealReceiptBanner").hidden = true;
    const badge = $("appealStatusBadge");
    badge.textContent = "No appeal submitted";
    badge.className = "pill";
    $("btnSubmitAppeal").textContent = "Submit appeal";
  }

  updateAppealNoteCounter();

  const locked = expired || noResult;
  [
    "appealDropSelect",
    "appealAddSelect",
    "appealBackupSelect",
    "appealDrop2Select",
    "appealAdd2Select",
    "appealNoteInput",
    "btnSubmitAppeal",
    "btnWithdrawAppeal",
  ].forEach((id) => {
    $(id).disabled = locked;
  });

  if (noResult) {
    $("appealValidationHint").textContent = "Appeals require a published Round 1 timetable.";
  } else if (expired) {
    $("appealValidationHint").textContent = "The Stage 2 appeal deadline has passed. Requests are now locked.";
  } else {
    $("appealValidationHint").textContent = "You may update or withdraw your appeal before the Stage 2 deadline.";
  }
}

function updateAppealNoteCounter() {
  const len = ($("appealNoteInput").value || "").length;
  $("appealNoteCounter").textContent = `${len} / 300`;
}

async function handleSubmitAppeal(event) {
  event.preventDefault();
  clearAlert();

  const dropSubject = $("appealDropSelect").value.trim();
  const addSubject = $("appealAddSelect").value.trim();
  const backupAdd = $("appealBackupSelect").value.trim() || null;
  const dropSubject2 = $("appealDrop2Select").value.trim() || null;
  const addSubject2 = $("appealAdd2Select").value.trim() || null;
  const note = $("appealNoteInput").value.trim();

  if (!dropSubject || !addSubject) {
    showAlert("Incomplete appeal", "Please select both a Drop subject and an Add subject.");
    return;
  }
  if (dropSubject === addSubject) {
    showAlert("Invalid request", "Drop subject and Add subject must be different.");
    return;
  }
  if (dropSubject === DROP_NONE && addSubject === ADD_EXTERNAL_3RD) {
    showAlert("Invalid request", "Select an actual in-school subject to add when dropping a free block.");
    return;
  }
  if (backupAdd && (backupAdd === dropSubject || backupAdd === addSubject)) {
    showAlert("Invalid backup", "Backup Add must be different from your Drop and primary Add subjects.");
    return;
  }
  if ((dropSubject2 && !addSubject2) || (!dropSubject2 && addSubject2)) {
    showAlert("Incomplete 2nd pair", "Select both a 2nd Drop subject and a 2nd Add subject, or leave both blank.");
    return;
  }
  if (dropSubject2 && addSubject2) {
    if (dropSubject2 === addSubject2) {
      showAlert("Invalid 2nd pair", "Your 2nd Drop and 2nd Add subjects must be different.");
      return;
    }
    if (dropSubject2 === dropSubject || addSubject2 === addSubject) {
      showAlert("Duplicate pair", "Your 2nd Drop/Add pair cannot reuse the same Drop or Add subject as your 1st pair.");
      return;
    }
  }
  if (note.length > 300) {
    showAlert("Reason too long", "Reason must be 300 characters or fewer.");
    return;
  }

  state.busy = true;
  const btn = $("btnSubmitAppeal");
  btn.disabled = true;
  btn.textContent = "Saving…";

  try {
    const isUpdate = Boolean(state.appeal);
    if (state.mode === "local") {
      const resp = await apiJson("/api/student-portal/submit-appeal", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          email: state.student.email,
          dropSubject,
          addSubject,
          backupAdd,
          dropSubject2,
          addSubject2,
          note,
        }),
      });
      state.appeal = resp.appeal;
      state.appealRawSubmittedAt = resp.appeal.submittedAt;
    } else {
      const { db, fsMod } = state.fb;
      const { doc, setDoc, addDoc, collection, getDoc, serverTimestamp } = fsMod;
      const sid = state.student.studentId;
      const email = state.authUser.email;

      // Never include `override` — blocked by Firestore security rules
      const payload = {
        studentId: sid,
        email,
        dropSubject,
        addSubject,
        backupAdd,
        dropSubject2,
        addSubject2,
        note,
        submittedAt: isUpdate && state.appealRawSubmittedAt ? state.appealRawSubmittedAt : serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      await setDoc(doc(db, "appeals", sid), payload);

      const summary =
        `${dropSubject} -> ${addSubject}` +
        (backupAdd ? ` (backup: ${backupAdd})` : "") +
        (dropSubject2 && addSubject2 ? `; ${dropSubject2} -> ${addSubject2}` : "");
      await addDoc(collection(db, "auditLogs"), {
        studentId: sid,
        email,
        action: isUpdate ? "stage2_update" : "stage2_submit",
        stage: "stage2_open",
        summary: summary.slice(0, 400),
        createdAt: serverTimestamp(),
      });

      const fresh = await getDoc(doc(db, "appeals", sid));
      state.appeal = fresh.exists() ? fresh.data() : { ...payload, submittedAt: new Date(), updatedAt: new Date() };
      state.appealRawSubmittedAt = state.appeal.submittedAt;
    }

    renderAppealPanel();
    showAlert(
      isUpdate ? "Appeal updated" : "Appeal submitted",
      "Your Stage 2 drop/add request has been recorded and logged.",
      true
    );
  } catch (err) {
    showAlert("Could not submit appeal", err.message || String(err));
  } finally {
    state.busy = false;
    renderAppealPanel();
  }
}

async function handleWithdrawAppeal() {
  clearAlert();
  state.busy = true;
  $("btnConfirmWithdraw").disabled = true;
  try {
    if (state.mode === "local") {
      await apiJson("/api/student-portal/withdraw-appeal", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          email: state.student.email,
        }),
      });
    } else {
      const { db, fsMod } = state.fb;
      const { doc, deleteDoc, addDoc, collection, serverTimestamp } = fsMod;
      const sid = state.student.studentId;
      await deleteDoc(doc(db, "appeals", sid));
      await addDoc(collection(db, "auditLogs"), {
        studentId: sid,
        email: state.authUser.email,
        action: "stage2_withdraw",
        stage: "stage2_open",
        summary: "Withdrew Stage 2 drop/add appeal.",
        createdAt: serverTimestamp(),
      });
    }
    state.appeal = null;
    state.appealRawSubmittedAt = null;
    renderAppealPanel();
    showAlert("Appeal withdrawn", "Your drop/add appeal has been removed and logged. Your Round 1 subjects remain unchanged.", true);
  } catch (err) {
    showAlert("Could not withdraw appeal", err.message || String(err));
  } finally {
    state.busy = false;
    $("btnConfirmWithdraw").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Read-Only Stage 1 Receipt & Print Parent Slip
// ---------------------------------------------------------------------------

function renderReadonlyStage1Receipt(stage) {
  const disc = $("readonlyS1Disclosure");
  const sub = state.submission;
  const offered = (state.config && state.config.offeredSubjects) || [];
  if (stage === "stage1_open" || !sub || !Array.isArray(sub.ranks) || sub.ranks.length !== offered.length) {
    disc.hidden = true;
    return;
  }
  const ts = sub.updatedAt || sub.submittedAt;
  $("readonlyS1Timestamp").textContent = `Submitted: ${formatDateTime(ts)}`;

  const tags = [];
  if (sub.mathModule) tags.push(`<span class="pill">Math: ${escapeHtml(sub.mathModule)}</span>`);
  if (sub.external3rd) tags.push(`<span class="pill pill--accent">External 3rd: ${escapeHtml(sub.external3rd)}</span>`);
  if (sub.external4th) tags.push(`<span class="pill">External 4th: ${escapeHtml(sub.external4th)}</span>`);
  $("readonlyS1Meta").innerHTML = tags.join("");

  const ordered = offered
    .map((subj, idx) => ({ subj, rank: Number(sub.ranks[idx]) }))
    .sort((a, b) => a.rank - b.rank);
  $("readonlyS1List").innerHTML = ordered
    .map((x) => `<li><strong>${escapeHtml(rankOrdinal(x.rank))}</strong> — ${escapeHtml(x.subj)}</li>`)
    .join("");
  disc.hidden = false;
}

function buildChoicePrintSlipHtml() {
  const stu = state.student || {};
  const cfg = state.config || {};
  const sub = state.submission;
  const offered = cfg.offeredSubjects || [];
  const ordered =
    sub && Array.isArray(sub.ranks) && sub.ranks.length === offered.length
      ? offered
          .map((subj, idx) => ({ subj, rank: Number(sub.ranks[idx]) }))
          .sort((a, b) => a.rank - b.rank)
      : state.orderedSubjects.map((subj, idx) => ({ subj, rank: idx + 1 }));

  const ts = sub ? formatDateTime(sub.updatedAt || sub.submittedAt) : "Not submitted yet";
  const mathVal = sub ? sub.mathModule || "Not specified" : "Not specified";
  const ext3Val = sub && sub.external3rd ? `${sub.external3rd} (2 in-school electives + 1 free block)` : "None (3 in-school electives)";
  const ext4Val = sub && sub.external4th ? sub.external4th : "None";

  const rowsHtml = ordered
    .map(
      (item) => `
      <tr>
        <td>${escapeHtml(rankOrdinal(item.rank))}</td>
        <td>${escapeHtml(item.subj)}</td>
        <td>${item.rank <= 3 ? "Top-3 choice" : ""}</td>
      </tr>`
    )
    .join("");

  return `
    <div class="slip-header">
      <div>
        <div class="slip-title">Elective Subject Choice Slip</div>
        <div>School Year ${escapeHtml(cfg.schoolYear || "")} · Parent / Guardian Confirmation</div>
      </div>
      <div style="text-align:right;font-size:9pt;">
        <div>Reference ID: <strong>${escapeHtml(stu.studentId || "")}</strong></div>
        <div>Submitted: ${escapeHtml(ts)}</div>
      </div>
    </div>

    <div class="slip-meta-grid">
      <div><strong>Student Name:</strong> ${escapeHtml(stu.name || "")} ${stu.chiName ? `(${escapeHtml(stu.chiName)})` : ""}</div>
      <div><strong>Class &amp; No.:</strong> ${escapeHtml(stu.class || "")} #${escapeHtml(stu.num || "")}</div>
      <div><strong>School Email:</strong> ${escapeHtml(stu.email || "")}</div>
      <div><strong>Math Extended Part:</strong> ${escapeHtml(mathVal)}</div>
      <div><strong>External 3rd Elective:</strong> ${escapeHtml(ext3Val)}</div>
      <div><strong>External 4th Elective:</strong> ${escapeHtml(ext4Val)}</div>
    </div>

    <table class="slip-table">
      <thead>
        <tr>
          <th style="width:90px;">Preference</th>
          <th>Elective Subject</th>
          <th style="width:140px;">Notes</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>

    <p style="font-size:9.5pt;">
      I confirm that I have reviewed the above preference ranking submitted online by my child/ward.
      Please note that actual placement depends on timetable block feasibility, class capacity, and school allocation rules.
    </p>

    <div class="slip-signatures">
      <div>
        <div class="slip-sig-line">Student Signature &amp; Date</div>
      </div>
      <div>
        <div class="slip-sig-line">Parent / Guardian Signature &amp; Date</div>
      </div>
    </div>
  `;
}

function buildResultPrintSlipHtml() {
  const stu = state.student || {};
  const cfg = state.config || {};
  const res = state.result || {};
  const isFinal = cfg.stage === "final_published" && Array.isArray(res.finalAssignments);
  const rows = (isFinal ? res.finalAssignments : res.round1Assignments) || [];

  const rowsHtml = rows
    .map(
      (a) => `
      <tr>
        <td>${escapeHtml(a.block || "")}</td>
        <td>${escapeHtml(a.subject || "")}</td>
        <td>${a.isExternal ? "External / Free Study Block" : "In-School Elective"}</td>
      </tr>`
    )
    .join("");

  const appealRow = isFinal && res.appealStatus
    ? `<p style="font-size:10pt;margin-bottom:12px;"><strong>Appeal Outcome:</strong> ${escapeHtml(res.appealStatus)} — ${escapeHtml(res.appealExplanation || "")}</p>`
    : "";

  return `
    <div class="slip-header">
      <div>
        <div class="slip-title">${isFinal ? "Final" : "Round 1"} Elective Subject Allocation Slip</div>
        <div>School Year ${escapeHtml(cfg.schoolYear || "")}</div>
      </div>
      <div style="text-align:right;font-size:9pt;">
        <div>Student ID: <strong>${escapeHtml(stu.studentId || "")}</strong></div>
        <div>Published: ${escapeHtml(formatDateTime(res.publishedAt))}</div>
      </div>
    </div>

    <div class="slip-meta-grid">
      <div><strong>Student Name:</strong> ${escapeHtml(stu.name || "")} ${stu.chiName ? `(${escapeHtml(stu.chiName)})` : ""}</div>
      <div><strong>Class &amp; No.:</strong> ${escapeHtml(stu.class || "")} #${escapeHtml(stu.num || "")}</div>
      <div><strong>School Email:</strong> ${escapeHtml(stu.email || "")}</div>
      <div><strong>External Elective:</strong> ${escapeHtml(res.round1ExternalLabel || "None")}</div>
    </div>

    ${appealRow}

    <table class="slip-table">
      <thead>
        <tr>
          <th style="width:100px;">Block</th>
          <th>Assigned Subject</th>
          <th style="width:200px;">Type</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>

    <div class="slip-signatures">
      <div>
        <div class="slip-sig-line">Student Signature &amp; Date</div>
      </div>
      <div>
        <div class="slip-sig-line">Parent / Guardian Signature &amp; Date</div>
      </div>
    </div>
  `;
}

function triggerPrintSlip(kind) {
  const slip = $("printSlip");
  slip.innerHTML = kind === "result" ? buildResultPrintSlipHtml() : buildChoicePrintSlipHtml();
  slip.setAttribute("aria-hidden", "false");
  window.print();
  slip.setAttribute("aria-hidden", "true");
}

// ---------------------------------------------------------------------------
// Auth & Event Wiring
// ---------------------------------------------------------------------------

async function handleGoogleSignIn() {
  clearAlert();
  if (!state.fb) return;
  const { auth, authMod } = state.fb;
  const provider = new authMod.GoogleAuthProvider();
  provider.setCustomParameters({
    hd: state.schoolDomain,
    prompt: "select_account",
  });
  try {
    await authMod.signInWithPopup(auth, provider);
  } catch (err) {
    if (err && (err.code === "auth/popup-blocked" || err.code === "auth/operation-not-supported-in-this-environment")) {
      await authMod.signInWithRedirect(auth, provider);
      return;
    }
    if (err && err.code === "auth/popup-closed-by-user") {
      return;
    }
    showAlert("Sign-in failed", err.message || String(err));
  }
}

async function handleSignOut() {
  clearAlert();
  if (state.countdownTimer) {
    window.clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  state.student = null;
  state.submission = null;
  state.result = null;
  state.appeal = null;
  $("identityBar").hidden = true;

  if (state.mode === "local") {
    const url = new URL(window.location.href);
    url.searchParams.set("signedOut", "1");
    window.history.replaceState({}, "", url.toString());
    setOnlyView("signInView");
    return;
  }
  if (state.fb) {
    await state.fb.authMod.signOut(state.fb.auth);
  }
  state.authUser = null;
  setOnlyView("signInView");
}

function wireEvents() {
  $("btnDismissPortalAlert").addEventListener("click", clearAlert);
  $("btnGoogleSignIn").addEventListener("click", handleGoogleSignIn);
  $("btnSignOut").addEventListener("click", handleSignOut);

  $("btnSimSignIn").addEventListener("click", () => {
    const sid = $("simLoginSelect").value;
    if (sid) loadLocalStudent(sid);
  });

  $("simStudentSelect").addEventListener("change", (e) => {
    const sid = e.target.value;
    if (sid) loadLocalStudent(sid);
  });

  $("simStageSelect").addEventListener("change", async (e) => {
    const stage = e.target.value;
    try {
      await apiJson("/api/student-portal/stage", {
        method: "POST",
        body: JSON.stringify({ stage }),
      });
      if (state.simStudentId) {
        await loadLocalStudent(state.simStudentId);
      }
    } catch (err) {
      showAlert("Could not switch preview stage", err.message);
    }
  });

  $("idLookupForm").addEventListener("submit", (e) => {
    e.preventDefault();
    const sid = $("idLookupInput").value.trim();
    if (!sid || !state.authUser) return;
    loadFirebaseStudent(state.authUser, sid);
  });

  $("ext3Select").addEventListener("change", () => {
    const v = $("ext3Select").value;
    if (v && $("ext4Select").value.toLowerCase() === v.toLowerCase()) {
      $("ext4Select").value = "";
    }
  });
  $("ext4Select").addEventListener("change", () => {
    const v = $("ext4Select").value;
    if (v && $("ext3Select").value.toLowerCase() === v.toLowerCase()) {
      $("ext3Select").value = "";
    }
  });

  $("btnResetDefaultOrder").addEventListener("click", () => {
    state.orderedSubjects = [...((state.config && state.config.offeredSubjects) || [])];
    renderRankRows();
  });
  $("btnSubmitStage1").addEventListener("click", handleSubmitStage1);

  $("btnPrintChoiceSlip").addEventListener("click", () => triggerPrintSlip("choice"));
  $("btnPrintReadonlySlip").addEventListener("click", () => triggerPrintSlip("choice"));
  $("btnPrintResultSlip").addEventListener("click", () => triggerPrintSlip("result"));

  $("appealNoteInput").addEventListener("input", updateAppealNoteCounter);
  $("appealForm").addEventListener("submit", handleSubmitAppeal);
  $("btnWithdrawAppeal").addEventListener("click", () => {
    $("withdrawConfirmBox").hidden = false;
  });
  $("btnCancelWithdraw").addEventListener("click", () => {
    $("withdrawConfirmBox").hidden = true;
  });
  $("btnConfirmWithdraw").addEventListener("click", handleWithdrawAppeal);
}

async function boot() {
  wireEvents();

  if (detectLocalSimulatorMode()) {
    try {
      await initLocalSimulator();
    } catch (err) {
      showAlert("Simulator startup error", err.message || String(err));
      setOnlyView("signInView");
    }
    return;
  }

  state.mode = "firebase";
  const cfg = await discoverFirebaseConfig();
  if (!cfg || !cfg.projectId) {
    setOnlyView("configMissingView");
    return;
  }
  state.firebaseConfig = cfg;

  const domainText = `@${state.schoolDomain}`;
  $("signInLead").innerHTML = `Use your verified school Google account (<code>${escapeHtml(domainText)}</code>). Your identity is verified automatically against the school roster.`;
  $("btnGoogleSignIn").querySelector("span").textContent = `Sign in with Google (${domainText})`;

  try {
    const { auth, authMod } = await initFirebaseSdk(cfg);
    await authMod.getRedirectResult(auth).catch(() => {});
    authMod.onAuthStateChanged(auth, async (user) => {
      state.authUser = user;
      if (!user) {
        $("identityBar").hidden = true;
        setOnlyView("signInView");
        return;
      }
      await loadFirebaseStudent(user);
    });
  } catch (err) {
    showAlert("Firebase initialization failed", err.message || String(err));
    setOnlyView("configMissingView");
  }
}

boot();
