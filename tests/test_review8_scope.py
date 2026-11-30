"""Review 8 (B): ignored-mutant reasons name the exclusion that actually applied, and the text report, JSON report,
summary counts and stderr agree when nothing is left to score."""
import json

import pytest

from circuitverify.cli import main
from circuitverify.mutate import run_mutation, summarise
from circuitverify.netlist import parse_netlist
from circuitverify.pcb import parse_pcb
from circuitverify.report import mutate_report, mutate_text
from circuitverify.spec import parse_spec

LIB_URI = "${KICAD10_SYMBOL_DIR}/Device.kicad_sym"


def _singleton(extra_parts="", spec_extra=None, options=None):
    """The Review 7 C1 singleton control (tests/test_review7_scope.py), with optional extra components."""
    net = ('(export (version "E") (components '
           '(comp (ref "C1") (value "100nF") (footprint "Capacitor_SMD:C_0603_1608Metric") '
           '(libsource (lib "Device") (part "C")))' + extra_parts + ') '
           '(libparts (libpart (lib "Device") (part "C") (description "Unpolarized capacitor") '
           '(pins (pin (num "1") (name "~") (type "passive")) (pin (num "2") (name "~") (type "passive"))))) '
           f'(libraries (library (logical "Device") (uri "{LIB_URI}"))) (nets '
           '(net (code "1") (name "A") (node (ref "C1") (pin "1") (pintype "passive"))) '
           '(net (code "2") (name "B") (node (ref "C1") (pin "2") (pintype "passive")))))')
    spec = {"nets": {"A": ["C1.1"], "B": ["C1.2"]}}
    spec.update(spec_extra or {})
    if options:
        spec["options"] = options
    return parse_spec(spec), parse_netlist(net)


def _by_op(result, op):
    return [m for m in result["mutants"] if m["operator"] == op]


def test_replay_occupied_name_fallback_reason():
    sp, d = _singleton('(comp (ref "ZZMUT1") (value "x")) (comp (ref "ZZMUT2") (value "x"))',
                       {"parts": {"ZZMUT1": {}, "ZZMUT2": {}}}, {"ignore_parts": ["CVX*", "CVADD*", "ZZMUT*_*"]})
    added = _by_op(run_mutation(sp, d, None, seed=0, cap=60), "part_added")
    assert added and all(m["classification"] == "ignored" and not m["detected"] for m in added)
    for m in added:
        k = m["description"].split()[3][len("CVX"):]
        assert "every candidate reference" not in m["reason"], m["reason"]
        assert f"no candidate reference outside ignore_parts was free (ZZMUT{k} is already used" in m["reason"]
        assert f"matches ignore_parts 'CVX*'" in m["reason"]


def test_every_candidate_matching_reason_is_kept_when_it_is_true():
    sp, d = _singleton(options={"ignore_parts": ["*"]})
    added = _by_op(run_mutation(sp, d, None, seed=0, cap=60), "part_added")
    assert added and all(m["classification"] == "ignored" and "every candidate reference the part_added operator may "
                         "generate" in m["reason"] and "already used" not in m["reason"] for m in added)


NET_HU = ('(export (version "E") (components (comp (ref "U1") (value "~")) (comp (ref "H1") (value "~"))) (nets '
          '(net (code "1") (name "A") (node (ref "H1") (pin "1"))) (net (code "2") (name "B") (node (ref "U1") (pin "1")))))')


def test_replay_connection_to_an_excluded_pin_is_not_a_name_only_change():
    sp = parse_spec({"nets": {"B": ["U1.1"]}, "options": {"ignore_parts": ["H*"]}})
    r = run_mutation(sp, parse_netlist(NET_HU), None, seed=0, cap=60)
    merged = _by_op(r, "nets_merged")
    moved = [m for m in _by_op(r, "pin_moved") if "U1.1 from B to A" in m["description"]]
    assert merged and moved
    for m in merged + moved:
        assert m["classification"] == "ignored"
        assert "U1.1 is newly connected to H1.1, which is excluded from the comparison" in m["reason"], m["reason"]
        assert "only net names" not in m["reason"] and "renamed" not in m["reason"]
    moved_h = [m for m in _by_op(r, "pin_moved") if "H1.1" in m["description"]]
    assert moved_h and "H1 is not named by the specification and matches ignore_parts 'H*'" in moved_h[0]["reason"]
    val_h = [m for m in _by_op(r, "value_changed") if "of H1" in m["description"]]
    assert val_h and "H1 is not named by the specification" in val_h[0]["reason"]


def test_a_true_name_only_change_still_says_so():
    net = ('(export (version "E") (components (comp (ref "U1") (value "~"))) (nets '
           '(net (code "1") (name "A") (node (ref "U1") (pin "1"))) (net (code "2") (name "B") (node (ref "U1") (pin "2")))))')
    r = run_mutation(parse_spec({"nets": {"A": ["U1.1"], "B": ["U1.2"]}}), parse_netlist(net), None, seed=0, cap=60)
    swaps = _by_op(r, "pin_swap")
    assert swaps and all(m["classification"] == "ignored" and "renamed" in m["reason"]
                         and "net names are not compared" in m["reason"] for m in swaps)


