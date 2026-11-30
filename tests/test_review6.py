"""Review 6: repeated pin entries, board pad polarity labels, ignored pins in the score."""
import json

import pytest

from circuitverify.cli import main
from circuitverify.model import LoadError
from circuitverify.mutate import generate, run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import mutate_report, mutate_text
from circuitverify.spec import parse_spec

LIB_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"


def _net(nodes_a, nodes_b, ref="C1"):
    """Stock Device:C ``ref`` plus a connector J1; ``nodes_a`` / ``nodes_b`` are the raw node texts of nets A / B."""
    return (
        '(export (version "E") (components '
        f'(comp (ref "{ref}") (value "100nF") (footprint "Capacitor_SMD:C_0603_1608Metric") '
        '(libsource (lib "Device") (part "C"))) '
        '(comp (ref "J1") (value "Conn") (footprint "Connector_PinHeader:PinHeader_1x02") '
        '(libsource (lib "Connector_Generic") (part "Conn_01x02")))) '
        '(libparts (libpart (lib "Device") (part "C") (description "Unpolarized capacitor") '
        '(pins (pin (num "1") (name "~") (type "passive")) (pin (num "2") (name "~") (type "passive"))))) '
        f'(libraries (library (logical "Device") (uri "{LIB_URI}"))) (nets '
        f'(net (code "1") (name "A") {" ".join(nodes_a)} (node (ref "J1") (pin "1"))) '
        f'(net (code "2") (name "B") {" ".join(nodes_b)} (node (ref "J1") (pin "2")))))'
    )


def _node(pin, func=None, ptype="passive", ref="C1"):
    f = f' (pinfunction "{func}")' if func is not None else ""
    t = f' (pintype "{ptype}")' if ptype is not None else ""
    return f'(node (ref "{ref}") (pin "{pin}"){f}{t})'


def _board(pad1_extra="", pad2_extra="", ref="C1", extra_pads=""):
    return parse_pcb(
        '(kicad_pcb (version 20260206) (generator "pcbnew") '
        f'(footprint "Capacitor_SMD:C_0603_1608Metric" (property "Reference" "{ref}") '
        f'(pad "1" smd rect (net "A"){pad1_extra}) (pad "2" smd rect (net "B"){pad2_extra}){extra_pads}) '
        '(footprint "Connector_PinHeader:PinHeader_1x02" (property "Reference" "J1") '
        '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))'
    )


SPEC = {"nets": {"A": ["C1.1", "J1.1"], "B": ["C1.2", "J1.2"]}}


def _swaps(d, b, spec=SPEC, **kw):
    sp = parse_spec(spec)
    return [m for m in generate(d, b, seed=0, cap=100, spec=sp, **kw)
            if m.operator in ("pin_swap", "pad_swap") and "C1." in m.description]


def test_clean_control_is_equivalent():
    swaps = _swaps(parse_netlist(_net([_node("1")], [_node("2")])), _board())
    assert len(swaps) == 2 and all(m.classification == "equivalent" for m in swaps)


# ---- B1: repeated pin entries keep every occurrence's information

@pytest.mark.parametrize("order", ["polar_last", "polar_first"])
@pytest.mark.parametrize("func", ["+", "-", "−", "A", "K", "anode", "cathode"])
def test_repeated_node_polarity_label_is_kept_in_either_order(order, func):
    plain, polar = _node("1", "~"), _node("1", func)
    nodes_a = [plain, polar] if order == "polar_last" else [polar, plain]
    d = parse_netlist(_net(nodes_a, [_node("2")]))
    for b in (_board(), None):
        swaps = _swaps(d, b)
        assert swaps and all(m.classification == "genuine" and m.reason for m in swaps), (order, func)


def test_repeated_node_conflicting_pintype_makes_swap_genuine():
    d = parse_netlist(_net([_node("1"), _node("1", ptype="power_in")], [_node("2")]))
    assert all(m.classification == "genuine" and "C1.1" in m.reason for m in _swaps(d, _board()))


def test_repeated_node_conflicting_nonpolar_functions_make_swap_genuine():
    """Two different (non-polarity) pin functions on one pin are an ambiguous definition, not resolved by order."""
    d = parse_netlist(_net([_node("1", "X"), _node("1", "Y")], [_node("2", "X")]))
    swaps = _swaps(d, _board())
    assert swaps and all(m.classification == "genuine" and "different" in m.reason for m in swaps)


