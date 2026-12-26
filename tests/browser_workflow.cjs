// Optional browser regression checks. Run with Node, Playwright and Chromium installed:
// node tests/browser_workflow.cjs
// The application itself still runs with the Python standard library alone.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { readFile } = require("node:fs/promises");
const { createInterface } = require("node:readline");
const { chromium } = require("playwright");

async function exerciseStaff(page) {
  const click = (selector) => page.locator(selector).click();
  const wait = (selector) => page.locator(selector).first().waitFor();
  const visible = (selector) => page.locator(selector).isVisible();

  await page.goto("/");
  await wait("#s1PortalPanel");
  const stages = [
    "1. Collect choices", "2. Plan & allocate", "3. Review appeals",
    "4. Finalise results", "5. Publish & export",
  ];
  assert.equal(await page.locator(".stage-switcher button").count(), stages.length);
  for (const [index, name] of stages.entries()) {
    const button = page.getByRole("button", { name, exact: true });
    await button.click();
    assert.equal(await button.getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator(".stage-head__title:visible").innerText(), name);
    assert.equal(new URL(page.url()).hash, "#stage-" + (index + 1));
  }
  await click("#btnStage1");
  assert.equal(await visible("#thTopK"), false);
  const collection = page.getByRole("tablist", { name: "Collect choices" });
  const tabs = collection.getByRole("tab");
  assert.deepEqual(await tabs.allTextContents(), [
    "Student portal", "Import file", "Repeaters & exclusions", "Class offerings", "Demand summary", "Student guidelines",
  ]);
  const checkTab = async index => {
    const tab = tabs.nth(index);
    assert.equal(await tab.getAttribute("aria-selected"), "true");
    assert.equal(await collection.locator('[aria-selected="true"]').count(), 1);
    assert.equal(await collection.locator('button:not([tabindex="-1"])').count(), 1);
    assert.equal(await page.locator('#stage1Workspace [role="tabpanel"]:visible').count(), 1);
    assert.ok(await visible("#" + await tab.getAttribute("aria-controls")));
  };
  await checkTab(0);
  await page.fill("#officialDeadline", "2027-05-21");
  await page.fill("#officialDeadlineTime", "23:59");
  await tabs.first().focus();
  for (const [key, index] of [["ArrowRight", 1], ["ArrowRight", 2], ["End", 5], ["ArrowLeft", 4], ["Home", 0], ["ArrowLeft", 5], ["ArrowRight", 0]]) {
    await page.keyboard.press(key);
    await checkTab(index);
    assert.equal(await tabs.nth(index).evaluate(el => document.activeElement === el), true);
  }
  await click("#btnS1Repeaters");
  assert.ok(await visible("#s1RepeatersEmpty"));
  assert.ok(!await visible("#s1RepeatersGrid"));
  await click('#s1RepeatersEmpty [data-collection-tab="btnSourceFile"]');
  await checkTab(1);
  await click("#btnReviewDemand");
  await click('#emptyState [data-collection-tab="btnSourcePortal"]');
  await checkTab(0);
  assert.equal(await page.inputValue("#officialDeadline"), "2027-05-21");
  assert.equal(await page.inputValue("#officialDeadlineTime"), "23:59");
  await click("#btnLoadSampleTop");
  await wait("#s1DemandContent");
  await checkTab(4);
  await click("#btnS1Offerings");
  await checkTab(3);
  await wait("#subjectsConfigBody tr");

  for (const width of [1024, 1280, 1440, 1502, 1920, 1366]) {
    await page.setViewportSize({ width, height: 800 });
    assert.ok(await collection.evaluate(el => el.scrollWidth <= el.clientWidth), "Collection tabs fit at " + width);
    if (width <= 1120) {
      for (const columns of ["demand", "blocks", "classes"]) {
        await click(`#offeringColumns [data-columns="${columns}"]`);
        assert.equal(await page.locator(".offerings-wrap").evaluate(el => el.scrollWidth - el.clientWidth), 0,
          `${width}px ${columns} should fit`);
      }
    }
    assert.equal(await page.evaluate(() => document.body.scrollWidth), width);
    assert.equal(await page.locator(".stage-switcher").evaluate(el => el.scrollWidth - el.clientWidth), 0);
    // Narrow desktops can put the stage strip below the toolbar. The toolbar
    // itself should never wrap to a line of its own when a cohort is loaded.
    const aligned = await page.locator(".app-header__inner").evaluate(header => {
      const brand = header.querySelector(".brand").getBoundingClientRect();
      const actions = header.querySelector(".header-actions").getBoundingClientRect();
      return actions.top < brand.bottom && brand.top < actions.bottom;
    });
    assert.ok(aligned, "School name and workbench controls share the top row at " + width);
    for (const name of stages) {
      assert.equal(await page.getByRole("button", { name, exact: true }).isVisible(), true);
    }
  }

  await click("#btnContinueStage2");
  await click("#btnToggleQuickOfferings");
  const first = page.locator('[data-quick-subj-idx="0"]');
  const original = await first.inputValue();
  await first.fill("19");
  await first.press("Tab");
  assert.equal(await first.inputValue(), "15");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.quickSubjIdx), "1");
  await first.fill(original);
  await first.press("Tab");
  await click("#btnEditOfferingsStage1");
  await checkTab(3);
  const secondName = page.locator('[data-block-idx="1"]');
  await secondName.fill("x1");
  await click("#btnReviewDemand");
  await click("#btnStage2");
  await click("#btnRunOptimize");
  await checkTab(3);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.blockIdx), "1");
  await secondName.fill("X2");
  await click("#btnStage2");
  // Start from a known mode even when the sample includes a marksheet.
  await click("#btnModeCohort");
  assert.equal(await page.locator("#btnModeCohort").getAttribute("aria-pressed"), "true");
  // Delay the response deterministically while changing the allocation mode.
  let finish;
  const release = new Promise(resolve => { finish = resolve; });
  await page.route("**/api/solve", async route => {
    await release;
    await route.fulfill({ json: {} });
  }, { times: 1 });
  await Promise.all([page.waitForRequest("**/api/solve"), click("#btnRunOptimize")]);
  await click("#btnModeMerit");
  finish();
  await wait('#globalAlertMessage:has-text("Inputs changed")');
  assert.equal(await visible("#resultsSection"), false);
  await click("#btnModeCohort");
  await click("#btnRunOptimize");
  await wait("#resultsSection");
  await page.locator("#tabSummary").press("ArrowRight");
  assert.equal(await visible("#panelStudents"), true);
  await page.locator("#tabStudents").press("Home");
  assert.equal(await visible("#panelSummary"), true);

  const [file] = await Promise.all([page.waitForEvent("download"), click("#btnDownloadXlsx")]);
  assert.equal(await file.failure(), null);
  await click("#btnProceedStage2");
  await wait("#s2AppealsBand");
  await click("#btnProceedStage4");
  await click("#btnS2RunOptimize");
  await wait("#s2ResultsSection");
  await click("#btnStage2");
  // Carrying the same scenario twice should preserve the final result.
  await click("#btnProceedStage2");
  await click("#btnStage4");
  assert.equal(await visible("#s2ResultsSection"), true);
  await click("#btnS2ToggleSetup");
  const finalCap = page.locator("#s2M1CapInput");
  const initialM1 = await page.inputValue("#m1CapInput");
  await finalCap.fill("42");
  await finalCap.press("Tab");
  assert.equal(await visible("#s4Outdated"), true);
  assert.equal(await page.inputValue("#m1CapInput"), initialM1);
  await finalCap.fill(initialM1);
  await finalCap.press("Tab");
  assert.equal(await visible("#s2ResultsSection"), true);
  await click("#btnStage2");
  const selected = await page.locator(".scenario-btn[aria-pressed=true]").getAttribute("data-slug");
  page.once("dialog", dialog => dialog.dismiss());
  await page.locator(".scenario-btn[aria-pressed=false]").first().click();
  assert.equal(await page.locator(".scenario-btn[aria-pressed=true]").getAttribute("data-slug"), selected);
  await click("#btnStage4");
  await click("#btnProceedStage5");
  await wait("#s5RosterPanel");
  const [roster] = await Promise.all([page.waitForEvent("download"), click("#btnS5DownloadRosterXlsx")]);
  assert.equal(await roster.failure(), null);
  assert.match(roster.suggestedFilename(), /\.xlsx$/);

  await click("#btnStage1");
  const cap = page.locator('[data-field="max_class_size"]').first();
  const originalCap = await cap.inputValue();
  await cap.fill("28");
  await cap.press("Tab");
  await click("#btnStage2");
  assert.equal(await page.isDisabled("#btnDownloadXlsx"), true);
  await click("#btnStage3");
  assert.equal(await page.isDisabled("#btnPortalPublishRound1"), true);
  await click("#btnStage5");
  assert.equal(await visible("#s5Outdated"), true);

  // Undoing a setup change should restore the original solution and all linked work.
  await click("#btnStage1");
  await cap.fill(originalCap);
  await cap.press("Tab");
  await click("#btnStage2");
  assert.equal(await page.isDisabled("#btnDownloadXlsx"), false);
  await click("#btnStage5");
  assert.equal(await visible("#s5RosterPanel"), true);
  assert.equal(await visible("#s5Outdated"), false);

  await click("#btnStage3");
  page.once("dialog", dialog => dialog.accept());
  if (!await visible("#s2Round1Dropzone")) await click("#appealSource > summary");
  await page.setInputFiles("#s2Round1FileInput", {
    name: file.suggestedFilename(),
    mimeType: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    buffer: await readFile(await file.path()),
  });
  if (!await visible("#s2BaselineMeta")) await click("#appealSource > summary");
  await wait('#s2BaselineMeta:has-text("Uploaded file")');
  await page.fill("#portalS2DeadlineInput", "2031-01-02");
  await page.fill("#portalS2DeadlineInputTime", "00:00");
  const [publish] = await Promise.all([
    page.waitForRequest("**/api/portal/publish-round1"),
    click("#btnPortalPublishRound1").then(() => click("#confirmRelease")),
  ]);
  const body = publish.postDataJSON();
  assert.ok(body.baseline && !body.scenario);
  assert.equal(body.target, "simulator");
  assert.equal(body.stage2_deadline, "2031-01-01T16:00:00.000Z");
  await wait('#portalFeedbackTitle:has-text("Round 1 published")');
  const portal = await page.context().newPage();
  await portal.setViewportSize({ width: 320, height: 720 });
  await portal.goto("/student");
  await portal.locator("#deadlineDateText").waitFor({ timeout: 5000 });
  assert.match(await portal.innerText("#deadlineDateText"), /00:00 HKT/);
  assert.equal(await portal.evaluate(() => document.body.scrollWidth), 320);
  await portal.close();

  await click("#btnStage1");
  const cancel = page.waitForEvent("dialog").then(dialog => dialog.dismiss());
  await Promise.all([cancel, click("#btnLoadSampleTop")]);
  await click("#btnStage3");
  assert.equal(await visible("#s2BaselineMeta >> text=Uploaded file"), true);

  page.once("dialog", dialog => dialog.accept());
  await click("#btnS2LoadSample");
  await wait("[data-edit-idx]");
  await click("#btnStage4");
  await click("#btnS2RunOptimize");
  await wait("#s2ResultsSection");
  await click("#btnS2ToggleSetup");
  await page.selectOption('[data-override-idx="0"]', "force_reject");
  assert.equal(await visible("#s4Outdated"), true);
  assert.equal(await visible("#s2ResultsSection"), false);
  await click("#btnStage5");
  assert.equal(await visible("#s5Outdated"), true);
  assert.equal(await page.isDisabled("#btnPortalPublishFinal"), true);
  assert.equal(await visible("#s5RosterPanel"), false);
  await click("#btnRegenerate");
  await click("#btnS2RunOptimize");
  await wait("#s2ResultsSection");
  await click("#btnProceedStage5");
  assert.equal(await visible("#s5RosterPanel"), true);
  const [finalPublish] = await Promise.all([
    page.waitForRequest("**/api/portal/publish-final"),
    click("#btnPortalPublishFinal").then(() => click("#confirmRelease")),
  ]);
  assert.equal(finalPublish.postDataJSON().target, "simulator");
  await wait('#portalFeedbackTitle:has-text("Final results published")');
  await wait('#s5PublishStatusTag:text-is("Published")');
  await click("#btnS5SourceRound1");
  assert.equal(await page.innerText("#s5PublishStatusTag"), "Different result published");
  await click("#btnS5SourceFinal");
  assert.equal(await page.innerText("#s5PublishStatusTag"), "Published");

  await click("#btnStage1");
  page.once("dialog", dialog => dialog.accept());
  await click("#btnLoadSampleTop");
  await page.locator("#btnStage4.is-complete").waitFor({ state: "detached" });
  await click("#btnStage5");
  assert.equal(await visible("#s5EmptyState"), true);

  await click("#btnStagePortal");
  await click("#btnPortalTargetFirebase");
  await click("#btnPortalRefreshModal");
  await wait('#portalModalFeedback[role="alert"]');
  await click("#btnPortalTargetSim");
  await click("#btnSimSeedStage1");
  await wait('#portalModalFeedbackTitle:has-text("Demo choices seeded")');
  await page.keyboard.press("Escape");
  assert.equal(await visible("#portalWorkspace"), false);
}

