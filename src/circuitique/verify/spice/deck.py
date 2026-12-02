"""Simulation deck built from the ACTUAL netlist (values, connectivity, do-not-populate marks) and stated model bindings.

Nothing is taken from the specification: a part that is not a stock R, C or L with a plain value, has no matching binding, or
is contradictorily marked as to whether it is fitted leaves the deck unbound, and an unbound deck is never simulated. What a
binding states (a model, an open, a short) is taken from the intent file; its identity is checked, its truth is not. All names in the deck are
generated and all numbers are written with ``repr(float)``, so no text of the design reaches ngspice.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import copy
import dataclasses
import hashlib
import math
import re

from ...model import LoadError, read_input, decode_input, short_repr, strip_net
from ...mutate import _is_stock_library_uri
from ...sexp import ParseError, find, parse as parse_sexp, uq
from ...values import normalise_quantity
from ..quantity import parse
from .bindings import OPEN, PRIMITIVE_UNIT, identity_problems, load_model, lookup, parse_binding
from .models import ModelError
from .scenario import Scenario, parse_scenario

ZERO_OHM = 1e-6      # what a 0 ohm resistor or a stated short is simulated as
HIGH_OHM = 1e8       # a resistance from here on sets no DC level against junction leakage (and stands for an open in a fault)
STOCK = {
    "R": ("R", "R_Small", "R_US", "R_Small_US"),
    "C": ("C", "C_Small", "C_US", "C_Small_US", "C_Polarized", "C_Polarized_Small", "C_Polarized_US", "C_Polarized_Small_US"),
    "L": ("L", "L_Small", "L_Iron", "L_Iron_Small", "L_Ferrite", "L_Ferrite_Small"),
}
_STOCK_KIND = {name: kind for kind, names in STOCK.items() for name in names}
# Prefixes with which a value without a unit is accepted: "10k" on a capacitor or "100n" on a resistor is a mistake.
_PLAIN_PREFIX = {"R": ("", "m", "k", "K", "M", "G"), "C": ("p", "n", "u", "µ", "μ", "m"), "L": ("p", "n", "u", "µ", "μ", "m")}
_ECHO = {"R": "resistance", "C": "capacitance", "L": "inductance", "V": "dc", "I": "dc"}
# Stability check: the spans over which a small kick is followed. The trapezoidal rule keeps a growing mode growing at any
# step, but the less of it is left the further the step is from the period, so the spans are a decade apart.
KICK_SPANS = tuple(2e-8 * 10 ** k for k in range(12))
KICK_STEPS = 1000                 # steps per span; with inductors, whose resonances can grow slowly,
KICK_STEPS_L = 4000
KICK_SAME = 3                     # from this span on the kick is the same pulse, so the response to it need be measured only once
LIGHT = 0.3                       # samples and corners within this fraction of the netlist's values reuse which spans told something there
_KICK = (1e-17, 1e-9, 1e-6)       # charge, largest current, longest duration
# The second run differs from the first in everything that limits accuracy: tolerances, the conductance ngspice adds across
# every junction (gmin), the charge below which it does not control its step (chgtol), and the step.
_FINE = {"op": "reltol=1e-06", "dc": "reltol=1e-06", "ac": "reltol=1e-06", "tran": "reltol=1e-05 trtol=1"}
_FINE_ALL = "gmin=1e-15 abstol=1e-15 vntol=1e-09 chgtol=1e-20"
# Where an ordinary switching circuit does not converge like that: milder steps of the same, each still different from the first run.
FINE = (_FINE_ALL, "gmin=1e-13 abstol=1e-13 vntol=1e-09 chgtol=1e-20", "gmin=1e-13 abstol=1e-12 vntol=1e-08", "gmin=1e-13 abstol=1e-12")
# Settings of the stability check, and the milder ones where they do not converge.
KICK = ("reltol=1e-05 vntol=1e-09", "reltol=0.0001 vntol=1e-08 abstol=1e-11", "reltol=0.001 abstol=1e-10 method=gear")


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
    held: list = field(default_factory=list)     # subcircuit: whether the model itself gives each port a voltage
    inner: list = field(default_factory=list)    # subcircuit: ngspice names of R, C, L inside it with computed values
    external: bool = False     # a source or load of the scenario, not part of the design
    ports: list = field(default_factory=list)    # model: the actual pin of each port, in node order ('open' for an open port)
    port_names: list = field(default_factory=list)   # subcircuit: the model's own name of each port, in node order
    units: list = field(default_factory=list)        # subcircuit: the calls inside it that each port reaches (models.ModelFile.units)
    firm: list = field(default_factory=list)         # subcircuit: label of each port; ports with the same label are joined inside through
                                                     # at most models.FIRM_OHM per step and no junction ('0': to ground)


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
    times_light: list = field(default_factory=list)    # the same for a variant of the design
    times: list = field(default_factory=list)          # times of a transient at which the stability of the state is checked
    model_text: str = ""
    isolated: frozenset = frozenset()                  # raw nets that hold a single unconnected pin
    raw: dict = field(default_factory=dict)            # (ref, pin) -> raw net name
    polarised: frozenset = frozenset()                 # references of polarised capacitors (by their symbol)
    unknown_polarity: set = field(default_factory=set) # capacitors whose symbol does not say whether they are polarised
    varied: bool = False                               # some values are not the netlist's (statistics): a reduced stability check
    thorough: bool = False                             # a variant whose state a verdict rests on (a tolerance corner): the full stability check
    nominal: dict = field(default_factory=dict)        # ref -> value of the netlist where it was varied, if by at most LIGHT
    far: bool = False                                  # a value was varied by more than LIGHT
    mild: int = 0                                      # which of FINE is used
    rests: list = field(default_factory=list)          # times of a transient at which it is compared with the point it would come to rest at
    outputs: list = field(default_factory=list)        # (ref, pin, above, below): driving pins of models, and on which side of the supply they may not lie
    unranged: list = field(default_factory=list)       # parts whose binding does not state the supply range the model was made for: no pass rests on it
    unfed: list = field(default_factory=list)          # why a pin of a model is fed by nothing but the model itself: no pass rests on it
    roles: dict = field(default_factory=dict)          # ref -> {pin: role} stated in the binding
    unroled: list = field(default_factory=list)        # (ref, pins, how to state them): parts whose pin roles nothing establishes
    open_loop: list = field(default_factory=list)      # (ref, input pins, output pins) of amplifiers whose outputs reach no input of their own at DC
    actions: dict = field(default_factory=dict)        # ref -> what its binding in the intent file does: open, short, primitive or include
    no_dc: list = field(default_factory=list)          # diagnosis of each group of nodes without a DC path to ground (see _diagnose)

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

    def render(self, *, fine: bool = False, echo: bool = False, spot: float | None = None, until: float | None = None) -> str:
        """Deck text. ``fine``: half the step (twice the points) and tighter numerical settings, the second run that the error
        estimate is taken from. ``echo``: an operating point that reads the parsed element values back. ``until``: the fine
        transient, stopped there, with every node and current saved (for a restart from that state)."""
        a = self.scenario.analysis
        out = ["* circuitique", ".control", "optran 1 1 1 0 0 0", ".endc", f".temp {self.scenario.temperature!r}"]
        if fine or until is not None:
            out.append(f".options {self.fine_options(a.type)}")
        if self.model_text:
            out.append(self.model_text)
        out += [e.card for e in self.elements]
        for anchor, v in self.scenario.initial.items():
            out.append(f".ic v({self.node(anchor)})={v!r}")
        if until is not None:
            h = a.p["step"] / 2
            end = max(until, 4 * h)
            out += [".save all", f".tran {h!r} {end!r} {max(0.0, end - 4 * h)!r} {h!r}"]
        elif echo:
            out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved() + self.echo_names(), 40)]
            out.append(".op")
        else:
            out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved(), 40)]
            out.append(self.analysis_card(fine) if spot is None else f".ac lin 1 {spot!r} {spot!r}")
        return "\n".join([*out, ".end", ""])

    def fine_options(self, kind: str) -> str:
        loose = _FINE[kind].replace(" trtol=1", "") if self.mild > 1 else _FINE[kind]
        return f"{loose.replace('1e-05', '0.0001') if self.mild > 2 else loose} {FINE[self.mild]}"

    @property
    def active(self) -> bool:
        """Whether anything in the deck could have gain, so that an operating point could be unstable."""
        return any(e.letter in "XQMJ" for e in self.elements)

    @property
    def inner_inductors(self) -> bool:
        return any(e.letter == "X" for e in self.elements) and bool(re.search(r"(?mi)^l\w*\s", self.model_text))

    def kick_grid(self) -> list:
        """(span, step) of each run of the stability check."""
        n = KICK_STEPS_L if self.resonant else KICK_STEPS
        return [(w, w / n) for w in KICK_SPANS]

    @property
    def light(self) -> bool:
        """Whether this is a variant of the design (statistics: changed values or an inserted fault). Its stability is checked on
        every second span, which shows what grows by 4 % of its angular frequency or more, and at fewer points. The design as
        it is, is never checked like this, nor is a variant a verdict rests on (``thorough``: a tolerance corner)."""
        return not self.thorough and (self.varied or any(e.ref.startswith("fault ") and not e.external for e in self.elements))

    def nominal_key(self) -> str:
        """Identity of the circuit with the netlist's own values; '' if a value is far from them."""
        if self.far:
            return ""
        a = self.scenario.analysis
        rows = [(e.name, *e.nodes, repr(self.nominal.get(e.ref, e.value)) if e.letter in "RCL" and not e.external else e.card) for e in self.elements]
        return hashlib.sha256(repr((rows, self.model_text, a.type, sorted(a.p.items()), self.scenario.temperature, sorted(self.scenario.initial.items()))).encode()).hexdigest()

    @property
    def resonant(self) -> bool:
        return self.inner_inductors or any(e.letter == "L" for e in self.elements)

    def kick_choice(self) -> list:
        """Which spans are run: all, or for a variant without inductors every second one."""
        return list(range(1, len(KICK_SPANS), 2)) if self.light and not self.resonant else list(range(len(KICK_SPANS)))

    def kick_batch(self, jobs: list, held: dict | None, state: dict | None) -> str:
        """One deck that runs several spans of ``kick_text`` and writes each to a file of its own. ``jobs``: (index, gain)."""
        texts = [self.kick_text(*self.kick_grid()[k], held, state, g).split("\n") for k, g in jobs]
        at = next(i for i, ln in enumerate(texts[0]) if ln.startswith(".tran "))
        ctl = [".control", "set filetype=binary"]
        for j, t in enumerate(texts):
            for ln in t:
                if ln.startswith("i_k"):
                    ctl.append(f"alter @{ln.split(' ', 1)[0]}[pulse] = [ {ln[ln.index('(') + 1:ln.rindex(')')]} ]")
            ctl += [t[at][1:], f"write k{j}.raw"]
        return "\n".join([*texts[0][:at], *ctl, "quit 0", ".endc", ".end", ""])

    def rest_text(self, held: dict) -> str:
        """The operating point with every source at the given value."""
        out = ["* circuitique", ".control", "optran 1 1 1 0 0 0", ".endc", f".temp {self.scenario.temperature!r}", f".options {self.fine_options('op')}"]
        out += [self.model_text] if self.model_text else []
        out += [" ".join([e.name, *e.nodes, "DC", repr(held.get(e.name, e.value))]) if e.letter in "VI" else e.card for e in self.elements]
        out += [".save " + " ".join(chunk) for chunk in _chunks(self.saved(), 40)]
        return "\n".join([*out, ".op", ".end", ""])

    def with_points(self, ppd: int) -> "Deck":
        """A copy of the deck whose AC sweep has ``ppd`` points per decade: a sweep too coarse for the response, run again finer."""
        d = copy.deepcopy(self)
        a = d.scenario.analysis
        d.scenario = dataclasses.replace(d.scenario, analysis=dataclasses.replace(a, p={**a.p, "ppd": ppd}))
        return d

    def with_offset(self, ref: str, pin: str, volts: float) -> "Deck":
        """A copy of the deck with ``volts`` in series with pin ``pin`` of model ``ref``, as an input offset of the part would be."""
        d = copy.deepcopy(self)
        for i, e in enumerate(d.elements):
            if e.ref == ref and not e.external and pin in e.ports:
                k = e.ports.index(pin)
                card = e.card.split(" ")
                if card[1:1 + len(e.nodes)] != list(e.nodes):
                    raise ValueError(f"{e.name}: the card does not list its nodes first")
                card[1 + k] = "o1"
                d.elements[i] = dataclasses.replace(e, nodes=[*e.nodes[:k], "o1", *e.nodes[k + 1:]], card=" ".join(card))
                d.elements.append(Element("vo1", "V", ["o1", e.nodes[k]], f"vo1 o1 {e.nodes[k]} DC {volts!r}", "offset", external=True))
                d.labels["o1"] = f"{ref}.{pin} behind the offset"
                return d
        raise ValueError(f"{ref} has no model port for pin {pin}")

    def kick_text(self, span: float, step: float, held: dict | None = None, state: dict | None = None, gain: dict | None = None) -> str:
        """The circuit twice, with every source constant, and a small current pulse of a different size and sign into every
        node of the second copy only. Both copies are computed at the same times, so their difference is the kick and nothing else.
        ``held``: element name -> source value. ``state``: node (and top level inductor) -> value to start from; without it
        the run starts from the operating point. ``gain``: node -> factor on its kick."""
        out = ["* circuitique", ".control", "optran 1 1 1 0 0 0", ".endc", f".temp {self.scenario.temperature!r}", f".options {KICK[0]}"]
        if self.resonant and span >= 1e-3:
            out.append(".options trtol=100")      # the largest step is what resolves a mode here; without this a ringing diode takes a million steps
        if self.model_text:
            out.append(self.model_text)
        for twin in (False, True):
            for e in self.elements:
                nodes = [_twin(n) if twin else n for n in e.nodes]
                if e.letter in "VI":
                    card = [e.name, *nodes, "DC", repr((held or {}).get(e.name, e.value))]
                else:
                    card = e.card.split(" ")
                    if card[1:1 + len(nodes)] != list(e.nodes):
                        raise ValueError(f"{e.name}: the card does not list its nodes first")
                    card[1:1 + len(nodes)] = nodes
                    if e.letter == "L" and state is not None:
                        card.append(f"ic={state.get(e.name, 0.0)!r}")
                card[0] += "k" if twin else ""
                out.append(" ".join(card))
                if e.letter == "X" and state is not None:
                    pre = f"v({e.name}."
                    out += [f".ic {card[0].join(('v(', '.'))}{k[len(pre):]}={v!r}" for k, v in state.items() if k.startswith(pre) and re.match(r"[\w.]+\)\Z", k[len(pre):])]
        nodes = self.circuit_nodes()
        if state is not None:
            out += [f".ic v({t(n)})={state[f'v({n})']!r}" for n in nodes for t in (str, _twin)]
        wide = min(_KICK[2], span / 20)
        amps = min(_KICK[1], _KICK[0] / wide)
        for i, n in enumerate(nodes):
            x = (gain or {}).get(n, 1.0) * amps * (1 + (i * 0.6180339887498949) % 1) * (-1 if i % 2 else 1)      # no symmetry of the circuit may hide a mode
            out.append(f"i_k{i} 0 {_twin(n)} DC 0.0 PULSE(0.0 {x!r} {span / 50!r} {wide / 100!r} {wide / 100!r} {wide!r} {span * 10!r})")
        out += [".save " + " ".join(chunk) for chunk in _chunks([f"v({t(n)})" for n in nodes for t in (str, _twin)], 40)]
        out.append(f".tran {step!r} {span!r} 0.0 {step!r}" + (" uic" if state is not None else ""))
        return "\n".join([*out, ".end", ""])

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


