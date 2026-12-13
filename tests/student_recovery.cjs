// Run against a disposable simulator. No real accounts or student records.
const assert = require("node:assert/strict");

module.exports = async function studentRecovery(page) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  const reset = await page.request.post("/api/student-portal/reset-sample", {
    data: { seed_sample: true, include_results: true, include_final: true },
  });
  assert.ok(reset.ok());
  const open = async (student = "260001") => {
    await page.goto("/student?stage=stage1_open&student=" + student);
    await page.waitForSelector('.rank-row[data-index="0"][tabindex]');
  };
  const selection = () => page.evaluate(() => [
    ...["mathModuleSelect", "ext3Select", "ext4Select"].map(id => document.getElementById(id).value),
    ...[...document.querySelectorAll(".rank-row__subject > span:first-child")].map(el => el.textContent),
  ]);
  await open();
  // Start independently of any drafts left by the earlier workflow.
  await page.evaluate(() => localStorage.clear());
  await open();
  const initial = await selection();
  const inputs = [["mathModuleSelect", "M2"], ["ext3Select", "Music"], ["ext4Select", "VA"]];
  const reloadDraft = async () => {
    const desired = await selection();
    await page.reload();
    await page.waitForSelector('.rank-row[data-index="0"][tabindex]');
    assert.deepEqual(await selection(), desired);
    assert.equal(await page.innerText("#s1SubmitHelper"), "Unsaved changes");
    assert.equal(await page.isChecked("#s1ParentDiscussedCheck"), false);
  };
  for (const [id, value] of inputs) {
    await page.selectOption("#" + id, value);
    await reloadDraft();
    await page.selectOption("#" + id, "");
    assert.deepEqual(await selection(), initial);
  }
  await page.press('.rank-row[data-index="0"][tabindex]', "ArrowDown");
  await reloadDraft();
  for (const [id, value] of inputs) await page.selectOption("#" + id, value);
  await page.check("#s1ParentDiscussedCheck");
  await reloadDraft();
  assert.match(await page.innerText("#s1DraftNotice"), /ranking, maths, external 3rd, external 4th/);
  const desired = await selection();
  const list = page.locator("#rankList");
  assert.equal(await list.getByRole("listitem").count(), initial.length - inputs.length);
  assert.equal(await list.locator(":scope > :not(li.rank-row)").count(), 0);
  assert.equal(await list.locator(".rank-row--reserve .rank-divider").count(), 1);
  assert.equal(await list.locator('[aria-describedby="backupSubjectsLabel"]').count(), 1);
  assert.equal(await page.evaluate(() => JSON.stringify(localStorage).includes("parentDiscussed")), false);
  await open("260002");
  assert.deepEqual(await selection(), initial);
  await open();
  assert.deepEqual(await selection(), desired);
  await page.check("#s1ParentDiscussedCheck");
  await page.evaluate(() => {
    const scroll = Element.prototype.scrollIntoView;
    window.motionLog = [];
    Element.prototype.scrollIntoView = function(options) {
      if (this.id === "s1ReceiptBanner" || this.id === "portalAlert") window.motionLog.push(options.behavior);
      return scroll.call(this, options);
    };
  });
  await page.click("#btnSubmitStage1");
  await page.waitForSelector('#stage1Panel:not([inert]) #s1ReceiptBanner');
  assert.deepEqual(await page.evaluate(() => window.motionLog), ["instant"]);
  await page.selectOption("#mathModuleSelect", "M1");
  await reloadAfterChange("submissionStamp", "old submission");
  await page.selectOption("#ext3Select", "");
  await reloadAfterChange("schoolYear", "different year");
  async function reloadAfterChange(field, value) {
    await page.evaluate(([field, value]) => {
      const key = Object.keys(localStorage).find(k => k.endsWith(":260001"));
      localStorage.setItem(key, JSON.stringify({ ...JSON.parse(localStorage.getItem(key)), [field]: value }));
    }, [field, value]);
    await page.reload();
    await page.waitForSelector('.rank-row[data-index="0"][tabindex]');
    assert.deepEqual(await selection(), desired);
    assert.match(await page.innerText("#s1SubmitHelper"), /Saved/);
  }
  await page.selectOption("#mathModuleSelect", "M1");
  await page.click("#btnSignOut");
  assert.equal(await page.evaluate(() => Object.keys(localStorage).some(k => k.endsWith(":260001"))), false);

  await page.goto("/student?stage=stage2_open&student=260001");
  await page.waitForSelector("#appealPanel");
  const form = () => page.evaluate(() => [
    ...[...document.querySelectorAll("#appealPanel select, #appealPanel textarea")].map(el => el.value),
    document.querySelector("#appealPair2Disclosure").open,
    document.querySelector("#s2ParentDiscussedCheck").checked,
  ]);
  const endpoint = "**/api/student-portal/submit-appeal";
  const failAndRetry = async (isUpdate) => {
    const expected = await form();
    const submit = "#btnSubmitAppeal";
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route(endpoint, async route => {
      await gate;
      await route.fulfill({ status: 503, json: { error: "Temporary service interruption." } });
    }, { times: 1 });
    await Promise.all([page.waitForRequest(endpoint), page.click(submit)]);
    try {
      assert.ok(await page.locator("#appealPanel").evaluate(panel => panel.inert));
      await page.locator("#appealNoteInput").evaluate(el => el.focus());
      await page.keyboard.type("Unexpected edit");
      assert.deepEqual(await form(), expected);
    } finally {
      release();
    }
    await page.waitForSelector("#portalAlert");
    assert.match(await page.innerText("#portalAlertMessage"), /Temporary service interruption/);
    assert.deepEqual(await form(), expected);
    assert.equal(await page.innerText(submit), isUpdate ? "Update appeal" : "Submit appeal");
    assert.equal(await page.isVisible("#appealReceiptBanner"), isUpdate);
    assert.equal(await page.innerText("#appealStatusBadge"), "Unsaved changes");
    if (isUpdate) assert.equal(await page.innerText("#appealReceiptBanner .pill"), "Last submitted");
    await page.click("#btnDismissPortalAlert");
    const [reply] = await Promise.all([page.waitForResponse(endpoint), page.click(submit)]);
    assert.ok(reply.ok(), await reply.text());
    await page.waitForSelector("#appealPanel:not([inert]) #appealReceiptBanner");
    assert.ok(await page.isHidden("#appealStatusBadge"));
    assert.deepEqual(await form(), expected);
  };
  await page.selectOption("#appealDropSelect", { index: 1 });
  await page.selectOption("#appealAddSelect", { index: 1 });
  await page.selectOption("#appealBackupSelect", { index: 2 });
  await page.fill("#appealNoteInput", "I need this subject for the programme I plan to study.");
  await page.check("#s2ParentDiscussedCheck");
  await failAndRetry(false);
  await page.selectOption("#appealBackupSelect", "");
  await page.click("#appealPair2Disclosure summary");
  await page.selectOption("#appealDrop2Select", { index: 2 });
  await page.selectOption("#appealAdd2Select", { index: 3 });
  if (await page.isVisible("#appealMathSelect")) await page.selectOption("#appealMathSelect", { index: 1 });
  await page.fill("#appealNoteInput", "My revised study plan requires both of these subjects.");
  await failAndRetry(true);
  await page.click("#btnWithdrawAppeal");
  await page.click("#btnConfirmWithdraw");
  await page.waitForSelector("#appealReceiptBanner", { state: "hidden" });
  assert.equal(await page.inputValue("#appealNoteInput"), "");
  console.log("Student draft isolation, consent, reduced motion, appeal failures and retries passed.");
};
