"""Form fields per requirement kind: (key, type, required, help). Types: text, anchor, part, source, bool, list, yaml, choice:a|b,
or a unit, meaning a number with that unit. The engines' own ``validate`` decides what is accepted; this table only draws forms.
A kind that is missing here is edited as YAML."""
from __future__ import annotations

_AT = ("at", "anchor", True, "where to measure: REF.PIN or net:NAME")
_REF = ("ref", "anchor", False, "measured against this point; the scenario's ground if empty")


def _limits(unit, lo=True):
    return ([("min", unit, False, "lower limit")] if lo else []) + [("max", unit, not lo, "upper limit")]


_RATING = [("basis", "choice:absolute_maximum|recommended|derated", False, "which stated rating of the component entry to compare with"),
           ("rating_from", "choice:field", False, "take the rating from a field of the actual part instead of a component entry"),
           ("field", "text", False, "the field's name, with rating_from"), ("factor", "", False, "with rating_from: safety factor, 1 or more"),
           ("derating", "%", False, "with rating_from: usable share of the rating, for example 80 %")]
_WINDOW = [("from", "text", False, "start of the window (time, or sweep value)"), ("to", "text", False, "end of the window")]
_PARTS = ("parts", "list", False, "only these parts; all if empty")
_OF = ("of", "text", True, "id of the simulation or rating requirement")
_TOL = [("tolerances", "list", False, "entries of the Tolerances section; all if empty"), ("require", "list", False, "parts that must have a tolerance"), _PARTS]
_FLAGS = "command-line options the stored files were exported with, so the fresh export is made the same way"
_CLEAN = [("min_severity", "choice:error|warning", False, "lowest severity that counts"),
          ("waive", "yaml", False, "accepted findings: list of {type, match, reason}; a reason is required"),
          ("accept_ignored", "list", False, "rules switched off in the KiCad project that you accept as switched off")]

