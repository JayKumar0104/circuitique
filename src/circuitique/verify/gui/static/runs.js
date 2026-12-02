// Verify, Results, Coverage, Evidence and Export: run in the background, then show what the report says.
"use strict";

function jobPanel(kind) {
  const box = h("div", {class: "jobpanel"});
  box.paint = job => {
    if (!job || job.kind !== kind) { box.replaceChildren(); return; }
    const running = job.state === "running";
    box.replaceChildren(section(running ? "In progress" : "Last run", h("div", {class: "row"}, running ? h("progress", {max: job.total || 1, value: job.total ? job.done : 0, "aria-label": "progress"}) : null,
      h("span", {text: `${job.state}, ${job.total ? `${job.done} of ${job.total}` : running ? "preparing: making mutants and verifying the unmutated project" : "nothing executed"}, ${job.seconds} s`
      + (job.cancelling ? "; cancelling after the step in progress" : "")}),
      running ? h("button", {type: "button", disabled: job.cancelling, onclick: guard(async () => { await api("cancel", {id: job.id}); poll(); })}, "Cancel") : null,
      !running && job.report ? h("a", {href: kind === "verify" ? "#results" : "#coverage", onclick: () => { C.params[kind] = job.report; }}, `Show ${job.report}`) : null),
    job.error ? h("p", {class: "problem", text: job.error}) : null, job.log.length ? h("pre", {class: "log", text: job.log.slice().reverse().join("\n")}) : null));
  };
  box.paint(C.job);
  return box;
}
const running = () => C.job && C.job.state === "running";
async function start(call, args) { C.job = await api(call, args); poll(); show(); }

C.screens.verify = async () => {
  const {engines, unclaimed} = await api("engines"), boxes = {};
  const rows = engines.map(e => {
    boxes[e.engine] = h("input", {type: "checkbox", checked: e.available && e.requirements.length > 0, "aria-label": `run ${e.engine}`});
    return [boxes[e.engine], h("b", {text: e.engine}), e.origin === "circuitique" ? "Circuitique's own" : "external tool", h("span", {class: "st st-" + (e.available ? "completed" : "unavailable"), text: e.available ? "available" : "unavailable"}),
      e.version || "-", e.requirements.length ? `${e.requirements.length}: ${e.requirements.slice(0, 8).join(", ")}${e.requirements.length > 8 ? " ..." : ""}` : "none",
      h("div", {}, h("div", {text: e.detail}), h("details", {}, h("summary", {text: `${e.kinds.length} requirement kinds`}), h("code", {text: e.kinds.join(", ")})))];
  });
  const timeout = h("input", {type: "number", value: 60, min: 1, max: 86400, "aria-label": "timeout"});
  const total = engines.reduce((n, e) => n + e.requirements.length, 0) + unclaimed.length;
  return [section("Engines", total ? null : h("p", {class: "info", text: "The intent file states no requirement, so a run can only report findings and its outcome will be incomplete."}),
    table(["Run", "Engine", "Origin", "State", "Version", "Requirements", "What it does"], rows),
    unclaimed.length ? h("p", {class: "problem note", text: `No engine here evaluates: ${unclaimed.join(", ")}. They will be reported as not verified.`}) : null,
    h("p", {class: "dim", text: "Requirements of engines left out are reported as not verified, never dropped."}),
    h("div", {class: "row"}, h("label", {}, "Limit per external process (s)", timeout),
      h("button", {type: "button", class: "primary", disabled: running(), onclick: guard(() => start("verify", {engines: Object.keys(boxes).filter(k => boxes[k].checked), timeout: +timeout.value}))}, "Run verification"),
      h("button", {type: "button", onclick: guard(async () => { await api("engines", {refresh: true}); show(); })}, "Look for tools again"))), jobPanel("verify")];
};