def _twin(n: str) -> str:
    return n if n == "0" else "k" + n


def _chunks(seq, n):
    return [seq[i:i + n] for i in range(0, len(seq), n)]


def _raw_comps(text: str):
    root = parse_sexp(text)
    for sec in find(root, "components"):
        yield from find(sec, "comp")


class Population(set):
    """References marked do-not-populate. ``unclear``: reference -> why a field of the part contradicts its mark."""

    def __init__(self, refs=(), unclear=None):
        super().__init__(refs)
        self.unclear = dict(unclear or {})


# User fields that people use instead of KiCad's own attribute: name (without case, blanks, '-', '_') -> what a 'yes' means for being fitted.
_FITTED_FIELDS = {"dnp": False, "dnf": False, "dni": False, "dns": False, "nopop": False, "nofit": False, "nomount": False, "donotpopulate": False,
                  "donotplace": False, "donotfit": False, "donotmount": False, "donotinstall": False, "donotstuff": False, "populate": True,
                  "populated": True, "fit": True, "fitted": True, "mount": True, "mounted": True, "install": True, "installed": True, "place": True,
                  "placed": True, "stuff": True, "stuffed": True}
# Names that are as often about how a part is mounted ('Mount: SMD') or about its reliability ('FIT: 5'): only a plain answer counts.
_STYLE_FIELDS = ("fit", "mount", "mounted", "install", "installed", "place", "placed")
_YES, _NO = ("1", "yes", "y", "true", "x"), ("0", "no", "n", "false")


def _field_says(name: str, value: str):
    """Whether a user field says that the part is fitted: True, False, 'unclear', 'empty', or None if it says nothing about that."""
    key = re.sub(r"[\s_\-]", "", name.lower())
    plain = re.sub(r"[\s_\-]", "", value.lower())
    if key not in _FITTED_FIELDS:
        return False if _FITTED_FIELDS.get(plain) is False or plain in ("notfitted", "notpopulated", "unpopulated", "nofitted") else None
    v = value.strip().lower()
    if not v:
        return "empty"
    if v in _YES:
        return _FITTED_FIELDS[key]
    if v in _NO:
        return not _FITTED_FIELDS[key]
    if re.sub(r"[\s_\-]", "", v) in _FITTED_FIELDS:
        return _FITTED_FIELDS[re.sub(r"[\s_\-]", "", v)]
    if plain in ("notfitted", "notpopulated", "unpopulated", "nofitted", "nf"):
        return False
    return None if key in _STYLE_FIELDS else "unclear"


