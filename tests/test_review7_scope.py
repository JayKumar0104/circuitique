"""Review 7: exact-text values, fail-safe polarity classification, out-of-scope mutants, added-part references."""
import json

import pytest

from circuitverify.check import check_design
from circuitverify.cli import main
from circuitverify.mutate import change_value, generate, netlist_mutants, run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import MUTATION_SCOPE, mutate_report, mutate_text
from circuitverify.spec import parse_spec
from circuitverify.values import normalise_quantity, values_equal

LIB_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"


#---------------------------------------------------------------- 3: out-of-scope mutants, added-part references

def _singleton(tmp_path, options=None, extra_parts=""):
    net = ('(export (version "E") (components '
           '(comp (ref "C1") (value "100nF") (footprint "Capacitor_SMD:C_0603_1608Metric") '
           '(libsource (lib "Device") (part "C")))' + extra_parts + ') '
           '(libparts (libpart (lib "Device") (part "C") (description "Unpolarized capacitor") '
           '(pins (pin (num "1") (name "~") (type "passive")) (pin (num "2") (name "~") (type "passive"))))) '
           f'(libraries (library (logical "Device") (uri "{LIB_URI}"))) (nets '
           '(net (code "1") (name "A") (node (ref "C1") (pin "1") (pintype "passive"))) '
           '(net (code "2") (name "B") (node (ref "C1") (pin "2") (pintype "passive")))))')
    spec = {"nets": {"A": ["C1.1"], "B": ["C1.2"]}}
    if options:
        spec["options"] = options
    return parse_spec(spec), parse_netlist(net)


@pytest.mark.parametrize("ignore", [None, ["CVX*"], ["CVX1", "CVX2"], ["CV*"], ["C*"]])
def test_part_added_picks_reference_outside_ignore_patterns(tmp_path, ignore):
    sp, d = _singleton(tmp_path, {"ignore_parts": ignore} if ignore else None)
    r = run_mutation(sp, d, None, seed=0, cap=60)
    added = [m for m in r["mutants"] if m["operator"] == "part_added"]
    assert added and all(m["classification"] == "genuine" and m["detected"] for m in added), added
    base = summarise(run_mutation(*_singleton(tmp_path), None, seed=0, cap=60))
    s = summarise(r)
    assert (s["detected"], s["total"]) == (base["detected"], base["total"])


@pytest.mark.parametrize("ignore", [["*"], ["?*"], ["[A-Z]*"]])
def test_part_added_out_of_scope_when_every_candidate_is_ignored(tmp_path, ignore):
    sp, d = _singleton(tmp_path, {"ignore_parts": ignore})
    r = run_mutation(sp, d, None, seed=0, cap=60)
    added = [m for m in r["mutants"] if m["operator"] == "part_added"]
    assert added and all(m["classification"] == "ignored" and "ignore_parts" in m["reason"] and not m["detected"]
                         for m in added)
    s = summarise(r)
    assert s["undetected"] == 0
    rep = mutate_report(r, s, {"files": [], "tool_version": "x", "created_utc": "t"}, {}, False, False)
    txt = mutate_text(rep)
    for m in added:
        assert m["id"] in txt and m["reason"] in txt
    js = json.loads(json.dumps(rep))
    assert {m["id"] for m in js["summary"]["ignored"]} >= {m["id"] for m in added}


def test_netlist_mutants_documented_reference_order():
    sp, d = _singleton(None)
    refs = [m.meta["ref"] for m in netlist_mutants(d, 0, 60) if m.operator == "part_added"]
    assert refs and all(r.startswith("CVX") for r in refs)
    refs2 = [m.meta["ref"] for m in netlist_mutants(d, 0, 60, ignore_parts=("CVX*",)) if m.operator == "part_added"]
    assert refs2 and all(r.startswith("CVADD") for r in refs2)