async function reports(kind) {
  const all = (await api("reports")).reports.filter(r => r.kind === kind), good = all.filter(r => !r.error);
  if (!good.some(r => r.name === C.params[kind])) C.params[kind] = good.length ? good[0].name : null;
  const label = r => kind === "verify" ? `${r.utc}  ${r.outcome}` : `${r.utc}  ${r.detected} of ${r.executed} detected${r.targeted ? " (targeted: selected mutants only)" : ""}${r.cancelled ? ", cancelled" : ""}`;
  const pick = good.length ? h("label", {}, "Report", select(good.map(r => [r.name, label(r)]), C.params[kind], v => { C.params[kind] = v; show(); })) : null;
  return {all, good, pick, name: C.params[kind]};
}

C.screens.results = async () => {
  const {pick, name} = await reports("verify");
  if (!name) return [empty("No verification has been run yet. Start one on the Verify screen.")];
  const [rep, ev] = await Promise.all([api("report", {name}), api("evidence", {name})]);
  const stale = ev.rows.filter(r => r.requirements.length && r.validity === "stale"), parts = Object.fromEntries(rep.sections.map(([id, , html]) => [id, html]));
  const ui = C.res = C.res || {tab: "requirements", verdicts: new Set(["pass", "fail", "not_verified", "indeterminate", "not_applicable"]), kind: "", text: ""};
  const root = h("div");
  const draw = () => {
    let body;
    if (ui.tab === "requirements") {
      const frag = fragment(parts.requirements), count = h("span", {class: "dim"});
      const apply = () => {
        let n = 0; const rows = [...frag.querySelectorAll("tr[data-verdict]")];
        for (const r of rows) { r.hidden = !(ui.verdicts.has(r.dataset.verdict) && (!ui.kind || r.dataset.kind === ui.kind) && r.textContent.toLowerCase().includes(ui.text.toLowerCase())); n += !r.hidden; }
        count.textContent = `${n} of ${rows.length} shown`;
      };
      body = section("", h("div", {class: "row", role: "group", "aria-label": "Filters"}, ["fail", "not_verified", "indeterminate", "pass", "not_applicable"].map(v => h("label", {},
        h("input", {type: "checkbox", checked: ui.verdicts.has(v), onchange: e => { e.target.checked ? ui.verdicts.add(v) : ui.verdicts.delete(v); apply(); }}), v.replace("_", " "))),
      h("label", {}, "kind", select([["", "all"], ...rep.kinds], ui.kind, v => { ui.kind = v; apply(); })),
      h("label", {}, "text", h("input", {type: "text", value: ui.text, oninput: e => { ui.text = e.target.value; apply(); }})), count), frag);
      apply();
    } else if (ui.tab === "measurements") body = section("", rep.measurements.length ? table(["Requirement", "Measurement", "Value", "What it is", "Detail"], rep.measurements.map(m => [h("b", {class: "id", text: m.requirement}), m.name,
        h("span", {class: m.basis.startsWith("verified") ? "num" : "num unverified-num", text: m.value}), h("span", {class: m.basis.startsWith("verified") ? "" : "dim", text: m.basis}), m.detail]))
      : empty("No requirement of this run carries a measurement."));
    else body = h("section", {}, fragment(parts[ui.tab]));
    root.replaceChildren(tabs([["requirements", "Requirements"], ["findings", "Findings"], ["measurements", "Measurements"], ["waveforms", "Waveforms"], ["recommendations", "Recommendations"],
      ["engines", "Engines"], ["identity", "Evidence identity"], ["meaning", "What a pass does not mean"]],
      ui.tab, t => { ui.tab = t; draw(); }), body);
  };
  draw();
  return [h("div", {class: "row"}, pick), stale.length ? h("div", {class: "problem", text: `This report no longer describes the current files: ${[...new Set(stale.flatMap(r => r.reasons))].join("; ")}. Run the verification again.`}) : null,
    h("section", {}, fragment(parts.summary)), root];
};