async function exerciseStudent(page) {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/student");
  const row = i => page.locator(`.rank-row[data-index="${i}"]`);
  const first = row(0);
  await first.waitFor();
  assert.equal(await page.locator("#rankList select, #rankList button").count(), 0);
  assert.equal(await first.locator(".rank-row__number").innerText(), "1st");
  const subject = await page.locator('[data-index="0"] .rank-row__subject span').first().innerText();
  await first.press("ArrowDown");
  assert.equal(await page.evaluate(() => document.activeElement.dataset.index), "1");
  assert.equal(await page.locator("#s1SubmitHelper").innerText(), "Unsaved changes");
  await page.reload();
  await first.waitFor();
  assert.equal(await page.innerText("#s1SubmitHelper"), "Unsaved changes");
  await row(1).press("ArrowUp");
  assert.notEqual(await page.innerText("#s1SubmitHelper"), "Unsaved changes");
  await first.dragTo(row(1));
  assert.ok((await page.locator("#rankAnnouncement").textContent()).includes(subject));
  await page.selectOption("#ext3Select", { index: 1 });
  assert.match(await page.innerText("#ext3Helper"), /1 free block/);
  await page.uncheck("#s1ParentDiscussedCheck");
  await page.click("#btnSubmitStage1");
  assert.equal(await page.isVisible("#s1ConsentError"), true);
  await page.check("#s1ParentDiscussedCheck");
  await page.click("#btnSubmitStage1");
  await page.locator("#s1SubmitHelper").filter({ hasText: /^Saved/ }).waitFor();
  await page.reload();
  await first.waitFor();
  assert.equal(await page.locator('[data-index="1"] .rank-row__subject span').first().innerText(), subject);

  // A returning student can receive a fresh script with the previous cached HTML.
  await page.route("**/student", async route => {
    const response = await route.fetch();
    const body = (await response.text()).replace('id="ext3Helper"', "").replace('id="rankAnnouncement"', "");
    await route.fulfill({ response, body });
  }, { times: 1 });
  await page.goto("/student");
  await first.waitFor();
  assert.equal(await page.locator("#ext3Helper, #rankAnnouncement").count(), 0);
  await first.press("ArrowDown");
  assert.equal(await page.innerText("#s1SubmitHelper"), "Unsaved changes");
  assert.match(await page.innerText("#ext3Select + .field__helper"), /1 free block/);
}

