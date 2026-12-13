// Standalone annual selection workflow on the local simulator.
const assert = require("node:assert/strict");

module.exports = async function annualSelection(page) {
  page.on("dialog", dialog => dialog.accept());
  const click = selector => page.locator(selector).click();
  const action = async (path, task) => {
    const [r] = await Promise.all([page.waitForResponse("**/api/" + path), task()]);
    const body = await r.json();
    assert.ok(r.ok(), body.error || path);
    return body;
  };
  const reset = await page.request.post("/api/student-portal/reset-sample", {
    data: { seed_sample: true, include_results: false, include_final: false },
  });
  assert.ok(reset.ok());
  await page.goto("/");
  await click("#btnSourcePortal");
  await page.selectOption("#collectionStage", "form_a");
  const opened = await action("portal/push-config", () => click("#btnPortalPushConfigOnly"));
  assert.equal(opened.config.stage, "form_a");
  const { schoolYear, offeredSubjects } = opened.config;
  const student = await page.context().newPage();
  await student.setViewportSize({ width: 390, height: 844 });
  const visit = async () => {
    await student.goto("/student?student=260001");
    await student.waitForSelector("#electiveCombination");
  };
  const submit = async () => {
    await student.check("#s1ParentDiscussedCheck");
    await student.click("#btnSubmitStage1");
    await student.waitForSelector("#s1ReceiptBanner");
  };
  await visit();
  await student.selectOption("#electiveCombination", "fourth");
  await student.selectOption("#ext4Select", "VA");
  await submit();
  assert.match(await student.innerText("#s1ReceiptMeta"), /VA/);
  await page.selectOption("#collectionStage", "form_b");
  await action("portal/push-config", () => click("#btnPortalPushConfigOnly"));
  await visit();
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
  const data = await action("portal/pull-stage1", () => click("#btnPortalPullStage1"));
  assert.equal(data.submitted_count, 3);
  assert.equal(data.cohort.selection_phase, "form_b");
  await click("#btnContinueStage2");
  assert.ok(await page.isDisabled("#btnModeCohort"));
  assert.equal(await page.getAttribute("#btnModeMerit", "aria-pressed"), "true");
  await click("#btnRunOptimize");
  await page.waitForSelector('#globalAlertMessage:has-text("F.3")');
  const csv = ["ID," + offeredSubjects.join(","), ...[1, 2, 3].map(i =>
    "26000" + i + "," + offeredSubjects.map(() => 4 - i).join(","))].join("\n");
  await action("parse-order", () => page.setInputFiles("#orderFileInput", {
    name: "order.csv", mimeType: "text/csv", buffer: Buffer.from(csv),
  }));
  await page.waitForSelector("#btnClearOrder:enabled");
  const result = await action("solve", () => click("#btnRunOptimize"));
  assert.equal(result.scenarios[0].allocation_mode, "strict_merit");
  await click("#btnProceedStage2");
  await page.waitForSelector("#s2AppealsBand");
  const released = await action("portal/publish-round1", () => click("#btnPortalPublishRound1"));
  assert.equal(released.stage, "allocated");
  await page.waitForSelector("#btnOpenFormC");
  const change = await action("portal/push-config", () => click("#btnOpenFormC"));
  assert.equal(change.config.stage, "form_c");
  await click("#btnStage4");
  assert.ok(await page.isDisabled("#btnS2PrioMax"));
  const final = await action("stage2/solve", () => click("#btnS2RunOptimize"));
  assert.equal(final.appeal_priority_mode, "merit_priority");
  await click("#btnProceedStage5");
  const confirmation = await action("portal/publish-final", () => click("#btnPortalPublishFinal"));
  assert.equal(confirmation.stage, "completed");
  console.log("School cycle from the desktop controls through merit allocation and confirmation passed.");
};
