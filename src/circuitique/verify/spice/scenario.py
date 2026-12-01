"""Operating scenarios of the intent file: what is connected to the design from outside, and which analysis is run."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re

from ..project import ProjectError, need_id, need_keys, need_map, need_text
from ..quantity import parse

MAX_POINTS = 200_000
_ANCHOR = re.compile(r"(?:net:.+|[^\s.:]+(?:\.[^\s.:]+)*\.[^\s.]+)\Z")
_UNIT = {"V": "V", "I": "A"}
_LOAD_UNIT = {"R": "ohm", "C": "F", "L": "H", "I": "A"}


@dataclass
class Source:
    name: str
    kind: str                      # V: plus held above minus; I: current pushed out of plus into the design
    plus: str
    minus: str
    dc: float | None = None
    ac: float = 0.0
    shape: tuple | None = None     # ("pulse" | "sine" | "pwl", values)

    def at(self, t: float) -> float:
        """Its value at a time of a transient analysis."""
        if self.shape is None:
            return self.dc
        kind, v = self.shape
        if kind == "pulse":
            lo, hi, td, tr, tf, pw, per = v
            x = t - td
            if x <= 0:
                return lo
            if per is not None:
                x %= per
            return lo + (hi - lo) * max(0.0, min(1.0, x / tr, 1 - (x - tr - pw) / tf))
        if kind == "sine":
            return v[0] + (v[1] * math.sin(2 * math.pi * v[2] * (t - v[3])) if t > v[3] else 0.0)
        for (t0, a), (t1, b) in zip(v, v[1:]):
            if t <= t1:
                return a + (b - a) * (t - t0) / (t1 - t0)
        return v[-1][1]


@dataclass
class Load:
    name: str
    kind: str                      # R, C, L, or I: a constant current drawn from a and returned to b
    a: str
    b: str
    value: float


@dataclass
class Analysis:
    type: str
    p: dict = field(default_factory=dict)


@dataclass
class Scenario:
    name: str
    ground: str
    temperature: float
    sources: list
    loads: list
    analysis: Analysis
    initial: dict = field(default_factory=dict)
    assume_stable: bool = False     # 'stability: assumed' in the intent file
    text: str = ""

    def source(self, name: str) -> Source | None:
        return next((s for s in self.sources if s.name == name), None)

    def ac_source(self) -> Source | None:
        return next((s for s in self.sources if s.ac), None)


def anchor(v, where: str) -> str:
    if not isinstance(v, str) or not _ANCHOR.match(v):
        raise ProjectError(f"{where}: expected REF.PIN or net:NAME")
    return v


def positive(v, where: str, unit: str | None, *, zero: bool = False) -> float:
    x = parse(v, where, unit)
    if x < 0 or (x == 0 and not zero):
        raise ProjectError(f"{where}: must be {'zero or more' if zero else 'greater than zero'}")
    if x and not 1e-18 <= x <= 1e18:
        raise ProjectError(f"{where}: outside 1e-18 to 1e18")
    return x


def _shape(d: dict, w: str, unit: str):
    given = [k for k in ("pulse", "sine", "pwl") if d.get(k) is not None]
    if len(given) > 1:
        raise ProjectError(f"{w}: more than one of pulse, sine, pwl")
    if not given:
        return None
    kind, raw = given[0], d[given[0]]
    w = f"{w}: {kind}"
    if kind == "pulse":
        # every time is required: ngspice replaces a missing or zero edge by the print step, silently
        need = ("initial", "pulsed", "delay", "rise", "fall", "width")
        p = need_keys(need_map(raw, w), w, (*need, "period"), need)
        t = {k: positive(p[k], f"{w}: {k}", "s", zero=k == "delay") for k in need[2:]}
        period = positive(p["period"], f"{w}: period", "s") if p.get("period") is not None else None
        if period is not None and period < t["rise"] + t["width"] + t["fall"]:
            raise ProjectError(f"{w}: the period is shorter than rise + width + fall")
        return "pulse", (parse(p["initial"], f"{w}: initial", unit), parse(p["pulsed"], f"{w}: pulsed", unit), t["delay"],
                         t["rise"], t["fall"], t["width"], period)
    if kind == "sine":
        p = need_keys(need_map(raw, w), w, ("offset", "amplitude", "frequency", "delay"), ("offset", "amplitude", "frequency"))
        return "sine", (parse(p["offset"], f"{w}: offset", unit), parse(p["amplitude"], f"{w}: amplitude", unit),
                        positive(p["frequency"], f"{w}: frequency", "Hz"), positive(p.get("delay", "0"), f"{w}: delay", "s", zero=True))
    if not isinstance(raw, list) or not 2 <= len(raw) <= 1000 or any(not isinstance(x, list) or len(x) != 2 for x in raw):
        raise ProjectError(f"{w}: expected a list of 2 to 1000 [time, value] pairs")
    pts = [(parse(a, f"{w}: time", "s"), parse(b, f"{w}: value", unit)) for a, b in raw]
    if pts[0][0] != 0 or any(b[0] <= a[0] for a, b in zip(pts, pts[1:])):
        raise ProjectError(f"{w}: times must start at 0 and increase")
    return "pwl", tuple(pts)


def _analysis(raw, w: str, sources: list) -> Analysis:
    d = need_map(raw, w)
    kind = d.get("type")
    if kind == "op":
        need_keys(d, w, ("type",))
        return Analysis("op")
    if kind == "ac":
        need_keys(d, w, ("type", "start", "stop", "points_per_decade"), ("start", "stop"))
        a, b = positive(d["start"], f"{w}: start", "Hz"), positive(d["stop"], f"{w}: stop", "Hz")
        n = _int(d.get("points_per_decade", "50"), f"{w}: points_per_decade", 5, 2000)
        if math.log10(b / a if b > a else 1) < 0.5 - 1e-9:
            raise ProjectError(f"{w}: the sweep must cover at least half a decade")
        if math.log10(b / a) * n * 2 > MAX_POINTS:
            raise ProjectError(f"{w}: too many points")
        driven = [s.name for s in sources if s.ac]
        if len(driven) != 1:
            raise ProjectError(f"{w}: exactly one source must have an ac value, found {len(driven)}")
        return Analysis("ac", {"start": a, "stop": b, "ppd": n})
    if kind == "tran":
        need_keys(d, w, ("type", "stop", "max_step", "start"), ("stop", "max_step"))
        stop, step = positive(d["stop"], f"{w}: stop", "s"), positive(d["max_step"], f"{w}: max_step", "s")
        start = positive(d.get("start", "0"), f"{w}: start", "s", zero=True)
        if start >= stop:
            raise ProjectError(f"{w}: start must be before stop")
        if step > stop / 20 or stop / step > MAX_POINTS:
            raise ProjectError(f"{w}: max_step must give between 20 and {MAX_POINTS} steps")
        return Analysis("tran", {"stop": stop, "step": step, "start": start})
    if kind == "dc":
        need_keys(d, w, ("type", "source", "start", "stop", "step"), ("source", "start", "stop", "step"))
        src = next((s for s in sources if s.name == d["source"]), None)
        if src is None:
            raise ProjectError(f"{w}: source {d['source']!r} is not defined in this scenario")
        u = _UNIT[src.kind]
        a, b = parse(d["start"], f"{w}: start", u), parse(d["stop"], f"{w}: stop", u)
        step = positive(d["step"], f"{w}: step", u)
        n = (b - a) / step
        if b <= a or abs(n - round(n)) > 1e-9 * max(1.0, n) or not 2 <= round(n) <= MAX_POINTS // 2:
            raise ProjectError(f"{w}: stop must be above start by a whole number of steps (2 or more)")
        return Analysis("dc", {"source": src.name, "start": a, "stop": b, "steps": round(n)})
    raise ProjectError(f"{w}: type must be op, ac, tran or dc")


def _int(v, w: str, lo: int, hi: int) -> int:
    x = parse(v, w)
    if x != int(x) or not lo <= x <= hi:
        raise ProjectError(f"{w}: expected a whole number from {lo} to {hi}")
    return int(x)


def parse_scenario(name: str, raw) -> Scenario:
    w = f"scenario {name}"
    d = need_keys(need_map(raw, w), w, ("text", "ground", "temperature", "sources", "loads", "analysis", "initial", "stability"),
                  ("ground", "analysis"))
    sources, loads = [], []
    for n, s in need_map(d.get("sources"), f"{w}: sources").items():
        sw = f"{w}: source {n}"
        need_id(n, sw)
        s = need_keys(need_map(s, sw), sw, ("kind", "plus", "minus", "dc", "ac", "pulse", "sine", "pwl"), ("kind", "plus", "minus"))
        if s["kind"] not in _UNIT:
            raise ProjectError(f"{sw}: kind must be V or I")
        u = _UNIT[s["kind"]]
        dc = parse(s["dc"], f"{sw}: dc", u) if s.get("dc") is not None else None
        shape = _shape(s, sw, u)
        if dc is None and shape is None:
            raise ProjectError(f"{sw}: needs dc, pulse, sine or pwl (a source without a value would silently be 0)")
        ac = positive(s["ac"], f"{sw}: ac", u) if s.get("ac") is not None else 0.0
        if s["plus"] == s["minus"]:
            raise ProjectError(f"{sw}: plus and minus are the same anchor")
        sources.append(Source(n, s["kind"], anchor(s["plus"], f"{sw}: plus"), anchor(s["minus"], f"{sw}: minus"), dc, ac, shape))
    for n, ld in need_map(d.get("loads"), f"{w}: loads").items():
        lw = f"{w}: load {n}"
        need_id(n, lw)
        if any(s.name == n for s in sources):
            raise ProjectError(f"{lw}: the name is used by a source")
        ld = need_keys(need_map(ld, lw), lw, ("kind", "a", "b", "value"), ("kind", "a", "b", "value"))
        if ld["kind"] not in _LOAD_UNIT:
            raise ProjectError(f"{lw}: kind must be R, C, L or I")
        if ld["a"] == ld["b"]:
            raise ProjectError(f"{lw}: a and b are the same anchor")
        u = _LOAD_UNIT[ld["kind"]]
        v = parse(ld["value"], f"{lw}: value", u) if ld["kind"] == "I" else positive(ld["value"], f"{lw}: value", u)
        loads.append(Load(n, ld["kind"], anchor(ld["a"], f"{lw}: a"), anchor(ld["b"], f"{lw}: b"), v))
    if not sources:
        raise ProjectError(f"{w}: needs at least one source")
    temp = parse(d.get("temperature", "27"), f"{w}: temperature", None if not isinstance(d.get("temperature"), str) else "degC"
                 if d["temperature"].rstrip().endswith("degC") else None)
    if isinstance(d.get("temperature"), str) and not re.match(r"[+-]?[0-9.]+(?: ?degC)?\Z", d["temperature"]):
        raise ProjectError(f"{w}: temperature: expected degrees Celsius")
    if not -100 <= temp <= 300:
        raise ProjectError(f"{w}: temperature outside -100 to 300 degC")
    analysis = _analysis(d["analysis"], f"{w}: analysis", sources)
    for s in sources:
        # a step that is a fraction of the period can sample a sine at its zeros only, in both accuracy runs
        if analysis.type == "tran" and s.shape and s.shape[0] == "sine" and analysis.p["step"] * 20 > 1 / s.shape[1][2]:
            raise ProjectError(f"{w}: max_step must be at most a twentieth of the period of source {s.name}")
    initial = {}
    for a, v in need_map(d.get("initial"), f"{w}: initial").items():
        initial[anchor(a, f"{w}: initial")] = parse(v, f"{w}: initial {a}", "V")
    if initial and analysis.type != "tran":
        raise ProjectError(f"{w}: initial conditions only apply to a tran analysis")
    if d.get("stability") not in (None, "checked", "assumed"):
        raise ProjectError(f"{w}: stability must be checked or assumed")
    text = d.get("text") or ""
    if text:
        need_text(text, f"{w}: text")
    return Scenario(name, anchor(d["ground"], f"{w}: ground"), temp, sources, loads, analysis, initial, d.get("stability") == "assumed", text)
