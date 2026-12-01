// Shell: session token, API calls, navigation, and the Project screen. Text from files is only ever set as textContent;
// HTML comes from the server's report renderer alone, which escapes it.
"use strict";
const C = {screens: {}, state: null, job: null, params: {}};

(() => {
  const m = location.hash.match(/^#token=([\w-]+)$/);
  if (m) { sessionStorage.setItem("circuitique-token", m[1]); history.replaceState(null, "", "/#project"); }
})();

async function api(call, args = {}) {
  let r;
  try {
    r = await fetch("/api/" + call, {method: "POST", headers: {"Content-Type": "application/json", "X-Circuitique-Token": sessionStorage.getItem("circuitique-token") || ""},
      body: JSON.stringify(args)});
  } catch { throw new Error("The Circuitique process does not answer. Start circuitique gui again and open the address it prints."); }
  const out = await r.json();
  if (!r.ok) throw Object.assign(new Error(out.error || `HTTP ${r.status}`), {status: r.status});
  return out;
}

function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "text") e.textContent = v;
    else if (["value", "checked", "disabled", "hidden", "selected"].includes(k)) e[k] = v;
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k);
  return e;
}
const section = (title, ...kids) => h("section", {}, title ? h("h2", {text: title}) : null, ...kids);
const table = (head, rows, cls) => h("div", {class: "scroll"}, h("table", {class: cls}, h("thead", {}, h("tr", {}, head.map(x => h("th", {text: x})))),
  h("tbody", {}, rows.map(r => h("tr", {}, r.map(c => h("td", {}, c)))))));
const empty = text => h("p", {class: "empty", text});
const select = (options, value, onchange) => h("select", {onchange: e => onchange && onchange(e.target.value)},
  options.map(o => { const [v, t] = Array.isArray(o) ? o : [o, o]; return h("option", {value: v, selected: v === value}, t); }));
const short = s => s ? s.slice(0, 12) : "";
function toast(message) {
  const d = h("div", {}, h("span", {text: message}), h("button", {type: "button", onclick: () => d.remove()}, "Close"));
  document.getElementById("toast").append(d);
  setTimeout(() => d.remove(), 12000);
}
const guard = fn => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message); } };
function fragment(html) {
  const box = h("div");
  box.innerHTML = html;
  circuitiqueCharts(box);
  return box;
}
function tabs(names, current, go) {
  const bar = h("div", {class: "tabs", role: "tablist"});
  bar.append(...names.map(([id, text]) => h("button", {type: "button", role: "tab", "aria-selected": String(id === current), onclick: () => go(id)}, text)));
  bar.addEventListener("keydown", e => {
    const d = {ArrowRight: 1, ArrowLeft: -1}[e.key], all = [...bar.children], i = all.indexOf(document.activeElement);
    if (d && i >= 0) all[(i + d + all.length) % all.length].focus();
  });
  return bar;
}

const NAV = [["project", "Project"], ["requirements", "Requirements"], ["specification", "Specification"], ["verify", "Verify"], ["results", "Results"],
  ["coverage", "Coverage"], ["evidence", "Evidence"], ["export", "Export"]];
let seq = 0;
async function show() {
  const id = (location.hash.slice(1).split("?")[0]) || "project", mine = ++seq;
  const name = (NAV.find(n => n[0] === id) || NAV[0])[1], main = document.getElementById("screen");
  for (const a of document.querySelectorAll("#nav a")) a.hash === "#" + id ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  document.title = `${name} - Circuitique`;
  let body;
  try {
    C.state = await api("state");
    document.getElementById("where").textContent = C.state.project ? `${C.state.name || "?"}  (${C.state.root}/${C.state.project})` : C.state.root_path;
    if (id !== "project" && !C.state.project) body = [empty("No project is open. Open or create one on the Project screen.")];
    else body = await (C.screens[id] || C.screens.project)();
  } catch (e) { body = [h("p", {class: "problem", text: e.message})]; }
  if (mine !== seq) return;
  main.replaceChildren(h("h1", {text: name}), ...body.flat().filter(Boolean));
}

// ---- background job

