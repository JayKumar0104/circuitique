// Requirements and Specification: drafts of the YAML files, forms that change one entry of a draft, validation by the server.
"use strict";
C.drafts = {};

class Draft {
  static async load(which, fresh) {
    if (!C.drafts[which] || fresh) {
      const d = new Draft(); d.which = which; d.onchange = () => {};
      await d.reload();
      C.drafts[which] = d;
    }
    return C.drafts[which];
  }
  async reload() {
    const r = await api("read", {which: this.which});
    const start = r.exists ? r.text : {intent: "circuitique_intent: 1\nrequirements: []\n", spec: "# Specification, written independently of the design files.\n"}[this.which] || "";
    Object.assign(this, {path: r.path, etag: r.etag, project: r.project, saved: r.text, exists: r.exists, lost: [], note: ""});
    this.bar = this.bar || h("div", {class: "savebar"});
    await this.set(start, []);
  }
  async set(text, lost) {
    this.text = text; this.lost.push(...lost);
    this.check = await api("check", {which: this.which, text});
    this.paint();
  }
  async change(call, args) {
    const r = await api(call, {text: this.text, ...args});
    await this.set(r.text, r.lost || []);
  }
  get data() { return this.check.entries ? this.check.entries.data : {}; }
  get dirty() { return this.text !== this.saved; }
  problems(sec, id) { return [...this.check.fatal, ...this.check.problems].filter(p => p.section === sec && p.id === id); }
  paint() {
    const all = [...this.check.fatal, ...this.check.problems];
    const save = h("button", {type: "button", class: "primary", disabled: !this.dirty, onclick: () => this.save(false)}, "Save");
    this.bar.replaceChildren(h("span", {class: "path", text: this.path}),
      h("span", {text: this.dirty ? "unsaved changes" : this.exists ? "as on disk" : "does not exist yet"}),
      h("span", {class: "grow"}), h("span", {class: all.length ? "" : "dim", text: this.check.fatal.length ? "does not load" : all.length ? `${all.length} problem(s)` : "validates"}), save,
      h("button", {type: "button", disabled: !this.dirty, onclick: guard(async () => { await this.reload(); this.onchange(); })}, "Discard changes"),
      ...(this.lost.length ? [h("div", {class: "problem note", text: `Saving drops ${this.lost.length} comment(s) inside rewritten entries: ${this.lost.join("  ")}`})] : []),
      ...(this.note ? [h("div", {class: "dim", text: this.note})] : []),
      all.length ? h("ul", {}, all.slice(0, 8).map(p => h("li", {text: p.message}))) : "",
      ...(this.offer ? [h("button", {type: "button", onclick: () => this.save(true)}, "Save although it does not load")] : []));
    this.offer = false;
  }
  async save(anyway) {
    try {
      const r = await api("save", {which: this.which, text: this.text, etag: this.etag, project: this.project, anyway});
      Object.assign(this, {etag: r.etag, saved: this.text, exists: true, lost: [], note: r.backup ? `Saved. The previous content is in ${r.backup}.` : "Saved."});
      this.paint(); this.onchange();
    } catch (e) {
      this.offer = e.status === 422 && this.which !== "project" && this.check.fatal.length > 0;
      this.note = e.message; this.paint(); toast(e.message);
    }
  }
  area(rows) {
    let timer;
    const t = h("textarea", {class: "file", rows, spellcheck: "false", "aria-label": this.path, value: this.text});
    t.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(guard(() => this.set(t.value, [])), 350); });
    return t;
  }
}

// Runs an action with the screen locked, so that nothing can be typed or chosen that the answer would overwrite.
const busy = (root, note, draw) => fn => async () => {
  if (root.inert) return;
  note.hidden = true; root.inert = true;
  try { await fn(); root.inert = false; draw(); } catch (e) { note.textContent = e.message; note.hidden = false; } finally { root.inert = false; }
};
async function vocabulary() {
  try { return (await api("vocabulary")).parts; } catch { return []; }
}
function dataList(id, values) { return h("datalist", {id}, values.map(v => h("option", {value: v}))); }

