// Standalone annual selection workflow on the local simulator.
const assert = require("node:assert/strict");

module.exports = async function annualSelection(page, advance) {
  page.on("dialog", dialog => dialog.accept());
  const click = selector => page.locator(selector).click();
  const action = async (path, task) => {
    const [r] = await Promise.all([page.waitForResponse("**/api/" + path), task()]);
    const body = await r.json();
    assert.ok(r.ok(), body.error || path);
    return body;
  };
  const reset = await page.request.post("/api/student-portal/reset-sample", {
    data: { seed_sample: false, include_results: false, include_final: false },
  });
  assert.ok(reset.ok());
  const rosterReply = await page.request.post("/api/portal/push-roster", {
    data: { target: "simulator", students: [1, 2, 3].map(i => ({
      id_str: "26000" + i, class: "3A", num: i, name: "Student " + i,
    })) },
  });
  assert.ok(rosterReply.ok(), await rosterReply.text());
  const publish = async (button, note) => {
    await click(button);
    await page.waitForSelector("#releaseReview[open]");
    assert.equal(await page.inputValue("#reviewNotice"), "");
    assert.match(await page.innerText("#reviewCoverage"), /3A/);
    await page.fill("#reviewNotice", note);
    await click("#confirmRelease");
  };
  await advance("2026-10-10T08:00:00+08:00");
  await page.goto("/");
  await click("#btnSourcePortal");
  assert.equal(await page.locator("#collectionStage, #portalStageSelect").count(), 0);
  const setDate = async (id, value) => {
    const [date, time] = value.split("T");
    await page.fill(id, date);
    await page.fill(id + "Time", time);
  };
  assert.equal(await page.locator('input[type="datetime-local"], input[type="time"]').count(), 0);
  assert.equal(await page.inputValue("#mockOpens"), "2026-10-01");
  assert.equal(await page.inputValue("#mockOpensTime"), "00:00");
  assert.equal(await page.inputValue("#officialOpens"), "2027-05-01");
  assert.equal(await page.inputValue("#officialOpensTime"), "00:00");
  await setDate("#mockOpens", "2026-10-12T8:15");
  await setDate("#portalS1DeadlineInput", "2026-11-20T1700");
  await setDate("#officialDeadline", "2027-05-21T17:00");
  await setDate("#appealDeadline", "2027-07-31T17:00");
  assert.equal(await page.inputValue("#portalS1DeadlineInputTime"), "17:00");
  for (const invalid of ["24:00", "09:60", "5 pm"]) {
    await setDate("#officialOpens", "2027-04-28T" + invalid);
    await click("#btnPortalPushConfigOnly");
    assert.ok(await page.locator("#officialOpensTime").evaluate(el => !el.validity.valid));
  }
  await setDate("#officialOpens", "2026-11-20T17:00");
  await click("#btnPortalPushConfigOnly");
  await page.waitForSelector('#globalAlertMessage:has-text("after the mock deadline")');
  await setDate("#officialOpens", "2027-04-28T15:30");
  await setDate("#appealOpens", "2027-07-31T17:00");
  await click("#btnPortalPushConfigOnly");
  await page.waitForSelector('#globalAlertMessage:has-text("before the appeal deadline")');
  await setDate("#appealOpens", "2027-07-15T14:30");
  // An older desktop process serves the new UI but discards the annual dates.
  const dates = () => page.locator(".portal-schedule input").evaluateAll(inputs => inputs.map(el => el.value));
  const entered = await dates();
  let writes = 0;
  await page.route("**/api/portal/push-config", route => {
    writes++;
    return route.fulfill({ json: { ok: true, config: { stage: "closed", schoolYear: "2026-2027" } } });
  });
  await page.route("**/api/portal/config", route => route.fulfill({ json: {} }));
  await click("#btnPortalPushConfigOnly");
  await page.waitForSelector('#globalAlertMessage:has-text("restart")');
  assert.equal(writes, 0);
  assert.deepEqual(await dates(), entered);
  await page.unroute("**/api/portal/config");
  await click("#btnPortalPushConfigOnly");
  await page.waitForSelector('#globalAlertMessage:has-text("could not confirm")');
  assert.equal(writes, 1);
  assert.ok(await page.isHidden("#portalFeedbackBox"));
  // A retired external option should prompt review only for affected receipts.
  await page.route("**/api/portal/status", async route => {
    const response = await route.fetch();
    const status = await response.json();
    status.va_review = [{ studentId: "260001", class: "3A", num: 1, name: "Student 1", slot: "4th" }];
    await route.fulfill({ response, json: status });
  }, { times: 1 });
  await action("portal/status", () => click("#btnPortalRefreshStatus"));
  await click("#portalVaReview summary");
  assert.match(await page.innerText("#portalVaReview li"), /3A.*Student 1.*260001.*4th/);
  await action("portal/status", () => click("#btnPortalRefreshStatus"));
  await page.waitForSelector("#portalVaReview", { state: "hidden" });
  assert.deepEqual(await dates(), entered);
  await page.unroute("**/api/portal/push-config");
  await page.fill("#portalAnnouncementInput", "Submit mock choices by Friday");
  const opened = await action("portal/push-config", () => click("#btnPortalPushConfigOnly"));
  await page.waitForSelector('#portalFeedbackTitle:has-text("Simulator schedule saved")');
  assert.deepEqual(await dates(), entered);
  assert.equal(opened.config.stage, "form_a");
  assert.equal(opened.config.announcementPhase, "form_a");
  assert.match(opened.config.mockOpens, /^2026-10-12T00:15/);
  assert.match(opened.config.officialOpens, /^2027-04-28T07:30/);
  assert.match(opened.config.appealOpens, /^2027-07-15T06:30/);
  for (const width of [1024, 1280, 1502, 1366]) {
    await page.setViewportSize({ width, height: 800 });
    assert.ok(await page.locator(".portal-schedule").evaluate(el => el.scrollWidth <= el.clientWidth));
    const dates = await page.locator(".portal-schedule input[type=date]").evaluateAll(nodes =>
      nodes.map(el => el.getBoundingClientRect().width));
    assert.equal(dates.length, 6);
    assert.ok(dates.every(w => w >= 145 && w <= 185));
  }
  assert.match(opened.config.officialDeadline, /^2027-05-21T09:00/);
  const { schoolYear, offeredSubjects } = opened.config;
  const student = await page.context().newPage();
  await student.setViewportSize({ width: 390, height: 844 });
  const submit = async () => {
    await student.check("#s1ParentDiscussedCheck");
    await student.click("#btnSubmitStage1");
    await student.waitForSelector("#s1ReceiptBanner");
  };
  await student.goto("/student?student=260001");
  await student.waitForSelector("#closedPanel");
  assert.match(await student.innerText("#phaseGuidance"), /12 Oct.*08:15 HKT/);
  assert.ok(await student.isHidden("#stage1Panel"));
  await advance("2026-10-12T08:15:00+08:00");
  await student.evaluate(() => window.dispatchEvent(new Event("focus")));
  await student.waitForSelector("#electiveCombination");
  assert.match(await student.innerText("#deadlineDateText"), /17:00 HKT/);
  const checkPrimary = async count => {
    assert.equal(await student.locator("#rankList .rank-row--primary").count(), count);
    assert.equal(await student.locator("#rankList .rank-row__tier").count(), 0);
    assert.doesNotMatch(await student.innerText("#rankList"), /1st choice|Top [23]/);
    assert.match(await student.innerText("#rankTierPill"), new RegExp("^Top " + count + " choices"));
    const firstBackup = student.locator('#rankList [data-index="' + count + '"]');
    assert.ok(await firstBackup.locator("#backupSubjectsLabel").isVisible());
    assert.match(await firstBackup.innerText(), count === 2 ? /Backup choices .3rd/ : /Backup choices .4th/);
  };
  const ranking = () => student.locator("#rankList .rank-row__subject > span:first-child").allTextContents();
  const original = await ranking();
  assert.ok(original.length > 3);
  await checkPrimary(3);
  await student.selectOption("#electiveCombination", "third");
  await checkPrimary(2);
  assert.equal(await student.inputValue("#ext3Select"), "");
  assert.match(await student.innerText("#ext3Helper"), /2 in-school/);
  assert.equal(await student.locator("#selectionGuide").count(), 0);
  assert.ok(await student.isHidden("#phaseGuidance"));
  assert.equal(await student.innerText("#s1SubmitHelper"), "Unsaved changes");
  await student.reload();
  await student.waitForSelector("#electiveCombination");
  assert.equal(await student.inputValue("#electiveCombination"), "third");
  await checkPrimary(2);
  const rankAt = i => student.locator(`.rank-row[data-index="${i}"] .rank-row__lead`);
  // Touch cancellation must leave both the order and the in-progress draft alone.
  const session = await student.context().newCDPSession(student);
  await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
  await rankAt(2).evaluate(el => el.scrollIntoView({ block: "center" }));
  const touch = async (type, index) => {
    const box = index === undefined ? null : await rankAt(index).boundingBox();
    const touchPoints = box ? [{ x: box.x + 10, y: box.y + box.height / 2 }] : [];
    await session.send("Input.dispatchTouchEvent", { type, touchPoints });
  };
  for (const end of ["touchCancel", "touchEnd"]) {
    await touch("touchStart", 0);
    await touch("touchMove", 2);
    await student.waitForSelector(".rank-drag-label");
    await touch(end);
    await student.waitForSelector(".rank-drag-label", { state: "detached" });
    if (end === "touchCancel") assert.deepEqual(await ranking(), original);
  }
  await session.detach();
  assert.deepEqual(await ranking(), [original[1], original[2], original[0], ...original.slice(3)]);
  await rankAt(2).dragTo(rankAt(0));
  await rankAt(4).dragTo(rankAt(0));
  await checkPrimary(2);
  assert.deepEqual(await ranking(), [original[4], ...original.slice(0, 4), ...original.slice(5)]);
  await rankAt(0).dragTo(rankAt(4));
  await student.selectOption("#ext3Select", "Music");
  await checkPrimary(2);
  await student.selectOption("#ext3Select", "");
  await checkPrimary(2);
  const originalMath = await student.inputValue("#mathModuleSelect");
  const checkReset = async (math = "M2") => {
    assert.equal(await student.inputValue("#electiveCombination"), "main");
    for (const selector of ["#ext3Select", "#ext4Select"]) {
      assert.equal(await student.inputValue(selector), "");
      assert.ok(await student.isHidden(selector));
    }
    assert.equal(await student.inputValue("#mathModuleSelect"), math);
    assert.deepEqual(await ranking(), original);
    await checkPrimary(3);
  };
  // Reset a pending combination and a reordered list, keeping the maths choice.
  await student.selectOption("#mathModuleSelect", "M2");
  await rankAt(0).dragTo(rankAt(2));
  assert.notDeepEqual(await ranking(), original);
  await student.click("#btnResetDefaultOrder");
  await checkReset();
  await student.selectOption("#electiveCombination", "third");
  await student.selectOption("#ext3Select", "Music");
  await student.click("#btnResetDefaultOrder");
  await checkReset();
  await student.reload();
  await student.waitForSelector("#electiveCombination");
  await checkReset();
  await student.selectOption("#mathModuleSelect", originalMath);
  await student.selectOption("#electiveCombination", "fourth");
  await checkPrimary(3);
  assert.deepEqual(await ranking(), original);
  assert.equal(await student.locator('#ext4Select option[value="VA"]').count(), 0);
  await student.selectOption("#ext4Select", "ERS");
  await submit();
  assert.match(await student.innerText("#s1ReceiptMeta"), /ERS/);
  // A reset is local until the next submission. Preserve the saved receipt.
  await student.click("#btnResetDefaultOrder");
  await checkReset(originalMath);
  assert.equal(await student.innerText("#s1SubmitHelper"), "Unsaved changes");
  await student.reload();
  await student.waitForSelector("#electiveCombination");
  await checkReset(originalMath);
  assert.match(await student.innerText("#s1ReceiptMeta"), /ERS/);
  for (const id of ["260002", "260003"]) {
    const reply = await page.request.post("/api/student-portal/submit-stage1", {
      data: { student_id: id, phase: "form_a", schoolYear, parentDiscussed: true,
        ranks: offeredSubjects.map((_, i) => i + 1) },
    });
    assert.ok(reply.ok(), await reply.text());
  }
  await advance("2026-11-21T17:00:00+08:00");
  await student.reload();
  await student.waitForSelector("#s1ReceiptBanner");
  assert.ok(await student.isDisabled("#btnSubmitStage1"));
  assert.equal(await student.locator("#rankList [tabindex], #rankList .rank-row__grip").count(), 0);
  assert.ok(await student.isHidden("#rankMoveHint"));
  await action("portal/pull-stage1", () => click("#btnPortalPullStage1"));
  await click("#btnContinueStage2");
  const trial = await action("solve", () => click("#btnRunOptimize"));
  assert.equal(trial.scenarios[0].allocation_mode, "cohort_satisfaction");
  assert.equal(await page.innerText("#r1StageHeading"), "2. Plan & allocate");
  assert.ok(await page.isHidden("#publishTimetables"));
  await page.waitForSelector("#staffingForecast:visible");
  async function report(ext) {
    const [file] = await Promise.all([page.waitForEvent("download"), click("#schoolReport")]);
    assert.equal(await file.failure(), null);
    assert.ok(file.suggestedFilename().endsWith(ext));
  }
  await report(".xlsx");
  await advance("2027-01-20T12:00:00+08:00");
  await click("#btnToggleSetup");
  const importMarks = (ids = [1, 2, 3]) => action("parse-order", () => page.setInputFiles("#orderFileInput", {
    name: "priority.csv", mimeType: "text/csv",
    buffer: Buffer.from(["ID," + offeredSubjects.join(","), ...ids.map(i =>
      "26000" + i + "," + offeredSubjects.map(() => 4 - i).join(","))].join("\n")),
  }));
  await importMarks();
  await page.waitForSelector("#btnClearOrder:enabled");
  const january = await action("solve", () => click("#btnRunOptimize"));
  assert.equal(january.scenarios[0].allocation_mode, "strict_merit");
  await report(".zip");
  await click("#btnStage1");
  await click("#btnPortalPullStage1");
  await click("#replaceChoices [value=cancel]");
  await click("#btnStage2");
  assert.ok(await page.isVisible("#resultsSection"));
  // An additional student on the roster must block even a previously generated result.
  await page.route("**/api/portal/status", async route => {
    const response = await route.fetch();
    const status = await response.json();
    status.roster_classes["269999"] = "3Z";
    status.total_roster++;
    await route.fulfill({ response, json: status });
  });
  await click("#publishTimetables");
  await page.waitForSelector("#releaseReview[open]");
  assert.ok(await page.isDisabled("#confirmRelease"));
  assert.match(await page.innerText("#reviewProblem"), /269999/);
  await click("#releaseReview [value=cancel]");
  await page.unroute("**/api/portal/status");
  await action("portal/publish-round1", () => publish("#publishTimetables", "January mock result"));
  await student.reload();
  await student.waitForSelector("#resultsPanel");
  assert.match(await student.innerText("#phaseGuidance"), /28 Apr.*15:30 HKT/);
  await advance("2027-04-28T15:30:00+08:00");
  await student.evaluate(() => window.dispatchEvent(new Event("focus")));
  await student.waitForSelector("#electiveCombination");
  assert.ok(await student.isHidden("#stageAnnouncement"));
  await page.reload();
  await click("#btnStage1");
  await click("#btnSourcePortal");
  await page.waitForFunction(() => document.getElementById("officialOpensTime").value === "15:30");
  assert.equal(await page.inputValue("#officialOpens"), "2027-04-28");
  assert.equal(await page.inputValue("#mockOpens"), "2026-10-12");
  assert.equal(await page.inputValue("#mockOpensTime"), "08:15");
  assert.equal(await page.inputValue("#appealOpens"), "2027-07-15");
  assert.equal(await page.inputValue("#appealOpensTime"), "14:30");
  assert.equal(await page.inputValue("#appealDeadlineTime"), "17:00");
  assert.equal(await student.inputValue("#electiveCombination"), "main");
  assert.ok(await student.isHidden("#s1ReceiptBanner"));
  await submit();
  await student.close();
  for (const id of ["260002", "260003"]) {
    const reply = await page.request.post("/api/student-portal/submit-stage1", {
      data: { student_id: id, phase: "form_b", schoolYear, parentDiscussed: true,
        ranks: offeredSubjects.map((_, i) => i + 1) },
    });
    assert.ok(reply.ok(), await reply.text());
  }
  await advance("2027-07-10T10:00:00+08:00");
  const data = await action("portal/pull-stage1", () => click("#btnPortalPullStage1"));
  assert.equal(data.submitted_count, 3);
  assert.equal(data.cohort.selection_phase, "form_b");
  await click("#btnContinueStage2");
  assert.ok(await page.isDisabled("#btnModeCohort"));
  assert.equal(await page.getAttribute("#btnModeMerit", "aria-pressed"), "true");
  assert.ok(await page.isDisabled("#btnRunOptimize"));
  assert.match(await page.innerText("#r1RunHint"), /required/i);
  await importMarks([1, 2]);
  await page.waitForSelector("#r1RunHint:has-text('260003')");
  assert.ok(await page.isDisabled("#btnRunOptimize"));
  await importMarks();
  await page.waitForSelector("#btnClearOrder:enabled");
  const result = await action("solve", () => click("#btnRunOptimize"));
  assert.equal(result.scenarios[0].allocation_mode, "strict_merit");
  await report(".zip");
  const released = await action("portal/publish-round1", () => publish("#publishTimetables", "July results"));
  assert.equal(released.stage, "allocated");
  await click("#btnProceedStage2");
  await page.waitForSelector("#s2AppealsBand");
  assert.equal(await page.innerText("#s2SetupHeading"), "3. Review appeals");
  const view = await page.context().newPage();
  await view.goto("/student?student=260001");
  await view.waitForSelector("#resultsPanel");
  assert.ok(await view.isHidden("#appealPanel"));
  assert.match(await view.innerText("#phaseGuidance"), /Appeals open on 15 Jul.*14:30 HKT/);
  assert.doesNotMatch(await view.innerText("#phaseGuidance"), /discuss/i);
  await advance("2027-07-15T14:30:00+08:00");
  await view.evaluate(() => window.dispatchEvent(new Event("focus")));
  await view.waitForSelector("#appealPanel");
  assert.doesNotMatch(await view.innerText("#phaseGuidance"), /discuss/i);
  assert.match(await view.innerText("#phaseGuidance"), /submit an appeal/);
  await click("#btnStage4");
  await action("stage2/solve", () => click("#btnS2RunOptimize"));
  await click("#btnProceedStage5");
  assert.ok(await page.isDisabled("#btnPortalPublishFinal"));
  assert.match(await page.innerText("#bridgeS2PubMeta"), /31 Jul/);
  await advance("2027-08-01T10:00:00+08:00");
  await action("portal/status", () => click("#btnRefreshFinalStatus"));
  await page.waitForSelector("#finalTiming:has-text('Closed')");
  await click("#btnStage3");
  await action("portal/pull-stage2", () => click("#btnPortalPullStage2"));
  await page.waitForSelector("#appealTiming:has-text('Last pulled')");
  assert.ok(await page.locator("#btnStage3").evaluate(el => el.classList.contains("is-complete")));
  await click("#btnStage4");
  await click("#btnS2ToggleSetup");
  await view.reload();
  await view.waitForSelector("#resultsPanel");
  assert.ok(await view.isHidden("#appealPanel"));
  await click("#btnStage4");
  assert.ok(await page.isDisabled("#btnS2PrioMax"));
  const final = await action("stage2/solve", () => click("#btnS2RunOptimize"));
  assert.equal(final.appeal_priority_mode, "merit_priority");
  await click("#btnProceedStage5");
  const [classFiles] = await Promise.all([page.waitForEvent("download"), click("#finalClassReports")]);
  assert.equal(await classFiles.failure(), null);
  assert.equal(classFiles.suggestedFilename(), "Confirmed_allocation_by_class.zip");
  const confirmation = await action("portal/publish-final", () => publish("#btnPortalPublishFinal", "Final results"));
  await page.waitForSelector("#releaseReceipt:visible");
  assert.match(await page.innerText("#btnPortalPublishFinal"), /republication/);
  assert.equal(confirmation.stage, "completed");

  // A closed portal saved by the old desktop server has only two deadlines.
  // Supply a local response fixture. No external requests or real credentials.
  await page.route("**/api/portal/config", async route => {
    const cfg = await (await route.fetch()).json();
    await route.fulfill({ json: { ...cfg, firebaseConfig: { projectId: "demo-schedule" } } });
  });
  await page.route("**/api/portal/status", route => {
    if (route.request().postDataJSON().target !== "firebase") return route.fallback();
    return route.fulfill({ json: { stage: "closed", config: {
      stage: "closed", schoolYear, stage1Deadline: "2026-11-01T15:59:00Z", stage2Deadline: "2027-07-05T15:59:00Z",
    } } });
  });
  await page.reload();
  await click("#btnStage1");
  await click("#btnSourcePortal");
  await page.waitForFunction(() => document.getElementById("officialOpensTime").value === "15:30");
  await setDate("#officialDeadline", "2027-05-22T16:00");
  await click("#btnStagePortal");
  await page.locator("#portalManualTokenInput").evaluate(el => { el.value = "offline-fixture"; });
  await action("portal/status", () => click("#btnPortalTargetFirebase"));
  await page.keyboard.press("Escape");
  await page.waitForSelector('#phaseHelp:has-text("portal is closed")');
  assert.equal(await page.inputValue("#portalS1DeadlineInput"), "2026-11-01");
  assert.equal(await page.inputValue("#portalS1DeadlineInputTime"), "23:59");
  assert.equal(await page.inputValue("#appealDeadline"), "2027-07-05");
  assert.equal(await page.inputValue("#appealDeadlineTime"), "23:59");
  assert.equal(await page.inputValue("#officialDeadline"), "");
  await click("#btnStagePortal");
  await action("portal/status", () => click("#btnPortalTargetSim"));
  await page.keyboard.press("Escape");
  assert.equal(await page.inputValue("#officialDeadline"), "2027-05-22");
  await action("portal/parse-roster", () => page.setInputFiles("#portalRosterFileInput", {
    name: "class.csv", mimeType: "text/csv",
    buffer: Buffer.from("Class,#,ID,Name,Email\n3W,1,260001,Student One,s260001@wahyan.edu.hk\n"),
  }));
  await setDate("#appealOpens", "T");
  const roster = await action("portal/push-roster", () => click("#btnPortalPushRoster"));
  assert.equal(roster.config_result.config.appealOpens, null);
  await page.waitForSelector('#portalFeedbackTitle:has-text("Roster and schedule saved")');
  await page.reload();
  await click("#btnSourcePortal");
  await page.waitForFunction(() => document.getElementById("officialDeadline").value === "2027-05-22");
  assert.equal(await page.inputValue("#appealOpens"), "");
  console.log("School cycle from the desktop controls through merit allocation and confirmation passed.");
  return opened.config;
};
