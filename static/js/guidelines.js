// Teacher-only editor. Each archive belongs to one selected portal and school year.
const $ = id => document.getElementById(id);
const policyNames = {
  core: "Core subjects", dropping: "Dropping an elective", applied: "Applied Learning",
  languages: "Other languages", criteria: "Selection criteria", decision: "Final decision",
};
const eventKinds = { talk: "Talk", mock: "Mock result", july: "July allocation", final: "Confirmed result", custom: "Other event" };
const timetableGroups = ["Core", "Electives", "Other learning experiences"];
const yearOf = n => `${n}-${n + 1}`;
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const scope = c => c.target + ":" + (c.project_id || "");
const dateText = v => v ? v.slice(0, 10).split("-").reverse().join("/") + v.slice(10).replace("T", " ") : "Not set";
const savedTime = v => new Date(v).toLocaleString("en-GB", {
  timeZone: "Asia/Hong_Kong", dateStyle: "medium", timeStyle: "short", hour12: false,
});

export function createGuidelines({ context, getPortalRequestAuth, escapeHtml: h, openPortal }) {
  const files = new Map();
  const dialog = $("guideDialog");
  let file, busy = false, timer, sequence = 0, reopen = false;
  const cloud = () => file.target === "firebase" ? "Firebase" : "Simulator";
  function notice(text = "") {
    $("guideNotice").hidden = !text;
    $("guideNotice").textContent = text;
  }
  function status() {
    $("guideState").textContent = file.dirty ? "Unsaved changes" :
      file.version ? `Saved locally · v${file.version}` : "New draft";
    $("guideSource").textContent = cloud();
  }

  async function request(action, params = {}) {
    const { year, target, project_id } = file;
    const shared = ["context", "shared", "sync"].includes(action) || params.shared || (action === "export" && params.final);
    const auth = shared ? await getPortalRequestAuth() : {};
    if (shared && (scope(auth) !== scope(file) || scope(context()) !== scope(file))) {
      throw new Error("The portal changed. Reopen Student guidelines.");
    }
    const result = await fetch("/api/guidelines/" + action, {
      method: "POST", headers: { "Content-Type": "application/json", ...auth.headers },
      body: JSON.stringify({ ...params, year, target, project_id }),
    });
    if (!result.ok) throw new Error((await result.json()).error || "Could not load the guideline.");
    return action === "export" ? result.blob() : result.json();
  }

  async function run(fn) {
    if (busy) return;
    busy = true;
    $("guideWorkbench").inert = true;
    try {
      await fn();
    } catch (err) {
      if (dialog.open) dialog.close();
      if (!file?.draft) $("guideLoading").textContent = err.message;
      else notice(err.message);
    } finally {
      $("guideWorkbench").inert = false;
      busy = false;
      if (reopen) { reopen = false; open(); }
    }
  }

  function field(label, path, value, { type = "text", max = 240, rows, compact = false, placeholder = "" } = {}) {
    const attrs = `data-field="${path}" aria-label="${h(label)}" maxlength="${max}" placeholder="${h(placeholder)}"`;
    const input = rows ? `<textarea class="textarea" rows="${rows}" ${attrs}>${h(value)}</textarea>`
      : `<input class="input" type="${type}" ${attrs} value="${h(value)}">`;
    return compact ? input : `<label class="guide-field"><span>${h(label)}</span>${input}</label>`;
  }
  const button = (action, text, arg = "") =>
    `<button type="button" class="btn btn--sm btn--ghost" data-action="${action}" data-arg="${h(arg)}">${h(text)}</button>`;
  function section(id, title, body, opened) {
    return `<details id="${id}" ${opened ? "open" : ""}><summary>${h(title)}</summary><div>${body}</div></details>`;
  }
  function schedule(p) {
    const groups = [["Mock choices", "mockOpens", "stage1Deadline"], ["Official choices", "officialOpens", "officialDeadline"],
      ["Appeals", "appealOpens", "stage2Deadline"]];
    return `<table aria-label="Saved portal dates in Hong Kong time"><thead>
      <tr><th>Stage</th><th>Opens</th><th>Deadline</th></tr></thead><tbody>
      ${groups.map(([name, a, b]) => `<tr><th scope="row">${name}</th>
        <td>${!p.dates[a] && a === "appealOpens" && p.saved ? "On publication" : h(dateText(p.dates[a]))}</td>
        <td>${h(dateText(p.dates[b]))}</td></tr>`).join("")}</tbody></table>
      <div class="guide-line">${button("portal", "Edit in Student portal")}${button("refresh", "Refresh dates")}</div>`;
  }
  function events(items) {
    return items.map((e, i) => `<div class="guide-event">
      <div class="guide-line">
        <select class="select select--sm" aria-label="Event ${i+1} type" data-field="events.${i}.kind">
          ${Object.entries(eventKinds).map(([key, label]) => `<option value="${key}" ${key === e.kind ? "selected" : ""}
            ${key !== "custom" && key !== e.kind && items.some(x => x.kind === key) ? "disabled" : ""}>${label}</option>`).join("")}
        </select>${button("remove-event", "Remove", i)}
      </div>
      <div class="guide-datetime">
      ${field("Event " + (i+1), `events.${i}.name`, e.name, { compact: true, placeholder: "Event name" })}
      ${field("Event " + (i+1) + " date", `events.${i}.date`, e.date, { type: "date", compact: true })}
      ${field("Event " + (i+1) + " time", `events.${i}.time`, e.time, { compact: true, max: 5, placeholder: "HH:mm" })}
      </div>
      ${field("Student action for event " + (i+1), `events.${i}.action`, e.action, { rows: 2, compact: true, placeholder: "What should students do?" })}
      </div>`).join("") + (items.length < 20 ? button("add-event", "Add event") : "");
  }
  function timetable(d) {
    return `<div class="guide-line"><span id="guideReference">${h(d.source)}</span>${button("blocks", "Check previous allocation")}</div>
      ${field("Reference school year", "referenceYear", d.referenceYear, { max: 9 })}
      ${timetableGroups.map(group => `<h4>${group}</h4>
        <div class="guide-subject"><span>Subject or block</span><span>Periods</span></div>
        ${d.timetable.map(([g, name, periods], i) => g !== group ? "" : `<div class="guide-subject">
          ${field("Subject " + (i+1), `timetable.${i}.1`, name, { compact: true, rows: g === "Electives" ? 3 : 2, max: 480 })}
          ${field("Periods per cycle " + (i+1), `timetable.${i}.2`, periods, { compact: true, max: 24 })}
          ${d.timetable.length > 1 ? button("remove-subject", "Remove", i) : ""}
        </div>`).join("")}
        ${d.timetable.length < 30 ? button("add-subject", "Add row", group) : ""}`).join("")}`;
  }
  function render(reset = false) {
    const d = file.draft;
    const fields = $("guideFields");
    const opened = id => reset ? ["guideSchedule", "guideEvents"].includes(id) : $(id)?.open;
    fields.innerHTML = [
      ["guideSchedule", "Portal dates · HKT", schedule(d.portal)],
      ["guideEvents", "School events", `<p>Dates use Hong Kong time. Leave the time blank for an all-day event.</p>${events(d.events)}`],
      ["guidePolicy", "Selection policy", Object.entries(policyNames).map(([key, name]) =>
        field(name, "policy." + key, d.policy[key], { rows: Math.max(2, Math.ceil(d.policy[key].length / 46)), max: 1800 })).join("")],
      ["guideTable", "Reference timetable", timetable(d)],
      ["guideContact", "Enquiries", field("Contact details", "contact", d.contact, { rows: 2 })],
    ].map(([id, name, body]) => section(id, name, body, opened(id))).join("");
    $("guideReview").checked = d.reviewed;
    if (reset) {
      $("guideMode").value = "draft";
      $("guidePages").scrollTop = 0;
      $("guideChecks").open = false;
    }
    status();
    preview();
  }
  function changed(redraw = false, reviewed = false) {
    file.dirty = true;
    file.draft.reviewed = reviewed;
    $("guideReview").checked = reviewed;
    $("guideMode").value = "draft";
    notice();
    if (redraw) render();
    else {
      status();
      preview(240);
    }
  }

  function draw(layout) {
    function op(item) {
      const { kind, x, y, w, h: height, color, asset, text, bold, size } = item;
      if (kind === "text") return `<text x="${x}" y="${y}" fill="${color}" font-size="${size}" font-weight="${bold ? 700 : 400}">${h(text)}</text>`;
      const box = `x="${x}" y="${y}" width="${w}" height="${height}"`;
      return kind === "rect" ? `<rect ${box} fill="${color}"/>` : `<image ${box} href="${layout.assets[asset]}"/>`;
    }
    $("guidePages").innerHTML = layout.pages.map((items, i) =>
      `<svg role="img" aria-label="Page ${i+1}" viewBox="0 0 ${layout.width} ${layout.height}" font-family="Arial, sans-serif">${items.map(op).join("")}</svg>`
    ).join("");
  }
  function checks(issues) {
    const root = $("guideChecks");
    root.querySelector("summary").textContent = issues.length
      ? `${issues.length} ${issues.length === 1 ? "item" : "items"} to review before final download` : "Ready for final download";
    root.querySelector("ul").innerHTML = issues.map(v => `<li>${h(v)}</li>`).join("");
    root.classList.toggle("is-clear", issues.length === 0);
    $("guideMode").options[1].disabled = issues.length > 0;
  }
  function preview(delay = 0) {
    const id = ++sequence;
    clearTimeout(timer);
    $("guideWord").disabled = $("guidePdf").disabled = true;
    $("guideMode").disabled = true;
    timer = setTimeout(async () => {
      try {
        const { layout, checks: issues } = await request("preview", { draft: file.draft, final: $("guideMode").value === "final" });
        if (id !== sequence) return;
        if (!file.connected) issues.push("Refresh the saved portal dates when connected.");
        checks([...issues, ...layout.issues.filter(issue => issue !== layout.pdfIssue)]);
        draw(layout);
        $("guideMode").disabled = false;
        $("guideWord").disabled = layout.overflow;
        $("guidePdf").disabled = layout.overflow || !!layout.pdfIssue;
        if (layout.issues.length) notice(layout.issues.join(" "));
      } catch (err) {
        if (id !== sequence) return;
        checks([err.message]);
        $("guidePages").textContent = err.message;
      }
    }, delay);
  }

  function setYears(years) {
    const n = Number(file.year.slice(0, 4));
    const options = new Set([...years, file.year, context().year, yearOf(n+1)]);
    if (n > 2000) options.add(yearOf(n-1));
    for (const f of files.values()) if (scope(f) === scope(file)) options.add(f.year);
    $("guideYear").innerHTML = [...options].filter(y => /^20\d\d-\d{4}$/.test(y)).sort().map(y =>
      `<option value="${y}" ${y === file.year ? "selected" : ""}>${y}</option>`).join("");
  }

  async function refresh({ initial = false, blocks = false } = {}) {
    let data;
    try {
      data = await request("context", { blocks, ...(blocks ? { draft: file.draft } : {}) });
    } catch (err) {
      file.connected = false;
      notice("Using a local draft. " + err.message);
      return;
    }
    file.connected = true;
    const d = file.draft;
    if (!data.portal.saved && d.portal.saved) {
      // A different year can be active now. Never erase archived dates.
      file.connected = false;
      notice("Showing the dates saved with this draft. The portal has no current schedule for this year.");
    } else if (!same(d.portal, data.portal)) {
      d.portal = data.portal;
      d.reviewed = false;
      if (!initial) file.dirty = true;
      if (!initial) notice("Portal settings updated. Check the dates before downloading a final copy.");
    }
    if (blocks && data.timetable && (initial || window.confirm("Replace elective rows with the previous confirmed allocation? Core and other learning periods will stay as entered."))) {
      Object.assign(d, { timetable: data.timetable, referenceYear: file.year, source: "Confirmed allocation", reviewed: false });
      if (!initial) file.dirty = true;
      notice("Elective blocks came from the previous confirmed allocation. Check the periods per cycle.");
    } else if (!initial && blocks && !data.timetable) {
      notice("No previous confirmed allocation found. You can edit the reference timetable below.");
    }
  }

  async function open(year) {
    if (busy) { reopen = true; return; }
    return run(async () => {
      const c = context();
      const targetChanged = !file || scope(c) !== scope(file);
      year ||= targetChanged ? c.year : file.year;
      if (!/^20\d\d-\d{4}$/.test(year)) year = "2026-2027";
      const key = scope(c) + ":" + year;
      const cached = files.get(key);
      const reset = cached !== file || !file;
      clearTimeout(timer);
      sequence++;
      $("guideLoading").hidden = !reset;
      $("guideLoading").textContent = "Loading guidelines…";
      $("guideWorkbench").hidden = reset;
      if (dialog.open) dialog.close();
      notice();
      file = cached || { ...c, year, version: 0, cloudVersion: 0, dirty: false };
      const local = await request("open");
      let shared;
      try {
        shared = await request("shared");
      } catch (err) {
        notice("Shared history unavailable. " + err.message);
      }
      const saved = local.current || shared?.current;
      if (!cached || !cached.dirty) {
        file.version = local.current?.version || 0;
        file.cloudVersion = saved?.cloudVersion || 0;
        file.draft = saved?.draft || (local.carried ? local.initial : shared?.initial || local.initial);
        file.dirty = !local.current && !!saved;
        if (!saved && (local.carried || shared?.carried)) {
          notice("Copied last year’s wording and timetable. Enter this year’s event dates and check the portal schedule.");
        }
      }
      files.set(key, file);
      setYears([...local.years, ...(shared?.years || [])]);
      const initial = !saved && !cached;
      await refresh({ initial, blocks: initial });
      $("guideLoading").hidden = true;
      $("guideWorkbench").hidden = false;
      render(reset);
      if (shared?.current && shared.current.version !== file.cloudVersion) {
        if (same(shared.current.draft, file.draft)) file.cloudVersion = shared.current.version;
        else compare(shared.current, true);
      }
    });
  }

  function showDialog(title, content) {
    dialog.innerHTML = `<div class="guide-line"><h2 id="guideDialogTitle">${h(title)}</h2>${button("close", "Close")}</div>${content}`;
    if (!dialog.open) dialog.showModal();
  }

  function compare(other, shared) {
    if (!other) {
      // A simulator restart can clear its history. Require another explicit sync.
      file.cloudVersion = 0;
      file.dirty = true;
      status();
      notice("The shared archive is empty. Save & sync again to create its first version.");
      return;
    }
    const groups = [
      ...Object.entries(policyNames).map(([key, label]) => [label, d => d.policy[key], (d, v) => d.policy[key] = v]),
      ["Enquiries", d => d.contact, (d, v) => d.contact = v],
      ["School events", d => d.events, (d, v) => d.events = v],
      ["Reference timetable", d => ({ timetable: d.timetable, source: d.source, referenceYear: d.referenceYear }), Object.assign],
    ];
    const diff = groups.filter(([, get]) => !same(get(file.draft), get(other.draft)));
    function describe(v) {
      if (typeof v === "string") return v;
      if (Array.isArray(v)) return v.map(e => [e.name, eventKinds[e.kind], e.date, e.time, e.action].join(" ")).join("\n");
      return [v.referenceYear, v.source, ...v.timetable.map(r => r.join(" · "))].join("\n");
    }
    const label = shared ? cloud() : "Local file";
    notice(`${label} has a newer version. Review it before saving again.`);
    showDialog("Compare changes", `<p>${label} v${other.version} was saved on ${h(savedTime(other.savedAt))} HKT.
      Choose which wording to keep. The portal provides the dates. You’ll need to confirm the details again.</p>
      <form>${diff.map(([title, get], i) => `<fieldset><legend>${title}</legend><div class="guide-two">
        ${[file.draft, other.draft].map((d, j) => `<label><input type="radio" name="change${i}" value="${j}" required>
          <b>${j ? label : "My draft"}</b><span>${h(describe(get(d)))}</span></label>`).join("")}
      </div></fieldset>`).join("") || "<p>The editable text matches.</p>"}
      <button class="btn btn--primary" type="submit">Apply to draft</button></form>`);
    dialog.querySelector("form").onsubmit = e => {
      e.preventDefault();
      const choices = new FormData(e.target);
      diff.forEach(([, get, put], i) => {
        if (choices.get("change" + i) === "1") put(file.draft, get(other.draft));
      });
      if (!shared) file.version = other.version;
      file.cloudVersion = other.cloudVersion;
      dialog.close();
      changed(true);
      notice("Changes combined. Check your draft and save it when ready.");
    };
  }

  async function saveLocal() {
    if (!file.dirty && file.version) return true;
    const { conflict, current } = await request("save", {
      draft: file.draft, version: file.version, cloudVersion: file.cloudVersion,
    });
    if (conflict) { compare(current, false); return false; }
    file.version = current.version;
    file.dirty = false;
    status();
    return true;
  }

  async function sync() {
    if (!await saveLocal()) return;
    let result;
    try {
      result = await request("sync", { draft: file.draft, version: file.cloudVersion });
    } catch (err) {
      notice("Saved locally. Sync again when connected. " + err.message);
      return;
    }
    if (result.conflict) { compare(result.current, true); return; }
    file.cloudVersion = result.current.version;
    file.dirty = true;
    if (await saveLocal()) notice(`Saved locally and synced to ${cloud()} · v${file.cloudVersion}.`);
  }

  async function history(shared = false) {
    const { versions } = await request("history", { shared });
    showDialog(`Version history · ${file.year}`, `<div class="guide-line">
      <b>${shared ? cloud() : "Local"} versions · HKT</b>${button("history", shared ? "View local" : "View " + cloud(), shared ? "" : "shared")}</div>
      ${versions.map(v => `<div class="guide-line"><span>v${v.version} · ${h(savedTime(v.savedAt))}</span>
        ${button("restore", "Restore as draft", v.version)}</div>`).join("") || "<p>No versions saved here yet.</p>"}`);
    dialog.dataset.shared = String(shared);
  }
  async function restore(version) {
    if (file.dirty && !window.confirm("Replace your unsaved changes with this version?")) return;
    const result = await request("version", { version, shared: dialog.dataset.shared === "true" });
    if (!result.current) throw new Error("This version is no longer available.");
    file.draft = { ...result.current.draft, portal: file.draft.portal };
    dialog.close();
    changed(true);
    notice("Restored as a draft with the current portal dates. Save to create a new version.");
  }
  async function download(format) {
    const final = $("guideMode").value === "final";
    let blob;
    try {
      blob = await request("export", { draft: file.draft, final, format });
    } catch (err) {
      if (final) {
        file.connected = false;
        $("guideMode").value = "draft";
        preview();
      }
      throw err;
    }
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `F4_Guidelines_${file.year}${final ? "" : "_Draft"}.${format}`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 30000);
  }

  $("guideFields").addEventListener("input", e => {
    const path = e.target.dataset.field?.split(".");
    if (!path) return;
    const name = path.pop();
    const obj = path.reduce((value, key) => value[key], file.draft);
    obj[name] = e.target.value;
    if (path[0] === "timetable" || name === "referenceYear") {
      $("guideReference").textContent = file.draft.source = "Edited timetable";
    }
    changed(name === "kind");
  });
  $("s1GuidelinesPanel").addEventListener("click", e => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const { action, arg } = btn.dataset;
    const d = file.draft;
    const handlers = {
      close: () => dialog.close(),
      portal: openPortal,
      refresh: () => run(async () => { notice(); await refresh(); render(); }),
      blocks: () => run(async () => { await refresh({ blocks: true }); render(); }),
      "remove-event": () => { d.events.splice(Number(arg), 1); changed(true); },
      "add-event": () => {
        d.events.push({ kind: "custom", name: "", date: "", time: "", action: "" });
        changed(true);
        $("guideEvents").querySelector(`[data-field="events.${d.events.length-1}.name"]`).focus();
      },
      "remove-subject": () => { d.timetable.splice(Number(arg), 1); d.source = "Edited timetable"; changed(true); },
      "add-subject": () => {
        const i = d.timetable.filter(r => timetableGroups.indexOf(r[0]) <= timetableGroups.indexOf(arg)).length;
        d.timetable.splice(i, 0, [arg, "", ""]);
        d.source = "Edited timetable";
        changed(true);
        $("guideTable").querySelector(`[data-field="timetable.${i}.1"]`).focus();
      },
      history: () => run(() => history(arg === "shared")),
      restore: () => run(() => restore(Number(arg))),
    };
    handlers[action]?.();
  });
  $("guideYear").onchange = async e => {
    const next = e.target.value;
    if (file.dirty) {
      e.target.value = file.year;
      await run(saveLocal);
      if (file.dirty) return;
    }
    await open(next);
  };
  $("guideHistory").onclick = () => run(() => history());
  $("guideSave").onclick = () => run(async () => { if (await saveLocal()) notice("Saved on this computer."); });
  $("guideSync").onclick = () => run(sync);
  $("guideReview").onchange = e => changed(false, e.target.checked);
  $("guideMode").onchange = () => preview();
  $("guideWord").onclick = () => run(() => download("docx"));
  $("guidePdf").onclick = () => run(() => download("pdf"));
  $("guidePage").onchange = e => {
    const pages = $("guidePages");
    const page = pages.children[e.target.selectedIndex];
    if (page) pages.scrollTop += page.getBoundingClientRect().top - pages.getBoundingClientRect().top - 16;
  };
  $("guidePages").onscroll = e => {
    const pages = e.target;
    const second = pages.children[1]?.getBoundingClientRect().top;
    $("guidePage").selectedIndex = second < pages.getBoundingClientRect().top + pages.clientHeight / 2 ? 1 : 0;
  };
  $("guideZoom").onchange = e => {
    $("guidePages").style.setProperty("--page-width", e.target.value + "%");
    $("guidePage").dispatchEvent(new Event("change"));
  };
  window.addEventListener("beforeunload", e => {
    if (![...files.values()].some(f => f.dirty)) return;
    e.preventDefault();
    e.returnValue = true;
  });
  return { open };
}
