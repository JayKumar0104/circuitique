"""KiCad 10.0.8's default check severities and rules, and what a project file relaxes.

The tables are data read from KiCad itself: the DRC ones from a new board's project file, the ERC ones from the project
templates it ships. They are used only to notice that a project has been made more lenient than KiCad's defaults.
"""
from __future__ import annotations

import json
import os
import re

from ..model import LoadError, decode_input, read_input
from ..sexp import ParseError, find, parse, uq

DRC_ERROR = frozenset("""
    annular_width clearance copper_edge_clearance courtyards_overlap creepage diff_pair_gap_out_of_range
    diff_pair_uncoupled_length_too_long drill_out_of_range footprint hole_clearance invalid_outline
    item_on_disabled_layer items_not_allowed length_out_of_range malformed_courtyard microvia_drill_out_of_range
    npth_inside_courtyard pth_inside_courtyard shorting_items skew_out_of_range solder_mask_bridge starved_thermal
    text_on_edge_cuts through_hole_pad_without_hole too_many_vias track_angle track_on_post_machined_layer
    track_segment_length track_width tracks_crossing unconnected_items unresolved_variable zones_intersect
""".split())
DRC_WARNING = frozenset("""
    connection_width copper_sliver duplicate_footprints extra_footprint footprint_symbol_field_mismatch
    footprint_symbol_mismatch hole_to_hole holes_co_located isolated_copper lib_footprint_issues
    lib_footprint_mismatch mirrored_text_on_front_layer missing_footprint missing_tuning_profile net_conflict
    nonmirrored_text_on_back_layer padstack silk_edge_clearance silk_over_copper silk_overlap text_height
    text_thickness track_dangling via_dangling
""".split())
DRC_IGNORE = frozenset("""
    footprint_filters_mismatch footprint_type_mismatch missing_courtyard track_not_centered_on_via
    tuning_profile_track_geometries
""".split())
ERC_ERROR = frozenset("""
    bus_definition_conflict bus_entry_needed bus_label_syntax bus_to_bus_conflict bus_to_net_conflict
    conflicting_netclasses different_unit_footprint different_unit_net duplicate_reference duplicate_sheet_names
    extra_units hier_label_mismatch label_dangling missing_power_pin pin_not_connected pin_not_driven
    power_pin_not_driven unannotated unit_value_mismatch unresolved_variable wire_dangling
""".split())
ERC_WARNING = frozenset("""
    endpoint_off_grid footprint_link_issues global_label_dangling isolated_pin_label label_multiple_wires lib_symbol_issues
    lib_symbol_mismatch missing_bidi_pin missing_input_pin missing_unit multiple_net_names net_not_bus_member
    no_connect_connected no_connect_dangling pin_to_pin same_local_global_label similar_label_and_power similar_labels
    similar_power unconnected_wire_endpoint
""".split())
ERC_IGNORE = frozenset("""
    footprint_filter four_way_junction simulation_model_issue single_global_label
""".split())
IGNORED = DRC_IGNORE | ERC_IGNORE
# rows of digits: 0 allowed, 1 warning, 2 error, for each pair of pin types in KiCad's order
PIN_MAP = "000000100002 020100102222 000000101012 010000112112 000000100002 000000000002 111110111112 000100100002 021200102222 020100102002 021100102002 222222222222".split()
# design rule -> default value; a smaller minimum is a relaxation
RULES = {
    "max_error": 0.005, "min_clearance": 0.0, "min_connection": 0.0, "min_copper_edge_clearance": 0.5,
    "min_groove_width": 0.0, "min_hole_clearance": 0.25, "min_hole_to_hole": 0.25, "min_microvia_diameter": 0.2,
    "min_microvia_drill": 0.1, "min_resolved_spokes": 2, "min_silk_clearance": 0.0, "min_text_height": 0.8,
    "min_text_thickness": 0.08, "min_through_hole_diameter": 0.3, "min_track_width": 0.2,
    "min_via_annular_width": 0.1, "min_via_diameter": 0.5, "solder_mask_to_copper_clearance": 0.0,
    "use_height_for_length_calcs": True,
}
_SEVERITIES = ("error", "warning", "ignore")
_RANK = {"error": 2, "warning": 1, "ignore": 0, "exclusion": 0}


def default_severity(group: str, kind: str) -> str:
    """Severity of a finding type in a new project. An unknown type counts as an error."""
    err, warn = (ERC_ERROR, ERC_WARNING) if group == "erc" else (DRC_ERROR, DRC_WARNING)
    return "warning" if kind in warn else "error" if kind in err else "error"


def _section(d: dict, *path) -> dict:
    for k in path:
        d = d.get(k, {})
        if d is None:
            return {}
        if not isinstance(d, dict):
            raise LoadError(f"{'.'.join(path)} is not an object")
    return d


PROBE_NAME = "circuitique_probe"
PROBE_RULE = f'\n(rule "{PROBE_NAME}" (constraint clearance (min 900mm)))\n'


