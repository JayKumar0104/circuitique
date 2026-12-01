"""Simulation deck built from the ACTUAL netlist (values, connectivity, do-not-populate marks) and stated model bindings.

Nothing is taken from the specification, and nothing is guessed: a part without positive evidence of what it is and
without a matching binding leaves the deck unbound, and an unbound deck is never simulated. All names in the deck are
generated and all numbers are written with ``repr(float)``, so no text of the design reaches ngspice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import math

from ...model import LoadError, read_input, decode_input, short_repr, strip_net
from ...mutate import _is_stock_library_uri
from ...sexp import ParseError, find, parse as parse_sexp, uq
from ...values import normalise_quantity
from ..quantity import parse
from .bindings import OPEN, PRIMITIVE_UNIT, identity_problems, load_model, lookup, parse_binding
from .models import ModelError
from .scenario import Scenario, parse_scenario

ZERO_OHM = 1e-6      # what a 0 ohm resistor or a stated short is simulated as
STOCK = {
    "R": ("R", "R_Small", "R_US", "R_Small_US"),
    "C": ("C", "C_Small", "C_US", "C_Small_US", "C_Polarized", "C_Polarized_Small", "C_Polarized_US", "C_Polarized_Small_US"),
    "L": ("L", "L_Small", "L_Iron", "L_Iron_Small", "L_Ferrite", "L_Ferrite_Small"),
}
_STOCK_KIND = {name: kind for kind, names in STOCK.items() for name in names}
# Prefixes with which a value without a unit is accepted: "10k" on a capacitor or "100n" on a resistor is a mistake.
_PLAIN_PREFIX = {"R": ("", "m", "k", "K", "M", "G"), "C": ("p", "n", "u", "µ", "μ", "m"), "L": ("p", "n", "u", "µ", "μ", "m")}
_ECHO = {"R": "resistance", "C": "capacitance", "L": "inductance", "V": "dc", "I": "dc"}
# Stability check: a 1 nA, 1 us kick into every node, over three time scales, as (stop, maximum step).
KICKS = ((20e-6, 20e-9), (10e-3, 10e-6), (10.0, 10e-3))
_RELTOL = {"op": 1e-6, "dc": 1e-6, "ac": 1e-6, "tran": 1e-5}


class AnchorError(LoadError):
    """A pin or net named by the intent file cannot be found in the actual design."""


@dataclass
class Element:
    name: str
    letter: str
    nodes: list
    card: str
    ref: str = ""              # part reference, or the source / load name
    value: float | None = None
    groups: list = field(default_factory=list)   # subcircuit: DC label of each port
    inner: list = field(default_factory=list)    # subcircuit: ngspice names of R, C, L inside it with computed values


@dataclass
class Deck:
    scenario: Scenario
    elements: list = field(default_factory=list)
    nodes: dict = field(default_factory=dict)          # raw net name -> node
    pins: dict = field(default_factory=dict)           # (ref, pin) -> node of the net it is on
    labels: dict = field(default_factory=dict)         # node -> net name (or REF.PIN for a pin on no net)
    sources: dict = field(default_factory=dict)        # source name -> Element
    ammeters: dict = field(default_factory=dict)       # (ref, pin) -> Element, current into the part at that pin
    terminals: dict = field(default_factory=dict)      # ref -> its pins in the deck
    unbound: list = field(default_factory=list)        # (ref, why): no simulation
    unsupported: list = field(default_factory=list)    # why the scenario does not apply to this design: no simulation
    blocked: list = field(default_factory=list)        # (kind, why, items): design conditions that make it meaningless
    caveats: list = field(default_factory=list)
    parts: list = field(default_factory=list)
    dnp: list = field(default_factory=list)
    models: dict = field(default_factory=dict)         # ref -> model identity, as text
    files: dict = field(default_factory=dict)          # model path -> sha256
    ranges: list = field(default_factory=list)         # (ref, pin, pin, min, max) stated validity of the model
    spots: list = field(default_factory=list)          # frequencies at which a requirement needs the exact response
    model_text: str = ""
    isolated: frozenset = frozenset()                  # raw nets that hold a single unconnected pin
    raw: dict = field(default_factory=dict)            # (ref, pin) -> raw net name

    @property
    def simulatable(self) -> bool:
        return not (self.unbound or self.unsupported or self.blocked)

    def node(self, anchor: str) -> str:
        """The node of 'REF.PIN' or 'net:NAME' in the actual design."""
        return _anchor_node(self, anchor)

    def used(self, node: str) -> bool:
        return node == "0" or any(node in e.nodes for e in self.elements)

    def circuit_nodes(self) -> list:
        seen = {n for e in self.elements for n in e.nodes if n != "0"}
        return sorted(seen, key=lambda n: (n[0], int(n[1:])))

    def render(self, *, fine: bool = False, echo: bool = False, spot: float | None = None, kick: tuple | None = None) -> str:
        """Deck text. ``fine``: half the step (twice the points) and tighter tolerances, the independent accuracy check.
        ``echo``: an operating point that reads the parsed element values back."""
        a = self.scenario.analysis
        out = ["* circuitique", ".control", "optran 1 1 1 0 0 0", ".endc", f".temp {self.scenario.temperature!r}"]
        if fine:
            out.append(f".options reltol={_RELTOL[a.type]!r}")
        if self.model_text:
            out.append(self.model_text)
        out += [e.card for e in self.elements]
        for anchor, v in self.scenario.initial.items():
            out.append(f".ic v({self.node(anchor)})={v!r}")
        if kick:
            out += [f"i_k{i} 0 {n} DC 0.0 PULSE(0.0 1e-09 1e-06 1e-08 1e-08 1e-06 {kick[0] * 10!r})" for i, n in enumerate(self.circuit_nodes())]
            out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved(), 40)]
            out.append(f".tran {kick[1]!r} {kick[0]!r} 0.0 {kick[1]!r}")
        elif echo:
            out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved() + self.echo_names(), 40)]
            out.append(".op")
        else:
            out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved(), 40)]
            out.append(self.analysis_card(fine) if spot is None else f".ac lin 1 {spot!r} {spot!r}")
        return "\n".join([*out, ".end", ""])

    @property
    def active(self) -> bool:
        """Whether anything in the deck could have gain, so that an operating point could be unstable."""
        return any(e.letter in "XQMJ" for e in self.elements)

    def saved(self) -> list:
        return [f"v({n})" for n in self.circuit_nodes()] + [f"i({e.name})" for e in self.elements if e.letter == "V"]

    def echo_names(self) -> list:
        return [*self.echo_expected(), *self.echo_positive()]

    def echo_positive(self) -> list:
        """Read-back names of computed values inside models; they must come out positive."""
        return [f"@{n}[{_ECHO[n[0].upper()]}]" for e in self.elements for n in e.inner]

    def echo_expected(self) -> dict:
        return {f"@{e.name}[{_ECHO[e.letter]}]": e.value for e in self.elements if e.letter in _ECHO and e.value is not None}

    def analysis_card(self, fine: bool = False) -> str:
        a, p = self.scenario.analysis, self.scenario.analysis.p
        if a.type == "op":
            return ".op"
        if a.type == "ac":
            return f".ac dec {p['ppd'] * (2 if fine else 1)} {p['start']!r} {p['stop']!r}"
        if a.type == "tran":
            h = p["step"] / (2 if fine else 1)
            return f".tran {h!r} {p['stop']!r} 0.0 {h!r}"      # 'start' only limits the windows; the first saved point would not be on it
        step = (p["stop"] - p["start"]) / (p["steps"] * (2 if fine else 1))
        return f".dc {self.sources[p['source']].name} {p['start']!r} {p['stop']!r} {step!r}"

    def expected_sweep(self, fine: bool = False) -> tuple:
        """(first, last, number of points or None) of the analysis vector."""
        a, p = self.scenario.analysis, self.scenario.analysis.p
        k = 2 if fine else 1
        if a.type == "ac":
            return p["start"], p["stop"], int(math.floor(math.log10(p["stop"] / p["start"]) * p["ppd"] * k + 1e-9)) + 1
        if a.type == "tran":
            return 0.0, p["stop"], None
        if a.type == "dc":
            return p["start"], p["stop"], p["steps"] * k + 1
        return 0.0, 0.0, 1

    def digest(self) -> str:
        return hashlib.sha256((self.render() + self.render(fine=True)).encode()).hexdigest()


def _chunks(seq, n):
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def _raw_comps(text: str):
    root = parse_sexp(text)
    for sec in find(root, "components"):
        yield from find(sec, "comp")


def netlist_flags(project) -> tuple:
    """(references marked do-not-populate, notes), read from the netlist artifact itself: the parsed design drops
    properties without a value, and KiCad writes the mark as one."""
    path = project.artifact("netlist")
    if not path:
        raise LoadError("the project names no netlist")
    dnp, notes = set(), []
    try:
        text = decode_input(read_input(path), path, "netlist")
        root = parse_sexp(text)
        if any(len(v) > 1 for v in find(root, "variants")):
            notes.append("the netlist has design variants; only the base design is simulated")
        for comp in _raw_comps(text):
            ref = next((uq(r[1]) for r in find(comp, "ref") if len(r) == 2), None)
            for p in find(comp, "property"):
                name = next((uq(x[1]) for x in find(p, "name") if len(x) > 1), "")
                value = next((uq(x[1]) for x in find(p, "value") if len(x) > 1), "")
                if name.lower() == "dnp" and value.lower() not in ("0", "no", "false"):
                    dnp.add(ref)
    except (ParseError, RecursionError) as e:
        raise LoadError(f"netlist {path}: {e}") from e
    return dnp, notes


def _pins_of(design, ref: str) -> set:
    part = design.parts[ref]
    pins = {p for r, p in design.pins if r == ref}
    lp = design.libparts.get((part.lib, part.libpart))
    return pins | ({p.num for p in lp.pins} if lp else set())


def automatic(design, ref: str) -> tuple:
    """('R' | 'C' | 'L', value, '') if the netlist itself shows what the part is, otherwise (None, None, why not)."""
    part = design.parts[ref]
    kind = _STOCK_KIND.get(part.libpart or "") if part.lib == "Device" else None
    if kind is None:
        return None, None, f"{part.lib or 'no library'}:{part.libpart or 'no symbol'} is not a stock resistor, capacitor or inductor"
    if not _is_stock_library_uri("Device", design.libraries.get("Device")):
        return None, None, "the netlist does not show that library 'Device' is KiCad's stock library"
    if _pins_of(design, ref) != {"1", "2"}:
        return None, None, f"its pins are {', '.join(sorted(_pins_of(design, ref))) or 'none'}, not 1 and 2"
    q = normalise_quantity(part.value) if part.value is not None else None
    if q is None:
        return None, None, f"its value {short_repr(part.value)} is not a quantity"
    unit = PRIMITIVE_UNIT[kind]
    if q.unit not in (None, unit):
        return None, None, f"its value {short_repr(part.value)} is in {q.unit}, not in {unit}"
    if q.unit is None and q.prefix not in _PLAIN_PREFIX[kind]:
        return None, None, f"its value {short_repr(part.value)} states no unit and is not plausible for a {kind}"
    v = float(q.value)
    if v < 0 or (v == 0 and kind != "R") or not math.isfinite(v):
        return None, None, f"its value {short_repr(part.value)} cannot be simulated"
    return kind, v, ""


def _anchor_node(deck: Deck, anchor: str) -> str:
    if anchor.startswith("net:"):
        name = anchor[4:]
        hits = [r for r in deck.nodes if r == name] or [r for r in deck.nodes if strip_net(r) == strip_net(name)]
        hits = [r for r in hits if r not in deck.isolated]
        if len(hits) != 1:
            raise AnchorError(f"{anchor}: {'no such net' if not hits else 'ambiguous net name'} in the actual design")
        return deck.nodes[hits[0]]
    ref, _, pin = anchor.rpartition(".")
    if (ref, pin) not in deck.raw:
        raise AnchorError(f"{anchor}: the actual design has no such pin on any net")
    raw = deck.raw[(ref, pin)]
    if raw in deck.isolated:
        raise AnchorError(f"{anchor}: the pin is not connected to anything in the actual design")
    return deck.nodes[raw]


def _probed_parts(requirements, scenario: str) -> set:
    """(ref, pin or None for every pin) whose current some requirement of the scenario needs."""
    out = set()
    for r in requirements:
        if r.scenario != scenario:
            continue
        if r.kind in ("sim.current", "rating.current"):
            ref = r.params.get("through") or r.params.get("part")
            out.add((ref, r.params.get("pin") or ""))
        elif r.kind in ("sim.power", "rating.power"):
            out.add((r.params.get("part"), None))
    return out


def build_deck(design, project, scenario, overrides: dict | None = None, *, dnp=None, notes=(), requirements=None) -> Deck:
    """Build the deck of one scenario. ``scenario`` is its name or a ``Scenario``. ``overrides`` replaces the values of
    R, C and L parts by number (for statistics). ``dnp`` is read from the netlist file when not given."""
    sc = scenario if isinstance(scenario, Scenario) else parse_scenario(scenario, project.intent.scenarios[scenario])
    if dnp is None:
        dnp, notes = netlist_flags(project)
    d = Deck(sc, raw=dict(design.pins), caveats=list(notes))
    _number_nodes(d, design)
    overrides = dict(overrides or {})
    try:
        ground = d.node(sc.ground)
    except AnchorError as e:
        d.unsupported.append(f"ground: {e}")
        ground = None
    if ground is not None:
        _rename(d, ground, "0")
    probed = _probed_parts(project.intent.requirements if requirements is None else requirements, sc.name)
    counters: dict = {}

    def name(letter):
        counters[letter] = counters.get(letter, 0) + 1
        return f"{letter.lower()}{counters[letter]}"

    wired = [r for r in sorted(design.parts) if any(ref == r for ref, _ in design.pins)]
    loose = [r for r in sorted(design.parts) if r not in wired]
    for ref in loose:
        if not _pins_of(design, ref):
            continue       # mounting holes, fiducials
        d.caveats.append(f"{ref} has no pin on any net and is left out")
    file_of: dict = {}
    defined: dict = {}
    for ref in wired:
        if ref in dnp:
            d.dnp.append(ref)
            d.caveats.append(f"{ref} is marked do-not-populate and is left out")
            continue
        try:
            _add_part(d, design, project, ref, overrides, probed, name, file_of, defined)
        except _Unbound as e:
            d.unbound.append((ref, str(e)))
    for ref in overrides:
        d.unbound.append((ref, "a value override was given, but the part is not a resistor, capacitor or inductor of the deck"))
    d.model_text = "\n".join(f.text for _, f in sorted(file_of.items()))
    for key in project.intent.models:
        if not any(c in key for c in "*?[") and key not in design.parts:
            d.caveats.append(f"model binding {key} matches no part of the design")
    _add_external(d, name)
    for a in sc.initial:
        try:
            n = d.node(a)
            if n == "0" or not d.used(n):
                d.unsupported.append(f"initial condition {a}: the net is ground or is not part of the simulated circuit")
        except AnchorError as e:
            d.unsupported.append(f"initial condition: {e}")
    if d.simulatable:
        _check_topology(d, file_of)
    d.spots = sorted({parse(r.params["frequency"], r.id, "Hz") for r in (project.intent.requirements if requirements is None else requirements)
                      if r.kind == "sim.ac_gain" and r.scenario == sc.name})
    if d.active and sc.analysis.type != "tran":
        d.caveats.append("stability of the operating point is assumed (stated in the intent file)" if sc.assume_stable else
                         "stability of the operating point is checked with the modelled dynamics only; a model without any (an ideal amplifier) hides it")
    if sc.analysis.type in ("ac", "dc"):
        d.caveats.append("the sweep is sampled: a feature narrower than its points can be missed")
    for (ref, pin), e in d.ammeters.items():
        d.labels.setdefault(e.nodes[1], f"{ref}.{pin}")
    return d


class _Unbound(Exception):
    pass


def _number_nodes(d: Deck, design) -> None:
    members: dict = {}
    for key, raw in design.pins.items():
        members.setdefault(raw, []).append(key)
    d.isolated = frozenset(r for r, m in members.items() if len(m) == 1 and (strip_net(r) is None or strip_net(r).startswith("unconnected-")))
    for i, raw in enumerate(sorted(members), 1):
        d.nodes[raw] = f"n{i}"
        d.labels[f"n{i}"] = strip_net(raw) or raw
        for key in members[raw]:
            d.pins[key] = f"n{i}"


def _rename(d: Deck, old: str, new: str) -> None:
    d.nodes = {k: new if v == old else v for k, v in d.nodes.items()}
    d.pins = {k: new if v == old else v for k, v in d.pins.items()}
    d.labels[new] = d.labels.pop(old)


def _add_part(d, design, project, ref, overrides, probed, name, file_of, defined) -> None:
    part = design.parts[ref]
    try:
        hit = lookup(project.intent.models, ref, "model binding")
    except LoadError as e:
        raise _Unbound(str(e)) from None
    if hit is None:
        kind, value, why = automatic(design, ref)
        if kind is None:
            raise _Unbound(f"no model binding, and {why}")
        if any(p not in {x for r, x in design.pins if r == ref} for p in ("1", "2")):
            d.caveats.append(f"{ref} has a pin that is on no net")
        _primitive(d, ref, kind, value, ["1", "2"], overrides, probed, name)
        d.parts.append(ref)
        return
    b = parse_binding(*hit)
    bad = identity_problems(b.expect, part)
    if bad:
        raise _Unbound(f"model binding {b.key} was written for a different part: {'; '.join(bad)}")
    have = _pins_of(design, ref)
    connected = {p for r, p in design.pins if r == ref and d.raw[(r, p)] not in d.isolated}
    d.parts.append(ref)
    if b.action == "open":
        d.caveats.append(f"{ref} is treated as an open circuit (stated in the intent file)")
        return
    if b.action == "short":
        for x, y in b.shorts:
            if x not in have or y not in have:
                raise _Unbound(f"model binding {b.key} shorts pins {x} and {y}, but the part has {', '.join(sorted(have))}")
            _card(d, name("R"), "R", ref, [_pin_node(d, ref, x), _pin_node(d, ref, y)], ZERO_OHM)
        d.caveats.append(f"{ref} joins pins {', '.join(f'{x}-{y}' for x, y in b.shorts)} with {ZERO_OHM:g} ohm (stated in the intent file)")
        return
    if b.action == "primitive":
        if have != {"1", "2"}:
            raise _Unbound(f"a primitive needs pins 1 and 2; the part has {', '.join(sorted(have))}")
        d.caveats.append(f"{ref} is simulated as {b.kind} {b.value:g} as stated in the intent file" + (f" ({b.source})" if b.source else ""))
        _primitive(d, ref, b.kind, b.value, ["1", "2"], overrides, probed, name)
        d.models[ref] = f"{b.kind} {b.value!r}"
        return
    named = [p for p in b.pins if p != OPEN]
    unknown = [p for p in named if p not in have]
    if unknown:
        raise _Unbound(f"model binding {b.key} uses pin {unknown[0]}, which the part does not have")
    missing = sorted(connected - set(named))
    if missing:
        raise _Unbound(f"model binding {b.key} does not cover connected pin {', '.join(missing)}")
    if not connected & set(named):
        raise _Unbound("none of the pins the model uses is connected")
    try:
        f, rel, sha = load_model(project, b.include)
    except (ModelError, LoadError) as e:
        raise _Unbound(f"model binding {b.key}: {e}") from None
    target = b.subckt or b.model
    ports: list = []
    if b.subckt:
        sub = f.subckts.get(b.subckt.lower())
        if sub is None:
            raise _Unbound(f"model binding {b.key}: {rel} does not define subcircuit {b.subckt}")
        if len(sub.ports) != len(b.pins):
            raise _Unbound(f"model binding {b.key}: subcircuit {b.subckt} has {len(sub.ports)} ports, {len(b.pins)} pins are given")
        for p in b.params:
            if p not in sub.params:
                raise _Unbound(f"model binding {b.key}: subcircuit {b.subckt} has no parameter {p}")
        ports = f.port_groups(b.subckt)
        if f.uses_ground(b.subckt):
            if not any(d.pins.get((ref, p)) == "0" for p in named):
                raise _Unbound(f"model binding {b.key}: subcircuit {b.subckt} uses the ground node internally, but no pin of the part it stands for is on "
                               "the ground net, so the model would supply a connection the design does not have")
            d.caveats.append(f"{ref}: model {b.subckt} uses the ground node internally; a wrong ground or supply connection of the part may not show")
    elif f.models.get(b.model.lower()) != b.type:
        raise _Unbound(f"model binding {b.key}: {rel} does not define a {b.type} model named {b.model}")
    if rel not in file_of:
        for n in [*f.subckts, *f.models]:
            if n in defined:
                raise _Unbound(f"{n} is defined in both {defined[n]} and {rel}")
        defined.update({n: rel for n in [*f.subckts, *f.models]})
        file_of[rel] = f
    d.files[rel] = sha
    nodes = []
    for i, p in enumerate(b.pins):
        if p == OPEN:
            nd = f"u{sum(1 for x in d.labels if x[0] == 'u') + 1}"
            d.labels[nd] = f"{ref} port {i + 1} (open)"
            d.caveats.append(f"{ref}: port {i + 1} of model {target} is left open (stated in the intent file)")
        else:
            nd = _sensed(d, ref, p, probed, name, set(named))
        nodes.append(nd)
    letter = "X" if b.subckt else b.type
    nm = name(letter)
    tail = "".join(f" {k}={v!r}" for k, v in b.params.items())
    d.elements.append(Element(nm, letter, nodes, f"{nm} {' '.join(nodes)} {target}{tail}", ref, groups=ports,
                              inner=f.computed(b.subckt, nm) if b.subckt else []))
    d.terminals[ref] = sorted(set(named))
    d.models[ref] = f"{target} from {rel} (sha256 {sha[:12]})"
    d.caveats.append(f"{ref}: model {target}, {b.source}" + (f"; {b.fidelity}" if b.fidelity else "; fidelity not stated"))
    if f.risky:
        d.caveats.append(f"{rel} has expressions (division, logarithm, power or similar) whose domain errors the simulator does not report")
    if b.temperature and not b.temperature[0] <= d.scenario.temperature <= b.temperature[1]:
        d.unsupported.append(f"{ref}: the scenario temperature {d.scenario.temperature:g} degC is outside the stated range of its model "
                             f"({b.temperature[0]:g} to {b.temperature[1]:g} degC)")
    for x, y, lo, hi in b.voltages:
        if x not in have or y not in have:
            raise _Unbound(f"model binding {b.key}: valid_range names a pin the part does not have")
        d.ranges.append((ref, x, y, lo, hi))


def _pin_node(d: Deck, ref: str, pin: str) -> str:
    if (ref, pin) not in d.pins:
        nd = f"p{sum(1 for x in d.labels if x[0] == 'p') + 1}"
        d.pins[(ref, pin)] = nd
        d.labels[nd] = f"{ref}.{pin} (on no net)"
    elif d.raw.get((ref, pin)) in d.isolated:
        note = f"{ref}.{pin} is not connected to anything"
        if note not in d.caveats:
            d.caveats.append(note)
    return d.pins[(ref, pin)]


def _sensed(d: Deck, ref: str, pin: str, probed: set, name, pins) -> str:
    """The node the part itself attaches to: the net, or a node behind a 0 V source that measures the current."""
    outer = _pin_node(d, ref, pin)
    first = min(pins)
    want = (ref, None) in probed or (ref, pin) in probed or ((ref, "") in probed and pin == first)
    if not want:
        return outer
    if (ref, pin) not in d.ammeters:
        inner = f"s{len(d.ammeters) + 1}"
        nm = name("V")
        e = Element(nm, "V", [outer, inner], f"{nm} {outer} {inner} DC 0.0", f"{ref}.{pin}", 0.0)
        d.elements.append(e)
        d.ammeters[(ref, pin)] = e
    return d.ammeters[(ref, pin)].nodes[1]


def _card(d: Deck, nm: str, letter: str, ref: str, nodes: list, value: float) -> None:
    d.elements.append(Element(nm, letter, nodes, f"{nm} {nodes[0]} {nodes[1]} {value!r}", ref, value))


def _primitive(d, ref, kind, value, pins, overrides, probed, name) -> None:
    if ref in overrides:
        value = float(overrides.pop(ref))
        if not math.isfinite(value) or value < 0 or (value == 0 and kind != "R"):
            raise _Unbound(f"override value {value!r} cannot be simulated")
    if kind == "R" and value < ZERO_OHM:
        d.caveats.append(f"{ref} is {value:g} ohm and is simulated as {ZERO_OHM:g} ohm")
        value = ZERO_OHM
    nodes = [_sensed(d, ref, p, probed, name, set(pins)) for p in pins]
    d.terminals[ref] = list(pins)
    _card(d, name(kind), kind, ref, nodes, value)


def _add_external(d: Deck, name) -> None:
    sc = d.scenario
    for s in sc.sources:
        try:
            p, m = d.node(s.plus), d.node(s.minus)
        except AnchorError as e:
            d.unsupported.append(f"source {s.name}: {e}")
            continue
        if p == m:
            d.blocked.append(("sim.source_shorted", f"source {s.name} is shorted by the design: {s.plus} and {s.minus} are both on net "
                              f"{d.labels[p]}", [s.name, s.plus, s.minus]))
            continue
        nm = name(s.kind)
        # SPICE: a current source pushes from its first to its second node through itself, so the nodes are reversed here
        nodes = [p, m] if s.kind == "V" else [m, p]
        dc = s.dc if s.dc is not None else _initial_value(s)
        card = f"{nm} {nodes[0]} {nodes[1]} DC {dc!r}"
        if sc.analysis.type == "ac" and s.ac:
            card += f" AC {s.ac!r}"
        if s.shape and sc.analysis.type == "tran":
            card += " " + _shape_text(s, sc)
        e = Element(nm, s.kind, nodes, card, s.name, dc)
        d.elements.append(e)
        d.sources[s.name] = e
    for ld in sc.loads:
        try:
            a, b = d.node(ld.a), d.node(ld.b)
        except AnchorError as e:
            d.unsupported.append(f"load {ld.name}: {e}")
            continue
        if a == b:
            d.caveats.append(f"load {ld.name} is shorted by the design: {ld.a} and {ld.b} are both on net {d.labels[a]}")
            continue
        nm = name(ld.kind)
        card = f"{nm} {a} {b} {ld.value!r}" if ld.kind != "I" else f"{nm} {a} {b} DC {ld.value!r}"
        d.elements.append(Element(nm, ld.kind, [a, b], card, ld.name, ld.value))


def _initial_value(s) -> float:
    kind, v = s.shape
    return v[0][1] if kind == "pwl" else v[0]


def _shape_text(s, sc) -> str:
    kind, v = s.shape
    if kind == "pulse":
        a, b, td, tr, tf, pw, per = v
        per = per if per is not None else 2 * (td + tr + tf + pw) + 2 * sc.analysis.p["stop"]
        return "PULSE(" + " ".join(repr(x) for x in (a, b, td, tr, tf, pw, per)) + ")"
    if kind == "sine":
        return "SIN(" + " ".join(repr(x) for x in v) + " 0.0)"
    return "PWL(" + " ".join(f"{t!r} {x!r}" for t, x in v) + ")"


def _check_topology(d: Deck, file_of) -> None:
    """Conditions ngspice answers with plausible numbers or with an unexplained failure: voltage sources in a loop, and
    nodes without a DC path to ground."""
    loop: dict = {}
    path: dict = {}

    def root(t, x):
        t.setdefault(x, x)
        while t[x] != x:
            t[x] = t[t[x]]
            x = t[x]
        return x

    def join(t, a, b):
        ra, rb = root(t, a), root(t, b)
        t[ra] = rb
        return ra != rb

    for e in d.elements:
        for n in e.nodes:
            root(path, n)
        if e.letter in ("V", "L") and not join(loop, *e.nodes):
            d.blocked.append(("sim.source_loop", f"{_who(d, e)} closes a loop of voltage sources and inductors through the design's nets "
                              f"{d.labels.get(e.nodes[0], e.nodes[0])} and {d.labels.get(e.nodes[1], e.nodes[1])}: no defined operating point", [e.ref]))
        if e.letter in ("R", "L", "V"):
            join(path, *e.nodes)
        elif e.letter == "X":
            first: dict = {"0": "0"}
            for n, g in zip(e.nodes, e.groups):
                join(path, n, first.setdefault(g, n))
        elif e.letter == "D":
            join(path, *e.nodes)
        elif e.letter in ("Q", "J"):
            join(path, e.nodes[0], e.nodes[1])
            join(path, e.nodes[0], e.nodes[2])
        elif e.letter == "M":
            join(path, e.nodes[0], e.nodes[2])
            if len(e.nodes) > 3:
                join(path, e.nodes[0], e.nodes[3])
    g = root(path, "0")
    if not any("0" in e.nodes for e in d.elements):
        d.blocked.append(("sim.floating", "nothing in the simulated circuit is connected to the ground net", [d.scenario.ground]))
        return
    floating = [n for n in d.circuit_nodes() if root(path, n) != g]
    if floating:
        names = sorted({_label(d, n) for n in floating})
        d.blocked.append(("sim.floating", f"no DC path to ground from {', '.join(names[:6])}" + (" and others" if len(names) > 6 else "")
                          + ": the operating point is undefined", names))


def _label(d: Deck, n: str) -> str:
    if n in d.labels:
        return d.labels[n]
    return next((f"{r}.{p}" for (r, p), e in d.ammeters.items() if e.nodes[1] == n), n)


def _who(d: Deck, e: Element) -> str:
    return ("source " if e.ref in d.sources else "") + e.ref