KINDS = {
    "structure.netlist": ("Netlist equals the specification", []),
    "structure.board": ("Board pads equal the netlist", []),
    "erc.clean": ("ERC reports nothing", _CLEAN),
    "drc.clean": ("DRC reports nothing", _CLEAN),
    "drc.connected": ("No unconnected items on the board", [_CLEAN[2]]),
    "drc.parity": ("KiCad's schematic parity test reports nothing", _CLEAN[1:]),
    "artifact.netlist_current": ("Stored netlist equals a fresh export", []),
    "artifact.bom_current": ("Stored BOM equals a fresh export", [
        ("bom_options", "list", False, _FLAGS), ("fields", "text", False, "exported fields"), ("labels", "text", False, "column labels"), ("group_by", "text", False, "grouping fields")]),
    "artifact.placement_current": ("Stored placement file equals a fresh export", [
        ("role", "choice:placement|kicad_pos", False, "which artifact"), ("placement_options", "list", False, _FLAGS)]),
    "artifact.fabrication_current": ("Stored fabrication files equal a fresh export", [
        ("gerber_options", "list", False, _FLAGS), ("drill_options", "list", False, _FLAGS), ("layers", "text", False, "exported layers, comma separated")]),
    "sim.voltage": ("Voltage at the operating point", [_AT, _REF, *_limits("V")]),
    "sim.current": ("Current at the operating point", [
        ("through", "part", True, "a part, or a voltage source of the scenario"), ("pin", "text", False, "pin of a part with more than two pins"), *_limits("A")]),
    "sim.power": ("Power dissipated in a part", [("part", "part", True, "reference"), *_limits("W")]),
    "sim.ac_gain": ("Gain at one frequency", [_AT, _REF, ("input", "source", True, "the source with an ac value"), ("frequency", "Hz", True, "measured here"),
                                                ("unit", "choice:dB|V/V", True, "unit of the limits"), *_limits("text")]),
    "sim.ac_cutoff": ("Cut-off frequency", [_AT, _REF, ("reference_frequency", "Hz", True, "where the pass band level is read"), ("drop", "dB", False, "drop that defines the cut-off; about 3 dB if empty"),
                                             ("direction", "choice:low_pass|high_pass", True, ""), *_limits("Hz")]),
    "sim.tran_value": ("Value at one time", [_AT, _REF, ("time", "s", True, ""), *_limits("V")]),
    "sim.tran_bounds": ("Value stays within limits over time", [_AT, _REF, ("from", "s", True, ""), ("to", "s", True, ""), *_limits("V")]),
    "sim.settling_time": ("Settling time", [_AT, _REF, ("after", "s", True, "time of the disturbance"), ("until", "s", True, "end of the window"),
                                             ("final", "text", True, "final value, or 'end' for the last value"), ("band", "text", True, "for example 1 % or 10 mV"), *_limits("s", lo=False)]),
    "sim.overshoot": ("Overshoot", [_AT, _REF, ("after", "s", True, "time of the disturbance"), ("until", "s", False, "end of the window"), ("initial", "V", True, ""),
                                     ("final", "V", True, ""), *_limits("%", lo=False)]),
    "sim.dc_sweep_bounds": ("Value stays within limits over a DC sweep", [_AT, _REF, *_WINDOW, *_limits("V")]),
    "sim.deck_matches_kicad": ("Circuitique's deck agrees with KiCad's SPICE export", []),
    "rating.voltage": ("Voltage stays within the part's rating", [("part", "part", True, "reference"), ("pins", "list", False, "two pin numbers"), *_RATING, *_WINDOW]),
    "rating.power": ("Power stays within the part's rating", [("part", "part", True, "reference"), *_RATING, *_WINDOW]),
    "rating.current": ("Current stays within the part's rating", [("part", "part", True, "reference"), ("pin", "text", False, "pin number"), *_RATING, *_WINDOW]),
    "mfg.bom_consistency": ("BOM agrees with the netlist", [("compare", "list", False, "value, footprint, quantity, mpn, manufacturer; all if empty")]),
    "mfg.bom_intent": ("BOM agrees with the stated parts", [_PARTS, ("complete", "bool", False, "every part must be stated")]),
    "mfg.placement_rows": ("Placement file lists the right parts", []),
    "mfg.placement_position": ("Placement file gives the right positions", [_PARTS]),
    "mfg.orientation": ("Parts point the stated way", [_PARTS]),
    "mfg.edge": ("Nothing reaches past the board edge", [_PARTS, ("others", "choice:fab|courtyard", False, "outline used for parts without a stated body"),
                                                          ("clearance", "mm", False, "required distance to the edge")]),
    "mfg.board_size": ("Board size", [("width", "mm", True, ""), ("height", "mm", True, ""), ("tolerance", "mm", True, ""), ("rectangular", "bool", False, ""),
                                      ("orientation", "choice:as_drawn|either", False, "either: width and height may be exchanged (a quarter turn); as drawn if empty")]),
    "mfg.keepout": ("Keep-out areas are free", [("areas", "list", False, "only these areas"), ("others", "choice:fab|courtyard", False, "outline used for parts without a stated body")]),
    "mfg.fab_files": ("Fabrication files are complete and agree with the board", [
        ("checks", "list", False, "layers, set, job, pads, mask, paste, drill, outline, ipc356"), ("layers", "list", False, "required layers, for example F.Cu"),
        ("drill", "list", False, "plated, nonplated"), ("width", "mm", False, "with height and tolerance"), ("height", "mm", False, ""), ("tolerance", "mm", False, ""),
        ("job_file", "choice:required|optional", False, ""), ("creation_spread", "s", False, "largest difference between the files' creation times")]),
    "stat.violation_rate": ("Sampled tolerances: share of samples that violate a requirement", [
        _OF, ("samples", "text", True, "how many samples are drawn"), ("seed", "text", True, "stated, so that the run can be repeated"),
        ("max_rate", "%", True, "largest acceptable violation rate"), ("confidence", "%", True, "confidence of the interval, for example 95 %"), *_TOL]),
    "stat.corners": ("Tolerance corners", [_OF, *_TOL]),
    "fault.response": ("Injected faults are detected or tolerated", [
        ("of", "list", True, "ids of simulation or rating requirements"), ("faults", "list", True, "ids from the Faults section"),
        ("expect", "choice:detected|tolerated", True, ""), ("by", "choice:all|any", False, "with detected: by every one of the requirements, or by at least one")]),
    "fault.coverage": ("Which single faults the requirements notice", [
        ("of", "list", True, "ids of simulation or rating requirements"), _PARTS, ("kinds", "list", False, "open, short, drift, stuck; all if empty"),
        ("drift", "%", False, "size of a drift; 50 % if empty"), ("min_detected", "list", False, "faults that must be detected")]),
}
NO_SCENARIO = ("structure.", "erc.", "drc.", "artifact.", "mfg.", "stat.", "fault.", "sim.deck_matches_kicad")


def table(engines) -> list:
    """Every kind the engines at hand evaluate, with its form. ``fields`` is None where only YAML editing is possible."""
    out = []
    for e in engines:
        for k in e.kinds:
            title, fields = KINDS.get(k, (k, None))
            out.append({"kind": k, "engine": e.name, "title": title, "scenario": not k.startswith(NO_SCENARIO),
                        "fields": None if fields is None else [{"key": a, "type": t, "required": r, "help": h} for a, t, r, h in fields]})
    return out