def test_repeated_node_metadata_present_once_absent_once_is_a_conflict():
    d = parse_netlist(_net([_node("1"), _node("1", ptype=None)], [_node("2")]))
    assert all(m.classification == "genuine" for m in _swaps(d, _board()))


def test_identical_repeated_stacked_node_still_passes_and_stays_equivalent(tmp_path, capsys):
    """Legitimate stacked-pin output: the same node written twice with identical metadata."""
    text = _net([_node("1"), _node("1")], [_node("2")])
    d = parse_netlist(text)
    assert d.pins[("C1", "1")] == "A" and d.pin_meta[("C1", "1")] == (("", "passive"),)
    assert all(m.classification == "equivalent" for m in _swaps(d, _board()))
    s = tmp_path / "s.yaml"
    n = tmp_path / "n.net"
    s.write_text("nets:\n  A: [C1.1, J1.1]\n  B: [C1.2, J1.2]\n")
    n.write_text(text)
    assert main(["check", str(s), str(n)]) == 0


def test_repeated_node_on_two_nets_still_rejected():
    with pytest.raises(LoadError, match="appears in two nets"):
        parse_netlist(_net([_node("1")], [_node("2"), _node("1")]))


# ---- B2: board pad pinfunction / pintype are polarity evidence

@pytest.mark.parametrize("f1,f2", [("+", "−"), ("+", "-"), ("A", "K"), ("anode", "cathode"), ("+", None), (None, "K")])
def test_board_pad_polarity_labels_make_swap_genuine(f1, f2):
    d = parse_netlist(_net([_node("1")], [_node("2")]))
    e1 = f' (pinfunction "{f1}")' if f1 else ""
    e2 = f' (pinfunction "{f2}")' if f2 else ""
    b = _board(e1, e2)
    swaps = _swaps(d, b)
    assert len(swaps) == 2 and all(m.classification == "genuine" and "board pad" in m.reason for m in swaps), (f1, f2)


def test_board_pad_pintype_non_passive_makes_swap_genuine():
    d = parse_netlist(_net([_node("1")], [_node("2")]))
    b = _board(' (pintype "power_in")', ' (pintype "passive")')
    assert all(m.classification == "genuine" and "board pad" in m.reason for m in _swaps(d, b))


def test_board_and_netlist_metadata_disagreement_makes_swap_genuine():
    d = parse_netlist(_net([_node("1", "X")], [_node("2", "X")]))
    b = _board(' (pinfunction "Y") (pintype "passive")', ' (pinfunction "Y") (pintype "passive")')
    swaps = _swaps(d, b)
    assert swaps and all(m.classification == "genuine" and "disagree" in m.reason for m in swaps)


def test_board_metadata_matching_netlist_stays_equivalent():
    # Review 7: the stock Device:C pins are unnamed, so matching unnamed ("~") functions stay equivalent, while a
    # named function ("X") contradicts the stock libpart and is genuine (it was equivalent before Review 7).
    d = parse_netlist(_net([_node("1", "~")], [_node("2", "~")]))
    b = _board(' (pinfunction "~") (pintype "passive")', ' (pinfunction "~") (pintype "passive")')
    assert all(m.classification == "equivalent" for m in _swaps(d, b))
    d = parse_netlist(_net([_node("1", "X")], [_node("2", "X")]))
    b = _board(' (pinfunction "X") (pintype "passive")', ' (pinfunction "X") (pintype "passive")')
    assert all(m.classification == "genuine" for m in _swaps(d, b))
    assert b.pad_meta[("C1", "1")] == [("X", "passive")]


def test_board_pad_metadata_without_netlist_metadata_is_disagreement():
    d = parse_netlist(_net([_node("1", ptype=None)], [_node("2", ptype=None)]))
    b = _board(' (pintype "passive")', ' (pintype "passive")')
    assert all(m.classification == "genuine" for m in _swaps(d, b))


def test_board_pads_sharing_a_number_with_different_functions_make_swap_genuine():
    d = parse_netlist(_net([_node("1")], [_node("2")]))
    b = _board(' (pintype "passive")', ' (pintype "passive")',
               extra_pads=' (pad "1" smd rect (net "A") (pinfunction "+") (pintype "passive"))')
    assert all(m.classification == "genuine" for m in _swaps(d, b))