C.screens.coverage = async () => {
  const {pick, name} = await reports("coverage"), cats = {};
  const num = (label, value, min, max) => { const i = h("input", {type: "number", value, min, max}); return [i, h("label", {}, label, i)]; };
  const [seed, s] = num("Seed", 0, 0, 1e6), [cap, c] = num("Targets per operator (0: all)", 4, 0, 1e5), [workers, w] = num("Mutants at a time", 2, 1, 32), [timeout, t] = num("Limit per process (s)", 60, 1, 86400);
  const form = section("Campaign", h("p", {class: "dim", text: "Copies of the project are changed one defect at a time and verified. The project's own files are only read. Results are reused until this program is stopped, while nothing they rest on changes."}),
    h("div", {class: "row"}, C.state.categories.map(k => { cats[k] = h("input", {type: "checkbox", checked: true}); return h("label", {}, cats[k], k.replace("_", " ")); })),
    h("div", {class: "row"}, s, c, w, t), h("button", {type: "button", class: "primary", disabled: running(), onclick: guard(() => start("coverage", {seed: +seed.value, cap: +cap.value, workers: +workers.value, timeout: +timeout.value,
      categories: Object.keys(cats).filter(k => cats[k].checked)}))}, "Run coverage"));
  const out = [form, await targetedForm(workers, timeout), jobPanel("coverage")];
  if (!name) return [...out, empty("No coverage campaign has been run yet, so nothing is known about what these checks would notice.")];
  const rep = await api("report", {name});
  return [...out, h("div", {class: "row"}, pick), rep.changed.length ? h("div", {class: "problem", text: `Changed since this campaign: ${rep.changed.join(", ")}. Run it again.`}) : null,
    h("section", {}, fragment(rep.sections[0][2]))];
};

// A targeted campaign: only the mutants whose subjects match. Values are globs, several separated by commas; different fields must all hold.
const SELECT_FIELDS = [["part", "Parts", "R10, C10"], ["pin", "Pins", "U1.3"], ["net", "Nets", "VOUT"], ["operator", "Operators", "value_x10"],
  ["artifact", "Artifact (optional)", "bom"], ["requirement", "Requirement (optional)", "E1"]];

async function targetedForm(workers, timeout) {      // the inputs of the campaign form above
  const {engines} = await api("engines"), boxes = {}, f = {}, note = h("p", {class: "problem", hidden: true});
  for (const [k, , eg] of SELECT_FIELDS) f[k] = h("input", {type: "text", placeholder: `for example ${eg}`, "aria-label": k});
  const go = async () => {
    note.hidden = true;
    const select = Object.fromEntries(SELECT_FIELDS.map(([k]) => [k, f[k].value.trim()]).filter(([, v]) => v));
    const chosen = Object.keys(boxes).filter(k => boxes[k].checked);
    try {
      if (!Object.keys(select).length) throw new Error("State at least one part, pin, net, operator, artifact or requirement; without one this is the whole campaign above.");
      if (!chosen.length) throw new Error("Choose at least one engine.");
      await start("coverage", {select, engines: chosen.length === engines.length ? [] : chosen, workers: +workers.value, timeout: +timeout.value});
    } catch (e) { note.textContent = e.message; note.hidden = false; }
  };
  return section("Targeted campaign", h("p", {class: "dim", text: "Makes every mutant whose subject matches, and only those. The counts of such a run are about the selected mutants only. "
      + "Each value must name something the project has; a typing error stops the run before anything is made."}),
    ...SELECT_FIELDS.map(([k, label]) => h("div", {class: "field"}, h("label", {text: label}), f[k])),
    h("div", {class: "row", role: "group", "aria-label": "Engines"}, h("span", {class: "dim", text: "Engines"}), engines.map(e => {
      boxes[e.engine] = h("input", {type: "checkbox", checked: e.available});
      return h("label", {}, boxes[e.engine], e.engine + (e.available ? "" : " (unavailable)"));
    })), note, h("button", {type: "button", class: "primary", disabled: running(), onclick: go}, "Run targeted coverage"));
}