def test_value_and_footprint_not_stated_in_spec_are_out_of_scope(tmp_path):
    sp, d = _singleton(tmp_path)
    r = run_mutation(sp, d, None, seed=0, cap=60)
    for op, word in (("value_changed", "value"), ("footprint_changed", "footprint")):
        ms = [m for m in r["mutants"] if m["operator"] == op]
        assert ms and all(m["classification"] == "ignored" and word in m["reason"] for m in ms), ms
    sp2 = parse_spec({"nets": {"A": ["C1.1"], "B": ["C1.2"]},
                      "parts": {"C1": {"value": "100nF", "footprint": "Capacitor_SMD:C_0603_1608Metric"}}})
    r2 = run_mutation(sp2, d, None, seed=0, cap=60)
    for op in ("value_changed", "footprint_changed"):
        ms = [m for m in r2["mutants"] if m["operator"] == op]
        assert ms and all(m["classification"] == "genuine" and m["detected"] for m in ms)


def test_removed_ignored_part_is_out_of_scope(tmp_path):
    sp, d = _singleton(tmp_path, {"ignore_parts": ["H*"]},
                       extra_parts=' (comp (ref "H1") (value "MH") (footprint "MountingHole:MH") (libsource (lib "M") (part "H")))')
    r = run_mutation(sp, d, None, seed=0, cap=60)
    rem = {m["description"]: m for m in r["mutants"] if m["operator"] == "part_removed"}
    assert rem["remove part H1"]["classification"] == "ignored"
    assert rem["remove part C1"]["classification"] == "genuine" and rem["remove part C1"]["detected"]


def test_polar_singleton_swap_names_off_out_of_scope_names_on_genuine(tmp_path):
    net = ('(export (version "E") (components (comp (ref "D1") (value "1N4148") (footprint "Diode_SMD:D_SOD-123") '
           '(libsource (lib "Device") (part "D")))) (nets '
           '(net (code "1") (name "A") (node (ref "D1") (pin "1") (pinfunction "K") (pintype "passive"))) '
           '(net (code "2") (name "B") (node (ref "D1") (pin "2") (pinfunction "A") (pintype "passive")))))')
    d = parse_netlist(net)
    sp = parse_spec({"nets": {"A": ["D1.1"], "B": ["D1.2"]}})
    off = [m for m in run_mutation(sp, d, None)["mutants"] if m["operator"] == "pin_swap"]
    assert off and all(m["classification"] == "ignored" and "net names" in m["reason"] for m in off)
    on = [m for m in run_mutation(sp, d, None, compare_net_names=True)["mutants"] if m["operator"] == "pin_swap"]
    assert on and all(m["classification"] == "genuine" and m["detected"] for m in on)


def test_board_footprint_removed_on_exempt_part_is_out_of_scope():
    sp = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}, "options": {"ignore_parts": ["H*"]}})
    d = parse_netlist('(export (version "E") (components (comp (ref "R1") (value "1k") (footprint "F:R") '
                      '(libsource (lib "L") (part "R"))) (comp (ref "H1") (value "MH") (footprint "F:H") '
                      '(libsource (lib "L") (part "H")))) (nets (net (code "1") (name "A") (node (ref "R1") (pin "1")) '
                      '(node (ref "H1") (pin "1"))) (net (code "2") (name "B") (node (ref "R1") (pin "2")))))')
    b = parse_pcb('(kicad_pcb (version 20260206) (generator "pcbnew") '
                  '(footprint "F:R" (property "Reference" "R1") (pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))) '
                  '(footprint "F:H" (property "Reference" "H1") (pad "1" smd rect (net "A"))))')
    r = run_mutation(sp, d, b, seed=0, cap=60)
    assert r["baseline_clean"]
    rem = {m["description"]: m for m in r["mutants"] if m["operator"] == "board_footprint_removed"}
    assert rem["remove footprint H1 from the board"]["classification"] == "ignored"
    assert rem["remove footprint R1 from the board"]["classification"] == "genuine"
    assert rem["remove footprint R1 from the board"]["detected"]


def test_out_of_scope_mutant_that_is_flagged_is_kept_genuine(monkeypatch, tmp_path):
    import circuitverify.mutate as mu
    sp, d = _singleton(tmp_path)
    monkeypatch.setattr(mu, "_out_of_scope_reason", lambda *a, **k: "forced")
    r = run_mutation(sp, d, None, seed=0, cap=60)
    flagged = [m for m in r["mutants"] if m["detected"]]
    assert flagged and all(m["classification"] != "ignored" for m in flagged)


def test_scope_text_describes_part_added_consistently():
    assert "ignore_parts" in MUTATION_SCOPE and "part_added" in MUTATION_SCOPE
    assert "not stated in the specification" in MUTATION_SCOPE
