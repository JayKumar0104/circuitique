"""Fabrication files (Gerber X2, Excellon, job file, IPC-D-356) against the actual board and netlist."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
import os
import re

from ...model import LoadError, read_input, strip_net
from .board_geometry import BoardGeometry, build_outline
from .common import EPS, Check, Incomplete, Unreadable, choice, keys, length, texts
from .excellon import read_excellon
from .copper import check_copper, check_openings, erased, flash_differs
from .geometry import bbox
from .gerber import read_gerber
from .shapes import SLIP, outline_gap

CHECKS = ("layers", "set", "job", "pads", "mask", "paste", "drill", "outline", "ipc356")
DEFAULT_CHECKS = ("layers", "set", "job", "pads", "mask", "paste", "drill", "outline")
PLOT_EXT = (".gbr", ".ger", ".gtl", ".gbl", ".gto", ".gbo", ".gts", ".gbs", ".gtp", ".gbp", ".gko", ".pho", ".art")
DRILL_EXT = (".drl", ".xln", ".nc", ".exc", ".drd")
KEYS = ("checks", "layers", "drill", "width", "height", "tolerance", "job_file", "creation_spread")
_INNER = re.compile(r"(?:g|gm)([0-9]{1,2})\Z")
MAX_FILES = 500


@dataclass
class FabConfig:
    origin: object = None
    tolerance: float | None = None
    y_axis: str = "up"


def parse_fab_config(v, where: str) -> FabConfig:
    from .placement import parse_origin
    d = keys(v, where, ("origin", "tolerance", "source"))
    f = FabConfig(parse_origin(d.get("origin"), f"{where}: origin"))
    if d.get("tolerance") is not None:
        f.tolerance = length(d["tolerance"], f"{where}: tolerance", minimum=0)
    return f


def validate_params(params: dict, where: str) -> None:
    keys(params, where, KEYS)
    if params.get("checks") is not None:
        texts(params["checks"], f"{where}: checks", CHECKS)
    if params.get("layers") is not None:
        for n in texts(params["layers"], f"{where}: layers"):
            layer_function(n, f"{where}: layers")
    if params.get("drill") is not None:
        texts(params["drill"], f"{where}: drill", ("plated", "nonplated"))
    for k in ("width", "height", "tolerance"):
        if params.get(k) is not None:
            length(params[k], f"{where}: {k}", minimum=0)
    given = [k for k in ("width", "height", "tolerance") if params.get(k) is not None]
    if given and len(given) != 3:
        raise LoadError(f"{where}: width, height and tolerance go together")
    if params.get("job_file") is not None:
        choice(params["job_file"], f"{where}: job_file", ("required", "optional"))
    if params.get("creation_spread") is not None:
        _seconds(params["creation_spread"], f"{where}: creation_spread")


def _seconds(v, where: str) -> float:
    from ..quantity import parse
    return parse(v, where, "s")


# ---- layers by X2 file function

_KIND = {"SolderMask": "mask", "Soldermask": "mask", "SolderPaste": "paste", "Paste": "paste", "Legend": "legend", "Profile": "profile",
         "Copper": "copper"}
_SIDE = {"Top": "F", "Bot": "B"}
_SUFFIX = {"mask": "Mask", "paste": "Paste", "legend": "SilkS"}


def layer_function(name: str, where: str = "layers") -> str:
    """Checks a KiCad layer name stated in the intent."""
    if name not in ("Edge.Cuts",) and not re.match(r"(?:[FB]\.(?:Cu|Mask|Paste|SilkS)|In[1-9][0-9]?\.Cu)\Z", name):
        raise LoadError(f"{where}: {name!r} is not a layer this check knows (F.Cu, In1.Cu, B.Cu, F.Mask, F.Paste, F.SilkS, Edge.Cuts ...)")
    return name


def layer_of(function: str, n_copper: int | None) -> str | None:
    """KiCad layer name of an X2 file function; None for other functions (drill maps, assembly drawings, ...)."""
    p = [x.strip() for x in function.split(",")]
    kind = _KIND.get(p[0])
    if kind == "profile":
        return "Edge.Cuts"
    if kind == "copper" and len(p) >= 3 and re.match(r"L[0-9]{1,2}\Z", p[1]):
        n = int(p[1][1:])
        return "F.Cu" if p[2] == "Top" and n == 1 else "B.Cu" if p[2] == "Bot" and n > 1 else f"In{n - 1}.Cu" if p[2] == "Inr" and n > 1 else None
    if kind in _SUFFIX and len(p) >= 2 and p[1] in _SIDE:
        return f"{_SIDE[p[1]]}.{_SUFFIX[kind]}"
    return None


_BY_EXT = {".gtl": "F.Cu", ".gbl": "B.Cu", ".gts": "F.Mask", ".gbs": "B.Mask", ".gtp": "F.Paste", ".gbp": "B.Paste", ".gto": "F.SilkS",
           ".gbo": "B.SilkS", ".gko": "Edge.Cuts", ".gm1": "Edge.Cuts"}
_BY_NAME = (("F_Cu", "F.Cu"), ("B_Cu", "B.Cu"), ("F_Mask", "F.Mask"), ("B_Mask", "B.Mask"), ("F_Paste", "F.Paste"), ("B_Paste", "B.Paste"),
            ("F_Silkscreen", "F.SilkS"), ("B_Silkscreen", "B.SilkS"), ("F_SilkS", "F.SilkS"), ("B_SilkS", "B.SilkS"),
            ("Edge_Cuts", "Edge.Cuts"))


def layer_by_name(path: str) -> set:
    """Layers a file name suggests (KiCad suffix and Protel extension)."""
    stem, ext = os.path.splitext(os.path.basename(path))
    out = {layer for tail, layer in _BY_NAME if stem.endswith(tail)}
    m = re.search(r"In([1-9][0-9]?)_Cu\Z", stem)
    if m:
        out.add(f"In{m.group(1)}.Cu")
    if ext.lower() in _BY_EXT:
        out.add(_BY_EXT[ext.lower()])
    return out


# ---- reading the directory

@dataclass
class Files:
    gerbers: dict = field(default_factory=dict)      # relative name -> Gerber
    drills: dict = field(default_factory=dict)       # relative name -> Drill
    jobs: dict = field(default_factory=dict)         # relative name -> parsed JSON
    damaged: dict = field(default_factory=dict)      # relative name -> (message, incomplete?)
    claims: dict = field(default_factory=dict)       # relative name of an unreadable file -> the file function it states
    ignored: list = field(default_factory=list)

    def layers(self) -> dict:
        out: dict = {}
        for n, g in self.gerbers.items():
            layer = layer_of(g.function, None)
            if layer:
                out.setdefault(layer, []).append(n)
        return out


def _kind(name: str, data: bytes) -> str | None:
    ext = os.path.splitext(name)[1].lower()
    head = data[:4096].lstrip()
    if ext == ".gbrjob":
        return "job"
    if head.startswith(b"M48"):
        return "drill"
    if head.startswith((b"%", b"G04")) and b"*" in head:
        return "gerber"
    if ext in DRILL_EXT:
        return "drill"
    if ext in PLOT_EXT or re.match(r"\.(?:gm|g|gp)[0-9]{1,2}\Z", ext):
        return "gerber"
    return None


def load_files(paths) -> Files:
    """Read every Gerber, Excellon and job file below the given directories or files. A damaged file is kept as such."""
    out = Files()
    seen = set()
    todo = []
    for root in paths:
        if os.path.isdir(root):
            for base, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                todo += [(os.path.join(base, f), os.path.relpath(os.path.join(base, f), root).replace(os.sep, "/"))
                         for f in sorted(files) if not f.startswith(".")]
        else:
            todo.append((root, os.path.basename(root)))
    if len(todo) > MAX_FILES:
        raise Unreadable(f"more than {MAX_FILES} fabrication files")
    for full, name in todo:
        real = os.path.realpath(full)
        if real in seen:
            continue
        seen.add(real)
        if name in out.gerbers or name in out.drills or name in out.jobs or name in out.damaged:
            name = full
        data = read_input(full)
        kind = _kind(name, data)
        try:
            if kind == "gerber":
                out.gerbers[name] = read_gerber(data, name)
            elif kind == "drill":
                out.drills[name] = read_excellon(data, name)
            elif kind == "job":
                obj = json.loads(data.decode("utf-8"))
                if not isinstance(obj, dict):
                    raise Incomplete(f"{name}: not a job file")
                out.jobs[name] = obj
            else:
                out.ignored.append(name)
        except Unreadable as e:
            m = re.search(rb"TF\.FileFunction,([^*\r\n]{1,80})", data)
            out.claims[name] = m.group(1).decode("utf-8", "replace") if m else ""
            out.damaged[name] = (str(e), isinstance(e, Incomplete))
        except (ValueError, RecursionError) as e:
            out.damaged[name] = (f"{name}: not a readable job file ({e})", True)
    return out


# ---- the checks

@dataclass
class Fab:
    c: Check
    cfg: FabConfig
    files: Files
    geo: BoardGeometry | None
    nets: dict | None                 # (ref, pin) -> net name
    ipc: list | None
    origin: tuple | None = None
    ipc_error: str | None = None
    ipc_incomplete: bool = False
    board_error: str | None = None

    def unread(self, layer: str | None = None, drill: str | None = None) -> list:
        """Files that are there but not interpreted, and may well be what is looked for. A damaged file is not one of them."""
        out = []
        for n, (_, incomplete) in self.files.damaged.items():
            claim = self.files.claims.get(n, "")
            is_drill = os.path.splitext(n)[1].lower() in DRILL_EXT or claim.split(",")[0] in ("Plated", "NonPlated", "MixedPlating")
            if incomplete:
                continue
            if layer and not is_drill and (layer_of(claim, None) == layer or (not layer_of(claim, None) and (layer in layer_by_name(n) or not layer_by_name(n)))):
                out.append(n)
            if drill and is_drill and (not claim or {"plated": "Plated", "nonplated": "NonPlated"}[drill] == claim.split(",")[0] or claim.startswith("Mixed")):
                out.append(n)
        return out

    def pos(self, x: float, y: float) -> tuple:
        return x - self.origin[0], self.origin[1] - y


def check_fab(c: Check, params: dict, cfg: FabConfig, files: Files, geo, board_error: str | None, nets, ipc, ipc_error=None,
              ipc_incomplete=False) -> None:
    checks = texts(params["checks"], "checks", CHECKS) if params.get("checks") is not None else list(
        DEFAULT_CHECKS + (("ipc356",) if ipc is not None or ipc_error else ()))
    f = Fab(c, cfg, files, geo, nets, ipc, None, ipc_error, ipc_incomplete, board_error)
    if checks != ["ipc356"]:
        if not files.gerbers and not files.drills and not files.damaged:
            c.need("there are no Gerber or drill files")
            return
        for name, (msg, incomplete) in sorted(files.damaged.items()):
            (c.fail if incomplete else c.unsure)("fab.damaged" if incomplete else "fab.unsupported", msg, name)
    if "ipc356" in checks and geo is not None and cfg.origin is not None and cfg.tolerance is not None:
        try:
            f.origin = geo.origin(cfg.origin)
        except LoadError:
            pass
    if any(k in checks for k in ("pads", "mask", "paste", "drill")):
        if geo is None:
            c.need(f"the board file cannot be used: {board_error}")
        elif cfg.origin is None or cfg.tolerance is None:
            c.need("the coordinate origin of the fabrication files is not stated (manufacturing.fabrication: origin, tolerance)")
        else:
            try:
                f.origin = geo.origin(cfg.origin)
            except LoadError as e:
                c.need(f"the stated origin cannot be used: {e}")
    for k in checks:
        if k in ("pads", "mask", "paste", "drill") and f.origin is None:
            continue
        {"layers": _layers, "set": _set, "job": _job, "pads": _pads, "mask": _mask, "paste": _paste, "drill": _drill, "outline": _outline,
         "ipc356": _ipc}[k](f, params)
    skipped = [k for k in CHECKS if k not in checks]
    if skipped:
        c.caveat(f"not checked here: {', '.join(skipped)}")
    c.scope.update(checks=checks, gerbers=sorted(files.gerbers), drills=sorted(files.drills), ignored=sorted(files.ignored))
    if files.ignored:
        c.caveat(f"not fabrication files this check reads, ignored: {', '.join(sorted(files.ignored)[:10])}")
    c.config["fabrication"] = {"origin": cfg.origin, "origin_mm": f.origin, "tolerance_mm": cfg.tolerance, "checks": checks}
    if checks != ["ipc356"]:
        c.caveat("silkscreen is not compared, shapes are compared by their hull and at sample points, and no board house's capabilities are "
                 "assessed")


def _layers(f: Fab, params: dict) -> None:
    c = f.c
    if params.get("layers") is None:
        c.need("the required fabrication layers are not stated (parameter layers)")
        return
    have = f.files.layers()
    for name in params["layers"]:
        c.compared += 1
        got = have.get(name, [])
        if not got and f.unread(layer=name):
            c.unsure("fab.layer_unread", f"{name} may be in {f.unread(layer=name)[0]}, which is not interpreted", name)
        elif not got:
            hint = [n for n in f.files.damaged if name in layer_by_name(n)]
            c.fail("fab.layer_missing", f"no file has the X2 file function of layer {name}" +
                   (f" ({hint[0]} could not be read)" if hint else ""), name)
        elif len(got) > 1:
            c.fail("fab.layer_twice", f"layer {name} is in {len(got)} files: {', '.join(got)}", name)
    other = sorted(n for n, g in f.files.gerbers.items() if g.function and not layer_of(g.function, None))
    if other:
        c.caveat(f"Gerber files of another function are not compared with anything: {', '.join(other[:10])}")
    for n, g in f.files.gerbers.items():
        layer = layer_of(g.function, None)
        if not g.function:
            c.unsure("fab.no_function", f"{n} has no X2 file function, so it is not known which layer it is", n)
        suggested = layer_by_name(n)
        if layer and suggested and suggested != {layer}:
            c.fail("fab.layer_name", f"{n}: the name says {', '.join(sorted(suggested))}, the X2 file function says {layer}", n)
        pol = g.attrs.get("FilePolarity")
        want = "Negative" if layer and layer.endswith(".Mask") else "Positive"
        if layer and pol is not None and pol != want and layer != "Edge.Cuts":
            c.fail("fab.polarity", f"{n}: file polarity {pol}, expected {want} for {layer}", n)
        if layer and g.objects == 0 and _expected_content(f, layer):
            c.fail("fab.empty_layer", f"{n}: the {layer} layer contains nothing", n)
    if f.geo is not None:
        n_cu = len(f.geo.copper)
        listed = [x for x in have if x.endswith(".Cu")]
        c.compared += 1
        lost = [x for x in f.geo.copper if x not in listed]
        if set(listed) <= set(f.geo.copper) and lost and all(f.unread(layer=x) for x in lost):
            c.unsure("fab.layer_unread", f"the copper layers {', '.join(lost)} may be in files that are not interpreted", *lost)
        elif set(listed) != set(f.geo.copper):
            c.fail("fab.copper_layers", f"the board has the copper layers {', '.join(f.geo.copper)}, the files have {', '.join(sorted(listed))}",
                   *sorted(set(listed) ^ set(f.geo.copper)))
        for n, g in f.files.gerbers.items():
            m = re.match(r"Copper,L([0-9]+),Bot", g.function)
            if m and int(m.group(1)) != n_cu:
                c.fail("fab.copper_number", f"{n}: the bottom copper is layer {m.group(1)} in the file, {n_cu} on the board", n)
    if params.get("drill") is None:
        c.need("the required drill files are not stated (parameter drill: plated, nonplated)")
        return
    mixed = [n for n, d in f.files.drills.items() if d.attrs.get("FileFunction", "").startswith("MixedPlating")]
    for kind in params["drill"]:
        c.compared += 1
        got = [n for n, d in f.files.drills.items() if d.plated is (kind == "plated")]
        if not got and not mixed and f.unread(drill=kind):
            c.unsure("fab.drill_unread", f"the {kind} holes may be in {f.unread(drill=kind)[0]}, which is not interpreted", kind)
        elif not got and not mixed:
            c.fail("fab.drill_missing", f"no drill file is marked {kind} (X2 file function)", kind)
        if len(got) > 1:
            c.unsure("fab.drill_twice", f"{len(got)} drill files are marked {kind}: {', '.join(got)}", kind)
    for n, d in f.files.drills.items():
        if not d.attrs.get("FileFunction"):
            c.unsure("fab.no_function", f"{n} has no X2 file function, so its plating is not known", n)


def _expected_content(f: Fab, layer: str) -> bool:
    if layer == "Edge.Cuts" or layer.endswith(".Cu") and f.geo is None:
        return True
    if f.geo is None or layer.endswith(".SilkS"):
        return False
    return any(p.on(layer) and not (layer.endswith(".Cu") and p.type == "np_thru_hole") for fp in f.geo.footprints.values() for p in fp.pads)


def _set(f: Fab, params: dict) -> None:
    """All files belong to one export: same project, same software, creation stamps close together."""
    c = f.c
    files = {**{n: g.attrs for n, g in f.files.gerbers.items()}, **{n: d.attrs for n, d in f.files.drills.items()}}
    gerb = {n: g.attrs for n, g in f.files.gerbers.items()}
    if len(files) < 2:
        c.need("fewer than two readable fabrication files, so there is no set to compare")
        return
    for attr, group in (("ProjectId", gerb), ("SameCoordinates", gerb), ("GenerationSoftware", files)):
        vals: dict = {}
        for n, a in group.items():
            vals.setdefault(a.get(attr, "").lower() if attr == "GenerationSoftware" else a.get(attr, ""), []).append(n)
        c.compared += 1
        if len(vals) > 1:
            common = max(vals.values(), key=len)
            odd = sorted(n for v in vals.values() if v is not common for n in v)
            c.fail("fab.mixed_set", f"{attr} differs between files ({', '.join(repr(v) for v in sorted(vals))}): not one export; "
                   f"{', '.join(odd)}", attr, *odd)
        elif "" in vals:
            if attr != "SameCoordinates":
                c.unsure("fab.no_attribute", f"no file carries {attr}, so it cannot be established that the files belong together", attr)
    stamps = {}
    for n, a in files.items():
        t = _stamp(a.get("CreationDate", ""))
        if t is None:
            c.unsure("fab.no_date", f"{n}: no readable creation date", n)
        else:
            stamps[n] = t
    for n, job in f.files.jobs.items():
        head = job.get("Header") if isinstance(job.get("Header"), dict) else {}
        t = _stamp(head["CreationDate"]) if isinstance(head.get("CreationDate"), str) else None
        if t is None:
            c.caveat(f"{n} gives no readable creation date")
        else:
            stamps[n] = t
        soft = head.get("GenerationSoftware")
        if isinstance(soft, dict):
            mine = ",".join(str(soft.get(k, "")) for k in ("Vendor", "Application", "Version")).lower()
            c.compared += 1
            if any(a.get("GenerationSoftware") and a["GenerationSoftware"].lower() != mine for a in gerb.values()):
                c.fail("fab.mixed_set", f"{n} was written by {mine!r}, the Gerber files by another program or version", "GenerationSoftware", n)
        else:
            c.caveat(f"{n} does not name the program that wrote it")
    if len(stamps) > 1:
        spread = max(stamps.values()) - min(stamps.values())
        c.measure("creation_spread", spread, "s")
        if params.get("creation_spread") is None:
            if spread:
                c.caveat(f"the files were created up to {spread:g} s apart; no limit is stated")
        else:
            lim = _seconds(params["creation_spread"], "creation_spread")
            c.compared += 1
            c.limits["creation_spread_s"] = lim
            if spread > lim:
                mid = sorted(stamps.values())[len(stamps) // 2]
                odd = sorted(n for n, t in stamps.items() if abs(t - mid) > lim)
                c.fail("fab.creation_spread", f"the files were created up to {spread:g} s apart, allowed {lim:g} s: {', '.join(odd) or 'spread out'}",
                       *(odd or ["set"]))
    c.caveat("equal attributes show that the files claim one export; only a re-export and comparison shows that they match the board")


def _stamp(s: str) -> float | None:
    from datetime import datetime, timezone
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp()


def _job(f: Fab, params: dict) -> None:
    c, jobs = f.c, f.files.jobs
    if not jobs:
        if params.get("job_file") == "required":
            c.fail("fab.job_missing", "there is no readable Gerber job file (.gbrjob)", "job")
        else:
            c.caveat("there is no Gerber job file")
        return
    if len(jobs) > 1:
        c.unsure("fab.job_twice", f"more than one job file: {', '.join(sorted(jobs))}", "job")
        return
    name, job = next(iter(jobs.items()))
    entries = job.get("FilesAttributes")
    specs = job.get("GeneralSpecs")
    if not isinstance(entries, list) or not isinstance(specs, dict) or not all(
            isinstance(e, dict) and isinstance(e.get("Path"), str) and isinstance(e.get("FileFunction"), str) for e in entries):
        c.fail("fab.job_damaged", f"{name}: not a usable job file", name)
        return
    base = os.path.dirname(name)
    listed = set()
    for e in entries:
        path = os.path.normpath(os.path.join(base, e["Path"])).replace(os.sep, "/")
        listed.add(path)
        c.compared += 1
        if path not in f.files.gerbers:
            if path not in f.files.damaged:
                c.fail("fab.job_file_missing", f"{name} lists {e['Path']}, which is not there", e["Path"])
            continue
        pol, own = e.get("FilePolarity"), f.files.gerbers[path].attrs.get("FilePolarity")
        if pol is not None and own is not None and pol != own:
            c.fail("fab.job_polarity", f"{e['Path']}: the job file says polarity {pol}, the file says {own}", e["Path"])
        elif pol is not None and own is None and layer_of(e["FileFunction"], None) and pol != ("Negative" if e["FileFunction"].startswith("SolderMask") else "Positive"):
            c.fail("fab.job_polarity", f"{e['Path']}: the job file says polarity {pol} for {e['FileFunction']}", e["Path"])
        a, b = layer_of(e["FileFunction"], None), layer_of(f.files.gerbers[path].function, None)
        if a != b:
            c.fail("fab.job_function", f"{e['Path']}: the job file says {e['FileFunction']}, the file says {f.files.gerbers[path].function}", e["Path"])
    for n, g in f.files.gerbers.items():
        if n not in listed and layer_of(g.function, None):
            c.fail("fab.job_unlisted", f"{n} is a fabrication layer the job file does not list", n)
    pid = specs.get("ProjectId") if isinstance(specs.get("ProjectId"), dict) else {}
    want = ",".join(str(pid.get(k, "")) for k in ("Name", "GUID", "Revision"))
    for n, g in f.files.gerbers.items():
        have = g.attrs.get("ProjectId")
        if n in listed and have is not None and have != want:
            c.fail("fab.job_project", f"{n}: ProjectId {have}, the job file has {want}", n)
    if f.geo is not None and not f.geo.outline.problems and isinstance(specs.get("Size"), dict):
        x1, y1, x2, y2 = f.geo.outline.box
        size = specs["Size"]
        c.compared += 1
        for k, v in (("X", x2 - x1), ("Y", y2 - y1)):
            if not isinstance(size.get(k), (int, float)) or not -0.01 <= size[k] - v <= max(f.geo.edge_width, 0.1) + 0.01:   # KiCad includes the line width
                c.fail("fab.job_size", f"{name}: size {k} {size.get(k)!r}, the board measures {v:.4f} mm", k)
    else:
        c.caveat("the size in the job file was not compared with the board")
    _job_stack(f, name, specs, job)


def _job_stack(f: Fab, name: str, specs: dict, job: dict) -> None:
    c = f.c
    left = []
    for key, want, kind in (("LayerNumber", None if f.geo is None else len(f.geo.copper), "fab.job_layers"),
                            ("BoardThickness", None if f.geo is None else f.geo.thickness, "fab.job_thickness")):
        have = specs.get(key)
        if have is None:
            c.caveat(f"the job file gives no {key}")
        elif want is None:
            left.append(key)
        else:
            c.compared += 1
            if not isinstance(have, (int, float)) or abs(have - want) > 0.001 + EPS:
                c.fail(kind, f"{name}: {key} {have!r}, the board has {want:g}", key)
    stack = job.get("MaterialStackup")
    names = [m.get("Name") for m in stack if isinstance(m, dict) and m.get("Type") == "Copper"] if isinstance(stack, list) else None
    if names is not None and f.geo is not None:
        c.compared += 1
        if names != f.geo.copper:
            c.fail("fab.job_stackup", f"{name}: the stackup has the copper layers {', '.join(map(str, names))}, the board {', '.join(f.geo.copper)}", "MaterialStackup")
    known = ("ProjectId", "Size", "LayerNumber", "BoardThickness")
    left += sorted(k for k in specs if k not in known) + sorted(k for k in job if k not in ("Header", "GeneralSpecs", "FilesAttributes", "MaterialStackup"))
    if stack is not None:
        left.append("MaterialStackup (thickness, material and colour of each layer)")
    if left:
        c.caveat(f"not compared in the job file: {', '.join(left)}")


def _match(expected: list, actual: list, tol: float, differs=None) -> tuple:
    """Pair expected with actual items by position; ``differs`` prefers a like item among concentric ones. Both are lists of (x, y, label). Returns (pairs, unmatched
    expected, unmatched actual)."""
    cell = max(tol, 0.05) * 2
    grid: dict = {}
    for i, (x, y, _) in enumerate(actual):
        grid.setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(i)
    used, pairs, miss = set(), [], []
    for e in expected:
        gx, gy = math.floor(e[0] / cell), math.floor(e[1] / cell)
        near = [(math.hypot(actual[i][0] - e[0], actual[i][1] - e[1]), differs(e[2], actual[i][2]) if differs else 0, i) for a in (-1, 0, 1) for b in (-1, 0, 1)
                for i in grid.get((gx + a, gy + b), ()) if i not in used]
        near = [n for n in near if n[0] <= tol + EPS]
        if near:
            i = min(near, key=lambda n: (n[1], n[0], n[2]))[2]
            used.add(i)
            pairs.append((e, actual[i]))
        else:
            miss.append(e)
    return pairs, miss, [a for i, a in enumerate(actual) if i not in used]


def _single(f: Fab, layer: str):
    """(file name, Gerber) of a layer; None if it is missing or not unique."""
    got = f.files.layers().get(layer, [])
    if len(got) != 1:
        f.c.unsure("fab.layer_unavailable", f"{layer} is not in exactly one readable file, so it was not compared with the board", layer)
        return None
    return got[0], f.files.gerbers[got[0]]


def _board_pads(f: Fab, layer: str) -> list:
    """Pads with copper (or an opening) on the layer."""
    out = []
    for fp in f.geo.footprints.values():
        for p in fp.pads:
            if p.on(layer) and not (p.type == "np_thru_hole" and layer.endswith(".Cu")):
                out.append(p)
    return out


def _inner(f: Fab, layer: str, name: str, g) -> None:
    """KiCad names no pads on inner layers: compare position, net and the fact that a pad is there."""
    c = f.c
    pads = _board_pads(f, layer)
    act = [(fl.x, fl.y, fl) for fl in g.flashes if not fl.function.startswith("ViaPad") and fl.dark]
    pairs, miss, extra = _match([(*f.pos(p.cx, p.cy), p) for p in pads], act, f.cfg.tolerance,
                                lambda p, fl: fl.net not in (p.net, None, "", "N/C"))
    c.compared += len(pairs)
    for e in miss:
        p = e[2]
        (c.unsure if p.partial or not p.regular else c.fail)("fab.pad_missing", f"{p.name} is not on {layer} in {name}", p.name, layer)
    for e, a in pairs:
        why = flash_differs(f, g, a[2], e[2], "Cu")
        if why and not e[2].partial:
            c.fail("fab.pad_size", f"{e[2].name} on {layer} in {name}: {why}", e[2].name, layer)
        have = None if a[2].net in (None, "", "N/C") else a[2].net
        if a[2].net is None:
            c.unsure("fab.no_net", f"{e[2].name} on {layer} carries no net attribute (X2 TO.N)", e[2].name, layer)
        elif have != e[2].net and not (e[2].net or "").startswith("unconnected-"):
            c.fail("fab.pad_net", f"{e[2].name} on {layer}: net {have!r} in {name}, {e[2].net!r} on the board", e[2].name, layer)
    bare = [f.pos(p.cx, p.cy) for fp in f.geo.footprints.values() for p in fp.pads if p.type == "np_thru_hole"]
    for a in extra:
        if not any(math.dist(a[:2], b) <= f.cfg.tolerance for b in bare):
            c.fail("fab.pad_extra", f"{name} has a component pad at ({a[0]:.4f}, {a[1]:.4f}) that the board does not have", layer)


def _vias(f: Fab, layer: str, name: str, g) -> None:
    c, tol = f.c, f.cfg.tolerance
    vias = [v for v in f.geo.vias if v.through]
    if len(vias) != len(f.geo.vias):
        c.unsure("fab.blind_vias", f"{layer}: blind, buried or micro vias are not interpreted", layer)
    exp = [(*f.pos(v.x, v.y), v) for v in vias if not v.partial]
    act = [(fl.x, fl.y, fl) for fl in g.flashes if fl.p is None and fl.function.startswith("ViaPad") and fl.dark]
    pairs, miss, extra = _match(exp, act, tol)
    c.compared += len(pairs)
    for e in miss:
        c.fail("fab.via_missing", f"{layer}: no via pad at ({e[0]:.4f}, {e[1]:.4f}), net {e[2].net}", layer, "via", e[2].net or "")
    for a in extra:
        if not any(v.partial and math.dist(a[:2], f.pos(v.x, v.y)) <= tol + EPS for v in f.geo.vias):
            c.fail("fab.via_extra", f"{name} has a via pad at ({a[0]:.4f}, {a[1]:.4f}) that the board does not have", layer, "via")
    for e, a in pairs:
        size, v = g.size(a[2].ap), e[2]
        shape = g.shapes[a[2].ap]
        if size is None or len(shape) != 1 or len(shape[0].points) != 1 or abs(size[0] - v.size) > max(tol, SLIP) + EPS:
            c.fail("fab.via_size", f"{layer}: the via at ({e[0]:.4f}, {e[1]:.4f}) is {f'{size[0]:.4f} mm' if size else 'not a plain disc'} in {name}, {v.size:g} mm on "
                   "the board", layer, "via", v.net or "")
        have = None if a[2].net in (None, "", "N/C") else a[2].net
        if a[2].net is not None and have != v.net:
            c.fail("fab.via_net", f"{layer}: the via at ({e[0]:.4f}, {e[1]:.4f}) is on net {have!r} in {name}, {v.net!r} on the board", layer, "via", v.net or "")
        if erased(g, a[2]):
            c.fail("fab.erased", f"{layer}: the via at ({e[0]:.4f}, {e[1]:.4f}) is erased by clear polarity in {name}", layer, "via", v.net or "")


def _pads(f: Fab, params: dict) -> None:
    c, tol = f.c, f.cfg.tolerance
    sized = unsized = 0
    for layer in f.geo.copper:
        got = _single(f, layer)
        if got is None:
            continue
        name, g = got
        outer = layer in ("F.Cu", "B.Cu")
        if not any(fl.p for fl in g.flashes) and not any(r.p for r in g.areas) and (_board_pads(f, layer) or not outer):
            if g.clear:
                c.unsure("fab.clear_polarity", f"{name} draws {g.clear} object(s) in clear polarity; that is not evaluated", layer)
            if outer:
                c.need(f"{name} carries no pad attributes (X2 TO.P), so its pads cannot be compared", layer)
            else:
                _inner(f, layer, name, g)
                _vias(f, layer, name, g)
                check_copper(f, layer, name, g)
            continue
        if g.clear:
            c.unsure("fab.clear_polarity", f"{name} draws {g.clear} object(s) in clear polarity, which may erase pads; that is not evaluated", layer)
        boards: dict = {}
        for p in _board_pads(f, layer):
            boards.setdefault((p.ref, p.num), []).append(p)
        flashes: dict = {}
        for fl in g.flashes:
            if fl.p is not None:
                flashes.setdefault(fl.p, []).append(fl)
        for key, pads in boards.items():
            label = f"{key[0]}.{key[1]}"
            got_ = flashes.pop(key, [])
            exp = [(*f.pos(p.cx, p.cy), p) for p in pads]
            got_ = [fl for fl in got_ if fl.dark]
            pairs, miss, extra = _match(exp, [(fl.x, fl.y, fl) for fl in got_], tol)
            areas = [r for r in g.areas if r.p == key and r.dark]     # pads drawn as regions
            for e in list(miss):
                said = [(flash_differs(f, g, r, e[2], "Cu"), r) for r in areas]
                hit = next((r for why, r in said if why == ""), None)
                if hit is None and len(miss) == len(areas) == 1 and not extra and said[0][0]:
                    hit = said[0][1]
                    c.fail("fab.pad_size", f"{label} on {layer} in {name}, drawn as a region: {said[0][0]}", label, layer)
                elif hit is None and any(why is None for why, _ in said):
                    hit = said[0][1]
                    c.unsure("fab.pad_region", f"{label} is drawn as a region on {layer}; its shape was not compared", label, layer)
                if hit is not None:
                    c.compared += 1
                    areas.remove(hit)
                    miss.remove(e)
            for r in areas:
                c.fail("fab.pad_extra", f"{label} on {layer}: {name} draws a region for this pad that the board does not have", label, layer)
            for e in miss:
                if e[2].partial:
                    c.unsure("fab.pad_unclear", f"{label}: unused layers of this pad are removed on the board; whether {layer} should have it is "
                             "not evaluated", label, layer)
                elif extra:
                    a = min(extra, key=lambda t: math.dist(t[:2], e[:2]))
                    extra.remove(a)
                    c.fail("fab.pad_moved", f"{label} on {layer}: the file has it at ({a[0]:.4f}, {a[1]:.4f}), the board at ({e[0]:.4f}, "
                           f"{e[1]:.4f})", label, layer)
                else:
                    c.fail("fab.pad_missing", f"{label} is not on {layer} in {name}", label, layer)
            for a in extra:
                c.fail("fab.pad_extra", f"{label} on {layer}: {name} has a pad at ({a[0]:.4f}, {a[1]:.4f}) that the board does not have", label, layer)
            for e, a in pairs:
                p, fl = e[2], a[2]
                c.compared += 1
                want = p.net
                have = None if fl.net in (None, "", "N/C") else fl.net
                if fl.net is None:
                    c.unsure("fab.no_net", f"{label} on {layer} carries no net attribute (X2 TO.N)", label, layer)
                elif have != want and not (want or "").startswith("unconnected-"):
                    c.fail("fab.pad_net", f"{label} on {layer}: net {have!r} in {name}, {want!r} on the board", label, layer)
                if erased(g, fl):
                    c.fail("fab.erased", f"{label} on {layer} is erased by clear polarity in {name}", label, layer)
                why = flash_differs(f, g, fl, p, "Cu")
                if why is None:
                    unsized += 1
                    c.caveat(f"the copper shape of {label} was not compared on {layer}")
                else:
                    sized += 1
                    if why:
                        c.fail("fab.pad_size", f"{label} on {layer} in {name}: {why}", label, layer)
        bare: dict = {}
        for fp in f.geo.footprints.values():
            for p in fp.pads:
                if p.type == "np_thru_hole" and p.on(layer):
                    bare.setdefault((p.ref, p.num), []).append(p)
        for key, fls in flashes.items():
            for fl in fls:           # copper around an unplated hole: plotted if it is larger than the hole
                hit = [p for p in bare.get(key, ()) if math.dist(f.pos(p.cx, p.cy), (fl.x, fl.y)) <= tol + EPS]
                if not hit or flash_differs(f, g, fl, hit[0], "Cu"):
                    c.fail("fab.pad_unknown", f"{name} has a pad {key[0]}.{key[1]} that the board does not have on {layer}", f"{key[0]}.{key[1]}", layer)
        for r in g.areas:
            if r.p is not None and r.p not in boards:
                c.fail("fab.pad_unknown", f"{name} has a pad {r.p[0]}.{r.p[1]} that the board does not have on {layer}", f"{r.p[0]}.{r.p[1]}", layer)
        _vias(f, layer, name, g)
        check_copper(f, layer, name, g)
    c.scope.update(pad_sizes_compared=sized, pad_sizes_not_compared=unsized)


def _mask(f: Fab, params: dict) -> None:
    check_openings(f, "Mask")


def _paste(f: Fab, params: dict) -> None:
    check_openings(f, "Paste")


def _drill(f: Fab, params: dict) -> None:
    c, tol = f.c, f.cfg.tolerance
    if not f.files.drills:
        c.need("there is no readable drill file")
        return
    if f.unread(drill="plated") or f.unread(drill="nonplated"):
        c.unsure("fab.drill_unread", "a drill file is not interpreted, so the holes were not compared", "drill")
        return
    units = sorted({d.unit for d in f.files.drills.values()})
    c.scope["drill_units"] = units
    expected, actual = {True: [], False: []}, {True: [], False: []}
    heat = {p.name for fp in f.geo.footprints.values() for p in fp.pads if p.heatsink}
    if any(not h.function for d in f.files.drills.values() for h in d.holes):
        c.caveat("the drill files do not say for every hole whether it is a via or a component hole")
    for fp in f.geo.footprints.values():
        for p in fp.pads:
            if p.drill is not None:
                pts, d = p.hole()
                expected[p.type != "np_thru_hole"].append((pts, d, p.name if p.num else p.ref))
    for v in f.geo.vias:
        if v.through:
            expected[True].append(([(v.x, v.y)], v.drill, "via"))
        else:
            c.unsure("fab.blind_vias", "blind, buried or micro vias are not interpreted", "via")
    for n, d in f.files.drills.items():
        layers = d.attrs.get("FileFunction", "").split(",")[1:3]
        if len(layers) == 2 and layers != ["1", str(len(f.geo.copper))]:
            c.unsure("fab.drill_span", f"{n} is for layers {'-'.join(layers)}, not the whole board", n)
        for h in d.holes:
            plated = d.plated
            if plated is None:
                plated = {"Plated": True, "NonPlated": False}.get(h.function.split(",")[0])
            if plated is None:
                c.unsure("fab.plating_unknown", f"{n}: tool T{h.tool} does not say whether it is plated", n)
                continue
            actual[plated].append((h, n))
    tol_d = max(tol, SLIP)                   # files in inches round the diameter to 0.0001 in
    c.limits["drill_diameter_tolerance_mm"] = tol_d
    unmatched = {True: [], False: []}
    for plated in (True, False):
        word = "plated" if plated else "non-plated"
        exp = []
        for pts, d, label in expected[plated]:
            q = [f.pos(*p) for p in pts]
            exp.append((sum(p[0] for p in q) / len(q), sum(p[1] for p in q) / len(q), (q, d, label)))
        act = [(sum(p[0] for p in h.points) / len(h.points), sum(p[1] for p in h.points) / len(h.points), (h, n)) for h, n in actual[plated]]
        pairs, miss, extra = _match(exp, act, tol, lambda e, a: abs(a[0].d - e[1]) > tol_d + EPS or len(a[0].points) != len(e[0]))
        c.compared += len(pairs)
        for e, a in pairs:
            q, d, label = e[2]
            h, n = a[2]
            if abs(h.d - d) > tol_d + EPS:
                c.fail("fab.drill_diameter", f"{label}: {h.d:.4f} mm in {n}, {d:g} mm on the board", label)
            use = next((k for k in ("ViaDrill", "ComponentDrill") if k in h.function), None)
            if use and (use == "ViaDrill") != (label == "via") and (label == "via" or label not in heat):
                c.fail("fab.drill_function", f"{label}: {n} calls the hole a {use}", label)
            if len(q) != len(h.points):
                c.fail("fab.drill_shape", f"{label}: {'a slot' if len(h.points) > 1 else 'a round hole'} in {n}, "
                       f"{'a slot' if len(q) > 1 else 'a round hole'} on the board", label)
            elif len(q) == 2:
                fwd = max(math.dist(q[0], h.points[0]), math.dist(q[1], h.points[1]))
                rev = max(math.dist(q[0], h.points[1]), math.dist(q[1], h.points[0]))
                if min(fwd, rev) > tol + EPS:
                    c.fail("fab.drill_slot", f"{label}: the slot's ends differ from the board by {min(fwd, rev):.4f} mm", label)
        unmatched[plated] = (miss, extra, word)
        c.measure(f"holes_{word}", len(act))
    shift = _common_shift(unmatched)
    for plated in (True, False):
        miss, extra, word = unmatched[plated]
        other = unmatched[not plated][1]
        for e in miss:
            q, d, label = e[2]
            alt = next((a for a in other if math.dist(a[:2], e[:2]) <= tol + EPS), None)
            if alt is not None:
                other.remove(alt)
                c.fail("fab.drill_plating", f"{label} is {word} on the board and {'non-plated' if plated else 'plated'} in {alt[2][1]}", label)
            else:
                c.fail("fab.drill_missing_hole", f"{label}: no {word} hole at ({e[0]:.4f}, {e[1]:.4f}){shift}", label)
    for plated in (True, False):
        _, extra, word = unmatched[plated]
        for a in extra:
            c.fail("fab.drill_extra_hole", f"{a[2][1]} has a {word} hole at ({a[0]:.4f}, {a[1]:.4f}) that the board does not have{shift}", a[2][1])


def _common_shift(unmatched: dict) -> str:
    """Describe a shift or unit error shared by all unmatched holes, if there is one."""
    e = sorted((m[0], m[1]) for p in (True, False) for m in unmatched[p][0])
    a = sorted((x[0], x[1]) for p in (True, False) for x in unmatched[p][1])
    if len(e) != len(a) or len(e) < 3:
        return ""
    d = [(q[0] - p[0], q[1] - p[1]) for p, q in zip(e, a)]
    if max(math.dist(v, d[0]) for v in d) < 0.02:
        return f" (all holes are shifted by ({d[0][0]:+.4f}, {d[0][1]:+.4f}) mm: another origin)"
    for k, name in ((25.4, "25.4"), (1 / 25.4, "1/25.4")):
        if all(math.dist((p[0] * k, p[1] * k), q) < 0.02 for p, q in zip(e, a)):
            return f" (all positions are scaled by {name}: wrong units)"
    if all(abs(p[0] - q[0]) < 0.02 and abs(p[1] + q[1]) < 0.02 for p, q in zip(sorted(e), sorted(a, key=lambda t: (t[0], -t[1])))):
        return " (all holes are mirrored in y)"
    return ""


def _outline(f: Fab, params: dict) -> None:
    c = f.c
    got = _single(f, "Edge.Cuts")
    if got is None:
        return
    name, g = got
    if g.flashes or g.areas or g.clear:
        c.unsure("fab.outline_extra", f"{name}: the outline layer has flashes, regions or clear objects, which are not interpreted", name)
    if not g.segments:
        c.fail("fab.no_outline", f"{name}: the outline layer draws nothing", name)
        return
    out = build_outline([(pts, False, len(pts) > 2) if math.dist(pts[0], pts[-1]) > 1e-6 else (pts[:-1], True, True) for pts in g.segments])
    for p in out.problems:
        c.unsure("fab.outline_unusable", f"{name}: {p}", name)
    if out.problems:
        return
    x1, y1, x2, y2 = bbox(out.outer)
    size = (x2 - x1, y2 - y1)
    c.measure("outline_width", round(size[0], 6), "mm")
    c.measure("outline_height", round(size[1], 6), "mm")
    if params.get("width") is None:
        c.need("the board size is not stated (parameters width, height, tolerance)")
    else:
        w, h, tol = (length(params[k], k) for k in ("width", "height", "tolerance"))
        c.limits.update(width_mm=w, height_mm=h, size_tolerance_mm=tol)
        for label, have, want in (("width", size[0], w), ("height", size[1], h)):
            c.compared += 1
            if abs(have - want) > tol + EPS:
                c.fail("fab.outline_size", f"{name}: the outline {label} is {have:.4f} mm, required {want:g} +/- {tol:g} mm", label)
    if f.geo is None:
        c.need(f"the board file cannot be used, so the outline was not compared with it: {f.board_error}")
        return
    if f.geo.outline.problems:
        c.unsure("fab.board_outline_unusable", f"the board's own outline cannot be used ({f.geo.outline.problems[0]}), so the file's was not compared with it", "Edge.Cuts")
        return
    if f.cfg.origin is None or f.cfg.tolerance is None:
        c.need("the coordinate origin of the fabrication files is not stated (manufacturing.fabrication: origin, tolerance), so the outline "
               "was not compared with the board's")
        return
    try:
        o = f.geo.origin(f.cfg.origin)
    except LoadError as e:
        c.need(f"the stated origin cannot be used: {e}")
        return
    tol = max(f.cfg.tolerance, SLIP) + EPS
    board = [[(x - o[0], o[1] - y) for x, y in p] for p in [f.geo.outline.outer, *f.geo.outline.holes]]
    want = bbox(board[0])
    c.compared += 1
    if len(out.holes) != len(f.geo.outline.holes):
        c.fail("fab.outline_cutouts", f"{name}: {len(out.holes)} cutouts, the board has {len(f.geo.outline.holes)}", name)
    if max(abs(p - q) for p, q in zip(want, (x1, y1, x2, y2))) > tol:
        c.fail("fab.outline_moved", f"{name}: the outline spans ({x1:.4f}, {y1:.4f}) to ({x2:.4f}, {y2:.4f}), the board's ({want[0]:.4f}, "
               f"{want[1]:.4f}) to ({want[2]:.4f}, {want[3]:.4f})", name)
        return
    gap = outline_gap([out.outer], board[:1], tol + (SLIP if out.curved or f.geo.outline.curved else 0))
    if gap:
        c.fail("fab.outline_shape", f"{name}: the outline has another shape than the board's, first at ({gap[0]:.4f}, {gap[1]:.4f})", name)
    gap = outline_gap(out.holes, board[1:], tol + (SLIP if out.curved or f.geo.outline.curved else 0))
    if gap and len(out.holes) == len(f.geo.outline.holes):
        c.fail("fab.outline_cutout_shape", f"{name}: a cutout differs from the board's, first at ({gap[0]:.4f}, {gap[1]:.4f})", name)


def _ipc(f: Fab, params: dict) -> None:
    c = f.c
    if f.ipc is None:
        if f.ipc_error and f.ipc_incomplete:
            c.fail("fab.ipc_damaged", f.ipc_error, "ipc356")
        elif f.ipc_error:
            c.unsure("fab.ipc_unsupported", f.ipc_error, "ipc356")
        else:
            c.need("the project names no IPC-D-356 file")
        return
    if f.nets is None:
        c.need("the netlist cannot be used, so the IPC-D-356 records were not compared")
        return
    folded: dict = {}
    for net in set(f.nets.values()):
        folded.setdefault(_fold(net), set()).add(net)
    alike = {k for k, v in folded.items() if len(v) > 1}
    if alike:
        c.unsure("fab.ipc_names", f"nets that differ only in case, which the IPC-D-356 file does not keep: "
                 f"{'; '.join(', '.join(sorted(folded[k])) for k in sorted(alike))}", *sorted(n for k in alike for n in folded[k]))
    seen: dict = {}
    for r in f.ipc:
        seen.setdefault((r.ref, r.pin), set()).add(_fold(strip_net(None if r.net in ("", "N/C") else r.net)))
    short: dict = {}
    for (ref, pin), net in f.nets.items():
        short.setdefault((ref[:6], pin[:4]), []).append(((ref, pin), net))
    for key, items in short.items():
        label = f"{items[0][0][0]}.{items[0][0][1]}"
        if len(items) > 1:
            seen.pop(key, None)
            c.unsure("fab.ipc_ambiguous", f"{', '.join('.'.join(k) for k, _ in items)} are the same name in IPC-D-356's columns", label)
            continue
        net = items[0][1]
        have = seen.pop(key, None)
        c.compared += 1
        if have is None:
            if net is not None:
                c.fail("fab.ipc_missing", f"{label} (net {net}) has no IPC-D-356 record", label)
        elif len(have) > 1:
            c.fail("fab.ipc_conflict", f"{label} is on several nets in the IPC-D-356 file: {sorted(map(str, have))}", label)
        elif next(iter(have)) != _fold(net) and not (net is None and (next(iter(have)) or "").startswith("unconnected-")):
            c.fail("fab.ipc_net", f"{label}: net {next(iter(have))!r} in the IPC-D-356 file, {net!r} in the netlist", label)
    for (ref, pin), nets in seen.items():
        if nets != {None}:
            c.fail("fab.ipc_unknown", f"the IPC-D-356 file has {ref}.{pin}, which the netlist does not connect", f"{ref}.{pin}")
    _ipc_geometry(f)


def _fold(net: str | None) -> str | None:
    """KiCad writes short net names in upper case."""
    return None if net is None else net.lower() if net.lower().startswith("unconnected-") else net.upper()


def _ipc_geometry(f: Fab) -> None:
    """Positions, sides and holes of the records against the board's pads and vias, and the nets of the vias."""
    c = f.c
    if f.geo is None or f.cfg.origin is None or f.cfg.tolerance is None or f.origin is None:
        c.caveat("the positions of the IPC-D-356 records, and all of its via records, were not compared: that needs a usable board and "
                 "manufacturing.fabrication (origin, tolerance)")
        return
    if f.ipc.step is None:
        c.unsure("fab.ipc_units", "the IPC-D-356 file states no unit, so its positions were not compared", "ipc356")
        return
    tol = f.cfg.tolerance + f.ipc.step + EPS
    pads: dict = {}
    for fp in f.geo.footprints.values():
        for p in fp.pads:
            if p.num and p.type != "np_thru_hole" and any(p.on(x) for x in f.geo.copper):
                pads.setdefault((p.ref[:6], p.num[:4]), []).append(p)
    off: list = []
    shift = _ipc_shift(f, pads, tol)
    if shift:
        c.caveat(f"all IPC-D-356 positions are shifted by ({shift[0]:+.4f}, {shift[1]:+.4f}) mm from the stated fabrication origin; they were "
                 "compared with each other under that shift")
    dx, dy = shift or (0.0, 0.0)

    def at(x, y):
        a, b = f.pos(x, y)
        return a + dx, b + dy

    matched: set = set()
    for r in f.ipc:
        label = f"{r.ref}.{r.pin}"
        here = pads.get((r.ref, r.pin), [])
        c.compared += 1
        near = [p for p in here if min(math.dist(at(p.x, p.y), (r.x, r.y)), math.dist(at(p.cx, p.cy), (r.x, r.y))) <= tol * 1.5]
        if not near:
            if here:
                off.append(label)
                e = at(here[0].x, here[0].y)
                c.fail("fab.ipc_position", f"{label}: the IPC-D-356 file has it at ({r.x:.4f}, {r.y:.4f}), the board at ({e[0]:.4f}, {e[1]:.4f})", label)
            else:
                c.fail("fab.ipc_unknown", f"the IPC-D-356 file has {label}, which the board does not have", label)
            continue
        matched.update(id(p) for p in near)
        p = near[0]
        drills = [d for q in near for d in (q.drill or ())]
        if r.hole is not None and not any(abs(r.hole - d) <= f.ipc.step + EPS for d in drills):
            c.fail("fab.ipc_hole", f"{label}: a hole of {r.hole:.4f} mm in the IPC-D-356 file, {'none' if not drills else f'{drills[0]:g} mm'} on the board", label)
        elif r.hole is None and drills and len(near) == 1:
            c.fail("fab.ipc_hole", f"{label}: no hole in the IPC-D-356 file, {drills[0]:g} mm on the board", label)
        if r.plated is False and drills:
            c.fail("fab.ipc_hole", f"{label}: not plated in the IPC-D-356 file, plated on the board", label)
        sides = {"01": "F.Cu", "02": "B.Cu"}
        if r.side in sides and not any(q.on(sides[r.side]) for q in near) or (r.side == "00" and not any(q.drill for q in near)):
            c.fail("fab.ipc_side", f"{label}: access side {r.side} in the IPC-D-356 file does not fit the board", label)
    listed = {(r.ref, r.pin) for r in f.ipc}
    for key, ps in pads.items():
        for p in ps:
            if id(p) not in matched and key in listed and p.name not in off and not any(math.dist((p.x, p.y), (q.x, q.y)) < tol for q in ps if id(q) in matched):
                c.fail("fab.ipc_pad_missing", f"one of the pads {p.name} has no IPC-D-356 record", p.name)
    through = [v for v in f.geo.vias if v.through]
    if len(through) != len(f.geo.vias):
        c.unsure("fab.blind_vias", "blind, buried or micro vias are not interpreted", "via")
    pairs, miss, extra = _match([(*at(v.x, v.y), v) for v in through], [(r.x, r.y, r) for r in f.ipc.vias], tol * 1.5)
    c.compared += len(pairs)
    if not f.ipc.vias and through:
        c.fail("fab.ipc_via_missing", f"the IPC-D-356 file has no via records, the board has {len(through)} vias", "via")
    else:
        for e in miss:
            c.fail("fab.ipc_via_missing", f"the via at ({e[0]:.4f}, {e[1]:.4f}), net {e[2].net}, has no IPC-D-356 record", "via", e[2].net or "")
    for a in extra:
        c.fail("fab.ipc_via_extra", f"the IPC-D-356 file has a via at ({a[0]:.4f}, {a[1]:.4f}) that the board does not have", "via")
    for e, a in pairs:
        have = _fold(strip_net(None if a[2].net in ("", "N/C") else a[2].net))
        if have != _fold(strip_net(e[2].net)):
            c.fail("fab.ipc_via_net", f"the via at ({e[0]:.4f}, {e[1]:.4f}) is on {have!r} in the IPC-D-356 file, {e[2].net!r} on the board", "via", e[2].net or "")
        if a[2].hole is not None and abs(a[2].hole - e[2].drill) > f.ipc.step + EPS:
            c.fail("fab.ipc_hole", f"the via at ({e[0]:.4f}, {e[1]:.4f}) has a hole of {a[2].hole:.4f} mm in the IPC-D-356 file, {e[2].drill:g} mm on the board", "via")
    c.caveat("not compared in the IPC-D-356 file: feature sizes, rotations and solder mask codes, and records without a pin")


def _ipc_shift(f: Fab, pads: dict, tol: float) -> tuple | None:
    """A shift common to every record whose name is unique on the board; None if there is none, or the positions agree."""
    d = []
    for r in f.ipc:
        here = pads.get((r.ref, r.pin), [])
        if len(here) == 1:
            p = f.pos(here[0].x, here[0].y)
            d.append((r.x - p[0], r.y - p[1]))
    if len(d) < 3 or max(math.hypot(*v) for v in d) <= tol * 1.5:
        return None
    return d[0] if math.hypot(*d[0]) > tol and all(math.dist(v, d[0]) <= tol * 1.5 for v in d) else None