def netlist_flags(project) -> tuple:
    """(``Population``, notes), read from the netlist artifact itself: the parsed design drops properties without a value, and
    KiCad writes its do-not-populate attribute as the property ``dnp`` without one. Nothing else removes a part: a user field
    about population that does not agree with the attribute leaves the part unbound. An empty one (KiCad's field editor adds a
    new field to every symbol) states nothing and is ignored."""
    path = project.artifact("netlist")
    if not path:
        raise LoadError("the project names no netlist")
    dnp, notes, blank = Population(), [], {}
    try:
        text = decode_input(read_input(path), path, "netlist")
        root = parse_sexp(text)
        if any(len(v) > 1 for v in find(root, "variants")):
            notes.append("the netlist has design variants; only the base design is simulated")
        for comp in _raw_comps(text):
            ref = next((uq(r[1]) for r in find(comp, "ref") if len(r) == 2), None)
            says = []
            for p in [*find(comp, "property"), *(f for sec in find(comp, "fields") for f in find(sec, "field"))]:
                name = next((uq(x[1]) for x in find(p, "name") if len(x) > 1), "")
                values = [uq(x[1]) if len(x) > 1 else "" for x in find(p, "value")]
                if p[0] == "property" and name == "dnp" and not values:
                    dnp.add(ref)
                    continue
                text = values[0] if values else next((uq(x) for x in p[1:] if not isinstance(x, list)), "")
                fitted = _field_says(name, text)
                if fitted == "empty":
                    blank.setdefault(name, set()).add(ref)
                elif fitted is not None:
                    says.append((name, text, fitted))
            for name, text, fitted in says:
                if fitted is not (ref not in dnp):
                    dnp.unclear[ref] = (f"its field {name} = {short_repr(text)} does not agree with KiCad's do-not-populate attribute, which is "
                                        f"{'set' if ref in dnp else 'not set'}; it is not known whether the part is fitted")
    except (ParseError, RecursionError) as e:
        raise LoadError(f"netlist {path}: {e}") from e
    for name, refs in sorted(blank.items()):
        notes.append(f"field {name} is empty on {', '.join(sorted(map(str, refs))[:4])}{f' and {len(refs) - 4} more' if len(refs) > 4 else ''}: "
                     "it is ignored, only KiCad's do-not-populate attribute counts")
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
    if q.unit_text in ("f", "h"):
        return None, None, f"its value {short_repr(part.value)} ends in {q.unit_text!r}, which may be meant as a unit or (f) as femto; write F, H or a prefix"
    v = float(q.value)
    if v < 0 or (v == 0 and kind != "R") or not math.isfinite(v):
        return None, None, f"its value {short_repr(part.value)} cannot be simulated"
    return kind, v, ""


def stated_value(kind: str, text) -> float | None:
    """The value a part's Value text states for an R, C or L: the whole text, or else its first word that is a quantity
    ('10k 1%', '100n/50V', 'PTC 1k'). None if it states none."""
    if not isinstance(text, str):
        return None
    for t in (text, *re.split(r"[\s/,;]+", text.strip())):
        m = re.match(r"R([0-9]+)\Z", t)
        if m and kind == "R":
            return float("0." + m.group(1))
        q = normalise_quantity(t)
        if q is not None and q.unit_text not in ("f", "h"):
            return float(q.value) if q.unit in (None, PRIMITIVE_UNIT[kind]) else math.nan
    return None


_LABEL_LIBS = re.compile(r"(Connector|Mechanical|Jumper)")      # their Value is a label
_CONNECTOR_LIBS = re.compile(r"(Connector|Mechanical)")         # what is attached to them is the scenario's to say
_CONDUCTING = re.compile(r"(?i)(?:R|L|Fuse|Polyfuse|FerriteBead|Thermistor|NetTie)(?:_|\Z)")      # Device symbols of parts that conduct at DC
_POLARISED = re.compile(r"(?i)(?:.*[^A-Z])?(?<!un)(?<!non)polari[sz]ed(?![a-z])|CP\d*(?:_Small|_US)?\Z")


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
    d = Deck(sc, raw=dict(design.pins), caveats=list(notes), polarised=frozenset(r for r, p in design.parts.items() if _POLARISED.match(p.libpart or "")))
    unclear = getattr(dnp, "unclear", {})
    _number_nodes(d, design)
    overrides = dict(overrides or {})
    d.varied = bool(overrides)
    for ref, v in overrides.items():
        kind, value, _ = automatic(design, ref) if ref in design.parts else (None, None, "")
        if kind is not None and isinstance(v, (int, float)) and abs(v - value) <= LIGHT * value:
            d.nominal[ref] = value
        else:
            d.far = True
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
        if ref in unclear:
            d.unbound.append((ref, unclear[ref]))
            continue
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
    _check_sources(d)
    for a in sc.initial:
        try:
            n = d.node(a)
            if n == "0" or not d.used(n):
                d.unsupported.append(f"initial condition {a}: the net is ground or is not part of the simulated circuit")
        except AnchorError as e:
            d.unsupported.append(f"initial condition: {e}")
    if d.simulatable:
        _check_topology(d, design)
    if d.simulatable:
        _check_fed(d, design)
        _outputs(d, design)
        _check_ranges(d, design)
        _check_roles(d, design)
        _check_feedback(d, design)
    d.spots = sorted({parse(r.params["frequency"], r.id, "Hz") for r in (project.intent.requirements if requirements is None else requirements)
                      if r.kind == "sim.ac_gain" and r.scenario == sc.name})
    if sc.analysis.type == "tran":
        d.rests = sorted({parse(r.params["until"], r.id, "s") for r in (project.intent.requirements if requirements is None else requirements)
                          if r.kind == "sim.settling_time" and r.scenario == sc.name and r.params.get("final") == "end"})
        d.times = _times(project.intent.requirements if requirements is None else requirements, sc)
        d.times_light = _times(project.intent.requirements if requirements is None else requirements, sc, True)
    if d.active:
        d.caveats.append("stability is assumed (stated in the intent file)" if sc.assume_stable else
                         "stability is checked with the modelled dynamics only, at single points" + (" in time" if sc.analysis.type == "tran" else "")
                         + (" and, for these values, on fewer time scales" if d.varied else "") + "; a model without dynamics (an ideal amplifier) hides it")
    if sc.analysis.type in ("ac", "dc"):
        d.caveats.append("the sweep is sampled: a feature narrower than its points can be missed")
    for (ref, pin), e in d.ammeters.items():
        d.labels.setdefault(e.nodes[1], f"{ref}.{pin}")
    return d


def last_point(r, sc: Scenario) -> float:
    """The last time of a transient, or value of a swept source, that requirement ``r`` looks at."""
    unit = {"tran": "s", "dc": "V"}.get(sc.analysis.type)
    if unit is None or r.params.get("final") == "end":
        return math.inf
    if unit == "V" and sc.source(sc.analysis.p["source"]).kind == "I":
        unit = "A"
    given = [parse(r.params[k], r.id, unit) for k in ("time", "to", "until") if r.params.get(k) is not None]
    return max(given) if given else math.inf


def _times(requirements, sc: Scenario, light: bool = False) -> list:
    stop = sc.analysis.p["stop"]
    out = set()
    for s in () if light else sc.sources:            # between the corners of every source: what is stable before and after may not be there
        kind, v = s.shape or ("", ())
        edges = [x for x, _ in v] if kind == "pwl" else [v[2], v[2] + v[3], v[2] + v[3] + v[5], v[2] + v[3] + v[5] + v[4]] if kind == "pulse" else []
        edges = sorted({0.0, stop, *(x for x in edges if 0 < x < stop)})
        out |= {(a + b) / 2 for a, b in list(zip(edges, edges[1:]))[:20]}
    for r in requirements:
        if r.scenario != sc.name:
            continue
        t = {k: parse(r.params[k], r.id, "s") for k in ("time", "to", "until", "from", "after") if r.params.get(k) is not None}
        end = t.get("to", t.get("until", sc.analysis.p["stop"]))
        begin = t.get("from", t.get("after", 0.0))
        out |= {t["time"]} if "time" in t else {end, (begin + end) / 2}
    return sorted(x for x in out if 0 <= x <= sc.analysis.p["stop"])


class _Unbound(Exception):
    pass


