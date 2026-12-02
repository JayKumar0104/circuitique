"""Deterministic artifact-level mutations of a whole project, each with a witness that does not use the judged engines.

A mutation edits a COPY of the project directory. Its ``witness`` then establishes, from KiCad's own XML netlist / IPC-D-356
/ position exports, from the raw text, or with the csv module, that exactly the claimed change happened:

- ``valid``        the claimed change and nothing else is there;
- ``equivalent``   the edit had no observable effect (not counted);
- ``invalid``      something other than the claim happened, or the edited file cannot be loaded (not counted);
- ``unavailable``  the tool or the recipe needed to make or witness the mutant is missing (not counted, always reported).

Categories: ``design`` (the defect is in every artifact: everything derived is exported again), ``inconsistency`` (one
artifact disagrees with the others), ``infrastructure`` (the verification itself is damaged), ``control_clean`` and
``control_equivalent`` (nothing that matters changed; a check that fails on one raises a false alarm).

A change of connectivity or of a footprint cannot be carried into copper without laying the board out again. Where the nets
concerned have copper (and for every footprint change), a design mutant leaves the board and everything made from it out
(``Copy.left_out``): requirements that read those files are not evaluated and neither credited nor charged. The realistic
mistake of updating the pads and leaving the copper is a mutant of its own, an inconsistency (``copper_not_updated``).
"""
from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
from typing import Callable
import xml.etree.ElementTree as ET

from ..model import LoadError, read_input
from ..mutate import Rng
from ..values import DEC_CTX, format_quantity, normalise_quantity
from . import kicad_cli
from .evidence import snapshot
from .model import Status
from .project import DIR_ROLES, Project, hash_path, load_project, load_yaml, sheet_files
from .selection import ARTIFACTS, CONFIRMED, Condition, holds
from .sexp_edit import Atom, Doc, Node, like, number, numbers, parse_spans, prop, quote, set_at

CATEGORIES = ("design", "inconsistency", "infrastructure", "control_clean", "control_equivalent")
# layout: whether the copper (tracks, vias, zones) goes where the pads' nets say
ASPECTS = ("value", "connectivity", "footprint", "population", "position", "orientation", "geometry", "rating", "files",
           "freshness", "layout", "intent", "evidence")
SCHEMATIC_DERIVED = ("netlist", "bom")
BOARD_DERIVED = ("placement", "kicad_pos", "gerbers", "drill", "ipc356")
BOARD_ROLES = ("board", *BOARD_DERIVED)     # what is left out where the board would have to be laid out again
LAYOUT_AGAIN = "the board would have to be laid out again"
DERIVED = ("netlist", "bom", "placement", "kicad_pos", "gerbers", "drill", "ipc356")   # roles made from the schematic or the board
MAX_FILES, MAX_BYTES = 5000, 200 * 1024 * 1024
VOLTAGE_FIELDS = ("Voltage", "Voltage Rating", "Rated Voltage", "V_Rated")


class Unavailable(Exception):
    """A tool or an export recipe needed for this mutant is missing."""


class Invalid(Exception):
    """The mutant could not be made as claimed."""


class Interrupted(Exception):
    """A tool ran out of time or was cancelled: says nothing about the mutant, so it is an error and is tried again."""


@dataclass
class Witness:
    state: str          # valid | equivalent | invalid | unavailable
    reason: str = ""


@dataclass
class Mutation:
    id: str
    operator: str
    category: str
    defect_class: str
    description: str
    aspects: tuple
    edit: Callable = field(repr=False, default=None)      # edit(copy) -> None
    check: Callable = field(repr=False, default=None)     # check(copy) -> Witness, independent of the judged engines
    parts: tuple = ()                                     # references whose facts change
    where: str = "design"                                 # design, or the one artifact that is wrong
    notes: tuple = ()
    env: Callable | None = field(repr=False, default=None)     # env(directory, owned directory) -> {variable: value}
    tool: str | None = None                                    # the external tool that is substituted
    requirement: str | None = None                             # requirement an infrastructure mutation weakens
    based_on: "Mutation | None" = field(repr=False, default=None)
    status_only: bool = False                                  # judged with the status command, engines are not run
    current: bool = False      # everything derived is exported again: a stale file would be our mistake, not a detection
    # what it changes as far as the unmutated files tell, for selecting it: parts, pins (REF.PIN), nets, board pads (REF.PAD)
    subjects: dict = field(default_factory=dict)
    scenario: str | None = None                                # scenario an intent mutation changes
    selected: tuple | None = field(repr=False, default=None)   # in a targeted campaign: the clauses of the selection it meets

    def apply(self, copy: "Copy") -> list:
        """Edit the copy; returns the roles whose files changed."""
        if self.edit is not None:
            self.edit(copy)
        return copy.changed_roles()

    def witness(self, copy: "Copy") -> Witness:
        try:
            return self.check(copy)
        except Unavailable as e:
            return Witness("unavailable", str(e))
        except (Invalid, LoadError, ValueError, OSError, ET.ParseError) as e:
            return Witness("invalid", str(e)[:300])

    def info(self) -> dict:
        return {"id": self.id, "operator": self.operator, "category": self.category, "defect_class": self.defect_class,
                "description": self.description, "aspects": list(self.aspects), "parts": list(self.parts), "where": self.where,
                "notes": list(self.notes), "tool": self.tool, "requirement": self.requirement, "current": self.current,
                "based_on": self.based_on.id if self.based_on else None}


# ---- independent readings of the artifacts (never the parsers the judged engines use)

@dataclass
class Facts:
    """Schematic facts from KiCad's XML netlist export, read with the standard XML parser."""

    parts: dict      # ref -> {name: text}
    nets: dict       # raw net name -> frozenset of (ref, pin)

    def pin_net(self) -> dict:
        return {p: n for n, pins in self.nets.items() for p in pins}

    def groups(self) -> dict:
        return {p: pins for pins in self.nets.values() for p in pins}


_SHEET = ("Sheetname", "Sheetfile")      # facts of the sheet; without a project file KiCad writes the path of the copy here


def facts_from_xml(data: bytes) -> Facts:
    root = ET.fromstring(data)
    parts: dict = {}
    for c in root.findall("./components/comp"):
        d = {"value": c.findtext("value") or "", "footprint": c.findtext("footprint") or ""}
        for f in c.findall("./fields/field"):
            if f.get("name") != "Footprint":     # the same text as <footprint>
                d["field:" + (f.get("name") or "")] = f.text or ""
        for p in c.findall("property"):
            if p.get("name") in _SHEET:
                continue
            if p.get("name") not in d and "field:" + (p.get("name") or "") not in d:
                d["property:" + (p.get("name") or "")] = p.get("value") or ""
        ls = c.find("libsource")
        if ls is not None:
            d["symbol"] = f"{ls.get('lib')}:{ls.get('part')}"
        parts[c.get("ref")] = d
    nets: dict = {}
    for n in root.findall("./nets/net"):
        pins = frozenset((x.get("ref"), x.get("pin")) for x in n.findall("node"))
        nets[n.get("name")] = nets.get(n.get("name"), frozenset()) | pins
    return Facts(parts, nets)


def diff_fields(a: Facts, b: Facts) -> list:
    """[(ref, field, old, new)] sorted; a part present on one side only is a field called ``part``."""
    out = []
    for ref in sorted(set(a.parts) | set(b.parts)):
        pa, pb = a.parts.get(ref), b.parts.get(ref)
        if pa is None or pb is None:
            out.append((ref, "part", pa is not None, pb is not None))
            continue
        out += [(ref, k, pa.get(k), pb.get(k)) for k in sorted(set(pa) | set(pb)) if pa.get(k) != pb.get(k)]
    return out


def diff_pins(a: Facts, b: Facts) -> list:
    """Pins that are connected to a different set of pins than before (net names do not matter)."""
    ga, gb = a.groups(), b.groups()
    return sorted(p for p in set(ga) | set(gb) if ga.get(p) != gb.get(p))


def line_diff(a: bytes, b: bytes) -> tuple:
    """(lines removed, lines added) as stripped text, with multiplicity."""
    ca = Counter(x.strip() for x in a.decode("utf-8", "replace").splitlines())
    cb = Counter(x.strip() for x in b.decode("utf-8", "replace").splitlines())
    return sorted((ca - cb).elements()), sorted((cb - ca).elements())


def ipc_records(data: bytes) -> dict:
    """IPC-D-356 test records: (ref, pin, x/y columns) -> net name (14 characters, as the format defines)."""
    out: dict = {}
    for ln in data.decode("utf-8", "replace").splitlines():
        if ln[:3] in ("317", "327", "367"):
            out[(ln[20:26].strip(), ln[27:31].strip(), ln[41:57].strip())] = ln[3:17].strip()
    return out


_REF_RANGE = re.compile(r"([A-Za-z_]+)([0-9]+)-(?:\1)?([0-9]+)\Z")


def split_refs(text: str) -> list:
    """The references of a BOM cell: separated by comma, semicolon or blank, ranges (``R1-R3``) written out."""
    out = []
    for x in re.split(r"[,;\s]+", re.sub(r"\s+-\s+", "-", text)):
        m = _REF_RANGE.match(x)
        if m and 0 <= int(m.group(3)) - int(m.group(2)) <= 10000:
            out += [f"{m.group(1)}{n}" for n in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif x:
            out.append(x)
    return out


class Table:
    """A CSV file: rows by physical line, so a changed row rewrites only its own line in its own quoting style."""

    _CELL = re.compile(r'("(?:[^"]|"")*"|[^"%s]*)(%s|$)')

    def __init__(self, data: bytes):
        self.bom = data.startswith(b"\xef\xbb\xbf")
        text = data.decode("utf-8-sig")
        self.eol = "\r\n" if "\r\n" in text else "\n"
        self.lines = text.splitlines()
        if not self.lines:
            raise Invalid("the table is empty")
        head = self.lines[0]
        self.sep = max(",;\t", key=head.count)
        self.rows = [next(csv.reader([x], delimiter=self.sep), []) for x in self.lines]
        if len(list(csv.reader(io.StringIO(text), delimiter=self.sep))) != len(self.rows):
            raise Invalid("the table has cells that span lines")
        self.head = [c.strip().lower() for c in self.rows[0]]
        self._quoted = [[cell.startswith('"') for cell in self._cells(x)] for x in self.lines]

    def _cells(self, line: str) -> list:
        out, pos = [], 0
        rx = re.compile(self._CELL.pattern % (re.escape(self.sep), re.escape(self.sep)))
        while True:
            m = rx.match(line, pos)
            if m is None:
                return out
            out.append(m.group(1))
            if not m.group(2):
                return out
            pos = m.end()

    def col(self, *names) -> int | None:
        return next((i for n in names for i, h in enumerate(self.head) if h == n), None)

    @property
    def ref(self):
        return self.col("reference", "references", "reference(s)", "ref", "refs", "designator", "designators")

    @property
    def value(self):
        return self.col("value", "val", "comment")

    @property
    def qty(self):
        return self.col("quantity", "qty", "count")

    @property
    def dnp(self):
        return self.col("dnp", "do not populate")

    @property
    def mpn(self):
        return self.col("mpn", "manufacturer part number", "mfr part number", "part number")

    @property
    def footprint(self):
        return self.col("footprint", "package")

    @property
    def x(self):
        return self.col("posx", "mid x", "x", "center-x(mm)")

    @property
    def y(self):
        return self.col("posy", "mid y", "y", "center-y(mm)")

    @property
    def rot(self):
        return self.col("rot", "rotation")

    @property
    def side(self):
        return self.col("side", "layer")

    def refs(self, row: int) -> list:
        c = self.ref
        return [] if c is None or c >= len(self.rows[row]) else split_refs(self.rows[row][c])

    def row_of(self, ref: str) -> int | None:
        return next((i for i in range(1, len(self.rows)) if ref in self.refs(i)), None)

    def cell(self, row: int, col: int | None) -> str:
        return "" if col is None or col >= len(self.rows[row]) else self.rows[row][col]

    def _format(self, cells: list, quoted: list) -> str:
        out = []
        for i, c in enumerate(cells):
            q = quoted[i] if i < len(quoted) else False
            out.append('"' + c.replace('"', '""') + '"' if q or any(x in c for x in (self.sep, '"')) else c)
        return self.sep.join(out)

    def set(self, row: int, col: int, text: str) -> None:
        self.rows[row][col] = text
        self.lines[row] = self._format(self.rows[row], self._quoted[row])

    def add(self, like: int, cells: list) -> None:
        self.rows.append(cells)
        self._quoted.append(list(self._quoted[like]))
        self.lines.append(self._format(cells, self._quoted[like]))

    def drop(self, row: int) -> None:
        del self.rows[row], self.lines[row], self._quoted[row]

    def data(self) -> bytes:
        return (b"\xef\xbb\xbf" if self.bom else b"") + (self.eol.join(self.lines) + self.eol).encode("utf-8")


def csv_rows(data: bytes) -> list:
    """All rows with the csv module alone."""
    text = data.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text), delimiter=max(",;\t", key=text.split("\n")[0].count)))


def csv_cell_diff(a: bytes, b: bytes) -> list | None:
    """[(row, column, old, new)] when both tables have the same shape, else None."""
    ra, rb = csv_rows(a), csv_rows(b)
    if [len(x) for x in ra] != [len(x) for x in rb]:
        return None
    return [(i, j, x, y) for i, (p, q) in enumerate(zip(ra, rb)) for j, (x, y) in enumerate(zip(p, q)) if x != y]


# ---- the project copy and everything that is shared between mutants

def _tree(root: str, limit: int = 0) -> list:
    """Files below ``root``, relative. With a limit, stops once there are more (or far more directories)."""
    out, seen = [], 0
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "__pycache__" and not d.endswith("-backups"))
        out += [os.path.relpath(os.path.join(base, f), root) for f in sorted(files) if not f.startswith(".") or f.startswith(".kicad")]
        seen += 1
        if limit and (len(out) > limit or seen > 4 * limit):
            return out[:limit + 1] + [""] * (limit + 1 - len(out))
    return out


def tree_hashes(root: str, skip=()) -> dict:
    return {rel.replace(os.sep, "/"): hashlib.sha256(read_input(os.path.join(root, rel))).hexdigest() for rel in _tree(root)
            if os.path.abspath(os.path.join(root, rel)) not in skip}


def _named_files(project: Project) -> list:
    """Files beside the artifacts that the intent names with a relative path (models, stimuli): [(as written, full path)]."""
    if not project.intent_path:
        return []
    out = []
    for path, v in leaves(load_yaml(project.intent_path, "intent")):
        if path and path[-1] in ("source", "text", "title", "note", "reason"):
            continue      # words for the reader, not inputs
        if isinstance(v, str) and 0 < len(v) < 500 and "\0" not in v and not os.path.isabs(v) and os.path.isfile(project.resolve(v)):
            out.append((v, project.resolve(v)))
    return out


class Bench:
    """A project, the directory that contains all of it, and KiCad's reading of the unmutated files. ``skip`` names files of
    the campaign itself (checkpoint, report), which are no part of the project wherever they lie."""

    def __init__(self, project: Project, workdir: str, *, timeout: float = 120.0, skip=(), cancel: threading.Event | None = None):
        if not project.path:
            raise LoadError("coverage needs a project that was loaded from a file")
        self.project, self.workdir, self.timeout, self.cancel = project, workdir, timeout, cancel
        self.skip = frozenset(os.path.abspath(p) for p in skip if p)
        sch = project.artifact("schematic")
        named = [p for _, p in _named_files(project)] + (sheet_files(sch) if sch and os.path.isfile(sch) else [])
        paths = [os.path.abspath(p) for p in (project.path, project.intent_path, *project.artifacts.values(), *named) if p]
        # symbolic links are resolved, so the copy holds the real files and nothing points back at the originals
        self.root = os.path.commonpath([os.path.dirname(p) for p in paths])
        files = _tree(self.root, MAX_FILES)
        size = sum(os.path.getsize(os.path.join(self.root, f)) for f in files if f and os.path.exists(os.path.join(self.root, f)))
        if len(files) > MAX_FILES or size > MAX_BYTES:
            raise LoadError(f"{self.root}: more than {MAX_FILES} files or {MAX_BYTES} bytes; the project files must share a directory of at most "
                            f"{MAX_FILES} files and {MAX_BYTES} bytes, because every mutant is made in a copy of it")
        work, root = os.path.realpath(workdir), os.path.realpath(self.root)
        if work == root or work.startswith(root + os.sep) or root.startswith(work + os.sep):
            raise LoadError(f"the scratch directory {workdir} and the project {self.root} must not contain each other")
        os.makedirs(work, exist_ok=True)
        before = snapshot(project)
        self.hashes = tree_hashes(self.root, self.skip)
        self.base_dir = os.path.join(workdir, "base")
        self._copy_tree(self.base_dir, self.root)
        self.base = Copy(self, self.base_dir)
        self._require_equal(before)
        self.exe = kicad_cli.find()
        self.kicad_version = kicad_cli.version(self.exe) if self.exe else None
        if self.kicad_version is None:
            self.exe = None
        self._cache: dict = {}
        self.how: dict = {}                            # role -> how consistent mutants make it again
        self.tools: dict = {"kicad-cli": self.exe}     # external tool -> executable

    def _require_equal(self, before: dict) -> None:
        """Refuse to start unless the copy is what ``verify`` would read: every mutant is made from it."""
        after, where = snapshot(self.base.project), "coverage works on a copy of the project, and the copy is not the same: "
        odd = [k for k in ("intent", "project") if before[k] != after[k]] + [r for r, h in before["artifacts"].items() if h != after["artifacts"].get(r)]
        odd += [v for v, p in _named_files(self.project) if hash_path(p) != hash_path(self.base.project.resolve(v))]
        if not odd and tree_hashes(self.base_dir) != self.hashes:
            odd = ["files that changed while they were copied"]
        if odd:
            raise LoadError(f"{where}{', '.join(odd[:5])}. Hidden directories, directories that are symbolic links, and sheets named with an "
                            "absolute path are not copied; move or copy these files into the project directory")

    def owns(self, path: str) -> bool:
        """Strictly below the scratch directory, with no symbolic link on the way."""
        work = os.path.realpath(self.workdir)
        return os.path.realpath(path).startswith(work + os.sep) and not os.path.islink(path)

    def discard(self, path: str) -> None:
        """Remove a scratch directory of this campaign; anything else is left alone."""
        if self.owns(path) and os.path.realpath(path) != os.path.realpath(self.base_dir):
            shutil.rmtree(path, ignore_errors=True)

    def _copy_tree(self, dest: str, source: str) -> None:
        if not self.owns(dest) or os.path.exists(dest):
            raise LoadError(f"refusing to copy the project to {dest}: not a new directory in the scratch directory")
        for rel in self.hashes:
            dst = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(os.path.join(source, rel), dst)

    def copy(self, dest: str) -> "Copy":
        self._copy_tree(dest, self.base_dir)     # never from the live project: it may be edited meanwhile
        return Copy(self, dest)

    def once(self, key: str, make: Callable):
        """Cached result of ``make``; an ``Unavailable`` is cached too. Filled in before the workers start (see ``prime``)."""
        if key not in self._cache:
            try:
                self._cache[key] = make()
            except (Unavailable, Invalid) as e:
                self._cache[key] = e
            except (ET.ParseError, LoadError, ValueError, IndexError) as e:
                self._cache[key] = Invalid(f"{key}: unreadable: {e}"[:300])
        v = self._cache[key]
        if isinstance(v, Exception):
            raise type(v)(*v.args)
        return v

    def has(self, role: str) -> bool:
        p = self.project.artifact(role)
        return bool(p) and os.path.exists(p)

    @property
    def facts(self) -> Facts:
        return self.once("facts", lambda: self.base.read_facts())

    @property
    def positions(self) -> bytes:
        return self.once("positions", lambda: self.base.export("positions", "board"))

    @property
    def ipc(self) -> bytes:
        return self.once("ipc", lambda: self.base.export("ipc356", "board"))

    def stated(self, kind: str, **params) -> dict | None:
        """Parameters of the project's own requirement of this kind, if it states one."""
        for r in self.project.intent.requirements:
            if r.kind == kind and all(r.params.get(k, k0) == v for k, (k0, v) in params.items()):
                return r.params
        return None

    def recipe(self, role: str):
        return self.once("recipe:" + role, lambda: find_recipe(self, role))

    def prime(self) -> dict:
        """Work out every shared reading and recipe now, from one thread. Returns role -> why it cannot be re-exported."""
        problems = {}
        if self.exe is None:
            return {r: "kicad-cli is not available" for r in DERIVED if self.has(r)}
        for role, name in (("schematic", "facts"), ("board", "positions"), ("board", "ipc")):
            if self.has(role):
                try:
                    getattr(self, name)
                except (Unavailable, Invalid) as e:
                    problems[f"{role} ({name})"] = str(e)
        for role in DERIVED:
            if self.has(role):
                try:
                    self.recipe(role)
                except (Unavailable, Invalid) as e:
                    problems[role] = str(e)
        return problems