async function main() {
  // Use a new in-memory simulator and an ephemeral loopback port for each run.
  const server = spawn(process.env.PYTHON || (process.platform === "win32" ? "python" : "python3"), ["-c", `
import tempfile
import sys
import threading
from pathlib import Path
import app
with tempfile.TemporaryDirectory() as root:
    with app.create_server(port=0, quiet=True, portal_config_path=Path(root)/"test.json",
                           portal_backups_dir=Path(root)/"backups") as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        print(server.server_port, flush=True)
        # Advance only the test server's school calendar, never the computer clock.
        from datetime import datetime
        for line in sys.stdin:
            instant = datetime.fromisoformat(line.strip())
            app.cycle.now = lambda: instant
            print("advanced", flush=True)
        server.shutdown()
`], { cwd: __dirname + "/..", stdio: ["pipe", "pipe", "inherit"] });
  let browser;
  try {
    const lines = createInterface({ input: server.stdout });
    const { value: port } = await lines[Symbol.asyncIterator]().next();
    assert.ok(port, "Preview server did not start");
    const baseURL = "http://127.0.0.1:" + port;
    browser = await chromium.launch();
    const context = await browser.newContext({ baseURL, timezoneId: "America/New_York" });
    context.setDefaultTimeout(20000);
    const page = await context.newPage();
    const errors = [];
    context.on("weberror", err => errors.push(err.error().message));
    context.on("response", response => {
      if (response.status() >= 400) console.error(response.status(), response.url());
    });
    await context.route("**/*", route => {
      const req = route.request();
      if (new URL(req.url()).origin !== baseURL || req.postDataJSON()?.target === "firebase") {
        return route.abort();
      }
      return route.continue();
    });
    await exerciseStaff(page);
    await exerciseStudent(page);
    await require("./workbench_integrity.cjs")(await context.newPage());
    await require("./desktop_recovery.cjs")(await context.newPage());
    await require("./student_recovery.cjs")(await context.newPage());
    const year = await browser.newContext({ baseURL, timezoneId: "America/New_York" });
    year.setDefaultTimeout(12000);
    year.on("weberror", err => { console.error(err.message); errors.push(err.message); });
    await year.route("**/*", route => new URL(route.request().url()).origin === baseURL &&
      route.request().postDataJSON()?.target !== "firebase" ? route.continue() : route.abort());
    const annualConfig = await require("./annual_selection.cjs")(await year.newPage(), async datetime => {
      const advanced = new Promise(resolve => lines.once("line", resolve));
      server.stdin.write(datetime + "\n");
      assert.equal(await advanced, "advanced");
      await year.clock.setFixedTime(new Date(datetime));
    });
    await year.close();
    await require("./guidelines.cjs")(await context.newPage());
    if (process.env.FIRESTORE_EMULATOR_HOST) {
      await require("./firestore_workflow.cjs")(await context.newPage(), process.env.FIRESTORE_EMULATOR_HOST, annualConfig);
    }
    assert.deepEqual(errors, []);
    console.log("Staff and student browser checks passed.");
  } finally {
    server.stdin.end();
    await browser?.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