def _value_says_nothing(b, part) -> bool:
    """Whether a binding that names the part by its symbol or footprint only (an open, a short or a primitive) leaves nothing of the
    part unchecked. A binding must not replace a stated value, and a change of the part must unbind it; so the part's value has
    to say nothing that the symbol does not. That holds for the label of a connector, mechanical part or jumper (unless it is a
    quantity), and, for an open binding named by its symbol, for an empty value or one that is the symbol's own name (KiCad's
    default value): any other value fails the test again, so a changed value still makes the binding not apply."""
    if normalise_quantity(part.value or "") is not None:
        return False
    if _LABEL_LIBS.match(part.lib or ""):
        return True
    return b.action == "open" and "expect_symbol" in b.expect and (part.value or "").strip() in ("", (part.libpart or "").strip())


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
        raise _Unbound(f"model binding {b.key} was written for a different part: {'; '.join(bad)}; correct the binding or the design")
    if b.action != "include" and not any(k in b.expect for k in ("expect_value", "expect_field")) and not _value_says_nothing(b, part):
        named = " and ".join(k[7:] for k in ("expect_footprint", "expect_symbol") if k in b.expect)
        raise _Unbound(f"model binding {b.key} ({b.action}) names the part by its {named} only, and its value {short_repr(part.value)} may say what the part "
                       "is, or be a value the binding would replace: add expect_value (the value the binding was written for) or expect_field (for "
                       "example the MPN)" + ("; expect_symbol alone does for an open binding only where the value says nothing beyond the symbol (the "
                                             "label of a connector, test point, jumper or mechanical part, or the symbol's own name)" if b.action == "open" else ""))
    d.actions[ref] = b.action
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
        stock = _STOCK_KIND.get(part.libpart or "") if part.lib == "Device" else None
        if stock not in (None, b.kind):
            raise _Unbound(f"model binding {b.key} simulates it as a {b.kind}, but its symbol is {part.lib}:{part.libpart}")
        stated = stated_value(b.kind, part.value)
        if stated is not None and not math.isclose(stated, b.value, rel_tol=1e-9, abs_tol=0.0):
            raise _Unbound(f"model binding {b.key} simulates it as {b.kind} {b.value:g}, but its value is {short_repr(part.value)}")
        d.caveats.append(f"{ref} is simulated as {b.kind} {b.value:g} as stated in the intent file" + (f" ({b.source})" if b.source else ""))
        if b.kind == "C" and stock is None and ref not in d.polarised:
            d.unknown_polarity.add(ref)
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
    held: list = []
    if b.subckt:
        sub = f.subckts.get(b.subckt.lower())
        if sub is None:
            raise _Unbound(f"model binding {b.key}: {rel} does not define subcircuit {b.subckt}")
        if len(sub.ports) != len(b.pins):
            raise _Unbound(f"model binding {b.key}: subcircuit {b.subckt} has {len(sub.ports)} ports, {len(b.pins)} pins are given")
        for p in b.params:
            if p not in sub.params:
                raise _Unbound(f"model binding {b.key}: subcircuit {b.subckt} has no parameter {p}")
        ports, held = f.port_groups(b.subckt), f.held_ports(b.subckt)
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
    for p, role in b.roles.items():
        if p not in have:
            raise _Unbound(f"model binding {b.key}: roles names pin {p}, which the part does not have")
        types = _pin_types(design, ref, p)
        if types and not _agrees(role, types):
            raise _Unbound(f"model binding {b.key} says pin {p} is {role.replace('_', ' ')}, but its symbol says {', '.join(sorted(types))}: one of them is "
                           "wrong, so the binding is not applied")
    for p, role in b.roles.items():
        if role == "nc" and p in b.pins:
            port = sub.ports[b.pins.index(p)] if b.subckt else f"terminal {b.pins.index(p) + 1}"
            raise _Unbound(f"model binding {b.key} says pin {p} is not connected (nc), but it is bound to port {port} of {target}, which the model connects "
                           "inside, so what is on that pin matters to it: state the pin's actual role, or leave the pin out of 'pins'")
    d.roles[ref] = dict(b.roles)
    d.elements.append(Element(nm, letter, nodes, f"{nm} {' '.join(nodes)} {target}{tail}", ref, groups=ports, held=held,
                              inner=f.computed(b.subckt, nm) if b.subckt else [], ports=list(b.pins), port_names=list(sub.ports) if b.subckt else [],
                              units=f.units(b.subckt) if b.subckt else [], firm=f.port_groups(b.subckt, firm=True) if b.subckt else []))
    d.terminals[ref] = sorted(set(named))
    d.models[ref] = f"{target} from {rel} (sha256 {sha[:12]})"
    if automatic(design, ref)[0] is not None:
        d.caveats.append(f"{ref}: the model replaces the value {short_repr(part.value)}; that the model has this value is not checked")
    d.caveats.append(f"{ref}: model {target}, {b.source}" + (f"; {b.fidelity}" if b.fidelity else "; fidelity not stated"))
    if f.risky:
        d.caveats.append(f"{rel} has expressions (division, logarithm, power or similar) whose domain errors the simulator does not report")
    if b.temperature and not b.temperature[0] <= d.scenario.temperature <= b.temperature[1]:
        d.unsupported.append(f"{ref}: the scenario temperature {d.scenario.temperature:g} degC is outside the stated range of its model "
                             f"({b.temperature[0]:g} to {b.temperature[1]:g} degC)")
    for x, y, lo, hi in b.voltages:
        if x not in have or y not in have:
            raise _Unbound(f"model binding {b.key}: valid_range names a pin the part does not have")
        d.ranges.append((ref, x, y, lo, hi) if hi >= 0 else (ref, y, x, -hi, -lo))      # a supply is stated the other way round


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
        # ngspice would start a transient from the dc value and jump to the shape's first value at time 0
        dc = s.dc if s.dc is not None and (s.shape is None or sc.analysis.type != "tran") else _initial_value(s)
        card = f"{nm} {nodes[0]} {nodes[1]} DC {dc!r}"
        if sc.analysis.type == "ac" and s.ac:
            card += f" AC {s.ac!r}"
        if s.shape and sc.analysis.type == "tran":
            card += " " + _shape_text(s, sc)
        e = Element(nm, s.kind, nodes, card, s.name, dc, external=True)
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
        d.elements.append(Element(nm, ld.kind, [a, b], card, ld.name, ld.value, external=True))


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


def _check_sources(d: Deck) -> None:
    """Sources that do not do in this analysis what the scenario says they do: the scenario does not apply."""
    a = d.scenario.analysis
    stop = a.p["stop"] * (1 + 1e-9) if a.type == "tran" else 0.0
    moving = False
    for s in d.scenario.sources:
        bad = ""
        kind, v = s.shape or ("", ())
        if kind and a.type != "tran" and s.dc is None:
            bad = f"its {kind} does not act in this analysis ({a.type}), and it states no dc value"
        elif kind and a.type == "tran" and s.dc is not None and not math.isclose(s.dc, _initial_value(s), rel_tol=1e-9, abs_tol=1e-12):
            bad = f"its dc value {s.dc:g} contradicts its {kind}, which starts at {_initial_value(s):g}; a transient starts from the latter"
        elif a.type == "dc" and s.name == a.p["source"] and s.dc is not None and not a.p["start"] - 1e-12 <= s.dc <= a.p["stop"] + 1e-12:
            bad = f"its stated dc value {s.dc:g} is not part of the sweep ({a.p['start']:g} to {a.p['stop']:g})"
        elif a.type == "tran" and kind == "pulse" and v[0] != v[1] and v[2] + v[3] > stop:
            bad = f"its pulse reaches its level at {v[2] + v[3]:g} s, after the end of the run ({a.p['stop']:g} s)"
        elif a.type == "tran" and kind == "pwl" and any(x != y and t > stop for (_, x), (t, y) in zip(v, v[1:])):
            bad = f"its pwl still changes after the end of the run ({a.p['stop']:g} s)"
        elif a.type == "tran" and kind == "sine" and v[1] and v[3] + 1 / v[2] > stop:
            bad = f"the run ends ({a.p['stop']:g} s) before its sine completes one period ({v[3] + 1 / v[2]:g} s)"
        if bad:
            d.unsupported.append(f"the scenario does not do what it says. Source {s.name}: {bad}")
        moving = moving or (kind == "sine" and v[1] != 0) or (kind == "pulse" and v[0] != v[1]) or (kind == "pwl" and len({y for _, y in v}) > 1)
    if a.type == "tran" and not moving:
        d.caveats.append("no source changes during this transient" + ("" if d.scenario.initial else ": it only shows the operating point"))


def _root(t: dict, x: str) -> str:
    t.setdefault(x, x)
    while t[x] != x:
        t[x] = t[t[x]]
        x = t[x]
    return x


def _join(t: dict, a: str, b: str) -> bool:
    ra, rb = _root(t, a), _root(t, b)
    t[ra] = rb
    return ra != rb


def _check_topology(d: Deck, design) -> None:
    """Conditions ngspice answers with plausible numbers or with an unexplained failure: voltage sources in a loop, and
    nodes without a DC path to ground (each group of them diagnosed, see ``_diagnose``)."""
    loop: dict = {}
    path: dict = {}
    root, join = _root, _join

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
        d.no_dc = [_ground_diagnosis(d, design)]
        d.blocked.append(("sim.floating", d.no_dc[0]["summary"], [d.scenario.ground]))
        return
    floating = [n for n in d.circuit_nodes() if root(path, n) != g]
    if floating:
        names = sorted({_label(d, n) for n in floating})
        groups: dict = {}
        for n in floating:
            groups.setdefault(root(path, n), set()).add(n)
        d.no_dc = sorted((_diagnose(d, design, nodes) for nodes in groups.values()), key=lambda x: [_natural(t) for t in x["nets"] or ["~"]])
        said = [x["summary"] for x in d.no_dc]
        d.blocked.append(("sim.floating", "; ".join(said[:3]) + (f"; and {len(said) - 3} more groups of nets without a DC path to ground" if len(said) > 3 else ""),
                          names))


# ---- why a group of nodes has no DC path to ground (see _diagnose), and which nodes are held only through junctions (see held_weakly)

_KIND = {"C": "capacitor", "R": "resistor", "L": "inductor", "D": "diode", "Q": "transistor", "M": "MOSFET", "J": "JFET", "S": "switch",
         "V": "voltage source", "I": "current source"}
_ROLE_WORD = {"drive": "output", "input": "input", "biased": "biased input", "passive": "passive", "nc": "not connected", "feed": "supply",
              "return": "ground", "power": "supply"}


def _high(e: Element) -> bool:
    return e.letter == "R" and e.value is not None and e.value >= HIGH_OHM


# element letter -> the pairs of its node positions that a DC path joins (as in _check_topology)
_DC_PAIRS = {"D": lambda e: [(0, 1)], "Q": lambda e: [(0, 1), (0, 2)], "J": lambda e: [(0, 1), (0, 2)],
             "M": lambda e: [(0, 2)] + ([(0, 3)] if len(e.nodes) > 3 else [])}
