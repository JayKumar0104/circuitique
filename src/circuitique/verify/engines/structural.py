"""Circuitique's structural engine as a verification engine: specification vs netlist vs board pads."""
from __future__ import annotations

from fnmatch import fnmatchcase
import time

from ...check import check_board, check_design
from ...model import LoadError, decode_input, read_input
from ...sexp import find, parse, uq
from ...spec import load_spec
from ..model import Capability, EngineResult, Finding, RequirementResult, Status, Validity, Verdict
from .base import Context, Engine, not_verified

KINDS = ("structure.netlist", "structure.board")


def excluded_parts(project) -> dict:
    """ref -> why, for parts that KiCad's own attributes exclude from assembly: a netlist property ``dnp`` without a value
    (do-not-populate), or ``exclude_from_bom`` (nobody buys it). ``exclude_from_pos_files`` alone is common for parts placed
    by hand and says nothing about being fitted."""
    path = project.artifact("netlist")
    out = {}
    for sec in find(parse(decode_input(read_input(path), path, "netlist")), "components") if path else ():
        for comp in find(sec, "comp"):
            flags = {uq(n[0][1]) for prop in find(comp, "property") if not find(prop, "value") and (n := find(prop, "name")) and len(n[0]) > 1}
            why = "marked do-not-populate" if "dnp" in flags else "excluded from the BOM" if "exclude_from_bom" in flags else None
            if why:
                out[uq(find(comp, "ref")[0][1])] = why
    return dict(sorted(out.items()))


def declared_unfitted(project, ref: str) -> bool:
    for key, d in (project.intent.manufacturing.get("parts") or {}).items():
        if isinstance(d, dict) and d.get("populated") in (False, "false") and any(fnmatchcase(ref, k.strip()) for k in str(key).split(",")):
            return True
    return False




class StructuralEngine(Engine):
    """``structure.netlist``: parts, values, footprints and pin connectivity equal the specification.
    ``structure.board``: the board's footprints and pad nets equal the netlist."""

    name = "structural"
    kinds = KINDS

    def probe(self, project=None) -> Capability:
        from ... import __version__
        return Capability(self.name, True, __version__, None, self.origin, self.kinds, "specification, netlist and board pad comparison")

    def validate(self, project) -> list:
        return [f"requirement {r.id}: {r.kind} takes no scenario and no parameters (found {', '.join([*r.params, *(['scenario'] if r.scenario else [])])})"
                for r in project.intent.requirements if r.kind in self.kinds and (r.params or r.scenario)]

    def run(self, ctx: Context, requirements: list) -> EngineResult:
        from ... import __version__
        t0 = time.monotonic()
        res = EngineResult(self.name, Status.COMPLETED, version=__version__)
        spec_path = ctx.project.artifact("spec")
        if not spec_path or ctx.design is None:
            why = ctx.load_errors.get("netlist") or ("the project names no specification" if not spec_path else "the project names no netlist")
            res.status, res.message = Status.UNSUPPORTED, why
            res.results = not_verified(requirements, self.name, res.status, why)
            return res
        try:
            spec = load_spec(spec_path)
        except LoadError as e:
            res.status, res.message = Status.UNSUPPORTED, str(e)
            res.results = not_verified(requirements, self.name, res.status, str(e))
            return res
        res.inputs = ["spec", "netlist"] + (["board"] if ctx.board is not None else [])
        net_f = [Finding(self.name, f.kind, f.message, list(f.items)) for f in check_design(spec, ctx.design)]
        net_f += [Finding(self.name, "part_not_fitted", f"{ref} is in the specification but {why} in the design; "
                          "state populated: false for it in manufacturing.parts if that is intended", [ref])
                  for ref, why in excluded_parts(ctx.project).items() if ref in spec.parts and not declared_unfitted(ctx.project, ref)]
        board_f = None
        if ctx.board is not None:
            board_f = [Finding(self.name, f.kind, f.message, list(f.items)) for f in check_board(spec, ctx.design, ctx.board)]
        res.findings = net_f + (board_f or [])
        scope = {"parts": len(spec.parts), "values_stated": sum(1 for p in spec.parts.values() if p["value"] is not None),
                 "footprints_stated": sum(1 for p in spec.parts.values() if p["footprint"] is not None),
                 "nets": len(spec.nets), "pins": sum(len(v) for v in spec.nets.values())}
        scope["compared_pins"] = sum(1 for pins in spec.nets.values() for r, n in pins
                                     if r in ctx.design.parts and not any(fnmatchcase(f"{r}.{n}", g) for g in spec.ignore_pins))
        caveats = []
        if spec.ignore_parts or spec.ignore_pins:
            caveats.append(f"ignore_parts {list(spec.ignore_parts)} and ignore_pins {list(spec.ignore_pins)} are not compared")
        if scope["values_stated"] < scope["parts"]:
            caveats.append(f"values are stated for {scope['values_stated']} of {scope['parts']} parts; the others were not compared")
        for r in requirements:
            found = net_f if r.kind == "structure.netlist" else board_f
            if found is None:
                why = ctx.load_errors.get("board") or "the project names no board"
                res.results += not_verified([r], self.name, Status.UNSUPPORTED, why)
                continue
            if not scope["compared_pins"]:
                res.results.append(RequirementResult(r.id, Verdict.INDETERMINATE, "no pin was compared (see ignore_parts and ignore_pins)",
                                                     self.name, Validity.VALID, Status.COMPLETED, scope=scope, caveats=list(caveats)))
                continue
            if found:
                verdict, reason = Verdict.FAIL, f"{len(found)} difference(s); first: {found[0].message}"
            else:
                verdict, reason = Verdict.PASS, "no differences"
            res.results.append(RequirementResult(r.id, verdict, reason, self.name, Validity.VALID, Status.COMPLETED,
                                                 scope=scope, caveats=list(caveats)))
        res.runtime_s = time.monotonic() - t0
        return res