const EXAMPLE = {V: "4.9 V", A: "5 mA", W: "50 mW", s: "2 ms", Hz: "1 kHz", dB: "3 dB", "%": "5 %", mm: "0.1 mm", degC: "25 degC"};

// One input per form field; read() gives what the server stores.
function input(f, value, blank = "(not stated)") {
  const choice = f.type.startsWith("choice:") ? f.type.slice(7).split("|") : f.type === "bool" ? ["true", "false"] : null;
  let node, read;
  if (choice) {
    node = select([["", blank], ...choice], value === undefined || value === null ? "" : String(value));
    read = () => f.type === "bool" && node.value ? node.value === "true" : node.value;
  } else if (f.type === "yaml") {
    node = h("textarea", {rows: 3, value: value === undefined || value === null ? "" : typeof value === "string" ? value : JSON.stringify(value)});
    read = () => node.value.trim() ? {$yaml: node.value} : "";
  } else {
    node = h("input", {type: "text", value: Array.isArray(value) ? value.join(", ") : value === true ? "true" : value ?? "",
      list: {anchor: "dl-anchor", part: "dl-part", source: "dl-source"}[f.type]});
    read = () => f.type === "list" ? node.value.split(",").map(s => s.trim()).filter(Boolean) : node.value.trim();
  }
  return {node, read};
}
function field(f, value, problems = []) {
  const {node, read} = input(f, value), id = "f-" + f.key + "-" + Math.random().toString(36).slice(2, 7);
  node.id = id;
  const unit = ["text", "anchor", "part", "source", "bool", "list", "yaml", ""].includes(f.type) || f.type.startsWith("choice") ? "" : f.type;
  const mine = problems.filter(p => p.field === f.key);
  const help = [f.help, f.type === "list" ? "comma separated" : "", unit ? `for example ${EXAMPLE[unit] || "1 " + unit}` : ""].filter(Boolean).join("; ");
  const box = h("div", {class: "field"}, h("label", {for: id}, f.label || f.key, f.required ? h("span", {class: "req", text: "required"}) : null), node,
    mine.map(p => h("div", {class: "problem", text: p.message})), help ? h("span", {class: "help", text: help}) : null);
  return {box, read, node, shown: mine};
}
function rowsEditor(title, cols, rows, optional) {
  const list = [], body = h("tbody");
  const add = r => {
    const ins = cols.map(c => input(c, r[c.key], "-"));
    ins.forEach((i, k) => i.node.setAttribute("aria-label", `${title} ${cols[k].key}`));
    const tr = h("tr", {}, ins.map(i => h("td", {}, i.node)), h("td", {}, h("button", {type: "button", class: "quiet", "aria-label": `remove ${title} row`, title: "Remove", onclick: () => { list.splice(list.indexOf(ins), 1); tr.remove(); }}, "×")));
    list.push(ins); body.append(tr);
  };
  rows.forEach(add);
  const box = h("div", {class: "sub"}, h("b", {text: title}), h("div", {class: "scroll"}, h("table", {}, h("thead", {}, h("tr", {}, cols.map(c => h("th", {text: c.label || c.key})), h("th"))), body)),
    h("button", {type: "button", onclick: () => add({})}, "Add"), optional ? h("span", {class: "dim", text: "  " + optional}) : null);
  return {box, read: () => list.map(ins => Object.fromEntries(cols.map((c, k) => [c.key, ins[k].read()])))};
}

const F = (key, type, required, help, label) => ({key, type, required, help, label});
const OTHER = F("other", "yaml", false, "parameters without a form field, as YAML", "Other parameters");
const ANALYSIS = {op: [], ac: [F("start", "Hz", true), F("stop", "Hz", true), F("points_per_decade", "text")], tran: [F("stop", "s", true), F("max_step", "s", true), F("start", "s")],
  dc: [F("source", "text", true), F("start", "text", true), F("stop", "text", true), F("step", "text", true)]};
const without = (o, keys) => Object.fromEntries(Object.entries(o || {}).filter(([k]) => !keys.includes(k)));
const merge = o => Object.keys(o).length ? JSON.stringify(o) : "";