# causes that make the class of a group 'model', in the order its remedy is chosen: something that conducts at DC is not represented
_MODEL_CAUSES = ("conducts", "model_path", "port_open")


def _natural(s: str) -> list:
    return [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in re.split(r"(\d+)", s) if x]


def _target(d: Deck, ref: str) -> str:
    return d.models.get(ref, "").split(" from ")[0] or "?"


def _open_kind(part) -> str:
    """What an open binding of a part means for a DC path: 'connector' (what is attached to it is the scenario's to say), 'conducts'
    (a part that conducts at DC: a resistor, inductor, fuse, ferrite bead, thermistor, net tie or bridged jumper) or 'unsimulated'."""
    lib, sym = (part.lib or "", part.libpart or "") if part is not None else ("", "")
    if (lib == "Device" and _CONDUCTING.match(sym)) or re.search(r"(?i)bridged|nettie", sym):
        return "conducts"
    if _CONNECTOR_LIBS.match(lib) or re.search(r"(?i)test_?point", sym):
        return "connector"
    return "unsimulated"


def _index(e: Element, pin: str, here: set) -> int:
    """Position of a pin of the part among the nodes of its element."""
    if e.ports and pin in e.ports:
        return e.ports.index(pin)
    if not e.ports and pin in ("1", "2") and len(e.nodes) == 2:
        return int(pin) - 1
    return next(k for k, n in enumerate(e.nodes) if n in here)


def _reach(e: Element, i: int) -> set:
    """Positions of the element's nodes that a DC path through it joins to position i, i included."""
    if e.letter in ("R", "L", "V", "S"):
        return {0, 1} if i in (0, 1) else {i}
    pairs = _DC_PAIRS[e.letter](e) if e.letter in _DC_PAIRS else []
    seen, todo = {i}, [i]
    while todo:
        k = todo.pop()
        for a, b in pairs:
            for x, y in ((a, b), (b, a)):
                if x == k and y not in seen:
                    seen.add(y)
                    todo.append(y)
    return seen


def _port_name(e: Element, i: int) -> str:
    """REF.PIN of position i of a model, or the port where the binding leaves it open."""
    if i < len(e.ports) and e.ports[i] != OPEN:
        return f"{e.ref}.{e.ports[i]}"
    return f"{e.ref} port {i + 1}"


def _pin_cause(d: Deck, design, ref: str, pin: str, inner: dict) -> dict:
    """One design pin attached to a group of nodes without a DC path: what it is, its role where something establishes it, why it
    gives no DC path, a few words for the summary ('brief') and the cause that decides the class (see _diagnose)."""
    part = design.parts.get(ref)
    sym = f"{part.lib or ''}:{part.libpart or ''}" if part is not None else "?"
    node = d.pins[(ref, pin)]
    here = {node} | {s for s, o in inner.items() if o == node}
    row: dict = {"pin": f"{ref}.{pin}"}

    def done(kind, why, cause, brief, role=""):
        row.update(kind=kind, **({"role": role} if role else {}), why=why, brief=brief, cause=cause)
        return row

    if ref in d.dnp:
        return done(f"{sym}, not fitted", "the netlist marks the part do-not-populate, so it is left out", "dnp", "not fitted")
    if d.actions.get(ref) == "open":
        what = _open_kind(part)
        if what == "connector":
            return done(f"{sym}, connector", "nothing is attached to it in this scenario: its binding leaves the connector out (open: true), and the "
                        "scenario states no source or load at this pin", what, "connector bound open, nothing attached in this scenario")
        return done(f"{sym}, bound open", "it is not simulated (open: true)" + (", although such a part conducts at DC" if what == "conducts" else
                                                                                     ", so whatever it conducts at this pin is not represented"),
                    what, f"{sym} bound open, not simulated")
    own = [e for e in d.elements if not e.external and e.ref == ref and set(e.nodes) & here]
    if not own:
        return done(sym, "nothing of the part is simulated at this pin" + (" (its binding shorts other pins only)" if d.actions.get(ref) == "short" else ""),
                    "unsimulated", "not simulated at this pin")
    e = own[0]
    kind = f"model {_target(d, ref)}" if e.letter == "X" else "short (stated in the intent file)" if d.actions.get(ref) == "short" else \
        _KIND.get(e.letter, e.letter)
    if d.raw.get((ref, pin)) in d.isolated:
        return done(kind, "it is connected to nothing else in the netlist", "alone", f"{kind}, connected to nothing else")
    i = _index(e, pin, here)
    if e.letter == "C":
        return done(kind, "a capacitor passes no DC", "capacitor", kind)
    if e.letter == "M" and i == 1:
        return done(kind, "the gate of a MOSFET passes no DC", "gate", "MOSFET gate")
    if e.letter != "X":
        to = sorted({_label(d, inner.get(e.nodes[k], e.nodes[k])) for k in _reach(e, i)} - {_label(d, node)}, key=_natural)
        return done(kind, f"it leads only to {', '.join(to)}, which has no DC path to ground either" if to else "all its pins are on this net", "inside",
                    f"{kind} to {', '.join(to)}" if to else kind)
    role, how = _role(d, design, ref, pin)
    word = _ROLE_WORD.get(role, "") if how not in ("", "name") else ""
    target = _target(d, ref)
    mates = [j for j, x in enumerate(e.groups) if x == e.groups[i] and j != i]
    if mates:
        to = sorted({_port_name(e, j) for j in mates}, key=_natural)
        return done(kind, f"inside model {target} it leads only to {', '.join(to)}, which has no DC path to ground either", "inside",
                    f"{kind}, to {', '.join(to)} inside the model", word)
    port = e.port_names[i] if e.port_names else str(i + 1)
    why = f"model {target} has no DC path from this pin (port {port}) to another pin or to ground"
    if word in ("input", "not connected"):
        return done(kind, why + ("; the input of a real part takes no more than bias and leakage currents" if word == "input" else
                                 "; a pin that is not connected inside the part takes no current"), "input", f"{kind}, {word} pin without a DC path in the model", word)
    return done(kind, why + (f"; the real part conducts at its {word} pin" if word else "; nothing establishes what the pin is (its role)"), "model_path",
                f"{kind}, " + (f"{word} pin" if word else "pin of unknown role") + " without a DC path in the model", word)


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in ("brief", "cause")}


def _diagnose(d: Deck, design, nodes: set) -> dict:
    """Why a group of nodes has no DC path to ground, as plain data: its nets, every design pin attached to them (REF.PIN, what it is,
    its role where known, why it gives no DC path), the scenario's sources and loads and the model ports attached ('other'), the
    missing fact, a remedy and a YAML template whose values are placeholders for the engineer, never values of the design. The
    class says where the missing fact belongs:

    - 'model': a part that conducts at DC is attached but not represented (a resistor-like part bound open, a model without the DC
      path the part has at that pin, a model port the binding leaves open), or a part bound open that is not a connector;
    - 'scenario': otherwise, a connector bound open is attached, so what holds the net is the scenario's to say, as a load;
    - 'design': every attached part is simulated (or not fitted) and the netlist itself gives the group no resistor, inductor or
      source path, only capacitors, high-impedance inputs and the like.

    It says what the netlist and the models do and do not establish, never that a net of the board floats."""
    inner = {e.nodes[1]: e.nodes[0] for e in d.ammeters.values()}
    nets = sorted({d.labels[n] for n in nodes if n[0] in "np" and n in d.labels}, key=_natural)
    pins = sorted(((r, p) for (r, p), n in d.pins.items() if n in nodes), key=lambda x: (_natural(x[0]), _natural(x[1])))
    rows = [_pin_cause(d, design, r, p, inner) for r, p in pins]
    other = []
    for e in d.elements:
        if e.external and set(e.nodes) & nodes:
            what, kind = f"{'source' if e.ref in d.sources else 'load'} {e.ref}", f"{_KIND.get(e.letter, e.letter)} of the scenario"
            if e.letter in ("I", "C"):
                why = "a current source sets a current, not a voltage" if e.letter == "I" else "a capacitor passes no DC"
                other.append({"element": what, "kind": kind, "why": why, "brief": kind, "cause": "current" if e.letter == "I" else "capacitor"})
            else:
                to = sorted({_label(d, n) for n in e.nodes} - set(nets), key=_natural)
                other.append({"element": what, "kind": kind, "why": "it leads only to nets of this group" + (f" ({', '.join(to)})" if to else ""),
                              "brief": kind, "cause": "inside"})
        elif e.letter == "X" and not e.external:
            for i, (n, p) in enumerate(zip(e.nodes, e.ports)):
                if p == OPEN and n in nodes:
                    port = e.port_names[i] if e.port_names else str(i + 1)
                    mates = [j for j, x in enumerate(e.groups) if x == e.groups[i] and j != i]
                    other.append({"element": f"{e.ref} port {i + 1} ({port})", "kind": f"model {_target(d, e.ref)}",
                                  "why": "the binding leaves this port of the model open, and the model joins it to "
                                         + (f"{', '.join(_port_name(e, j) for j in mates)} only" if mates else "no other port and not to ground"),
                                  "brief": "model port left open", "cause": "inside" if mates else "port_open"})
    causes = [x["cause"] for x in [*rows, *other]]
    cls = "model" if any(c in _MODEL_CAUSES for c in causes) else "scenario" if "connector" in causes else "model" if "unsimulated" in causes else "design"
    where = ", ".join(nets) or ", ".join(x["element"] for x in other) or "?"
    listed = [f"{x.get('pin') or x['element']} ({x['brief']})" for x in [*rows, *other]]
    attached = "; ".join(listed[:6]) + (f"; and {len(listed) - 6} more" if len(listed) > 6 else "")
    sc = d.scenario.name
    if cls == "scenario":
        loose = [x["pin"] for x in rows if x["cause"] == "connector"]
        name = re.sub(r"\W", "_", loose[0])
        name = name if name not in {ld.name for ld in d.scenario.loads} else name + "_load"
        out = {"missing": f"what holds {' or '.join(loose)} in scenario {sc}: the binding leaves the connector open, and the scenario attaches nothing there",
               "remedy": f"state what is connected at {loose[0]} in scenario {sc} as a load (or a source); the scenario's ground is {d.scenario.ground}"
                         + (f"; one load at any of {', '.join(loose)} gives {where} a DC path" if len(loose) > 1 else ""),
               "template": f'loads: {{{name}: {{kind: R, a: {loose[0]}, b: "<ENGINEER: the pin it returns to>", '
                           f'value: "<ENGINEER: resistance at {loose[0]} in this scenario>"}}}}'}
        summary = f"the scenario leaves {where} with no DC path to ground: {attached}. State a load at {' or '.join(loose)}"
    elif cls == "model":
        out = _model_remedy(d, design, [*rows, *other])
        summary = f"the model bindings leave {where} with no DC path to ground: {attached}. {out['remedy'][:1].upper()}{out['remedy'][1:]}"
    else:
        out = {"missing": f"a resistor, inductor or source path from {where} to ground: the netlist has none",
               "remedy": "nothing in the intent file can supply it. If the design is meant to have one (a bias or bleed resistor), the netlist lacks it; if the "
                         "circuit relies on leakage or bias currents there, its DC level cannot be simulated with these models",
               "template": ""}
        summary = (f"the netlist has no resistor, inductor or source path from {where} to ground, so the simulated circuit has no DC path there either: "
                   f"{attached}. Its DC level then depends on leakage and bias currents that the models do not represent")
    return {"kind": "no_dc_path", "class": cls, "nets": nets, "pins": [_public(x) for x in rows], "other": [_public(x) for x in other], **out,
            "summary": summary}