class Copy:
    """One copy of the project tree. Writing is possible only below its root."""

    def __init__(self, bench: Bench, root: str):
        self.bench, self.root = bench, root.rstrip(os.sep)
        self.project = load_project(self.locate(bench.project.path))
        self._kicad = None
        self._outputs: dict = {}
        self.observed: list = []      # what the witness saw, for the report
        self.touched: tuple = ()      # parts affected, when only the witness can know them
        self.left_out = ""            # why the board and everything made from it are not part of this mutant

    def locate(self, path: str) -> str:
        """The place in this copy of a file of the original tree."""
        rel = os.path.relpath(os.path.abspath(path), self.bench.root)
        if rel.startswith(".."):
            raise Invalid(f"{path} is outside the project tree")
        return os.path.join(self.root, rel)

    def reload(self) -> Project:
        self.project = load_project(self.locate(self.bench.project.path))
        return self.project

    def path(self, role: str) -> str:
        p = self.project.artifact(role)
        if not p:
            raise Invalid(f"the project names no {role}")
        return p

    def read(self, role: str) -> bytes:
        return read_input(self.path(role))

    def _inside(self, path: str) -> str:
        """``path`` if it is a place in this copy and no symbolic link is involved; everything else is refused."""
        root, full = os.path.realpath(self.root), os.path.abspath(path)
        real = os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full))
        if not real.startswith(root + os.sep) or os.path.islink(full):
            raise Invalid(f"refusing to write outside the copy: {path}")
        return real

    def write_file(self, path: str, data: bytes) -> None:
        real = self._inside(path)
        os.makedirs(os.path.dirname(real), exist_ok=True)
        with open(real, "wb") as fh:
            fh.write(data)

    def remove_file(self, path: str) -> None:
        os.remove(self._inside(path))

    def write(self, role: str, data: bytes) -> None:
        self.write_file(self.path(role), data)

    def base_file_path(self, path: str) -> str:
        return os.path.join(self.bench.base_dir, os.path.relpath(path, self.root))

    def base_file(self, path: str) -> bytes:
        return read_input(self.base_file_path(path))

    # ---- KiCad

    @property
    def kicad(self) -> kicad_cli.KicadCli:
        if self.bench.exe is None:
            raise Unavailable("kicad-cli is not available")
        if self._kicad is None:
            work = self.root + "-kicad"
            if not self.bench.owns(work):
                raise Invalid(f"{work} is not in the scratch directory")
            os.makedirs(work, exist_ok=True)
            self._kicad = kicad_cli.KicadCli(work, exe=self.bench.exe, timeout=self.bench.timeout, cancel=self.bench.cancel)
        return self._kicad

    def _sources(self) -> tuple:
        return tuple((f, hash_path(os.path.join(self.root, f))) for f in _tree(self.root) if ".kicad_" in f or f.endswith("-lib-table"))

    def run(self, what: str, *args, **kw) -> str:
        """The output of a command on this copy. The same command on byte-identical sources is executed only once."""
        key = (what, args, tuple(sorted(kw.items())), self._sources())
        if key not in self._outputs:
            self._outputs[key] = self._run(what, *args, **kw)
        return self._outputs[key]

    def _run(self, what: str, *args, **kw) -> str:
        o = getattr(self.kicad, what)(*args, **kw)
        if o.status is Status.UNAVAILABLE:
            raise Unavailable(o.message)
        if o.status in (Status.TIMEOUT, Status.CANCELLED):
            raise Interrupted(f"kicad-cli {what}: {o.message}")
        if o.status is not Status.COMPLETED:
            raise Invalid(f"kicad-cli {what}: {o.status.value}: {o.message[-160:]}")
        return o.path

    def export(self, what: str, role: str, *args, **kw) -> bytes:
        return read_input(self.run(what, self.path(role), *args, **kw))

    def read_facts(self) -> Facts:
        return facts_from_xml(self.export("netlist", "schematic", "kicadxml"))

    # ---- schematic sheets

    def sheets(self) -> list:
        """The schematic and every sheet it contains, as paths in this copy."""
        out: list = []
        todo = [self.path("schematic")]
        while todo:
            p = todo.pop(0)
            if p in out or not os.path.exists(p):
                continue
            out.append(p)
            for s in Doc(read_input(p)).root.children("sheet"):
                f = prop(s, "Sheetfile") or prop(s, "Sheet file")
                if f is not None:
                    todo.append(os.path.normpath(os.path.join(os.path.dirname(p), f.text)))
        return out

    def edit_sheets(self, fn) -> int:
        """Apply ``fn(doc)`` to every sheet; returns the number of sheets that were edited."""
        n = 0
        for p in self.sheets():
            doc = Doc(read_input(p))
            fn(doc)
            if doc.edited:
                self.write_file(p, doc.data())
                n += 1
        return n

    def edit_board(self, fn) -> None:
        doc = Doc(self.read("board"))
        fn(doc)
        if doc.edited:
            self.write("board", doc.data())

    # ---- derived files

    def propagate(self, only=DERIVED) -> None:
        """Export everything derived again, the way the project's own files were made. A file whose content did not
        change keeps its bytes (dates and machine-specific paths are taken from the original)."""
        for role in only:
            if not self.bench.has(role):
                continue
            make = self.bench.recipe(role)
            for path, data in make(self).items():
                self.write_file(path, data)

    def changed_files(self) -> list:
        now = tree_hashes(self.root)
        base = self.bench.hashes
        return sorted(f for f in set(now) | set(base) if now.get(f) != base.get(f))

    def role_of(self, rel: str) -> str:
        full = os.path.normpath(os.path.join(self.root, rel))
        for role, p in self.bench.project.artifacts.items():
            q = self.locate(p)
            if full == q or (role in DIR_ROLES and full.startswith(q + os.sep)):
                if role == "gerbers" and full.endswith((".drl", ".xnc")) and self.bench.has("drill"):
                    d = self.locate(self.bench.project.artifact("drill"))
                    if full == d or full.startswith(d + os.sep):
                        return "drill"
                return role
        if self.bench.project.intent_path and full == self.locate(self.bench.project.intent_path):
            return "intent"
        if full == self.locate(self.bench.project.path):
            return "project file"
        return "schematic" if full.endswith(".kicad_sch") else f"other: {rel}"

    def changed_roles(self) -> list:
        return sorted({self.role_of(f) for f in self.changed_files()})

    def cleanup(self) -> None:
        self.bench.discard(self.root)
        self.bench.discard(self.root + "-kicad")


# ---- re-export recipes: how the project's derived files were made, found by reproducing them

_STAMP = re.compile(rb"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:Z|[+-]\d\d:?\d\d)?")


_VOLATILE = re.compile(rb"CreationDate|GenerationSoftware|^G04 Created by|^; DRILL file|\"(?:Version|date)\":")


def _restamp(new: bytes, base: bytes) -> bytes:
    """``new`` with the header lines of ``base`` that name the date and the program (n-th with n-th)."""
    old = iter([ln for ln in base.splitlines() if _VOLATILE.search(ln)])
    return b"\n".join(next(old, ln) if _VOLATILE.search(ln) else ln for ln in new.replace(b"\r\n", b"\n").split(b"\n"))


def _renet(new: bytes, base: bytes) -> bytes:
    """A netlist export with the machine-specific header text of ``base`` (source path, date, sheet file, library
    table)."""
    doc, old = Doc(new), Doc(base)
    for path in (("design", "source"), ("design", "date")):
        a, b = doc.root, old.root
        for p in path:
            a, b = (a.child(p) if a else None), (b.child(p) if b else None)
        if a is not None and b is not None and a.atom(1) and b.atom(1):
            doc.replace(a.atom(1), b.atom(1).raw)
    a, b = doc.root.child("design"), old.root.child("design")      # a distribution's build adds to the version ("10.0.8-10.0.8~ubuntu24.04.1")
    a, b = (a.child("tool") if a else None), (b.child("tool") if b else None)
    if a is not None and b is not None and a.atom(1) and b.atom(1):
        said = [re.match(r'"?([A-Za-z]+ \d+\.\d+\.\d+)', str(x.value(1))) for x in (a, b)]
        if all(said) and said[0].group(1) == said[1].group(1):
            doc.replace(a.atom(1), b.atom(1).raw)
    a, b = doc.root.child("libraries"), old.root.child("libraries")     # depends on the user's library table, not on the design
    if a is not None and b is not None:
        doc.replace(a, old.span(b))

    def sheet_atoms(d: Doc) -> dict:
        return {(c.child("ref").value(1), p.child("name").value(1)): p.child("value").atom(1)
                for c in d.root.child("components").children("comp") for p in c.children("property")
                if p.child("name") is not None and p.child("value") is not None and p.child("name").value(1) in _SHEET}
    theirs = sheet_atoms(old)
    for key, atom in sheet_atoms(doc).items():
        if key in theirs and atom is not None and theirs[key] is not None:
            doc.replace(atom, theirs[key].raw)
    return doc.data()


def _tail_eol(new: bytes, base: bytes) -> bytes:
    a, b = new.replace(b"\r\n", b"\n"), base.replace(b"\r\n", b"\n")
    if a.rstrip(b"\n") == b.rstrip(b"\n"):
        return base
    return new.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n") if b"\r\n" in base else new.replace(b"\r\n", b"\n")


_LAYER = {"Silkscreen": "SilkS", "Adhesive": "Adhes", "Courtyard": "CrtYd"}
_USER = {"User_Drawings": "Dwgs.User", "User_Comments": "Cmts.User", "User_Eco1": "Eco1.User", "User_Eco2": "Eco2.User",
         "Edge_Cuts": "Edge.Cuts"}


def _layers(names) -> str:
    out = []
    for n in names:
        m = re.match(r".*-([A-Za-z0-9]+(?:_[A-Za-z0-9]+)?)\.\w+\Z", n)
        if m and not n.endswith((".gbrjob", ".drl")):
            a, _, b = m.group(1).partition("_")
            out.append(_USER.get(m.group(1), f"{a}.{_LAYER.get(b, b)}" if b else a))
    return ",".join(out)


def find_recipe(bench: Bench, role: str):
    """A function(copy) -> {path: bytes} that makes the role's files from the copy the way the project's were made.

    Found by trying export options until the unmutated files are reproduced exactly (apart from dates and machine-specific
    paths). If none reproduces them, consistent mutants of that role are ``unavailable``; nothing is approximated."""
    if bench.exe is None:
        raise Unavailable("kicad-cli is not available")
    source = {"netlist": "schematic", "bom": "schematic"}.get(role, "board")
    if not bench.has(source):
        raise Unavailable(f"the {role} cannot be exported again: the project names no {source}")
    if role in DIR_ROLES and os.path.isdir(bench.project.artifact(role)):
        return _dir_recipe(bench, role)
    base = bench.base.read(role)
    tries = {"netlist": _net_tries, "bom": _bom_tries, "placement": _pos_tries, "kicad_pos": _pos_tries, "ipc356": _ipc_tries}.get(role)
    if tries is None:
        raise Unavailable(f"the {role} is a single file; only a directory can be exported again")
    last = ""
    for make, clean in tries(bench, base, role):
        try:
            got = clean(make(bench.base), base)
        except Invalid as e:
            last = str(e)
            continue
        if got == base:
            bench.how[role] = "exported again with kicad-cli"
            return lambda copy, make=make, clean=clean: {copy.path(role): clean(make(copy), base)}
    if role in ("bom", "placement"):
        patch = {"bom": _patch_bom, "placement": _patch_placement}[role]
        patch(bench.base)       # a table that cannot be read is reported now, not by every mutant
        bench.how[role] = "rows edited in place: kicad-cli does not reproduce this file, so only the parts that change are rewritten"
        return lambda copy: {copy.path(role): patch(copy)}
    raise Unavailable(f"the {role} file could not be reproduced with kicad-cli from the {source}, so it cannot be exported again "
                      f"for a consistent mutant{': ' + last if last else ''}")


def _net_tries(bench, base, role):
    yield lambda c: c.export("netlist", "schematic"), _renet


def _ipc_tries(bench, base, role):
    yield lambda c: c.export("ipc356", "board"), _tail_eol


_FIELD_OF = {"quantity": "${QUANTITY}", "qty": "${QUANTITY}", "dnp": "${DNP}", "references": "Reference", "designator": "Reference",
             "ref": "Reference", "comment": "Value", "val": "Value", "package": "Footprint", "exclude from bom": "${EXCLUDE_FROM_BOM}"}


def _bom_tries(bench, base, role):
    q = bench.stated("artifact.bom_current")
    if q is not None:     # first the recipe the project's own requirement states, so the mutant is judged by the same one
        yield (lambda c: c.export("bom", "schematic", q.get("fields") or kicad_cli.BOM_FIELDS, q.get("labels") or kicad_cli.BOM_LABELS,
                                  q.get("group_by") or "Value,Footprint,${DNP},MPN", tuple(q.get("bom_options") or ()))), _tail_eol
    heads = [c.strip() for c in csv_rows(base)[0]]
    fields = ",".join(_FIELD_OF.get(h.lower(), h) for h in heads)
    every = ",".join(f for f in fields.split(",") if f not in ("Reference", "${QUANTITY}"))
    for group in (every, "Value,Footprint,${DNP},MPN", "Value,Footprint,${DNP}", "Value,Footprint", "Value,Footprint,MPN", "Value", ""):
        for extra in ((), ("--exclude-dnp",)):
            yield (lambda c, g=group, e=extra: c.export("bom", "schematic", fields, ",".join(heads), g, e), _tail_eol)


def _pos_tries(bench, base, role):
    q = bench.stated("artifact.placement_current", role=("placement", role))
    if q is not None:
        yield lambda c: c.export("positions", "board", tuple(q.get("placement_options") or ())), _tail_eol
    for extra in ((), ("--exclude-dnp",), ("--smd-only",), ("--exclude-fp-th",), ("--exclude-dnp", "--exclude-fp-th"),
                  ("--exclude-dnp", "--smd-only")):
        for origin in ((), ("--use-drill-file-origin",)):
            yield lambda c, e=extra + origin: c.export("positions", "board", e), _tail_eol


def _same_decimals(old: str, v: float) -> str:
    m = re.match(r"[+-]?[0-9]+(?:\.([0-9]*))?(.*)\Z", old.strip())
    return f"{v:.{len(m.group(1) or '')}f}{m.group(2)}" if m else number(v)


def _patch_placement(copy: "Copy") -> bytes:
    """The project's placement table with the rows of parts that the board copy shows changed: value, package, displacement
    and population. Offsets between anchor and reported position stay as they are."""
    t = Table(copy.base_file(copy.path("placement")))
    if None in (t.ref, t.x, t.y, t.rot):
        raise Unavailable("the placement table has no recognisable reference, position and rotation columns")
    old, new = footprints(Doc(copy.base_file(copy.path("board")))), footprints(Doc(copy.read("board")))
    dnp_listed = any("dnp" in _attr(f) and t.row_of(r) for r, f in old.items())
    for r, f in old.items():
        i, g = t.row_of(r), new.get(r)
        if i is None:
            continue
        if g is None or ("dnp" in _attr(g) and "dnp" not in _attr(f) and not dnp_listed):
            t.drop(i)
            continue
        a, b = numbers(f.child("at")), numbers(g.child("at"))
        for col, d in ((t.x, b[0] - a[0]), (t.y, a[1] - b[1]), (t.rot, (b[2] if len(b) > 2 else 0) - (a[2] if len(a) > 2 else 0))):
            if d:
                t.set(i, col, _same_decimals(t.cell(i, col), _num(t.cell(i, col)) + d))
        for col, x, y in ((t.value, prop(f, "Value").text, prop(g, "Value").text),
                          (t.footprint, f.value(1).split(":")[-1], g.value(1).split(":")[-1])):
            if col is not None and x != y and t.cell(i, col) == x:
                t.set(i, col, y)
    return t.data()


def _attr(f: Node) -> list:
    n = f.child("attr")
    return [x.raw for x in n.items if isinstance(x, Atom)] if n is not None else []


def _patch_bom(copy: "Copy") -> bytes:
    """The project's BOM with the parts that changed in the schematic copy moved to rows of their own."""
    t = Table(copy.base_file(copy.path("bom")))
    if t.ref is None:
        raise Unavailable("the BOM has no recognisable reference column")
    before, after = copy.bench.facts, copy.read_facts()
    changed: dict = {}
    for ref, name, _old, new in diff_fields(before, after):
        key = {"value": t.value, "footprint": t.footprint, "property:dnp": t.dnp}.get(name)
        if name.startswith("field:"):
            key = t.col(name[6:].lower())
        if key is not None and isinstance(new, str) or name == "property:dnp":
            changed.setdefault(ref, []).append((key, name, new))
    yes = next((t.cell(i, t.dnp) for i in range(1, len(t.rows)) if t.cell(i, t.dnp)), "DNP") if t.dnp is not None else "DNP"
    for ref, edits in changed.items():
        i = t.row_of(ref)
        if i is None:
            if "property:exclude_from_bom" in before.parts.get(ref, {}) or "property:dnp" in before.parts.get(ref, {}):
                continue      # rightly absent
            raise Unavailable(f"{ref} was not found in the BOM, so its row cannot be changed")
        others = [x for x in t.refs(i) if x != ref]
        if others:
            cells = list(t.rows[i])
            cells[t.ref] = ref
            t.set(i, t.ref, ("," if "," in t.rows[i][t.ref] else " ").join(others))
            if t.qty is not None:
                cells[t.qty] = "1"
                t.set(i, t.qty, str(len(others)))
            t.add(i, cells)
            i = len(t.rows) - 1
        for col, name, new in edits:
            if name == "property:dnp":
                if col is None:
                    t.drop(i)
                    break
                t.set(i, col, yes if new is not None else "")
            else:
                t.set(i, col, new)
    return t.data()


def _listing(path: str) -> dict:
    return {os.path.relpath(os.path.join(path, f), path): read_input(os.path.join(path, f)) for f in _tree(path)}


def _dir_recipe(bench: Bench, role: str):
    here = bench.base.path(role)
    old = _listing(here)
    drills = {n: d for n, d in old.items() if n.lower().endswith(".drl")}
    plots = {n: d for n, d in old.items() if re.search(r"\.(g\w+|gbr)\Z", n.lower()) and not n.lower().endswith(".gbrjob")}
    jobs = {n: d for n, d in old.items() if n.lower().endswith(".gbrjob")}
    layers = _layers(sorted(plots))

    def find(kind: str, want: dict, options):
        for extra in options:
            try:
                got = _listing(bench.base.run(kind, bench.base.path("board"), extra))
            except Invalid:
                continue
            if all(n in got and _tail_eol(_restamp(got[n], d), d) == d for n, d in want.items()):
                return extra, got
        raise Unavailable(f"the {role} files could not be reproduced with kicad-cli from the board, so they cannot be exported "
                          f"again for a consistent mutant")

    common = ((), ("--subtract-soldermask",), ("--no-x2",), ("--no-netlist",), ("--no-protel-ext",), ("--use-drill-file-origin",),
              ("--subtract-soldermask", "--no-netlist"), ("--subtract-soldermask", "--no-protel-ext"))
    plot_opts = [(*e, "--layers", layers) for e in common] + list(common) if layers else list(common)
    sep = ("--excellon-separate-th",)
    drill_opts = [sep, (), (*sep, "--drill-origin", "plot"), ("--drill-origin", "plot"), (*sep, "--generate-map", "--map-format", "gerberx2")]
    q = bench.stated("artifact.fabrication_current")
    if q is not None:      # first as the project's own requirement states it
        plot_opts.insert(0, (*(q.get("gerber_options") or ()), *(("--layers", q["layers"]) if q.get("layers") else ())))
        drill_opts.insert(0, tuple(w for o in (q.get("drill_options") or sep) for w in o.split()))
    bench.how[role] = "exported again with kicad-cli"
    if not plots and not drills:
        raise Unavailable(f"the {role} directory holds no Gerber or Excellon file")
    plot_extra, got = find("gerbers", plots, plot_opts) if plots else (None, {})
    drill_extra, _ = find("drill", drills, drill_opts) if drills else (None, {})
    jobs = {n: d for n, d in jobs.items() if n in got and _tail_eol(_restamp(got[n], d), d) == d}

    def make(copy: "Copy") -> dict:
        out = {}
        for kind, extra, want in (("gerbers", plot_extra, {**plots, **jobs}), ("drill", drill_extra, drills)):
            if extra is not None:
                got = _listing(copy.run(kind, copy.path("board"), extra))
                for n, d in want.items():
                    if n not in got:
                        raise Invalid(f"{kind} export lacks {n}")
                    out[os.path.join(copy.path(role), n)] = _tail_eol(_restamp(got[n], d), d)
        return out
    return make


