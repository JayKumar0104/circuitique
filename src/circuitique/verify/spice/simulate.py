"""Guarded ngspice runs. ngspice is an external program, always a separate process in its own scratch directory.

Exit code 0 means nothing: ngspice exits with 0 for aborted work, dropped elements and undefined operating points. A run
counts only if every rule of ``_accept`` holds, and then only together with an echo run (element values read back) and a
second, finer run (numerical accuracy).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import functools
import hashlib
import os
import re
import tempfile

from ..engines.base import find_executable, run_process
from ..model import Status
from .deck import KICKS, Deck
from .rawfile import Plot, RawError, read_raw

ENV_VAR = "CIRCUITIQUE_NGSPICE"
LOCATIONS = ("/opt/homebrew/bin/ngspice", "/usr/local/bin/ngspice", "/usr/bin/ngspice", r"C:\Program Files\Spice64\bin\ngspice_con.exe",
             r"C:\Spice64\bin\ngspice_con.exe")
QUALIFIED = "47"
KICK_TIMEOUT = 10.0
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
    unstable: str = ""                # why the operating point is not known to be stable ('' if it is)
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


def run_text(text: str, kind: str, exe: str, workdir: str, timeout: float, cancel=None) -> tuple:
    """(Plot or None, Status, message, seconds) of one deck. Only the process and file level rules; see ``_accept``."""
    with tempfile.TemporaryDirectory(prefix="spice-", dir=workdir or None) as d:
        with open(os.path.join(d, "deck.cir"), "w", encoding="ascii", newline="\n") as fh:
            fh.write(text)
        # an empty start-up file of our own: the installed one, or one named by SPICE_SCRIPTS, can run commands
        open(os.path.join(d, "spinit"), "w").close()
        # -n: without it a .spiceinit in the working or home directory is executed
        p = run_process([exe, "-n", "-b", "-r", "out.raw", "deck.cir"], cwd=d, timeout=timeout, cancel=cancel,
                        env={"LC_ALL": "C", "LANG": "C", "SPICE_ASCIIRAWFILE": "0", "HOME": d, "SPICE_SCRIPTS": d, "SPICE_LIB_DIR": d, "NGSPICE_INPUT_DIR": d})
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
    for what, text, k, sweep in jobs:
        plot, status, msg, secs = run_text(text, k, exe, workdir, timeout, cancel)
        out.runtime_s += secs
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
    if stability and kind != "tran" and deck.active and not deck.scenario.assume_stable:
        out.unstable = _stability(deck, out, exe, workdir, min(timeout, KICK_TIMEOUT), cancel)
    return out


def _stability(deck: Deck, sim: Sim, exe, workdir, timeout, cancel) -> str:
    """An operating point can be an equilibrium the circuit never stays at (an amplifier with swapped inputs). A static or
    small-signal analysis computes it all the same, so every node is kicked and must come back."""
    for stop, step in KICKS:
        plot, status, msg, secs = run_text(deck.render(kick=(stop, step)), "tran", exe, workdir, timeout, cancel)
        sim.runtime_s += secs
        if status is Status.COMPLETED:
            msg = _accept(plot, [v.lower() for v in deck.saved()], (0.0, stop, None), "tran")
        if msg or plot is None:
            return f"the stability of the operating point could not be checked ({msg}); 'stability: assumed' in the scenario skips the check"
        for n in deck.circuit_nodes():
            v = plot.data[f"v({n})"]
            if abs(v[-1] - v[0]) > 1e-3 + 1e-3 * abs(v[0]):
                return (f"the operating point is not stable: after a 1 nA, 1 us kick {deck.labels.get(n, n)} moves from {v[0]:.4g} V to {v[-1]:.4g} V "
                        f"within {stop:g} s (positive feedback, or an oscillating loop)")
    return ""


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