def test_board_pad_metadata_is_strict():
    for bad in (' (pinfunction "+" "x")', ' (pinfunction (x))', ' (pinfunction "+") (pinfunction "+")'):
        with pytest.raises(LoadError):
            _board(bad)


def test_review6_b2_end_to_end(tmp_path):
    s, n, p, j = (tmp_path / x for x in ("s.yaml", "n.net", "b.kicad_pcb", "o.json"))
    s.write_text("nets:\n  A: [C1.1, J1.1]\n  B: [C1.2, J1.2]\n")
    n.write_text(_net([_node("1", "~")], [_node("2", "~")]))
    p.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew") '
        '(footprint "Capacitor_SMD:C_0603_1608Metric" (property "Reference" "C1") '
        '(pad "1" smd rect (net "A") (pinfunction "+")) (pad "2" smd rect (net "B") (pinfunction "−"))) '
        '(footprint "Connector_PinHeader:PinHeader_1x02" (property "Reference" "J1") '
        '(pad "1" thru_hole circle (net "A")) (pad "2" thru_hole circle (net "B"))))')
    assert main(["mutate", str(s), str(n), "--pcb", str(p), "--json", str(j)]) == 0
    rep = json.loads(j.read_text())
    sw = [m for m in rep["mutants"] if m["operator"] in ("pin_swap", "pad_swap") and "C1." in m["description"]]
    assert len(sw) == 2 and all(m["classification"] == "genuine" and m["detected"] for m in sw)
    assert rep["summary"]["equivalent"] == []


# ---- B3: mutants whose change is confined to ignored pins are not scored

def _singleton_case(tmp_path, ignore, cmp_names):
    s, n, p, j = (tmp_path / x for x in ("s.yaml", "n.net", "b.kicad_pcb", "o.json"))
    s.write_text("nets:\n  A: [C1.1]\n  B: [C1.2]\noptions:\n  ignore_pins: " + json.dumps(ignore) + "\n")
    n.write_text(
        '(export (version "E") (components (comp (ref "C1") (value "100nF") '
        '(footprint "Capacitor_SMD:C_0603_1608Metric") (libsource (lib "Device") (part "C")))) '
        '(libparts (libpart (lib "Device") (part "C") (description "Unpolarized capacitor") '
        '(pins (pin (num "1") (name "~") (type "passive")) (pin (num "2") (name "~") (type "passive"))))) '
        f'(libraries (library (logical "Device") (uri "{LIB_URI}"))) (nets '
        '(net (code "1") (name "A") (node (ref "C1") (pin "1") (pintype "passive"))) '
        '(net (code "2") (name "B") (node (ref "C1") (pin "2") (pintype "passive")))))')
    p.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew") '
        '(footprint "Capacitor_SMD:C_0603_1608Metric" (property "Reference" "C1") '
        '(pad "1" smd rect (net "A")) (pad "2" smd rect (net "B"))))')
    args = ["mutate", str(s), str(n), "--pcb", str(p), "--json", str(j)] + (["--compare-net-names"] if cmp_names else [])
    assert main(args) == 0
    return json.loads(j.read_text())


@pytest.mark.parametrize("cmp_names", [False, True])
def test_review6_b3_ignored_pins_do_not_change_score(tmp_path, cmp_names, capsys):
    rep = _singleton_case(tmp_path, ["C1.*"], cmp_names)
    text = capsys.readouterr().out
    s = rep["summary"]
    sw = [m for m in rep["mutants"] if m["operator"] in ("pin_swap", "pad_swap")]
    # without name comparison the stock-capacitor swaps are equivalent (precedence: equivalent before ignored); with it,
    # they change compared net names only through ignored pins, so they are ignored. Neither is in the score.
    want = "ignored" if cmp_names else "equivalent"
    assert len(sw) == 2 and all(m["classification"] == want and m["reason"] for m in sw)
    assert all(m["classification"] in ("ignored", "invalid") for m in rep["mutants"]
               if m["operator"] in ("pin_moved", "pin_open", "pad_net_changed", "pad_net_cleared", "pad_removed"))
    assert s["ignored"] and (not cmp_names or {m["id"] for m in s["ignored"]} >= {m["id"] for m in sw})
    assert s["total"] + len(s["equivalent"]) + len(s["invalid"]) + len(s["ignored"]) == s["all_total"]
    assert sum(v["ignored"] for v in s["per_operator"].values()) == len(s["ignored"])
    assert "ignored" in text and f"{s['detected']}/{s['total']}" in text
    for m in s["ignored"]:
        assert m["id"] in text