# ---- edits shared by the operators

def sch_symbols(doc: Doc) -> list:
    """[(ref, symbol node)] of the placed symbols that stand for exactly one part (a sheet used twice gives two)."""
    out = []
    for s in doc.root.children("symbol"):
        refs = {i.value(1) for p in (s.child("instances") or Node(0, None)).children("project") for x in p.children("path")
                for i in x.children("reference")}
        if not refs:
            a = prop(s, "Reference")
            refs = {a.text} if a else set()
        if len(refs) == 1:
            out.append((refs.pop(), s))
    return out


def all_symbols(bench: Bench) -> dict:
    """ref -> list of symbol nodes (units), over all sheets, without power symbols."""
    def make():
        out: dict = {}
        for p in bench.base.sheets():
            for ref, s in sch_symbols(Doc(read_input(p))):
                if ref and not ref.startswith("#") and "?" not in ref:
                    out.setdefault(ref, []).append(s)
        return out
    return bench.once("symbols", make)


def edit_symbol(copy: Copy, ref: str, fn) -> None:
    """Apply ``fn(doc, symbol)`` to every unit of ``ref``."""
    n = copy.edit_sheets(lambda doc: [fn(doc, s) for r, s in sch_symbols(doc) if r == ref])
    if not n:
        raise Invalid(f"{ref} was not found in the schematic")


def set_prop(doc: Doc, node: Node, name: str, text: str) -> None:
    a = prop(node, name)
    if a is not None and a.text != text:
        doc.set_text(a, text)


def footprints(doc: Doc) -> dict:
    out: dict = {}
    for f in doc.root.children("footprint"):
        a = prop(f, "Reference")
        if a is not None and a.text:
            out.setdefault(a.text, f)
    return out


def edit_footprint(copy: Copy, ref: str, fn) -> None:
    """Apply ``fn(doc, footprint)`` on the board, if the project has one and the part is on it."""
    if not copy.bench.has("board"):
        return
    copy.edit_board(lambda doc: fn(doc, footprints(doc)[ref]) if ref in footprints(doc) else None)


def net_table(doc: Doc) -> dict:
    """net name -> number of a board in the notation of KiCad 9 and older; empty for boards that use names only."""
    return {n.value(2): n.value(1) for n in doc.root.children("net") if len(n.items) == 3}


def set_net(doc: Doc, pad: Node, name: str, table: dict) -> None:
    """Give a pad a net, in the notation of the file (by name, or by number and name with a net table)."""
    old = pad.child("net")
    if old is not None and len(old.items) == 3 or table:
        if name not in table:
            raise Invalid(f"net {name!r} is not in the board's net table")
        text = f"(net {table[name]} {quote(name)})"
    else:
        text = f"(net {quote(name)})"
    if old is not None:
        doc.replace(old, text)
    else:
        doc.append_child(pad, " " + text)


def net_of(n: Node, names: dict) -> str:
    """Net name of a pad, track, via or zone. ``names`` maps numbers to names (empty for boards that use names only)."""
    x = n.child("net")
    a = x.items[-1] if x is not None and len(x.items) > 1 else None
    if not isinstance(a, Atom):
        return ""
    return names.get(a.text, a.text) if names and len(x.items) == 2 else a.text


def copper_nets(doc: Doc) -> dict:
    """net name -> number of tracks, arcs, vias and zones on it."""
    names = {v: k for k, v in net_table(doc).items()}
    out: dict = {}
    for n in doc.root.children():
        if n.head in ("segment", "arc", "via", "zone"):
            a = net_of(n, names)
            out[a] = out.get(a, 0) + 1
    out.pop("", None)
    return out


def moved_pins(base: Facts, now: Facts) -> list:
    """Pins that are on another net; where only net names tell nothing, all pins whose connections differ."""
    pins, old, new = diff_pins(base, now), base.pin_net(), now.pin_net()
    return [p for p in pins if new.get(p) != old.get(p)] or pins


def layout_again(copy: "Copy", now: Facts) -> str:
    """Why the board cannot follow a change of connectivity by its pad nets alone, or "": copper on a net concerned."""
    if not copy.bench.has("board"):
        return ""
    old, new = copy.bench.facts.pin_net(), now.pin_net()
    nets = {x.get(p) for p in moved_pins(copy.bench.facts, now) for x in (old, new)}
    hit = sorted(nets & set(copper_nets(Doc(copy.base_file(copy.path("board"))))))
    return f"{LAYOUT_AGAIN} (copper on {', '.join(hit[:4])})" if hit else ""


def rename_nets(doc: Doc, names: dict) -> None:
    """Rename nets everywhere on the board: pads, tracks, vias, zones and the net table."""
    for n in doc.root.walk():
        if n.head in ("net", "net_name", "add_net"):
            a = n.items[-1]
            if isinstance(a, Atom) and a.raw.startswith('"') and a.text in names:
                doc.set_text(a, names[a.text])


def sync_board_nets(copy: Copy) -> None:
    """Give the board's pads the nets the edited schematic now has ("update board from schematic" for pad nets only).
    Tracks, vias and zones keep the net they had, unless a net was merely renamed."""
    if not copy.bench.has("board"):
        return
    before, after = copy.bench.facts, copy.read_facts()
    old, new = before.pin_net(), after.pin_net()
    renamed = {}
    for name, pins in before.nets.items():
        now = {new.get(p) for p in pins}
        if name not in after.nets and len(now) == 1 and None not in now and now.isdisjoint(before.nets):
            renamed[name] = now.pop()
    if len(set(renamed.values())) != len(renamed):
        renamed = {}

    def fn(doc: Doc) -> None:
        rename_nets(doc, renamed)
        pads = [(pad, (ref, pad.value(1))) for ref, f in footprints(doc).items() for pad in f.children("pad")]
        to = {pin: new[pin] for _, pin in pads if pin in old and pin in new and old[pin] != new[pin] and old[pin] not in renamed}
        table = {renamed.get(k, k): v for k, v in net_table(doc).items()}
        more = sorted(set(to.values()) - set(table)) if table else []
        if more:      # a net the board did not have gets the next number, as KiCad does
            n = max(int(v) for v in table.values()) + 1
            table.update({name: str(n + i) for i, name in enumerate(more)})
            doc.insert_after(doc.root.children("net")[-1], "".join(f" (net {table[x]} {quote(x)})" for x in more))
        for pad, pin in pads:
            if pin in to:
                set_net(doc, pad, to[pin], table)
            elif pin in old and pin not in new and pad.child("net") is not None:
                doc.delete(pad.child("net"))
    copy.edit_board(fn)


def move(doc: Doc, f: Node, dx: float = 0.0, dy: float = 0.0, drot: float = 0.0) -> None:
    at = f.child("at")
    x, y, *rest = numbers(at)
    rot = rest[0] if rest else 0.0
    set_at(doc, at, x=x + dx if dx else None, y=y + dy if dy else None, rot=(rot + drot) % 360 if drot else None)
    if drot:
        for pad in f.children("pad"):   # a pad's angle is stored including the footprint's
            v = numbers(pad.child("at"))
            set_at(doc, pad.child("at"), rot=((v[2] if len(v) > 2 else 0.0) + drot) % 360)


def scaled_value(text: str, factor: Decimal) -> str | None:
    """``text`` (a component value) times ``factor``, in the same prefix and unit, or None."""
    q = normalise_quantity(text)
    if q is None or q.value == 0:
        return None
    new = format_quantity(DEC_CTX.multiply(q.value, factor), None, prefix=q.prefix, unit_text=q.unit_text)
    back = normalise_quantity(new)
    return new if back is not None and back.value == DEC_CTX.multiply(q.value, factor) else None