// A recommendation's button starts the targeted campaign its test command describes (the selection comes from the server's renderer).
document.addEventListener("click", e => {
  const b = e.target.closest && e.target.closest("button.run-targeted");
  if (!b) return;
  guard(async () => {
    if (running()) throw new Error("A run is in progress; wait for it or cancel it.");
    const run = JSON.parse(b.dataset.run || "null");
    if (!run || !run.select || !run.select.length) throw new Error("This recommendation states no selection to run.");
    C.job = await api("coverage", {select: run.select, engines: run.engines || [], ...(run.cap != null ? {cap: run.cap} : {}), workers: 2, timeout: 60});
    location.hash = "#coverage";
    poll(); show();
  })();
});

C.screens.evidence = async () => {
  const {all, pick, name} = await reports("verify"), cov = (await api("reports")).reports.filter(r => r.kind === "coverage");
  const out = [];
  if (!name) out.push(empty("No report exists yet, so there is no evidence to assess."));
  else {
    const {rows} = await api("evidence", {name}), todo = rows.filter(r => r.requirements.length && (r.validity !== "valid" || r.status !== "completed"));
    out.push(h("div", {class: "row"}, pick), section("Does the evidence still describe the files?",
      table(["Engine", "Evidence", "Execution", "Why", "Requirements"], rows.filter(r => r.requirements.length).map(r => [h("b", {text: r.engine}), h("span", {class: "val val-" + r.validity, text: (r.validity === "valid" ? "✓ " : "✕ ") + r.validity}),
        h("span", {class: "st st-" + r.status, text: r.status.replace("_", " ")}), r.reasons.join("; ") || "-", r.requirements.join(", ")])),
      todo.length ? h("p", {class: "info", text: `Run again: ${todo.map(r => `${r.engine === "-" ? "new requirements" : r.engine} (${r.requirements.join(", ")})`).join("; ")}.`}) : h("p", {text: "All evidence still describes the current files."}),
      h("p", {class: "dim", text: "Invalidation is by whole file: any change of an input, of what it was made from, of the intent or project file, of a tool version or of Circuitique itself makes evidence stale."})));
  }
  out.push(section("Reports", all.length + cov.length ? table(["Report", "When", "Result"], [...all, ...cov].map(r => [h("code", {text: r.name}), r.utc || "", r.error ? h("span", {class: "problem", text: r.error})
    : r.kind === "verify" ? `${r.outcome}: ${Object.entries(r.counts).filter(([, n]) => n).map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(", ") || "no requirement"}`
    : `${r.detected} of ${r.executed} executed defects detected${r.cancelled ? ", cancelled" : ""}`])) : empty("None.")));
  return out;
};

C.screens.export = async () => {
  const v = await reports("verify"), c = await reports("coverage");
  if (!v.name) return [empty("There is no report to export. Run a verification first.")];
  const cov = select([["", "without coverage"], ...c.good.map(r => [r.name, `${r.utc}  ${r.detected} of ${r.executed} detected`])], c.name || ""), note = h("p", {class: "dim", role: "status"});
  const go = (format, save) => guard(async () => {
    const r = await api("export", {name: v.name, format, coverage: ["html", "text"].includes(format) ? cov.value : "", save});
    if (save) { note.textContent = `Written to ${r.saved}.`; return; }
    const url = URL.createObjectURL(new Blob([r.content], {type: "application/octet-stream"})), a = h("a", {href: url, download: r.filename});
    document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 5000);
    note.textContent = `${r.filename} was handed to the browser's downloads.`;
  });
  const row = (fmt, what) => [h("b", {text: fmt.toUpperCase()}), what, h("button", {type: "button", onclick: go(fmt, false)}, "Download"), h("button", {type: "button", onclick: go(fmt, true)}, "Save in .circuitique")];
  return [section("Export", h("div", {class: "row"}, v.pick, h("label", {}, "Coverage", cov)), table(["Format", "Content", "", ""], [
    row("html", "The whole report as one page without external references"), row("json", "The report as it was recorded, with the evidence identity"),
    row("text", "The same text the command line prints"), row("csv", "The requirements, one row per measurement")]), note)];
};
