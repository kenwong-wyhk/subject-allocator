// Desktop workbench only. The harness uses a fresh browser context and simulator.
const assert = require("node:assert/strict");
const { readFile } = require("node:fs/promises");
const { createHash } = require("node:crypto");

const save = async page => {
  await page.click("#btnWorkfile");
  const [file] = await Promise.all([page.waitForEvent("download"), page.click("#btnSaveWorkfile")]);
  assert.match(file.suggestedFilename(), /^Committee_.*\.allocator\.json$/);
  const buffer = await readFile(await file.path());
  await page.click("#btnCloseWorkfile");
  return { buffer, mimeType: "application/json", name: file.suggestedFilename() };
};

async function restore(context, file) {
  const page = await context.newPage();
  await page.goto("/");
  await page.waitForSelector("#subjectsConfigBody tr", { state: "attached" });
  await page.click("#btnWorkfile");
  await page.setInputFiles("#workfileInput", file);
  await page.waitForSelector("#workfileDialog", { state: "hidden" });
  await page.waitForSelector('#portalFeedbackTitle:text-is("Workfile opened")');
  return page;
}

async function verifyTable(page, selector, count) {
  const table = page.locator(selector + " .roster-scroll");
  await table.evaluate(el => el.scrollIntoView({ block: "end", behavior: "instant" }));
  assert.equal(await table.locator("tbody tr").count(), count);
  await table.focus();
  await table.press("End");
  await page.waitForFunction(s => {
    const el = document.querySelector(s + " .roster-scroll");
    return el.scrollHeight - el.scrollTop <= el.clientHeight + 1;
  }, selector);
  const geometry = await table.evaluate(el => {
    const box = node => node.getBoundingClientRect();
    const header = box(el.querySelector("th"));
    const search = box(el.parentNode.querySelector("input[type=search]"));
    const last = box(el.querySelector("tbody tr:last-child"));
    return {
      scrolled: el.scrollTop > 0,
      heading: Math.abs(header.top - box(el).top) < 2,
      filter: search.top >= box(document.querySelector(".app-header")).bottom && search.bottom <= header.top,
      last: last.bottom <= innerHeight + 1 && last.top > header.bottom,
    };
  });
  assert.deepEqual(geometry, { scrolled: true, heading: true, filter: true, last: true });
}

async function checkHeader(page) {
  const session = await page.context().newCDPSession(page);
  for (const [width, height] of [[1366, 768], [1920, 1080], [2560, 1440]]) {
    await page.setViewportSize({ width, height });
    for (const standard of [16, 20, 22, 24, 28, 32]) {
      await session.send("Page.setFontSizes", { fontSizes: { standard, fixed: standard - 3 } });
      await page.evaluate(() => document.fonts.ready);
      const covered = await page.evaluate(() => {
        const failed = [];
        for (const el of document.querySelectorAll(".app-header a, .app-header button")) {
          el.focus({ preventScroll: true });
          const rect = el.getBoundingClientRect();
          const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
          if (el !== document.activeElement || !el.contains(hit)) failed.push(el.id || el.textContent);
        }
        return failed;
      });
      assert.deepEqual(covered, [], "Covered header control at " + width + " / " + standard);
    }
  }
  await session.send("Page.setFontSizes", { fontSizes: { standard: 16, fixed: 13 } });
  await session.detach();
}

