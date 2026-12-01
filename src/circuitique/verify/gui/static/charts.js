// Waveform interaction: read-out, trace toggles and zoom on the x axis. The drawing itself is already in the page.
"use strict";
function circuitiqueCharts(root) {
  const W = 800, H = 260, L = 72, R = 30, T = 12, B = 36, NS = "http://www.w3.org/2000/svg";
  const eng = (v, unit) => {
    if (v === null) return "n/a";
    if (["%", "dB", "deg", "degC", "mm", "C", "V/V", ""].includes(unit)) return +v.toPrecision(5) + (unit ? " " + unit : "");
    if (v === 0) return "0 " + unit;
    for (const [s, p] of [[1e9, "G"], [1e6, "M"], [1e3, "k"], [1, ""], [1e-3, "m"], [1e-6, "u"], [1e-9, "n"], [1e-12, "p"]])
      if (Math.abs(v) >= s * 0.9999999) return +(v / s).toPrecision(5) + " " + p + unit;
    return v.toPrecision(5) + " " + unit;
  };
  for (const fig of root.querySelectorAll("figure.wave")) {
    const data = JSON.parse(fig.querySelector('script[type="application/json"]').textContent);
    const svg = fig.querySelector(".scroll > svg"), plot = svg.querySelector(".plot"), out = fig.querySelector(".readout");
    const cross = svg.querySelector(".cross"), reset = fig.querySelector(".reset"), xt = svg.querySelector(".xt");
    const [X0, X1, Y0, Y1] = data.d, shown = data.names.map(() => true);
    let a = X0, b = X1, at = -1, drag = null, sel = null;
    const fx = v => L + (W - L - R) * (data.log ? Math.log(v / a) / Math.log(b / a) : (v - a) / (b - a));
    const inv = p => { const t = (p - L) / (W - L - R); return data.log ? a * Math.pow(b / a, t) : a + t * (b - a); };
    const fy = v => H - B - (H - T - B) * (v - Y0) / (Y1 - Y0);
    const ticks = () => {
      if (data.log) {
        const r = [];
        for (let k = Math.ceil(Math.log10(a)); k <= Math.log10(b) + 1e-9; k++) r.push(Math.pow(10, k));
        if (r.length >= 2) return r.filter((_, i) => i % Math.max(1, Math.round(r.length / 8)) === 0);
      }
      const raw = (b - a) / 6, mag = Math.pow(10, Math.floor(Math.log10(raw)));
      const step = [1, 2, 5, 10].map(s => s * mag).find(s => s >= raw * 0.999), r = [];
      for (let i = 0, k = Math.ceil(a / step - 1e-9); i < 60 && (k + i) * step <= b + step * 1e-9; i++) r.push((k + i) * step);
      return r;
    };
    const el = (name, attrs, text) => {
      const e = document.createElementNS(NS, name);
      for (const k in attrs) e.setAttribute(k, attrs[k]);
      if (text !== undefined) e.textContent = text;
      return e;
    };
    const draw = () => {
      for (const p of plot.querySelectorAll(".trace")) {
        let d = "", pen = false;
        data.y[+p.dataset.i].forEach((v, i) => {
          const x = data.x[i];
          if (v === null || v === undefined || x === null || (data.log && x <= 0)) { pen = false; return; }
          d += (pen ? "L" : "M") + fx(x).toFixed(1) + " " + fy(v).toFixed(1); pen = true;
        });
        p.setAttribute("d", d);
      }
      for (const e of plot.querySelectorAll("[data-a]")) {
        const p = fx(Math.max(a, +e.dataset.a)), q = fx(Math.min(b, +e.dataset.b)), off = !(q > p);
        e.setAttribute("visibility", off ? "hidden" : "visible");
        if (off) continue;
        if (e.tagName === "rect") { e.setAttribute("x", p); e.setAttribute("width", q - p); }
        else if (e.tagName === "text") e.setAttribute("x", Math.min(p, W - 180) + 4);
        else e.setAttribute("d", `M${p} ${e.dataset.y}H${q}`);
      }
      for (const e of plot.querySelectorAll("[data-x]")) {
        const p = fx(+e.dataset.x);
        if (e.tagName === "text") e.setAttribute("x", p + 4); else e.setAttribute("d", `M${p} ${T}V${H - B}`);
      }
      xt.replaceChildren();
      for (const v of ticks()) xt.append(el("path", {class: "grid", d: `M${fx(v)} ${T}V${H - B}`}),
        el("text", {class: "tick", x: fx(v), y: H - B + 16, "text-anchor": "middle"}, eng(+v.toPrecision(10), data.x_unit)));
      reset.hidden = a === X0 && b === X1;
      cross.setAttribute("d", "");
    };
    const read = i => {
      at = i;
      cross.setAttribute("d", `M${fx(data.x[i])} ${T}V${H - B}`);
      out.replaceChildren();
      const add = (value, label) => { const s = document.createElement("b"); s.textContent = value; out.append(s, " " + label + "   "); };
      add(eng(data.x[i], data.x_unit), "x");
      data.names.forEach((n, k) => { if (shown[k]) add(eng(data.y[k][i] ?? null, data.unit), n); });
    };
    const px = e => { const r = svg.getBoundingClientRect(); return Math.min(W - R, Math.max(L, (e.clientX - r.left) * W / r.width)); };
    const nearest = p => {
      let best = -1, dist = Infinity;
      data.x.forEach((x, i) => { if (x !== null && x >= a && x <= b && Math.abs(fx(x) - p) < dist) { dist = Math.abs(fx(x) - p); best = i; } });
      return best;
    };
    svg.addEventListener("pointermove", e => {
      const i = nearest(px(e));
      if (i >= 0) read(i);
      if (drag !== null && sel) { sel.setAttribute("x", Math.min(drag, px(e))); sel.setAttribute("width", Math.abs(px(e) - drag)); }
    });
    svg.addEventListener("pointerdown", e => {
      if (e.pointerType === "touch") return;
      drag = px(e); sel = el("rect", {class: "sel", x: drag, y: T, width: 0, height: H - T - B}); plot.append(sel); svg.setPointerCapture(e.pointerId);
    });
    svg.addEventListener("pointerup", e => {
      if (drag === null) return;
      const p = px(e), q = drag; drag = null; sel.remove();
      if (Math.abs(p - q) < 6) return;
      const lo = inv(Math.min(p, q)), hi = inv(Math.max(p, q));
      if (data.x.filter(x => x !== null && x >= lo && x <= hi).length >= 3) { a = lo; b = hi; draw(); }
    });
    svg.addEventListener("keydown", e => {
      const step = {ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20}[e.key];
      if (step) { e.preventDefault(); read(Math.min(data.x.length - 1, Math.max(0, (at < 0 ? nearest(L) : at) + step))); }
      if (e.key === "Escape") { a = X0; b = X1; draw(); }
    });
    reset.addEventListener("click", () => { a = X0; b = X1; draw(); });
    for (const k of fig.querySelectorAll(".legend .key")) k.addEventListener("click", () => {
      const i = +k.dataset.i; shown[i] = !shown[i];
      k.setAttribute("aria-pressed", String(shown[i]));
      plot.querySelector(`.trace[data-i="${i}"]`).setAttribute("visibility", shown[i] ? "visible" : "hidden");
      if (at >= 0) read(at);
    });
  }
}
