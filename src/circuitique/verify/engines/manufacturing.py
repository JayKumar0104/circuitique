"""Manufacturing checks as a verification engine.

They compare the files that would be sent out (BOM, placement, Gerber, drill, IPC-D-356) with the actual netlist and board
under conventions and limits stated in the intent's ``manufacturing`` section. Whatever is not stated there is not assumed: the
answer is then "not verified", with what is missing. Nothing here establishes that a board can be assembled, or that a part is
mechanically supported.
"""
from __future__ import annotations

import time

from ...model import LoadError, read_input
from ..mfg import bom, fab, mechanical, placement
from ..mfg.board_geometry import load_geometry
from ..mfg.common import Check, Unreadable, Unsupported, netlist_parts, text
from ..mfg.gerber import read_ipc356
from ..model import Capability, EngineResult, Status, Verdict
from ..project import ProjectError, need_keys
from .base import Context, Engine, not_verified

KINDS = ("mfg.bom_consistency", "mfg.bom_intent", "mfg.placement_rows", "mfg.placement_position", "mfg.orientation", "mfg.edge",
         "mfg.board_size", "mfg.keepout", "mfg.fab_files")
SECTIONS = ("source", "bom", "parts", "placement", "orientation", "bodies", "keepouts", "board_frame", "fabrication")


class Config:
    """The intent's ``manufacturing`` section, validated. Files it names (a placement convention file) are read relative to the
    intent file of ``project``; ``files`` collects their SHA-256 by path relative to the project directory."""

    def __init__(self, d: dict, project=None, files: dict | None = None):
        w = "manufacturing"
        need_keys(d, w, SECTIONS)
        if d.get("source") is not None:
            text(d["source"], f"{w}: source")
        self.bom = bom.parse_bom_config(d.get("bom"), f"{w}: bom")
        self.parts = bom.parse_parts(d.get("parts"), f"{w}: parts")
        self.placement = placement.parse_placement_config(d.get("placement"), f"{w}: placement", project, files)
        self.orientation = mechanical.parse_orientation(d.get("orientation"), f"{w}: orientation")
        self.bodies = mechanical.parse_bodies(d.get("bodies"), f"{w}: bodies")
        self.keepouts = mechanical.parse_keepouts(d.get("keepouts"), f"{w}: keepouts")
        self.frame = mechanical.parse_frame(d.get("board_frame"), f"{w}: board_frame")
        self.fab = fab.parse_fab_config(d.get("fabrication"), f"{w}: fabrication")


def _validate(req) -> None:
    where = f"requirement {req.id}"
    if req.kind.startswith("mfg.bom"):
        bom.validate_params(req.kind, req.params, where)
    elif req.kind.startswith("mfg.placement"):
        placement.validate_params(req.kind, req.params, where)
    elif req.kind == "mfg.fab_files":
        fab.validate_params(req.params, where)
    else:
        mechanical.validate_params(req.kind, req.params, where)
    if req.scenario is not None:
        raise ProjectError(f"{where}: a manufacturing requirement has no scenario")


class _Missing(Exception):
    """An artifact a check needs is not there or cannot be read."""

    def __init__(self, message: str, status: Status = Status.UNSUPPORTED):
        super().__init__(message)
        self.status = status


class _Run:
    """Artifacts of one run, each read once and only when a check asks for it."""

    def __init__(self, ctx: Context):
        self.ctx, self.cache, self.roles = ctx, {}, []

    def use(self, role: str) -> None:
        if role not in self.roles:
            self.roles.append(role)

    def named(self, role: str) -> bool:
        return bool(self.ctx.project.artifact(role))

    def get(self, role: str, load):
        self.use(role)
        key = (role, load)
        if key not in self.cache:
            path = self.ctx.project.artifact(role)
            try:
                if not path:
                    raise _Missing(f"the project names no {role}")
                if role in self.ctx.load_errors:
                    raise _Missing(self.ctx.load_errors[role], Status.MALFORMED)
                self.cache[key] = load(path)
            except _Missing as e:
                self.cache[key] = e
            except (LoadError, RecursionError) as e:
                self.cache[key] = _Missing(f"{role}: {e}", Status.UNSUPPORTED if isinstance(e, Unsupported) else Status.MALFORMED)
        if isinstance(self.cache[key], _Missing):
            raise self.cache[key]
        return self.cache[key]

    def raw(self, role: str) -> bytes:
        return self.get(role, read_input)

    def parts(self) -> dict:
        return self.get("netlist", _parts)

    def board(self):
        return self.get("board", _board)

    def parts_if_named(self) -> dict | None:
        return self.parts() if self.named("netlist") else None


def _parts(path: str) -> dict:
    return netlist_parts(read_input(path), path)


def _board(path: str):
    return load_geometry(read_input(path), path)


def _ipc(path: str):
    return read_ipc356(read_input(path), "IPC-D-356 file")


