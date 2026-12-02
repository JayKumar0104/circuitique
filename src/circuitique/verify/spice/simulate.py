"""Guarded ngspice runs. ngspice is an external program, always a separate process in its own scratch directory.

Exit code 0 means nothing: ngspice exits with 0 for aborted work, dropped elements and undefined operating points. A run
counts only if every rule of ``_accept`` holds, and then only together with an echo run (element values read back) and a
second, finer run (from which the numerical error is estimated, not bounded).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import functools
import hashlib
import itertools
import operator
import os
import re
import tempfile

from ..engines.base import find_executable, run_process
from ..model import Status
from .deck import FINE, KICK, KICK_SAME, Deck
from .rawfile import Plot, RawError, read_raw

ENV_VAR = "CIRCUITIQUE_NGSPICE"
LOCATIONS = ("/opt/homebrew/bin/ngspice", "/usr/local/bin/ngspice", "/usr/bin/ngspice", r"C:\Program Files\Spice64\bin\ngspice_con.exe",
             r"C:\Spice64\bin\ngspice_con.exe")
QUALIFIED = "47"
KICK_TIMEOUT = 10.0
KICK_PATIENCE = 2.0       # s: then milder settings are tried
KICKED = 1e-4             # V: what a kick is scaled to
SAME = 1e-4               # V (and 1e-9 A): points of a sweep or a transient closer than this are checked once
NOISE = 100.0             # a difference between the two copies counts only above this many times what they differed by before the kick
LARGE = 10.0              # a copy that was not kicked has left its state if it moved this many slacks away ...
FAR = 0.1                 # ... and this fraction of the largest voltage of the circuit, or keeps moving away while the kicked one departs too
OFFSET = 1e-3             # V in series with an input of an amplifier without DC feedback, either sign: an offset a general-purpose part may have
MAX_RAW = 256 * 1024 * 1024
PLOTS = {"op": "Operating Point", "dc": "DC transfer characteristic", "ac": "AC Analysis", "tran": "Transient Analysis"}
# Messages after which a result is not used, whatever the exit code says.
BAD = re.compile(r"\berror\b|aborted|abort|singular matrix|not a valid|ignor|leading character|transient op\b|stepping failed|too small|"
                 r"out of range|can't find|cannot find|could not|no such|not available|no convergence|iteration limit|unrecognized|"
                 r"unknown|undefined|not found|fatal|failed|warning|illegal|can't|no dc value|redefin|multiple", re.I)
_HARMLESS = re.compile(r"Note: |Note: No compatibility mode|Optran is deselected|Reducing trtol|binary raw file|Doing analysis at|Using SPARSE|"
                       r"No\. of Data|Total |DRAM|Maximum ngspice|Current ngspice|Circuit: ")


@dataclass
class Sim:
    """One scenario's simulation: ``status`` COMPLETED only if the coarse, fine and echo runs were all accepted."""

    deck: Deck
    status: Status
    message: str = ""
    plot: Plot | None = None          # the fine run; what is reported
    coarse: Plot | None = None
    op: Plot | None = None            # operating point from the echo run
    spots: dict = field(default_factory=dict)     # frequency -> (coarse Plot, fine Plot) of a single-point AC analysis
    rests: dict = field(default_factory=dict)     # time -> operating point with the sources held at their values at that time
    unstable: str = ""                # why the operating point is not known to be stable ('' if it is)
    found: list = field(default_factory=list)     # (value of a swept source or None, the evidence)
    unsure: list = field(default_factory=list)    # (time of a transient, value of a swept source, or None; why its stability could not be established)
    notes: list = field(default_factory=list)     # caveats of this run
    beyond: list | None = None        # outputs of models that lie outside their supply (see measure.beyond_supply)
    runtime_s: float = 0.0
    log: list = field(default_factory=list)


def find() -> str | None:
    return find_executable("ngspice", ENV_VAR, LOCATIONS)


@functools.lru_cache(maxsize=8)
def _identity(exe: str, stamp: tuple):
    p = run_process([exe, "-v"], timeout=20)
    m = re.search(rb"ngspice-([0-9][0-9A-Za-z.+\-]*)", p.out + p.err) if p.status is Status.COMPLETED and p.code == 0 else None
    with open(exe, "rb") as fh:
        sha = hashlib.file_digest(fh, "sha256").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.sha256(fh.read()).hexdigest()
    return (m.group(1).decode() if m else None), sha


def identity(exe: str) -> tuple:
    """(version or None, sha256 of the program)."""
    try:
        st = os.stat(exe)
        return _identity(exe, (st.st_mtime_ns, st.st_size, st.st_ino))
    except OSError:
        return None, None


# every place ngspice looks for start-up files is the working directory of the run; relative, because ngspice ends without a
# result where these are longer than about 250 characters
_OWN_DIR = {k: "." for k in ("HOME", "SPICE_SCRIPTS", "SPICE_LIB_DIR", "NGSPICE_INPUT_DIR")}