_SI = {"p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6, "m": -3, "": 0, "R": 0, "k": 3, "K": 3, "M": 6, "G": 9}


def plain_number(text: str) -> Decimal:
    """A component value as a Decimal, read without ``circuitique.values`` (for witnesses)."""
    m = re.match(r"([0-9]*)([pnuµμmkKMGR]?)([0-9]*)\Z", re.sub(r"(ohm|Ohm|OHM|[ΩΩFfHh ])", "", text)) if "." not in text else None
    if m and m.group(2) and m.group(1) and m.group(3):
        return Decimal(f"{m.group(1)}.{m.group(3)}").scaleb(_SI[m.group(2)])
    m = re.match(r"([0-9.]+) ?([pnuµμmkKMG]?)", text)
    if not m:
        raise Invalid(f"{text!r} is not a number")
    try:
        return Decimal(m.group(1)).scaleb(_SI[m.group(2)])
    except InvalidOperation as e:
        raise Invalid(f"{text!r} is not a number") from e


# ---- shared witnesses

def saw(copy: Copy, text: str) -> None:
    copy.observed.append(text)


def check_fields(copy: Copy, expect: dict, *, pins=()) -> Witness:
    """KiCad's XML export shows exactly ``expect`` {(ref, field): new} and connectivity changes on exactly ``pins``."""
    now = copy.read_facts()
    diff = diff_fields(copy.bench.facts, now)
    got = {(r, f): new for r, f, _old, new in diff}
    moved = diff_pins(copy.bench.facts, now)
    for r, f, old, new in diff:
        saw(copy, f"{r} {f}: {old!r} -> {new!r}")
    if got != expect:
        if not got and not moved:
            return Witness("equivalent", "KiCad's netlist export shows no change")
        return Witness("invalid", f"KiCad's netlist export shows {sorted(got.items(), key=str)[:4]}, claimed {sorted(expect.items(), key=str)[:4]}")
    if set(moved) != set(pins):
        return Witness("invalid", f"connectivity of {moved[:4]} changed, claimed {sorted(pins)[:4]}")
    return Witness("valid", "KiCad's XML netlist export differs in exactly the claimed facts")


def check_roles(copy: Copy, allowed, required=()) -> Witness | None:
    got = set(copy.changed_roles())
    if not got:
        return Witness("equivalent", "no file changed")
    if got - set(allowed):
        return Witness("invalid", f"unexpected files changed: {sorted(got - set(allowed))}")
    if set(required) - got:
        return Witness("invalid", f"not changed although claimed: {sorted(set(required) - got)}")
    return None


def design_roles(copy: Copy, *more, ref: str | None = None, required=()) -> Witness | None:
    """The roles a change that starts in the schematic must and may change. The netlist always states it; the board does
    when the part ``ref`` is on it. If the board is left out, nothing of it may have changed."""
    has = copy.bench.has
    must = {"schematic", *required} | ({"netlist"} if has("netlist") else set())
    if copy.left_out:
        return check_roles(copy, ("schematic", *more, *(r for r in SCHEMATIC_DERIVED if has(r))), must - set(BOARD_ROLES))
    if ref is not None and has("board") and ref in footprints(Doc(copy.base_file(copy.path("board")))):
        must.add("board")
    return check_roles(copy, ("schematic", "board", *more, *(r for r in DERIVED if has(r))), must)


def fresh(copy: Copy, roles=DERIVED) -> Witness | None:
    """Every derived file equals an export made now from the copy's own sources (missing propagation, and changes of a derived
    file that have no cause in its source). Tables that KiCad cannot reproduce are compared row by row instead."""
    for role in roles:
        if not copy.bench.has(role) or copy.left_out and role in BOARD_DERIVED:
            continue
        for path, data in copy.bench.recipe(role)(copy).items():
            if not os.path.exists(path) or read_input(path) != data:
                return Witness("invalid", f"{os.path.basename(path)} is not what KiCad exports from this copy's own sources")
        if "edited in place" in copy.bench.how.get(role, ""):
            w = bom_agrees(copy) if role == "bom" else placement_agrees(copy, role)
            if w:
                return w
    return None


def _by_ref(data: bytes, names) -> tuple:
    """({reference: {lower-case heading: cell}}, heading of the references) with the csv module alone."""
    rows = csv_rows(data)
    head = [h.strip().lower() for h in rows[0]]
    ref = next((h for h in names if h in head), None)
    out: dict = {}
    for r in rows[1:]:
        cells = dict(zip(head, r))
        for x in split_refs(cells.get(ref, "")):
            out.setdefault(x, []).append(cells)
    return {k: v[0] if len(v) == 1 else None for k, v in out.items()}, ref


_REFS = ("reference", "references", "reference(s)", "ref", "refs", "designator", "designators")


def bom_agrees(copy: Copy) -> Witness | None:
    """Part by part, the BOM differs from the original exactly in the facts that KiCad's netlist export shows changed."""
    (a, ref), (b, _) = _by_ref(copy.base_file(copy.path("bom")), _REFS), _by_ref(copy.read("bom"), _REFS)
    base, now = copy.bench.facts, copy.read_facts()
    facts = {"value": "value", "val": "value", "comment": "value", "footprint": "footprint", "package": "footprint"}
    skip = {ref, "quantity", "qty", "count", "quantity per pcb"}
    for r in sorted(set(a) | set(b)):
        p, q = base.parts.get(r, {}), now.parts.get(r, {})
        gone = "property:dnp" in q and "property:dnp" not in p
        if r not in b and r in a and gone and not ({"dnp", "do not populate"} & set(a[r] or ())):
            continue
        if a.get(r) is None or b.get(r) is None:
            return Witness("invalid", f"the BOM does not list {r} exactly once before and after")
        for h in a[r]:
            if h in skip:
                continue
            old, new = a[r][h], b[r].get(h)
            key = facts.get(h, "field:" + next((k[6:] for k in p if k.startswith("field:") and k[6:].lower() == h), h))
            if h in ("dnp", "do not populate") and ("property:dnp" in p) != ("property:dnp" in q):
                ok = bool(new) == gone and new != old
            elif p.get(key) != q.get(key):
                ok = new == q.get(key)
            else:
                ok = new == old
            if not ok:
                return Witness("invalid", f"the BOM row of {r} shows {h} {new!r}, which is not what changed in the schematic")
    return None


def placement_agrees(copy: Copy, role: str) -> Witness | None:
    """Part by part, the placement table moved by exactly what KiCad's own position export of the board moved."""
    (a, _), (b, _) = _by_ref(copy.base_file(copy.path(role)), _REFS), _by_ref(copy.read(role), _REFS)
    (p, _), (q, _) = _by_ref(copy.bench.positions, _REFS), _by_ref(copy.export("positions", "board"), _REFS)
    board = footprints(Doc(copy.read("board")))
    cols = {"posx": ("posx", "mid x", "x", "center-x(mm)"), "posy": ("posy", "mid y", "y", "center-y(mm)"), "rot": ("rot", "rotation")}
    for r in sorted(set(a) | set(b)):
        if r not in b and r in a and (r not in board or "dnp" in _attr(board[r])):
            continue
        if not a.get(r) or not b.get(r):
            return Witness("invalid", f"the placement table does not list {r} exactly once before and after")
        for h, old in a[r].items():
            new = b[r].get(h, "")
            axis = next((k for k, names in cols.items() if h in names), None)
            if axis and p.get(r) and q.get(r):
                want, have = float(q[r][axis]) - float(p[r][axis]), _num(new) - _num(old) if new != old else 0.0
                ok = abs(want - have) < 2e-3 or axis == "rot" and abs((want - have + 180) % 360 - 180) < 2e-3
            else:
                ok = new == old or h in ("val", "value", "comment", "package", "footprint") and bool(q.get(r)) and new in q[r].values()
            if not ok:
                return Witness("invalid", f"the placement row of {r} shows {h} {new!r}, which is not what changed on the board")
    return None


def board_facts(data: bytes) -> Counter:
    """The board as lines ``/footprint[R1]/pad[1]/net "GND"`` with multiplicity: what a change touched, and nothing hidden."""
    def label(n: Node) -> str:
        if n.head == "footprint":
            a = prop(n, "Reference")
            return f"footprint[{a.text if a else ''}]"
        return f"{n.head}[{n.value(1)}]" if n.head in ("pad", "property", "fp_text") else n.head
    out: Counter = Counter()
    stack = [(n, "") for n in Doc(data).root.children()]
    while stack:
        n, path = stack.pop()
        here = f"{path}/{label(n)}"
        out[f"{here} {' '.join(x.raw for x in n.items[1:] if isinstance(x, Atom))}".rstrip()] += 1
        stack += [(c, here) for c in n.children()]
    return out


def board_delta(copy: Copy) -> tuple:
    """(lines removed, lines added) of ``board_facts``; ([], []) if the project names no board."""
    if not copy.bench.has("board"):
        return [], []
    a, b = board_facts(copy.base_file(copy.path("board"))), board_facts(copy.read("board"))
    return sorted((a - b).elements()), sorted((b - a).elements())


def board_changed(copy: Copy, expect: dict) -> Witness | None:
    """The board differs in exactly ``expect`` {(reference, property): new text}, where the board has that property."""
    if not copy.bench.has("board"):
        return None
    gone, came = board_delta(copy)
    fps = footprints(Doc(copy.base_file(copy.path("board"))))
    want = []
    for (ref, name), new in expect.items():
        a = prop(fps[ref], name) if ref in fps else None
        if a is not None and a.text != new:
            want.append((ref, name, a.raw, like(a, new)))

    def line(x, ref, name, raw) -> bool:
        head = f"/footprint[{ref}]/"
        return x.lower().startswith((f"{head}property[{name}] ".lower(), f"{head}fp_text[{name}] ".lower())) and x.endswith(raw)
    ok = len(gone) == len(came) == len(want) and all(
        sum(line(x, ref, name, new) for x in came) == sum(line(x, ref, name, old) for x in gone) == 1 for ref, name, old, new in want)
    return None if ok else Witness("invalid", f"the board differs in {gone[:2]} -> {came[:2]}, claimed {[w[:2] + w[3:] for w in want]}")


def pads_follow(copy: Copy, now: Facts) -> Witness | None:
    """On the board, exactly the pads of the changed pins have another net, namely the schematic's; copper kept the net it
    had, or its net was merely renamed; nothing else differs."""
    if not copy.bench.has("board"):
        return None
    a, b = Doc(copy.base_file(copy.path("board"))), Doc(copy.read("board"))
    na, nb = ({v: k for k, v in net_table(d).items()} for d in (a, b))

    def pads(d, names):
        out: dict = {}
        for ref, f in footprints(d).items():
            for p in f.children("pad"):
                out.setdefault((ref, p.value(1)), []).append(net_of(p, names))
        return out

    def rest(d):
        out = board_facts(d.original.encode())
        return Counter({k: v for k, v in out.items() if not re.search(r"/(net|net_name)( |\Z)", k)})

    def copper(d, names):
        return [(n.head, d.span(n.child("uuid")) if n.child("uuid") else "", net_of(n, names)) for n in d.root.children()
                if n.head in ("segment", "arc", "via", "zone")]
    old, new = copy.bench.facts.pin_net(), now.pin_net()
    pa, pb = pads(a, na), pads(b, nb)
    for pin in sorted(set(pa) | set(pb), key=str):
        want = [new.get(pin, "")] * len(pa.get(pin, ())) if pin in old and old.get(pin) != new.get(pin) else pa.get(pin)
        if pb.get(pin) != want:
            return Witness("invalid", f"pad {'.'.join(map(str, pin))} is on {pb.get(pin)} on the board, the schematic says {want}")
    ca, cb = copper(a, na), copper(b, nb)
    renamed = {(x, y) for (_, _, x), (_, _, y) in zip(ca, cb) if x != y}
    if [x[:2] for x in ca] != [x[:2] for x in cb] or any(x in now.nets or y in copy.bench.facts.nets or y not in now.nets for x, y in renamed):
        return Witness("invalid", f"tracks, vias or zones changed: {sorted(renamed)[:2]}")
    if rest(a) != rest(b):
        return Witness("invalid", "the board differs in more than nets")
    if any(nb.get(p.child("net").value(1)) != p.child("net").value(2) for f in footprints(b).values() for p in f.children("pad")
           if p.child("net") is not None and len(p.child("net").items) == 3):
        return Witness("invalid", "a pad's net number and name disagree with the board's net table")
    return pads_agree(copy, now)


def lazily(*checks) -> Witness:
    """The first witness that objects, else the last; later checks (exports, which take time) run only if needed."""
    last = None
    for c in checks:
        w = c()
        if w is not None:
            last = w
            if w.state != "valid":
                return w
    return last or Witness("valid", "every check agreed")


def first(*ws) -> Witness:
    """The first witness that objects, else the last one given."""
    for w in ws:
        if w is not None and w.state != "valid":
            return w
    return [w for w in ws if w is not None][-1]


def pos_change(copy: Copy) -> list | None:
    """Rows KiCad's own position export changes, read with the csv module: [(ref, column, old, new)]."""
    a, b = copy.bench.positions, copy.export("positions", "board")
    d = csv_cell_diff(a, b)
    rows = csv_rows(a)
    return None if d is None else [(rows[i][0], rows[0][j], x, y) for i, j, x, y in d]


# ---- the operators. Each has targets(bench) -> list and make(bench, target) -> Mutation

SUBJECTS = ("parts", "pins", "nets", "pads")


@dataclass
class Operator:
    name: str
    category: str
    defect_class: str
    aspects: tuple
    needs: tuple            # roles, and "kicad"
    targets: Callable
    make: Callable
    where: str = "design"
    targeted: bool = False  # made only for a selection that names it or a part, pin or net (see ``plan``)

    def build(self, bench: Bench, target) -> Mutation:
        d = self.make(bench, target)
        key = d.pop("key", target if isinstance(target, str) else "-".join(map(str, target)))
        aspects = d.pop("aspects", self.aspects)
        current = d.pop("current", self.category == "design")
        if self.category == "inconsistency" and "freshness" not in aspects and not current:
            aspects = (*aspects, "freshness")     # one artifact that differs from its source is also not current
        # what the operator does not state otherwise: the parts whose facts change, and nothing else
        said = d.pop("subjects", None) or {}
        subjects = {k: tuple(said.get(k, d.get("parts", ()) if k == "parts" else ())) for k in SUBJECTS}
        return Mutation(f"{self.name}:{key}", self.name, self.category, self.defect_class, d.pop("text"), aspects, where=d.pop("where", self.where),
                        current=current, subjects=subjects, **d)


OPERATORS: list = []


def operator(name, category, defect_class, aspects, needs, targets, where="design", targeted=False):
    def wrap(make):
        OPERATORS.append(Operator(name, category, defect_class, tuple(aspects.split()), tuple(needs.split()), targets, make, where, targeted))
        return make
    return wrap


def _quietly(fn, default=()):
    """What ``fn()`` says, or ``default`` if the files do not tell: subjects only help to select, they never stop a mutant."""
    try:
        return fn()
    except (Unavailable, Invalid, LoadError, ValueError, KeyError, IndexError, AttributeError, OSError):
        return default


# KiCad's stock symbols of resistors, capacitors and inductors: they tell what a part is where its reference does not (RF1, CG1)
PASSIVE_SYMBOLS = {"R": ("Device:R", "Device:R_Small", "Device:R_US", "Device:R_Small_US"),
                   "C": ("Device:C", "Device:C_Small", "Device:C_Polarized", "Device:C_Polarized_Small", "Device:C_Polarized_US",
                         "Device:C_Polarized_Small_US", "Device:CP", "Device:CP_Small"),
                   "L": ("Device:L", "Device:L_Small")}


def passive_kind(ref: str, part: dict) -> str | None:
    """"R", "C" or "L" for a resistor, capacitor or inductor: by its reference (R1, C2, L3), else by its stock KiCad symbol
    (``part["symbol"]``, from the netlist's libsource); None for anything else."""
    if re.match(r"[RCL]\d", ref):
        return ref[0]
    return next((k for k, names in PASSIVE_SYMBOLS.items() if part.get("symbol") in names), None)


def rlc(bench) -> list:
    """Resistors, capacitors and inductors drawn once in the schematic whose value can be scaled."""
    return [r for r in sorted(bench.facts.parts) if passive_kind(r, bench.facts.parts[r]) and r in all_symbols(bench)
            and scaled_value(bench.facts.parts[r]["value"], Decimal(10))]


def polarised(bench) -> list:
    out = []
    for r in sorted(bench.facts.parts):
        p, n = bench.facts.parts[r], [x for x in bench.facts.pin_net() if x[0] == r]
        if len(n) == 2 and r in all_symbols(bench) and (re.match(r"(D|LED)\d", r) or re.search(
                r"Polarized|Diode|:LED|:D_", p.get("symbol", "").replace("Unpolarized", ""))):
            out.append(r)
    return out


def value_edit(new: str):
    def edit(copy: Copy, ref: str) -> None:
        edit_symbol(copy, ref, lambda d, s: set_prop(d, s, "Value", new))
        edit_footprint(copy, ref, lambda d, f: set_prop(d, f, "Value", new))
    return edit


def _value_op(factor: str):
    def make(bench, ref) -> dict:
        old = bench.facts.parts[ref]["value"]
        new = scaled_value(old, Decimal(factor))
        if new is None:
            raise Invalid(f"{ref}: {old!r} cannot be scaled")

        def edit(copy):
            value_edit(new)(copy, ref)
            copy.propagate()

        def check(copy):
            if abs(plain_number(new) / plain_number(old) - Decimal(factor)) > Decimal("1e-9"):
                return Witness("invalid", f"{old} -> {new} is not x{factor}")
            return lazily(lambda: design_roles(copy, ref=ref), lambda: board_changed(copy, {(ref, "Value"): new}), lambda: fresh(copy),
                          lambda: check_fields(copy, {(ref, "value"): new}))
        return {"text": f"{ref} value {old} -> {new} in every artifact", "edit": edit, "check": check, "parts": (ref,)}
    return make


for _name, _f, _cls in (("value_x10", "10", "value wrong by a decade"), ("value_div10", "0.1", "value wrong by a decade"),
                        ("value_plus20pct", "1.2", "value off by 20 %")):
    operator(_name, "design", _cls, "value", "schematic kicad", rlc)(_value_op(_f))


def _swap_targets(bench) -> list:
    refs = rlc(bench)
    v = {r: normalise_quantity(bench.facts.parts[r]["value"]).value for r in refs}      # 0.1uF and 100nF are the same value
    kind = {r: passive_kind(r, bench.facts.parts[r]) for r in refs}                     # only parts of one kind are exchanged
    return [(a, b) for i, a in enumerate(refs) for b in refs[i + 1:] if kind[a] == kind[b] and v[a] != v[b]]


@operator("value_swap", "design", "two parts exchanged", "value", "schematic kicad", _swap_targets)
def _value_swap(bench, t):
    a, b = t
    va, vb = bench.facts.parts[a]["value"], bench.facts.parts[b]["value"]

    def edit(copy):
        value_edit(vb)(copy, a)
        value_edit(va)(copy, b)
        copy.propagate()

    def check(copy):
        if plain_number(va) == plain_number(vb):
            return Witness("equivalent", f"{va} and {vb} are the same value")
        return lazily(lambda: design_roles(copy, ref=a), lambda: board_changed(copy, {(a, "Value"): vb, (b, "Value"): va}), lambda: fresh(copy),
                      lambda: check_fields(copy, {(a, "value"): vb, (b, "value"): va}))
    return {"text": f"values of {a} ({va}) and {b} ({vb}) exchanged in every artifact", "edit": edit, "check": check, "parts": t}


def _pads(f: Node) -> dict:
    return {p.value(1): p for p in f.children("pad") if p.value(1)}


def _kinds(f: Node) -> dict:
    return {n: p.value(2) for n, p in _pads(f).items()}


def _fp_targets(bench) -> list:
    doc = Doc(bench.base.read("board"))
    fps = footprints(doc)
    out = []
    for r, f in sorted(fps.items()):
        if r not in all_symbols(bench) or bench.facts.parts.get(r, {}).get("footprint") != f.value(1):
            continue
        donor = next((d for d, g in sorted(fps.items()) if g.value(1) != f.value(1) and _kinds(g) == _kinds(f) and _pads(f)
                      and bench.facts.parts.get(d, {}).get("footprint") == g.value(1)), None)
        if donor:
            out.append((r, donor))
    return out


@operator("footprint_changed", "design", "wrong footprint", "footprint", "schematic board kicad", _fp_targets)
def _footprint(bench, t):
    ref, donor = t
    base = footprints(Doc(bench.base.read("board")))
    old, new = base[ref].value(1), base[donor].value(1)

    def edit(copy):
        edit_symbol(copy, ref, lambda d, s: set_prop(d, s, "Footprint", new))
        copy.left_out = f"{LAYOUT_AGAIN} (another footprint)"
        copy.propagate(SCHEMATIC_DERIVED)

    def check(copy):
        return lazily(lambda: design_roles(copy), lambda: fresh(copy), lambda: check_fields(copy, {(ref, "footprint"): new}))
    return {"text": f"{ref} footprint {old} -> {new} in schematic, netlist and BOM", "edit": edit, "check": check, "parts": (ref,), "key": ref,
            "notes": ("the board is left out: another footprint cannot be placed without laying the board out again",)}


def _populated(bench) -> list:
    return [r for r, p in sorted(bench.facts.parts.items()) if r in all_symbols(bench) and "property:dnp" not in p
            and all(s.child("dnp") is not None and s.child("dnp").value(1) == "no" and (s.child("in_bom") is None or s.child("in_bom").value(1) == "yes")
                    for s in all_symbols(bench)[r])]


@operator("dnp_set", "design", "part wrongly marked do-not-populate", "population", "schematic kicad", _populated)
def _dnp(bench, ref):
    def edit(copy):
        edit_symbol(copy, ref, lambda d, s: d.set_text(s.child("dnp").atom(1), "yes"))

        def fn(doc, f):
            attr = f.child("attr")
            if attr is None:
                doc.insert_after(f.child("at"), " (attr dnp)")
            elif "dnp" not in [a.raw for a in attr.items if isinstance(a, Atom)]:
                doc.append_child(attr, " dnp")
        edit_footprint(copy, ref, fn)
        copy.propagate()

    def check(copy):
        now = copy.read_facts()
        d = diff_fields(bench.facts, now)
        saw(copy, str(d))
        if [(x[0], x[1]) for x in d] != [(ref, "property:dnp")] or diff_pins(bench.facts, now):
            return Witness("invalid", f"KiCad's netlist export shows {d[:3]}")
        return lazily(lambda: design_roles(copy, ref=ref), lambda: board_dnp(copy), lambda: fresh(copy),
                      lambda: Witness("valid", "KiCad's XML netlist export differs in the DNP flag of this part only"))

    def board_dnp(copy):
        if not bench.has("board"):
            return None
        fps = footprints(Doc(bench.base.read("board")))
        was = _attr(fps[ref])[1:] if ref in fps else ["dnp"]
        gone, came = board_delta(copy)
        head = f"/footprint[{ref}]/attr"
        ok = not gone and not came if "dnp" in was else came == [f"{head} {' '.join([*was, 'dnp'])}"] and gone == ([f"{head} {' '.join(was)}"] if was else [])
        return None if ok else Witness("invalid", f"the board differs in {gone[:2]} -> {came[:2]}, claimed the DNP attribute of {ref}")
    return {"text": f"{ref} marked do-not-populate in every artifact", "edit": edit, "check": check, "parts": (ref,)}


def _voltage_field(p: dict) -> str | None:
    return next((f for f in VOLTAGE_FIELDS if re.match(r"[0-9.]+ ?V\Z", p.get("field:" + f, ""))), None)


@operator("rating_lowered", "design", "voltage rating too low", "rating", "schematic kicad",
          lambda b: [r for r, p in sorted(b.facts.parts.items()) if r in all_symbols(b) and _voltage_field(p)])
def _rating(bench, ref):
    name = _voltage_field(bench.facts.parts[ref])
    old = bench.facts.parts[ref]["field:" + name]
    v = float(old.rstrip("V "))
    new = "6.3V" if v > 6.3 else f"{v / 4:g}V"

    def edit(copy):
        edit_symbol(copy, ref, lambda d, s: set_prop(d, s, name, new))
        edit_footprint(copy, ref, lambda d, f: set_prop(d, f, name, new))
        copy.propagate()

    def check(copy):
        return lazily(lambda: design_roles(copy), lambda: board_changed(copy, {(ref, name): new}), lambda: fresh(copy),
                      lambda: check_fields(copy, {(ref, "field:" + name): new}))
    return {"text": f"{ref} {name} {old} -> {new} in every artifact", "edit": edit, "check": check, "parts": (ref,)}


# connectivity

_LABELS = ("label", "global_label", "hierarchical_label")


def _items(bench, heads) -> list:
    """[(sheet path relative to the copy, index in the sheet, text)] of items that can be edited one by one."""
    out = []
    for p in bench.base.sheets():
        rel = os.path.relpath(p, bench.base_dir).replace(os.sep, "/")
        for i, n in enumerate(Doc(read_input(p)).root.children()):
            if n.head in heads:
                out.append((rel, i, n.value(1)))
    return out


def _power(bench) -> list:
    """Placed power symbols (their value is the net name)."""
    out = []
    for p in bench.base.sheets():
        rel = os.path.relpath(p, bench.base_dir).replace(os.sep, "/")
        for i, n in enumerate(Doc(read_input(p)).root.children()):
            if n.head == "symbol" and (prop(n, "Reference") or n).__class__ is Atom and prop(n, "Reference").text.startswith("#PWR"):
                out.append((rel, i, prop(n, "Value").text))
    return out


def sheet_paths(bench) -> dict:
    """Sheet file (relative to the copy) -> the sheet paths it is used under (``/``, ``/amp/``), as KiCad names nets."""
    def make():
        out: dict = {}
        todo = [(bench.base.path("schematic"), "/")]
        while todo and len(out) < MAX_FILES:
            p, here = todo.pop(0)
            rel = os.path.relpath(p, bench.base_dir).replace(os.sep, "/")
            if here in out.get(rel, []) or not os.path.exists(p) or here.count("/") > 64:
                continue
            out.setdefault(rel, []).append(here)
            for s in Doc(read_input(p)).root.children("sheet"):
                f, n = prop(s, "Sheetfile") or prop(s, "Sheet file"), prop(s, "Sheetname") or prop(s, "Sheet name")
                if f is not None and n is not None:
                    todo.append((os.path.normpath(os.path.join(os.path.dirname(p), f.text)), f"{here}{n.text}/"))
        return out
    return bench.once("sheet paths", make)


def label_nets(bench) -> dict:
    """(sheet, index) of a label or power symbol -> the nets of KiCad's netlist that its text names: a global label or power
    symbol names the net of its text, a local or hierarchical label the net of its text on its own sheet. Where another
    label gives the net its name, this finds nothing, and the mutant names no net."""
    def make():
        nets, paths, out = set(bench.facts.nets), sheet_paths(bench), {}
        for p in bench.base.sheets():
            rel = os.path.relpath(p, bench.base_dir).replace(os.sep, "/")
            for i, n in enumerate(Doc(read_input(p)).root.children()):
                power = n.head == "symbol" and prop(n, "Value") is not None and (prop(n, "Reference") or Atom(0, 0, "", None)).text.startswith("#PWR")
                text = n.value(1) if n.head in _LABELS else prop(n, "Value").text if power else None
                if text is None:
                    continue
                if n.head in ("label", "hierarchical_label"):
                    out[(rel, i)] = tuple(x for x in (f"{s}{text}" for s in paths.get(rel, ["/"])) if x in nets)
                else:
                    out[(rel, i)] = (text,) if text in nets else ()
        return out
    return bench.once("label nets", make)


def _named(bench, rel: str, i: int, other: str = "") -> dict:
    """Subjects of a change of the label (or power symbol) ``i``: the net it names, and the net of the same scope named
    ``other`` that it is renamed to."""
    def nets():
        own = label_nets(bench)[(rel, i)]
        if not other:
            return own
        names = set(bench.facts.nets)
        to = [f"{n[:len(n) - len(n.rsplit('/', 1)[-1])]}{other}" for n in own] if own else []
        return tuple(dict.fromkeys([*own, *(x for x in to if x in names)]))
    return {"nets": _quietly(nets)}


def _pins_of(bench, ref: str) -> dict:
    """Subjects of a change of one part's connections: the part, its pins and their nets."""
    pins = sorted((p, n) for p, n in _quietly(lambda: bench.facts.pin_net(), {}).items() if p[0] == ref)
    return {"parts": (ref,), "pins": tuple(f"{r}.{p}" for (r, p), _ in pins), "nets": tuple(dict.fromkeys(n for _, n in pins))}


def follow(copy: Copy, *, copper: bool = False) -> None:
    """Carry an edited schematic into everything derived from it. Where the board would have to be laid out again it is left
    out, unless the point is (``copper``) that the pads follow and the copper does not."""
    now = copy.read_facts()
    why = layout_again(copy, now)
    if copper and not why:
        raise Invalid("no copper on the nets concerned, so nothing would be left as it was")
    if why and not copper:
        copy.left_out = why
        copy.propagate(SCHEMATIC_DERIVED)
        return
    sync_board_nets(copy)
    copy.propagate()


def _sheet_edit(rel, fn, *, copper=False):
    def edit(copy):
        path = os.path.join(copy.root, rel)
        doc = Doc(read_input(path))
        fn(doc, doc.root.children())
        copy.write_file(path, doc.data())
        follow(copy, copper=copper)
    return edit


def _connected(bench, copy, *, copper=False, exact=None) -> Witness:
    """Witness of a change of connectivity: at least one pin moved and no part or field changed (``exact(now)`` may object
    to how they moved), and everything derived follows."""
    if not copy.changed_roles():
        return Witness("equivalent", "no file changed")
    now = copy.read_facts()
    pins, fields = diff_pins(bench.facts, now), diff_fields(bench.facts, now)
    if fields:
        return Witness("invalid", f"part data changed too: {fields[:2]}")
    if not pins:
        return Witness("equivalent", "KiCad's netlist export shows the same connectivity (net names may differ)")
    new, old = now.pin_net(), bench.facts.pin_net()
    went = moved_pins(bench.facts, now)
    copy.touched = tuple(sorted({r for r, _ in went}))
    saw(copy, "; ".join(f"{r}.{n}: {old.get((r, n))} -> {new.get((r, n))}" for r, n in went[:6]))
    w = exact(now) if exact is not None else None
    if w is not None:
        return w
    if bool(copy.left_out) != bool(layout_again(copy, now) and not copper):
        return Witness("invalid", "whether the board is part of this mutant does not agree with the copper on it")
    if copper and not layout_again(copy, now):
        return Witness("equivalent", "no copper on the nets concerned")
    on_board = bench.has("board") and any(r in footprints(Doc(bench.base.read("board"))) for r, _ in went)
    return lazily(lambda: design_roles(copy, required=("board",) if on_board else ()), lambda: None if copy.left_out else pads_follow(copy, now),
                  lambda: fresh(copy), lambda: Witness("valid", f"KiCad's XML netlist export shows changed connectivity of {len(went)} "
                                                       "pin(s) and no other difference" + ("; pads follow, copper does not" if copper else "")))


def _connectivity(bench, rel, i, what, fn, key, *, copper=False, subjects=None):
    """A mutation whose claim is: connectivity of at least one pin changed and no part or field did."""
    return {"text": what, "edit": _sheet_edit(rel, fn, copper=copper), "check": lambda copy: _connected(bench, copy, copper=copper), "key": key,
            "subjects": subjects or {}}


def pads_agree(copy: Copy, now: Facts) -> Witness | None:
    """KiCad's IPC-D-356 export of the edited board groups the pads that changed as the edited schematic does."""
    a, b = copy.bench.ipc, copy.export("ipc356", "board")
    ra, rb = ipc_records(a), ipc_records(b)
    changed = {(k[0], k[1]) for k in set(ra) | set(rb) if ra.get(k) != rb.get(k)}
    old, new = copy.bench.facts.pin_net(), now.pin_net()
    same14 = {p for p in set(old) | set(new) if (old.get(p) or "")[:14] == (new.get(p) or "")[:14]}
    expect = {p for p in set(old) | set(new) if old.get(p) != new.get(p)}
    # net names longer than the format's 14 characters, and pads the export leaves out, cannot be told apart here
    extra = {p for p in changed if p not in expect and p not in same14 and p in old}
    return Witness("invalid", f"board pad nets changed on {sorted(extra)[:4]} without a schematic reason") if extra else None


def _label_targets(bench):
    return _items(bench, _LABELS)


@operator("label_deleted", "design", "connection removed", "connectivity", "schematic kicad", _label_targets)
def _label_deleted(bench, t):
    rel, i, text = t
    return _connectivity(bench, rel, i, f"one label {text!r} deleted from the schematic", lambda d, c: d.delete(c[i]), f"{rel}:{text}-{i}",
                         subjects=_named(bench, rel, i))


@operator("label_renamed", "design", "connected to the wrong net", "connectivity", "schematic kicad", lambda b: [
    (rel, i, text, other) for rel, i, text in _label_targets(b) for other in sorted({x[2] for x in _label_targets(b)} - {text})[:1]])
def _label_renamed(bench, t):
    rel, i, text, other = t
    return _connectivity(bench, rel, i, f"one label {text!r} changed to {other!r}", lambda d, c: d.set_text(c[i].atom(1), other),
                         f"{rel}:{text}-{i}-to-{other}", subjects=_named(bench, rel, i, other))


@operator("power_symbol_deleted", "design", "connection removed", "connectivity", "schematic kicad", _power)
def _power_deleted(bench, t):
    rel, i, text = t
    return _connectivity(bench, rel, i, f"one power symbol {text!r} deleted from the schematic", lambda d, c: d.delete(c[i]), f"{rel}:{text}-{i}",
                         subjects=_named(bench, rel, i))


# A wire names no pin and no net by itself (only the geometry of its sheet would tell), so pin= and net= never select it.
@operator("wire_deleted", "design", "connection removed", "connectivity", "schematic kicad", lambda b: _items(b, ("wire",)))
def _wire_deleted(bench, t):
    rel, i, _ = t
    return _connectivity(bench, rel, i, f"wire {i} deleted from the schematic", lambda d, c: d.delete(c[i]), f"{rel}:{i}")


def _copper_targets(bench) -> list:
    """Labels and power symbols that could be deleted, and labels that could be renamed, on a board that has copper."""
    if not copper_nets(Doc(bench.base.read("board"))):
        return []
    names = sorted({x[2] for x in _label_targets(bench)})
    return [(rel, i, text, "") for rel, i, text in _label_targets(bench) + _power(bench)] + [
        (rel, i, text, o) for rel, i, text in _label_targets(bench) for o in [x for x in names if x != text][:1]]


@operator("copper_not_updated", "inconsistency", "copper not updated after a schematic change", "layout", "schematic board kicad",
          _copper_targets, "board")
def _copper_left(bench, t):
    rel, i, text, other = t
    what = f"label {text!r} changed to {other!r}" if other else f"label or power symbol {text!r} deleted"
    d = _connectivity(bench, rel, i, f"one {what} in the schematic, pads updated, copper left as it was", (
        lambda doc, c: doc.set_text(c[i].atom(1), other)) if other else (lambda doc, c: doc.delete(c[i])),
        f"{rel}:{text}-{i}" + (f"-to-{other}" if other else ""), copper=True, subjects=_named(bench, rel, i, other))
    return {**d, "current": True, "notes": ("an engineering change that was carried into pads and exports, but not into the tracks",)}


def turn_symbol(copy, ref):
    def fn(doc, s):
        v = numbers(s.child("at"))
        set_at(doc, s.child("at"), rot=((v[2] if len(v) > 2 else 0.0) + 180) % 360)
    edit_symbol(copy, ref, fn)


def check_exchanged(copy: Copy, ref: str) -> Witness:
    """Every pin group is the old one with the part's two pins exchanged, and nothing else differs."""
    base, now = copy.bench.facts, copy.read_facts()
    a, b = sorted(p for p in base.pin_net() if p[0] == ref)
    swap = {a: b, b: a}
    want = {frozenset(swap.get(p, p) for p in g) for g in base.nets.values()}
    if diff_fields(base, now) or set(now.nets.values()) != want:
        return Witness("invalid", f"the pins of {ref} were not simply exchanged")
    if set(base.nets.values()) == want:
        return Witness("equivalent", f"both pins of {ref} are on the same net")
    saw(copy, f"{ref}: pins {a[1]} and {b[1]} exchanged")
    return Witness("valid", "KiCad's XML netlist export shows the two pins exchanged and nothing else")


def checked_exchange(copy: Copy, ref: str) -> Witness:
    if not copy.changed_roles():
        return Witness("equivalent", "no file changed")
    now = copy.read_facts()
    if bool(copy.left_out) != bool(layout_again(copy, now)):
        return Witness("invalid", "whether the board is part of this mutant does not agree with the copper on it")
    return lazily(lambda: design_roles(copy, ref=ref), lambda: None if copy.left_out else pads_follow(copy, now), lambda: fresh(copy),
                  lambda: check_exchanged(copy, ref))


@operator("polarity_reversed", "design", "polarised part reversed", "connectivity orientation", "schematic kicad", polarised)
def _polarity(bench, ref):
    def edit(copy):
        turn_symbol(copy, ref)
        follow(copy)

    def check(copy):
        return checked_exchange(copy, ref)
    return {"text": f"{ref} (polarised) connected the other way round in every artifact", "edit": edit, "check": check, "parts": (ref,),
            "subjects": _pins_of(bench, ref)}


# one pin disconnected: where a pin connects is worked out from the drawing of its sheet

GRID = 1.27         # mm: KiCad's connection grid, the step a wire is shortened by
_ORIENT = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}     # (a, b, c, d): (a u + b v, c u + d v)
_TAGS = (*_LABELS, "netclass_flag", "directive_label")