def _model_remedy(d: Deck, design, rows: list) -> dict:
    """Missing fact, remedy and template of a group of class 'model', for its first cause in the order of _MODEL_CAUSES, then 'unsimulated'."""
    first = next(x for c in (*_MODEL_CAUSES, "unsimulated") for x in rows if x["cause"] == c)
    if first["cause"] == "port_open":
        ref = first["element"].split(" ")[0]
        return {"missing": f"what {first['element']} of model {_target(d, ref)} is connected to: the binding of {ref} leaves the port open",
                "remedy": f"bind the port to the pin of {ref} it stands for, or use a model that does not need it",
                "template": f'models: {{{ref}: {{pins: "<ENGINEER: the pin of each port, in port order>"}}}}'}
    ref, pin = first["pin"].rsplit(".", 1)
    if first["cause"] == "conducts":
        stock = automatic(design, ref)[0]
        if stock is not None:
            return {"missing": f"what {ref} conducts at DC: it is bound open (open: true), so it is not simulated",
                    "remedy": f"remove the open binding of {ref}: a stock {_KIND[stock]} is simulated with its value from the netlist",
                    "template": ""}
        return {"missing": f"what {ref} conducts at DC: it is bound open (open: true), so it is not simulated",
                "remedy": f"bind {ref} as what it is, for example as a resistor with the value from its data sheet",
                "template": f'models: {{{ref}: {{expect_value: "<ENGINEER: the value the binding is written for>", primitive: {{kind: R, value: '
                            f'"<ENGINEER: its resistance>"}}, source: "<ENGINEER: where that comes from>"}}}}'}
    if first["cause"] == "model_path":
        role = first.get("role", "")
        return {"missing": f"the DC path of {ref} at pin {pin}" + (f" ({role})" if role else ", and what the pin is (its role)")
                           + f": model {_target(d, ref)} has none there",
                "remedy": f"bind a model of {ref} that has the DC path the part has at pin {pin}" + ("" if role else ", and state the pin's role (roles)"),
                "template": f'models: {{{ref}: {{include: "<ENGINEER: model file>", subckt: "<ENGINEER: a subcircuit with a DC path at pin {pin}>", '
                            'pins: "<ENGINEER: the pin of each port, in port order>"'
                            + ("" if role else f', roles: {{"{pin}": "<ENGINEER: the role from the data sheet>"}}') + "}}"}
    return {"missing": f"what {ref} conducts at pin {pin}: it is not simulated",
            "remedy": f"bind a model of {ref}, or, if nothing of it conducts there and something else holds the net in this scenario, state that as a load",
            "template": f'models: {{{ref}: {{expect_value: "<ENGINEER: the value the model is written for>", include: "<ENGINEER: model file>", '
                        'subckt: "<ENGINEER: subcircuit>", pins: "<ENGINEER: the pin of each port, in port order>", '
                        'source: "<ENGINEER: where the model comes from>"}}'}


def _ground_diagnosis(d: Deck, design) -> dict:
    """Nothing simulated touches the ground net: the scenario's ground anchor is on a net the simulated circuit does not use."""
    inner = {e.nodes[1]: e.nodes[0] for e in d.ammeters.values()}
    pins = sorted(((r, p) for (r, p), n in d.pins.items() if n == "0"), key=lambda x: (_natural(x[0]), _natural(x[1])))
    rows = [_pin_cause(d, design, r, p, inner) for r, p in pins]
    net = d.labels.get("0", "0")
    listed = "; ".join(f"{x['pin']} ({x['brief']})" for x in rows[:6]) + (f"; and {len(rows) - 6} more" if len(rows) > 6 else "")
    return {"kind": "no_dc_path", "class": "scenario", "nets": [net], "pins": [_public(x) for x in rows], "other": [],
            "missing": "a ground anchor on a net that the simulated circuit uses",
            "remedy": f"anchor the ground of scenario {d.scenario.name} at a pin of the circuit's reference net",
            "template": 'ground: "<ENGINEER: REF.PIN on the reference net>"',
            "summary": f"nothing in the simulated circuit is connected to the ground net ({d.scenario.ground}, net {net}" + (f": {listed}" if listed else "")
                       + f"). Anchor the ground of scenario {d.scenario.name} at a pin of the circuit's reference net"}


def held_weakly(d: Deck) -> list:
    """Groups of nodes that a DC path joins to ground only through junctions (D, Q, J, M), through model ports that the model itself
    does not hold through a low resistance (``Element.firm``) or through resistances of HIGH_OHM or more (the open of a fault),
    never through a lower resistance, an inductor, a source of the deck or a model's output: one {'nodes', 'nets', 'held_by'} per
    group, 'held_by' listing what joins it to the rest ({'pin' or 'element', 'kind', 'via'}). The DC level of such a node is set
    by the currents of those paths alone; where the junctions block, that is their leakage, which a simulation represents only
    roughly and to which ngspice adds a conductance of its own across every junction (gmin). Works on any deck, also one with a
    fault inserted."""
    strong: dict = {}
    full: dict = {}
    for e in d.elements:
        for n in e.nodes:
            _root(strong, n)
            _root(full, n)
        if e.letter in ("R", "L", "V", "S"):
            if not _high(e):
                _join(strong, e.nodes[0], e.nodes[1])
            _join(full, e.nodes[0], e.nodes[1])
        elif e.letter == "X":
            for labels, t in ((e.firm or e.groups, strong), (e.groups, full)):
                first: dict = {"0": "0"}
                for n, label in zip(e.nodes, labels):
                    _join(t, n, first.setdefault(label, n))
        elif e.letter in _DC_PAIRS:
            for a, b in _DC_PAIRS[e.letter](e):
                _join(full, e.nodes[a], e.nodes[b])
    if "0" not in full:
        return []
    weak: dict = {}
    for n in d.circuit_nodes():
        if _root(full, n) == _root(full, "0") and _root(strong, n) != _root(strong, "0"):
            weak.setdefault(_root(strong, n), set()).add(n)
    out = []
    for nodes in weak.values():
        held = []
        for e in d.elements:
            if e.letter in _DC_PAIRS:
                for a, b in _DC_PAIRS[e.letter](e):
                    for i, j in ((a, b), (b, a)):
                        if e.nodes[i] in nodes and e.nodes[j] not in nodes:
                            held.append({"pin": _port_name(e, i), "kind": _KIND[e.letter], "via": "junction"})
            elif e.letter == "X" and len(e.groups) == len(e.nodes):
                for i, n in enumerate(e.nodes):
                    if n in nodes and (e.groups[i] == "0" or any(e.groups[j] == e.groups[i] and e.nodes[j] not in nodes for j in range(len(e.nodes)))):
                        held.append({"pin": _port_name(e, i), "kind": f"model {_target(d, e.ref)}", "via": "a path inside the model that is no low resistance"})
            elif _high(e):
                for i, j in ((0, 1), (1, 0)):
                    if e.nodes[i] in nodes and e.nodes[j] not in nodes:
                        terminals = d.terminals.get(e.ref, ())
                        where = {"pin": f"{e.ref}.{terminals[i]}"} if not e.external and len(terminals) == 2 else {"element": e.ref}
                        held.append({**where, "kind": f"resistance of {e.value:g} ohm", "via": f"a resistance of {HIGH_OHM / 1e6:g} Mohm or more"})
        nets = sorted({d.labels[n] for n in nodes if n[0] in "np" and n in d.labels}, key=_natural)
        if nets:
            out.append({"nodes": sorted(nodes, key=_natural), "nets": nets, "held_by": [dict(t) for t in dict.fromkeys(tuple(h.items()) for h in held)]})
    return sorted(out, key=lambda x: [_natural(t) for t in x["nets"]])