def run_text(text: str, kind: str, exe: str, workdir: str, timeout: float, cancel=None) -> tuple:
    """(Plot or None, Status, message, seconds) of one deck. Only the process and file level rules; see ``_accept``."""
    with tempfile.TemporaryDirectory(prefix="spice-", dir=workdir or None) as d:
        with open(os.path.join(d, "deck.cir"), "w", encoding="ascii", newline="\n") as fh:
            fh.write(text)
        # an empty start-up file of our own: the installed one, or one named by SPICE_SCRIPTS, can run commands
        open(os.path.join(d, "spinit"), "w").close()
        # -n: without it a .spiceinit in the working or home directory is executed
        p = run_process([exe, "-n", "-b", "-r", "out.raw", "deck.cir"], cwd=d, timeout=timeout, cancel=cancel,
                        env={"LC_ALL": "C", "LANG": "C", "SPICE_ASCIIRAWFILE": "0", **_OWN_DIR})
        if p.status is not Status.COMPLETED:
            return None, p.status, p.message, p.runtime_s
        said = (p.out + b"\n" + p.err).decode("utf-8", "replace")
        first = next((ln.strip() for ln in said.splitlines() if BAD.search(ln) and not _HARMLESS.match(ln.strip())), None)
        if p.code != 0:
            return None, Status.FAILED, f"ngspice exited with {p.code}" + (f": {first[:160]}" if first else ""), p.runtime_s
        if first is not None:
            return None, Status.FAILED, f"ngspice reported: {first[:160]}", p.runtime_s
        raw = os.path.join(d, "out.raw")
        if not os.path.isfile(raw):
            return None, Status.MALFORMED, "ngspice exited with 0 but wrote no raw file", p.runtime_s
        if os.path.getsize(raw) > MAX_RAW:
            return None, Status.MALFORMED, "the raw file exceeds the size limit", p.runtime_s
        try:
            with open(raw, "rb") as fh:
                plot = read_raw(fh.read())
        except (RawError, OSError) as e:
            return None, Status.MALFORMED, f"raw file: {e}", p.runtime_s
    if plot.name != PLOTS[kind] or plot.complex != (kind == "ac"):
        return None, Status.MALFORMED, f"the raw file holds {plot.name!r}, expected {PLOTS[kind]!r}", p.runtime_s
    return plot, Status.COMPLETED, "", p.runtime_s


def run_batch(text: str, count: int, exe: str, workdir: str, timeout: float, cancel, sim: Sim) -> list:
    """The transients of a deck that runs several and writes each to its own raw file; [] if the program did not end cleanly."""
    with tempfile.TemporaryDirectory(prefix="spice-", dir=workdir or None) as d:
        with open(os.path.join(d, "deck.cir"), "w", encoding="ascii", newline="\n") as fh:
            fh.write(text)
        open(os.path.join(d, "spinit"), "w").close()
        p = run_process([exe, "-n", "-b", "deck.cir"], cwd=d, timeout=timeout, cancel=cancel,
                        env={"LC_ALL": "C", "LANG": "C", "SPICE_ASCIIRAWFILE": "0", **_OWN_DIR})
        sim.runtime_s += p.runtime_s
        said = (p.out + b"\n" + p.err).decode("utf-8", "replace")
        if p.status is not Status.COMPLETED or p.code != 0 or any(BAD.search(ln) and not _HARMLESS.match(ln.strip()) for ln in said.splitlines()):
            return []
        out = []
        for j in range(count):
            try:
                with open(os.path.join(d, f"k{j}.raw"), "rb") as fh:
                    plot = read_raw(fh.read())
            except (RawError, OSError):
                plot = None
            out.append(plot if plot is not None and plot.name == PLOTS["tran"] and not plot.complex else None)
        return out


def _accept(plot: Plot, need, sweep: tuple, kind: str) -> str:
    """Why a parsed plot is not the analysis that was asked for ('' if it is)."""
    missing = [v for v in need if v not in plot.data]
    if missing:
        return f"vector {missing[0]} is missing from the raw file"
    n = len(next(iter(plot.data.values())))
    if kind == "op":
        return "" if n == 1 else f"{n} operating points"
    first, last, count = sweep
    s = plot.scale
    if any(b <= a for a, b in zip(s, s[1:])):
        return "the sweep is not increasing"
    tol = 1e-6 * max(abs(first), abs(last))
    if abs(s[0] - first) > tol or abs(s[-1] - last) > tol:
        return f"the sweep runs from {s[0]:g} to {s[-1]:g}, not from {first:g} to {last:g}"
    if count is not None and abs(len(s) - count) > (1 if kind == "ac" else 0):
        return f"{len(s)} points, {count} expected"
    return ""


