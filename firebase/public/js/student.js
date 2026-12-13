/**
 * Student Elective Portal — Dual Mode (Firebase Hosting + Local Simulator at /student).
 * Option A ("Zero Exam Marks Online"): reads only the signed-in student's own documents
 * and public portal configuration; never touches marks, averages, merit ranks, or rosters.
 */

const DROP_NONE = "__NONE__";
const ADD_EXTERNAL_3RD = "__EXTERNAL_3RD__";
const FIREBASE_SDK_VERSION = "10.14.1";
const PORTAL_BROADCAST_CHANNEL = "subject-allocator-portal";
const DRAFT_STORAGE_PREFIX = "subject_allocator_s1_draft_v1";
const FIREBASE_REFRESH_MIN_INTERVAL_MS = 5000;

const SCHOOL_PHASES = {
  form_a: ["stage1_open", "Mock choices"],
  mock_results: ["round1_published", "Mock results", "This timetable uses mid-year results. It does not reserve places."],
  form_b: ["stage1_open", "Official choices"],
  amendment: ["stage1_open", "Amend choices", "Your existing ranking remains valid unless you submit a change."],
  allocated: ["round1_published", "July allocation", "Discuss your timetable with your parents and form teacher."],
  form_c: ["stage2_open", "July allocation and appeals", "Discuss the result with your parents and form teacher. If you need a change, submit an appeal below. Your current allocation stands until a change is confirmed."],
  completed: ["final_published", "Confirmed allocation", "The school has completed its review of subject changes."],
};

function portalConfig(raw) {
  if (!raw || !Object.hasOwn(SCHOOL_PHASES, raw.stage)) return raw;
  let phase = raw.stage;
  const scheduled = Boolean(raw.mockOpens);
  const now = Date.now();
  if (scheduled && ["form_a", "mock_results"].includes(phase) && now >= toDateObj(raw.officialOpens).getTime()) {
    phase = "form_b";
  } else if (scheduled && phase === "allocated" && !isDeadlinePassed(raw.stage2Deadline)
      && (!raw.appealOpens || now >= toDateObj(raw.appealOpens).getTime())) {
    phase = "form_c";
  }
  const upcoming = scheduled && phase === "form_a" && now < toDateObj(raw.mockOpens).getTime();
  return {
    ...raw, phase, upcoming, mockPublished: raw.stage === "mock_results",
    stage: upcoming ? "closed" : SCHOOL_PHASES[phase][0],
    stage1Deadline: scheduled && phase === "form_b" ? raw.officialDeadline : raw.stage1Deadline,
  };
}

function recordPath(cfg, name) {
  if (!cfg.phase) return name;
  const mock = ["form_a", "mock_results"].includes(cfg.phase);
  if (name === "submissions") name = mock ? "formA" : "formB";
  if (name === "results") {
    if (mock || ["form_b", "amendment"].includes(cfg.phase)) name = "mockResults";
    else if (cfg.phase === "completed") name = "finalResults";
  }
  return `selection/${cfg.schoolYear}/${name}`;
}

async function readStudentRecords(cfg, sid) {
  const { db, fsMod } = state.fb;
  const read = async name => {
    const snap = await fsMod.getDoc(fsMod.doc(db, recordPath(cfg, name), sid));
    return snap.exists() ? snap.data() : null;
  };
  const [original, amendment, result, appeal] = await Promise.all([
    read("submissions"),
    !cfg.mockOpens && ["amendment", "allocated", "form_c", "completed"].includes(cfg.phase) ? read("amendments") : null,
    cfg.phase === "form_a" || (cfg.mockOpens && cfg.phase === "form_b" && !cfg.mockPublished) ? null : read("results"), read("appeals"),
  ]);
  return { submission: amendment || original, amended: Boolean(amendment), result, appeal };
}

function applyStudentRecords(records) {
  state.submission = records.submission;
  state.amended = Boolean(records.amended);
  state.submissionRawSubmittedAt = records.submission?.submittedAt || null;
  state.result = records.result;
  state.appeal = records.appeal;
  state.appealRawSubmittedAt = records.appeal?.submittedAt || null;
}

function showCombination(expired, pending) {
  const el = $("electiveCombination");
  if (!el) return;
  const annual = Boolean(state.config?.phase);
  el.parentElement.hidden = !annual;
  el.disabled = expired;
  const third = $("ext3Select"), fourth = $("ext4Select");
  el.value = third.value ? "third" : fourth.value ? "fourth" : pending || "main";
  third.parentElement.hidden = annual && el.value !== "third";
  fourth.parentElement.hidden = annual && el.value !== "fourth";
}

const STAGE_TITLES = {
  closed: "Portal closed",
  stage1_open: "Subject choices",
  round1_published: "Round 1 timetable",
  stage2_open: "Stage 2 appeal",
  final_published: "Final timetable",
};