# Pin types (KiCad) through which a part takes current or a signal, and those with which it drives.
_SINK, _DRIVE = ("power_in", "input"), ("output", "power_out", "open_collector", "open_emitter", "tri_state", "no_connect")
_VAGUE = {"passive", "unspecified", "free"}
_RETURN = re.compile(r"(?:V-|VS-|VSS[A-Z]?|VEE|[ADPS]?GND[A-Z]?\d*|COM)\Z")
_FEED = re.compile(r"(?:V\+|VS\+|VCC[A-Z]?|[AD]?VDD[A-Z]?|VIN|VBAT)\Z")


def _pin_types(design, ref: str, pin: str) -> set:
    """The KiCad types of a pin: those of the netlist's node, or the symbol's where the node does not say more than 'passive'."""
    types = {t.split("+")[0] for _, t in design.pin_meta.get((ref, pin), ()) if t}
    return types if types - _VAGUE else {p.pin_type.split("+")[0] for p in _lib_pins(design, ref) if p.num == pin and p.pin_type} or types


def _lib_pins(design, ref: str):
    part = design.parts[ref]
    lp = design.libparts.get((part.lib, part.libpart))
    return lp.pins if lp else ()


_ROLE = {"input": "input", "biased_input": "biased", "output": "drive", "open_collector": "drive", "open_emitter": "drive", "supply": "feed", "ground": "return",
         "passive": "passive", "nc": "nc"}
_STATED = {"input": "input", "biased": "biased_input", "drive": "output", "feed": "supply", "return": "ground", "passive": "passive", "nc": "nc"}


def _agrees(role: str, types: set) -> bool:
    """Whether a role stated in a binding agrees with the KiCad types of the pin; vague types agree with any role."""
    if types <= _VAGUE or "bidirectional" in types:
        return True
    if types <= set(_DRIVE):
        return role == "nc" if types == {"no_connect"} else role in ("output", "open_collector", "open_emitter")
    if types == {"input"}:
        return role in ("input", "biased_input")
    if "power_in" in types and types <= set(_SINK):
        return role in ("supply", "ground")
    return True


def _names(design, ref: str, pin: str, types: set) -> set:
    names = {re.sub(rf"_{re.escape(pin)}\Z", "", n).upper() for n, _ in design.pin_meta.get((ref, pin), ())}
    names |= {p.name.upper() for p in _lib_pins(design, ref) if p.num == pin}
    if "COM" in names and types != {"power_in"}:
        names.discard("COM")           # the common contact of a switch
    return names


def _role(d: Deck, design, ref: str, pin: str) -> tuple:
    """(role, how it is known) of a pin of a model. Roles: 'drive', 'input', 'biased' (an input the part biases itself), 'passive',
    'nc', 'feed' (current flows into it), 'return' (out of it), 'power' (a supply pin of either kind) or ''. Known by 'binding',
    'type' (KiCad's pin type) or 'range' (a valid_range with a positive minimum), which establish it, or by 'name', which is a
    hint only: a name says what a pin is called, not what the model makes of it."""
    if pin in d.roles.get(ref, {}):
        return _ROLE[d.roles[ref][pin]], "binding"
    types = _pin_types(design, ref, pin)
    if types and types <= set(_DRIVE):
        return "drive", "type"
    if types == {"input"}:
        return "input", "type"
    first = any(r == ref and x == pin and lo > 0 for r, x, _, lo, _ in d.ranges)
    second = any(r == ref and y == pin and lo > 0 for r, _, y, lo, _ in d.ranges)
    if first != second:
        return ("feed" if first else "return"), "range"
    if not types - _VAGUE and _two_pin(d, design, ref):
        return "passive", "two-pin"       # nothing to feed or supply: what it does depends only on its two nets
    names = _names(design, ref, pin, types)
    ret, feed = any(_RETURN.match(n) for n in names), any(_FEED.match(n) for n in names)
    by_name = ("return" if ret else "feed") if ret != feed else ""
    if types and "power_in" in types and types <= set(_SINK):
        return by_name or "power", "type"
    if first:
        return by_name or "power", "range"
    return by_name, "name" if by_name else ""


def _two_pin(d: Deck, design, ref: str) -> bool:
    """A part with two pins, simulated by a model with two ports."""
    own = [e for e in d.elements if e.ref == ref and not e.external]
    return len(_pins_of(design, ref)) == 2 and len(own) == 1 and len([p for p in own[0].ports if p != OPEN]) == 2


_IN_NAME = re.compile(r"(?:IN[+-]?|[+-]IN|INP|INN|INPUT|NINV|INV|[+-]|REF|ADJ|FB|SENSE|CV|CTRL|TRIG|THR|EN|RESET)\Z")
_OUT_NAME = re.compile(r"(?:V?OUT\w*|VO|Q|O)\Z")
_SUPPLY_NAME = re.compile(r"(?:VP|VPOS|VCC\w*|VDD\w*|V\+|VS\+|VIN|VBAT|SUPPLY)\Z")
_GROUND_NAME = re.compile(r"(?:VN|VNEG|VEE|VSS\w*|V-|VS-|\w?GND\w*|0)\Z")


def _suggest(d: Deck, design, ref: str, pin: str) -> str:
    """A role to suggest for a pin nothing establishes the role of: what its name hints at, else passive. Only a suggestion."""
    role = _pin_role(d, design, ref, pin)
    if role == "power":
        return "supply"
    if role in _STATED:
        return _STATED[role]
    own = next((e for e in d.elements if e.ref == ref and not e.external and pin in e.ports), None)
    port = [own.port_names[own.ports.index(pin)].upper()] if own is not None and own.port_names else []
    names = [*port, *sorted(_names(design, ref, pin, _pin_types(design, ref, pin)))]      # the model's own port name first
    for n in names:
        for pattern, said in ((_SUPPLY_NAME, "supply"), (_GROUND_NAME, "ground"), (_IN_NAME, "input"), (_OUT_NAME, "output")):
            if pattern.match(n):
                return said
    return "passive"


def _pin_role(d: Deck, design, ref: str, pin: str) -> str:
    return _role(d, design, ref, pin)[0]


def _outputs(d: Deck, design) -> None:
    """Driving pins of models whose supply pins are known from a voltage range with a positive minimum. A pin that the binding
    states a range of its own for is left to that; an open collector may be pulled up above the supply, an open emitter down below it."""
    def power(ref, pin) -> bool:       # a range may also be stated between two inputs
        types = _pin_types(design, ref, pin)
        return bool(types & {"power_in", "power_out"}) or _pin_role(d, design, ref, pin) in ("feed", "return", "power") or \
            any(_RETURN.match(n) or _FEED.match(n) for n in _names(design, ref, pin, types))

    supply = {x for ref, p, q, lo, _ in d.ranges if lo > 0 and power(ref, p) and power(ref, q) for x in ((ref, p), (ref, q))}
    stated = {x for ref, p, q, _, _ in d.ranges for x in ((ref, p), (ref, q))}
    for ref in sorted({r for r, _ in supply}):
        for pin in d.terminals.get(ref, ()):
            types = _pin_types(design, ref, pin) - {"no_connect"}
            if (ref, pin) in stated or _pin_role(d, design, ref, pin) != "drive":
                continue
            said = d.roles.get(ref, {}).get(pin)
            if said in ("output", "open_collector", "open_emitter") and not types & {"open_collector", "open_emitter"}:
                d.outputs.append((ref, pin, said != "open_collector", said != "open_emitter"))
            elif types and types <= set(_DRIVE):
                d.outputs.append((ref, pin, "open_collector" not in types, "open_emitter" not in types))