def simulate(deck: Deck, exe: str | None = None, *, workdir: str = "", timeout: float = 30.0, cancel=None, echo: bool = True, stability: bool = True) -> Sim:
    """Run one deck: echo run, coarse run, fine run. Never raises for anything the simulator does."""
    exe = exe or find()
    if not exe:
        return Sim(deck, Status.UNAVAILABLE, "ngspice was not found")
    if not deck.simulatable:
        return Sim(deck, Status.UNSUPPORTED, "the deck cannot be simulated")
    kind = deck.scenario.analysis.type
    out = Sim(deck, Status.COMPLETED)
    need = [v.lower() for v in deck.saved()]
    jobs = []
    if echo or kind != "op":
        jobs.append(("echo", deck.render(echo=True), "op", (0.0, 0.0, 1)))
    jobs.append(("coarse", deck.render(), kind, deck.expected_sweep()))
    jobs.append(("fine", deck.render(fine=True), kind, deck.expected_sweep(True)))
    for f in deck.spots:
        jobs += [("spot coarse", deck.render(spot=f), kind, (f, f, 1)), ("spot fine", deck.render(fine=True, spot=f), kind, (f, f, 1))]
    quick = 0.0
    for what, text, k, sweep in jobs:
        fine, before = "fine" in what, deck.mild
        while True:
            # a fine run that takes far longer than the first run is stuck
            patience = min(timeout, max(5.0, 20 * quick)) if fine and deck.mild < len(FINE) - 1 else timeout
            plot, status, msg, secs = run_text(text, k, exe, workdir, patience, cancel)
            out.runtime_s += secs
            if not fine or status not in (Status.FAILED, Status.TIMEOUT) or deck.mild == len(FINE) - 1:
                break
            deck.mild += 1
            text = deck.render(fine=True, spot=sweep[0] if "spot" in what else None)
        if what == "coarse":
            quick = secs
        if deck.mild != before:
            if status is not Status.COMPLETED and what == "fine":
                deck.mild = before
            out.notes.append(f"the second run did not converge with the strictest settings and used milder ones ({deck.fine_options(kind)}); the error estimate is taken from it")
        if status is Status.COMPLETED:
            want = need + (deck.echo_names() if what == "echo" else [])
            msg = _accept(plot, want, sweep, k)
            if not msg and k == "tran" and max(b - a for a, b in zip(plot.scale, plot.scale[1:])) > _max_step(deck, what) * 1.01:
                msg = "the simulator did not keep the maximum step"
            status = Status.MALFORMED if msg else status
            if not msg and what == "echo":
                msg = _echo_mismatch(deck, plot)
                status = Status.FAILED if msg else status
        if status is not Status.COMPLETED:
            out.status, out.message = status, f"{what} run: {msg}"
            return out
        if what == "echo":
            out.op = plot
        elif what == "coarse":
            out.coarse = plot
        elif what == "fine":
            out.plot = plot
        else:
            out.spots[sweep[0]] = (*out.spots.get(sweep[0], ()), plot)
    out.op = out.op or out.plot
    for t in deck.rests:
        held = _held(deck, out.plot, _nearest(out.plot.scale, t))
        plot, status, msg, secs = run_text(deck.rest_text(held), "op", exe, workdir, timeout, cancel)
        out.runtime_s += secs
        if plot is not None and not _accept(plot, need, (0.0, 0.0, 1), "op"):
            out.rests[t] = plot
    if stability and deck.active and not deck.scenario.assume_stable:
        _stability(deck, out, exe, workdir, min(timeout, KICK_TIMEOUT), cancel)
        out.unstable = next((w for _, w in [*out.found, *out.unsure]), "")
    return out