def _pt(x: float, y: float) -> tuple:
    """A point of a sheet in units of 0.1 um, KiCad's schematic resolution, so that equal points compare equal."""
    return (round(x * 10000), round(y * 10000))


def lib_pins(doc: Doc) -> dict:
    """Symbol name -> [(unit, body style, pin number, x, y)] of the symbols embedded in a sheet, in the library's coordinates
    (y up). Unit or body style 0 is every unit or style. None for a symbol that inherits its pins (``extends``)."""
    out: dict = {}
    libs = doc.root.child("lib_symbols")
    for s in (libs.children("symbol") if libs is not None else []):
        if s.child("extends") is not None:
            out[s.value(1)] = None
            continue
        pins = []
        for u, group in [((0, 0), s), *(((int(m.group(1)), int(m.group(2))), g) for g in s.children("symbol")
                                         for m in [re.search(r"_(\d+)_(\d+)\Z", g.value(1) or "")] if m)]:
            for p in group.children("pin"):
                at, num = numbers(p.child("at")), p.child("number")
                if len(at) < 2 or num is None:
                    raise Invalid(f"a pin of the library symbol {s.value(1)} has no position or number")
                pins.append((*u, num.value(1), at[0], at[1]))
        out[s.value(1)] = pins
    return out


def place(symbol: Node, x: float, y: float) -> tuple:
    """Where a library point of a placed symbol lies on the sheet. The library's y axis points up, the sheet's down; the
    symbol is turned counter-clockwise as seen on the sheet, then mirrored as seen (``mirror x`` flips top and bottom,
    ``mirror y`` left and right), then moved to its position. Checked against KiCad's own netlist export (tests)."""
    at = numbers(symbol.child("at"))
    rot = round(at[2]) % 360 if len(at) > 2 else 0
    if len(at) < 2 or rot not in _ORIENT or (len(at) > 2 and abs(at[2] - round(at[2])) > 1e-9):
        raise Invalid(f"a symbol is placed at {at}, not at a quarter turn")
    a, b, c, d = _ORIENT[rot]
    u, v = x, -y
    u, v = a * u + b * v, c * u + d * v
    m = symbol.child("mirror")
    if m is not None and m.value(1) == "x":
        v = -v
    elif m is not None and m.value(1) == "y":
        u = -u
    elif m is not None:
        raise Invalid(f"a symbol is mirrored {m.value(1)!r}")
    return _pt(at[0] + u, at[1] + v)


def pin_points(doc: Doc) -> list:
    """[(reference, pin number, point)] of every pin of every placed symbol of one sheet, power symbols included. The
    reference is None for a symbol that stands for more than one part (a sheet used twice)."""
    lib, out = lib_pins(doc), []
    for s in doc.root.children("symbol"):
        name = (s.child("lib_name") or s.child("lib_id") or Node(0, None)).value(1)
        pins = lib.get(name)
        if pins is None:
            raise Invalid(f"the pins of {name} are not known from the schematic (not embedded, or inherited)")
        refs = {i.value(1) for p in (s.child("instances") or Node(0, None)).children("project") for x in p.children("path")
                for i in x.children("reference")}
        if not refs and prop(s, "Reference") is not None:
            refs = {prop(s, "Reference").text}
        unit = int((s.child("unit") or Node(0, None)).value(1) or 1)
        style = int((s.child("body_style") or s.child("convert") or Node(0, None)).value(1) or 1)
        out += [(next(iter(refs)) if len(refs) == 1 else None, num, place(s, x, y)) for u, b, num, x, y in pins if u in (0, unit) and b in (0, style)]
    return out


def sheet_items(doc: Doc) -> dict:
    """What can connect on one sheet besides pins: "wires" [(node, end a, end b)], and point -> nodes for "labels" (also
    directive labels), "junctions", "no_connects", "sheet_pins" and "entries" (both ends of a bus entry)."""
    out: dict = {"wires": [], "labels": {}, "junctions": {}, "no_connects": {}, "sheet_pins": {}, "entries": {}}
    for n in doc.root.children():
        if n.head == "wire":
            xy = (n.child("pts") or Node(0, None)).children("xy")
            if len(xy) != 2:
                raise Invalid("a wire that is not one straight segment")
            out["wires"].append((n, _pt(*numbers(xy[0])[:2]), _pt(*numbers(xy[1])[:2])))
        elif n.head in ("junction", "no_connect", *_TAGS):
            out["labels" if n.head in _TAGS else n.head + "s"].setdefault(_pt(*numbers(n.child("at"))[:2]), []).append(n)
        elif n.head == "sheet":
            for p in n.children("pin"):
                out["sheet_pins"].setdefault(_pt(*numbers(p.child("at"))[:2]), []).append(p)
        elif n.head == "bus_entry":
            (x, y), (dx, dy) = numbers(n.child("at"))[:2], numbers(n.child("size"))[:2]
            for p in (_pt(x, y), _pt(x + dx, y + dy)):
                out["entries"].setdefault(p, []).append(n)
    return out


def _on(p: tuple, a: tuple, b: tuple) -> bool:
    """Whether point ``p`` lies on the segment from ``a`` to ``b`` (ends included), within 0.5 um."""
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    n2 = dx * dx + dy * dy
    if not n2:
        return p == a
    t = ((px - ax) * dx + (py - ay) * dy) / n2
    return -1e-9 <= t <= 1 + 1e-9 and abs((px - ax) * dy - (py - ay) * dx) <= 5 * n2 ** 0.5


def disconnect(doc: Doc, p: tuple, name: str) -> str:
    """Edit one sheet so that the pin drawn at point ``p`` is connected to nothing: the one wire that ends there is shortened
    by one grid step away from it, or deleted if it is not longer. Refused (Invalid) where that would not leave the rest as it
    was: the pin touches another pin, a label, a sheet pin or a no-connect flag directly, a wire passes over it, several
    wires meet there, or something else connects on the piece of wire that goes. Returns what was done."""
    others = [r for r, _n, q in pin_points(doc) if q == p]
    items = sheet_items(doc)
    if len(others) > 1:
        raise Invalid(f"{name} touches another pin directly; disconnecting it would mean moving a symbol")
    for key, what in (("labels", "a label"), ("sheet_pins", "a sheet pin"), ("no_connects", "a no-connect flag"), ("entries", "a bus entry")):
        if p in items[key]:
            raise Invalid(f"{name} touches {what} directly; disconnecting it would mean moving that")
    ends = [(w, a, b) for w, a, b in items["wires"] if p in (a, b)]
    if any(_on(p, a, b) for w, a, b in items["wires"] if p not in (a, b)):
        raise Invalid(f"a wire passes over {name}")
    if not ends:
        raise Invalid(f"no wire ends at {name}, so nothing drawn connects it")
    if len(ends) > 1:
        raise Invalid(f"{len(ends)} wires meet at {name}; shortening them would separate them from each other as well")
    w, a, b = ends[0]
    q = b if a == p else a
    length = ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** 0.5 / 10000
    gone = length <= GRID + 1e-6
    to = q if gone else _pt(p[0] / 10000 + GRID * (q[0] - p[0]) / 10000 / length, p[1] / 10000 + GRID * (q[1] - p[1]) / 10000 / length)
    # whatever is drawn on the piece that goes (but at the far end of a deleted wire, where it still touches the rest)
    points = [x for _r, _n, x in pin_points(doc)] + [x for k in ("labels", "junctions", "sheet_pins", "no_connects", "entries") for x in items[k]]
    points += [x for v, c, d in items["wires"] if v is not w for x in (c, d)]
    hit = sorted({x for x in points if x != p and not (gone and x == q) and _on(x, p, to)})
    if hit:
        raise Invalid(f"something else connects within one grid step of {name} on its wire, at {[(x / 1e4, y / 1e4) for x, y in hit[:2]]}")
    if not gone and any(_on(to, c, d) for v, c, d in items["wires"] if v is not w):
        raise Invalid(f"the shortened wire would end on another wire one grid step from {name}, which would connect them")
    if gone:
        doc.delete(w)
    else:
        xy = w.child("pts").children("xy")[0 if a == p else 1]
        doc.replace(xy, f"(xy {number(to[0] / 10000)} {number(to[1] / 10000)})")
    for j in items["junctions"].get(p, []):
        doc.delete(j)
    return f"wire of length {length:g} mm {'deleted' if gone else f'shortened by {GRID} mm'}"


def _pin_targets(bench) -> list:
    """(reference, pin) of every pin on a net of at least two pins, of the parts placed once in the schematic."""
    placed = all_symbols(bench)
    return sorted((r, p) for pins in bench.facts.nets.values() if len(pins) >= 2 for r, p in pins if r in placed)


def only_pin_moved(base: Facts, now: Facts, pin: tuple) -> Witness | None:
    """KiCad's netlist shows ``pin`` on a net of its own and every other pin connected as before, apart from ``pin``."""
    ga, gb = base.groups(), now.groups()
    if gb.get(pin, frozenset({pin})) != {pin}:
        return Witness("invalid", f"{pin[0]}.{pin[1]} is still connected to {sorted(gb[pin] - {pin})[:3]}")
    bad = [x for x in sorted(set(ga) | set(gb)) if x != pin and gb.get(x, frozenset({x})) != ga.get(x, frozenset({x})) - {pin}]
    return Witness("invalid", f"other pins moved too: {bad[:4]}") if bad else None


@operator("pin_disconnected", "design", "pin left unconnected", "connectivity", "schematic kicad", _pin_targets, targeted=True)
def _pin_disconnected(bench, t):
    ref, pin = t
    net = _quietly(lambda: bench.facts.pin_net()[t], "")

    def edit(copy):
        found = [(p, doc, q) for p in copy.sheets() for doc in [Doc(read_input(p))] for r, n, q in pin_points(doc) if (r, n) == t]
        if len(found) != 1:
            raise Invalid(f"{ref}.{pin} is drawn {len(found)} times in the schematic" if found else f"{ref}.{pin} is not drawn in the schematic")
        path, doc, q = found[0]
        saw(copy, disconnect(doc, q, f"{ref}.{pin}"))
        copy.write_file(path, doc.data())
        follow(copy)

    def check(copy):
        return _connected(bench, copy, exact=lambda now: only_pin_moved(bench.facts, now, t))
    return {"text": f"pin {ref}.{pin} disconnected from {net or 'its net'} in the schematic (the wire that ends at it shortened by one grid step); "
                    "exports follow", "edit": edit, "check": check, "key": f"{ref}.{pin}", "parts": (ref,),
            "subjects": {"parts": (ref,), "pins": (f"{ref}.{pin}",), "nets": (net,) if net else ()}}


# board geometry (exports follow the board, so only checks of the geometry itself can notice)

def _placed(bench) -> list:
    """Parts in KiCad's own position export."""
    return sorted(r[0] for r in csv_rows(bench.positions)[1:] if r and r[0] in footprints(Doc(bench.base.read("board"))))


def _edges(doc: Doc) -> list:
    pts = []
    for n in doc.root.children():
        if n.head.startswith("gr_") and n.child("layer") is not None and n.child("layer").value(1) == "Edge.Cuts":
            pts += [numbers(x)[:2] for x in n.walk() if x.head in ("start", "end", "mid", "xy", "center")]
    return pts


def _off_targets(copper: bool):
    def targets(bench):
        doc = Doc(bench.base.read("board"))
        names, nets = {v: k for k, v in net_table(doc).items()}, set(copper_nets(doc))
        fps = footprints(doc)
        return [r for r in _placed(bench) if any(net_of(p, names) in nets for p in fps[r].children("pad")) == copper] if _edges(doc) else []
    return targets


def _off_op(name, category, defect, aspects, copper, where, note):
    def make(bench, ref):
        doc = Doc(bench.base.read("board"))
        x = numbers(footprints(doc)[ref].child("at"))[0]
        dx = max(p[0] for p in _edges(doc)) + 5.0 - x

        def edit(copy):
            edit_footprint(copy, ref, lambda d, f: move(d, f, dx=dx))
            copy.propagate(BOARD_DERIVED)

        def check(copy):
            return lazily(lambda: check_roles(copy, derived_of_board(copy), ("board",)), lambda: only_moved(copy, ref),
                          lambda: fresh(copy, BOARD_DERIVED), lambda: check_moved(copy, {ref: dx}))
        return {"text": f"{ref} moved {dx:.3f} mm, beyond the board edge{note}; board exports follow", "edit": edit, "check": check, "parts": (ref,),
                "current": True}
    operator(name, category, defect, aspects, "board kicad", _off_targets(copper), where)(make)


def derived_of_board(copy: Copy) -> tuple:
    return ("board", *(r for r in BOARD_DERIVED if copy.bench.has(r)))


def only_moved(copy: Copy, ref: str) -> Witness | None:
    gone, came = board_delta(copy)
    ok = len(gone) == len(came) == 1 and all(x.startswith(f"/footprint[{ref}]/at ") for x in gone + came)
    return None if ok else Witness("invalid", f"the board differs in {gone[:2]} -> {came[:2]}, claimed the position of {ref}")


# tracks cannot follow a part without laying the board out again, so on a routed net this is a mistake of its own
_off_op("part_off_board", "design", "part beyond the board edge", "position geometry", False, "design", "")
_off_op("part_off_board_routed", "inconsistency", "part beyond the board edge, copper left behind", "position geometry layout", True, "board",
        " while its tracks stay")


def check_moved(copy: Copy, dx: dict) -> Witness:
    """KiCad's own position export shows these parts displaced in x by these amounts and nothing else."""
    d = pos_change(copy)
    if d is None or {(r, c) for r, c, _, _ in d} != {(r, "PosX") for r in dx}:
        return Witness("invalid", f"KiCad's position export shows {(d or [])[:3]}")
    for r, _c, old, new in d:
        saw(copy, f"{r} x {old} -> {new}")
        if abs(float(new) - float(old) - dx[r]) > 1e-4:
            return Witness("invalid", f"{r} moved from {old} to {new}, claimed {dx[r]}")
    return Witness("valid", "KiCad's position export shows exactly the claimed displacement")


def _segments(bench) -> list:
    doc = Doc(bench.base.read("board"))
    names = {v: k for k, v in net_table(doc).items()}
    return [(i, net_of(n, names)) for i, n in enumerate(doc.root.children()) if n.head == "segment"
            and numbers(n.child("start")) != numbers(n.child("end"))]


@operator("track_deleted", "design", "copper track removed", "connectivity geometry layout", "board kicad", _segments)
def _track(bench, t):
    i, net = t

    def edit(copy):
        copy.edit_board(lambda d: d.delete(d.root.children()[i]))
        copy.propagate(BOARD_DERIVED)

    def check(copy):
        n0 = [x for x in parse_spans(copy.base_file(copy.path("board")).decode()).plain() if isinstance(x, list)]
        n1 = [x for x in parse_spans(copy.read("board").decode()).plain() if isinstance(x, list)]
        if n0[:i] + n0[i + 1:] != n1:
            return Witness("invalid", "the board differs in more than the deleted segment")
        if pos_change(copy) != []:
            return Witness("invalid", "part positions changed")
        return lazily(lambda: check_roles(copy, derived_of_board(copy), ("board",)), lambda: fresh(copy, BOARD_DERIVED),
                      lambda: Witness("valid", "the board file lacks exactly this segment and KiCad still loads it"))
    return {"text": f"one track segment of net {net!r} deleted from the board; board exports follow", "edit": edit, "check": check,
            "key": f"{i}-{net}", "notes": ("a segment can be redundant: the witness shows that copper is missing, not that the net is open",),
            "subjects": {"nets": (net,) if net else ()}}