def read_project_rules(path: str) -> list:
    """[(what, text)] of everything a .kicad_pro makes more lenient than a new project; ``what`` is rule, severity or pin_map.
    Raises LoadError for anything KiCad would
    silently replace by a default: wrong types, unknown rule names, unknown severities."""
    name = os.path.basename(path)
    try:
        d = json.loads(decode_input(read_input(path), path, "project settings"))
        if not isinstance(d, dict):
            raise ValueError("not an object")
        out = []
        rules = _section(d, "board", "design_settings", "rules")
        for k, v in rules.items():
            if k not in RULES:
                raise ValueError(f"design rule {k!r} is unknown")
            if isinstance(v, bool) != isinstance(RULES[k], bool) or not isinstance(v, (int, float)):
                raise ValueError(f"design rule {k!r} has the value {v!r}")
            if not isinstance(v, bool) and k.startswith("min_") and v < RULES[k] - 1e-9:
                out.append(("rule", f"{k} {v:g} (default {RULES[k]:g})"))
        for where, err, warn, off in ((("board", "design_settings", "rule_severities"), DRC_ERROR, DRC_WARNING, DRC_IGNORE),
                                      (("erc", "rule_severities"), ERC_ERROR, ERC_WARNING, ERC_IGNORE)):
            for k, v in _section(d, *where).items():
                if v not in _SEVERITIES:
                    raise ValueError(f"severity of {k!r} is {v!r}")
                was = "error" if k in err else "warning" if k in warn else "ignore" if k in off else None
                if was and _RANK[v] < _RANK[was] and v != "ignore":       # 'ignore' is visible in the report itself
                    out.append(("severity", f"{k} is a {v} (default {was})"))
        pm = _section(d, "erc").get("pin_map")
        if pm is not None:
            if not (isinstance(pm, list) and len(pm) == len(PIN_MAP) and all(isinstance(r, list) and len(r) == len(PIN_MAP) and
                                                                            all(c in (0, 1, 2) for c in r) for r in pm)):
                raise ValueError("the ERC pin map is not understood")
            n = sum(1 for r, want in zip(pm, PIN_MAP) for c, w in zip(r, want) if c < int(w))
            if n:
                out.append(("pin_map", f"{n} entries of the ERC pin map are more lenient than the default"))
        for c in _section(d, "net_settings").get("classes") or []:
            for k in ("clearance", "track_width", "via_diameter", "via_drill"):
                if isinstance(c, dict) and c.get(k) is not None and (isinstance(c[k], bool) or not isinstance(c[k], (int, float))):
                    raise ValueError(f"net class {c.get('name')!r}: {k} is {c[k]!r}")
        return out
    except (ValueError, AttributeError, LoadError, RecursionError) as e:
        raise LoadError(f"{name} is not understood, and KiCad would silently use its default rules instead: {e}") from e


_CONSTRAINT = {"edge_clearance": "min_copper_edge_clearance", "hole_clearance": "min_hole_clearance", "hole_to_hole": "min_hole_to_hole",
               "track_width": "min_track_width", "annular_width": "min_via_annular_width", "hole_size": "min_through_hole_diameter",
               "via_diameter": "min_via_diameter", "connection_width": "min_connection", "silk_clearance": "min_silk_clearance"}


def _millimetres(text: str) -> float | None:
    m = re.fullmatch(r"(-?[0-9.]+)\s*(mm|mil|in|um|µm)?", uq(text))
    return float(m.group(1)) * {"mil": 0.0254, "in": 25.4, "um": 1e-3, "µm": 1e-3}.get(m.group(2) or "mm", 1.0) if m else None


_RELAX = re.compile(r"\(\s*severity\s+\"?(ignore|warning|exclusion)")


def read_custom_rules(path: str) -> list:
    """What a .kicad_dru file states as more lenient. Whether KiCad accepts the file at all is tested with a probe rule."""
    text = decode_input(read_input(path), path, "design rules")
    try:
        tree = parse("(" + text + "\n)")
    except (ParseError, RecursionError) as e:
        raise LoadError(f"{os.path.basename(path)} is not readable, and KiCad would silently ignore it: {e}") from e
    n = len(_RELAX.findall(text))
    out = [("custom", f"{n} custom rule(s) lower the severity of findings")] if n else []
    for rule in find(tree, "rule"):
        for con in find(rule, "constraint"):
            kind = uq(con[1]) if len(con) > 1 and isinstance(con[1], str) else ""
            for m in find(con, "min"):
                v = _millimetres(m[1]) if len(m) > 1 and isinstance(m[1], str) else None
                want = RULES.get(_CONSTRAINT.get(kind, ""), 0.2 if kind == "clearance" else 0.0)
                if v is not None and (v < want - 1e-9 or v < 0 or (kind == "clearance" and v < 0.2 - 1e-9)):
                    out.append(("custom", f"custom rule {uq(rule[1]) if len(rule) > 1 and isinstance(rule[1], str) else '?'} allows {kind} {v:g} mm"))
    return out