class ManufacturingEngine(Engine):
    name = "manufacturing"
    kinds = KINDS

    def probe(self, project=None) -> Capability:
        from ... import __version__
        return Capability(self.name, True, __version__, None, self.origin, self.kinds,
                          "BOM, placement, board geometry and fabrication files against the design files, under stated conventions")

    def validate(self, project) -> list:
        out = []
        try:
            Config(project.intent.manufacturing, project)
        except LoadError as e:
            out.append(str(e))
        for r in project.intent.requirements:
            if r.kind in KINDS:
                try:
                    _validate(r)
                except LoadError as e:
                    out.append(str(e))
        return out

    def run(self, ctx: Context, requirements: list) -> EngineResult:
        from ... import __version__
        t0 = time.monotonic()
        res = EngineResult(self.name, Status.COMPLETED, version=__version__)
        try:
            cfg = Config(ctx.project.intent.manufacturing, ctx.project, res.extra_inputs)      # a convention file is an input too
            for r in requirements:
                _validate(r)
        except LoadError as e:
            res.status, res.message = Status.UNSUPPORTED, str(e)
            res.results = not_verified(requirements, self.name, res.status, str(e))
            return res
        run = _Run(ctx)
        inputs, seen = set(), set()
        for req in requirements:
            run.roles = []
            c = Check(req.kind)
            if ctx.cancel.is_set():
                res.results += not_verified([req], self.name, Status.CANCELLED, "cancelled")
                continue
            try:
                _evaluate(run, cfg, req, c)
            except _Missing as e:
                c.need(str(e))
                c.status = e.status
            except Unreadable as e:
                c.need(str(e))
                c.status = Status.UNSUPPORTED if isinstance(e, Unsupported) else Status.MALFORMED
            c.scope["inputs"] = [r for r in run.roles if run.named(r)]
            inputs |= set(c.scope["inputs"])
            res.config[req.id] = c.config
            result = c.result(req.id)
            if result.verdict is Verdict.PASS and c.scope.get("assignment"):       # mfg.board_size, orientation: either
                result.reason += f"; width and height fit {mechanical.ASSIGNMENTS[c.scope['assignment']]}"
            res.results.append(result)
            res.measurements += c.measurements
            for f in c.findings:
                if (f.key, f.message) not in seen:
                    seen.add((f.key, f.message))
                    res.findings.append(f)
        res.inputs = sorted(inputs)
        res.runtime_s = time.monotonic() - t0
        return res


def _evaluate(run: _Run, cfg: Config, req, c: Check) -> None:
    kind, params = req.kind, req.params
    if kind == "mfg.bom_consistency":
        bom.check_consistency(c, params, cfg.bom, run.raw("bom"), run.parts())
    elif kind == "mfg.bom_intent":
        known = set()
        if run.named("netlist"):
            try:
                known = set(run.parts())
            except _Missing:
                pass                      # used only to recognise references; the statement itself does not depend on it
        bom.check_intent(c, params, cfg.bom, cfg.parts, run.raw("bom"), known)
    elif kind == "mfg.placement_rows":
        placement.check_rows(c, params, cfg.placement, run.raw("placement"), run.board(), run.parts_if_named())
    elif kind == "mfg.placement_position":
        placement.check_position(c, params, cfg.placement, run.raw("placement"), run.board(), run.parts_if_named())
    elif kind == "mfg.orientation":
        mechanical.check_orientation(c, params, cfg.orientation, run.board(), cfg.bodies, cfg.frame)
    elif kind == "mfg.edge":
        mechanical.check_edge(c, params, cfg.bodies, run.board())
    elif kind == "mfg.board_size":
        mechanical.check_size(c, params, run.board())
    elif kind == "mfg.keepout":
        mechanical.check_keepout(c, params, cfg.keepouts, cfg.frame, cfg.bodies, run.board())
    elif kind == "mfg.fab_files":
        _fab(run, cfg, params, c)


def _fab(run: _Run, cfg: Config, params: dict, c: Check) -> None:
    import os
    checks = params.get("checks") or fab.DEFAULT_CHECKS
    files = fab.Files()
    if list(checks) != ["ipc356"]:
        paths = []
        for role in ("gerbers", "drill"):
            p = run.ctx.project.artifact(role)
            if p:
                run.use(role)
                if not os.path.exists(p):
                    raise _Missing(f"the {role} artifact does not exist", Status.UNSUPPORTED)
                paths.append(p)
        if not paths:
            raise _Missing("the project names no gerbers and no drill files")
        files = fab.load_files(paths)
    geo, why = None, None
    try:
        if list(checks) != ["ipc356"] or run.named("board"):
            geo = run.board()
    except _Missing as e:
        why = str(e)
    nets, ipc, ipc_error, incomplete = None, None, None, False
    if "ipc356" in checks or (params.get("checks") is None and run.named("ipc356")):
        try:
            ipc = run.get("ipc356", _ipc)
        except _Missing as e:
            ipc_error = str(e) if run.named("ipc356") else None
            incomplete = e.status is Status.MALFORMED and os.path.exists(run.ctx.project.artifact("ipc356") or "")
        run.use("netlist")
        d = run.ctx.design
        if d is not None:
            shared = d.shared_unconnected_nets()
            nets = {p: d.effective_net(n, _shared=shared) for p, n in d.pins.items()}
    fab.check_fab(c, params, cfg.fab, files, geo, why, nets, ipc, ipc_error, incomplete)


__all__ = ["Config", "KINDS", "ManufacturingEngine"]
