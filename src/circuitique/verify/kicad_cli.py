"""Thin wrapper around ``kicad-cli`` (external, GPL, always a separate process).

Every command works on a scratch COPY of the design: kicad-cli writes files beside its input and the originals must not
change. A command succeeds only if the process exited 0 AND the output file it was asked for exists and is not empty.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
import shutil
import tempfile

from .engines.base import Proc, find_executable, run_process
from ..model import LoadError
from .model import Status
from .project import local_libraries, sheet_tree

ENV_VAR = "CIRCUITIQUE_KICAD_CLI"
LOCATIONS = ("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli", "/usr/bin/kicad-cli",
             r"C:\Program Files\KiCad\10.0\bin\kicad-cli.exe", r"C:\Program Files\KiCad\9.0\bin\kicad-cli.exe")
# files beside a schematic / board that change what kicad-cli reads
_COMPANIONS = (".kicad_sch", ".kicad_pro", ".kicad_dru", ".kicad_wks", ".kicad_sym", ".kicad_pcb")
_TABLES = ("sym-lib-table", "fp-lib-table", "design-block-lib-table")
BOM_FIELDS = "Reference,Value,Footprint,${QUANTITY},${DNP},MPN,Manufacturer,Tolerance,Voltage"
BOM_LABELS = "Reference,Value,Footprint,Quantity,DNP,MPN,Manufacturer,Tolerance,Voltage"


class StageError(LoadError):
    """The design cannot be copied completely, so KiCad would not read what the user has."""


@dataclass
class Output:
    """Result of one command. ``path`` is the produced file or directory, only when ``status`` is COMPLETED."""

    status: Status
    path: str | None = None
    message: str = ""
    runtime_s: float = 0.0
    data: object = None     # parsed JSON for erc / drc


_versions: dict = {}


def find() -> str | None:
    return find_executable("kicad-cli", ENV_VAR, LOCATIONS)


def user_table(v: str, name: str) -> str | None:
    """The user's global library table of this KiCad series, which KiCad itself would read. Only ever read here."""
    series = ".".join(v.split(".")[:2])
    home = os.path.expanduser("~")
    given = os.environ.get("KICAD_CONFIG_HOME")
    bases = [given] if given else [os.path.join(home, "Library", "Preferences", "kicad"), os.path.join(os.environ.get("APPDATA") or home, "kicad"),
                                   os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "kicad")]
    return next((p for p in (os.path.join(b, series, name) for b in bases) if os.path.isfile(p)), None)


def version(exe: str) -> str | None:
    """Version reported by the program, or None. Cached per executable and modification time."""
    try:
        key = (exe, os.stat(exe).st_mtime_ns)
    except OSError:
        return None
    if key not in _versions:
        with tempfile.TemporaryDirectory(prefix="circuitique-kicad-") as cfg:      # it writes a configuration even for this
            p = run_process([exe, "version"], timeout=30, env={"KICAD_CONFIG_HOME": cfg})
        m = re.search(rb"\d+\.\d+\.\d+\S*", p.out) if p.status is Status.COMPLETED and p.code == 0 else None
        if m is None:
            return None
        _versions[key] = m.group(0).decode("ascii", "replace")
    return _versions[key]