const STAGE_PILLS = {
  closed: { label: "Closed", cls: "pill" },
  stage1_open: { label: "Open", cls: "pill pill--accent" },
  round1_published: { label: "Round 1", cls: "pill pill--success" },
  stage2_open: { label: "Appeals open", cls: "pill pill--warn" },
  final_published: { label: "Final", cls: "pill pill--success" },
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
  lastOfferedSubjects: [], // Snapshot of previous offeredSubjects for cross-tab normalization
  stage1Dirty: false,
  stage1OptionsDirty: false,
  refreshInFlight: false,
  lastRemoteRefreshAt: 0,
  broadcastChannel: null,
  countdownTimer: null,
  busy: false,
  saveVersion: 0,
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

const hktClock = {
  timeZone: "Asia/Hong_Kong", hourCycle: "h23", hour: "2-digit", minute: "2-digit",
};
const hktDay = new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Hong_Kong" });

function formatDateTime(val) {
  const d = toDateObj(val);
  if (!d) return "—";
  return d.toLocaleString("en-GB", {
    ...hktClock, year: "numeric", month: "short", day: "numeric",
  }) + " HKT";
}

function formatTimeShort(val) {
  const d = toDateObj(val);
  if (!d) return "";
  const today = hktDay.format(d) === hktDay.format(new Date());
  return d.toLocaleString("en-GB", today ? hktClock : {
    ...hktClock, month: "short", day: "numeric",
  });
}

function showInView(element) {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  element.scrollIntoView({ behavior: reduced ? "instant" : "smooth", block: "nearest" });
}

function showAlert(title, message, isInfo = false) {
  const box = $("portalAlert");
  box.classList.toggle("alert--info", Boolean(isInfo));
  $("portalAlertTitle").textContent = title;
  $("portalAlertMessage").textContent = message;
  box.hidden = false;
  showInView(box);
}

function clearAlert() {
  $("portalAlert").hidden = true;
}

function setOnlyView(viewId) {
  ["configMissingView", "loadingView", "signInView", "simEmptyView", "idLookupView", "studentWorkspace"].forEach((id) => {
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
    cache: "no-store",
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

function showLocalEmptyState() {
  if (state.countdownTimer) {
    window.clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  state.simStudentId = null;
  state.student = null;
  state.submission = null;
  state.submissionRawSubmittedAt = null;
  state.result = null;
  state.appeal = null;
  state.appealRawSubmittedAt = null;
  state.orderedSubjects = [];
  state.stage1Dirty = false;
  state.stage1OptionsDirty = false;
  $("identityBar").hidden = true;
  if (state.config && state.config.schoolYear) {
    $("schoolYearSubtitle").textContent = state.config.schoolYear;
    $("schoolYearSubtitle").hidden = false;
  } else {
    $("schoolYearSubtitle").hidden = true;
  }
  $("simStageSelect").value = (state.config && state.config.stage) ? state.config.stage : "closed";
  const url = new URL(window.location.href);
  if (url.searchParams.has("student")) {
    url.searchParams.delete("student");
    window.history.replaceState({}, "", url.toString());
  }
  setOnlyView("simEmptyView");
}

async function initLocalSimulator() {
  state.mode = "local";
  $("simBar").hidden = false;
  $("googleSignInBox").hidden = true;
  $("simSignInBox").hidden = false;
  $("signInLead").textContent = "Choose a student to preview.";

  const params = new URLSearchParams(window.location.search);
  const picker = await apiJson("/api/student-portal/roster-picker");
  state.simRoster = picker.students || [];
  state.config = picker.config || null;

  const requestedStage = params.get("stage");
  if (
    requestedStage &&
    STAGE_TITLES[requestedStage] &&
    (state.simRoster.length > 0 || state.config !== null)
  ) {
    const stageRes = await apiJson("/api/student-portal/stage", {
      method: "POST",
      body: JSON.stringify({ stage: requestedStage }),
    }).catch(() => null);
    if (stageRes && stageRes.config) {
      state.config = stageRes.config;
    }
  }

  populateSimPickers();

  if (state.simRoster.length === 0) {
    showLocalEmptyState();
    return;
  }

  if (state.config && state.config.schoolYear) {
    $("schoolYearSubtitle").textContent = state.config.schoolYear;
    $("schoolYearSubtitle").hidden = false;
  } else {
    $("schoolYearSubtitle").hidden = true;
  }
  $("simStageSelect").value = (state.config && state.config.stage) ? state.config.stage : "closed";

  const requestedStudent = params.get("student") || state.simRoster[0].studentId;
  if (params.get("signedOut") === "1" || !requestedStudent) {
    $("identityBar").hidden = true;
    setOnlyView("signInView");
    return;
  }

  await loadLocalStudent(requestedStudent);
}

function populateSimPickers() {
  const hasStudents = state.simRoster.length > 0;
  if (!hasStudents) {
    $("simStudentSelect").innerHTML = `<option value="">No students (0)</option>`;
    $("simStudentSelect").disabled = true;
    $("simLoginSelect").innerHTML = `<option value="">No students</option>`;
    $("simLoginSelect").disabled = true;
    $("btnSimSignIn").disabled = true;
    return;
  }
  const opts = state.simRoster
    .map(
      (s) =>
        `<option value="${escapeHtml(s.studentId)}">${escapeHtml(s.class)} #${escapeHtml(s.num)} ${escapeHtml(s.name)}</option>`
    )
    .join("");
  $("simStudentSelect").innerHTML = opts;
  $("simStudentSelect").disabled = false;
  $("simLoginSelect").innerHTML = opts;
  $("simLoginSelect").disabled = false;
  $("btnSimSignIn").disabled = false;
}

async function loadLocalStudent(studentId) {
  clearAlert();
  setOnlyView("loadingView");
  $("loadingViewText").textContent = "Loading…";
  try {
    const data = await apiJson(`/api/student-portal/me?student_id=${encodeURIComponent(studentId)}`);
    state.simStudentId = data.student.studentId;
    state.config = portalConfig(data.config);
    state.student = data.student;
    applyStudentRecords(data);
    state.stage1Dirty = false;
    state.stage1OptionsDirty = false;

    $("simStudentSelect").value = state.simStudentId;
    $("simLoginSelect").value = state.simStudentId;
    if (state.config && state.config.stage) {
      $("simStageSelect").value = state.config.phase || state.config.stage;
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
  $("loadingViewText").textContent = "Signing in…";

  const email = String(user.email || "").trim().toLowerCase();
  if (!user.emailVerified) {
    showAlert("Unverified email", "Sign in with your verified school Google account.");
    setOnlyView("signInView");
    return;
  }
  if (!email.endsWith(`@${state.schoolDomain}`)) {
    showAlert(
      "Wrong account",
      `Use your @${state.schoolDomain} Google account (signed in as ${email}).`
    );
    $("identityBar").hidden = false;
    $("identitySummary").textContent = user.displayName || "Wrong account";
    $("identityEmail").textContent = email;
    $("identityEmail").hidden = false;
    setOnlyView("signInView");
    return;
  }

  const { db, fsMod } = state.fb;
  const { doc, getDoc } = fsMod;

  try {
    const pubSnap = await getDoc(doc(db, "config", "public"));
    if (!pubSnap.exists()) {
      showAlert("Portal not ready", "Check back later.");
      setOnlyView("signInView");
      return;
    }
    state.config = portalConfig(pubSnap.data());

    const candidateId = explicitStudentId || inferStudentIdFromEmail(email);
    if (!candidateId) {
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Signed in";
      $("identityEmail").textContent = email;
      $("identityEmail").hidden = false;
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
          "ID didn’t match",
          "That Student ID doesn’t match your school email."
        );
      }
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Signed in";
      $("identityEmail").textContent = email;
      $("identityEmail").hidden = false;
      $("idLookupEmail").textContent = email;
      setOnlyView("idLookupView");
      return;
    }

    if (!stuSnap.exists()) {
      $("identityBar").hidden = false;
      $("identitySummary").textContent = user.displayName || "Signed in";
      $("identityEmail").textContent = email;
      $("identityEmail").hidden = false;
      $("idLookupEmail").textContent = email;
      if (explicitStudentId) {
        showAlert("Not found", `Student ID "${candidateId}" is not on the roster.`);
      }
      setOnlyView("idLookupView");
      return;
    }

    state.student = stuSnap.data();
    const sid = state.student.studentId || candidateId;

    applyStudentRecords(await readStudentRecords(state.config, sid));
    state.stage1Dirty = false;
    state.stage1OptionsDirty = false;
    state.lastRemoteRefreshAt = Date.now();

    renderWorkspace();
  } catch (err) {
    showAlert("Unable to load portal data", err.message || String(err));
    setOnlyView("signInView");
  }
}

function buildConfigFingerprint(cfg) {
  if (!cfg) return "";
  return JSON.stringify({
    stage: cfg.phase || cfg.stage || "",
    upcoming: Boolean(cfg.upcoming),
    mockOpens: toDateObj(cfg.mockOpens)?.toISOString() || "",
    officialOpens: toDateObj(cfg.officialOpens)?.toISOString() || "",
    appealOpens: toDateObj(cfg.appealOpens)?.toISOString() || "",
    schoolYear: cfg.schoolYear || "",
    offeredSubjects: normalizeOfferedSubjects(cfg.offeredSubjects),
    external3rdOptions: Array.isArray(cfg.external3rdOptions) ? cfg.external3rdOptions : null,
    external4thOptions: Array.isArray(cfg.external4thOptions) ? cfg.external4thOptions : null,
    askMathModule: cfg.askMathModule !== false,
    stage1Deadline: toDateObj(cfg.stage1Deadline)?.toISOString() || "",
    stage2Deadline: toDateObj(cfg.stage2Deadline)?.toISOString() || "",
    announcement: String(cfg.announcement || ""),
  });
}

function buildLocalPayloadFingerprint(data) {
  return JSON.stringify({
    cfg: buildConfigFingerprint(data.config),
    sub: data.submission
      ? {
          ranks: data.submission.ranks,
          choices: data.submission.choices || null,
          mathModule: data.submission.mathModule || "",
          external3rd: data.submission.external3rd || "",
          external4th: data.submission.external4th || "",
          ts: getSubmissionStamp(data.submission),
        }
      : null,
    res: data.result
      ? {
          publishedAt: toDateObj(data.result.publishedAt)?.toISOString() || "",
          r1: data.result.round1Assignments || null,
          fin: data.result.finalAssignments || null,
          status: data.result.appealStatus || "",
        }
      : null,
    ap: data.appeal
      ? {
          dropSubject: data.appeal.dropSubject || "",
          addSubject: data.appeal.addSubject || "",
          backupAdd: data.appeal.backupAdd || "",
          dropSubject2: data.appeal.dropSubject2 || "",
          addSubject2: data.appeal.addSubject2 || "",
          note: data.appeal.note || "",
          ts: getSubmissionStamp(data.appeal),
        }
      : null,
  });
}

function captureAppealFormDraft() {
  const dropEl = $("appealDropSelect");
  if (!dropEl) return null;
  return {
    dropSubject: dropEl.value || "",
    addSubject: ($("appealAddSelect") && $("appealAddSelect").value) || "",
    backupAdd: ($("appealBackupSelect") && $("appealBackupSelect").value) || "",
    dropSubject2: ($("appealDrop2Select") && $("appealDrop2Select").value) || "",
    addSubject2: ($("appealAdd2Select") && $("appealAdd2Select").value) || "",
    mathAppeal: $("appealMathSelect")?.value || "",
    note: ($("appealNoteInput") && $("appealNoteInput").value) || "",
    pair2Open: Boolean($("appealPair2Disclosure") && $("appealPair2Disclosure").open),
    parentDiscussed: Boolean($("s2ParentDiscussedCheck") && $("s2ParentDiscussedCheck").checked),
  };
}

function restoreAppealFormDraft(draft) {
  if (!draft) return;
  const applyIfOptionExists = (id, val) => {
    const el = $(id);
    if (!el) return;
    const hasOpt = Array.from(el.options).some((o) => o.value === val);
    el.value = hasOpt ? val : "";
  };
  applyIfOptionExists("appealDropSelect", draft.dropSubject);
  applyIfOptionExists("appealAddSelect", draft.addSubject);
  applyIfOptionExists("appealBackupSelect", draft.backupAdd);
  applyIfOptionExists("appealDrop2Select", draft.dropSubject2);
  applyIfOptionExists("appealAdd2Select", draft.addSubject2);
  applyIfOptionExists("appealMathSelect", draft.mathAppeal);
  if ($("appealNoteInput")) {
    $("appealNoteInput").value = draft.note;
    updateAppealNoteCounter();
    setAppealNoteError("");
  }
  if ($("appealPair2Disclosure")) {
    $("appealPair2Disclosure").open = draft.pair2Open;
  }
  if ($("s2ParentDiscussedCheck") && draft.parentDiscussed !== undefined) {
    $("s2ParentDiscussedCheck").checked = Boolean(draft.parentDiscussed);
  }
  updateAppealDraftStatus();
}

function updateAppealDraftStatus() {
  const draft = captureAppealFormDraft();
  const saved = state.appeal;
  const changed = ["dropSubject", "addSubject", "backupAdd", "dropSubject2", "addSubject2", "mathAppeal", "note"]
    .some(key => draft[key] !== (saved?.[key] || "")) ||
    draft.parentDiscussed !== Boolean(saved?.parentDiscussed);
  const badge = $("appealStatusBadge");
  badge.hidden = !changed;
  if (changed && !badge.textContent) badge.textContent = "Unsaved changes";
  const receipt = $("appealReceiptBanner").querySelector(".pill");
  if (receipt) receipt.textContent = changed ? "Last submitted" : "Submitted";
}

async function refreshPortalMetadataSilently(trigger = "focus") {
  if (state.refreshInFlight || state.busy || dragSourceIdx !== null) return;
  const version = state.saveVersion;
  const originalStudent = state.student;
  const superseded = () => state.busy || version !== state.saveVersion || originalStudent !== state.student;

  if (state.mode === "local") {
    if (!state.student || !state.simStudentId) {
      state.refreshInFlight = true;
      try {
        const hadRoster = state.simRoster.length > 0;
        const picker = await apiJson("/api/student-portal/roster-picker").catch(() => null);
        if (!picker || !Array.isArray(picker.students)) return;
        state.simRoster = picker.students;
        state.config = picker.config || null;
        populateSimPickers();
        if (state.simRoster.length === 0) {
          showLocalEmptyState();
          return;
        }
        $("simStageSelect").value = (state.config && state.config.stage) ? state.config.stage : "closed";
        if (state.config && state.config.schoolYear) {
          $("schoolYearSubtitle").textContent = state.config.schoolYear;
          $("schoolYearSubtitle").hidden = false;
        } else {
          $("schoolYearSubtitle").hidden = true;
        }
        const params = new URLSearchParams(window.location.search);
        if (!hadRoster && params.get("signedOut") !== "1") {
          await loadLocalStudent(state.simRoster[0].studentId);
        } else if (!hadRoster) {
          setOnlyView("signInView");
        }
      } catch (_) {
        // Ignore transient refresh failures in empty/signed-out simulator view
      } finally {
        state.refreshInFlight = false;
      }
      return;
    }
    state.refreshInFlight = true;
    try {
      const prevFingerprint = buildLocalPayloadFingerprint({
        config: state.config,
        submission: state.submission,
        result: state.result,
        appeal: state.appeal,
      });
      const prevStage = state.config && state.config.stage;
      const prevOffered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
      const prevSubStamp = getSubmissionStamp(state.submission);
      const prevAppealStamp = getSubmissionStamp(state.appeal);

      let data;
      try {
        data = await apiJson(`/api/student-portal/me?student_id=${encodeURIComponent(state.simStudentId)}`);
      } catch (err) {
        if (err && err.status === 404) {
          const picker = await apiJson("/api/student-portal/roster-picker").catch(() => null);
          if (picker && Array.isArray(picker.students)) {
            state.simRoster = picker.students;
            state.config = picker.config || null;
            populateSimPickers();
            if (picker.students.length > 0) {
              await loadLocalStudent(picker.students[0].studentId);
            } else {
              showLocalEmptyState();
            }
          }
        }
        return;
      }

      if (superseded()) return;
      const prevAppealDraft = prevStage === "stage2_open" ? captureAppealFormDraft() : null;
      data.config = portalConfig(data.config);
      const sameForm = data.config?.phase === state.config?.phase && data.config?.schoolYear === state.config?.schoolYear;
      const nextFingerprint = buildLocalPayloadFingerprint(data);
      if (nextFingerprint === prevFingerprint) return;

      const nextSubStamp = getSubmissionStamp(data.submission);
      const nextAppealStamp = getSubmissionStamp(data.appeal);
      const subChanged = nextSubStamp !== prevSubStamp;
      const prevOrdered = [...state.orderedSubjects];
      const prevOptions = stage1RefreshOptions();
      const keepInProgressOrder =
        prevStage === "stage1_open" &&
        data.config &&
        sameForm && data.config.stage === "stage1_open" &&
        prevOrdered.length > 0 &&
        (state.stage1Dirty || !subChanged);

      state.config = portalConfig(data.config);
      state.student = data.student;
      applyStudentRecords(data);
      if (state.config && state.config.stage && $("simStageSelect")) {
        $("simStageSelect").value = state.config.phase || state.config.stage;
      }

      renderWorkspace({
        stage1Refresh: {
          preserveInProgress: keepInProgressOrder,
          prevOffered,
          prevOrdered,
          prevOptions: sameForm ? prevOptions : null,
        },
      });
      if (
        sameForm && prevAppealDraft &&
        state.config &&
        state.config.stage === "stage2_open" &&
        nextAppealStamp === prevAppealStamp
      ) {
        restoreAppealFormDraft(prevAppealDraft);
      }
    } catch (_) {
      // Silent refresh errors should not interrupt active student edits
    } finally {
      state.refreshInFlight = false;
    }
    return;
  }

  if (!state.student) return;

  if (state.mode === "firebase" && state.fb) {
    const now = Date.now();
    if (trigger !== "broadcast" && trigger !== "opening" && now - state.lastRemoteRefreshAt < FIREBASE_REFRESH_MIN_INTERVAL_MS) {
      return;
    }
    state.refreshInFlight = true;
    try {
      const { db, fsMod } = state.fb;
      const pubSnap = await fsMod.getDoc(fsMod.doc(db, "config", "public"));
      state.lastRemoteRefreshAt = Date.now();
      if (superseded() || !pubSnap.exists()) return;
      const nextCfg = portalConfig(pubSnap.data());
      if (buildConfigFingerprint(nextCfg) === buildConfigFingerprint(state.config)) return;

      const prevStage = state.config && state.config.stage;
      const prevOffered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
      const prevOrdered = [...state.orderedSubjects];
      const prevOptions = stage1RefreshOptions();
      const prevAppealDraft = prevStage === "stage2_open" ? captureAppealFormDraft() : null;

      const sameForm = nextCfg.phase === state.config.phase && nextCfg.schoolYear === state.config.schoolYear;
      if (!sameForm || nextCfg.stage !== prevStage) {
        const records = await readStudentRecords(nextCfg, state.student.studentId);
        if (superseded()) return;
        applyStudentRecords(records);
      }
      state.config = nextCfg;
      renderWorkspace({
        stage1Refresh: {
          preserveInProgress:
            prevStage === "stage1_open" &&
            sameForm && nextCfg.stage === "stage1_open" &&
            prevOrdered.length > 0,
          prevOffered,
          prevOrdered,
          prevOptions: sameForm ? prevOptions : null,
        },
      });
      if (sameForm && prevAppealDraft && nextCfg.stage === "stage2_open") {
        restoreAppealFormDraft(prevAppealDraft);
      }
    } catch (_) {
      // Ignore transient network failures during background metadata refresh
    } finally {
      state.refreshInFlight = false;
    }
  }
}

function setupLiveRefresh() {
  if (typeof BroadcastChannel !== "undefined") {
    try {
      const ch = new BroadcastChannel(PORTAL_BROADCAST_CHANNEL);
      ch.addEventListener("message", () => {
        refreshPortalMetadataSilently("broadcast");
      });
      state.broadcastChannel = ch;
    } catch (_) {
      // Ignore BroadcastChannel errors in restricted contexts
    }
  }
  window.addEventListener("focus", () => {
    refreshPortalMetadataSilently("focus");
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      refreshPortalMetadataSilently("visibility");
    }
  });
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
  $("deadlineDateText").textContent = "Due " + formatScheduleTime(d);
  const diffMs = d.getTime() - Date.now();
  if (diffMs <= 0) {
    box.classList.add("deadline-box--expired");
    box.classList.remove("deadline-box--urgent");
    $("deadlineCountdown").textContent = "Closed";
    return;
  }
  box.classList.remove("deadline-box--expired");
  box.classList.toggle("deadline-box--urgent", diffMs < 24 * 3600 * 1000);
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
  $("deadlineCountdown").textContent = `${parts.join(" ")} left`;
}

function startCountdown(deadlineVal) {
  if (state.countdownTimer) {
    window.clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  const d = toDateObj(deadlineVal);
  let wasExpired = d ? Date.now() > d.getTime() : false;
  updateDeadlineCountdown(deadlineVal);
  if (d && !wasExpired) {
    state.countdownTimer = window.setInterval(() => {
      updateDeadlineCountdown(deadlineVal);
      if (!wasExpired && Date.now() > d.getTime()) {
        wasExpired = true;
        window.clearInterval(state.countdownTimer);
        state.countdownTimer = null;
        const stg = state.config && state.config.stage;
        if (stg === "stage1_open" || stg === "stage2_open") {
          renderWorkspace();
        }
      }
    }, 1000);
  }
}

function formatScheduleTime(value) {
  return toDateObj(value).toLocaleString("en-GB", {
    ...hktClock, day: "numeric", month: "short",
  }) + " HKT";
}

let calendarTimer;
function scheduleCalendarRefresh() {
  clearTimeout(calendarTimer);
  const cfg = state.config;
  if (!state.student || !cfg?.mockOpens) return;
  let next = null;
  if (cfg.upcoming) next = cfg.mockOpens;
  else if (["form_a", "mock_results"].includes(cfg.phase)) next = cfg.officialOpens;
  else if (cfg.phase === "allocated" && !isDeadlinePassed(cfg.stage2Deadline)) next = cfg.appealOpens;
  const until = next ? toDateObj(next).getTime() - Date.now() : Infinity;
  // Keep the normal minute poll, but refresh at the actual opening for an idle tab.
  calendarTimer = setTimeout(async () => {
    if (!document.hidden) await refreshPortalMetadataSilently(until <= 60000 ? "opening" : "calendar");
    scheduleCalendarRefresh();
  }, until <= 0 ? 5000 : Math.min(until, 60000));
}

function renderWorkspace(options = {}) {
  scheduleCalendarRefresh();
  const cfg = state.config || {};
  const stu = state.student || {};
  const stage = cfg.stage || "closed";

  // Header identity bar
  if (cfg.schoolYear) {
    $("schoolYearSubtitle").textContent = cfg.schoolYear;
    $("schoolYearSubtitle").hidden = false;
  } else {
    $("schoolYearSubtitle").hidden = true;
  }
  const summaryEl = $("identitySummary");
  summaryEl.textContent = `${stu.class || ""} #${stu.num || ""}, ${stu.name || ""}`.replace(/^[\s#,]+|[\s,]+$/g, "");
  summaryEl.title = [stu.chiName || "", stu.email || ""].filter(Boolean).join(", ");
  $("identityEmail").textContent = stu.email || "";
  $("identityEmail").hidden = true;
  $("identityBar").hidden = false;

  // Stage bar
  let pillMeta = STAGE_PILLS[stage] || STAGE_PILLS.closed;
  if (stage === "stage1_open" && isDeadlinePassed(cfg.stage1Deadline)) {
    pillMeta = state.submission
      ? { label: "Submitted", cls: "pill pill--success" }
      : { label: "Locked", cls: "pill" };
  } else if (stage === "stage2_open" && isDeadlinePassed(cfg.stage2Deadline)) {
    pillMeta = { label: "Locked", cls: "pill" };
  }
  const pillEl = $("stageStatusPill");
  pillEl.textContent = pillMeta.label;
  pillEl.className = pillMeta.cls;
  $("stageYearTag").textContent = cfg.schoolYear || "";
  $("stageYearTag").hidden = true;
  const phase = cfg.upcoming ? ["closed", "Mock choices", "You can rank your subjects from " + formatScheduleTime(cfg.mockOpens) + "."] : SCHOOL_PHASES[cfg.phase];
  $("stageBannerTitle").textContent = phase?.[1] || STAGE_TITLES[stage] || STAGE_TITLES.closed;
  const missingOriginal = cfg.phase === "amendment" && !state.submission;
  if ($("phaseGuidance")) {
    $("phaseGuidance").hidden = !phase?.[2];
    $("phaseGuidance").textContent = missingOriginal
      ? "No official submission was found. Contact the school before requesting an amendment."
      : phase?.[2] || "";
    if (cfg.officialOpens && cfg.phase === "mock_results") {
      $("phaseGuidance").textContent += " Official choices open on " + formatScheduleTime(cfg.officialOpens) + ".";
    } else if (cfg.phase === "allocated" && cfg.mockOpens) {
      if (cfg.appealOpens && Date.now() < toDateObj(cfg.appealOpens).getTime()) {
        $("phaseGuidance").textContent += " Appeals open on " + formatScheduleTime(cfg.appealOpens) + ".";
      } else if (isDeadlinePassed(cfg.stage2Deadline)) {
        $("phaseGuidance").textContent += " The appeal deadline has passed.";
      }
    }
  }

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
  $("stage1Panel").hidden = stage !== "stage1_open" || missingOriginal;
  const showMock = ["form_b", "amendment"].includes(cfg.phase) && Boolean(state.result);
  $("resultsPanel").hidden = !showMock && !["round1_published", "stage2_open", "final_published"].includes(stage);
  $("appealPanel").hidden = stage !== "stage2_open";

  if (stage === "stage1_open") {
    renderStage1Ranker(options.stage1Refresh || {});
  }
  if (!$("resultsPanel").hidden) {
    renderResultsPanel(stage);
  }
  if (stage === "stage2_open") {
    renderAppealPanel();
  }

  state.lastOfferedSubjects = normalizeOfferedSubjects(cfg.offeredSubjects);
  renderReadonlyStage1Receipt(stage);
  setOnlyView("studentWorkspace");
}

// ---------------------------------------------------------------------------
// Stage 1: Error-Proof Preference Ranker & Dynamic Primary/Reserve Highlight
// ---------------------------------------------------------------------------

export function normalizeExternalChoice(rawVal) {
  const txt = String(rawVal ?? "").trim();
  if (!txt || /^none$/i.test(txt)) return "";
  return txt;
}

export function normalizeOfferedSubjects(rawOffered) {
  if (!Array.isArray(rawOffered)) return [];
  const out = [];
  const seen = new Set();
  for (const item of rawOffered) {
    const name = String(item ?? "").trim();
    if (!name) continue;
    const key = name.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(name);
  }
  return out;
}

export function normalizeOrderedSubjects(currentOrder, offeredSubjects) {
  const offered = normalizeOfferedSubjects(offeredSubjects);
  if (offered.length === 0) return [];
  const canonicalByLower = new Map(offered.map((s) => [s.toLowerCase(), s]));
  const result = [];
  const seen = new Set();
  if (Array.isArray(currentOrder)) {
    for (const item of currentOrder) {
      const raw = String(item ?? "").trim();
      if (!raw) continue;
      const canonical = canonicalByLower.get(raw.toLowerCase());
      if (canonical && !seen.has(canonical)) {
        seen.add(canonical);
        result.push(canonical);
      }
    }
  }
  for (const subj of offered) {
    if (!seen.has(subj)) {
      seen.add(subj);
      result.push(subj);
    }
  }
  return result;
}

export function isValidRanksPermutation(ranks, expectedLength) {
  if (!Array.isArray(ranks) || expectedLength <= 0 || ranks.length !== expectedLength) {
    return false;
  }
  const seen = new Set();
  for (const raw of ranks) {
    if (typeof raw === "boolean") return false;
    const n = Number(raw);
    if (!Number.isInteger(n) || n < 1 || n > expectedLength || seen.has(n)) {
      return false;
    }
    seen.add(n);
  }
  return seen.size === expectedLength;
}

function subjectListsMatchExact(a, b) {
  const na = normalizeOfferedSubjects(a);
  const nb = normalizeOfferedSubjects(b);
  if (na.length !== nb.length) return false;
  return na.every((s, idx) => s.toLowerCase() === nb[idx].toLowerCase());
}

export function isSubmissionStaleForOffered(submission, offeredSubjects) {
  if (!submission || typeof submission !== "object") return false;
  const offered = normalizeOfferedSubjects(offeredSubjects);
  if (Array.isArray(submission.choices)) {
    const rawChoices = submission.choices.map((s) => String(s ?? "").trim()).filter(Boolean);
    if (rawChoices.length !== offered.length) return true;
    const offeredLower = new Set(offered.map((s) => s.toLowerCase()));
    const choiceLower = new Set(rawChoices.map((s) => s.toLowerCase()));
    if (choiceLower.size !== offered.length) return true;
    for (const c of choiceLower) {
      if (!offeredLower.has(c)) return true;
    }
    return false;
  }
  if (Array.isArray(submission.ranks)) {
    if (Array.isArray(submission.offeredSubjects) && !subjectListsMatchExact(submission.offeredSubjects, offered)) {
      return true;
    }
    return !isValidRanksPermutation(submission.ranks, offered.length);
  }
  return false;
}

function decodeSubmissionOrder(submission, offered, previousOffered = null) {
  if (!submission || typeof submission !== "object") return null;
  if (Array.isArray(submission.choices) && submission.choices.length > 0) {
    return normalizeOrderedSubjects(submission.choices, offered);
  }
  if (Array.isArray(submission.ranks)) {
    const subOffered = Array.isArray(submission.offeredSubjects)
      ? normalizeOfferedSubjects(submission.offeredSubjects)
      : [];
    if (subOffered.length > 0 && isValidRanksPermutation(submission.ranks, subOffered.length)) {
      const sorted = subOffered
        .map((subj, idx) => ({ subj, rank: Number(submission.ranks[idx]) }))
        .sort((a, b) => a.rank - b.rank)
        .map((p) => p.subj);
      return normalizeOrderedSubjects(sorted, offered);
    }
    const prevOff = normalizeOfferedSubjects(previousOffered);
    if (
      prevOff.length > 0 &&
      prevOff.length !== offered.length &&
      isValidRanksPermutation(submission.ranks, prevOff.length)
    ) {
      const sorted = prevOff
        .map((subj, idx) => ({ subj, rank: Number(submission.ranks[idx]) }))
        .sort((a, b) => a.rank - b.rank)
        .map((p) => p.subj);
      return normalizeOrderedSubjects(sorted, offered);
    }
    if (isValidRanksPermutation(submission.ranks, offered.length)) {
      return offered
        .map((subj, idx) => ({ subj, rank: Number(submission.ranks[idx]) }))
        .sort((a, b) => a.rank - b.rank)
        .map((p) => p.subj);
    }
  }
  return null;
}

export function resolveOrderedSubjects({
  offeredSubjects,
  submission = null,
  draftOrder = null,
  previousOffered = null,
  preferDraft = false,
}) {
  const offered = normalizeOfferedSubjects(offeredSubjects);
  if (offered.length === 0) return [];
  if (preferDraft && Array.isArray(draftOrder) && draftOrder.length > 0) {
    return normalizeOrderedSubjects(draftOrder, offered);
  }
  const fromSub = decodeSubmissionOrder(submission, offered, previousOffered);
  if (fromSub) return fromSub;
  if (Array.isArray(draftOrder) && draftOrder.length > 0) {
    return normalizeOrderedSubjects(draftOrder, offered);
  }
  return [...offered];
}

export function getAppealAddOptions(offeredSubjects, heldSubjects = [], hasFreeBlock = false) {
  const offered = normalizeOfferedSubjects(offeredSubjects);
  const heldLower = new Set(
    (Array.isArray(heldSubjects) ? heldSubjects : [])
      .map((s) => String(s ?? "").trim().toLowerCase())
      .filter(Boolean)
  );
  const subjects = offered.filter((s) => !heldLower.has(s.toLowerCase()));
  return {
    subjects,
    includeExternal3rd: !hasFreeBlock,
  };
}

function getSubmissionStamp(sub) {
  if (!sub) return "";
  const raw = sub.updatedAt || sub.submittedAt;
  if (!raw) return "";
  const d = toDateObj(raw);
  return d ? d.toISOString() : String(raw);
}

function getDraftStorageKey(studentId) {
  const sid = String(studentId ?? "").trim();
  if (!sid) return null;
  const form = state.config?.phase ? `:${state.config.schoolYear}:${state.config.phase}` : "";
  return `${DRAFT_STORAGE_PREFIX}:${state.mode}${form}:${sid}`;
}

function readLocalDraft(studentId) {
  if (typeof window === "undefined") return null;
  const key = getDraftStorageKey(studentId);
  if (!key) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const obj = JSON.parse(raw);
    if (!obj || typeof obj !== "object") return null;
    if (obj.schoolYear !== undefined && obj.schoolYear !== (state.config?.schoolYear || "")) return null;
    return {
      orderedSubjects: Array.isArray(obj.orderedSubjects) ? obj.orderedSubjects : [],
      offeredSubjects: Array.isArray(obj.offeredSubjects) ? obj.offeredSubjects : [],
      dirty: Boolean(obj.dirty),
      options: obj.options && typeof obj.options === "object" ? {
        pendingCombination: ["third", "fourth"].includes(obj.options.pendingCombination) ? obj.options.pendingCombination : "",
        mathModule: obj.options.mathModule,
        external3rd: obj.options.external3rd,
        external4th: obj.options.external4th,
      } : null,
      submissionStamp: String(obj.submissionStamp || ""),
    };
  } catch (_) {
    return null;
  }
}

function writeLocalDraft(studentId, draft) {
  if (typeof window === "undefined") return;
  const key = getDraftStorageKey(studentId);
  if (!key) return;
  try {
    window.localStorage.setItem(key, JSON.stringify({ ...draft, savedAt: Date.now() }));
  } catch (_) {
    // Ignore storage quota or private browsing errors
  }
}

function clearStudentDraft() {
  const key = getDraftStorageKey(state.student?.studentId);
  if (!key) return;
  try {
    const prefix = `${DRAFT_STORAGE_PREFIX}:${state.mode}:`;
    const suffix = `:${state.student.studentId}`;
    for (const name of Object.keys(window.localStorage)) {
      if (name.startsWith(prefix) && name.endsWith(suffix)) window.localStorage.removeItem(name);
    }
  } catch (_) {
    // Storage may be unavailable in a private browsing session.
  }
}

function currentChoices() {
  const external3rd = getCurrentExternal3rd();
  const external4th = getCurrentExternal4th();
  const combination = state.config?.phase && $("electiveCombination")?.value;
  return {
    mathModule: normalizeMathChoice($("mathModuleSelect").value),
    external3rd,
    external4th,
    // A combination can be chosen before the student names the external subject.
    pendingCombination: !external3rd && !external4th && combination && combination !== "main" ? combination : "",
  };
}

function optionsChanged(options) {
  const saved = state.submission;
  return Boolean(options.pendingCombination) || options.mathModule !== normalizeMathChoice(saved?.mathModule) ||
    options.external3rd !== normalizeExternalChoice(saved?.external3rd) ||
    options.external4th !== normalizeExternalChoice(saved?.external4th);
}

// Consent can survive an in-page configuration refresh, never a local draft.
function stage1RefreshOptions() {
  return state.stage1OptionsDirty
    ? { ...currentChoices(), parentDiscussed: $("s1ParentDiscussedCheck").checked }
    : null;
}

function persistCurrentDraft() {
  const sid = state.student && state.student.studentId;
  if (!sid) return;
  const offered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
  if (offered.length === 0) return;
  const options = currentChoices();
  writeLocalDraft(sid, {
    schoolYear: state.config?.schoolYear || "",
    orderedSubjects: normalizeOrderedSubjects(state.orderedSubjects, offered),
    offeredSubjects: offered,
    dirty: state.stage1Dirty,
    options: optionsChanged(options) ? options : null,
    submissionStamp: getSubmissionStamp(state.submission),
  });
}

export function getBaseInSchoolBlocks(config = null) {
  const raw =
    config &&
    (config.inSchoolBlocks ?? config.in_school_blocks ?? config.blockCount ?? config.n_blocks);
  const parsed = Number(raw);
  if (Number.isInteger(parsed) && parsed >= 1 && parsed <= 5) {
    return parsed;
  }
  return 3;
}

export function getPrimaryChoiceCount(external3rd, config = null, offeredCount = null) {
  return primaryCountForLoad(Boolean(normalizeExternalChoice(external3rd)), config, offeredCount);
}

function primaryCountForLoad(reduced, config, offeredCount) {
  const baseBlocks = getBaseInSchoolBlocks(config);
  const rawCount = reduced ? Math.max(1, baseBlocks - 1) : baseBlocks;
  if (offeredCount !== null && offeredCount !== undefined) {
    const m = Number(offeredCount);
    if (Number.isInteger(m) && m > 0) {
      return Math.min(rawCount, m);
    }
  }
  return rawCount;
}

export function describePrimaryHighlight(external3rd, config = null, offeredCount = null, external4th = "", pendingThird = false) {
  const baseBlocks = getBaseInSchoolBlocks(config);
  const ext3 = normalizeExternalChoice(external3rd);
  const ext4 = normalizeExternalChoice(external4th);
  const hasExternal3rd = Boolean(ext3) || pendingThird;
  const primaryCount = primaryCountForLoad(hasExternal3rd, config, offeredCount);
  const m = offeredCount !== null && offeredCount !== undefined ? Number(offeredCount) : null;
  const hasReserve = m === null ? true : primaryCount < m;
  const reserveRange =
    m !== null && primaryCount + 1 < m
      ? `${rankOrdinal(primaryCount + 1)} to ${rankOrdinal(m)}`
      : `${rankOrdinal(primaryCount + 1)} and below`;

  const pillLabel = hasExternal3rd
    ? `Top ${primaryCount} choices (External 3rd)`
    : `Top ${primaryCount} choices`;

  const tierLabel = `Top ${primaryCount}`;
  const ext4Suffix = ext4 ? `, External 4th: ${ext4}` : "";

  const rankerCaption = ext3
    ? `${ext3} outside school (1 free block)`
    : ext4
      ? `External 4th: ${ext4}`
      : hasReserve
        ? `${reserveRange} are backups`
        : "";

  const dividerLabel = `Backup choices (${reserveRange})`;
  const dividerExtLabel = ext3
    ? `External 3rd: ${ext3}`
    : "";

  const receiptLoadLabel = ext3
    ? `Top ${primaryCount} + ${ext3} (External 3rd)${ext4Suffix}`
    : `Top ${primaryCount}${ext4 ? ` + ${ext4} (External 4th)` : ""}`;

  const slipPrimaryNote = `Top ${primaryCount}`;
  const slipReserveNote = "Backup";

  return {
    baseBlocks,
    primaryCount,
    ext3,
    ext4,
    hasExternal3rd,
    hasReserve,
    pillLabel,
    tierLabel,
    rankerCaption,
    dividerLabel,
    dividerExtLabel,
    receiptLoadLabel,
    slipPrimaryNote,
    slipReserveNote,
  };
}

export function classifyRankRow(rankNum, primaryCount) {
  const isPrimary = rankNum <= primaryCount;
  return {
    isPrimary,
    isReserve: !isPrimary,
    tier: isPrimary ? "primary" : "reserve",
  };
}

function getCurrentExternal3rd() {
  const el = $("ext3Select");
  if (el) return normalizeExternalChoice(el.value);
  return normalizeExternalChoice(state.submission && state.submission.external3rd);
}

function getCurrentExternal4th() {
  const el = $("ext4Select");
  if (el) return normalizeExternalChoice(el.value);
  return normalizeExternalChoice(state.submission && state.submission.external4th);
}

function getOrderedSubjectsForSubmission(submission, offered, previousOffered = null) {
  const normOffered = normalizeOfferedSubjects(offered);
  const decoded = decodeSubmissionOrder(submission, normOffered, previousOffered);
  if (decoded) {
    return decoded.map((subj, idx) => ({ subj, rank: idx + 1 }));
  }
  return normalizeOrderedSubjects(state.orderedSubjects, normOffered).map((subj, idx) => ({
    subj,
    rank: idx + 1,
  }));
}

function initOrderedSubjectsFromState({
  preserveInProgress = false,
  prevOffered = null,
  prevOrdered = null,
} = {}) {
  const offered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
  if (preserveInProgress && Array.isArray(prevOrdered) && prevOrdered.length > 0) {
    state.orderedSubjects = normalizeOrderedSubjects(prevOrdered, offered);
    return null;
  }

  const sid = state.student && state.student.studentId;
  const draft = sid ? readLocalDraft(sid) : null;
  const sub = state.submission;
  const subStamp = getSubmissionStamp(sub);
  const draftMatchesSub = draft && !isDeadlinePassed(state.config?.stage1Deadline) &&
    draft.submissionStamp === subStamp;
  const fallbackPrevOffered =
    prevOffered && prevOffered.length > 0
      ? prevOffered
      : draft && draft.offeredSubjects.length > 0
        ? draft.offeredSubjects
        : state.lastOfferedSubjects;

  state.orderedSubjects = resolveOrderedSubjects({
    offeredSubjects: offered,
    submission: sub,
    draftOrder: draftMatchesSub && draft.dirty ? draft.orderedSubjects : null,
    previousOffered: fallbackPrevOffered,
    preferDraft: Boolean(draftMatchesSub && draft.dirty),
  });

  state.stage1Dirty = Boolean(draftMatchesSub && draft.dirty);
  return draftMatchesSub ? draft.options : null;
}

function buildRanksArrayForOffered() {
  const offered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
  const normalizedOrder = normalizeOrderedSubjects(state.orderedSubjects, offered);
  const posMap = new Map();
  normalizedOrder.forEach((subj, idx) => {
    posMap.set(subj, idx + 1);
  });
  return offered.map((subj) => posMap.get(subj) || 0);
}

function validateRankOrder() {
  const offered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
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

let dragSourceIdx = null;

function renderStage1Ranker({
  preserveInProgress = false,
  prevOffered = null,
  prevOrdered = null,
  prevOptions = null,
} = {}) {
  const cfg = state.config || {};
  const offered = normalizeOfferedSubjects(cfg.offeredSubjects);
  const m = offered.length;
  const expired = isDeadlinePassed(cfg.stage1Deadline);

  $("stage1Panel").classList.toggle("panel--locked", expired);
  const draftOptions = initOrderedSubjectsFromState({ preserveInProgress, prevOffered, prevOrdered });
  if (!prevOptions && draftOptions) prevOptions = draftOptions;

  // Populate optional selectors (filtering closed M1/M2 modules cleanly when cap == 0)
  const m1CapCfg = getConfiguredMathCap(cfg, "m1Cap");
  const m2CapCfg = getConfiguredMathCap(cfg, "m2Cap");
  const askMath = cfg.askMathModule !== false && (m1CapCfg > 0 || m2CapCfg > 0);
  $("mathModuleField").hidden = !askMath;
  const rawNextMath =
    prevOptions && prevOptions.mathModule !== undefined
      ? prevOptions.mathModule
      : (state.submission && state.submission.mathModule) || "";
  const nextMath = normalizeMathChoice(rawNextMath);
  const mathSel = $("mathModuleSelect");
  const mathOpts = buildStage1MathOptions(cfg);
  mathSel.innerHTML = mathOpts
    .map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`)
    .join("");
  const savedMath = normalizeMathChoice(state.submission?.mathModule);
  const allowsMath = value => askMath && mathOpts.some(o => o.value === value);
  mathSel.value = allowsMath(nextMath) ? nextMath : allowsMath(savedMath) ? savedMath : "";
  mathSel.disabled = expired;

  const ext3Opts = Array.isArray(cfg.external3rdOptions) ? [...cfg.external3rdOptions] : ["Music", "ERS", "PE"];
  const savedExt3 = normalizeExternalChoice(state.submission && state.submission.external3rd);
  const activeExt3 =
    prevOptions && prevOptions.external3rd !== undefined
      ? normalizeExternalChoice(prevOptions.external3rd)
      : savedExt3;
  if (savedExt3 && !ext3Opts.includes(savedExt3)) ext3Opts.push(savedExt3);
  $("ext3Select").innerHTML =
    `<option value="">None</option>` +
    ext3Opts.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)}</option>`).join("");
  $("ext3Select").value = !activeExt3 || ext3Opts.includes(activeExt3) ? activeExt3 : savedExt3;
  $("ext3Select").disabled = expired;

  const ext4Opts = Array.isArray(cfg.external4thOptions) ? [...cfg.external4thOptions] : ["VA", "Music", "ERS", "PE"];
  const savedExt4 = normalizeExternalChoice(state.submission && state.submission.external4th);
  const activeExt4 =
    prevOptions && prevOptions.external4th !== undefined
      ? normalizeExternalChoice(prevOptions.external4th)
      : savedExt4;
  if (savedExt4 && !ext4Opts.includes(savedExt4)) ext4Opts.push(savedExt4);
  $("ext4Select").innerHTML =
    `<option value="">None</option>` +
    ext4Opts.map((o) => `<option value="${escapeHtml(o)}">${escapeHtml(o)}</option>`).join("");
  $("ext4Select").value = !activeExt4 || ext4Opts.includes(activeExt4) ? activeExt4 : savedExt4;
  if (getCurrentExternal3rd() && getCurrentExternal3rd() === getCurrentExternal4th()) {
    $("ext4Select").value = "";
  }
  $("ext4Select").disabled = expired;
  showCombination(expired, prevOptions?.pendingCombination);

  // Compact saved receipt strip
  if (state.submission) {
    const ts = state.submission.updatedAt || state.submission.submittedAt;
    const recInfo = describePrimaryHighlight(savedExt3, cfg, m, savedExt4);
    const draft = state.student ? readLocalDraft(state.student.studentId) : null;
    const savedOrdered = getOrderedSubjectsForSubmission(
      state.submission,
      offered,
      prevOffered || (draft ? draft.offeredSubjects : state.lastOfferedSubjects)
    );
    const savedTopList = savedOrdered.slice(0, recInfo.primaryCount).map((x) => x.subj).join(", ");
    const timeStr = formatTimeShort(ts);
    const extPart = savedExt3 ? ` + ${savedExt3}` : savedExt4 ? ` + ${savedExt4} (4th)` : "";
    const mathPart = normalizeMathChoice(state.submission.mathModule);
    const metaEl = $("s1ReceiptMeta");
    metaEl.textContent = [timeStr, savedTopList ? `${savedTopList}${extPart}` : "", mathPart].filter(Boolean).join(" · ");
    metaEl.title = `Saved ${formatDateTime(ts)} (ID: ${state.student.studentId})`;
    $("s1ReceiptBanner").hidden = false;
  } else {
    $("s1ReceiptBanner").hidden = true;
  }

  const s1ConsentCheck = $("s1ParentDiscussedCheck");
  if (s1ConsentCheck) {
    const nextParentDiscussed =
      prevOptions && prevOptions.parentDiscussed !== undefined
        ? Boolean(prevOptions.parentDiscussed)
        : Boolean(state.submission?.parentDiscussed && (cfg.phase !== "amendment" || state.amended));
    s1ConsentCheck.checked = nextParentDiscussed;
    s1ConsentCheck.disabled = expired;
    setConsentError("s1", "");
  }

  $("btnSubmitStage1").textContent = ({ form_a: "Submit mock choices", form_b: "Submit official choices", amendment: "Save amendment" })[cfg.phase] || "Save choices";
  $("btnResetDefaultOrder").disabled = expired;
  $("btnResetDefaultOrder").hidden = expired;
  $("btnSubmitStage1").hidden = expired;
  state.stage1OptionsDirty = optionsChanged(currentChoices()) ||
    s1ConsentCheck.checked !== Boolean(state.submission?.parentDiscussed);
  const notice = $("s1DraftNotice");
  if (notice) {
    const restored = [];
    if (!preserveInProgress && !expired) {
      if (state.stage1Dirty) restored.push("ranking");
      if (draftOptions && state.stage1OptionsDirty) {
        const choices = currentChoices();
        if (choices.pendingCombination) restored.push("elective combination");
        if (choices.mathModule !== savedMath) restored.push("maths");
        if (choices.external3rd !== savedExt3) restored.push("external 3rd");
        if (choices.external4th !== savedExt4) restored.push("external 4th");
      }
    }
    notice.hidden = !restored.length;
    notice.textContent = restored.length
      ? `Restored your draft from this device (${restored.join(", ")}). Review and save your choices.`
      : "";
  }
  // Only persist after the selectors belong to this student and have been
  // checked against the current options. Clean snapshots help decode old ranks.
  if (!expired && (state.stage1Dirty || state.stage1OptionsDirty ||
      (state.submission && !isSubmissionStaleForOffered(state.submission, offered)))) {
    persistCurrentDraft();
  }
  renderRankRows();
}

function setConsentError(stageKey, message) {
  const box = $(`${stageKey}ConsentBox`);
  const input = $(`${stageKey}ParentDiscussedCheck`);
  const errEl = $(`${stageKey}ConsentError`);
  const hasErr = Boolean(message);
  if (box) box.classList.toggle("is-invalid", hasErr);
  if (input) {
    if (hasErr) {
      input.setAttribute("aria-invalid", "true");
    } else {
      input.removeAttribute("aria-invalid");
    }
  }
  if (errEl) {
    errEl.textContent = message || "";
    errEl.hidden = !hasErr;
  }
}

function updateChoiceStatus() {
  const cfg = state.config || {};
  const offered = normalizeOfferedSubjects(cfg.offeredSubjects);
  const saved = state.submission;
  const stale = saved && isSubmissionStaleForOffered(saved, offered);
  const expired = isDeadlinePassed(cfg.stage1Deadline);
  const helper = $("s1SubmitHelper");
  const edited = state.stage1Dirty || state.stage1OptionsDirty;
  const pill = $("s1ReceiptPill");
  if (saved) {
    const label = cfg.phase === "amendment" ? (state.amended ? "Amended" : "Original choices") : "Saved";
    pill.textContent = stale ? "Update needed" : edited ? "Last saved" : label;
    pill.className = stale || edited ? "pill pill--warn" : "pill pill--success";
  }
  if (expired) {
    helper.textContent = "Deadline passed. Read-only.";
  } else if (stale) {
    helper.textContent = "Subjects updated. Save to confirm.";
  } else if (edited) {
    helper.textContent = "Unsaved changes";
  } else if (saved) {
    const ts = saved.updatedAt || saved.submittedAt;
    helper.textContent = ts ? `Saved ${formatTimeShort(ts)}` : "Saved";
  } else {
    helper.textContent = "";
  }
}

function moveRank(from, index) {
  if (from === index || index < 0 || index >= state.orderedSubjects.length ||
      state.busy || isDeadlinePassed(state.config.stage1Deadline)) return;
  const order = [...state.orderedSubjects];
  const [subject] = order.splice(from, 1);
  order.splice(index, 0, subject);
  if ($("s1DraftNotice")) $("s1DraftNotice").hidden = true;
  state.orderedSubjects = order;
  const offered = normalizeOfferedSubjects(state.config.offeredSubjects);
  const savedOrder = decodeSubmissionOrder(state.submission, offered) || offered;
  state.stage1Dirty = order.some((subject, i) => savedOrder[i] !== subject);
  persistCurrentDraft();
  renderRankRows();
  const row = $("rankList").children[index];
  row.focus({ preventScroll: true });
  row.scrollIntoView({ block: "nearest" });
  const announcement = $("rankAnnouncement");
  if (announcement) announcement.textContent = `${subject} is now ${rankOrdinal(index + 1)}.`;
}

// A drag previews a destination only. Commit once on release so a cancelled
// gesture cannot change the draft or move the backup divider.
function wireRankMovement() {
  const list = $("rankList");
  let drag = null;
  function destination() {
    const row = document.elementFromPoint(drag.x, drag.y)?.closest(".rank-row");
    return row?.parentElement === list ? row : null;
  }
  function preview() {
    if (drag.target) drag.target.removeAttribute("data-drop");
    drag.target = destination();
    const target = drag.target;
    if (target && target !== drag.row) {
      target.dataset.drop = Number(target.dataset.index) > dragSourceIdx ? "after" : "before";
    }
    drag.label.style.left = Math.max(4, Math.min(drag.x + 12, innerWidth - drag.label.offsetWidth - 4)) + "px";
    drag.label.style.top = Math.max(0, drag.y - 36) + "px";
  }
  function scrollAtEdge() {
    const edge = 52;
    const speed = drag.y < edge ? -10 : drag.y > innerHeight - edge ? 10 : 0;
    if (!speed) return;
    const before = scrollY;
    window.scrollBy({ top: speed, behavior: "instant" });
    if (scrollY === before) return;
    preview();
    drag.frame = requestAnimationFrame(scrollAtEdge);
  }
  function finish(commit = false) {
    if (!drag) return;
    const target = commit && drag.label ? destination() : null;
    const from = dragSourceIdx;
    cancelAnimationFrame(drag.frame);
    drag.label?.remove();
    drag.target?.removeAttribute("data-drop");
    drag.row.classList.remove("rank-row--dragging");
    if (list.hasPointerCapture(drag.id)) list.releasePointerCapture(drag.id);
    drag = null;
    dragSourceIdx = null;
    if (target) moveRank(from, Number(target.dataset.index));
  }
  list.addEventListener("pointerdown", event => {
    const row = event.target.closest('.rank-row[tabindex]');
    if (!row || drag || !event.isPrimary || event.button !== 0 || event.target.closest(".rank-divider")) return;
    dragSourceIdx = Number(row.dataset.index);
    drag = { row, id: event.pointerId, x: event.clientX, y: event.clientY };
    list.setPointerCapture(drag.id);
  });
  list.addEventListener("pointermove", event => {
    if (event.pointerId !== drag?.id) return;
    if (!drag.label) {
      if (Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return;
      drag.row.classList.add("rank-row--dragging");
      drag.label = document.createElement("div");
      drag.label.className = "rank-drag-label";
      drag.label.setAttribute("aria-hidden", "true");
      drag.label.textContent = state.orderedSubjects[dragSourceIdx];
      document.body.append(drag.label);
    }
    drag.x = event.clientX;
    drag.y = event.clientY;
    preview();
    cancelAnimationFrame(drag.frame);
    drag.frame = requestAnimationFrame(scrollAtEdge);
  });
  list.addEventListener("pointerup", event => {
    if (event.pointerId !== drag?.id) return;
    drag.x = event.clientX;
    drag.y = event.clientY;
    finish(true);
  });
  for (const type of ["pointercancel", "lostpointercapture"]) {
    list.addEventListener(type, event => { if (event.pointerId === drag?.id) finish(); });
  }
  window.addEventListener("blur", () => finish());
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") finish();
  });
  list.addEventListener("keydown", event => {
    if (drag || !event.target.matches(".rank-row[tabindex]") || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    const from = Number(event.target.dataset.index);
    moveRank(from, from + (event.key === "ArrowUp" ? -1 : 1));
  });
}

function renderRankRows() {
  const listEl = $("rankList");
  const cfg = state.config || {};
  const offered = normalizeOfferedSubjects(cfg.offeredSubjects);
  // Strictly strip any unoffered subject (e.g. 0-class VA) before rendering
  state.orderedSubjects = normalizeOrderedSubjects(state.orderedSubjects, offered);
  const m = state.orderedSubjects.length;
  const expired = isDeadlinePassed(cfg.stage1Deadline);
  const { external3rd, external4th, pendingCombination } = currentChoices();
  const info = describePrimaryHighlight(external3rd, cfg, m, external4th, pendingCombination === "third");
  const helper = $("ext3Helper") || $("ext3Select").parentElement.querySelector(".field__helper");
  if (helper) {
    helper.textContent = info.hasExternal3rd
      ? `${info.primaryCount} in-school + 1 free block`
      : `${info.primaryCount} in-school electives`;
  }

  const tierBanner = $("rankTierBanner");
  if (tierBanner) {
    tierBanner.classList.toggle("rank-tier-banner--reduced", info.hasExternal3rd);
    $("rankTierPill").textContent = info.pillLabel;
    $("rankTierCaption").textContent = info.rankerCaption;
    $("rankTierCaption").hidden = !info.rankerCaption;
  }

  if ($("rankMoveHint")) $("rankMoveHint").hidden = expired;

  const gripSvg = `
    <span class="rank-row__grip" aria-hidden="true">
      <svg width="12" height="16" viewBox="0 0 12 16" fill="currentColor" aria-hidden="true">
        <circle cx="3.5" cy="3.5" r="1.2"></circle>
        <circle cx="8.5" cy="3.5" r="1.2"></circle>
        <circle cx="3.5" cy="8" r="1.2"></circle>
        <circle cx="8.5" cy="8" r="1.2"></circle>
        <circle cx="3.5" cy="12.5" r="1.2"></circle>
        <circle cx="8.5" cy="12.5" r="1.2"></circle>
      </svg>
    </span>`;

  const rowsHtml = [];
  state.orderedSubjects.forEach((subj, idx) => {
    const rankNum = idx + 1;
    const rowState = classifyRankRow(rankNum, info.primaryCount);
    const tierText = rankNum === 1 ? "1st choice" : info.tierLabel;
    const tierBadge = rowState.isPrimary
      ? `<span class="rank-row__tier">${escapeHtml(tierText)}</span>`
      : "";
    const startsBackups = info.hasReserve && rankNum === info.primaryCount + 1;
    const divider = startsBackups ? `
      <div id="backupSubjectsLabel" class="rank-divider" data-primary-count="${info.primaryCount}">
        <span>${escapeHtml(info.dividerLabel)}</span>
        ${info.dividerExtLabel ? `<span class="rank-divider__ext">${escapeHtml(info.dividerExtLabel)}</span>` : ""}
      </div>` : "";
    rowsHtml.push(`
      <li class="rank-row ${rowState.isPrimary ? "rank-row--primary" : "rank-row--reserve"}" data-index="${idx}" data-rank="${rankNum}" data-tier="${rowState.tier}" ${expired ? "" : 'tabindex="0" aria-keyshortcuts="ArrowUp ArrowDown"'} ${startsBackups ? 'aria-describedby="backupSubjectsLabel"' : ""}>
        ${divider}
        <div class="rank-row__lead">
          ${expired ? "" : gripSvg}
          <span class="rank-row__number">${rankOrdinal(rankNum)}</span>
        </div>
        <div class="rank-row__subject">
          <span>${escapeHtml(subj)}</span>
          ${tierBadge}
        </div>
      </li>
    `);
  });
  listEl.innerHTML = rowsHtml.join("");

  const check = validateRankOrder();
  const badge = $("rankValidityBadge");
  badge.hidden = check.valid;
  if (!check.valid) {
    badge.textContent = check.message;
  }
  $("btnSubmitStage1").disabled = !check.valid || expired || state.busy;

  updateChoiceStatus();
}

function setSaving(panel, busy) {
  state.busy = busy;
  if (busy) state.saveVersion++;
  $(panel).inert = busy;
  $(panel).setAttribute("aria-busy", String(busy));
  $("simBar").inert = busy;
  $("btnSignOut").disabled = busy;
}

async function handleSubmitStage1() {
  if (state.busy) return;
  clearAlert();
  const check = validateRankOrder();
  if (!check.valid) {
    showAlert("Invalid ranking", check.message);
    return;
  }
  const ext3 = normalizeExternalChoice($("ext3Select").value);
  const ext4 = normalizeExternalChoice($("ext4Select").value);
  if (state.config.phase) {
    const combination = $("electiveCombination")?.value;
    if (!combination || Boolean(ext3) !== (combination === "third") || Boolean(ext4) !== (combination === "fourth")) {
      showAlert("Check your electives", "Select the external subject for your chosen combination, or choose three school electives.");
      return;
    }
  }
  if (ext3 && ext4 && ext3.toLowerCase() === ext4.toLowerCase()) {
    showAlert("Duplicate external elective", `You cannot select ${ext3} as both your External 3rd and External 4th elective.`);
    return;
  }
  const s1ConsentCheck = $("s1ParentDiscussedCheck");
  if (!s1ConsentCheck || !s1ConsentCheck.checked) {
    setConsentError(
      "s1",
      "Confirm that you have discussed your choices with your parent or guardian before submitting."
    );
    if (s1ConsentCheck) s1ConsentCheck.focus();
    return;
  }
  setConsentError("s1", "");
  const mathModule =
    state.config.askMathModule === false || $("mathModuleField").hidden
      ? ""
      : normalizeMathChoice($("mathModuleSelect").value.trim());

  setSaving("stage1Panel", true);
  const btn = $("btnSubmitStage1");
  const prevText = btn.textContent;
  btn.disabled = true;
  btn.textContent = "Saving…";

  try {
    const amending = state.config.phase === "amendment";
    const isUpdate = Boolean(state.submission) && (!amending || state.amended);
    if (state.mode === "local") {
      const resp = await apiJson("/api/student-portal/submit-stage1", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          phase: state.config.phase,
          schoolYear: state.config.schoolYear,
          email: state.student.email,
          ranks: check.ranks,
          mathModule,
          external3rd: ext3,
          external4th: ext4,
          parentDiscussed: true,
        }),
      });
      state.submission = resp.submission;
      state.submissionRawSubmittedAt = resp.submission.submittedAt;
    } else {
      const { db, fsMod } = state.fb;
      const { doc, writeBatch, collection, getDoc, serverTimestamp } = fsMod;
      const sid = state.student.studentId;
      const email = state.authUser.email;

      const payload = {
        studentId: sid,
        email,
        ranks: check.ranks,
        mathModule,
        external3rd: ext3,
        external4th: ext4,
        parentDiscussed: true,
        submittedAt: isUpdate && state.submissionRawSubmittedAt ? state.submissionRawSubmittedAt : serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      const ref = doc(db, recordPath(state.config, amending ? "amendments" : "submissions"), sid);
      const batch = writeBatch(db);
      batch.set(ref, payload);

      const primaryCount = getPrimaryChoiceCount(ext3, state.config, state.orderedSubjects.length);
      const topChoices = state.orderedSubjects.slice(0, primaryCount).join(", ");
      const summary =
        `Top ${primaryCount} in-school: ${topChoices}` +
        (ext3 ? ` | Ext3: ${ext3}` : "") +
        (ext4 ? ` | Ext4: ${ext4}` : "");
      batch.set(doc(collection(db, "auditLogs")), {
        studentId: sid,
        email,
        action: isUpdate ? "stage1_update" : "stage1_submit",
        stage: state.config.phase || "stage1_open",
        summary: summary.slice(0, 400),
        createdAt: serverTimestamp(),
      });

      await batch.commit();
      const fresh = await getDoc(ref);
      state.submission = fresh.exists() ? fresh.data() : { ...payload, submittedAt: new Date(), updatedAt: new Date() };
      state.submissionRawSubmittedAt = state.submission.submittedAt;
    }

    state.stage1Dirty = false;
    state.stage1OptionsDirty = false;
    state.amended = amending;
    persistCurrentDraft();
    renderStage1Ranker();
    showInView($("s1ReceiptBanner"));
  } catch (err) {
    showAlert("Could not save choices", err.message || String(err));
    btn.textContent = prevText;
  } finally {
    setSaving("stage1Panel", false);
    renderRankRows();
  }
}

function getConfiguredMathCap(cfg, key) {
  if (!cfg || cfg[key] === undefined || cfg[key] === null || cfg[key] === "") return 36;
  const n = Number(cfg[key]);
  if (!Number.isFinite(n) || n < 0) return 36;
  return Math.floor(n);
}

function normalizeMathChoice(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  const compact = s.replace(/\s+/g, "").toUpperCase();
  if (compact === "M1" || compact === "M2" || compact === "M1>M2" || compact === "M2>M1") return compact;
  const low = s.toLowerCase();
  if (low === "neither" || low === "none" || low === "core" || low === "core mathematics" || low === "compulsory only") return "";
  if (low === "prefer m1") return "M1>M2";
  if (low === "prefer m2") return "M2>M1";
  return "";
}

function normalizeAssignedMathModule(raw) {
  const compact = String(raw || "").trim().replace(/\s+/g, "").toUpperCase();
  if (compact === "M1" || compact === "M2") return compact;
  return "";
}

function formatMathChoiceLabel(choice) {
  const c = normalizeMathChoice(choice);
  if (c === "M1") return "M1 only";
  if (c === "M2") return "M2 only";
  if (c === "M1>M2") return "1st: M1, backup: M2";
  if (c === "M2>M1") return "1st: M2, backup: M1";
  return "Core Mathematics";
}

function formatMathModuleLabel(mod) {
  const m = normalizeAssignedMathModule(mod);
  return m || "Core Mathematics";
}

function formatMathAppealLabel(mathAppeal, r1Mod) {
  const cur = normalizeAssignedMathModule(r1Mod);
  if (mathAppeal === "add_m1") return "Add M1";
  if (mathAppeal === "add_m2") return "Add M2";
  if (mathAppeal === "add_m1_b2") return "Add M1 (backup: M2)";
  if (mathAppeal === "add_m2_b1") return "Add M2 (backup: M1)";
  if (mathAppeal === "drop") return cur ? `Drop ${cur}` : "Drop module";
  if (mathAppeal === "switch_m1_m2") return "Switch M1 to M2";
  if (mathAppeal === "switch_m2_m1") return "Switch M2 to M1";
  return "";
}

function buildStage1MathOptions(cfg) {
  const m1Open = getConfiguredMathCap(cfg, "m1Cap") > 0;
  const m2Open = getConfiguredMathCap(cfg, "m2Cap") > 0;
  const opts = [{ value: "", label: "Do not join (Core Mathematics only)" }];
  if (m1Open) opts.push({ value: "M1", label: "M1 only" });
  if (m2Open) opts.push({ value: "M2", label: "M2 only" });
  if (m1Open && m2Open) {
    opts.push({ value: "M1>M2", label: "1st: M1, backup: M2" });
    opts.push({ value: "M2>M1", label: "1st: M2, backup: M1" });
  }
  return opts;
}

function buildStage2MathAppealOptions(cfg, r1Mod) {
  const cur = normalizeAssignedMathModule(r1Mod);
  const m1Open = getConfiguredMathCap(cfg, "m1Cap") > 0;
  const m2Open = getConfiguredMathCap(cfg, "m2Cap") > 0;
  const opts = [{ value: "", label: "No change" }];
  if (cur === "M1") {
    if (m2Open) opts.push({ value: "switch_m1_m2", label: "Switch M1 to M2" });
    opts.push({ value: "drop", label: "Drop M1" });
  } else if (cur === "M2") {
    if (m1Open) opts.push({ value: "switch_m2_m1", label: "Switch M2 to M1" });
    opts.push({ value: "drop", label: "Drop M2" });
  } else {
    if (m1Open) opts.push({ value: "add_m1", label: "Add M1" });
    if (m2Open) opts.push({ value: "add_m2", label: "Add M2" });
    if (m1Open && m2Open) {
      opts.push({ value: "add_m1_b2", label: "Add M1 (backup: M2)" });
      opts.push({ value: "add_m2_b1", label: "Add M2 (backup: M1)" });
    }
  }
  return opts;
}

// ---------------------------------------------------------------------------
// Results & Timetable Display (Round 1 & Final)
// ---------------------------------------------------------------------------

function isExternalSlot(slot) {
  if (!slot) return false;
  if (slot.isExternal) return true;
  const low = String(slot.subject || "").trim().toLowerCase();
  return low.startsWith("free") || low === "external" || low.includes("(external)");
}

function renderSlotTiles(containerEl, assignments, compareMap = null, mathTile = null) {
  const list = Array.isArray(assignments) ? assignments : [];
  const cards = list.map((slot) => {
      const blk = slot.block || "";
      const subj = slot.subject || "";
      const isExt = isExternalSlot(slot);
      let changedNote = "";
      let isChanged = false;
      if (compareMap && compareMap.has(blk)) {
        const prevSubj = compareMap.get(blk);
        if (prevSubj !== subj) {
          isChanged = true;
          changedNote = `Was ${prevSubj}`;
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
            <span>${escapeHtml(blk)}</span>
            ${isExt ? `<span class="pill">External</span>` : ""}
            ${isChanged ? `<span class="pill pill--accent">Updated</span>` : ""}
          </div>
          <div class="slot-tile__subject">${escapeHtml(subj)}</div>
          ${changedNote ? `<div class="slot-tile__note">${escapeHtml(changedNote)}</div>` : ""}
        </div>
      `;
    });
  if (mathTile && mathTile.show) {
    const curLabel = formatMathModuleLabel(mathTile.module);
    const prevLabel = mathTile.compareModule !== undefined ? formatMathModuleLabel(mathTile.compareModule) : curLabel;
    const isChanged = mathTile.compareModule !== undefined && prevLabel !== curLabel;
    const isCore = !normalizeAssignedMathModule(mathTile.module);
    const cls = [
      "slot-tile",
      isCore ? "slot-tile--free" : "",
      isChanged ? "slot-tile--changed" : "",
    ]
      .filter(Boolean)
      .join(" ");
    cards.push(`
      <div class="${cls}">
        <div class="slot-tile__block">
          <span>Mathematics module</span>
          ${isChanged ? `<span class="pill pill--accent">Updated</span>` : ""}
        </div>
        <div class="slot-tile__subject">${escapeHtml(curLabel)}</div>
        ${isChanged ? `<div class="slot-tile__note">Was ${escapeHtml(prevLabel)}</div>` : ""}
      </div>
    `);
  }
  containerEl.innerHTML = cards.join("");
}

function renderResultsPanel(stage) {
  const res = state.result;
  const isFinal = stage === "final_published";

  $("resultsHeading").textContent = isFinal ? "Final timetable" : "Round 1 timetable";
  if (state.config.phase && !isFinal) {
    $("resultsHeading").textContent = ["allocated", "form_c"].includes(state.config.phase) ? "July allocation" : "Mock timetable";
  }
  $("resultsHeading").classList.toggle("visually-hidden", !state.config.phase && stage !== "stage2_open");

  if (!res || (!Array.isArray(res.round1Assignments) && !Array.isArray(res.finalAssignments))) {
    $("resultMissingNote").hidden = false;
    $("finalOutcomeBanner").hidden = true;
    $("finalSlotsWrap").hidden = true;
    $("round1SlotsWrap").hidden = true;
    $("resultPublishedAt").textContent = "";
    return;
  }

  $("resultMissingNote").hidden = true;
  $("resultPublishedAt").textContent = res.publishedAt ? `Published ${formatTimeShort(res.publishedAt)}` : "";
  $("resultPublishedAt").title = res.publishedAt ? `Published ${formatDateTime(res.publishedAt)}` : "";

  const r1List = Array.isArray(res.round1Assignments) ? res.round1Assignments : [];
  const finalList = Array.isArray(res.finalAssignments) ? res.finalAssignments : null;
  const cfg = state.config || {};
  const r1MathMod = normalizeAssignedMathModule(res.round1MathModule);
  const finMathMod = normalizeAssignedMathModule(
    res.finalMathModule !== undefined && res.finalMathModule !== null ? res.finalMathModule : res.round1MathModule
  );
  const showMathTile =
    cfg.askMathModule !== false ||
    Boolean(r1MathMod) ||
    Boolean(finMathMod) ||
    "round1MathModule" in res ||
    "finalMathModule" in res;

  if (isFinal && finalList && finalList.length > 0) {
    const r1Map = new Map(r1List.map((a) => [a.block, a.subject]));
    renderSlotTiles($("finalSlotsGrid"), finalList, r1Map, {
      show: showMathTile,
      module: finMathMod,
      compareModule: r1MathMod,
    });
    $("finalSlotsWrap").hidden = false;

    const status = String(res.appealStatus || "").trim();
    const sl = status.toLowerCase();
    if (status && sl !== "no appeal" && sl !== "confirmed") {
      let pillCls = "pill pill--accent";
      if (sl.includes("granted")) pillCls = "pill pill--success";
      else if (sl.includes("swapped")) pillCls = "pill pill--swap";
      else if (sl.includes("declined")) pillCls = "pill pill--error";

      const pillEl = $("finalAppealStatusPill");
      pillEl.textContent = status;
      pillEl.className = pillCls;
      $("finalOutcomeTitle").textContent = "";
      $("finalOutcomeTitle").hidden = true;
      $("finalAppealExplanation").textContent = res.appealExplanation || "";
      $("finalOutcomeBanner").hidden = false;
    } else {
      $("finalOutcomeBanner").hidden = true;
    }

    const hasSlotDiff = r1List.some((a) => {
      const fSlot = finalList.find((f) => f.block === a.block);
      return fSlot && fSlot.subject !== a.subject;
    });
    const hasMathDiff = showMathTile && r1MathMod !== finMathMod;
    if (r1List.length > 0 && (hasSlotDiff || hasMathDiff)) {
      $("round1SlotsHeading").textContent = state.config.phase ? "July allocation" : "Round 1";
      $("round1SlotsHeading").hidden = false;
      renderSlotTiles($("round1SlotsGrid"), r1List, null, {
        show: showMathTile,
        module: r1MathMod,
      });
      $("round1SlotsWrap").hidden = false;
    } else {
      $("round1SlotsWrap").hidden = true;
    }
  } else {
    $("finalOutcomeBanner").hidden = true;
    $("finalSlotsWrap").hidden = true;
    $("round1SlotsHeading").hidden = true;
    renderSlotTiles($("round1SlotsGrid"), r1List, null, {
      show: showMathTile,
      module: r1MathMod,
    });
    $("round1SlotsWrap").hidden = r1List.length === 0;
  }

  const extLabel = String(res.round1ExternalLabel || "").trim();
  if (extLabel) {
    $("round1ExternalNote").textContent = `External: ${extLabel}`;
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
    .filter((a) => !isExternalSlot(a))
    .map((a) => a.subject);
}

function studentHasFreeBlock() {
  if (!state.result) return false;
  if (state.result.round1FreeBlock) return true;
  const r1 = state.result.round1Assignments || [];
  return r1.some((a) => isExternalSlot(a));
}

function formatAppealToken(tok) {
  if (tok === DROP_NONE) return "None (add 3rd subject)";
  if (tok === ADD_EXTERNAL_3RD) return "External 3rd (free block)";
  return tok || "—";
}

function renderAppealPanel() {
  const cfg = state.config || {};
  const expired = isDeadlinePassed(cfg.stage2Deadline);
  const held = getRound1InSchoolSubjects();
  const hasFree = studentHasFreeBlock();
  const addOptionsMeta = getAppealAddOptions(cfg.offeredSubjects, held, hasFree);
  const otherOffered = addOptionsMeta.subjects;
  const noResult = !state.result || (held.length === 0 && !hasFree);

  $("withdrawConfirmBox").hidden = true;

  // Populate Drop dropdown strictly from actual Round 1 subjects (+ None if free block)
  const dropOpts = [`<option value="">No elective change</option>`];
  held.forEach((s) => {
    dropOpts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  if (hasFree) {
    dropOpts.push(`<option value="${DROP_NONE}">None (add 3rd subject)</option>`);
  }
  $("appealDropSelect").innerHTML = dropOpts.join("");

  // Populate Add dropdown from other offered subjects (+ External 3rd if full load)
  const addOpts = [`<option value="">No elective change</option>`];
  otherOffered.forEach((s) => {
    addOpts.push(`<option value="${escapeHtml(s)}">${escapeHtml(s)}</option>`);
  });
  if (!hasFree && !(cfg.phase && state.submission?.external4th)) {
    addOpts.push(`<option value="${ADD_EXTERNAL_3RD}">External 3rd (free block)</option>`);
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

  // Mathematics module appeal selector tailored to Round 1 assigned module & module caps
  const r1MathMod = normalizeAssignedMathModule(state.result && state.result.round1MathModule);
  const mathAppealOpts = buildStage2MathAppealOptions(cfg, r1MathMod);
  const showMathAppeal = cfg.askMathModule !== false && mathAppealOpts.length > 1;
  const appealMathField = $("appealMathField");
  const appealMathSel = $("appealMathSelect");
  if (appealMathField) appealMathField.hidden = !showMathAppeal;
  if (appealMathSel) {
    appealMathSel.innerHTML = mathAppealOpts
      .map((o) => `<option value="${escapeHtml(o.value)}">${escapeHtml(o.label)}</option>`)
      .join("");
  }

  const ap = state.appeal;
  const badge = $("appealStatusBadge");
  const receiptPill = $("appealReceiptBanner").querySelector(".pill");
  if (receiptPill) receiptPill.textContent = "Submitted";
  if (ap) {
    const setIfValidOption = (id, val) => {
      const el = $(id);
      if (!el) return;
      const target = val || "";
      el.value = target && Array.from(el.options).some((o) => o.value === target) ? target : "";
    };
    setIfValidOption("appealDropSelect", ap.dropSubject);
    setIfValidOption("appealAddSelect", ap.addSubject);
    setIfValidOption("appealBackupSelect", ap.backupAdd);
    setIfValidOption("appealDrop2Select", ap.dropSubject2);
    setIfValidOption("appealAdd2Select", ap.addSubject2);
    setIfValidOption("appealMathSelect", ap.mathAppeal);
    $("appealNoteInput").value = ap.note || "";
    $("appealPair2Disclosure").open = Boolean(ap.dropSubject2 && ap.addSubject2);

    const receiptParts = [];
    if (ap.dropSubject && ap.addSubject) {
      const pair1 = `${formatAppealToken(ap.dropSubject)} to ${formatAppealToken(ap.addSubject)}`;
      const bak = ap.backupAdd ? ` (backup: ${ap.backupAdd})` : "";
      const pair2 = ap.dropSubject2 && ap.addSubject2 ? `; ${ap.dropSubject2} to ${ap.addSubject2}` : "";
      receiptParts.push(`${pair1}${bak}${pair2}`);
    }
    if (ap.mathAppeal) {
      receiptParts.push(`Math: ${formatMathAppealLabel(ap.mathAppeal, r1MathMod)}`);
    }
    $("appealReceiptSummary").textContent = receiptParts.join("; ");
    const ts = ap.updatedAt || ap.submittedAt;
    $("appealReceiptMeta").textContent = ts ? `Saved ${formatTimeShort(ts)}` : "";
    $("appealReceiptMeta").title = ts ? formatDateTime(ts) : "";
    $("appealReceiptBanner").hidden = false;

    badge.hidden = true;
    $("btnSubmitAppeal").textContent = "Update appeal";
  } else {
    if (appealMathSel) appealMathSel.value = "";
    $("appealNoteInput").value = "";
    $("appealPair2Disclosure").open = false;
    $("appealReceiptBanner").hidden = true;
    badge.hidden = true;
    $("btnSubmitAppeal").textContent = "Submit appeal";
  }

  updateAppealNoteCounter();
  setAppealNoteError("");

  const locked = expired || noResult;
  const s2ConsentCheck = $("s2ParentDiscussedCheck");
  if (s2ConsentCheck) {
    s2ConsentCheck.checked = Boolean(ap && ap.parentDiscussed === true);
    s2ConsentCheck.disabled = locked;
    setConsentError("s2", "");
  }
  [
    "appealDropSelect",
    "appealAddSelect",
    "appealBackupSelect",
    "appealDrop2Select",
    "appealAdd2Select",
    "appealMathSelect",
    "appealNoteInput",
    "btnSubmitAppeal",
    "btnWithdrawAppeal",
  ].forEach((id) => {
    const el = $(id);
    if (el) el.disabled = locked;
  });

  if (noResult) {
    $("appealValidationHint").textContent = "Timetable not published yet.";
  } else if (expired) {
    $("appealValidationHint").textContent = "Deadline passed.";
  } else {
    $("appealValidationHint").textContent = "";
  }
}

function setAppealNoteError(message) {
  const input = $("appealNoteInput");
  const errEl = $("appealNoteError");
  const hasErr = Boolean(message);
  if (input) {
    input.classList.toggle("is-invalid", hasErr);
    if (hasErr) {
      input.setAttribute("aria-invalid", "true");
    } else {
      input.removeAttribute("aria-invalid");
    }
  }
  if (errEl) {
    errEl.textContent = hasErr ? message : "";
    errEl.hidden = !hasErr;
  }
}

function updateAppealNoteCounter() {
  const raw = ($("appealNoteInput").value || "");
  $("appealNoteCounter").textContent = `${raw.length} / 300`;
  if (raw.trim().length > 0 && raw.trim().length <= 300) {
    setAppealNoteError("");
  }
}

async function handleSubmitAppeal(event) {
  event.preventDefault();
  if (state.busy) return;
  clearAlert();

  const dropSubject = $("appealDropSelect").value.trim();
  const addSubject = $("appealAddSelect").value.trim();
  const backupAdd = $("appealBackupSelect").value.trim() || null;
  const dropSubject2 = $("appealDrop2Select").value.trim() || null;
  const addSubject2 = $("appealAdd2Select").value.trim() || null;
  const mathAppeal =
    $("appealMathField") && !$("appealMathField").hidden && $("appealMathSelect")
      ? $("appealMathSelect").value.trim()
      : "";
  const note = $("appealNoteInput").value.trim();
  const hasElective = Boolean(dropSubject || addSubject);

  if ((dropSubject && !addSubject) || (!dropSubject && addSubject)) {
    showAlert("Incomplete appeal", "Select both a Drop subject and an Add subject, or leave both as no elective change.");
    return;
  }
  if (!hasElective && !mathAppeal) {
    showAlert("Incomplete appeal", "Select an elective Drop and Add pair or a Mathematics module change.");
    return;
  }
  if (hasElective) {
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
    const offeredSet = new Set(normalizeOfferedSubjects(state.config && state.config.offeredSubjects));
    if (offeredSet.size > 0) {
      if (addSubject !== ADD_EXTERNAL_3RD && !offeredSet.has(addSubject)) {
        showAlert("Subject unavailable", `${addSubject} is not currently offered.`);
        return;
      }
      if (backupAdd && !offeredSet.has(backupAdd)) {
        showAlert("Subject unavailable", `${backupAdd} is not currently offered.`);
        return;
      }
      if (addSubject2 && addSubject2 !== ADD_EXTERNAL_3RD && !offeredSet.has(addSubject2)) {
        showAlert("Subject unavailable", `${addSubject2} is not currently offered.`);
        return;
      }
    }
  } else if (backupAdd || dropSubject2 || addSubject2) {
    showAlert("Incomplete appeal", "Backup Add and 2nd change require a primary Drop and Add pair.");
    return;
  }
  if (!note) {
    setAppealNoteError("Enter a justification for your appeal before submitting.");
    $("appealNoteInput").focus();
    return;
  }
  if (note.length > 300) {
    setAppealNoteError("Justification must be 300 characters or fewer.");
    $("appealNoteInput").focus();
    return;
  }
  setAppealNoteError("");
  const s2ConsentCheck = $("s2ParentDiscussedCheck");
  if (!s2ConsentCheck || !s2ConsentCheck.checked) {
    setConsentError(
      "s2",
      "Confirm that you have discussed this appeal with your parent or guardian before submitting."
    );
    if (s2ConsentCheck) s2ConsentCheck.focus();
    return;
  }
  setConsentError("s2", "");

  setSaving("appealPanel", true);
  const btn = $("btnSubmitAppeal");
  const previousText = btn.textContent;
  let committed = false;
  btn.disabled = true;
  btn.textContent = "Saving…";

  try {
    const isUpdate = Boolean(state.appeal);
    const r1MathMod = normalizeAssignedMathModule(state.result && state.result.round1MathModule);
    if (state.mode === "local") {
      const resp = await apiJson("/api/student-portal/submit-appeal", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          phase: state.config.phase,
          schoolYear: state.config.schoolYear,
          email: state.student.email,
          dropSubject,
          addSubject,
          backupAdd,
          dropSubject2,
          addSubject2,
          mathAppeal,
          note,
          parentDiscussed: true,
        }),
      });
      state.appeal = resp.appeal;
      state.appealRawSubmittedAt = resp.appeal.submittedAt;
    } else {
      const { db, fsMod } = state.fb;
      const { doc, writeBatch, collection, getDoc, serverTimestamp } = fsMod;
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
        mathAppeal,
        note,
        parentDiscussed: true,
        submittedAt: isUpdate && state.appealRawSubmittedAt ? state.appealRawSubmittedAt : serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      const batch = writeBatch(db);
      const appealRef = doc(db, recordPath(state.config, "appeals"), sid);
      batch.set(appealRef, payload);

      const summaryParts = [];
      if (hasElective) {
        summaryParts.push(
          `${dropSubject} to ${addSubject}` +
            (backupAdd ? ` (backup: ${backupAdd})` : "") +
            (dropSubject2 && addSubject2 ? `; ${dropSubject2} to ${addSubject2}` : "")
        );
      }
      if (mathAppeal) {
        summaryParts.push(`Math: ${formatMathAppealLabel(mathAppeal, r1MathMod)}`);
      }
      const summary = summaryParts.join(" | ");
      batch.set(doc(collection(db, "auditLogs")), {
        studentId: sid,
        email,
        action: isUpdate ? "stage2_update" : "stage2_submit",
        stage: state.config.phase || "stage2_open",
        summary: summary.slice(0, 400),
        createdAt: serverTimestamp(),
      });

      await batch.commit();
      committed = true;
      const fresh = await getDoc(appealRef);
      if (!fresh.exists()) throw new Error("Receipt unavailable.");
      state.appeal = fresh.data();
      state.appealRawSubmittedAt = state.appeal.submittedAt;
    }

    renderAppealPanel();
  } catch (err) {
    // Keep the current form intact on failure, including cleared selections.
    btn.textContent = previousText;
    btn.disabled = committed || isDeadlinePassed(state.config?.stage2Deadline);
    if (committed) {
      showAlert("Appeal saved, receipt unavailable", "Reload to check your saved appeal before editing again.");
    } else {
      showAlert("Could not submit appeal", err.message || String(err));
    }
  } finally {
    setSaving("appealPanel", false);
  }
}

async function handleWithdrawAppeal() {
  if (state.busy) return;
  clearAlert();
  setSaving("appealPanel", true);
  $("btnConfirmWithdraw").disabled = true;
  try {
    if (state.mode === "local") {
      await apiJson("/api/student-portal/withdraw-appeal", {
        method: "POST",
        body: JSON.stringify({
          student_id: state.student.studentId,
          phase: state.config.phase,
          schoolYear: state.config.schoolYear,
          email: state.student.email,
        }),
      });
    } else {
      const { db, fsMod } = state.fb;
      const { doc, writeBatch, collection, serverTimestamp } = fsMod;
      const sid = state.student.studentId;
      const batch = writeBatch(db);
      batch.delete(doc(db, recordPath(state.config, "appeals"), sid));
      batch.set(doc(collection(db, "auditLogs")), {
        studentId: sid,
        email: state.authUser.email,
        action: "stage2_withdraw",
        stage: state.config.phase || "stage2_open",
        summary: "Withdrew Stage 2 drop/add appeal.",
        createdAt: serverTimestamp(),
      });
      await batch.commit();
    }
    state.appeal = null;
    state.appealRawSubmittedAt = null;
    renderAppealPanel();
  } catch (err) {
    showAlert("Could not withdraw appeal", err.message || String(err));
  } finally {
    setSaving("appealPanel", false);
    $("btnConfirmWithdraw").disabled = false;
  }
}

// ---------------------------------------------------------------------------
// Read-Only Stage 1 Receipt
// ---------------------------------------------------------------------------

function renderReadonlyStage1Receipt(stage) {
  const disc = $("readonlyS1Disclosure");
  const sub = state.submission;
  const offered = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
  const draft = state.student ? readLocalDraft(state.student.studentId) : null;
  const decoded = sub
    ? decodeSubmissionOrder(sub, offered, draft ? draft.offeredSubjects : state.lastOfferedSubjects)
    : null;
  if (stage === "stage1_open" || !sub || !decoded || decoded.length === 0) {
    disc.hidden = true;
    return;
  }
  const ts = sub.updatedAt || sub.submittedAt;
  $("readonlyS1Timestamp").textContent = ts ? `Saved ${formatTimeShort(ts)}` : "";
  $("readonlyS1Timestamp").title = ts ? formatDateTime(ts) : "";

  const ext3 = normalizeExternalChoice(sub.external3rd);
  const ext4 = normalizeExternalChoice(sub.external4th);
  const info = describePrimaryHighlight(ext3, state.config, decoded.length, ext4);

  const tags = [`<span class="pill pill--accent">${escapeHtml(info.pillLabel)}</span>`];
  const normMathSub = normalizeMathChoice(sub.mathModule);
  if (normMathSub) tags.push(`<span class="pill">Math: ${escapeHtml(formatMathChoiceLabel(normMathSub))}</span>`);
  if (ext3) tags.push(`<span class="pill pill--accent">External 3rd: ${escapeHtml(ext3)}</span>`);
  if (ext4) tags.push(`<span class="pill">External 4th: ${escapeHtml(ext4)}</span>`);
  if (sub.parentDiscussed === true) tags.push(`<span class="pill pill--success">Parent agreed</span>`);
  $("readonlyS1Meta").innerHTML = tags.join("");

  const ordered = decoded.map((subj, idx) => ({ subj, rank: idx + 1 }));
  $("readonlyS1List").innerHTML = ordered
    .map((x) => {
      const rowState = classifyRankRow(x.rank, info.primaryCount);
      return `<li class="readonly-ranks__item--${rowState.tier}"><span class="mono-meta">${escapeHtml(rankOrdinal(x.rank))}</span> ${escapeHtml(x.subj)}</li>`;
    })
    .join("");
  disc.open = stage === "closed";
  disc.hidden = false;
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
  clearStudentDraft();
  if (state.countdownTimer) {
    window.clearInterval(state.countdownTimer);
    state.countdownTimer = null;
  }
  state.student = null;
  state.submission = null;
  state.result = null;
  state.appeal = null;
  state.orderedSubjects = [];
  state.stage1Dirty = false;
  state.stage1OptionsDirty = false;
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
  wireRankMovement();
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
      const resp = await apiJson("/api/student-portal/stage", {
        method: "POST",
        body: JSON.stringify({ stage }),
      });
      if (resp && resp.config) {
        state.config = resp.config;
      }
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

  function updateOptionsDirty() {
    if ($("s1DraftNotice")) $("s1DraftNotice").hidden = true;
    state.stage1OptionsDirty = optionsChanged(currentChoices()) ||
      $("s1ParentDiscussedCheck").checked !== Boolean(state.submission?.parentDiscussed);
    persistCurrentDraft();
    updateChoiceStatus();
  }
  $("electiveCombination")?.addEventListener("change", event => {
    const choice = event.target.value;
    for (const [id, value] of [["ext3Select", "third"], ["ext4Select", "fourth"]]) {
      const el = $(id);
      el.parentElement.hidden = choice !== value;
      if (el.parentElement.hidden) el.value = "";
    }
    updateOptionsDirty();
    renderRankRows();
  });
  $("mathModuleSelect").addEventListener("change", updateOptionsDirty);

  $("ext3Select").addEventListener("change", () => {
    const v = normalizeExternalChoice($("ext3Select").value);
    if (v && normalizeExternalChoice($("ext4Select").value).toLowerCase() === v.toLowerCase()) {
      $("ext4Select").value = "";
    }
    updateOptionsDirty();
    renderRankRows();
  });
  $("ext4Select").addEventListener("change", () => {
    const v = normalizeExternalChoice($("ext4Select").value);
    if (v && normalizeExternalChoice($("ext3Select").value).toLowerCase() === v.toLowerCase()) {
      $("ext3Select").value = "";
    }
    updateOptionsDirty();
    renderRankRows();
  });

  $("btnResetDefaultOrder").addEventListener("click", () => {
    if ($("s1DraftNotice")) $("s1DraftNotice").hidden = true;
    state.orderedSubjects = normalizeOfferedSubjects(state.config && state.config.offeredSubjects);
    const savedOrder = decodeSubmissionOrder(state.submission, state.orderedSubjects) || state.orderedSubjects;
    state.stage1Dirty = state.orderedSubjects.some((subject, i) => savedOrder[i] !== subject);
    persistCurrentDraft();
    renderRankRows();
  });
  $("btnSubmitStage1").addEventListener("click", handleSubmitStage1);
  $("s1ParentDiscussedCheck").addEventListener("change", () => {
    updateOptionsDirty();
    setConsentError("s1", "");
  });

  $("s2ParentDiscussedCheck").addEventListener("change", () => {
    setConsentError("s2", "");
  });

  $("appealNoteInput").addEventListener("input", updateAppealNoteCounter);
  $("appealForm").addEventListener("input", updateAppealDraftStatus);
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
  setupLiveRefresh();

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
  $("signInLead").innerHTML = `Use your <code>${escapeHtml(domainText)}</code> Google account.`;
  $("btnGoogleSignIn").querySelector("span").textContent = "Continue with Google";

  try {
    const { auth, authMod } = await initFirebaseSdk(cfg);
    await authMod.getRedirectResult(auth).catch(() => {});
    authMod.onAuthStateChanged(auth, async (user) => {
      state.authUser = user;
      if (!user) {
        clearStudentDraft();
        state.student = null;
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

if (typeof document !== "undefined" && typeof window !== "undefined") {
  boot();
}