module.exports = async function desktopRecovery(page) {
  await page.goto("/");
  await page.click("#btnLoadSampleTop");
  await page.waitForSelector("#s1DemandContent");
  await checkHeader(page);
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.click("#btnContinueStage2");
  await page.click("#btnRunOptimize");
  await page.waitForSelector("#resultsSection", { timeout: 60000 });
  await page.click("#btnStage3");
  page.once("dialog", d => d.accept());
  await page.click("#btnS2LoadSample");
  await page.waitForSelector("[data-edit-idx]");
  page.removeAllListeners("dialog");
  await page.click("#btnStage4");
  await page.selectOption('[data-override-idx="0"]', "force_reject");
  await page.click("#btnS2RunOptimize");
  await page.waitForSelector("#s2ResultsSection");
  await page.click("#btnProceedStage5");
  await page.waitForSelector("#s5RosterPanel");

  let warned = false;
  page.once("dialog", d => { warned = d.type() === "beforeunload"; return d.dismiss(); });
  await page.reload({ timeout: 4000 }).catch(err => {
    if (!warned || !/ERR_ABORTED|Timeout/.test(err.message)) throw err;
  });
  assert.ok(warned);
  assert.equal(await page.isVisible("#s5RosterPanel"), true);
  const file = await save(page);
  const original = JSON.parse(file.buffer).data.work;
  assert.equal(original.appeals.results.appeal_audit.length, 14);
  assert.equal(original.appeals.appeals[0].override, "force_reject");
  assert.equal(original.cohort.students.length, 120);
  assert.ok(!/run_id|idToken|refreshToken|firebaseConfig/.test(file.buffer.toString()));

  // Both damage in transit and an inconsistent list with a valid checksum
  // must leave the existing session in place.
  await page.click("#btnWorkfile");
  for (const recalculate of [false, true]) {
    const bad = JSON.parse(file.buffer);
    bad.data.work.appeals.results.students.pop();
    if (recalculate) bad.digest = createHash("sha256").update(JSON.stringify(bad.data)).digest("hex");
    await page.setInputFiles("#workfileInput", { ...file, buffer: Buffer.from(JSON.stringify(bad)) });
    await page.locator("#workfileStatus").filter({ hasText: recalculate ? /incomplete/ : /changed/ }).waitFor();
  }
  await page.click("#btnCloseWorkfile");
  assert.equal(await page.isEnabled("#btnPortalPublishFinal"), true);

  const reopened = await restore(page.context(), file);
  assert.equal(await reopened.isEnabled("#btnPortalPublishFinal"), true);
  const copy = JSON.parse((await save(reopened)).buffer).data.work;
  assert.deepEqual(copy.results.scenarios.map(sc => sc.students), original.results.scenarios.map(sc => sc.students));
  assert.deepEqual(copy.appeals.baseline.students, original.appeals.baseline.students);
  assert.deepEqual(copy.appeals.appeals, original.appeals.appeals);
  assert.deepEqual(copy.appeals.results, original.appeals.results);
  const audit = reopened.locator("#btnS5DownloadFullAudit");
  assert.equal(await audit.locator("xpath=ancestor::*[@aria-label='Teaching files']").count(), 0);
  assert.match(await reopened.innerText("#s5AuditPrivacy"), /ranks.*priority.*marks.*appeal notes/);
  const [exported] = await Promise.all([reopened.waitForEvent("download"), audit.click()]);
  assert.match(exported.suggestedFilename(), /^Committee_Final_Audit_/);

  const count = await reopened.locator("#s5GroupTableBody tr").count();
  assert.ok(count >= 300);
  for (const [width, height] of [[1280, 720], [1920, 1080]]) {
    await reopened.setViewportSize({ width, height });
    // Wait for the sticky header to update the roster height before scrolling.
    await reopened.waitForFunction(() =>
      document.documentElement.style.getPropertyValue("--masthead-height") ===
        document.querySelector(".app-header").offsetHeight + "px");
    await verifyTable(reopened, "#s5PanelGroups", count);
    await reopened.click("#s5TabMaster");
    await verifyTable(reopened, "#s5PanelMaster", 120);
    await reopened.click("#s5TabGroups");
  }
  const input = reopened.locator("#s5GroupSearchInput");
  const references = await reopened.evaluateHandle(() => [
    ...document.querySelectorAll("#s5GroupChipBar button, #s5GroupSelect option, #s5GroupTableBody tr"),
  ]);
  await input.pressSequentially("260");
  assert.ok(await reopened.evaluate(nodes => nodes.every(el => el.isConnected), references));
  assert.ok(await input.evaluate(el => el === document.activeElement));
  await input.fill("260012");
  assert.ok(await reopened.locator("#s5GroupTableBody tr").count() < count);
  await input.fill("");
  assert.equal(await reopened.locator("#s5GroupTableBody tr").count(), count);

  await reopened.click("#btnStage2");
  await reopened.waitForSelector("#resultsSection");
  assert.equal(await reopened.isVisible("#resultsStaleTag"), false);
  const [round1] = await Promise.all([reopened.waitForEvent("download"), reopened.click("#btnDownloadXlsx")]);
  assert.match(round1.suggestedFilename(), /^Committee_Round1_Audit_/);
  const roster = await page.context().newPage();
  await roster.goto("/");
  await roster.click("#btnStage5");
  await roster.setInputFiles("#s5UploadFileInput", {
    name: round1.suggestedFilename(), buffer: await readFile(await round1.path()),
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  });
  await roster.waitForSelector('#s5SourcePill:text-is("Roster only")');
  assert.ok(await roster.isDisabled("#btnPortalPublishFinal"));
  assert.ok(await roster.isDisabled("#btnS5DownloadFullAudit"));
  assert.ok(await roster.isEnabled("#btnS5DownloadRosterXlsx"));
  const fromRoster = await restore(page.context(), await save(roster));
  assert.ok(await fromRoster.isDisabled("#btnPortalPublishFinal"));
  assert.equal(await fromRoster.locator("#s5MasterTableBody tr").count(), 120);
  await fromRoster.close();
  await roster.close();
  await reopened.click("#btnStage4");
  await reopened.click("#btnS2ToggleSetup");
  await reopened.fill("#s2M1CapInput", "42");
  await reopened.press("#s2M1CapInput", "Tab");
  await reopened.waitForSelector("#s4Outdated");
  const stale = await restore(page.context(), await save(reopened));
  assert.equal(await stale.isVisible("#s4Outdated"), true);
  await stale.click("#btnStage5");
  assert.ok(await stale.isDisabled("#btnPortalPublishFinal"));
  await stale.close();
  await reopened.close();
  console.log("Desktop text, workfile recovery, committee exports, roster scrolling and row reuse passed.");
};
