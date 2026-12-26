// Optional SDK and rules exercise, run by browser_workflow.cjs. The demo project
// and loopback guard are intentional. Never load a deployed portal configuration.
const assert = require("node:assert/strict");

module.exports = async function firestoreWorkflow(page, host, annualConfig) {
  assert.match(host, /^127\.0\.0\.1:\d{1,5}$/);
  const project = "demo-subject-allocator";
  const origin = "http://" + host;
  const base = origin + "/v1/projects/" + project + "/databases/(default)/documents/";
  const id = "qa" + Date.now();
  const email = "s" + id + "@wahyan.edu.hk";
  const api = page.request;
  const headers = { Authorization: "Bearer owner" }; // Firestore emulator fixture setup only
  const value = v => {
    if (v === null) return { nullValue: null };
    if (v instanceof Date) return { timestampValue: v.toISOString() };
    if (Array.isArray(v)) return { arrayValue: { values: v.map(value) } };
    if (typeof v === "object") return { mapValue: document(v) };
    if (typeof v === "boolean") return { booleanValue: v };
    if (typeof v === "number") return { integerValue: String(v) };
    return { stringValue: String(v) };
  };
  const document = data => ({
    fields: Object.fromEntries(Object.entries(data).map(([key, v]) => [key, value(v)])),
  });
  const write = async (path, data) => {
    const res = await api.patch(base + path, { headers, data: document(data), maxRedirects: 0 });
    assert.ok(res.ok(), await res.text());
  };
  const read = async path => {
    const res = await api.get(base + path, { headers, maxRedirects: 0 });
    if (res.status() === 404) return null;
    assert.ok(res.ok(), await res.text());
    return res.json();
  };
  await api.post("/api/student-portal/reset-sample", {
    data: { seed_sample: true, include_results: true, include_final: true },
  });
  const seed = await (await api.get("/api/student-portal/me?student_id=260001")).json();
  const configure = (stage, offeredSubjects = seed.config.offeredSubjects, stage1Deadline = null) =>
    write("config/public", {
      ...seed.config, stage, offeredSubjects, stage1Deadline, stage2Deadline: null,
    });
  const staff = "qa-teacher@example.invalid";
  await write("config/admins", { emails: [staff] });
  await configure("stage1_open");
  await write("students/" + id, { ...seed.student, studentId: id, email });
  await write("results/" + id, { ...seed.result, studentId: id });
  await page.addInitScript(projectId => {
    window.__FIREBASE_CONFIG__ = { projectId, apiKey: "demo", appId: "1:12345:web:demo" };
  }, project);
  await page.route(origin + "/**", route => route.continue());
  await page.route("https://www.gstatic.com/firebasejs/**", route => {
    const url = route.request().url();
    const module = body => route.fulfill({
      contentType: "application/javascript", headers: { "Access-Control-Allow-Origin": "*" }, body,
    });
    if (url.endsWith("/firebase-auth.js")) {
      return module(`export const getAuth = () => ({}), getRedirectResult = async () => null,
        onAuthStateChanged = (_, cb) => cb({email:"${email}", emailVerified:true});`);
    }
    if (url.endsWith("/firebase-firestore.js")) {
      // Use the portal's actual pinned SDK. Only substitute the connection
      // and synthetic identity, leaving the portal's reads and writes intact.
      const src = JSON.stringify(url + "?test-sdk");
      return module(`export * from ${src}; import * as sdk from ${src};
        import { initializeApp } from "./firebase-app.js";
        export function getFirestore(app) {
          if (app.options.projectId !== "${project}") throw Error("Expected the demo project");
          const db = sdk.getFirestore(app);
          sdk.connectFirestoreEmulator(db, "127.0.0.1", ${Number(host.split(":")[1])},
            {mockUserToken:{sub:"qa-student", email:"${email}", email_verified:true}});
          window.emulatorTest = { sdk, db, createApp: name => initializeApp(app.options, name) };
          return db;
        }`);
    }
    return route.continue();
  });
  const open = async selector => {
    await page.goto("/student?mode=firebase");
    await page.waitForSelector(selector);
  };
  const save = async (button, panel) => {
    await page.click(button);
    await page.waitForSelector(panel + ":not([inert])");
    assert.equal(await page.isVisible("#portalAlert"), false, await page.textContent("#portalAlert"));
  };
  await open("#stage1Panel");
  await page.selectOption("#mathModuleSelect", "M1");
  await page.selectOption("#ext3Select", "Music");
  await page.selectOption("#ext4Select", "ERS");
  await page.locator('.rank-row[data-index="0"]').dragTo(page.locator('.rank-row[data-index="1"]'));
  await open("#stage1Panel");
  assert.equal(await page.inputValue("#mathModuleSelect"), "M1");
  assert.equal(await page.inputValue("#ext4Select"), "ERS");
  assert.ok(!await page.isChecked("#s1ParentDiscussedCheck"));
  await page.check("#s1ParentDiscussedCheck");
  await save("#btnSubmitStage1", "#stage1Panel");
  const first = await read("submissions/" + id);
  assert.equal(first.fields.external3rd.stringValue, "Music");
  await page.selectOption("#mathModuleSelect", "M2");
  await save("#btnSubmitStage1", "#stage1Panel");
  const next = await read("submissions/" + id);
  assert.equal(next.fields.mathModule.stringValue, "M2");
  assert.equal(next.fields.submittedAt.timestampValue, first.fields.submittedAt.timestampValue);

  const submit = (n, overrides = {}, target = id) =>
    page.evaluate(async ({ n, overrides, target, email }) => {
      const { sdk, db } = window.emulatorTest;
      try {
        await sdk.setDoc(sdk.doc(db, "submissions", target), {
          studentId: target, email, ranks: Array.from({ length: n }, (_, i) => n - i),
          mathModule: "M1>M2", external3rd: "Music", external4th: "ERS", parentDiscussed: true,
          submittedAt: sdk.serverTimestamp(), updatedAt: sdk.serverTimestamp(), ...overrides,
        });
        return "ok";
      } catch (error) {
        if (/maximum of 1000 expressions/.test(error.message)) throw error;
        return error.code;
      }
    }, { n, target, email, overrides });
  for (let n = 1; n <= 20; n++) {
    await configure("stage1_open", Array.from({ length: n }, (_, i) => "Subject " + i));
    assert.equal(await submit(n), "ok", "Valid submission with " + n + " subjects");
  }
  const valid = Array.from({ length: 20 }, (_, i) => i + 1);
  const subjects = valid.map(i => "Subject " + i);
  await configure("stage1_open", subjects, new Date(Date.now() + 600000));
  assert.equal(await submit(20, { inSchoolBlocks: 3, clientNote: "Test submission" }), "ok");
  for (const last of [0, 19, 21, 19.5, "20", null]) {
    assert.equal(await submit(20, { ranks: [...valid.slice(0, -1), last] }), "permission-denied");
  }
  for (const override of [{ parentDiscussed: false }, { mathModule: "Other" }, { extra: 1 },
    { external3rd: "VA" }, { external4th: "VA" }]) {
    assert.equal(await submit(20, override), "permission-denied");
  }
  assert.equal(await submit(19), "permission-denied");
  assert.equal(await submit(20, {}, "other-student"), "permission-denied");
  await configure("stage1_open", subjects, new Date(Date.now() - 600000));
  assert.equal(await submit(20), "permission-denied");

  // Don't grant teachers access to student sessions. Use a separate emulator
  // client, with a synthetic staff address only in this demo project's roster.
  await configure("closed");
  assert.equal(await submit(9), "permission-denied");
  const teacherResults = await page.evaluate(async ({ host, staff, id, annualConfig }) => {
    const { sdk, db, createApp } = window.emulatorTest;
    const teacher = sdk.getFirestore(createApp("qa-teacher"));
    sdk.connectFirestoreEmulator(teacher, "127.0.0.1", Number(host.split(":")[1]), {
      mockUserToken: { sub: "qa-teacher", email: staff, email_verified: true },
    });
    const other = "history" + id;
    const attempt = async operation => {
      try {
        await operation();
        return "ok";
      } catch (error) {
        if (/maximum of 1000 expressions/.test(error.message)) throw error;
        return error.code;
      }
    };
    // Replay the actual desktop schedule with a teacher identity. Fixture writes
    // via the emulator owner bypass rules and cannot catch missing allowed fields.
    const dates = ["mockOpens", "stage1Deadline", "officialOpens", "officialDeadline", "appealOpens", "stage2Deadline"];
    for (const key of dates) annualConfig[key] = new Date(annualConfig[key]);
    const ref = sdk.doc(teacher, "config", "public");
    const saveConfig = patch => attempt(() => sdk.setDoc(ref, { ...annualConfig, ...patch }));
    const permissions = {
      desktop: await saveConfig({}),
      beforeMockPublication: await saveConfig({ announcementPhase: "form_b" }),
      mockResults: await saveConfig({ stage: "mock_results", announcementPhase: "mock_results" }),
      officialChoices: await saveConfig({ stage: "mock_results", announcementPhase: "form_b" }),
      allocation: await saveConfig({ stage: "allocated", announcementPhase: "allocated" }),
      confirmed: await saveConfig({ stage: "completed", announcementPhase: "completed" }),
      unknown: await saveConfig({ announcementPhase: "other" }),
      wrongType: await saveConfig({ announcementPhase: 42 }),
      unscheduled: await saveConfig({ mockOpens: null }),
      mismatched: await saveConfig({ stage: "completed", announcementPhase: "form_b" }),
      extraField: await saveConfig({ unexpected: true }),
      student: await attempt(() => sdk.setDoc(sdk.doc(db, "config", "public"), annualConfig)),
    };
    const saved = (await sdk.getDocFromServer(ref)).data();
    const sameDates = dates.every(key => saved[key]?.toMillis() === annualConfig[key].getTime());
    const legacy = { ...annualConfig };
    delete legacy.announcementPhase;
    permissions.legacy = await attempt(() => sdk.setDoc(ref, legacy));

    // Annual drafts are private to the committee. A stale write, a skipped
    // revision, or a partial commit must never damage the existing snapshot.
    const year = annualConfig.schoolYear;
    const head = (client, y = year) => sdk.doc(client, "guidelines", y);
    const history = client => sdk.collection(head(client), "versions");
    const revision = (client, n) => sdk.doc(history(client), String(n));
    const save = (client, version, patch = {}, pathYear = year, differentCopy = false) => attempt(() => {
      const batch = sdk.writeBatch(client);
      const data = { version, savedAt: sdk.serverTimestamp(), payload: JSON.stringify({ note: "Draft " + version }), ...patch };
      const current = head(client, pathYear);
      batch.set(current, data);
      batch.set(sdk.doc(current, "versions", String(version)), differentCopy ? { ...data, payload: "{}" } : data);
      return batch.commit();
    });
    const guides = {
      studentWrite: await save(db, 1),
      wrongYear: await save(teacher, 1, {}, "2026-2028"),
      first: await save(teacher, 1),
      studentHead: await attempt(() => sdk.getDocFromServer(head(db))),
      studentHistory: await attempt(() => sdk.getDocsFromServer(history(db))),
      studentRevision: await attempt(() => sdk.getDocFromServer(revision(db, 1))),
      editHistory: await attempt(() => sdk.updateDoc(revision(teacher, 1), { payload: "{}" })),
      deleteHistory: await attempt(() => sdk.deleteDoc(revision(teacher, 1))),
      deleteHead: await attempt(() => sdk.deleteDoc(head(teacher))),
      skipped: await save(teacher, 3),
      stale: await save(teacher, 1),
      oversized: await save(teacher, 2, { payload: "x".repeat(125001) }),
      backdated: await save(teacher, 2, { savedAt: new Date(0) }),
      invalidType: await save(teacher, 2, { payload: {} }),
      extraField: await save(teacher, 2, { marks: 99 }),
      mismatch: await save(teacher, 2, {}, year, true),
      headOnly: await attempt(() => sdk.setDoc(head(teacher), { version: 2, savedAt: sdk.serverTimestamp(), payload: "{}" })),
      versionOnly: await attempt(() => sdk.setDoc(revision(teacher, 2), { version: 2, savedAt: sdk.serverTimestamp(), payload: "{}" })),
      second: await save(teacher, 2),
      saved: (await sdk.getDocFromServer(head(teacher))).data().version,
      original: (await sdk.getDocFromServer(revision(teacher, 1))).data().payload,
      count: (await sdk.getDocsFromServer(history(teacher))).size,
    };
    const saveHistory = ranks => attempt(() => sdk.setDoc(sdk.doc(teacher, "submissions", other), {
      studentId: other, email: "s" + other + "@wahyan.edu.hk", ranks, submittedAt: sdk.serverTimestamp(),
    }));
    const results = [
      await saveHistory([2, 1, 3]),
      await saveHistory(Array.from({ length: 20 }, (_, i) => i + 1)),
      await saveHistory([2, 2, 1]),
      await attempt(() => sdk.getDoc(sdk.doc(db, "submissions", other))),
      await attempt(() => sdk.getDocs(sdk.collection(db, "submissions"))),
    ];
    await sdk.terminate(teacher);
    return { results, permissions, sameDates, savedPhase: saved.announcementPhase, guides };
  }, { host, staff, id, annualConfig });
  assert.deepEqual(teacherResults.permissions, {
    desktop: "ok", beforeMockPublication: "ok", mockResults: "ok", officialChoices: "ok",
    allocation: "ok", confirmed: "ok", legacy: "ok",
    unknown: "permission-denied", wrongType: "permission-denied", mismatched: "permission-denied",
    unscheduled: "permission-denied", extraField: "permission-denied", student: "permission-denied",
  });
  assert.equal(teacherResults.savedPhase, "completed");
  assert.ok(teacherResults.sameDates);
  const denied = "permission-denied";
  assert.deepEqual(teacherResults.guides, {
    studentWrite: denied, wrongYear: denied, first: "ok", studentHead: denied, studentHistory: denied,
    studentRevision: denied, editHistory: denied, deleteHistory: denied, deleteHead: denied, skipped: denied,
    stale: denied, oversized: denied, backdated: denied, invalidType: denied, extraField: denied,
    mismatch: denied, headOnly: denied, versionOnly: denied, second: "ok", saved: 2,
    original: JSON.stringify({ note: "Draft 1" }), count: 2,
  });
  console.log("Teacher-only guideline history and conflict protection passed.");
  assert.deepEqual(teacherResults.results, ["ok", "ok", "permission-denied", "permission-denied", "permission-denied"]);
  console.log("Teacher notice permissions, legacy settings and all six dates passed.");

  await configure("stage2_open");
  await open("#appealPanel");
  await page.selectOption("#appealDropSelect", { index: 1 });
  await page.selectOption("#appealAddSelect", { index: 1 });
  const note = "I need this subject for my planned studies at university.";
  await page.fill("#appealNoteInput", note);
  await page.check("#s2ParentDiscussedCheck");
  await configure("closed");
  await page.click("#btnSubmitAppeal");
  await page.waitForSelector("#portalAlert");
  assert.equal(await page.inputValue("#appealNoteInput"), note);
  assert.equal(await read("appeals/" + id), null);
  await page.click("#btnDismissPortalAlert");
  await configure("stage2_open");
  await save("#btnSubmitAppeal", "#appealPanel");
  const initial = await read("appeals/" + id);
  assert.equal(initial.fields.note.stringValue, note);
  await page.fill("#appealNoteInput", note + " I have discussed it at home.");
  await save("#btnSubmitAppeal", "#appealPanel");
  const edited = await read("appeals/" + id);
  assert.match(edited.fields.note.stringValue, /at home/);
  assert.equal(edited.fields.submittedAt.timestampValue, initial.fields.submittedAt.timestampValue);
  await page.click("#btnWithdrawAppeal");
  await save("#btnConfirmWithdraw", "#appealPanel");
  assert.equal(await read("appeals/" + id), null);
  const logs = (await read("auditLogs?pageSize=1000")).documents
    .filter(d => d.fields.studentId.stringValue === id).map(d => d.fields.action.stringValue).sort();
  assert.deepEqual(logs, ["stage1_submit", "stage1_update", "stage2_submit", "stage2_update", "stage2_withdraw"]);
  // Mock and official choices share the roster but have independent opening times.
  const prefix = "selection/" + seed.config.schoolYear + "/";
  const readForm = form => read(prefix + form + "/" + id);
  const schedule = (stage, may = false, expired = false, upcoming = false) => {
    const at = minutes => new Date(Date.now() + minutes * 60000);
    return write("config/public", {
      ...seed.config, stage, mockOpens: at(upcoming && stage === "form_a" ? 5 : -60), stage1Deadline: at(may ? -35 : 10),
      external4thOptions: ["VA", "Music", "ERS", "PE"], // Previous year's settings
      officialOpens: at(may ? -15 : 20), officialDeadline: at(expired ? -5 : 30), stage2Deadline: at(60),
      ...(stage === "allocated" ? { appealOpens: at(upcoming ? 10 : -2) } : {}),
    });
  };
  await schedule("form_a");
  await open("#stage1Panel");
  assert.match(await page.innerText("#stageBannerTitle"), /Mock choices/);
  assert.ok(await page.isHidden("#s1ReceiptBanner"));
  await page.selectOption("#electiveCombination", "third");
  assert.equal(await page.locator(".rank-row--primary").count(), 2);
  assert.equal(await page.locator("#rankList select, #rankList button, #selectionGuide").count(), 0);
  assert.ok(await page.isHidden("#phaseGuidance"));
  await page.selectOption("#ext3Select", "Music");
  assert.ok(await page.isHidden("#ext4Select"));
  await page.check("#s1ParentDiscussedCheck");
  await save("#btnSubmitStage1", "#stage1Panel");
  const mock = await readForm("formA");
  assert.equal(mock.fields.external3rd.stringValue, "Music");
  await schedule("form_a", false, false, true);
  await open("#closedPanel");
  assert.match(await page.innerText("#phaseGuidance"), /HKT/);
  assert.ok(await page.isHidden("#stage1Panel"));
  const early = await page.evaluate(async ({ prefix, id }) => {
    const { sdk, db } = window.emulatorTest;
    const prior = (await sdk.getDoc(sdk.doc(db, prefix + "formA", id))).data();
    return Promise.all(["formA", "formB"].map(async name => {
      try {
        await sdk.setDoc(sdk.doc(db, prefix + name, id), {
          ...prior, updatedAt: sdk.serverTimestamp(),
          ...(name === "formB" ? { submittedAt: sdk.serverTimestamp() } : {}),
        });
        return "allowed";
      } catch (err) { return err.code; }
    }));
  }, { prefix, id });
  assert.deepEqual(early, ["permission-denied", "permission-denied"]);
  await write(prefix + "mockResults/" + id, { ...seed.result, studentId: id });
  await schedule("mock_results");
  await open("#resultsPanel");
  assert.match(await page.innerText("#stageBannerTitle"), /Mock/);
  await schedule("mock_results", true);
  await open("#stage1Panel");
  assert.ok(await page.isVisible("#resultsPanel"));
  assert.ok(await page.isHidden("#s1ReceiptBanner"));
  assert.equal(await page.inputValue("#electiveCombination"), "main");
  assert.equal(await page.isChecked("#s1ParentDiscussedCheck"), false);
  await page.selectOption("#electiveCombination", "fourth");
  assert.equal(await page.locator('#ext4Select option[value="VA"]').count(), 0);
  await page.selectOption("#ext4Select", "ERS");
  await page.check("#s1ParentDiscussedCheck");
  await save("#btnSubmitStage1", "#stage1Panel");
  const submitted = await readForm("formB");
  assert.equal(submitted.fields.external4th.stringValue, "ERS");
  // Replay a receipt predating retirement and check that the student can
  // still see it, but cannot make a new VA selection in this window.
  const rejected = await page.evaluate(async ({ prefix, id }) => {
    const { sdk, db } = window.emulatorTest;
    const ref = sdk.doc(db, prefix + "formB", id);
    try {
      await sdk.updateDoc(ref, { external4th: "VA", updatedAt: sdk.serverTimestamp() });
      return "allowed";
    } catch (err) { return err.code; }
  }, { prefix, id });
  assert.equal(rejected, "permission-denied");
  assert.deepEqual(await readForm("formB"), submitted);
  const legacy = await api.patch(base + prefix + "formB/" + id, {
    headers, data: { fields: { ...submitted.fields, external4th: value("VA") } }, maxRedirects: 0,
  });
  assert.ok(legacy.ok(), await legacy.text());
  const may = await readForm("formB");
  assert.deepEqual(await readForm("formA"), mock);
  await schedule("mock_results", true, true);
  const blocked = await page.evaluate(async ({ prefix, id }) => {
    const { sdk, db } = window.emulatorTest;
    const ref = sdk.doc(db, prefix + "formB", id);
    const prior = (await sdk.getDoc(ref)).data();
    return Promise.all(["formA", "formB", "amendments"].map(async name => {
      try {
        await sdk.setDoc(sdk.doc(db, prefix + name, id), { ...prior, updatedAt: sdk.serverTimestamp() });
        return "allowed";
      } catch (err) { return err.code; }
    }));
  }, { prefix, id });
  assert.deepEqual(blocked, Array(3).fill("permission-denied"));
  await configure("amendment");
  await open("#stage1Panel");
  assert.equal(await page.inputValue("#ext4Select"), "VA");
  assert.equal(await page.locator('#ext4Select option[value="VA"]:disabled').count(), 1);
  assert.match(await page.innerText("#s1ReceiptMeta"), /VA/);
  assert.equal(await page.isChecked("#s1ParentDiscussedCheck"), false);
  await page.selectOption("#electiveCombination", "main");
  await page.check("#s1ParentDiscussedCheck");
  await save("#btnSubmitStage1", "#stage1Panel");
  assert.equal((await readForm("amendments")).fields.external4th.stringValue, "");
  assert.deepEqual(await readForm("formB"), may);

  const checks = await page.evaluate(async ({ prefix, id }) => {
    const { sdk, db } = window.emulatorTest;
    const prior = (await sdk.getDoc(sdk.doc(db, prefix + "amendments", id))).data();
    const submit = async (path, extra) => {
      try {
        await sdk.setDoc(sdk.doc(db, path, id), { ...prior, updatedAt: sdk.serverTimestamp(), ...extra });
        return "ok";
      } catch (error) {
        if (/maximum of 1000 expressions/.test(error.message)) throw error;
        return error.code;
      }
    };
    return [
      await submit(prefix + "formB", {}),
      await submit(prefix + "amendments", { external3rd: "VA" }),
      await submit(prefix + "amendments", { external3rd: "Music", external4th: "PE" }),
      await submit("selection/2030-2031/amendments", {}),
    ];
  }, { prefix, id });
  assert.deepEqual(checks, Array(4).fill("permission-denied"));
  await write(prefix + "results/" + id, { ...seed.result, studentId: id });
  await configure("allocated");
  await open("#resultsPanel");
  assert.ok(await page.isHidden("#appealPanel"));
  await schedule("allocated", true, true, true);
  await open("#resultsPanel");
  assert.ok(await page.isHidden("#appealPanel"));
  assert.match(await page.innerText("#phaseGuidance"), /Appeals open on .*HKT/);
  await schedule("allocated", true, true);
  await open("#appealPanel");
  assert.match(await page.innerText("#stageBannerTitle"), /appeals/);
  await page.selectOption("#appealDropSelect", { index: 1 });
  await page.selectOption("#appealAddSelect", { index: 1 });
  await page.fill("#appealNoteInput", note);
  await page.check("#s2ParentDiscussedCheck");
  await save("#btnSubmitAppeal", "#appealPanel");
  assert.equal((await readForm("appeals")).fields.note.stringValue, note);
  // Moving the opening later must also protect existing submissions and withdrawals.
  await schedule("allocated", true, true, true);
  const premature = await page.evaluate(async ({ prefix, id }) => {
    const { sdk, db } = window.emulatorTest;
    const ref = sdk.doc(db, prefix + "appeals", id);
    const prior = (await sdk.getDoc(ref)).data();
    const status = async task => {
      try { await task(); return "allowed"; } catch (err) { return err.code; }
    };
    return [
      await status(() => sdk.setDoc(ref, { ...prior, updatedAt: sdk.serverTimestamp() })),
      await status(() => sdk.deleteDoc(ref)),
    ];
  }, { prefix, id });
  assert.deepEqual(premature, ["permission-denied", "permission-denied"]);
  await write(prefix + "finalResults/" + id, { ...seed.result, studentId: id });
  await configure("completed");
  await open("#resultsPanel");
  assert.ok(await page.isHidden("#appealPanel"));
  assert.match(await page.innerText("#stageBannerTitle"), /Confirmed/);
  console.log("Scheduled mock, official, appeal and confirmation flows plus legacy amendments passed.");
  console.log("Firestore emulator passed student saves, 1–20 subjects, staff imports, privacy, appeals and audit logs.");
};