def test_ignore_pins_reason_names_the_glob():
    net = ('(export (version "E") (components (comp (ref "U1") (value "~"))) (nets '
           '(net (code "1") (name "A") (node (ref "U1") (pin "1"))) (net (code "2") (name "B") (node (ref "U1") (pin "2")))))')
    sp = parse_spec({"nets": {"A": ["U1.1"]}, "options": {"ignore_pins": ["U1.2"]}})
    r = run_mutation(sp, parse_netlist(net), None, seed=0, cap=60)
    opened = [m for m in _by_op(r, "pin_open") if "U1.2" in m["description"]]
    assert opened and opened[0]["classification"] == "ignored" and "U1.2 matches ignore_pins 'U1.2'" in opened[0]["reason"]


def test_board_pad_of_exempt_part_reason_names_the_glob():
    sp = parse_spec({"nets": {"B": ["U1.1"]}, "options": {"ignore_parts": ["H*"]}})
    board = parse_pcb('(kicad_pcb (version 20260206) (generator "pcbnew") '
                      '(footprint "X:U" (property "Reference" "U1") (pad "1" smd rect (net "B"))) '
                      '(footprint "X:H" (property "Reference" "H1") (pad "1" smd rect (net "A"))))')
    r = run_mutation(sp, parse_netlist(NET_HU), board, seed=0, cap=60)
    pads = [m for m in r["mutants"] if m["operator"] in ("pad_net_changed", "pad_net_cleared") and "H1.1" in m["description"]]
    assert pads and all(m["classification"] == "ignored" and "board pad H1.1 changed: H1 is not named by the "
                        "specification and matches ignore_parts 'H*'" in m["reason"] for m in pads)


def _write_inputs(tmp_path, spec_text, net_text):
    sp, nt = tmp_path / "spec.yaml", tmp_path / "d.net"
    sp.write_text(spec_text, encoding="utf-8")
    nt.write_text(net_text, encoding="utf-8")
    return str(sp), str(nt)


def test_replay_all_ignored_stderr_text_json_and_summary_agree(tmp_path, capsys):
    sp, nt = _write_inputs(tmp_path, 'nets: {A: [U1.1]}\noptions: {ignore_parts: ["H*"], ignore_pins: ["U1.1"]}\n',
                           '(export (version "E") (components (comp (ref "U1") (value "~")) (comp (ref "H1") (value "~"))) (nets))')
    js = tmp_path / "out.json"
    code = main(["mutate", sp, nt, "--seed", "0", "--max-per-operator", "1", "--fail-under", "1", "--json", str(js)])
    out, err = capsys.readouterr()
    assert code == 2
    msg = "2 mutants generated, none genuine (2 ignored)"
    assert msg in err and "no mutants were generated" not in err
    assert f"Mutation score (genuine mutants only): n/a: {msg}" in out and "0/0" not in out
    rep = json.loads(js.read_text(encoding="utf-8"))
    s = rep["summary"]
    assert (s["all_total"], s["total"], s["score"], len(s["ignored"]), len(s["equivalent"]), len(s["invalid"])) \
        == (2, 0, None, 2, 0, 0)
    assert sum(v["ignored"] for v in s["per_operator"].values()) == 2
    by_id = {m["id"]: m for m in rep["mutants"]}
    for ig in s["ignored"]:
        assert by_id[ig["id"]]["classification"] == "ignored" and by_id[ig["id"]]["reason"] == ig["reason"]
        assert f"{ig['id']}: {ig['description']}  [{ig['reason']}]" in out


def test_no_score_message_with_no_mutants_at_all():
    """A spec needs a non-empty net, so the CLI always generates part_removed mutants; the zero case is a summary."""
    from circuitverify.report import no_score_message
    s = summarise({"mutants": []})
    assert s["score"] is None and no_score_message(s) == "no mutants were generated"


@pytest.mark.parametrize("opts", [None, {"ignore_parts": ["H*"]}])
def test_ignored_reasons_are_identical_in_text_json_and_summary(opts):
    sp = parse_spec({"nets": {"B": ["U1.1"]}, **({"options": opts} if opts else {})} if opts
                    else {"nets": {"B": ["U1.1"], "A": ["H1.1"]}})
    r = run_mutation(sp, parse_netlist(NET_HU), None, seed=0, cap=60)
    s = summarise(r)
    rep = json.loads(json.dumps(mutate_report(r, s, {"files": [], "tool_version": "x", "created_utc": "t"}, {}, False, False)))
    txt = mutate_text(rep)
    ignored = [m for m in rep["mutants"] if m["classification"] == "ignored"]
    assert [i["id"] for i in rep["summary"]["ignored"]] == [m["id"] for m in ignored]
    for m in ignored:
        assert m["reason"].startswith("out of scope: ") and f"[{m['reason']}]" in txt
    if s["score"] is not None:
        assert f"{s['detected']}/{s['total']} detected" in txt