@pytest.mark.parametrize("cmp_names", [False, True])
def test_review6_b3_score_same_with_and_without_compare_net_names(tmp_path, cmp_names):
    a = _singleton_case(tmp_path, ["C1.*"], False)["summary"]
    b = _singleton_case(tmp_path, ["C1.*"], cmp_names)["summary"]
    assert (a["detected"], a["total"]) == (b["detected"], b["total"])


def test_review6_b3_partially_ignored_swap_stays_genuine():
    """A swap that changes the net of a compared pin is scored (and detected) even if the other pin is ignored."""
    d = parse_netlist(_net([_node("1")], [_node("2")]))
    spec = {"nets": SPEC["nets"], "options": {"ignore_pins": ["C1.2"]}}
    sp = parse_spec(spec)
    ms = [m for m in generate(d, None, seed=0, cap=100, spec=sp) if m.operator == "pin_swap" and "C1." in m.description]
    assert ms and all(m.classification in ("genuine", "equivalent") for m in ms)
    r = run_mutation(sp, d, None, seed=0, cap=100)
    ign = summarise(r)["ignored"]
    # moving / opening the ignored pin alone is invisible by declaration
    assert any("C1.2" in m["description"] and m["id"].startswith(("pin_moved", "pin_open")) for m in ign)
    assert not any("C1.1" in m["description"] and m["id"].startswith(("pin_moved", "pin_open")) for m in ign)


def test_review6_b3_merge_into_ignored_only_net_is_ignored():
    """Merging a net whose pins are all ignored leaves every compared pin's net unchanged: not scored."""
    text = (
        '(export (version "E") (components '
        '(comp (ref "R1") (value "1k") (footprint "F:R")) (comp (ref "TP1") (value "TP") (footprint "F:TP"))) (nets '
        '(net (code "1") (name "A") (node (ref "R1") (pin "1"))) '
        '(net (code "2") (name "B") (node (ref "R1") (pin "2"))) '
        '(net (code "3") (name "T") (node (ref "TP1") (pin "1")))))')
    d = parse_netlist(text)
    for cmp_names in (False, True):
        sp = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"], "T": ["TP1.1"]},
                         "options": {"ignore_pins": ["TP1.*"], "compare_net_names": cmp_names}})
        r = run_mutation(sp, d, None, seed=0, cap=100)
        merges = {m["description"]: m["classification"] for m in r["mutants"] if m["operator"] == "nets_merged"}
        assert merges["merge net T into net A"] == "ignored"
        assert merges["merge net T into net B"] == "ignored"
        assert merges["merge net B into net A"] == "genuine"


def test_review6_b3_ignore_parts_pin_mutants_not_scored():
    text = (
        '(export (version "E") (components '
        '(comp (ref "R1") (value "1k") (footprint "F:R")) (comp (ref "H1") (value "MH") (footprint "F:H"))) (nets '
        '(net (code "1") (name "A") (node (ref "R1") (pin "1")) (node (ref "H1") (pin "1"))) '
        '(net (code "2") (name "B") (node (ref "R1") (pin "2")) (node (ref "H1") (pin "2")))))')
    d = parse_netlist(text)
    sp = parse_spec({"nets": {"A": ["R1.1"], "B": ["R1.2"]}, "options": {"ignore_parts": ["H*"]}})
    r = run_mutation(sp, d, None, seed=0, cap=100)
    by = {m["description"]: m["classification"] for m in r["mutants"]}
    assert by["swap pins H1.1 (A) and H1.2 (B)"] == "ignored"
    s = summarise(r)
    assert all("H1" not in m["description"] for m in r["mutants"]
               if m["classification"] == "genuine" and m["operator"] in ("pin_swap", "pin_moved", "pin_open"))
    rep = mutate_report(r, s, {"tool_version": "x", "created_utc": "t", "files": []}, {}, False, False)
    assert "Ignored mutants" in mutate_text(rep)
