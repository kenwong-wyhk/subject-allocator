// Runs only on browser_workflow's disposable loopback server.
const assert = require("node:assert/strict");

module.exports = async function guidelines(page) {
  const year = "2026-2027";
  async function post(path, body = {}) {
    const res = await page.request.post("/api/" + path, { data: { target: "simulator", year, ...body } });
    const json = await res.json();
    assert.ok(res.ok(), json.error || path);
    return json;
  }
  const config = {
    annualSchedule: true, schoolYear: year,
    mockOpens: "2026-10-12T00:15:00Z", stage1Deadline: "2026-11-20T09:00:00Z",
    officialOpens: "2027-04-28T07:30:00Z", officialDeadline: "2027-05-21T09:00:00Z",
    appealOpens: "2027-07-15T06:30:00Z", stage2Deadline: "2027-07-31T09:00:00Z",
  };
  await post("student-portal/reset-sample", { seed_sample: false, include_results: false, include_final: false });
  await post("portal/push-config", { config });
  const field = name => page.locator('[data-field="' + name + '"]');
  const click = selector => page.locator(selector).click();
  const ready = () => page.waitForSelector("#guidePdf:enabled");
  const download = async (id, filename) => {
    const [result] = await Promise.all([page.waitForEvent("download"), click(id)]);
    assert.equal(result.suggestedFilename(), filename);
    assert.equal(await result.failure(), null);
  };
  await page.goto("/");
  await click("#btnGuidelines");
  await ready();
  assert.equal(await page.locator("#guidePages svg").count(), 2);
  assert.match(await page.innerText("#guideSchedule"), /12\/10\/2026 08:15/);
  assert.equal(await page.locator('#guideMode option[value="final"]').isDisabled(), true);
  for (const width of [1024, 1366, 1502]) {
    await page.setViewportSize({ width, height: 860 });
    for (const id of ["collectionTabs", "guideWorkbench", "guideFields", "guidePages"]) {
      assert.ok(await page.locator("#" + id).evaluate(e => e.scrollWidth <= e.clientWidth), id + " " + width);
    }
  }
  await page.selectOption("#guidePage", "2");
  await page.waitForFunction(() => document.getElementById("guidePages").scrollTop > 400);
  await page.selectOption("#guideZoom", "150");
  await page.selectOption("#guideZoom", "100");
  await page.selectOption("#guidePage", "1");
  await click('[data-action="add-event"]');
  await field("events.4.name").fill("Visit");
  await click('[data-action="remove-event"][data-arg="4"]');
  await click("#guidePolicy summary");
  await field("policy.core").fill("Every student takes four core subjects.");
  await click("#guideTable summary");
  await field("timetable.0.2").fill("8");
  await click('[data-action="add-subject"][data-arg="Core"]');
  await field("timetable.4.1").fill("Additional row");
  await click('[data-action="remove-subject"][data-arg="4"]');
  const days = ["2026-10-01", "2027-01-11", "2027-07-20", "2027-08-04"];
  for (const [i, day] of days.entries()) await field("events." + i + ".date").fill(day);
  await click("#guideReview");
  await ready();
  assert.match(await page.textContent("#guideChecks"), /Appeals cannot start/);
  assert.equal(await page.locator('#guideMode option[value="final"]').isDisabled(), true);
  await download("#guideWord", "F4_Guidelines_2026-2027_Draft.docx");
  await field("events.2.date").fill("2027-07-14");
  await field("events.2.time").fill("15:45");
  assert.equal(await page.isChecked("#guideReview"), false);
  await click("#guideReview");
  await ready();
  await page.selectOption("#guideMode", "final");
  await ready();
  await download("#guidePdf", "F4_Guidelines_2026-2027.pdf");
  await download("#guideWord", "F4_Guidelines_2026-2027.docx");
  await click("#guideSync");
  await page.waitForSelector('#guideNotice:has-text("synced")');
  const cloud = (await post("guidelines/shared")).current;
  assert.equal(cloud.draft.timetable[0][2], "8");
  assert.equal(cloud.draft.events[2].time, "15:45");
  await post("guidelines/sync", { draft: { ...cloud.draft, contact: "New committee contact" }, version: cloud.version });
  await field("policy.core").fill("Four core subjects for everyone.");
  await click("#guideSync");
  await page.waitForSelector("#guideDialog[open]");
  for (const section of await page.locator("#guideDialog fieldset").all()) {
    const keep = (await section.locator("legend").innerText()) === "Enquiries" ? "1" : "0";
    await section.locator('input[value="' + keep + '"]').check();
  }
  await click('#guideDialog button[type="submit"]');
  assert.equal(await field("contact").inputValue(), "New committee contact");
  assert.equal(await field("policy.core").inputValue(), "Four core subjects for everyone.");
  await click("#guideSync");
  await page.waitForSelector('#guideNotice:has-text("synced")');
  await click("#guideHistory");
  await click('#guideDialog [data-action="history"]');
  await click('#guideDialog [data-action="restore"][data-arg="1"]');
  await page.waitForSelector('#guideNotice:has-text("Restored")');
  assert.equal(await field("policy.core").inputValue(), "Every student takes four core subjects.");
  await page.route("**/api/guidelines/sync", r => r.abort());
  await click("#guideSync");
  await page.waitForSelector('#guideNotice:has-text("Saved locally")');
  await page.unroute("**/api/guidelines/sync");
  await page.reload();
  await click("#btnGuidelines");
  await ready();
  assert.equal(await field("policy.core").inputValue(), "Every student takes four core subjects.");
  await page.selectOption("#guideYear", "2027-2028");
  await page.waitForSelector('#guideNotice:has-text("Copied")');
  await ready();
  assert.equal(await field("events.0.date").inputValue(), "");
  assert.equal(await field("timetable.0.2").inputValue(), "8");
  assert.equal(await page.isChecked("#guideReview"), false);
  assert.equal(await page.locator('#guideMode option[value="final"]').isDisabled(), true);
  const settings = (await post("guidelines/context")).portal;
  assert.equal(settings.dates.appealOpens, "2027-07-15T14:30");
  // The simulator switches year. Old revisions should still show their original dates.
  await post("student-portal/reset-sample", { seed_sample: false, include_results: false, include_final: false });
  await page.selectOption("#guideYear", year);
  await page.waitForSelector('#guideNotice:has-text("dates saved with this draft")');
  await ready();
  assert.match(await page.innerText("#guideSchedule"), /12\/10\/2026 08:15/);
  assert.equal(await page.locator('#guideMode option[value="final"]').isDisabled(), true);
  // Concurrency also applies to two tabs editing the same local file.
  const local = (await post("guidelines/open")).current;
  await post("guidelines/save", { version: local.version, draft: { ...local.draft, contact: "Other local tab" } });
  await click("#guideContact summary");
  await field("contact").fill("Current tab");
  await click("#guideSave");
  await page.waitForSelector("#guideDialog[open]");
  assert.match(await page.innerText("#guideDialog"), /Other local tab/);
  await click('#guideDialog input[value="0"]');
  await click('#guideDialog button[type="submit"]');
  await click("#guideSave");
  await page.waitForSelector('#guideNotice:has-text("Saved on this computer")');
  assert.equal((await post("guidelines/open")).current.draft.contact, "Current tab");
  console.log("Guideline editing, downloads, manual merge, history, offline save and annual rollover passed.");
};