def _stability(deck: Deck, sim: Sim, exe, workdir, timeout, cancel) -> None:
    """Fills ``sim.found`` and ``sim.unsure``: why the state the result rests on is not known to be one the circuit stays in.

    An operating point can be an equilibrium the circuit never stays at (an amplifier with swapped inputs). A static or
    small-signal analysis computes it all the same, and so does a transient whose step is long compared with the time the
    circuit needs to leave it. So the circuit is restarted with its sources held, a second copy of it is kicked, and the two
    must stay together: at the operating point (op, ac); at five points of a sweep and at the source's own value (dc); at the
    start, at the end and at the times the requirements look at (tran). Dynamics that are not modelled cannot be seen."""
    a = deck.scenario.analysis
    run = _Kicker(deck, sim, exe, workdir, timeout, cancel)

    def check(*args, pos=None) -> bool:
        why = run.at(*args)
        if why:
            sim.found.append((pos, why))
        return not why

    if a.type in ("op", "ac"):
        check({}, {n: sim.op.data[f"v({n})"][0] for n in deck.circuit_nodes()}, "the operating point")
    elif a.type == "dc":
        src, s = deck.sources[a.p["source"]], sim.plot.scale
        unit = "V" if src.letter == "V" else "A"
        if check({}, {n: sim.op.data[f"v({n})"][0] for n in deck.circuit_nodes()}, f"the operating point at the source's own {src.value:g} {unit}"):
            for i in sorted({k * (len(s) - 1) // 4 for k in ((0, 2, 4) if deck.light else range(5))}):
                known = len(sim.unsure)
                ok = check({src.name: s[i]}, {n: sim.plot.data[f"v({n})"][i] for n in deck.circuit_nodes()}, f"the operating point at {s[i]:g} {unit}", pos=s[i])
                sim.unsure[known:] = [(s[i], why) for _, why in sim.unsure[known:]]
                if not ok or len(sim.unsure) > known:
                    break             # what the sweep is at from here on depends on this point
    else:
        t = sim.plot.scale
        for want in sorted({0.0, a.p["stop"], *(deck.times_light if deck.light else deck.times)}):
            i = _nearest(t, want)
            state = {n: sim.plot.data[f"v({n})"][i] for n in deck.circuit_nodes()}
            if not check(_held(deck, sim.plot, i), state, f"the state at {t[i]:.4g} s", t[i]):
                break


def _nearest(xs: list, x: float) -> int:
    return min(range(len(xs)), key=lambda k: abs(xs[k] - x))


def _held(deck: Deck, plot: Plot, i: int) -> dict:
    """element name -> value of every source at point ``i`` of a transient."""
    at = {n: plot.data[f"v({n})"][i] for n in deck.circuit_nodes()}
    out = {e.name: at.get(e.nodes[0], 0.0) - at.get(e.nodes[1], 0.0) for e in deck.elements if e.letter == "V"}
    out.update({deck.sources[s.name].name: s.at(plot.scale[i]) for s in deck.scenario.sources if s.kind == "I"})
    return out


class _Kicker:
    def __init__(self, deck, sim, exe, workdir, timeout, cancel):
        self.deck, self.sim, self.exe, self.workdir, self.timeout, self.cancel = deck, sim, exe, workdir, timeout, cancel
        self.key = deck.nominal_key()
        self.seen: list = []          # (sources, node voltages) that were found stable

    def _run(self, text, span):
        for i, settings in enumerate(KICK):
            plot, status, msg, secs = run_text(text.replace(f".options {KICK[0]}", f".options {settings}"), "tran", self.exe, self.workdir,
                                               min(KICK_PATIENCE, self.timeout) if i == 0 else self.timeout, self.cancel)
            self.sim.runtime_s += secs
            # the backward differences of 'gear' are damped, which would hide a resonance
            if status not in (Status.FAILED, Status.TIMEOUT) or (self.deck.resonant and settings == KICK[1]):
                break
        if status is Status.COMPLETED:
            msg = self._wrong(plot, span)
        return plot, msg

    def _batch(self, jobs, held, state):
        """(index, (Plot or None, message)) of each span in turn. All in one process where that ends cleanly; otherwise, and for
        resonant circuits (whose growth would make the longer spans expensive), one by one, so that the first answer ends it."""
        got = [] if self.deck.resonant or len(jobs) < 2 else \
            run_batch(self.deck.kick_batch(jobs, held, state), len(jobs), self.exe, self.workdir, min(KICK_PATIENCE, self.timeout), self.cancel, self.sim)
        for j, (k, gain) in enumerate(jobs):
            span, step = self.deck.kick_grid()[k]
            plot = got[j] if got else None
            if plot is None or self._wrong(plot, span):
                yield k, self._run(self.deck.kick_text(span, step, held, state, gain), span)
            else:
                yield k, (plot, "")

    def _wrong(self, plot, span) -> str:
        first = plot.scale[0] if 0 <= plot.scale[0] <= span / 1000 else 0.0        # a restart (uic) saves nothing at time 0
        return _accept(plot, [f"v({k}{n})" for n in self.deck.circuit_nodes() for k in ("", "k")], (first, span, None), "tran")

    def at(self, held: dict, want: dict, what: str, time: float | None = None) -> str:
        """``want``: the node voltages of the result at that point. ``time``: the point of a transient it is taken from."""
        # a kick that moves the circuit by less than 0.1 mV would look the same where nothing had happened
        for h, w in self.seen:
            if all(abs(h.get(k, 0.0) - v) <= (SAME if k[0] == "v" else SAME * 1e-5) for k, v in held.items()) and all(abs(w[n] - v) <= SAME for n, v in want.items()):
                return ""
        choice = self.deck.kick_choice()
        short = [k for k in choice if k <= KICK_SAME]
        start = None
        # a sample: the spans and kicks that the full check of the same circuit, at the same point, found to tell something
        point = (what, time is None)
        known = _TOLD.get((self.key, point)) if self.deck.light and self.deck.varied and self.key and not self.deck.resonant else None
        if known:
            runs = dict(self._batch([(k, dict(g)) for k, g in known], held, None))
            if all(p is not None and not m for p, m in runs.values()) and all(abs(runs[known[0][0]][0].data[f"v({n})"][0] - v) <= _slack(v) for n, v in want.items()):
                look = _Look(self, what, held, None, time)
                return next((w for w in (look.add(k, g, runs[k], True) for k, g in known) if w), "") or look.end()
        runs = self._batch([(k, None) for k in short], held, start)
        first = next(runs)
        plot, msg = first[1]
        fresh = plot
        if msg or plot is None:
            return self.unsure(what, msg, time)
        off = next((n for n, v in want.items() if abs(plot.data[f"v({n})"][0] - v) > _slack(v)), None)
        if off is not None and time is None:
            return self.unsure(what, f"it is not the only one: {self.deck.labels.get(off, off)} is at {want[off]:.4g} V in the result and at "
                               f"{plot.data[f'v({off})'][0]:.4g} V when the same circuit is solved again", time)
        if off is not None:           # still moving, or another state than a fresh start would reach: continue from there
            start, why = self._state(time, want)
            if why:
                return self._at_rest_instead(held, plot, want, what, why, time)
            # what grows so slowly that it does nothing within the transient does not matter to a point of it
            choice = [k for k in choice if k <= short[-1] or self.deck.kick_grid()[k][0] <= 10 * self.deck.scenario.analysis.p["stop"]]
            runs = self._batch([(k, None) for k in short], held, start)
            first = next(runs)
        gains, told = {}, {}
        look = _Look(self, what, held, start, time)
        for k, run in itertools.chain([first], runs):
            why = look.add(k, None, run)
            if why:
                return why
            gains[k], told[k] = (_gains(self.deck, run[0]), _told(self.deck, run[0])) if run[0] is not None and not run[1] else ({}, False)
        rest = [(k, gains.get(k, gains[short[-1]])) for k in choice if k > short[-1] or gains[k]]
        gain_of = dict(rest)
        for k, run in self._batch(rest, held, start):
            why = look.add(k, gain_of[k], run, True)
            if why:
                return why
            told[k] = run[0] is not None and not run[1] and _told(self.deck, run[0])
        for k in [k for k in self.deck.kick_choice() if start is not None and k > choice[-1]]:
            if look.gone or not (look.grew or look.large):
                break                 # otherwise: does it come back later?
            g = gains.get(k, gains[short[-1]])
            why = look.add(k, g, self._run(self.deck.kick_text(*self.deck.kick_grid()[k], held, start, g), self.deck.kick_grid()[k][0]), True)
        if look.settle() and start is not None:
            return self._at_rest_instead(held, fresh, want, what, look.lost, time)
        why = look.end()
        if why:
            return why
        if not self.deck.varied and not self.deck.light and start is None and self.key and not look.lost:
            _remember((self.key, point), told, {k: gains.get(k, gains[short[-1]]) for k in choice})
        self.seen.append((held, want))
        return ""

    def _at_rest_instead(self, held, plot, want, what, why, time) -> str:
        """A state of a transient that the circuit cannot be restarted from. If it is on the move it is no equilibrium that the
        numerical solution sits on, and the point it would come to rest at stands for it."""
        t, i = self.sim.plot.scale, _nearest(self.sim.plot.scale, time)
        near = range(max(0, i - 3), min(len(t), i + 4))
        moves = any(abs(self.sim.plot.data[f"v({n})"][j] - v) > _slack(v) for n, v in want.items() for j in near)
        if not moves:
            return self.unsure(what, why, time)
        before = len(self.sim.unsure)
        bad = self.at(held, {n: plot.data[f"v({n})"][0] for n in self.deck.circuit_nodes()}, f"the operating point with the sources as they are at {time:.4g} s")
        if not bad and len(self.sim.unsure) == before:
            self.sim.notes.append(f"the stability of {what} could not be established ({why[:100]}); that of the point where it would come to rest was")
        return bad

    def unsure(self, what: str, why: str, time) -> str:
        self.sim.unsure.append((time, _unknown(what, why)))
        return ""

    def _state(self, time, want) -> tuple:
        if self.deck.inner_inductors:
            return None, "the circuit cannot be restarted there, because a model contains an inductor"
        plot, _, msg, secs = run_text(self.deck.render(until=time), "tran", self.exe, self.workdir, self.timeout, self.cancel)
        self.sim.runtime_s += secs
        if msg or plot is None:
            return None, msg
        i = 0 if time == 0 else len(plot.scale) - 1 if abs(plot.scale[-1] - time) <= 1e-6 * time else \
            min(range(len(plot.scale)), key=lambda k: abs(plot.scale[k] - time))
        out = {k: v[i] for k, v in plot.data.items()}
        for e in self.deck.elements:
            if e.letter == "L":
                out[e.name] = out.get(f"i({e.name})", 0.0)
        if any(f"v({n})" not in out for n in want):
            return None, "a node is missing from the state"
        return out, ""


def _gains(deck: Deck, plot: Plot) -> dict:
    """node -> factor that brings its response to the kick to about 0.1 mV: the same charge is a millivolt on a picofarad and
    nothing on a microfarad. Nodes a source holds stay as they are."""
    out = {}
    for n in deck.circuit_nodes():
        d = max(map(abs, map(operator.sub, plot.data[f"v({n})"], plot.data[f"v(k{n})"])))
        if 1e-13 < d < 1e-6:
            out[n] = min(KICKED / d, 1e8)
    return out


def _crossings(a, b) -> int:
    d = [x - y for x, y in zip(a, b)]
    return sum((p > 0) != (q > 0) for p, q in zip(d, d[1:]) if max(abs(p), abs(q)) > 1e-10)


def _unknown(what: str, why: str) -> str:
    return f"the stability of {what} could not be established ({why}); 'stability: assumed' in the scenario skips the check"


def _slack(v: float) -> float:
    return 1e-3 + 1e-3 * abs(v)


_TOLD: dict = {}          # (circuit, point) -> ((span index, gains), ...)


def _told(deck: Deck, plot: Plot) -> bool:
    """Whether a span shows the circuit responding: its effect neither gone by the last half nor unchanged since the kick."""
    t = plot.scale
    i, j = next((k for k, x in enumerate(t) if x >= 0.1 * t[-1]), 0), next((k for k, x in enumerate(t) if x >= 0.5 * t[-1]), 0)
    for n in deck.circuit_nodes():
        d = list(map(operator.sub, plot.data[f"v(k{n})"], plot.data[f"v({n})"]))
        peak, late = max(max(d), -min(d)), max(max(d[j:]), -min(d[j:]))
        if peak > 1e-12 and late > 1e-3 * peak and max(d[i:]) - min(d[i:]) > 1e-2 * peak:
            return True
    return False


def _remember(key, told: dict, gains: dict) -> None:
    """The spans that told something and one on either side of them."""
    use = [k for k in sorted(told) if any(told.get(x) for x in (k - 1, k, k + 1))] or sorted(told)[::3]
    if len(_TOLD) > 2000:
        _TOLD.clear()
    _TOLD[key] = tuple((k, tuple(sorted(gains[k].items()))) for k in use)


class _Look:
    """Evidence from the kicked runs of one state, span by span. An amplifier makes a kick larger without being unstable, so a large
    effect alone says nothing. Not stable is a state that a kick, however small, leaves for good; or one from which the effect
    of a kick grows with time, on one span and still on the next longer one."""

    def __init__(self, run: "_Kicker", what, held, start, time):
        self.run, self.deck, self.what, self.held, self.start, self.time = run, run.deck, what, held, start, time
        self.grew: dict = {}          # span index -> what grew there
        self.gone: dict = {}          # span index -> why its run is of no use
        self.large, self.last, self.lost = "", None, ""
        self.period = 0.0             # s: the shortest ringing a span has shown

    def add(self, k, gain, run, scaled=False) -> str:
        """Why the state is not stable ('' if this span shows nothing)."""
        plot, msg = run
        if plot is not None and not msg:
            ring = _ringing(self.deck, plot, self.deck.kick_grid()[k][0])[0]
            self.period = min(self.period, ring) if self.period and ring else self.period or ring
        state, text = ("lost", msg) if msg or plot is None else self._see(k, gain, plot, scaled)
        if self.start is not None and state in ("left", "grows"):
            self.grew[k] = text       # the kick can shift the moment at which a moving circuit switches; does it stay away on a longer span?
            return ""
        longer = [w for j, w in self.grew.items() if j < k]
        if state == "left" or (self.start is None and longer and state in ("grows", "lost")):
            return self._says(longer[0] if longer else text)
        if state == "grows":
            self.grew[k] = text
        elif state == "lost":
            self.gone[k] = f"{text}, over {self.deck.kick_grid()[k][0]:g} s"
        elif (state == "" or _back(self.deck, plot)) and (self.grew or self.large) and self.period and \
                self.deck.kick_grid()[k][1] > self.period / 6:
            # a step too long for a ringing a shorter span showed damps it numerically: it cannot tell that the ringing is gone
            self.gone[k] = f"its step cannot resolve the ringing of period {self.period:.3g} s that a shorter span showed, over {self.deck.kick_grid()[k][0]:g} s"
        elif state == "" or _back(self.deck, plot):
            self.grew = {j: w for j, w in self.grew.items() if j >= k}
            self.large = ""
            # what grows on a span would have grown out of bounds on one ten times as long
            self.gone = {j: w for j, w in self.gone.items() if not k - 2 <= j < k}
        if state == "large" and not _back(self.deck, plot):
            self.large = text
        if plot is not None and not msg:
            self.last = plot
        return ""

    def end(self) -> str:
        self.settle()
        if self.grew and not (self.start is not None and self.lost):
            return self._says(next(iter(self.grew.values())))
        if not self.lost and self.large:
            self.lost = f"{self.large}, and has not returned within {self.last.scale[-1]:g} s"
        return self.run.unsure(self.what, self.lost, self.time) if self.lost else ""

    def settle(self) -> str:
        self.lost = next(iter(self.gone.values()), "")
        return self.lost

    def _says(self, why) -> str:
        return f"{self.what} is not stable: {why} (positive feedback, or an oscillating loop)"

    def _see(self, k, gain, plot, scaled) -> tuple:
        span, step = self.deck.kick_grid()[k]
        rest = self.start is None
        state, text = _leaves(self.deck, plot, span, rest, scaled)
        if state == "rings":          # a circuit that is still moving can ring for a while, for example when a diode stops to conduct
            return ("", "") if _back(self.deck, plot) else self._confirm(k, gain, plot, text)
        if state not in ("away", "grows"):
            return state, text
        peak = most = _peaks(self.deck, plot)
        for less in (0.1, 0.01, 0.001):       # is it the kick that is amplified, or does the circuit leave whatever the kick?
            g = {n: less * (gain or {}).get(n, 1.0) for n in self.deck.circuit_nodes()}
            plot, msg = self.run._run(self.deck.kick_text(span, step, self.held, self.start, g), span)
            if msg or plot is None:
                return "lost", msg
            now, small = _leaves(self.deck, plot, span, rest, True), _peaks(self.deck, plot)
            if now[0] in ("left", "lost"):
                return now
            if all(7 < peak[n] / max(small[n], 1e-300) < 14 for n in peak if peak[n] > 1e-3):
                return now if now[0] == "grows" else ("large", text)
            if now[0] == "":
                return "large", text
            peak = small
        if _back(self.deck, plot):
            return "large", text
        n = max(peak, key=peak.get)
        return ("left", text) if peak[n] > most[n] / 10 else ("large", text)

    def _confirm(self, k, gain, plot, text) -> tuple:
        """A ringing that grows on one span is a mode of the circuit if a kick ten times smaller gives a ringing about ten times smaller
        that grows as well, and if a run five times as long, at the same step, finds it larger still. The solver's own alternation
        does not scale with the kick, and a ringing that dies away later is no growth; a span ten times as long may not resolve the
        ringing at all, so it is not left to that one."""
        span, step = self.deck.kick_grid()[k]
        _, amp, _ = _ringing(self.deck, plot, span)
        if not amp:
            return "", ""
        small = {n: 0.1 * (gain or {}).get(n, 1.0) for n in self.deck.circuit_nodes()}
        other, msg = self.run._run(self.deck.kick_text(span, step, self.held, self.start, small), span)
        if msg or other is None:
            return "lost", msg or "the run with a smaller kick did not complete"
        _, amp2, growth2 = _ringing(self.deck, other, span)
        if not (0.03 < amp2 / amp < 0.3 and growth2 > 1.05):
            return "", ""
        longer, msg = self.run._run(self.deck.kick_text(5 * span, step, self.held, self.start, gain), 5 * span)
        if msg or longer is None:
            return "left", f"{text}, until the run breaks off"
        if not _back(self.deck, longer) and _ringing(self.deck, longer, 5 * span)[1] > 2 * amp:
            return "left", f"{text}, and keeps growing over {5 * span:g} s"
        return "", ""


def _ringing(deck: Deck, plot: Plot, span: float) -> tuple:
    """(period, largest difference over the last quarter, its growth from the third quarter) of the ringing of the kicked copy against
    the other, at the node where it is largest late in the run; zeros where nothing rings with at least 20 crossings resolved."""
    t = plot.scale
    half = next((i for i, x in enumerate(t) if x >= span * 0.5), len(t) - 1)
    q3 = next((i for i, x in enumerate(t) if x >= span * 0.75), len(t) - 1)
    best = (0.0, 0.0, 0.0)
    for n in deck.circuit_nodes():
        d = list(map(operator.sub, plot.data[f"v({n})"], plot.data[f"v(k{n})"]))
        crossed = _crossings(d[half:], [0.0] * (len(t) - half))
        if not 20 <= crossed <= (len(t) - half) / 3:
            continue
        third, last = max(map(abs, d[half:q3]), default=0.0), max(map(abs, d[q3:]), default=0.0)
        if last > best[1]:
            best = (2 * (t[-1] - t[half]) / crossed, last, last / max(third, 1e-300))
    return best


def _peaks(deck: Deck, plot: Plot) -> dict:
    return {n: max(map(abs, map(operator.sub, plot.data[f"v({n})"], plot.data[f"v(k{n})"]))) for n in deck.circuit_nodes()}


def _back(deck: Deck, plot: Plot) -> bool:
    """Whether the kicked circuit has returned to the other one by the end of the run."""
    t = plot.scale
    late = next((i for i, x in enumerate(t) if x >= 0.9 * t[-1]), 0)
    for n in deck.circuit_nodes():
        d = list(map(abs, map(operator.sub, plot.data[f"v({n})"], plot.data[f"v(k{n})"])))
        if max(d[late:]) > max(1e-5, 1e-2 * max(d)):
            return False
    return True


def _leaves(deck: Deck, plot: Plot, span: float, rest: bool, scaled: bool = False) -> tuple:
    """(state, text): how the kicked circuit departs from the other one; ('', '') if it does not. ``left``: for certain; ``away``: far, which may
    be amplification; ``grows``: its effect grows with time; ``rings``: a ringing grows, which the next longer span has to confirm. ``rest``:
    the run started at an operating point, so the circuit that was not kicked must not move either. ``scaled``: the kicks were enlarged
    node by node and can add up, so the response counts if it is larger late than soon after the kick, or larger than any of them could cause.

    Until the kick the two copies are the same circuit, so what they differ by there is what the solver leaves; a difference counts only
    far above it. A copy that was not kicked and moves only a little to a new point and stays there was started from a point the
    solver's operating point and its transient do not quite agree on: both copies move the same way. It has left its state if it moved
    far (a tenth of the circuit's largest voltage, and ten slacks), or if it is still moving away and the kicked copy departs from it
    as well, as it does, sooner, from an equilibrium that is not stable."""
    t = plot.scale
    quarter = [0] + [next((i for i, x in enumerate(t) if x >= span * q), len(t) - 1) for q in (0.5, 0.75)] + [len(t)]
    quarter += [next((i for i, x in enumerate(t) if x >= span * q), len(t) - 1) for q in (0.09, 0.15)]
    kick = next((i for i, x in enumerate(t) if x >= span / 50), 0)          # the pulses begin at span / 50
    grown = [0.0, 0.0]
    away, rings, chatter, drift = "", False, False, ""
    scale = max((abs(plot.data[f"v({n})"][0]) for n in deck.circuit_nodes()), default=0.0)
    for n in deck.circuit_nodes():
        a, b = plot.data[f"v({n})"], plot.data[f"v(k{n})"]
        d = list(map(abs, map(operator.sub, a, b)))
        floor = NOISE * max(d[:kick], default=0.0)
        third, last = max(d[quarter[1]:quarter[2]], default=0.0), max(d[quarter[2]:], default=0.0)
        late = max(third, last)
        name = deck.labels.get(n, n)
        if rest and d[0] > _slack(a[0]):
            return "left", f"two copies of the same circuit come to rest with {name} at {a[0]:.4g} V and at {b[0]:.4g} V"
        if late > max(_slack(a[0]), floor) and (not scaled or late > 2 * max(d[quarter[4]:quarter[5]], default=0.0) or late > 100 * KICKED):
            away = away or f"after a small kick {name} is {late:.3g} V away from {a[0]:.4g} V within {span:g} s"
        if rest:
            at = a[kick]
            moved = [max((abs(x - at) for x in a[i:j]), default=0.0) for i, j in ((quarter[1], quarter[2]), (quarter[2], len(t)))]
            wander = NOISE * max((abs(x - a[0]) for x in a[:kick + 1]), default=0.0)
            if max(moved) > max(_slack(a[0]), wander):
                if max(moved) > max(LARGE * _slack(a[0]), FAR * scale):
                    return "left", f"{name} leaves {a[0]:.4g} V by itself within {span:g} s"
                if moved[1] > 2 * moved[0]:
                    drift = drift or f"{name} leaves {a[0]:.4g} V by itself within {span:g} s"
        if third > floor or last > floor:
            grown = [max(grown[0], third), max(grown[1], last)]
        tail = list(map(operator.sub, a[quarter[1]:], b[quarter[1]:]))
        crossed = _crossings(tail, [0.0] * len(tail))
        # a ringing has to be resolved by the step, several points to a period; the solver's own alternation is not one
        rings = rings or (last > floor and 20 <= crossed <= (len(t) - quarter[1]) / 3)
        chatter = chatter or crossed >= 0.8 * (len(t) - quarter[1])
    # both copies drifting the same way is where the solver started them: an equilibrium that is left is left sooner by the copy that was kicked
    if drift and away:
        return "left", drift
    # a resonance with inductors can grow slowly; elsewhere the alternation of the trapezoidal rule would look the same
    ringing = rings and not chatter and (deck.inner_inductors or any(e.letter == "L" for e in deck.elements))
    if ringing and grown[1] > 1e-9 and grown[1] > 1.1 * grown[0] and grown[1] > 1e-3 * max(_peaks(deck, plot).values()):      # not what rounding leaves of one that has died away
        return "rings", f"the ringing after a small kick grows {grown[1] / max(grown[0], 1e-300):.3g} times over the last half of {span:g} s"
    if grown[1] > 1e-8 and grown[1] > 8 * grown[0]:
        return "grows", f"the effect of a small kick grows {grown[1] / max(grown[0], 1e-300):.3g} times over the last half of {span:g} s"
    return ("away", away) if away else ("", "")


def _max_step(deck: Deck, what: str) -> float:
    return deck.scenario.analysis.p["step"] / (2 if what == "fine" else 1)


def _echo_mismatch(deck: Deck, plot: Plot) -> str:
    for name, want in deck.echo_expected().items():
        got = plot.data[name][0]
        if abs(got - want) > 1e-9 * abs(want):
            ref = next(e.ref for e in deck.elements if name.startswith(f"@{e.name}["))
            return f"ngspice read {got!r} for {ref}, the deck says {want!r}"
    for name in deck.echo_positive():
        if not plot.data[name][0] > 0:
            return f"a computed value inside a model is {plot.data[name][0]!r} ({name})"
    return ""


_SELFTEST = "* circuitique\n.control\noptran 1 1 1 0 0 0\n.endc\n{}\n.save v(n1) v(n2)\n.op\n.end\n"


def selftest(exe: str, workdir: str, timeout: float = 20.0, cancel=None) -> tuple:
    """(Status, message): the program computes a known divider, and refuses an undefined operating point."""
    plot, status, msg, _ = run_text(_SELFTEST.format("v1 n1 0 DC 10.0\nr1 n1 n2 3000.0\nr2 n2 0 1000.0"), "op", exe, workdir, timeout, cancel)
    if plot is None:
        return status, f"self-test: {msg}"
    if _accept(plot, ("v(n1)", "v(n2)"), (0.0, 0.0, 1), "op") or abs(plot.data["v(n2)"][0] - 2.5) > 1e-6:
        return Status.FAILED, "self-test: a resistive divider was not computed correctly"
    plot, status, msg, _ = run_text(_SELFTEST.format("v1 n1 0 DC 10.0\nr1 n1 0 1000.0\nc1 n1 n2 1e-06\nc2 n2 0 1e-06"), "op", exe, workdir, timeout, cancel)
    if status is Status.CANCELLED or status is Status.TIMEOUT:
        return status, f"self-test: {msg}"
    if plot is not None:
        return Status.UNSUPPORTED, "self-test: this ngspice reports a value for a node that has none, so its results cannot be trusted"
    return Status.COMPLETED, ""