# ---- inconsistencies: one artifact disagrees

def _single(role: str, edit, check, **kw) -> dict:
    """A mutation of one artifact, whose witness first requires that nothing else changed."""
    def whole(copy):
        return lazily(lambda: check_roles(copy, (role,), (role,)), lambda: check(copy))
    return {"edit": edit, "check": whole, **kw}


@operator("netlist_stale", "inconsistency", "netlist not exported again", "freshness value", "schematic netlist kicad", rlc, "schematic")
def _stale(bench, ref):
    new = scaled_value(bench.facts.parts[ref]["value"], Decimal(10))
    return _single("schematic", lambda c: edit_symbol(c, ref, lambda d, s: set_prop(d, s, "Value", new)),
                   lambda c: check_fields(c, {(ref, "value"): new}), parts=(ref,),
                   text=f"{ref} value changed to {new} in the schematic only; nothing was exported again")


@operator("schematic_net_stale", "inconsistency", "netlist not exported again", "freshness connectivity", "schematic netlist kicad",
          _label_targets, "schematic")
def _stale_net(bench, t):
    rel, i, text = t

    def edit(copy):
        path = os.path.join(copy.root, rel)
        doc = Doc(read_input(path))
        doc.delete(doc.root.children()[i])
        copy.write_file(path, doc.data())

    def check(copy):
        now = copy.read_facts()
        pins = diff_pins(bench.facts, now)
        if diff_fields(bench.facts, now):
            return Witness("invalid", "part data changed too")
        saw(copy, f"pins affected: {pins[:4]}")
        return Witness("valid", "KiCad's XML netlist export shows changed connectivity") if pins else Witness("equivalent", "same connectivity")
    return _single("schematic", edit, check, key=f"{rel}:{text}-{i}", text=f"one label {text!r} deleted in the schematic only; nothing was exported again",
                   subjects=_named(bench, rel, i))


def _table(bench, role) -> Table:
    return Table(bench.base.read(role))


def _rows(bench, role) -> list:
    t = _table(bench, role)
    return [] if t.ref is None else [t.refs(i)[0] for i in range(1, len(t.rows)) if t.refs(i)]


def _table_edit(role, fn):
    def edit(copy):
        t = Table(copy.read(role))
        fn(t)
        copy.write(role, t.data())
    return edit


def _cells(role, expect):
    """Witness: the csv module sees exactly ``expect`` changed cells, all in the stated column."""
    def check(copy):
        d = csv_cell_diff(copy.base_file(copy.path(role)), copy.read(role))
        if not d:
            return Witness("invalid", "rows were added or removed") if d is None else Witness("equivalent", "no cell changed")
        for x in d[:4]:
            saw(copy, f"row {x[0]}: {x[2]!r} -> {x[3]!r}")
        ok = expect(d)
        return Witness("valid" if ok else "invalid", "the csv module sees exactly the claimed cells changed" if ok else f"cells changed: {d[:3]}")
    return check


def _bom_op(name, defect, aspects, column, new, when=lambda t, row: True):
    def targets(bench):
        t = _table(bench, "bom")
        c = getattr(t, column)
        if t.ref is None or c is None:
            return []
        return [r for r in _rows(bench, "bom") if when(t, t.row_of(r)) and new(t.cell(t.row_of(r), c)) not in (None, t.cell(t.row_of(r), c))]

    def make(bench, ref):
        t0 = _table(bench, "bom")
        row, c = t0.row_of(ref), getattr(t0, column)
        old, want = t0.cell(row, c), new(t0.cell(row, c))
        return _single("bom", _table_edit("bom", lambda t: t.set(row, c, want)),
                       _cells("bom", lambda d: d == [(row, c, old, want)]), parts=tuple(t0.refs(row)),
                       text=f"BOM row of {', '.join(t0.refs(row))}: {t0.rows[0][c]} {old!r} -> {want!r}")
    operator(name, "inconsistency", defect, aspects, "bom", targets, "bom")(make)


def _is_dnp(text: str) -> bool:
    return text.strip().lower() in ("dnp", "yes", "1", "true", "x")


_bom_op("bom_value", "BOM disagrees with the design", "value", "value", lambda v: scaled_value(v, Decimal(10)) or (v + "X" if v else None))
_bom_op("bom_quantity", "BOM disagrees with the design", "population", "qty", lambda v: str(int(v) + 1) if v.strip().isdigit() else None)
_bom_op("bom_dnp_populated", "do-not-populate part listed for assembly", "population", "dnp", lambda v: "" if _is_dnp(v) else None)
_bom_op("bom_mpn", "BOM disagrees with the design", "value", "mpn", lambda v: v[:-1] + ("X" if v[-1] != "X" else "Y") if v else None)
_bom_op("bom_footprint", "BOM disagrees with the design", "footprint", "footprint", lambda v: v + "_HandSolder" if v else None)


def _row_op(role, name, defect, text, edit, count):
    def make(bench, ref):
        t0 = _table(bench, role)
        row = t0.row_of(ref)

        def check(copy):
            a, b = csv_rows(copy.base_file(copy.path(role))), csv_rows(copy.read(role))
            gone, came = Counter(map(tuple, a)) - Counter(map(tuple, b)), Counter(map(tuple, b)) - Counter(map(tuple, a))
            saw(copy, f"rows removed: {sorted(gone)[:1]}, added: {sorted(came)[:1]}")
            ok = (sum(gone.values()), sum(came.values())) == count
            return Witness("valid" if ok else "invalid", "the csv module sees exactly this row added or removed" if ok else "more rows differ")
        return _single(role, _table_edit(role, lambda t: edit(t, row)), check, parts=tuple(t0.refs(row)), text=text(", ".join(t0.refs(row))))
    operator(name, "inconsistency", defect, "population", role, lambda b: _rows(b, role), role)(make)


_row_op("bom", "bom_row_missing", "BOM disagrees with the design", lambda r: f"BOM row of {r} removed", lambda t, i: t.drop(i), (1, 0))
_row_op("placement", "placement_row_missing", "placement file disagrees with the board", lambda r: f"placement row of {r} removed",
        lambda t, i: t.drop(i), (1, 0))


@operator("placement_row_extra", "inconsistency", "placement file disagrees with the board", "population", "placement",
          lambda b: ["R901"] if _rows(b, "placement") and "R901" not in _rows(b, "placement") else [], "placement")
def _pos_extra(bench, ref):
    def fn(t):
        cells = list(t.rows[1])
        cells[t.ref] = ref
        t.add(1, cells)

    def check(copy):
        a, b = csv_rows(copy.base_file(copy.path("placement"))), csv_rows(copy.read("placement"))
        return Witness("valid", "exactly one row was added") if b[:-1] == a and len(b) == len(a) + 1 else Witness("invalid", "other rows changed")
    return _single("placement", _table_edit("placement", fn), check, text=f"placement row of {ref}, which the board does not have, added", parts=(ref,))


def _pos_cols(bench, *cols) -> list:
    t = _table(bench, "placement")
    return _rows(bench, "placement") if all(getattr(t, c) is not None for c in ("ref", *cols)) else []


def _num(text: str) -> float:
    return float(re.match(r"[+-]?[0-9.]+", text.strip()).group(0))


def _pos_op(name, defect, aspects, column, new, text):
    def make(bench, ref):
        t0 = _table(bench, "placement")
        row, c = t0.row_of(ref), getattr(t0, column)
        old = t0.cell(row, c)
        want = new(old)
        return _single("placement", _table_edit("placement", lambda t: t.set(row, c, want)),
                       _cells("placement", lambda d: d == [(row, c, old, want)]), parts=(ref,), text=f"placement row of {ref}: {text} ({old} -> {want})")
    operator(name, "inconsistency", defect, aspects, "placement", lambda b: _pos_cols(b, column), "placement")(make)


_pos_op("placement_shift", "placement position wrong", "position", "x", lambda v: f"{_num(v) + 1.0:.6f}", "shifted by 1 mm")
_pos_op("placement_shift_small", "placement position wrong", "position", "x", lambda v: f"{_num(v) + 0.25:.6f}", "shifted by 0.25 mm")
_pos_op("placement_rot90", "placement rotation wrong", "orientation", "rot", lambda v: f"{(_num(v) + 90) % 360:.6f}", "rotated by 90 degrees")
_pos_op("placement_rot180", "placement rotation wrong", "orientation", "rot", lambda v: f"{(_num(v) + 180) % 360:.6f}", "rotated by 180 degrees")
_pos_op("placement_side", "placement side wrong", "position", "side",
        lambda v: {"top": "bottom", "bottom": "top", "T": "B", "B": "T", "Top": "Bottom", "Bottom": "Top"}.get(v, v + "?"), "on the other side")


def _pos_all(name, defect, text, fx, fy):
    def make(bench, _t):
        def fn(t):
            for i in range(1, len(t.rows)):
                t.set(i, t.x, f"{fx(_num(t.cell(i, t.x))):.6f}")
                t.set(i, t.y, f"{fy(_num(t.cell(i, t.y))):.6f}")

        def check(copy):
            t = _table(bench, "placement")
            d = csv_cell_diff(copy.base_file(copy.path("placement")), copy.read("placement"))
            ok = d and {j for _, j, _, _ in d} == {t.x, t.y} and all(
                abs((fx if j == t.x else fy)(_num(a)) - _num(b)) < 1e-5 for _, j, a, b in d) and {i for i, *_ in d} == set(range(1, len(t.rows)))
            saw(copy, f"{len(d or [])} coordinates changed")
            return Witness("valid" if ok else "invalid", "the csv module sees every coordinate changed as claimed, and no other cell" if ok else "other cells changed")
        return _single("placement", _table_edit("placement", fn), check, text=text, parts=tuple(_rows(bench, "placement")))
    operator(name, "inconsistency", defect, "position", "placement", lambda b: ["all"] if _pos_cols(b, "x", "y") else [], "placement")(make)


_pos_all("placement_inch", "placement unit mix-up", "all placement coordinates written in inches", lambda x: x / 25.4, lambda y: y / 25.4)
_pos_all("placement_origin", "placement origin shifted", "all placement coordinates shifted by (+10, +5) mm", lambda x: x + 10, lambda y: y + 5)


def _anchor_targets(bench) -> list:
    """Parts whose placement row differs from the footprint anchor although the others agree (body centre reported)."""
    t = _table(bench, "placement")
    if None in (t.ref, t.x, t.y):
        return []
    fps = footprints(Doc(bench.base.read("board")))
    off = {}
    for i in range(1, len(t.rows)):
        r = t.refs(i)[0] if t.refs(i) else None
        if r in fps:
            x, y = numbers(fps[r].child("at"))[:2]
            off[r] = (round(_num(t.cell(i, t.x)) - x, 3), round(_num(t.cell(i, t.y)) + y, 3))
    if not off:
        return []
    common = Counter(off.values()).most_common(1)[0][0]
    return [(r, common[0], common[1]) for r, o in sorted(off.items()) if abs(o[0] - common[0]) + abs(o[1] - common[1]) > 0.05]


@operator("placement_anchor", "inconsistency", "placement at the anchor instead of the body centre", "position", "placement board",
          _anchor_targets, "placement")
def _pos_anchor(bench, t):
    ref, ox, oy = t
    x, y = numbers(footprints(Doc(bench.base.read("board")))[ref].child("at"))[:2]

    def fn(tab):
        i = tab.row_of(ref)
        tab.set(i, tab.x, f"{x + ox:.6f}")
        tab.set(i, tab.y, f"{-y + oy:.6f}")

    def expect(d):
        tab = _table(bench, "placement")
        return {i for i, *_ in d} == {tab.row_of(ref)} and {j for _, j, _, _ in d} <= {tab.x, tab.y}
    return _single("placement", _table_edit("placement", fn), _cells("placement", expect), key=ref, parts=(ref,),
                   text=f"placement row of {ref} gives the footprint anchor instead of the body centre")


def board_index(bench) -> dict:
    """The unmutated board, read once: "footprints" reference -> footprint (lib:name), "pad nets" (reference, pad) -> net,
    "nets" every net name it has. Empty without a board."""
    def make():
        out: dict = {"footprints": {}, "pad nets": {}, "nets": set()}
        if not bench.has("board"):
            return out
        doc = Doc(bench.base.read("board"))
        names = {v: k for k, v in net_table(doc).items()}
        out["nets"] |= set(names.values()) | set(copper_nets(doc))
        for ref, f in footprints(doc).items():
            out["footprints"][ref] = f.value(1) or ""
            for p in f.children("pad"):
                if p.value(1):
                    out["pad nets"].setdefault((ref, p.value(1)), net_of(p, names))
        out["nets"] |= set(out["pad nets"].values())
        out["nets"].discard("")
        return out
    return bench.once("board index", make)


def _pad_targets(bench) -> list:
    doc = Doc(bench.base.read("board"))
    fps = footprints(doc)
    nets = sorted({p.child("net").items[-1].text for f in fps.values() for p in f.children("pad")
                   if p.child("net") is not None and isinstance(p.child("net").items[-1], Atom)} - {""})
    out = []
    for r, f in sorted(fps.items()):
        for n, p in sorted(_pads(f).items()):
            if [q.value(1) for q in f.children("pad")].count(n) == 1 and p.child("net") is not None:
                cur = p.child("net").items[-1].text
                new = next((x for x in nets if x[:14] != cur[:14] and not x.startswith("unconnected-")), None)
                if new:
                    out.append((r, n, new))
    return out