// each editor returns {box, read()}; read() gives [key, value]
const EDITORS = {
  requirements(d, id, ctx) {
    const cur = (d.data.requirements || []).find(r => r && r.id === id) || {}, probs = d.problems("requirements", id);
    const box = h("div"), kindBox = h("div"), base = [F("id", "text", true, "letters, digits, _ - ."), F("text", "text", false, "what is required, in words"),
      F("source", "text", false, "where it comes from: document and section")].map(f => ({f, ...field(f, cur[f.key], probs)}));
    const kinds = ctx.kinds, pick = select([["", "(choose)"], ...kinds.map(k => [k.kind, `${k.kind}: ${k.title}`]),
      ...(cur.kind && !kinds.some(k => k.kind === cur.kind) ? [[cur.kind, cur.kind + " (no engine evaluates it)"]] : [])], cur.kind || "", v => form(v));
    pick.setAttribute("aria-label", "kind");
    let parts = [], scen = null, other = null;
    const form = kind => {
      const k = kinds.find(x => x.kind === kind), fields = k && k.fields || [], known = ["id", "kind", "text", "source", "scenario", ...fields.map(f => f.key)];
      scen = !k || k.scenario || cur.scenario ? field(F("scenario", "choice:" + Object.keys(d.data.scenarios || {}).join("|"), k && k.scenario, "defined under Scenarios"), cur.scenario, probs) : null;
      parts = fields.map(f => ({f, ...field(f, cur[f.key], probs)}));
      other = field(OTHER, merge(without(cur, known)));
      const shown = [...base, ...parts, ...(scen ? [scen] : [])].flatMap(x => x.shown);
      kindBox.replaceChildren(...(k ? [h("p", {class: "dim", text: `Evaluated by ${k.engine}.` + (k.fields ? "" : " There is no form for this kind; write its parameters as YAML.")})] : []),
        ...[scen, ...parts, other].filter(Boolean).map(x => x.box), ...probs.filter(p => !shown.includes(p)).map(p => h("div", {class: "problem", text: p.message})));
    };
    box.append(base[0].box, h("div", {class: "field"}, h("label", {text: "kind"}), pick), base[1].box, base[2].box, kindBox);
    form(cur.kind || "");
    return {box, read: () => [base[0].read(), {id: base[0].read(), kind: pick.value, text: base[1].read(), source: base[2].read(), scenario: scen ? scen.read() : "",
      ...Object.fromEntries(parts.map(p => [p.f.key, p.read()])), $merge: other.read()}]};
  },
  scenarios(d, id) {
    const cur = (d.data.scenarios || {})[id] || {}, probs = d.problems("scenarios", id), an = cur.analysis || {};
    const name = field(F("name", "text", true), id || ""), fs = [F("text", "text", false, "what is being exercised"), F("ground", "anchor", true, "reference point, REF.PIN or net:NAME"),
      F("temperature", "degC", false, "27 degC if empty")].map(f => ({f, ...field(f, cur[f.key], probs)}));
    const kv = (o, key) => Object.entries(o || {}).map(([k, v]) => ({name: k, ...v, other: merge(without(v, key))}));
    const src = rowsEditor("Sources", [F("name", "text"), F("kind", "choice:V|I"), F("plus", "anchor"), F("minus", "anchor"), F("dc", "text"), F("ac", "text"), F("other", "text", false, "", "pulse / sine / pwl (YAML)")],
      kv(cur.sources, ["kind", "plus", "minus", "dc", "ac"]), "what is connected from outside; V holds plus above minus, I pushes current out of plus");
    const load = rowsEditor("Loads", [F("name", "text"), F("kind", "choice:R|C|L|I"), F("a", "anchor"), F("b", "anchor"), F("value", "text")], kv(cur.loads, ["kind", "a", "b", "value"]), "external loads");
    const other = field(OTHER, merge(without(cur, ["text", "ground", "temperature", "analysis", "sources", "loads", "initial"])));
    const init = field(F("initial", "yaml", false, "tran only: {REF.PIN: voltage}"), cur.initial);
    const abox = h("div"); let afs = [];
    const type = select(Object.keys(ANALYSIS), an.type || "op", t => form(t)), form = t => { afs = ANALYSIS[t].map(f => ({f, ...field(f, an[f.key])})); abox.replaceChildren(...afs.map(f => f.box)); };
    form(type.value); type.setAttribute("aria-label", "analysis type");
    const un = rows => Object.fromEntries(rows.filter(r => r.name).map(({name, other, ...r}) => [name, {...r, ...(other ? {$merge: {$yaml: other}} : {})}]));
    const shown = fs.flatMap(f => f.shown);
    return {box: h("div", {}, name.box, fs.map(f => f.box), h("div", {class: "sub"}, h("b", {text: "Analysis "}), type, abox), src.box, load.box, init.box, other.box,
      probs.filter(p => !shown.includes(p)).map(p => h("div", {class: "problem", text: p.message}))),
      read: () => [name.read(), {...Object.fromEntries(fs.map(f => [f.f.key, f.read()])), analysis: {type: type.value, ...Object.fromEntries(afs.map(f => [f.f.key, f.read()]))},
        sources: un(src.read()), loads: un(load.read()), initial: init.read(), $merge: other.read()}]};
  },
  models(d, id) {
    const cur = (d.data.models || {})[id] || {}, probs = d.problems("models", id);
    const list = [F("expect_value", "text", false, "the part's value this binding was written for"), F("expect_footprint", "text"), F("expect_symbol", "text"),
      F("expect_field", "yaml", false, "for example {MPN: ABC123}"), F("include", "text", false, "model file, relative to the intent file"), F("subckt", "text", false, "subcircuit name, or"),
      F("model", "text", false, "model name, with a type"), F("type", "choice:D|Q|M|J"), F("pins", "list", false, "the part's pin number for each model port, in port order; 'open' for an unused one"),
      F("params", "yaml"), F("open", "bool", false, "true: the part is left out of the circuit"), F("short", "yaml", false, "list of pin pairs that are shorted"), F("primitive", "text", false, "for example R 0.1 ohm"),
      F("source", "text", false, "where the model comes from; required with include"), F("fidelity", "text", false, "what the model covers"), F("valid_range", "yaml"), F("roles", "yaml", false, "what each pin is for where its symbol's pin type does not say: input, biased_input, output, open_collector, open_emitter, supply, ground, passive, nc"),
      F("assumes", "list", false, "ids of requirements whose passes this model rests on")].map(f => ({f, ...field(f, cur[f.key], probs)}));
    const key = field(F("key", "part", true, "reference, or a pattern such as R*"), id || "");
    const other = field(OTHER, merge(without(cur, list.map(f => f.f.key)))), shown = list.flatMap(f => f.shown);
    return {box: h("div", {}, h("p", {class: "info", text: "A binding states which actual part it is for. If the part in the netlist differs, everything that depends on it is not verified. Give at least one expect_ field and exactly one of include, open, short, primitive."}),
      key.box, list.map(f => f.box), other.box, probs.filter(p => !shown.includes(p)).map(p => h("div", {class: "problem", text: p.message}))),
      read: () => [key.read(), {...Object.fromEntries(list.map(f => [f.f.key, f.read()])), $merge: other.read()}]};
  },
};
function yamlEditor(d, sec, id) {
  const key = field(F("key", "text", true), id || ""), probs = d.problems(sec, id);
  const val = field(F("value", "yaml", true, "", "YAML"), id ? d.check.entries.yaml[sec][id] : "");
  val.node.rows = 14;
  return {box: h("div", {}, key.box, val.box, probs.map(p => h("div", {class: "problem", text: p.message}))), read: () => [key.read(), val.read()]};
}