class KicadCli:
    """Commands on copies inside ``workdir``. One instance may be used for many designs, from one thread."""

    def __init__(self, workdir: str, *, exe: str | None = None, timeout: float = 120.0, cancel=None):
        self.exe = exe or find()
        self.workdir, self.timeout, self.cancel = workdir, timeout, cancel
        self._config = os.path.join(workdir, "kicad-config")
        os.makedirs(self._config, exist_ok=True)
        self.last_output = ""
        self.tables = False      # KiCad's stock library tables were found
        self._install_tables()

    def _install_tables(self) -> None:
        """Give the private configuration KiCad's stock library tables; without them ERC and DRC report every symbol and
        footprint as coming from an unknown library."""
        v = version(self.exe) if self.exe else None
        if v is None:
            return
        d = os.path.join(self._config, ".".join(v.split(".")[:2]))
        os.makedirs(d, exist_ok=True)
        for t in ("sym-lib-table", "fp-lib-table"):
            src = user_table(v, t)
            if src:
                shutil.copyfile(src, os.path.join(d, t))
        # beside this program; a wrapper script may live elsewhere, so the standard installations are tried after it
        bases = [os.path.dirname(os.path.dirname(os.path.realpath(x))) for x in (self.exe, *LOCATIONS)]
        for base in bases:
            if all(os.path.exists(os.path.join(d, t)) for t in ("sym-lib-table", "fp-lib-table")):
                break
            self._copy_tables(base, d)
        self.tables = all(os.path.exists(os.path.join(d, t)) for t in ("sym-lib-table", "fp-lib-table"))

    def _copy_tables(self, base: str, d: str) -> None:
        for rel in ("SharedSupport/template", "share/kicad/template"):
            for t in ("sym-lib-table", "fp-lib-table"):
                src = os.path.join(base, rel, t)
                if os.path.isfile(src) and not os.path.exists(os.path.join(d, t)):
                    shutil.copyfile(src, os.path.join(d, t))

    def _stage(self, *paths: str) -> list:
        """Copy the given files, the complete sheet tree and everything beside them that KiCad reads into one fresh
        directory with the same relative layout; returns the new paths. Symbolic links are followed, so the copy holds
        the content. A sheet that is missing from the copy is an error here, because KiCad would treat it as empty."""
        files: list = []
        for p in paths:
            files.append(os.path.abspath(p))
            if p.endswith(".kicad_sch"):
                sheets, missing = sheet_tree(p)
                if missing:
                    raise StageError(f"sub-sheet file(s) missing, which KiCad would treat as empty: {', '.join(missing[:5])}")
                files += [os.path.abspath(x) for x in sheets]
        libraries: list = []
        for src_dir in sorted({os.path.dirname(os.path.abspath(p)) for p in paths}):
            for f in sorted(os.listdir(src_dir)):
                if (f.endswith(_COMPANIONS) or f in _TABLES) and os.path.isfile(os.path.join(src_dir, f)):
                    files.append(os.path.join(src_dir, f))
            libraries += local_libraries(src_dir)
        files = [f for f in files if f not in libraries]
        libraries = sorted(set(libraries))
        files = list(dict.fromkeys(files))
        root = os.path.commonpath([os.path.dirname(f) for f in [*files, *libraries]])
        if any(os.path.relpath(f, root).startswith("..") for f in files):
            raise StageError("the design files have no common directory")
        d = tempfile.mkdtemp(prefix="kicad-", dir=self.workdir)
        for f in files:
            dst = os.path.join(d, os.path.relpath(f, root))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(f, dst)
        for f in libraries:      # only read by kicad-cli, and possibly large: linked where the system allows it
            dst = os.path.join(d, os.path.relpath(f, root))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.symlink(os.path.realpath(f), dst, target_is_directory=os.path.isdir(f))
            except OSError:
                (shutil.copytree if os.path.isdir(f) else shutil.copyfile)(f, dst)
        out = [os.path.join(d, os.path.relpath(os.path.abspath(p), root)) for p in paths]
        for p in out:
            if p.endswith(".kicad_sch") and sheet_tree(p)[1]:
                raise StageError("a sub-sheet is not part of the copy KiCad would read")
        return out

    def stage(self, *paths: str) -> list:
        """As used by the commands; public for a caller that changes the copy before running them."""
        return self._stage(*paths)

    def _run(self, args, want: str, *, is_dir=False, ok_codes=(0,)) -> Output:
        if not self.exe:
            return Output(Status.UNAVAILABLE, message=f"kicad-cli was not found (on PATH, or named by {ENV_VAR})")
        p: Proc = run_process([self.exe, *args], timeout=self.timeout, cancel=self.cancel,
                              env={"KICAD_CONFIG_HOME": self._config, "LC_ALL": "C", "LANG": "C"})
        said = (p.out + b"\n" + p.err).decode("utf-8", "replace").replace(self.workdir, "")
        self.last_output = said
        tail = " ".join(ln.strip() for ln in said.splitlines() if ln.strip() and "ontconfig" not in ln)[-300:]
        if p.status is not Status.COMPLETED:
            return Output(p.status, message=p.message, runtime_s=p.runtime_s)
        if p.code not in ok_codes:
            return Output(Status.FAILED, message=f"kicad-cli exited with {p.code}: {tail}", runtime_s=p.runtime_s)
        produced = (os.path.isdir(want) and bool(os.listdir(want))) if is_dir else (os.path.isfile(want) and os.path.getsize(want) > 0)
        if not produced:
            return Output(Status.MALFORMED, message=f"kicad-cli exited with 0 but wrote no output: {tail}", runtime_s=p.runtime_s)
        return Output(Status.COMPLETED, want, tail, p.runtime_s)

    def _report(self, args, want: str, keys) -> Output:
        o = self._run(args, want)
        if o.status is not Status.COMPLETED:
            return o
        try:
            with open(want, encoding="utf-8") as fh:
                o.data = json.load(fh)
        except (OSError, ValueError) as e:
            return Output(Status.MALFORMED, message=f"unreadable report: {e}", runtime_s=o.runtime_s)
        if not isinstance(o.data, dict) or any(not isinstance(o.data.get(k), list) for k in keys):
            return Output(Status.MALFORMED, message=f"report lacks the lists {', '.join(keys)}", runtime_s=o.runtime_s)
        return o

    def _out(self, staged: str, name: str) -> str:
        d = os.path.join(os.path.dirname(staged), "circuitique-out")
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, name)

    # ---- checks (JSON)

    def erc(self, schematic: str) -> Output:
        s, = self._stage(schematic)
        want = self._out(s, "erc.json")
        return self._report(["sch", "erc", "--format", "json", "--units", "mm", "--severity-all", "-o", want, s], want, ("sheets",))

    def drc(self, board: str, schematic: str | None = None, *, refill: bool = False, extra_rules: str = "") -> Output:
        """DRC with every severity. With a schematic, schematic parity is included. ``extra_rules`` are appended to the copy
        of the custom rule file."""
        staged = self._stage(board, *([schematic] if schematic else []))
        if extra_rules:
            with open(os.path.splitext(staged[0])[0] + ".kicad_dru", "a", encoding="utf-8") as fh:
                fh.write(extra_rules)
        if schematic:
            # parity reads the schematic named like the board; any other name is silently "no parity problems"
            twin = os.path.splitext(staged[0])[0] + ".kicad_sch"
            if staged[1] != twin:
                shutil.copyfile(staged[1], twin)
        want = self._out(staged[0], "drc.json")
        args = ["pcb", "drc", "--format", "json", "--units", "mm", "--severity-all", "--all-track-errors", "-o", want]
        if schematic:
            args.append("--schematic-parity")
        if refill:
            args.append("--refill-zones")
        o = self._report([*args, staged[0]], want, ("violations", "unconnected_items", *(("schematic_parity",) if schematic else ())))
        if o.status is Status.COMPLETED and schematic and "Failed to fetch schematic netlist" in self.last_output:
            return Output(Status.FAILED, message="DRC ran, but the schematic parity test did not", runtime_s=o.runtime_s)
        return o

    # ---- exports

    def netlist(self, schematic: str, fmt: str = "kicadsexpr") -> Output:
        s, = self._stage(schematic)
        want = self._out(s, "netlist.out")
        return self._run(["sch", "export", "netlist", "--format", fmt, "-o", want, s], want)

    def bom(self, schematic: str, fields: str = BOM_FIELDS, labels: str = BOM_LABELS, group_by: str = "Value,Footprint,${DNP},MPN",
            extra=()) -> Output:
        s, = self._stage(schematic)
        want = self._out(s, "bom.csv")
        return self._run(["sch", "export", "bom", "--fields", fields, "--labels", labels, "--group-by", group_by, *extra,
                          "--ref-range-delimiter", "", "-o", want, s], want)

    def positions(self, board: str, extra=()) -> Output:
        b, = self._stage(board)
        want = self._out(b, "pos.csv")
        return self._run(["pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both", *extra, "-o", want, b], want)

    def gerbers(self, board: str, extra=()) -> Output:
        b, = self._stage(board)
        want = self._out(b, "gerbers")
        os.makedirs(want, exist_ok=True)
        return self._run(["pcb", "export", "gerbers", *extra, "-o", want + os.sep, b], want, is_dir=True)

    def drill(self, board: str, extra=("--excellon-separate-th",)) -> Output:
        b, = self._stage(board)
        want = self._out(b, "drill")
        os.makedirs(want, exist_ok=True)
        return self._run(["pcb", "export", "drill", "--format", "excellon", "--excellon-units", "mm", *extra, "-o", want + os.sep, b],
                         want, is_dir=True)

    def ipc356(self, board: str) -> Output:
        b, = self._stage(board)
        want = self._out(b, "board.ipc")
        return self._run(["pcb", "export", "ipcd356", "-o", want, b], want)