let polling = false;
async function poll() {
  if (polling || !sessionStorage.getItem("circuitique-token")) return;
  polling = true;
  try {
    do {
      const {job} = await api("job");
      const was = C.job; C.job = job;
      const line = document.getElementById("jobline");
      line.textContent = !job ? "" : job.state === "running" ? `${job.kind} ${job.cancelling ? "is being cancelled" : "is running"}, ${job.total ? `${job.done}/${job.total}, ` : ""}${Math.round(job.seconds)} s`
        : `last ${job.kind}: ${job.state}`;
      for (const box of document.querySelectorAll(".jobpanel")) box.paint(job);
      if (was && was.state === "running" && job && job.state !== "running" && /^#(verify|results|coverage|evidence|export)/.test(location.hash)) show();
      if (!job || job.state !== "running") break;
      await new Promise(r => setTimeout(r, 600));
    } while (true);
  } catch (e) { toast(e.message); } finally { polling = false; }
}

// ---- Project

C.screens.project = async () => {
  const st = C.state, found = (await api("files")).files;
  const projects = found.filter(f => f.role === "circuitique_project");
  const open = section("Project file", h("p", {class: "dim"}, "Files are read only inside ", h("code", {text: st.root_path}), "."),
    projects.length ? table(["File", ""], projects.map(p => [h("code", {text: p.path}), p.path === st.project ? "open" :
      h("button", {type: "button", onclick: guard(async () => { await api("open", {path: p.path}); C.drafts = {}; show(); })}, "Open")])) :
      empty("No project file was found here. A project file names the design files and the intent file; create one below."));
  const out = [open];
  if (st.project && st.error) out.push(section("Problem", h("p", {class: "problem", text: st.error})));
  if (st.project && !st.error) {
    const a = await api("artifacts");
    out.push(section("Artifacts", a.artifacts.length ? table(["Role", "File", "State", "Made from", "Currency check", "SHA-256"], a.artifacts.map(x => [
      h("b", {text: x.role}), h("code", {text: x.path}),
      !x.inside ? h("span", {class: "problem", text: "outside the opened directory"}) : x.exists ? (x.directory ? "directory" : "present") : h("span", {class: "st st-missing", text: "does not exist"}),
      x.derived_from.join(" < ") || "-", x.checked.length ? x.checked.join(", ") : x.currency.length ? h("span", {class: "dim", text: `none (add ${x.currency.join(" or ")})`}) : "-",
      h("code", {class: "hash", title: x.sha256, text: short(x.sha256)})])) : empty("The project names no artifact."),
    h("p", {class: "dim", text: "A currency check compares a derived file with a fresh export of its source. Whether it passed is in the results."})));
  }
  if (st.project) out.push(projectText());
  out.push(createForm(found));
  return out;
};

function projectText() {
  const d = h("details", {class: "fold"}, h("summary", {}, "Edit ", h("code", {text: st_path()})));
  d.addEventListener("toggle", guard(async () => {
    if (!d.open || d.children.length > 1) return;
    const draft = await Draft.load("project", true);
    d.append(draft.bar, draft.area(14));
  }));
  return h("section", {}, d);
}
const st_path = () => C.state.project;

function createForm(found) {
  const roles = C.state.roles, f = {}, rows = [];
  for (const role of roles) {
    const hits = found.filter(x => x.role === role).map(x => x.path);
    const opts = [["", "(none)"], ...hits.map(p => [p, p])];
    if (role === "spec" && !hits.length) opts.push(["spec.yaml", "spec.yaml (to be written)"]);
    f[role] = select(opts, hits.length === 1 || role !== "project" ? (hits[0] || (role === "spec" ? "spec.yaml" : "")) : "");
    f[role].setAttribute("aria-label", role);
    rows.push([h("b", {text: role}), f[role], hits.length > 1 ? `${hits.length} candidates` : hits.length ? "detected" : ""]);
  }
  const path = h("input", {type: "text", value: "project.yaml", "aria-label": "file"}), name = h("input", {type: "text", value: C.state.root, "aria-label": "name"});
  const intents = found.filter(x => x.role === "intent").map(x => x.path);
  const intent = h("input", {type: "text", value: intents[0] || "requirements.yaml", "aria-label": "intent file"});
  const note = h("p", {class: "problem", hidden: true});
  const d = h("details", {class: "fold", ...(C.state.project ? {} : {open: true})}, h("summary", {text: "Create a project file"}),
    h("div", {class: "field"}, h("label", {text: "Name"}), name), h("div", {class: "field"}, h("label", {text: "Project file"}), path),
    h("div", {class: "field"}, h("label", {text: "Intent file"}), intent, h("span", {class: "help", text: "Requirements, scenarios and model bindings. Created if it does not exist."})),
    table(["Role", "File", ""], rows), h("p", {class: "dim", text: "Roles are guessed from file names and contents. Check each one: a wrong file here means the wrong thing is verified."}),
    note, h("button", {type: "button", class: "primary", onclick: async () => {
      note.hidden = true;
      try {
        await api("create", {path: path.value, name: name.value, intent: intent.value, artifacts: Object.fromEntries(roles.map(r => [r, f[r].value]))});
        C.drafts = {}; show();
      } catch (e) { note.textContent = e.message; note.hidden = false; }
    }}, "Create"));
  return h("section", {}, d);
}

window.addEventListener("hashchange", show);
document.addEventListener("DOMContentLoaded", () => {
  document.getElementById("nav").append(...NAV.map(([id, t]) => h("a", {href: "#" + id}, t)));
  show(); poll();
});