C.screens.requirements = async () => {
  const d = await Draft.load("intent"), ctx = await api("kinds"), vocab = await vocabulary(), root = h("div"), ui = C.ui = C.ui || {tab: "requirements", id: null};
  const secs = [["requirements", "Requirements"], ["scenarios", "Scenarios and sources"], ["models", "Model bindings"], ["components", "Component data"], ["tolerances", "Tolerances"],
    ["manufacturing", "Manufacturing"], ["faults", "Faults"], ["yaml", "YAML"]];
  const keys = sec => { const v = d.data[sec]; return Array.isArray(v) ? v.map(r => r && r.id).filter(Boolean) : Object.keys(v || {}); };
  const draw = () => {
    const sources = Object.values(d.data.scenarios || {}).flatMap(s => Object.keys(s && s.sources || {}));
    const body = [dataList("dl-anchor", vocab.flatMap(p => p.pins.map(x => `${p.ref}.${x.num}`))), dataList("dl-part", vocab.map(p => p.ref)), dataList("dl-source", sources)];
    if (ui.tab === "yaml") body.push(h("section", {}, d.area(30)));
    else if (!d.check.entries) body.push(empty("The file is not valid YAML, so it cannot be shown as a form. Correct it on the YAML tab."));
    else {
      const ids = keys(ui.tab);
      if (ui.id !== null && !ids.includes(ui.id)) ui.id = null;
      const ed = EDITORS[ui.tab] ? EDITORS[ui.tab](d, ui.id, ctx) : yamlEditor(d, ui.tab, ui.id);
      const list = h("ul", {class: "list"}, ids.map(i => {
        const r = ui.tab === "requirements" ? d.data.requirements.find(x => x && x.id === i) : null, n = d.problems(ui.tab, i).length;
        return h("li", {}, h("button", {type: "button", "aria-current": String(i === ui.id), onclick: () => { ui.id = i; draw(); }}, h("b", {class: "id", text: i}), n ? h("span", {text: `  ✕ ${n} problem(s)`}) : null,
          h("small", {text: r ? `${r.kind || "no kind"}${r.scenario ? " · " + r.scenario : ""}` : ""}), r && r.text ? h("small", {text: r.text}) : null));
      }));
      const note = h("p", {class: "problem", hidden: true});
      const run = busy(root, note, draw);
      body.push(h("div", {class: "split"}, h("section", {}, h("div", {class: "row"}, h("button", {type: "button", onclick: () => { ui.id = null; draw(); }}, "New")),
        ids.length ? list : empty(ui.tab === "requirements" ? "No requirement is stated yet. Write requirements from the design intent (a description, a data sheet, an interface), not from the schematic." : "Nothing is stated here yet.")),
      h("section", {}, h("h2", {text: ui.id === null ? "New entry" : ui.id}), ed.box, note, h("div", {class: "row"},
        h("button", {type: "button", class: "primary", onclick: run(async () => {
          const [key, value] = ed.read();
          if (!key) throw new Error("The entry needs a name.");
          if (key !== ui.id && keys(ui.tab).includes(key)) throw new Error(`${key} already exists.`);
          await d.change("edit", {section: ui.tab, key: ui.id ?? key, value, rename: ui.tab === "requirements" ? undefined : key});
          ui.id = key;
        })}, ui.id === null ? "Add to the draft" : "Apply to the draft"),
        ui.id === null ? null : h("button", {type: "button", onclick: run(async () => { await d.change("edit", {section: ui.tab, key: ui.id, value: null}); ui.id = null; })}, "Delete from the draft"),
        h("span", {class: "dim", text: "Nothing is written until you save."})))));
    }
    root.replaceChildren(tabs(secs.map(([k, t]) => [k, k === "yaml" ? t : `${t} ${keys(k).length || ""}`]), ui.tab, t => { ui.tab = t; ui.id = null; draw(); }), ...body);
  };
  d.onchange = draw; draw();
  return [d.bar, root];
};