def _check_fed(d: Deck, design) -> None:
    """Supply, ground and input pins of subcircuit models that reach ground only through the model itself. A behavioural model has
    paths of its own between all its pins, so it gives such a pin a voltage and may work on as if it were connected. A pin counts
    as fed if a DC path leads from its net to ground that does not enter a part through one of its supply or input pins; from a
    supply pin, a diode is crossed only in the direction the pin's current has, and the part's own output not at all. An input may
    be fed by its own part's output, and a pin that nothing says the purpose of by whatever else is on its net. A divider or a
    resistor inside the model is no feed: a generic model's input network is a convenience of the model, not of the part. An input
    that the part really biases itself is stated as such in the binding (roles: biased_input). A model that leaves out a supply pin
    would not notice that it is open either."""
    parts = {e.ref: e for e in d.elements if e.letter == "X" and e.ref in d.terminals}
    role = {(ref, pin): _pin_role(d, design, ref, pin) for ref in parts for pin in d.terminals[ref]}
    on: dict = {}
    for ref in parts:
        for pin in d.terminals[ref]:
            on.setdefault((ref, d.pins[(ref, pin)]), []).append(pin)
    inner = {e.nodes[1]: e.nodes[0] for e in d.ammeters.values()}
    meters = list(d.ammeters.values())
    at: dict = {}
    for e in d.elements:
        if e not in meters:
            for i, n in enumerate(e.nodes):
                at.setdefault(inner.get(n, n), []).append((e, i))

    def exits(e, i, node, own, kind) -> list:
        if e.letter in ("C", "I"):
            return []
        if e.letter == "X" and e.ref in parts:
            if e.ref == own or all(role[(e.ref, p)] in ("feed", "return", "power", "input", "biased", "nc") for p in on.get((e.ref, node), ())):
                return []
            return [n for n, g in zip([*e.nodes, "0"], [*e.groups, "0"]) if g == e.groups[i]]
        if e.letter == "D":
            return [] if kind == ("feed" if i == 0 else "return") else list(e.nodes)
        if e.letter == "M":
            return [e.nodes[k] for k in (0, 2)] if i in (0, 2) else []
        return list(e.nodes)

    def grounded(start, own, kind) -> bool:
        seen, queue = {start}, [start]
        while queue:
            node = queue.pop()
            ours = any(role[(own, p)] == "drive" for p in on.get((own, node), ()))
            if node == "0" or (kind == "input" and ours):
                return True
            if ours and node != start:
                continue           # the part's own output does not carry its supply current
            for e, i in at.get(node, ()):
                for n in (inner.get(x, x) for x in exits(e, i, node, own, kind)):
                    if n not in seen:
                        seen.add(n)
                        queue.append(n)
        return False

    members: dict = {}
    for (ref, pin), raw in design.pins.items():
        if ref not in d.dnp:
            members.setdefault(raw, set()).add((ref, pin))
    flows = {n for e in d.sources.values() if e.letter == "I" and (e.value or any(s.name == e.ref and s.shape for s in d.scenario.sources)) for n in e.nodes}
    for ref in sorted(parts):
        for pin in sorted(_pins_of(design, ref) - set(d.terminals[ref])):
            if (ref, pin) not in design.pins or design.pins[(ref, pin)] in d.isolated:
                if _pin_role(d, design, ref, pin) in ("feed", "return", "power"):
                    d.unfed.append(f"{ref}.{pin} is a supply pin that is not connected, and the model of {ref} does without it")
    for (ref, pin), kind in sorted(role.items()):
        if kind in ("drive", "biased", "passive", "nc"):
            continue
        node, own = d.pins[(ref, pin)], parts[ref]
        others = [e for e, _ in at.get(node, ()) if e is not own]
        if kind:
            fed = grounded(node, ref, kind) or (kind != "return" and node in flows)
        else:
            fed = any(e.external for e in others) or len(members.get(design.pins.get((ref, pin)), ())) > 1
        if not fed:
            held = kind == "input" and others and any(h and inner.get(n, n) == node for n, h in zip(own.nodes, own.held))
            d.unfed.append(f"{ref}.{pin} is connected to nothing that gives it a voltage (net {d.labels.get(node, node)}); "
                           + (f"only the model's own input network holds it, which a generic model has for convenience and the part need not have. "
                              f"If the part itself biases this input, its binding has to say so (roles: {{\"{pin}\": biased_input}})" if held else
                              f"the model of {ref} would supply it itself. If the pin is meant to be open, the binding has to say so"))


def _check_ranges(d: Deck, design) -> None:
    """A model only answers for the supply it was made for, and only a stated range that excludes 0 V shows that the design supplies it
    at all. Parts whose symbol and binding do not tell the supply pins are not asked for one."""
    stated = {(r, p) for r, x, y, lo, _ in d.ranges if lo > 0 for p in (x, y)}
    for ref in sorted({e.ref for e in d.elements if e.letter == "X" and e.ref in d.terminals}):
        role = {p: _pin_role(d, design, ref, p) for p in d.terminals[ref]}
        supply = sorted((p for p in role if role[p] in ("feed", "return", "power")), key=lambda p: (role[p] == "return", p))
        bare = [p for p in supply if (ref, p) not in stated]
        if bare:
            a = next((p for p in bare if role[p] != "return"), None) or next((p for p in supply if role[p] != "return"), "VIN pin")
            b = next((p for p in [*bare[::-1], *supply[::-1]] if p != a), "GND pin")
            d.unranged.append(f"{ref}: the model's supply range is not stated for pin {' and '.join(bare)}, so it is not known whether the design supplies it as the model "
                              "needs. State in its binding the supply range the model was made for (0 V excluded): valid_range: {voltage: "
                              f"[{{between: [\"{a}\", \"{b}\"], min: ..., max: ...}}]}}")


def _check_roles(d: Deck, design) -> None:
    """Every pin of a part simulated by a subcircuit model needs a known role: the checks of what feeds a pin and of the supply range
    rest on it, and a behavioural model works on whatever its pins are connected to. KiCad's pin types tell it; where they say no
    more than passive (or nothing), and no valid_range tells the supply pins, the binding has to state it."""
    for ref in sorted({e.ref for e in d.elements if e.letter == "X" and e.ref in d.terminals}):
        pins = sorted(_pins_of(design, ref), key=lambda p: (len(p), p))
        unknown = [p for p in pins if _role(d, design, ref, p)[1] in ("", "name")]
        if not unknown:
            continue
        how = "roles: {" + ", ".join(f"\"{p}\": {_suggest(d, design, ref, p)}" for p in unknown) + "}, a guess from the pin names to check against the data sheet"
        d.unroled.append((ref, unknown, how))


def _fixed(d: Deck) -> set:
    """Nodes whose voltage a voltage source of the scenario holds against ground: no signal passes through them."""
    out, todo = {"0"}, ["0"]
    while todo:
        n = todo.pop()
        for e in d.elements:
            if e.external and e.letter == "V" and n in e.nodes:
                for m in e.nodes:
                    if m not in out:
                        out.add(m)
                        todo.append(m)
    return out


def _check_feedback(d: Deck, design) -> None:
    """Amplifiers (models with two or more inputs and an output) whose outputs reach none of their own inputs at DC: through resistors,
    inductors, diodes, transistors and other parts from their inputs to their outputs, not through capacitors and not through a node a
    source holds. Their output at an operating point is then decided by the sign of a difference at their inputs, and where that is
    zero, by an offset that a model usually does not have (see engines.ngspice: the analysis is run again with an offset). In a
    package of amplifiers whose model is one call per amplifier, an output counts as fed back only by the inputs of its own call."""
    parts = {e.ref: e for e in d.elements if e.letter == "X" and e.ref in d.terminals}
    role = {ref: {p: _pin_role(d, design, ref, p) for p in d.terminals[ref]} for ref in parts}
    inner = {e.nodes[1]: e.nodes[0] for e in d.ammeters.values()}
    meters = list(d.ammeters.values())
    fixed = _fixed(d)

    def net(n):
        return inner.get(n, n)

    def edges(skip: str) -> dict:
        out: dict = {}

        def add(a, b):
            if net(a) != net(b):
                out.setdefault(net(a), set()).add(net(b))
        for e in d.elements:
            if e in meters or e.ref == skip or e.letter in ("C", "I") or (e.external and e.letter == "V"):
                continue
            if e.letter in ("R", "L", "D", "Q", "J"):
                for a in e.nodes:
                    for b in e.nodes:
                        add(a, b)
            elif e.letter == "M":
                add(e.nodes[0], e.nodes[2])
                add(e.nodes[2], e.nodes[0])
                add(e.nodes[1], e.nodes[0])
                add(e.nodes[1], e.nodes[2])
            elif e.letter == "X":
                r = role.get(e.ref, {})
                pins = e.ports
                for i, a in enumerate(e.nodes):
                    for j, b in enumerate(e.nodes):
                        ra, rb = r.get(pins[i] if i < len(pins) else "", ""), r.get(pins[j] if j < len(pins) else "", "")
                        if i != j and (rb in ("drive", "passive", "") and ra != "nc" or ra in ("passive", "") and rb != "nc"):
                            add(a, b)
        return out

    for ref, e in sorted(parts.items()):
        ins = [p for p in d.terminals[ref] if role[ref][p] == "input"]
        outs = [p for p in d.terminals[ref] if role[ref][p] == "drive"]
        if len(ins) < 2 or not outs:
            continue
        nodes = {p: net(n) for p, n in zip(e.ports, e.nodes) if p in ins or p in outs}
        graph, loose, probe = edges(ref), [], set()
        unit = dict(zip(e.ports, e.units))
        # output by output: in a package of two or four amplifiers, the feedback of one says nothing about another
        for o in outs:
            start = nodes[o]
            if start in fixed or not any(start in (net(x) for x in q.nodes) for q in d.elements if q is not e and q not in meters):
                continue           # an output that drives nothing changes nothing
            seen, todo = {start}, [start]
            while todo:
                n = todo.pop()
                for m in graph.get(n, ()):
                    if m not in seen and m not in fixed:
                        seen.add(m)
                        todo.append(m)
            own = [p for p in ins if len(unit.get(o, ())) == 1 and unit.get(p, set()) & unit[o]] or ins    # its own amplifier's, where that shows
            if not seen & {nodes[p] for p in own}:
                loose.append(o)
                probe.update(own)
        if loose:
            d.open_loop.append((ref, [p for p in ins if p in probe], loose))


def _label(d: Deck, n: str) -> str:
    if n in d.labels:
        return d.labels[n]
    return next((f"{r}.{p}" for (r, p), e in d.ammeters.items() if e.nodes[1] == n), n)


def _who(d: Deck, e: Element) -> str:
    return ("source " if e.ref in d.sources else "") + e.ref
