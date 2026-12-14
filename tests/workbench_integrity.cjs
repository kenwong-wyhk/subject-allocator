// Run by browser_workflow.cjs with a disposable local simulator.
const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");

module.exports = async function workbenchIntegrity(page) {
  const click = sel => page.locator(sel).first().click();
  const wait = sel => page.locator(sel).first().waitFor();
  const rows = () => page.locator("[data-edit-idx]").evaluateAll(buttons =>
    buttons.map(btn => btn.closest("tr").innerText.match(/\b\d{6}\b/)[0]));
  const open = async () => {
    await page.goto("/");
    await wait("#s1PortalPanel");
  };
  let accept = true;
  const dialogs = [];
  page.on("dialog", d => {
    dialogs.push(d.message());
    if (accept || d.type() === "beforeunload") d.accept();
    else d.dismiss();
  });
  await page.setViewportSize({ width: 1366, height: 768 });
  await open();
  await click("#btnLoadSampleTop");
  await wait("#s1DemandContent");
  await click("#btnS1Repeaters");
  for (const id of ["90001", "90002", "90003"]) {
    await page.fill("#f4IdInput", id);
    await click("#btnAddF4Repeater");
  }
  await click('[data-edit-f4="1"]');
  await click('[data-remove-f4="0"]');
  await page.fill("#f4NameInput", "Revised");
  await click("#btnAddF4Repeater");
  assert.deepEqual(await page.locator("#f4TableBody .merit-note").allInnerTexts(), ["90002", "90003"]);
  await click('[data-edit-f4="1"]');
  await page.fill("#f4IdInput", "90002");
  await click("#btnAddF4Repeater");
  assert.match(await page.innerText("#f4BuilderHelper"), /already exists/);
  await click("#btnCancelF4Edit");
  assert.equal(await page.innerText("#s1AdjustmentCount").then(text => text.trim()), "(2)");
  await click("#btnContinueStage2");
  const [solve] = await Promise.all([page.waitForResponse("**/api/solve", { timeout: 60000 }), click("#btnRunOptimize")]);
  const cohort = (await solve.json()).scenarios[0].students;
  assert.equal(new Set(cohort.map(st => st.id_str)).size, 122);
  assert.deepEqual(cohort.filter(st => st.is_f4_repeater).map(st => st.id_str).sort(), ["90002", "90003"]);
  await wait("#resultsSection");

  await open();
  await click("#btnStage3");
  await click("#btnS2LoadSample");
  await wait("[data-edit-idx]");
  const initial = await rows();
  assert.equal(initial.length, 14);
  await click("#btnStage5");
  assert.equal(await page.isDisabled("#btnPortalPublishFinal"), true);
  assert.match(await page.innerText("#bridgeS2PubMeta"), /14 appeal/);
  await click("#btnStage3");
  await page.press('[data-edit-idx="13"]', "Enter");
  assert.equal(await page.evaluate(() => document.activeElement.id), "s2DropSelect");
  await page.press("#btnS2CancelEdit", "Enter");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.editIdx), "13");
  await page.press('[data-edit-idx="0"]', "Enter");
  await page.selectOption("#s2AddSelect", "");
  await page.selectOption("#s2MathAppealSelect", "");
  await Promise.all([page.waitForResponse("**/api/stage2/validate-appeals"), page.press("#btnS2SaveAppeal", "Enter")]);
  await wait("#s2BuilderHelper.field__helper--error");
  assert.equal(await page.evaluate(() => document.activeElement.id), "s2DropSelect");
  await page.press("#btnS2CancelEdit", "Enter");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.editIdx), "0");

  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route("**/api/stage2/validate-appeals", async route => {
    const response = await route.fetch();
    await gate;
    await route.fulfill({ response });
  }, { times: 1 });
  await click('[data-edit-idx="0"]');
  await page.fill("#s2NoteInput", "A revised note");
  await Promise.all([page.waitForRequest("**/api/stage2/validate-appeals"), click("#btnS2SaveAppeal")]);
  try {
    assert.equal(await page.isDisabled("#btnS2SaveAppeal"), true);
    const second = await page.locator('[data-edit-idx="1"]').boundingBox();
    await page.mouse.click(second.x + 4, second.y + 4);
    assert.equal(await page.inputValue("#s2StudentSelect"), initial[0]);
  } finally {
    release();
  }
  await page.waitForFunction(() => !document.querySelector("#s2AppealsBand").inert);
  assert.deepEqual(await rows(), initial);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.editIdx), "0");
  await click('[data-edit-idx="0"]');
  await click("#s2AppealsBand details:has(#s2AppealsPasteInput) > summary");
  const replace = async text => {
    await page.fill("#s2AppealsPasteInput", "ID,Drop,Add,Note\n" + text);
    await page.check("#s2ImportReplaceCheck");
    await Promise.all([page.waitForResponse("**/api/stage2/parse-appeals"), click("#btnS2ImportPaste")]);
    await page.waitForFunction(() => !document.querySelector("#s2AppealsBand").inert);
  };
  const invalid = "999999,Hist,Chem,Unknown";
  const valid = "260016,Bio,Phy,Imported request";
  await replace(invalid);
  assert.deepEqual(await rows(), initial);
  assert.match(await page.innerText("#s2AppealValidationTitle"), /14 existing rows kept/);
  accept = false;
  await replace(valid + "\n" + invalid);
  assert.match(dialogs.at(-1), /14 existing.*1 valid[\s\S]*1 invalid/);
  assert.deepEqual(await rows(), initial);
  accept = true;
  await replace(valid);
  assert.deepEqual(await rows(), ["260016"]);
  assert.equal(await page.innerText("#btnS2SaveAppeal"), "Add appeal");
  await click("#btnS2UndoImport");
  assert.deepEqual(await rows(), initial);
  await click('[data-edit-idx="0"]');
  assert.equal(await page.inputValue("#s2NoteInput"), "A revised note");
  await click("#btnS2CancelEdit");

  await click("#btnStage4");
  await click("#btnS2RunOptimize");
  await wait("#s2ResultsSection");
  const [file] = await Promise.all([page.waitForEvent("download"), click("#btnS2DownloadXlsx")]);
  const buffer = await readFile(await file.path());
  await click("#btnProceedStage5");
  const publish = async () => {
    const [reply] = await Promise.all([page.waitForResponse("**/api/portal/publish-final"), click("#btnPortalPublishFinal").then(() => click("#confirmRelease"))]);
    const info = await reply.json();
    assert.equal(info.published_count, 120, info.error);
    assert.equal(info.appeals_notified, 14);
    await wait('#s5PublishStatusTag:text-is("Published")');
  };
  await publish();
  await page.setInputFiles("#s5UploadFileInput", { name: "Final.xlsx", mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", buffer });
  await wait('#s5SourcePill:text-is("Saved Final")');
  assert.match(await page.innerText("#bridgeS2PubMeta"), /14 decisions/);
  await publish();
  console.log("Workbench identities, queue updates, recovery from imports and republication passed.");
};