@operator("board_pad_net", "inconsistency", "board pad on the wrong net", "connectivity layout freshness", "board kicad", _pad_targets, "board")
def _pad_net(bench, t):
    ref, num, new = t

    def check(copy):
        a, b = ipc_records(bench.ipc), ipc_records(copy.export("ipc356", "board"))
        d = [(k, a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
        saw(copy, str([(k[0], k[1], x, y) for k, x, y in d][:2]))
        ok = len(d) == 1 and d[0][0][:2] == (ref[:6], num[:4]) and d[0][2] == new[:14].strip()
        return Witness("valid" if ok else "invalid", "KiCad's IPC-D-356 export shows exactly this pad on the other net" if ok else f"IPC-D-356 shows {d[:2]}")
    def nets():
        was = board_index(bench)["pad nets"][(ref, num)]
        return tuple(dict.fromkeys(x for x in (was, new) if x))
    return _single("board", lambda c: c.edit_board(lambda d: set_net(d, _pads(footprints(d)[ref])[num], new, net_table(d))), check, key=f"{ref}.{num}",
                   parts=(ref,), text=f"board pad {ref}.{num} put on net {new!r} on the board only",
                   subjects={"parts": (ref,), "pads": (f"{ref}.{num}",), "nets": _quietly(nets, (new,))})


@operator("board_part_moved", "inconsistency", "board changed after export", "freshness position geometry layout", "board kicad", _placed, "board")
def _moved(bench, ref):
    return _single("board", lambda c: edit_footprint(c, ref, lambda d, f: move(d, f, dx=2.0)), lambda c: check_moved(c, {ref: 2.0}),
                   parts=(ref,), text=f"{ref} moved by 2 mm on the board; nothing was exported again")


@operator("board_part_rotated", "inconsistency", "board changed after export", "freshness orientation geometry layout", "board kicad", _placed, "board")
def _rotated(bench, ref):
    def check(copy):
        d = pos_change(copy) or []
        saw(copy, str(d[:2]))
        rot = [x for x in d if x[1] == "Rot"]
        ok = len(rot) == 1 and rot[0][0] == ref and {x[0] for x in d} == {ref} and (float(rot[0][3]) - float(rot[0][2]) - 180) % 360 < 1e-6
        return Witness("valid" if ok else "invalid", "KiCad's position export shows exactly this rotation" if ok else f"position export: {d[:3]}")
    return _single("board", lambda c: edit_footprint(c, ref, lambda d, f: move(d, f, drot=180.0)), check, parts=(ref,),
                   text=f"{ref} rotated by 180 degrees on the board; nothing was exported again")


# fabrication files

_PLOT = re.compile(r"(Cu|Mask|Edge_Cuts|Paste|SilkS|Silkscreen)\.\w+\Z")


def _files(bench, role, rx) -> list:
    d = bench.base.path(role)
    return [f for f in _tree(d) if re.search(rx, f)] if os.path.isdir(d) else []


def _plots(bench) -> list:
    return [f for f in _files(bench, "gerbers", r"-[A-Za-z0-9_]+\.(g\w+|gbr)\Z") if _PLOT.search(f)]


def _coppers(bench) -> list:
    return [f for f in _plots(bench) if re.search(r"Cu\.\w+\Z", f)]


def _changed_only(role, name, judge):
    """Witness: in the role's directory only ``name`` differs, and ``judge(old, new)`` (new is None when deleted) holds."""
    def check(copy):
        a, b = _listing(copy.base_file_path(copy.path(role))), _listing(copy.path(role))
        diff = [n for n in sorted(set(a) | set(b)) if a.get(n) != b.get(n)]
        if not diff:
            return Witness("equivalent", "no file differs")
        if diff != [name]:
            return Witness("invalid", f"files that differ: {diff[:4]}")
        why = judge(a[name], b.get(name))
        return Witness("invalid", why) if why else Witness("valid", "exactly this file differs, as claimed (raw text)")
    return check


def _file_op(op, defect, aspects, where, targets, text, new, judge):
    def make(bench, name):
        role = _drill_role(bench) if where == "drill" else where

        def edit(copy):
            path = os.path.join(copy.path(role), name)
            out = new(read_input(path))
            if out is None:
                copy.remove_file(path)
            else:
                copy.write_file(path, out)

        def check(copy):
            return first(check_roles(copy, (role, "gerbers", "drill")), _changed_only(role, name, judge)(copy))
        return {"edit": edit, "check": check, "text": text(name), "where": role}
    operator(op, "inconsistency", defect, aspects, "" if where == "drill" else where, targets, where)(make)


_file_op("gerber_layer_missing", "fabrication file missing", "files", "gerbers", _plots, lambda n: f"fabrication file {n} deleted",
         lambda d: None, lambda a, b: "" if b is None else "the file still exists")
_file_op("gerber_truncated", "fabrication file truncated", "files", "gerbers", _plots, lambda n: f"fabrication file {n} cut off in the middle",
         lambda d: d[:len(d) // 2], lambda a, b: "" if b and a.startswith(b) and b"M02" in a and b"M02" not in b else "not a truncated Gerber file")


def _drill_role(bench) -> str:
    return "drill" if bench.has("drill") else "gerbers"


def _drills(bench) -> list:
    """Drill files that contain holes, from the drill directory or among the Gerber files."""
    if not bench.has(_drill_role(bench)):
        return []
    d = bench.base.path(_drill_role(bench))
    return [f for f in _files(bench, _drill_role(bench), r"\.drl\Z") if re.search(rb"(?m)^X", read_input(os.path.join(d, f)))]


def _holes(data: bytes) -> list:
    return re.findall(rb"(?m)^X([-0-9.]+)Y([-0-9.]+)", data)


_file_op("drill_missing", "fabrication file missing", "files", "drill", _drills, lambda n: f"drill file {n} deleted", lambda d: None,
         lambda a, b: "" if b is None else "the file still exists")
_file_op("drill_units", "drill units wrong", "geometry files", "drill", _drills, lambda n: f"drill file {n} declares inches, coordinates still in mm",
         lambda d: re.sub(rb"(?m)^METRIC", b"INCH", d.replace(b"/ metric /", b"/ inch /")),
         lambda a, b: "" if b and _holes(a) == _holes(b) and b"\nMETRIC" in a and b"\nMETRIC" not in b and b"\nINCH" in b else "the units were not changed")
_file_op("drill_zeros", "drill number format wrong", "geometry files", "drill", _drills,
         lambda n: f"drill file {n} has its decimal points removed (x1000 without a format change)",
         lambda d: re.sub(rb"(?m)^X([-0-9.]+)Y([-0-9.]+)", lambda m: b"X%dY%d" % tuple(round(float(x) * 1000) for x in m.groups()), d),
         lambda a, b: "" if b and _holes(a) != _holes(b) and len(_holes(a)) == len(_holes(b)) and not any(b"." in x for h in _holes(b) for x in h)
         else "the coordinates were not changed")


@operator("gerbers_old_revision", "inconsistency", "fabrication files from another board revision", "freshness geometry files",
          "gerbers board kicad", lambda b: _placed(b) if _coppers(b) else [], "gerbers")
def _old_gerbers(bench, ref):
    def edit(copy):
        board = copy.read("board")
        edit_footprint(copy, ref, lambda d, f: move(d, f, dx=2.0))
        roles = ("gerbers", "drill") if bench.has("drill") else ("gerbers",)
        copy.propagate(roles)
        copy.write("board", board)

    def check(copy):
        changed = []
        for n in _coppers(bench):
            a = read_input(os.path.join(bench.base.path("gerbers"), n))
            minus, plus = line_diff(a, read_input(os.path.join(copy.path("gerbers"), n)))
            if minus or plus:
                changed.append(f"{n}: {len(minus)} lines")
        saw(copy, "; ".join(changed))
        ok = changed and pos_change(copy) == []
        return first(check_roles(copy, ("gerbers", "drill"), ("gerbers",)), Witness(
            "valid" if ok else "invalid", "copper layers differ and KiCad's position export of the board does not" if ok else "copper layers are unchanged"))
    return {"text": f"fabrication files exported from a board revision where {ref} is 2 mm away", "edit": edit, "check": check, "parts": (ref,)}


# ---- controls: nothing that matters changes

@operator("control_none", "control_clean", "no change", "", "", lambda b: ["none"], "none")
def _nothing(bench, _t):
    return {"text": "no change at all; every engine is executed again", "edit": None,
            "check": lambda c: Witness("invalid", "files changed") if c.changed_files() else Witness("valid", "the copy is byte-identical")}


@operator("control_reexport", "control_clean", "exports made again", "", "kicad", lambda b: [r for r in DERIVED if b.has(r)], "none")
def _reexport(bench, role):
    def files(copy):
        p = copy.path(role)
        return [os.path.join(p, f) for f in _tree(p)] if os.path.isdir(p) else [p]

    def edit(copy):
        copy.propagate((role,))
        for f in files(copy):
            d = read_input(f)
            copy.write_file(f, _STAMP.sub(lambda m: b"2031-02-03" + m.group(0)[10:11] + b"04:05:06" + m.group(0)[19:], d))

    def check(copy):
        bad = [f for f in files(copy) if re.sub(_STAMP, b"", read_input(f)) != re.sub(_STAMP, b"", copy.base_file(f))]
        if bad:
            return Witness("invalid", f"more than dates differ in {os.path.basename(bad[0])}")
        return Witness("valid", "only dates differ") if copy.changed_files() else Witness("equivalent", "the export carries no date")
    return {"text": f"{role} exported again at another time", "edit": edit, "check": check}


@operator("control_bom_order", "control_clean", "BOM layout", "", "bom", lambda b: ["bom"] if len(_rows(b, "bom")) > 1 else [], "none")
def _bom_order(bench, _t):
    def fn(t):
        t.lines[1:] = t.lines[:0:-1]
    return _single("bom", _table_edit("bom", fn), lambda c: Witness("valid", "same rows in another order") if Counter(
        map(tuple, csv_rows(c.base_file(c.path("bom"))))) == Counter(map(tuple, csv_rows(c.read("bom")))) else Witness("invalid", "rows differ"),
        text="BOM rows in reverse order")


@operator("control_bom_quoting", "control_clean", "BOM layout", "", "bom", lambda b: ["bom"] if _rows(b, "bom") else [], "none")
def _bom_quoting(bench, _t):
    def edit(copy):
        rows, t = csv_rows(copy.read("bom")), Table(copy.read("bom"))
        buf = io.StringIO()
        all_quoted = all(x for q in t._quoted for x in q)
        csv.writer(buf, delimiter=t.sep, quoting=csv.QUOTE_MINIMAL if all_quoted else csv.QUOTE_ALL, lineterminator=t.eol).writerows(rows)
        copy.write("bom", buf.getvalue().encode())
    return _single("bom", edit, lambda c: Witness("valid", "same cells, other quoting") if csv_rows(
        c.base_file(c.path("bom"))) == csv_rows(c.read("bom")) else Witness("invalid", "cells differ"), text="BOM written with other quoting")


@operator("control_netlist_layout", "control_clean", "file layout", "", "netlist", lambda b: ["netlist"], "none")
def _net_layout(bench, _t):
    def flat(x) -> str:
        return "(" + " ".join(flat(i) if isinstance(i, list) else i for i in x) + ")"

    def edit(copy):
        copy.write("netlist", (flat(parse_spans(copy.read("netlist").decode()).plain()) + "\n").encode())
    return _single("netlist", edit, lambda c: Witness("valid", "same tokens, other white space") if [x for x in re.findall(
        r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+', c.read("netlist").decode())] == re.findall(r'"(?:\\.|[^"\\])*"|[()]|[^\s()"]+', c.base_file(
            c.path("netlist")).decode()) else Witness("invalid", "tokens differ"), text="netlist written on one line")


def _trailing(role):
    def make(bench, _t):
        def check(copy):
            if copy.read(role) != copy.base_file(copy.path(role)) + b"\n":
                return Witness("invalid", "more than a newline differs")
            return Witness("valid", "only a newline at the end of the file differs")
        return _single(role, lambda c: c.write(role, c.read(role) + b"\n"), check, text=f"newline appended to the {role} file")
    operator(f"control_{role}_newline", "control_clean", "file layout", "", role, lambda b: [role], "none")(make)


_trailing("schematic")
_trailing("board")


def _respell(text: str) -> str | None:
    """Another spelling of the same value: 4.7k <-> 4k7, 10k -> 10.0k."""
    q = normalise_quantity(text)
    if q is None or q.value == 0:
        return None
    if q.is_infix:
        return format_quantity(q.value, None, prefix=q.prefix, unit_text=q.unit_text)
    m = re.match(r"([0-9]+)\.([0-9]+)([pnukMG])\Z", text)
    if m:
        return m.group(1) + m.group(3) + m.group(2)
    m = re.match(r"([0-9]+)( ?[pnuµmkMG]?[A-Za-zΩ]*)\Z", text)
    return f"{m.group(1)}.0{m.group(2)}" if m else None


@operator("control_value_spelling", "control_equivalent", "same value spelled differently", "", "schematic kicad",
          lambda b: [r for r in rlc(b) if _respell(b.facts.parts[r]["value"])], "none")
def _spelling(bench, ref):
    old = bench.facts.parts[ref]["value"]
    new = _respell(old)

    def edit(copy):
        value_edit(new)(copy, ref)
        copy.propagate()

    def check(copy):
        if plain_number(old) != plain_number(new):
            return Witness("invalid", f"{old} and {new} are different numbers")
        return lazily(lambda: design_roles(copy, ref=ref), lambda: board_changed(copy, {(ref, "Value"): new}), lambda: fresh(copy),
                      lambda: check_fields(copy, {(ref, "value"): new}))
    return {"text": f"{ref} value written {new} instead of {old} in every artifact", "edit": edit, "check": check, "parts": (ref,)}


def _rename_targets(bench) -> list:
    names = {x[2] for x in _label_targets(bench)}
    return sorted(n for n in names if n not in {x[2] for x in _power(bench)} and re.match(r"[A-Za-z][A-Za-z0-9_]*\Z", n))


@operator("control_net_renamed", "control_equivalent", "net renamed", "", "schematic kicad", _rename_targets, "none")
def _net_renamed(bench, name):
    new = name + "_R"

    def edit(copy):
        def fn(doc):
            for n in doc.root.walk():
                if n.head in _LABELS and n.value(1) == name or n.head == "pin" and n.parent is not None and n.parent.head == "sheet" and n.value(1) == name:
                    doc.set_text(n.atom(1), new)
        copy.edit_sheets(fn)
        sync_board_nets(copy)
        copy.propagate()

    def check(copy):
        now = copy.read_facts()
        if diff_fields(bench.facts, now) or diff_pins(bench.facts, now):
            return Witness("invalid", "more than a net name changed")
        gone, came = sorted(set(bench.facts.nets) - set(now.nets)), sorted(set(now.nets) - set(bench.facts.nets))
        saw(copy, f"{gone} -> {came}")
        if not gone:
            return Witness("equivalent", "no net name changed")
        return lazily(lambda: design_roles(copy), lambda: pads_follow(copy, now), lambda: fresh(copy), lambda: Witness(
            "valid", "KiCad's XML netlist export shows the same connectivity under another net name"))
    nets = _quietly(lambda: tuple(sorted(n for n in bench.facts.nets if n == name or n.endswith("/" + name))))
    return {"text": f"net {name} renamed to {new} in every artifact", "edit": edit, "check": check, "subjects": {"nets": nets}}


def _symmetric(bench) -> list:
    """Resistors whose two nets carry no copper yet, so exchanging the pins changes nothing physical."""
    nets = set(copper_nets(Doc(bench.base.read("board")))) if bench.has("board") else set()
    pn = bench.facts.pin_net()
    return [r for r in rlc(bench) if passive_kind(r, bench.facts.parts[r]) == "R" and not ({pn.get(p) for p in pn if p[0] == r} & nets)
            and len([p for p in pn if p[0] == r]) == 2]


@operator("control_r_pins", "control_equivalent", "symmetric part turned round", "", "schematic kicad", _symmetric, "none")
def _r_pins(bench, ref):
    def edit(copy):
        turn_symbol(copy, ref)
        sync_board_nets(copy)
        copy.propagate()

    def check(copy):
        return checked_exchange(copy, ref)
    return {"text": f"pins of resistor {ref} exchanged in every artifact", "edit": edit, "check": check, "parts": (ref,),
            "notes": ("electrically the same; a pin-specific specification will object",), "subjects": _pins_of(bench, ref)}


# ---- infrastructure: defects of the verification itself

def leaves(obj, path=()) -> list:
    """[(path, scalar)] of nested YAML data, in file order."""
    if isinstance(obj, dict):
        return [x for k, v in obj.items() for x in leaves(v, (*path, k))]
    if isinstance(obj, list):
        return [x for i, v in enumerate(obj) for x in leaves(v, (*path, i))]
    return [(path, obj)]


def put(obj, path, value) -> None:
    for k in path[:-1]:
        obj = obj[k]
    obj[path[-1]] = value


def edit_yaml(copy: Copy, path: str, fn) -> None:
    """Rewrite a YAML file as JSON text (which is YAML) after ``fn(data)``; comments are lost, data is not."""
    obj = load_yaml(path, "file")
    fn(obj)
    copy.write_file(path, (json.dumps(obj, indent=1, ensure_ascii=True) + "\n").encode())


def yaml_leaf_diff(a: bytes, b: bytes) -> list:
    """[(path, old, new)] read with PyYAML's BaseLoader (not the strict loader the engines use)."""
    import yaml

    def flat(data):
        null = {"": None, "~": None, "null": None, "Null": None, "NULL": None, "True": "true", "TRUE": "true", "False": "false", "FALSE": "false"}
        return {p: null.get(v, v) if isinstance(v, str) else v for p, v in leaves(yaml.load(data, Loader=yaml.BaseLoader)) if v not in ({}, [])}
    x, y = flat(a), flat(b)
    return [(p, x.get(p), y.get(p)) for p in sorted(set(x) | set(y), key=str) if x.get(p) != y.get(p)]


_QTY = re.compile(r"([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)( ?[^0-9].*)?\Z")


def _scaled_limit(text, fn) -> str | None:
    m = _QTY.match(str(text)) if not isinstance(text, (dict, list, bool, type(None))) else None
    if not m:
        return None
    new = f"{fn(float(m.group(1))):.12g}{m.group(2) or ''}"
    return new if new != str(text) else None


def _intent(bench) -> dict:
    return load_yaml(bench.base.project.intent_path, "intent") if bench.project.intent_path else {}


def _limits(bench) -> list:
    """(requirement index, id, path, is upper limit) of the numeric limits of every requirement."""
    out = []
    for i, r in enumerate(_intent(bench).get("requirements") or []):
        for p, v in leaves({k: x for k, x in r.items() if k not in ("id", "kind", "text", "source", "scenario")}):
            key = str(p[-1] if isinstance(p[-1], str) else p[0]).lower()
            kind = "max" if re.match(r"max|upper|tol|.*_max\Z|.*tolerance", key) else "min" if re.match(r"min|lower|.*_min\Z", key) else None
            if kind and _scaled_limit(v, lambda x: x + 1):
                out.append((i, str(r["id"]), p, kind))
    return out


def _intent_op(name, defect, targets, text, change, aspects="intent", requirement=lambda b, t: t[1]):
    """One leaf of the intent file changed. ``change(old, target, bench)`` gives the new value."""
    def make(bench, t):
        path = t[0] if isinstance(t[0], tuple) else ("requirements", t[0], *t[2])
        old = _intent(bench)
        for k in path:
            old = old[k]
        new = change(old, t, bench)
        if new is None:
            raise Invalid(f"{path}: {old!r} cannot be changed")

        def edit(copy):
            edit_yaml(copy, copy.project.intent_path, lambda o: put(o, path, new))
            copy.reload()

        def check(copy):
            d = yaml_leaf_diff(copy.base_file(copy.project.intent_path), read_input(copy.project.intent_path))
            saw(copy, str([(".".join(map(str, p)), a, b) for p, a, b in d][:2]))
            ok = [(p, b) for p, _, b in d] == [(path, new)]
            return first(check_roles(copy, ("intent",), ("intent",)), Witness("valid" if ok else "invalid", "exactly this entry of the intent file differs"
                                                                              if ok else f"entries that differ: {d[:3]}"))
        return {"edit": edit, "check": check, "key": ".".join(map(str, path)), "text": f"{text}: {'.'.join(map(str, path))} {old!r} -> {new!r}",
                "requirement": requirement(bench, t), "scenario": str(path[1]) if path[0] == "scenarios" and len(path) > 1 else None}
    operator(name, "infrastructure", defect, aspects, "intent", targets, "intent")(make)


_intent_op("limit_relaxed", "requirement limit relaxed", _limits, "limit relaxed",
           lambda old, t, b: _scaled_limit(old, lambda v: (v + 9 * abs(v) if t[3] == "max" else v - 9 * abs(v)) or (1.0 if t[3] == "max" else -1.0)))
_intent_op("limit_unit", "requirement limit in the wrong unit", lambda b: [t for t in _limits(b) if _scaled_limit(_leaf(b, t), lambda v: v * 1000)],
           "limit off by a factor of 1000", lambda old, t, b: _scaled_limit(old, lambda v: v * 1000 if (v > 0) == (t[3] == "max") else v / 1000))


def _leaf(bench, t):
    obj = _intent(bench)["requirements"][t[0]]
    for k in t[2]:
        obj = obj[k]
    return obj


def _stimuli(bench) -> list:
    """Numeric entries of scenario sources and loads."""
    out = []
    for p, v in leaves({"scenarios": _intent(bench).get("scenarios") or {}}):
        if len(p) > 3 and re.search(r"source|stimul|suppl|excit|drive|input|load", "/".join(map(str, p[2:-1])), re.I) and _scaled_limit(v, lambda x: x * 0.5):
            if not re.search(r"pin|node|net|from|to\Z|pos|neg|series|impedance", str(p[-1]), re.I):
                out.append((p, None))
    return out


_intent_op("stimulus_value", "wrong stimulus", _stimuli, "source value halved", lambda old, t, b: _scaled_limit(old, lambda v: v * 0.5))


def _probes(bench) -> list:
    """Requirement and scenario entries that name a pin (REF.PIN) or a net of the design."""
    pn = bench.facts.pin_net()
    pins = {f"{r}.{p}" for r, p in pn}
    nets = {n.lstrip("/") for n in bench.facts.nets}
    it = _intent(bench)
    out = []
    for i, r in enumerate(it.get("requirements") or []):
        for p, v in leaves({k: x for k, x in r.items() if k not in ("id", "kind", "text", "source", "scenario")}):
            if isinstance(v, str) and (v in pins or v in nets or _wrapped(v, nets)):
                out.append((("requirements", i, *p), str(r["id"])))
    for p, v in leaves({"scenarios": it.get("scenarios") or {}}):
        if any("probe" in str(k) for k in p) and isinstance(v, str) and (v in pins or v in nets):
            out.append((p, None))
    return out


def _wrapped(v: str, nets) -> str | None:
    """The net inside a ``V(net)`` expression."""
    m = re.fullmatch(r"[vV]\(([^(),]+)\)", v)
    return m.group(1) if m and m.group(1) in nets else None


def _other_probe(old: str, t, bench) -> str | None:
    pn = {f"{r}.{p}": n for (r, p), n in bench.facts.pin_net().items()}
    nets = sorted(n.lstrip("/") for n in bench.facts.nets if not n.startswith("unconnected-"))
    if old in pn:
        same = [x for x in sorted(pn) if x.split(".")[0] == old.split(".")[0]] + sorted(pn)
        return next((x for x in same if pn[x] != pn[old]), None)
    inner = _wrapped(old, nets)
    new = next((n for n in nets if n != (inner or old)), None)
    return None if new is None else old.replace(inner, new) if inner else new


_intent_op("probe_moved", "wrong probe", _probes, "probe moved to another net", _other_probe)
_intent_op("binding_value", "model bound to a different part value", lambda b: [(p, None) for p, v in leaves(
    {k: _intent(b).get(k) or {} for k in ("models", "components")}) if p and p[-1] == "expect_value" and isinstance(v, str)],
    "model binding for another part value", lambda old, t, b: scaled_value(old, Decimal(10)) or old + "X", "intent evidence")


@operator("requirement_deleted", "infrastructure", "requirement deleted", "intent", "intent",
          lambda b: [str(r["id"]) for r in _intent(b).get("requirements") or []], "intent")
def _req_deleted(bench, rid):
    def edit(copy):
        edit_yaml(copy, copy.project.intent_path, lambda o: o.update(requirements=[r for r in o["requirements"] if r["id"] != rid]))
        copy.reload()

    def check(copy):
        a, b = load_yaml(copy.base_file_path(copy.project.intent_path), "intent"), load_yaml(copy.project.intent_path, "intent")
        ok = [r for r in a["requirements"] if r["id"] != rid] == b["requirements"] and len(a["requirements"]) == len(b["requirements"]) + 1 and (
            {k: v for k, v in a.items() if k != "requirements"} == {k: v for k, v in b.items() if k != "requirements"})
        return Witness("valid", "the intent file lacks exactly this requirement") if ok else Witness("invalid", "more than one requirement differs")
    return _single("intent", edit, check, text=f"requirement {rid} deleted from the intent file", requirement=rid)


def _spec_targets(bench) -> list:
    parts = (load_yaml(bench.base.path("spec"), "spec") or {}).get("parts") or {}
    return [r for r in rlc(bench) if isinstance(parts.get(r), dict) and parts[r].get("value") is not None]


@operator("spec_follows_fault", "infrastructure", "specification copied from the faulty design", "intent value", "spec schematic kicad",
          _spec_targets, "spec")
def _spec_follows(bench, ref):
    """The common-mode case: a wrong value, and a specification and model bindings that were made to agree with it."""
    old = bench.facts.parts[ref]["value"]
    new = scaled_value(old, Decimal(10))
    base = next(o for o in OPERATORS if o.name == "value_x10").build(bench, ref)

    def edit(copy):
        base.edit(copy)
        edit_yaml(copy, copy.path("spec"), lambda o: o["parts"][ref].update(value=new))
        if copy.project.intent_path:
            hits = [p for p, v in leaves(load_yaml(copy.project.intent_path, "intent")) if p and p[-1] == "expect_value" and ref in p and v == old]
            if hits:
                edit_yaml(copy, copy.project.intent_path, lambda o: [put(o, p, new) for p in hits])
                copy.reload()

    def check(copy):
        d = yaml_leaf_diff(copy.base_file(copy.path("spec")), copy.read("spec"))
        if [(p, b) for p, _, b in d] != [(("parts", ref, "value"), new)]:
            return Witness("invalid", f"specification entries that differ: {d[:3]}")
        return lazily(lambda: design_roles(copy, "spec", "intent", ref=ref, required=("spec",)), lambda: intent_agrees(copy),
                      lambda: board_changed(copy, {(ref, "Value"): new}), lambda: fresh(copy), lambda: check_fields(copy, {(ref, "value"): new}))

    def intent_agrees(copy):
        p = copy.project.intent_path
        d = yaml_leaf_diff(copy.base_file(p), read_input(p)) if p else []
        bad = [x for x in d if x[0][-1] != "expect_value" or ref not in x[0] or x[1:] != (old, new)]
        return Witness("invalid", f"intent entries that differ: {bad[:3]}") if bad else None
    return {"text": f"{ref} value {old} -> {new} in every artifact, and the specification agrees", "edit": edit, "check": check, "parts": (ref,),
            "based_on": base, "current": True}


@operator("evidence_old_revision", "infrastructure", "evidence of an earlier design revision", "evidence freshness", "",
          lambda b: [r for r in (*DERIVED, "board", "schematic") if b.has(r)], "evidence")
def _old_evidence(bench, role):
    def edit(copy):
        p = copy.path(role)
        if os.path.isdir(p):
            p = os.path.join(p, _tree(p)[0])
        copy.write_file(p, read_input(p) + b"\n")
    return {"text": f"the report of the unmutated project is presented for a project whose {role} has changed since", "edit": edit,
            "check": lambda c: check_roles(c, (role, "drill"), ()) or Witness("valid", "the file differs from the one the report describes"),
            "status_only": True}


WRAPPER = r'''# Stand-in for a tool that misbehaves and still exits with 0. Version queries go to the real program.
#
# It may change exactly one file: the one named after -o / --output / -r, and only if that file lies in the directory the
# campaign made for it (OWNED). It never lists or walks a directory. Anything it is not sure about is refused (exit 97).
import json, os, stat, subprocess, sys
REAL, MODE, OWNED, HOME = %r, %r, %r, %r
args = sys.argv[1:]
if len(args) == 1 and args[0] in ("version", "-v", "--version", "-version"):
    raise SystemExit(subprocess.call([REAL, *args], cwd=OWNED))

def note(name):
    with open(os.path.join(HOME, name), "a") as fh:
        fh.write("x")

def refuse(why):
    note("refused.log")
    sys.stderr.write("stand-in refused: " + why + "\n")
    raise SystemExit(97)

def owned(path):
    return os.path.realpath(path) == path and path.startswith(OWNED + os.sep)

if not os.path.isabs(OWNED) or os.path.realpath(OWNED) != OWNED or not os.path.isfile(os.path.join(OWNED, ".circuitique-campaign")):
    refuse("the campaign directory is not a directory of this campaign")
cwd = os.path.realpath(os.getcwd())
given = [i + 1 for i, a in enumerate(args[:-1]) if a in ("-o", "--output", "-r")]
if len(given) != 1:
    refuse("not exactly one output option")
arg = args[given[0]]
is_dir = arg.endswith("/")
out = os.path.normpath(arg if os.path.isabs(arg) else os.path.join(cwd, arg))
out = os.path.join(os.path.realpath(os.path.dirname(out)), os.path.basename(out))
if not owned(out) or os.path.islink(out):
    refuse("the output is outside the campaign directory or a symbolic link")
if MODE == "none":
    note("calls.log")
elif MODE == "hollow":
    note("calls.log")
    if not is_dir:
        body = json.dumps({"sheets": [], "violations": [], "unconnected_items": [], "schematic_parity": []}) if out.endswith(".json") else ""
        with os.fdopen(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w") as fh:
            st = os.fstat(fh.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                refuse("the output is not a file of its own")
            fh.truncate(0)
            fh.write(body)
elif MODE == "truncated":
    # the real tool runs in the campaign directory, so relative names of input files are made absolute first
    real = list(args)
    real[given[0]] = out + ("/" if is_dir else "")
    for i, a in enumerate(args):
        if i not in given and not a.startswith("-") and not os.path.isabs(a) and owned(os.path.join(cwd, a)) and os.path.isfile(os.path.join(cwd, a)):
            real[i] = os.path.join(cwd, a)
    if os.path.exists(out) and not is_dir and (not os.path.isfile(out) or os.stat(out).st_nlink != 1):
        refuse("the output is not a file of its own")
    r = subprocess.run([REAL, *real], stdout=subprocess.PIPE, stdin=sys.stdin, cwd=OWNED)
    if not is_dir and os.path.exists(out):
        fd = os.open(out, os.O_RDWR | os.O_NOFOLLOW)
        st = os.fstat(fd)
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and owned(out):
            os.ftruncate(fd, st.st_size // 2)
            note("calls.log")
        os.close(fd)
    sys.stdout.buffer.write(r.stdout[:len(r.stdout) // 2])
raise SystemExit(0)
'''
TOOLS = {"ngspice": "CIRCUITIQUE_NGSPICE", "kicad-cli": kicad_cli.ENV_VAR}
MARKER = ".circuitique-campaign"


def owned_directory(parent: str) -> str:
    "A new, empty, marked directory inside ``parent``: the only place a stand-in may change a file."
    d = os.path.realpath(tempfile.mkdtemp(prefix="owned-", dir=parent))
    with open(os.path.join(d, MARKER), "x", encoding="ascii") as fh:
        fh.write("only stand-in tools of this campaign write here")
    return d


def make_wrapper(directory: str, real: str, mode: str, owned: str) -> tuple:
    "(executable, log of damaging calls) of a misbehaving stand-in for ``real`` that may only change files in ``owned``."
    if not os.path.isabs(owned) or os.path.realpath(owned) != owned or not os.path.isfile(os.path.join(owned, MARKER)):
        raise Invalid(f"{owned} is not a directory made by owned_directory")
    directory = os.path.realpath(directory)
    os.makedirs(directory)       # must be new
    script, exe = os.path.join(directory, "wrapper.py"), os.path.join(directory, "tool")
    with open(script, "x", encoding="utf-8") as fh:
        fh.write(WRAPPER % (os.path.abspath(real), mode, owned, directory))
    with open(exe, "x", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nexec "{sys.executable}" -I -B "{script}" "$@"\n')
    os.chmod(exe, os.stat(exe).st_mode | stat.S_IXUSR)
    return exe, os.path.join(directory, "calls.log")


def _tool_op(name, tool, mode, defect, text):
    def targets(bench):
        real = bench.tools.get(tool)
        if not real:
            raise Unavailable(f"{tool} is not available")
        if os.name != "posix" and mode != "missing":
            raise Unavailable("stand-in executables are made for POSIX systems only")
        return [tool]

    def make(bench, _t):
        real = bench.tools[tool]

        def env(directory, owned):
            if mode == "missing":
                return {TOOLS[tool]: os.path.join(directory, "no-such-tool")}
            return {TOOLS[tool]: make_wrapper(directory, real, mode, owned)[0]}
        return {"text": text, "edit": None, "env": env, "tool": tool,
                "check": lambda c: Witness("invalid", "files changed") if c.changed_files() else Witness(
                    "valid", "the project is byte-identical; only the tool differs"), "notes": (mode,)}
    operator(name, "infrastructure", defect, "evidence", "", targets, "tool")(make)


for _tool in ("ngspice", "kicad-cli"):
    _n = _tool.replace("-", "_")
    _tool_op(f"{_n}_missing", _tool, "missing", "tool missing", f"{_tool} is not installed")
    _tool_op(f"{_n}_no_data", _tool, "none", "tool exits 0 without output", f"{_tool} exits with 0 and writes nothing")
    _tool_op(f"{_n}_truncated", _tool, "truncated", "tool output truncated", f"every output file and text of {_tool} is cut in half (output directories are left alone); exit code 0")
_tool_op("kicad_cli_empty_report", "kicad-cli", "hollow", "tool report empty", "kicad-cli exits with 0 and writes well-formed reports without content")


# ---- generation

@dataclass
class Plan:
    """The mutations of one campaign and everything that could not be made, with the reason."""

    bench: Bench
    mutations: list = field(default_factory=list)
    inapplicable: list = field(default_factory=list)     # {operator, reason}
    unavailable: list = field(default_factory=list)      # {operator, reason}
    sampled: list = field(default_factory=list)          # {operator, made, targets}
    recipes: dict = field(default_factory=dict)          # role -> how consistent mutants make it, or why they cannot
    selected: list = field(default_factory=list)         # with a selection: {operator, targets, matched, made, excluded, failed}
    unmatched: list = field(default_factory=list)        # with a selection: {operator, reason} of operators that made no mutant
    unused: list = field(default_factory=list)           # with a selection: {selector, reason} of values no mutant was made for
    matched: list = field(default_factory=list, repr=False)     # with a selection: every mutant it matched, before the limit


def _stream(seed: int, name: str) -> Rng:
    """A generator of its own per operator, so adding an operator does not change the targets of the others."""
    return Rng(int.from_bytes(hashlib.sha256(f"circuitique-coverage:{int(seed)}:{name}".encode()).digest()[:8], "big"))


def design_names(bench: Bench) -> dict:
    """What the project has, by selector key, for checking a selection before anything runs, and "footprints of": reference
    -> its footprints (schematic and board). Parts, pins and nets come from KiCad's netlist of the schematic (from the
    project's netlist file where kicad-cli is missing); parts, pads, nets and footprints also from the board; parts also from
    the tables."""
    def make():
        out: dict = {k: set() for k in ("part", "pin", "net", "footprint", "pad", "artifact", "requirement", "scenario", "operator", "category")}
        fps: dict = {}

        def add(ref, fp):
            if fp:
                fps.setdefault(ref, set()).add(fp)
        facts = _quietly(lambda: bench.facts, None)
        if facts is not None:
            out["part"] |= set(facts.parts)
            out["pin"] |= {f"{r}.{p}" for pins in facts.nets.values() for r, p in pins}
            out["net"] |= set(facts.nets)
            for r, f in facts.parts.items():
                add(r, f.get("footprint"))
        elif bench.has("netlist"):
            from ..netlist import load_netlist
            d = _quietly(lambda: load_netlist(bench.base.path("netlist")), None)
            if d is not None:
                out["part"] |= set(d.parts)
                out["pin"] |= {f"{r}.{p}" for r, p in d.pins}
                out["net"] |= {n for n in d.pins.values() if n}
                for r, part in d.parts.items():
                    add(r, part.footprint)
        b = _quietly(lambda: board_index(bench), None) or {"footprints": {}, "pad nets": {}, "nets": set()}
        for r, fp in b["footprints"].items():
            out["part"].add(r)
            add(r, fp)
        out["pad"] |= {f"{r}.{p}" for r, p in b["pad nets"]}
        out["net"] |= b["nets"]
        for role in ("bom", "placement", "kicad_pos"):
            t = _quietly(lambda: Table(bench.base.read(role)), None) if bench.has(role) else None
            if t is not None and t.ref is not None:
                out["part"] |= {r for i in range(1, len(t.rows)) for r in t.refs(i)}
        out["footprint"] = {f for v in fps.values() for f in v}
        p = bench.project
        out["artifact"] = {"design", "evidence", "tool", *p.artifacts, *(["intent"] if p.intent_path else [])} & set(ARTIFACTS)
        out["requirement"] = {r.id for r in p.intent.requirements}
        out["scenario"] = set(p.intent.scenarios)
        out["operator"] = {o.name for o in OPERATORS}
        out["category"] = set(CATEGORIES)
        out["net"].discard("")
        return {**{k: frozenset(v) for k, v in out.items()}, "footprints of": {r: tuple(sorted(v)) for r, v in fps.items()}}
    return bench.once("names", make)


def plan(bench: Bench, *, seed: int = 0, cap: int = 4, categories=None, operators=None, selection=None) -> Plan:
    """The mutations. Without a selection (``selection`` None, or one that only names engines) exactly the targets chosen by
    ``seed`` and ``cap`` from every operator's list; operators made only for a selection are left out, unless ``operators``
    names them. With one, every target of an operator that may be selected is made, those whose subjects match are kept, and
    ``cap`` applies to them with the same seeded choice."""
    out, ids = Plan(bench), set()
    problems = bench.prime()
    out.recipes = {**bench.how, **problems}
    chosen = selection is not None and selection.selects
    fps = design_names(bench)["footprints of"] if chosen else {}

    def drop(name: str, reason: str) -> None:
        if chosen:
            out.unmatched.append({"operator": name, "reason": reason})
    for op in OPERATORS:
        if categories and op.category not in categories or operators and op.name not in operators:
            drop(op.name, "not among the operators or categories of this campaign")
            continue
        if op.targeted and not chosen and not (operators and op.name in operators):
            continue      # an untargeted campaign is what it always was
        why = selection.excludes(op.name, op.category, op.targeted and not (operators and op.name in operators)) if chosen else ""
        if why:
            drop(op.name, why)
            continue
        missing = [r for r in op.needs if r not in ("kicad", "intent") and not bench.has(r)]
        if "intent" in op.needs and not bench.project.intent_path:
            missing.append("intent file")
        if missing:
            out.inapplicable.append({"operator": op.name, "reason": f"the project names no {', '.join(missing)}"})
            drop(op.name, out.inapplicable[-1]["reason"])
            continue
        if "kicad" in op.needs and bench.exe is None:
            out.unavailable.append({"operator": op.name, "reason": "kicad-cli is not available"})
            drop(op.name, out.unavailable[-1]["reason"])
            continue
        try:
            targets = op.targets(bench)
        except Unavailable as e:
            out.unavailable.append({"operator": op.name, "reason": str(e)})
            drop(op.name, out.unavailable[-1]["reason"])
            continue
        except (Invalid, LoadError, ValueError, IndexError) as e:
            out.unavailable.append({"operator": op.name, "reason": f"the targets could not be read: {e}"[:300]})
            drop(op.name, out.unavailable[-1]["reason"])
            continue
        if not targets:
            out.inapplicable.append({"operator": op.name, "reason": "the project has no target for it"})
            drop(op.name, out.inapplicable[-1]["reason"])
            continue
        if chosen:
            _select(out, op, targets, ids, selection, fps.get, seed, cap, op.targeted and not (operators and op.name in operators))
            continue
        picked = targets
        if cap and len(targets) > cap:
            picked = [targets[i] for i in sorted(_stream(seed, op.name).sample(range(len(targets)), cap))]
        out.sampled.append({"operator": op.name, "made": len(picked), "targets": len(targets)})
        for t in picked:
            try:
                m = op.build(bench, t)
                if m.id in ids:
                    raise Invalid("the same change as another target")
                ids.add(m.id)
                out.mutations.append(m)
            except (Invalid, Unavailable, ValueError) as e:
                out.inapplicable.append({"operator": op.name, "reason": f"{t}: {e}"[:300]})
    if chosen:
        out.unused = unused_values(selection, out, lambda r: fps.get(r, ()), cap)
    return out


def unused_values(selection, out: Plan, footprints, cap: int) -> list:
    """Values of part, pin, net, footprint and pad selectors that no mutant was made for, with the reason: a value can name
    something the project has and still be changed by none of the selected operators, or only by mutants the limit left out."""
    made, rows, done = {m.id for m in out.mutations}, [], set()
    for c in (c for k in selection.clauses for c in k if c.key in CONFIRMED):
        for v in c.values:
            if (c.key, v) in done:
                continue
            done.add((c.key, v))
            one = Condition(c.key, (v,))
            hit = [m for m in out.matched if holds(one, m, footprints)
                   and any(x.key == c.key and v in x.values for i in m.selected or () for x in selection.clauses[i])]
            if not any(m.id in made for m in hit):
                rows.append({"selector": one.text, "reason": f"the limit of {cap} per operator left out the {len(hit)} mutant(s) that change it"
                             if hit else "no selected operator changes it"})
    return rows


def _select(out: Plan, op: Operator, targets: list, ids: set, selection, footprints, seed: int, cap: int, targeted: bool) -> None:
    """Every target of one operator is made; those the selection matches are kept, at most ``cap`` of them (seeded)."""
    built, failed = [], 0
    for t in targets:
        try:
            m = op.build(out.bench, t)
        except (Invalid, Unavailable, ValueError) as e:
            out.inapplicable.append({"operator": op.name, "reason": f"{t}: {e}"[:300]})
            failed += 1
            continue
        m.selected = selection.matches(m, lambda r: footprints(r, ()), targeted)
        if m.selected:
            built.append(m)
    out.matched += built
    picked = built
    if cap and len(built) > cap:
        picked = [built[i] for i in sorted(_stream(seed, op.name).sample(range(len(built)), cap))]
    made = 0
    for m in picked:
        if m.id in ids:
            out.inapplicable.append({"operator": op.name, "reason": f"{m.id}: the same change as another target"})
            continue
        ids.add(m.id)
        out.mutations.append(m)
        made += 1
    out.sampled.append({"operator": op.name, "made": made, "targets": len(targets)})
    out.selected.append({"operator": op.name, "targets": len(targets), "matched": len(built), "made": made,
                         "excluded": len(targets) - len(built) - failed, "failed": failed})
    if not made:
        out.unmatched.append({"operator": op.name, "reason": f"none of its {len(targets)} target(s) matches the selection"
                              + (f" ({failed} could not be made)" if failed else "") if not built else "its matching targets repeat other mutants"})


def confirmed_subjects(copy: Copy) -> dict:
    """What the independent readings show changed in this copy, as subjects: parts and pins (with the nets they left and
    joined, and nets renamed) from KiCad's netlist of the schematic, parts and pads (with their nets) and copper nets from the
    board file, references of the rows that differ in the tables. For confirming that a targeted mutant changed what it was
    selected for; its witness made the exports already."""
    out: dict = {k: set() for k in SUBJECTS}
    bench, roles = copy.bench, set(copy.changed_roles())
    if "schematic" in roles and bench.exe is not None:
        base, now = bench.facts, copy.read_facts()
        out["parts"] |= {r for r, *_ in diff_fields(base, now)}
        old, new = base.pin_net(), now.pin_net()
        for r, p in moved_pins(base, now):
            out["parts"].add(r)
            out["pins"].add(f"{r}.{p}")
            out["nets"] |= {n for n in (old.get((r, p)), new.get((r, p))) if n}
        out["nets"] |= set(base.nets) ^ set(now.nets)
    if "board" in roles and bench.has("board"):
        a, b = Doc(copy.base_file(copy.path("board"))), Doc(copy.read("board"))
        fa, fb = footprints(a), footprints(b)
        na, nb = ({v: k for k, v in net_table(d).items()} for d in (a, b))
        for r in set(fa) | set(fb):
            if r not in fa or r not in fb or a.span(fa[r]) != b.span(fb[r]):
                out["parts"].add(r)
            pa = {p.value(1): net_of(p, na) for p in fa[r].children("pad")} if r in fa else {}
            pb = {p.value(1): net_of(p, nb) for p in fb[r].children("pad")} if r in fb else {}
            for num in set(pa) | set(pb):
                if pa.get(num) != pb.get(num):
                    out["pads"].add(f"{r}.{num}")
                    out["nets"] |= {x for x in (pa.get(num), pb.get(num)) if x}
        ca, cb = copper_nets(a), copper_nets(b)
        out["nets"] |= {n for n in set(ca) | set(cb) if ca.get(n) != cb.get(n)}
    for role in ("bom", "placement", "kicad_pos"):
        if role in roles:
            t = Table(copy.base_file(copy.path(role)))
            ra, rb = Counter(map(tuple, csv_rows(copy.base_file(copy.path(role))))), Counter(map(tuple, csv_rows(copy.read(role))))
            if t.ref is not None:
                out["parts"] |= {r for row in (ra - rb) + (rb - ra) if t.ref < len(row) for r in split_refs(row[t.ref])}
    return {k: sorted(v) for k, v in out.items()}


def generate(project: Project, *, workdir: str, seed: int = 0, cap: int = 4, categories=None, operators=None, tools=None,
             timeout: float = 120.0, skip=(), cancel: threading.Event | None = None, selection=None) -> Plan:
    """The mutations of ``project``. ``workdir`` is a scratch directory the caller owns; ``cap`` limits the targets per
    operator (0: no limit), chosen by ``seed``. ``tools`` maps external tool names to the executables in use. A
    ``selection`` (see selection.py) is checked against what the project has before anything is made."""
    bench = Bench(project, workdir, timeout=timeout, skip=skip, cancel=cancel)
    bench.tools = dict(tools or {})
    bench.tools.setdefault("kicad-cli", bench.exe)
    try:
        if selection is not None and selection.selects:
            selection.validate(design_names(bench))
        return plan(bench, seed=seed, cap=cap, categories=categories, operators=operators, selection=selection)
    except Interrupted as e:      # nothing has been judged yet, so there is nothing to report but this
        raise LoadError(f"the unmutated project could not be read before the first mutant: {e}; raise --timeout or try again when the "
                        "machine is less busy") from e