// ---- Specification

C.screens.specification = async () => {
  const d = await Draft.load("spec"), {snippets} = await api("kinds"), root = h("div"), ui = C.spec = C.spec || {tab: "nets", net: "", vocab: null, filter: ""};
  if (!ui.vocab && /^# Vocabulary imported/m.test(d.text)) ui.vocab = (await api("vocabulary")).parts;
  const run = (fn, note) => busy(root, note, draw)(fn);
  const draw = () => {
    const nets = d.data.nets || {}, parts = d.data.parts || {}, where = {}, note = h("p", {class: "problem", hidden: true});
    for (const [n, ps] of Object.entries(nets)) for (const p of ps || []) where[p] = n;
    const body = [];
    if (ui.tab === "yaml") body.push(h("section", {}, d.area(30)));
    else if (!d.check.entries) body.push(empty("The file is not valid YAML, so it cannot be shown as a form. Correct it on the YAML tab."));
    else {
      const refs = ui.vocab || Object.keys(parts).map(ref => ({ref, pins: Object.keys(where).filter(p => p.startsWith(ref + ".")).map(p => ({num: p.slice(ref.length + 1), name: ""}))}));
      const all = refs.flatMap(r => r.pins.map(p => `${r.ref}.${p.num}`)), open = all.filter(p => !where[p]);
      if (ui.tab === "nets") {
        const name = h("input", {type: "text", value: ui.net, "aria-label": "net name", placeholder: "net name", list: "dl-net"});
        const setNet = v => { ui.net = v.trim(); draw(); };
        name.addEventListener("change", () => setNet(name.value));
        const toggle = pin => run(async () => {
          if (!ui.net) throw new Error("Name the net first.");
          const have = nets[ui.net] || [];
          if (where[pin] && where[pin] !== ui.net) throw new Error(`${pin} is on ${where[pin]}. Remove it there first.`);
          if (have.includes(pin)) await d.change("edit", {section: "nets", key: ui.net, value: have.length > 1 ? have.filter(p => p !== pin) : null});
          else await d.change("connect", {joins: {[ui.net]: [pin]}});
        }, note);
        const match = refs.filter(r => r.ref.toLowerCase().includes(ui.filter.toLowerCase()));
        const filter = h("input", {type: "text", value: ui.filter, placeholder: "filter references", "aria-label": "filter references"});
        filter.addEventListener("change", () => { ui.filter = filter.value; draw(); });
        body.push(h("div", {class: "split"}, h("section", {}, h("h2", {text: "Nets"}), dataList("dl-net", Object.keys(nets)), h("div", {class: "row"}, name, h("button", {type: "button", onclick: () => setNet(name.value)}, "Edit net")),
          Object.keys(nets).length ? h("ul", {class: "list"}, Object.entries(nets).map(([n, ps]) => h("li", {}, h("button", {type: "button", "aria-current": String(n === ui.net), onclick: () => setNet(n)},
            h("b", {class: "id", text: n}), h("small", {text: (ps || []).join(", ")}))))) : empty("No net is stated yet. Name one, then choose its pins.")),
        h("section", {}, h("h2", {text: ui.net ? `Pins of ${ui.net}` : "Pins"}), note, h("div", {class: "row"}, filter),
          refs.length ? match.map(r => h("div", {}, h("b", {class: "id", text: r.ref}), h("div", {class: "pins"}, r.pins.length ? null : h("span", {class: "dim", text: "no pins"}), r.pins.map(p => {
            const pin = `${r.ref}.${p.num}`, w = where[pin];
            return h("button", {type: "button", class: w && w !== ui.net ? "elsewhere" : "", "aria-pressed": String(!!ui.net && w === ui.net), title: w ? `on ${w}` : "on no net", onclick: toggle(pin)},
              p.name ? `${p.num} ${p.name}` : p.num, w && w !== ui.net ? ` (${w})` : "");
          })))) : empty("No references are known. Import the vocabulary, or write parts and nets on the YAML tab."),
          ui.vocab && open.length ? h("p", {class: "dim", text: `${open.length} pin(s) on no net are expected to be unconnected: ${open.slice(0, 40).join(", ")}${open.length > 40 ? " ..." : ""}`}) : null)));
      } else if (ui.tab === "parts") {
        const rows = [...new Set([...refs.map(r => r.ref), ...Object.keys(parts)])].map(ref => {
          const cur = parts[ref], ins = ["value", "footprint"].map(k => h("input", {type: "text", value: cur && cur[k] || "", "aria-label": `${ref} ${k}`}));
          const pol = select([["", "-"], ["true", "yes"], ["false", "no"]], cur && cur.polarized !== undefined ? String(cur.polarized) : "");
          pol.setAttribute("aria-label", `${ref} polarized`);
          const apply = run(() => d.change("edit", {section: "parts", key: ref, value: {...cur, value: ins[0].value.trim(), footprint: ins[1].value.trim(), polarized: pol.value ? pol.value === "true" : null}}), note);
          return [h("b", {class: "id", text: ref}), ...ins, pol, h("button", {type: "button", onclick: apply}, cur === undefined ? "State" : "Apply"),
            cur === undefined ? h("span", {class: "dim", text: "not stated"}) : h("button", {type: "button", class: "quiet", onclick: run(() => d.change("edit", {section: "parts", key: ref, value: null}), note)}, "Remove")];
        });
        body.push(h("section", {}, h("p", {class: "dim", text: "A part without a stated value or footprint can have any. Take both from the design intent; they are not offered from the design here."}), note,
          rows.length ? table(["Reference", "Value", "Footprint", "Polarized", "", ""], rows) : empty("No references are known. Import the vocabulary, or write parts on the YAML tab.")));
      } else {
        const pinsOf = ref => (refs.find(r => r.ref === ref) || {pins: []}).pins.map(p => p.num);
        body.push(dataList("dl-net", Object.keys(nets)), dataList("dl-part", refs.map(r => r.ref)), note, ...Object.entries(snippets).map(([key, s]) => {
          const ins = {};
          const boxes = s.fields.map(f => {
            if (/^[RC](_|$)/.test(f)) {
              const g = {ref: h("input", {type: "text", list: "dl-part", "aria-label": `${s.title} ${f} reference`, placeholder: "reference"}), a: h("input", {type: "text", value: "1", "aria-label": `${f} first pin`}), b: h("input", {type: "text", value: "2", "aria-label": `${f} second pin`}),
                value: h("input", {type: "text", "aria-label": `${f} value`, placeholder: "value (optional)"})};
              g.ref.addEventListener("change", () => { const p = pinsOf(g.ref.value); if (p.length === 2) [g.a.value, g.b.value] = p; });
              ins[f] = () => Object.fromEntries(Object.entries(g).map(([k, e]) => [k, e.value.trim()]));
              return [f, g.ref, g.a, g.b, g.value];
            }
            const e = h("input", {type: "text", list: "dl-net", "aria-label": `${s.title} ${f} net`, placeholder: "net name"});
            ins[f] = () => e.value.trim();
            return [f, e, "", "", ""];
          });
          return section(s.title, h("p", {class: "dim", text: s.help}), table(["", "Reference or net", "Pin on the first net", "Pin on the second net", "Value"], boxes),
            h("button", {type: "button", onclick: run(() => d.change("connect", {snippet: key, fields: Object.fromEntries(Object.entries(ins).map(([k, f]) => [k, f()]))}), note)}, "Add to the draft"));
        }));
      }
    }
    const doubts = d.check.problems.filter(p => p.kind === "independence");
    root.replaceChildren(h("div", {class: "info"}, h("p", {text: "The specification states what the circuit should be, and it is worth something only if it was written independently of the design. " +
      "Importing the vocabulary gives you references, pin numbers and pin names. Connectivity, values, footprints and net names are never taken from the design: you state them."}),
    h("div", {class: "row"}, h("button", {type: "button", onclick: guard(async () => {
      const r = await api("vocabulary", {text: d.text});
      ui.vocab = r.parts; await d.set(r.text, []); draw();
    })}, ui.vocab ? "Import the vocabulary again" : "Import the vocabulary from the netlist"), h("span", {class: "dim", text: "The import is recorded in a comment at the top of the file."}))),
    ...doubts.map(p => h("div", {class: "problem", text: "Not independent? " + p.message})),
    tabs([["nets", "Nets"], ["parts", "Parts and values"], ["snippets", "Snippets"], ["yaml", "YAML"]], ui.tab, t => { ui.tab = t; draw(); }), ...body);
  };
  d.onchange = draw; draw();
  return [d.bar, root];
};
