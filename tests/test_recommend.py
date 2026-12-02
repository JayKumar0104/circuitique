"""Recommendations: which independent fact would close an observed gap. Reports are built by hand (their analysis by the coverage
module's own ``analyse``) or made by real runs on the public examples; every expectation is reasoned from what the records and the
project state, never copied from the output."""
import copy
import importlib.util
import json
import re
from pathlib import Path
import shutil

import pytest
import yaml

from circuitique.cli import main
from circuitique.model import LoadError
from circuitique.verify import kicad_cli, recommend as R
from circuitique.verify.coverage import analyse
from circuitique.verify.project import Intent, Project, load_project

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
COLS = ["structural_netlist", "simulation", "bom", "placement", "drc", "ratings"]
TITLES = {"structural_netlist": "structural netlist", "simulation": "simulation", "bom": "BOM consistency", "placement": "placement", "drc": "DRC",
          "ratings": "ratings"}


def rec(mid, parts=(), where="design", aspects=("value",), category="design", description=None, observed=(), verdicts=None, **cells):
    """A mutant record as coverage writes it; a cell given as 'missed:S-NET' names the requirements of that cell."""
    out = {}
    for c in COLS:
        o, _, reqs = cells.get(c, "out_of_scope").partition(":")
        out[c] = {"outcome": o, "in_scope": o in ("detected", "withheld", "missed", "noted", "error"), **({"requirements": reqs.split(",")} if reqs else {})}
    return {"id": mid, "operator": mid.split(":")[0], "category": category, "state": "executed", "defect_class": mid.split(":")[0],
            "description": description or mid, "parts": list(parts), "aspects": list(aspects), "where": where, "observed": list(observed),
            "cells": out, "verdicts": verdicts or {}}


def coverage_report(records, reqs=None, stated=None, engines=(("structural", "completed"),), not_passing=()):
    reqs = reqs or {"S-NET": ("structural_netlist", "structure.netlist", "pass")}
    base = {r: {"verdict": v} for r, (_c, _k, v) in reqs.items()}
    return {"format": 2, "tool": "circuitique", "kind": "coverage", "project": "demo", "cancelled": False, "originals_unchanged": True,
            "columns": [{"key": c, "title": TITLES[c], "requirements": [r for r, x in reqs.items() if x[0] == c],
                         "passing": [r for r, x in reqs.items() if x[0] == c and x[2] == "pass"]} for c in COLS],
            "baseline": {"stated": stated if stated is not None else {k: [v] for _c, k, v in reqs.values()},
                         "engines": [{"engine": e, "status": s} for e, s in engines], "not_passing": list(not_passing)},
            "mutants": records, "analysis": analyse(records, COLS, base, {r: x[0] for r, x in reqs.items()}, {})}


def texts(recs) -> str:
    return json.dumps(recs)


def mutants_of(recs) -> set:
    return {e["mutant"] for r in recs for e in r["evidence"] if e.get("mutant")}


def on_mutants(recs) -> list:
    """The recommendations about defects (a requirement that never failed is a recommendation about the requirement)."""
    return [r for r in recs if mutants_of([r])]


def project_at(tmp_path, spec=None, intent="circuitique_intent: 1\nrequirements:\n  - {id: S-NET, kind: structure.netlist}\n", arts=None,
               extra="") -> Project:
    d = tmp_path / "proj"
    d.mkdir(exist_ok=True)
    arts = dict(arts or {})
    if spec is not None:
        (d / "spec.yaml").write_text(spec)
        arts.setdefault("spec", "spec.yaml")
    (d / "intent.yaml").write_text(intent)
    (d / "project.yaml").write_text("circuitique_project: 1\nname: demo\nintent: intent.yaml\nartifacts:" + (
        "\n" + "".join(f"  {k}: {v}\n" for k, v in arts.items()) if arts else " {}\n") + extra)
    return load_project(str(d / "project.yaml"))


# ---- value, footprint and connection gaps of the design

VALUE_RECORDS = [
    # R10 and C10: their value changed in every artifact; the specification compares only stated values, so S-NET missed it
    rec("value_x10:R10", ["R10"], description="R10 value 10k -> 100k in every artifact", structural_netlist="missed:S-NET", simulation="missed:F1"),
    rec("value_x10:C10", ["C10"], description="C10 value 4n7 -> 47n in every artifact", structural_netlist="missed:S-NET"),
    rec("footprint_changed:C2", ["C2"], aspects=("footprint",), description="C2 footprint C_0603 -> C_0805", structural_netlist="missed:S-NET"),
    # noticed: a failing requirement, so no gap
    rec("value_x10:R1", ["R1"], description="R1 value 1k -> 10k", structural_netlist="detected:S-NET", verdicts={"S-NET": "fail"}),
    # noticed only by a check outside its declared scope: still noticed, so no gap either
    rec("value_div10:R2", ["R2"], description="R2 value 1k -> 100", drc="detected_outside:K-DRC", verdicts={"K-DRC": "fail"}),
    # a pass withheld without a diagnosis: never a detection, so a gap
    rec("value_plus20pct:R3", ["R3"], description="R3 value 1k -> 1.2k", simulation="withheld:F1"),
]
VALUE_REQS = {"S-NET": ("structural_netlist", "structure.netlist", "pass"), "F1": ("simulation", "sim.voltage", "pass"),
              "K-DRC": ("drc", "drc.clean", "pass")}


def test_unnoticed_value_changes_ask_for_the_intended_value_and_never_state_one():
    rep = coverage_report(VALUE_RECORDS, VALUE_REQS, engines=(("structural", "completed"), ("ngspice", "unavailable")))
    recs = R.from_coverage(rep)
    value = next(r for r in recs if r["missing_information"].startswith("the intended value"))
    # R10, C10 (missed) and R3 (withheld) are the value changes no check noticed: 3 defects, one recommendation
    assert value["category"] == "missing_requirement" and value["requirement_kind"] == "structure.netlist"
    assert value["affects"]["parts"] == ["C10", "R10", "R3"] and value["addresses"] == 3 and value["priority"]["uncovered_defects"] == 3
    assert {e["mutant"]: e["outcome"] for e in value["evidence"]} == {"value_x10:R10": "missed", "value_x10:C10": "missed",
                                                                       "value_plus20pct:R3": "withheld"}
    assert value["targeted_test"] == ("circuitique coverage project.yaml --select part=C10,R10,R3 "
                                      "--select operator=value_plus20pct,value_x10")
    fp = next(r for r in recs if r["missing_information"].startswith("the intended footprint"))
    assert fp["affects"]["parts"] == ["C2"] and fp["priority"]["uncovered_defects"] == 1
    # the detected and the detected-outside mutants are no gap, and the withheld one is never called detected
    assert not {"value_x10:R1", "value_div10:R2"} & mutants_of(recs)
    assert all(e.get("outcome") != "detected" for r in recs for e in r["evidence"])
    # no value of the design reaches a template or a text, every value in a template is a placeholder
    for r in recs:
        for word in ("10k", "100k", "4n7", "47n", "C_0603", "C_0805", "1.2k"):
            assert word not in json.dumps({k: r[k] for k in ("template", "gap", "why", "missing_information", "targeted_test")})
    t = yaml.safe_load(value["template"])
    assert t == {"parts": {p: {"value": f"<ENGINEER: intended value of {p}, from the design intent>"} for p in ("C10", "R10", "R3")}}
    # ordering: 3 uncovered defects before 1
    assert [r["id"] for r in recs][:2] == ["R1", "R2"] and recs[0] is value and recs[1] is fp


def test_the_project_turns_a_value_the_specification_states_into_an_unexplained_miss(tmp_path):
    # the specification states R10's value but not C10's; S-NET still passed on both changes
    p = project_at(tmp_path, spec="parts:\n  R10: {value: 10k}\n  C10: {}\n  C2: {footprint: 'C_0603'}\nnets:\n  N: [R10.1]\n")
    recs = R.from_coverage(coverage_report(VALUE_RECORDS[:3], VALUE_REQS), p)
    unexplained = {tuple(r["affects"]["parts"]): r for r in recs if r["category"] == "unexplained_miss"}
    # R10's value and C2's footprint are stated, so their unnoticed changes are unexplained misses, never missing requirements
    assert set(unexplained) == {("R10",), ("C2",)} and all(r["template"] is None for r in unexplained.values())
    assert "simulation, structural netlist did not notice" in unexplained[("R10",)]["missing_information"]      # both missed it
    missing = [r for r in recs if r["category"] == "missing_requirement"]
    assert [r["affects"]["parts"] for r in missing] == [["C10"]]


def test_a_part_excluded_by_ignore_parts_is_a_question_of_scope(tmp_path):
    p = project_at(tmp_path, spec="parts:\n  X1: {}\nnets:\n  N: [X1.1]\noptions: {ignore_parts: ['R1*']}\n")
    recs = on_mutants(R.from_coverage(coverage_report([VALUE_RECORDS[0]], VALUE_REQS), p))
    assert [(r["category"], r["affects"]["parts"]) for r in recs] == [("requirement_scope", ["R10"])]
    assert "R1*" in recs[0]["gap"]


def test_an_unnoticed_supply_connection_asks_for_the_net_of_the_pins_not_their_peers(tmp_path):
    m = rec("power_symbol_deleted:x.kicad_sch:+5V-10", ["U1"], aspects=("connectivity",), description="one power symbol '+5V' deleted",
            observed=["U1.5: /+5V -> unconnected-(U1-Pad5)"], structural_netlist="missed:S-NET")
    # the specification does not name U1 at all, so none of its pins is compared
    p = project_at(tmp_path, spec="parts:\n  R1: {value: 1k}\nnets:\n  A: [R1.1]\n  B: [R1.2]\n")
    (r,) = on_mutants(R.from_coverage(coverage_report([m], VALUE_REQS), p))
    assert r["category"] == "missing_requirement" and r["affects"]["pins"] == ["U1.5"] and "supply connection" in r["gap"]
    t = yaml.safe_load(r["template"])
    assert t["parts"] == {"U1": {}} and list(t["nets"].values()) == [["U1.5", "<ENGINEER: the other pins of that net>"]]
    # the operator's subject is the power symbol's net, so that is how the targeted test selects it (pin= would select nothing)
    assert "+5V" not in r["template"] and r["targeted_test"].endswith("--select net=/+5V --select operator=power_symbol_deleted")


# ---- manufacturing gaps

def test_a_bom_column_left_out_of_compare_is_a_scope_question(tmp_path):
    # the pilot's case: U1's comment edited in the BOM only; M-BOM compares footprint and quantity, not value
    intent = "circuitique_intent: 1\nrequirements:\n  - {id: M-BOM, kind: mfg.bom_consistency, compare: [footprint, quantity]}\n"
    p = project_at(tmp_path, intent=intent)
    m = rec("bom_value:U1", ["U1"], where="bom", aspects=("value", "freshness"), category="inconsistency",
            description="BOM row of U1: Comment 'OPA1' -> 'OPA1X'", bom="missed:M-BOM")
    reqs = {"M-BOM": ("bom", "mfg.bom_consistency", "pass")}
    (r,) = on_mutants(R.from_coverage(coverage_report([m], reqs, engines=(("manufacturing", "completed"),)), p))
    assert (r["category"], r["requirement_kind"], r["affects"]["requirements"]) == ("requirement_scope", "mfg.bom_consistency", ["M-BOM"])
    assert yaml.safe_load(r["template"]) == {"requirements": [{"id": "M-BOM", "kind": "mfg.bom_consistency", "compare": ["footprint", "quantity", "value"]}]}
    assert "OPA1" not in json.dumps(r) and r["priority"]["concern"] == "artifact consistency"
    assert r["priority"]["deliberate_exclusion"] and "on purpose" in r["why"] and "confirmed" in r["why"]
    # without the project the compare list is not known: the same class, saying what was not checked, and not called a choice
    (r2,) = on_mutants(R.from_coverage(coverage_report([m], reqs)))
    assert r2["category"] == "requirement_scope" and "not checked" in r2["gap"] and not r2["priority"]["deliberate_exclusion"]
    # compared, and still passing: nothing the project states explains it
    p3 = project_at(tmp_path, intent=intent.replace("[footprint, quantity]", "[value, footprint]"))
    (r3,) = on_mutants(R.from_coverage(coverage_report([m], reqs), p3))
    assert r3["category"] == "unexplained_miss"


PLACEMENT = [rec("placement_rot180:J1", ["J1"], where="placement", aspects=("orientation", "freshness"), category="inconsistency",
                 description="placement row of J1: rotated by 180 degrees (90.000000 -> 270.000000)"),
             rec("placement_anchor:J3", ["J3"], where="placement", aspects=("position", "freshness"), category="inconsistency",
                 description="placement row of J3 gives the footprint anchor instead of the body centre")]


def test_placement_rows_no_requirement_compares_ask_for_the_assemblers_convention():
    # no placement requirement: both defects met nothing in scope
    recs = R.from_coverage(coverage_report(PLACEMENT, VALUE_REQS))
    (r,) = recs
    assert (r["category"], r["requirement_kind"], r["affects"]["parts"], r["priority"]["uncovered_defects"]) == (
        "missing_requirement", "mfg.placement_position", ["J1", "J3"], 2)
    t = yaml.safe_load(r["template"])
    rules = t["manufacturing"]["placement"]["parts"]
    assert set(rules) == {"J1", "J3"} and all(v.startswith("<ENGINEER:") for rule in rules.values() for v in rule.values())
    for word in ("90.0", "270", "180"):
        assert word not in r["template"]
    assert r["targeted_test"] == ("circuitique coverage project.yaml --select part=J1,J3 --select artifact=placement "
                                  "--select operator=placement_anchor,placement_rot180")


def test_placement_rows_a_requirement_leaves_out_are_a_scope_question(tmp_path):
    intent = "circuitique_intent: 1\nrequirements:\n  - {id: M-POS, kind: mfg.placement_position, parts: [R1, C1]}\n"
    p = project_at(tmp_path, intent=intent)
    records = [{**m, "cells": {**m["cells"], "placement": {"outcome": "missed", "in_scope": True, "requirements": ["M-POS"]}}} for m in PLACEMENT]
    (r,) = on_mutants(R.from_coverage(coverage_report(records, {"M-POS": ("placement", "mfg.placement_position", "pass")}), p))
    assert r["category"] == "requirement_scope" and "M-POS compares only the parts it names" in r["why"]
    # a placement requirement that does not pass before anything changed could notice nothing: resolve that first
    bad = coverage_report(PLACEMENT, {"M-POS": ("placement", "mfg.placement_position", "not_verified")},
                          not_passing=[{"id": "M-POS", "kind": "mfg.placement_position", "verdict": "not_verified", "reason": "x"}])
    (r2,) = R.from_coverage(bad, p)
    assert r2["category"] == "requirement_scope" and "M-POS does not pass on the unmutated project" in r2["why"]


# ---- ratings

def test_a_lowered_rating_nothing_noticed():
    m = rec("rating_lowered:C5", ["C5"], aspects=("rating",), description="C5 Voltage 50V -> 6.3V in every artifact", ratings="missed:RV_C1")
    (r,) = on_mutants(R.from_coverage(coverage_report([m], {"RV_C1": ("ratings", "rating.voltage", "pass")})))
    assert r["category"] == "missing_requirement" and r["requirement_kind"] == "rating.voltage"
    t = yaml.safe_load(r["template"])
    assert t["components"]["C5"]["voltage"]["absolute_maximum"].startswith("<ENGINEER:") and "50V" not in r["template"] and "6.3" not in r["template"]


def test_a_lowered_rating_its_own_requirement_passed_asks_for_the_worst_case_condition(tmp_path):
    intent = ("circuitique_intent: 1\nscenarios: {full: {}}\nrequirements:\n"
              "  - {id: RV_C5, kind: rating.voltage, scenario: full, part: C5, rating_from: field, derating: 80 %}\n")
    p = project_at(tmp_path, intent=intent)
    m = rec("rating_lowered:C5", ["C5"], aspects=("rating",), ratings="missed:RV_C5")
    (r,) = on_mutants(R.from_coverage(coverage_report([m], {"RV_C5": ("ratings", "rating.voltage", "pass")}), p))
    assert (r["category"], r["priority"]["concern"], r["affects"]["requirements"]) == ("inadequate_scenario", "scenario", ["RV_C5"])
    for word in ("irrelevant", "does not matter", "harmless"):
        assert word not in json.dumps(r).lower()


def verify_report(results, lineage=(), findings=(), engines=(("structural", "completed"), ("ngspice", "completed"))):
    reqs = [{"id": i, "kind": k, "text": "", "source": "", "scenario": None, "params": p, "verdict": v, "reason": why, "engine": "ngspice",
             "validity": "valid", "status": st, "measurements": [], "limits": {}, "scope": {}, "caveats": [], "evaluation": ev}
            for i, k, p, v, why, st, ev in results]
    return {"format": 1, "tool": "circuitique", "version": "0", "project": {"name": "demo"}, "requirements": reqs,
            "engines": [{"engine": e, "status": s} for e, s in engines], "findings": list(findings), "lineage_warnings": list(lineage),
            "notes": [], "missing_artifacts": [], "outcome": "incomplete", "counts": {}}


def gap(layer, fact, how="state it", withholds="a pass"):
    other = "scenario" if layer == "model" else "model"
    return {"execution": {"state": "established"}, layer: {"state": "not_established", "missing": [{"fact": fact, "how": how, "withholds": withholds}]},
            other: {"state": "established"}}


def test_verification_gaps_rating_data_and_currency():
    results = [
        # the pilot's case: no rating field in the design, so the rating requirement is not verified
        ("RV_C1", "rating.voltage", {"part": "C1", "rating_from": "field"}, "not_verified", "C1 has no Voltage field in the actual design", "completed", {}),
        # one model fact withholds two requirements: one recommendation addressing both
        ("E1", "sim.voltage", {"at": "J3.1"}, "indeterminate", "x", "completed", gap("model", "the model of U2 assumes what this requirement asks")),
        ("E1_low", "sim.voltage", {"at": "J3.1"}, "indeterminate", "x", "completed", gap("model", "the model of U2 assumes what this requirement asks")),
        ("E7", "sim.settling_time", {"at": "J3.2"}, "indeterminate", "x", "completed", gap("scenario", "the window ends before the response")),
        # passes, failures and a tool that did not run say nothing about missing facts
        ("E2", "sim.voltage", {}, "pass", "ok", "completed", gap("model", "never shown")),
        ("E3", "sim.voltage", {}, "fail", "low", "completed", gap("scenario", "never shown either")),
        ("E4", "sim.voltage", {}, "not_verified", "ngspice is not installed", "unavailable", {}),
    ]
    lineage = ["nothing established that the bom file was exported from the current schematic"]
    res = R.recommend(verify_report(results, lineage))
    recs = res["recommendations"]
    by = {r["category"]: r for r in recs}
    rating = next(r for r in recs if r["requirement_kind"] == "rating.voltage")
    assert rating["category"] == "missing_requirement" and rating["affects"]["parts"] == ["C1"] and "25" not in rating["template"]
    t = yaml.safe_load(rating["template"].split("\n", 2)[2])     # after the two comment lines
    assert t["components"]["C1"]["source"].startswith("<ENGINEER:")
    assert by["incomplete_model"]["affects"]["requirements"] == ["E1", "E1_low"] and by["incomplete_model"]["addresses"] == 2
    assert by["inadequate_scenario"]["affects"]["requirements"] == ["E7"]
    assert by["artifact_currency"]["requirement_kind"] == "artifact.bom_current"
    assert "never shown" not in texts(recs) and "E4" not in texts(recs)
    assert any("E4" in n for n in res["notes"]) and any("E3" in n and "finding about the design" in n for n in res["notes"])
    # nothing was observed on a mutant, so nothing claims an uncovered defect
    assert all(r["priority"]["uncovered_defects"] == 0 and r["basis"] == "observed" for r in recs)


# ---- structural mutation reports

def mutate_report(mutants, spec="spec.yaml"):
    return {"command": "mutate", "baseline": "PASS", "seed": 3, "cap_per_operator": 5, "options": {"compare_net_names": False},
            "identity": {"files": [{"path": spec, "role": "spec"}, {"path": "x.net", "role": "netlist"}]},
            "summary": {"invalid": [m for m in mutants if m["classification"] == "invalid"]}, "mutants": mutants}


def mm(mid, cls, reason="", detected=False, description="d"):
    return {"id": mid, "operator": mid.rsplit("-", 1)[0], "description": description, "classification": cls, "reason": reason, "detected": detected}


def test_ignored_mutants_of_a_structural_report():
    rep = mutate_report([
        mm("value_changed-001", "ignored", "out of scope: value of R104: the specification does not state a value for R104, so no check compares it; "
                                           "no enabled check reads anything it changes", description="change value of R104: '2k 0.1%' -> '2k 0.1'"),
        mm("value_changed-002", "ignored", "out of scope: value of R105: the specification does not state a value for R105, so no check compares it; "
                                           "no enabled check reads anything it changes", description="change value of R105: '10k' -> '100kΩ'"),
        mm("footprint_changed-001", "ignored", "out of scope: footprint of C9: the specification does not state a footprint for C9, so no check "
                                               "compares it; no enabled check reads anything it changes"),
        mm("part_removed-001", "ignored", "out of scope: removed part H1: H1 is not named by the specification and matches ignore_parts 'H*', so it "
                                          "and its pins are not compared; no enabled check reads anything it changes"),
        mm("pin_swap-001", "ignored", "out of scope: net of U1.1 renamed (A -> B) with the same connections; net names are not compared "
                                      "(compare_net_names is off; connectivity is compared as a partition); no enabled check reads anything it changes"),
        mm("footprint_changed-002", "genuine", "", detected=False, description="change footprint of J1: 'Lib:X' -> 'Other:X'"),
        mm("pin_open-001", "genuine", "", detected=True),
        mm("pin_swap-002", "equivalent", "swap of the two pins of symmetric two-terminal part C1: the circuit is the same", detected=True),
        mm("value_changed-003", "invalid", "no change", detected=False),
    ])
    recs = R.from_mutation(rep)
    by = {(r["category"], r["missing_information"]): r for r in recs}
    value = by[("missing_requirement", "the intended value of each listed part, from the design intent")]
    assert value["affects"]["parts"] == ["R104", "R105"] and value["priority"]["uncovered_defects"] == 2
    assert value["targeted_test"] == "circuitique mutate spec.yaml x.net --seed 3 --max-per-operator 5 --json after.json"
    assert "2k" not in json.dumps(value) and "10k" not in json.dumps(value)        # the descriptions carry the design's values
    assert "exact text" in value["why"]          # a value with a tolerance written into it
    assert by[("missing_requirement", "the intended footprint of each listed part, from the design intent")]["affects"]["parts"] == ["C9"]
    scope = [r for r in recs if r["category"] == "requirement_scope"]
    assert sorted(r["missing_information"] for r in scope) == [
        "whether the net names are part of the design intent", "whether the parts that ignore_parts excludes are meant to be outside the comparison"]
    (miss,) = [r for r in recs if r["category"] == "unexplained_miss"]
    assert miss["affects"]["parts"] == ["J1"] and miss["evidence"][0]["mutant"] == "footprint_changed-002"
    # detected, equivalent and invalid mutants are no gap; every ignored or undetected mutant is addressed once
    assert not {"pin_open-001", "pin_swap-002", "value_changed-003"} & mutants_of(recs)
    assert sum(r["priority"]["uncovered_defects"] for r in recs) == 6


def test_a_structural_report_whose_baseline_fails_gives_nothing_but_a_note():
    rep = {**mutate_report([]), "baseline": "FAIL"}
    res = R.recommend(rep)
    assert res["recommendations"] == [] and "does not pass" in res["notes"][0]


# ---- the project file alone

def test_general_recommendations_rank_after_observed_ones(tmp_path):
    intent = ("circuitique_intent: 1\nscenarios: {s: {}}\nrequirements:\n  - {id: S-NET, kind: structure.netlist}\n"
              "  - {id: F1, kind: sim.voltage, scenario: s, at: U1.1, min: 1 V}\n")
    for f in ("x.net", "x.kicad_sch", "x.kicad_pcb", "bom.csv"):
        (tmp_path / "proj").mkdir(exist_ok=True)
        (tmp_path / "proj" / f).write_text("")
    p = project_at(tmp_path, spec="parts:\n  U1: {value: OPA1}\n  J1: {footprint: 'Conn:J'}\nnets:\n  N: [U1.1, J1.1]\n", intent=intent,
                   arts={"netlist": "x.net", "schematic": "x.kicad_sch", "board": "x.kicad_pcb", "bom": "bom.csv"})
    general = R.from_configuration(p)
    kinds = {r["requirement_kind"]: r for r in general}
    # the BOM is named and nothing compares it with its source; the board is named and nothing shows it implements the simulated netlist;
    # the netlist is named and nothing shows that it is an export of the schematic; J1 has no value in the specification
    assert kinds["artifact.bom_current"]["category"] == "artifact_currency"
    assert kinds["artifact.netlist_current"]["category"] == "artifact_currency"
    assert yaml.safe_load(kinds["drc.connected"]["template"].split("\n", 1)[1])["requirements"] == [
        {"id": "<ENGINEER: id>", "kind": k} for k in ("drc.connected", "drc.clean", "drc.parity")]
    stated = {r["missing_information"].split()[2]: r["affects"]["parts"] for r in general if r["requirement_kind"] == "structure.netlist"}
    assert stated == {"value": ["J1"], "footprint": ["U1"]}       # U1 has no footprint in the specification, J1 no value
    assert all(r["basis"] == "general" and r["priority"]["concern"] == "configuration" and r["priority"]["uncovered_defects"] == 0 for r in general)
    merged = R.merge(R.from_coverage(coverage_report(PLACEMENT, VALUE_REQS), p), general, project=p)
    assert merged[0]["basis"] == "observed" and all(r["basis"] == "general" for r in merged[1:])
    assert [r["id"] for r in merged] == [f"R{i}" for i in range(1, len(merged) + 1)] and not any(k.startswith("_") for r in merged for k in r)


def test_duplicates_are_grouped_but_observed_and_general_stay_apart(tmp_path):
    # C10's value: unnoticed on a mutant, and also not stated in the specification; J9's and J10's values are only not stated
    p = project_at(tmp_path, spec="parts:\n  C10: {}\n  J9: {}\n  J10: {}\nnets:\n  N: [C10.1, J9.1, J10.1]\n")
    merged = R.merge(R.from_coverage(coverage_report([VALUE_RECORDS[1]], VALUE_REQS), p), R.from_configuration(p), project=p)
    values = {r["basis"]: r for r in merged if r["missing_information"].startswith("the intended value")}
    assert set(values) == {"observed", "general"}
    observed, general = values["observed"], values["general"]
    # the observed one lists only what a mutant shows: C10's missing statement is that gap, with the mutant as its evidence
    assert observed["origins"] == ["coverage"] and observed["affects"]["parts"] == ["C10"] and observed["addresses"] == 1
    assert [e.get("mutant") for e in observed["evidence"]] == ["value_x10:C10"] and observed["priority"]["uncovered_defects"] == 1
    assert yaml.safe_load(observed["template"]) == {"parts": {"C10": {"value": "<ENGINEER: intended value of C10, from the design intent>"}}}
    assert "J9" not in json.dumps(observed)
    # the statements no mutant touched are one general recommendation of their own, after the observed one
    assert general["origins"] == ["configuration"] and general["affects"]["parts"] == ["J10", "J9"] and general["addresses"] == 2
    assert general["priority"]["uncovered_defects"] == 0 and merged.index(observed) < merged.index(general)
    # recommendations read back from JSON are joined by category, kind, missing information and basis
    again = R.merge(json.loads(json.dumps(merged)), json.loads(json.dumps(merged)))
    assert len(again) == len(merged) and [r["basis"] for r in again] == [r["basis"] for r in merged]
    assert again[0]["evidence"] == merged[0]["evidence"]


def test_critical_parts_come_first_among_equals(tmp_path):
    records = [rec("value_x10:R10", ["R10"], structural_netlist="missed:S-NET"),
               rec("footprint_changed:C2", ["C2"], aspects=("footprint",), structural_netlist="missed:S-NET")]
    rep = coverage_report(records, VALUE_REQS)
    plain = R.from_coverage(rep)
    assert plain[0]["affects"]["parts"] == ["C2"]          # equal counts and concern: the key decides (footprint before value)

    class Marked:                                           # a loaded project with the section, as project.py will give it
        def __init__(self, project, critical):
            self.__dict__.update(vars(project))
            self.coverage = {"critical": critical}

        def artifact(self, role):
            return self.artifacts.get(role)
    p = project_at(tmp_path, spec="parts:\n  X1: {}\nnets:\n  N: [X1.1]\n")
    marked = R.from_coverage(rep, Marked(p, {"R1-R10": "sets the gain"}))
    assert marked[0]["affects"]["parts"] == ["R10"] and marked[0]["priority"]["critical"] == [{"part": "R10", "reason": "sets the gain"}]
    # the section as written in the project file, read when the loaded project does not carry it
    raw = Project("demo", str(tmp_path), str(tmp_path / "raw.yaml"), intent=Intent())
    (tmp_path / "raw.yaml").write_text("circuitique_project: 1\nname: demo\nartifacts: {}\ncoverage:\n  critical: {C2: polarised}\n")
    assert R.critical_parts(raw) == {"C2": "polarised"}
    assert R.critical_parts(None) == {} and R.critical_parts(Project("x", str(tmp_path))) == {}


# ---- the entry point, determinism and the command line

def test_report_kinds_and_determinism():
    rep = coverage_report(VALUE_RECORDS + PLACEMENT, VALUE_REQS)
    before = copy.deepcopy(rep)
    a = R.recommend(rep)
    assert rep == before                                    # nothing in the report changes, no verdict and no count
    shuffled = {**rep, "analysis": {**rep["analysis"], "residual": list(reversed(rep["analysis"]["residual"]))}}
    assert json.dumps(R.recommend(shuffled)) == json.dumps(a)
    assert R.report_kind(rep) == "coverage" and R.report_kind(mutate_report([])) == "mutation" and R.report_kind(verify_report([])) == "verification"
    for bad in ({}, [], {"kind": "recommendations"}, {"tool": "circuitique"}):
        with pytest.raises(LoadError):
            R.report_kind(bad)
    with pytest.raises(LoadError):
        R.from_mutation(rep)
    text = R.render_text(a)
    assert text.index("Observed") < text.index("R1 ") and "None states a value" in text


def test_templates_are_yaml_whose_values_are_placeholders():
    recs = R.from_coverage(coverage_report(VALUE_RECORDS + PLACEMENT, VALUE_REQS)) + R.from_mutation(mutate_report([
        mm("value_changed-001", "ignored", "out of scope: value of R1: the specification does not state a value for R1, so no check compares it")]))

    def leaves(x):
        if isinstance(x, dict):
            for k, v in x.items():
                yield from leaves(k)
                yield from leaves(v)
        elif isinstance(x, list):
            for v in x:
                yield from leaves(v)
        else:
            yield x
    for r in recs:
        if r["template"]:
            for leaf in leaves(yaml.safe_load(r["template"])):
                assert not isinstance(leaf, str) or "<ENGINEER" not in leaf or (leaf.startswith("<ENGINEER: ") and leaf.endswith(">"))


def test_command_line(tmp_path, capsys):
    rep = tmp_path / "coverage.json"
    rep.write_text(json.dumps(coverage_report(VALUE_RECORDS, VALUE_REQS)))
    out = tmp_path / "rec.json"
    assert main(["recommend", str(rep), "--json", str(out)]) == 0
    got = json.loads(out.read_text())
    assert got["kind"] == "recommendations" and got["source"]["report"] == "coverage" and got["recommendations"][0]["id"] == "R1"
    assert "Observed" in capsys.readouterr().out
    assert main(["recommend", str(rep), "--json", str(out)]) == 0            # its own output may be written again
    other = tmp_path / "notes.txt"
    other.write_text("mine")
    assert main(["recommend", str(rep), "--json", str(other)]) == 2 and other.read_text() == "mine"
    assert main(["recommend", str(rep), "--json", str(rep)]) == 2             # never over the report it reads
    assert main(["recommend", str(out)]) == 2                                  # a recommendation report is not read again
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert main(["recommend", str(bad)]) == 2
    edited = verify_report([("E1", "sim.voltage", {}, "pass", "ok", "completed", {})])
    edited["digest"] = "0" * 64
    (tmp_path / "v.json").write_text(json.dumps(edited))
    assert main(["recommend", str(tmp_path / "v.json")]) == 2                  # an edited verify report proves nothing
    assert "digest" in capsys.readouterr().err


# ---- real reports of the public examples

def test_a_real_mutate_report_of_the_sensor_example(tmp_path):
    out = tmp_path / "m.json"
    d = EXAMPLES / "sensor_frontend"
    assert main(["mutate", str(d / "spec.yaml"), str(d / "sensor_frontend.net"), "--pcb", str(d / "sensor_frontend.kicad_pcb"), "--json", str(out)]) == 0
    rep = json.loads(out.read_text())
    recs = R.from_mutation(rep)
    # spec.yaml names D2, J1, J2 and J3 without a value, and ignore_parts excludes the holes and fiducials (H*, FID*): those are the
    # ignored mutants; every part the specification names with a value and a footprint is compared, so nothing else is a gap
    value = next(r for r in recs if r["missing_information"].startswith("the intended value"))
    assert value["affects"]["parts"] == ["D2", "J1", "J2", "J3"]
    scope = next(r for r in recs if r["category"] == "requirement_scope")
    assert scope["affects"]["parts"] == ["FID1", "FID2", "H1", "H2"] and "FID*" in scope["gap"] and "H*" in scope["gap"]
    assert len(recs) == 2 and recs[0] is value and recs[1] is scope        # 4 unstated values before 12 deliberate exclusions
    ignored = {m["id"] for m in rep["summary"]["ignored"]}
    assert {e["mutant"] for r in recs for e in r["evidence"]} == ignored
    assert sum(r["priority"]["uncovered_defects"] for r in recs) == len(ignored)
    detected = {m["id"] for m in rep["mutants"] if m["detected"]}
    assert not detected & {e["mutant"] for r in recs for e in r["evidence"]}
    for word in ("LED_RED", "12V_IN", "OUTPUT", "MountingHole", "Fiducial"):      # the design's values never reach a recommendation's text
        assert word not in json.dumps([{k: r[k] for k in ("template", "gap", "why", "missing_information")} for r in recs])


@pytest.fixture
def no_tools(monkeypatch):
    for m in ("evidence", "runner"):
        monkeypatch.setattr(f"circuitique.verify.{m}.code_digest", lambda: "0" * 64)
    monkeypatch.setenv(kicad_cli.ENV_VAR, "/no/such/kicad-cli")
    monkeypatch.setenv("CIRCUITIQUE_NGSPICE", "/no/such/ngspice")


def test_a_real_coverage_report_of_the_sensor_example(tmp_path, no_tools):
    from circuitique.verify.coverage import run_coverage
    d = tmp_path / "sensor"
    shutil.copytree(EXAMPLES / "sensor_frontend", d, ignore=shutil.ignore_patterns("tools", "regenerate.sh"))
    # an intent of its own: the specification, and a BOM consistency requirement that leaves the value column out (the pilot's case)
    (d / "requirements.yaml").write_text(
        "circuitique_intent: 1\nmanufacturing:\n  bom: {footprint: full, dnp_parts: listed}\n  parts: {R6: {populated: false}}\nrequirements:\n"
        "  - {id: S-NET, kind: structure.netlist}\n  - {id: M-BOM, kind: mfg.bom_consistency, compare: [footprint, quantity]}\n")
    p = load_project(str(d / "project.yaml"))
    rep = run_coverage(p, operators=["bom_value", "bom_quantity", "bom_row_missing", "placement_shift", "control_none"], cap=1, workers=1)
    assert not rep["baseline"]["not_passing"] and rep["states"]["executed"] == 5
    by_op = {m["operator"]: m for m in rep["mutants"]}
    recs = R.from_coverage(rep, p)
    ev = {e["mutant"]: r for r in recs for e in r["evidence"] if e.get("mutant")}
    # a BOM value change is not compared by M-BOM (compare leaves value out): a scope question about M-BOM
    r = ev[by_op["bom_value"]["id"]]
    assert (r["category"], r["affects"]["requirements"]) == ("requirement_scope", ["M-BOM"])
    assert yaml.safe_load(r["template"])["requirements"][0]["compare"] == ["footprint", "quantity", "value"]
    # quantity is compared and a missing row is noticed: no gap
    assert by_op["bom_quantity"]["id"] not in ev and by_op["bom_row_missing"]["id"] not in ev
    # nothing compares the placement file: a missing placement requirement
    r = ev[by_op["placement_shift"]["id"]]
    assert (r["category"], r["requirement_kind"]) == ("missing_requirement", "mfg.placement_position")
    assert by_op["control_none"]["id"] not in ev
    # the BOM's values in the report never reach a recommendation
    bom_value = by_op["bom_value"]["description"].split("'")[1]
    assert bom_value not in json.dumps([x["template"] for x in recs])


# ---- the demonstration's reading of the design notes

def demo_module():
    spec = importlib.util.spec_from_file_location("recommend_demo", EXAMPLES / "recommend_demo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_demonstration_takes_values_from_the_notes_only(tmp_path):
    demo = demo_module()
    # DESCRIPTION.md, table "Parts": "| C4 | supply decoupling, at the op-amp | 100nF | 0603 |"; J1's value is "not specified"
    assert demo.notes_value(EXAMPLES / "opamp_buffer" / "DESCRIPTION.md", "C4")[0] == "100nF"
    assert demo.notes_value(EXAMPLES / "opamp_buffer" / "DESCRIPTION.md", "J1") is None
    assert demo.notes_value(EXAMPLES / "opamp_buffer" / "DESCRIPTION.md", "Q9") is None
    spec = tmp_path / "spec.yaml"
    shutil.copy(EXAMPLES / "opamp_buffer" / "spec.yaml", spec)
    demo.set_spec_value(spec, "C4", None)
    assert "C4: {footprint:" in spec.read_text()
    demo.set_spec_value(spec, "C4", "100nF")
    assert 'C4: {value: "100nF", footprint:' in spec.read_text()


def test_a_targeted_campaign_says_nothing_about_requirements_that_did_not_fail():
    rep = coverage_report(VALUE_RECORDS[:2], VALUE_REQS)
    assert any(r["category"] == "requirement_scope" for r in R.from_coverage(rep))           # F1 and S-NET never failed on these two
    targeted = {**rep, "selection": {"selectors": ["part=R10,C10"]}}
    res = R.recommend(targeted)
    assert [r["category"] for r in res["recommendations"]] == ["missing_requirement"]
    assert any("targeted campaign (part=R10,C10)" in n and "2 mutants only" in n for n in res["notes"])


def test_no_statement_is_asked_for_where_a_check_noticed_the_change(tmp_path):
    # neither R1 nor R10 has a value in the specification; the change of R1's value made F1 fail, R10's was noticed by nothing
    p = project_at(tmp_path, spec="parts:\n  R1: {}\n  R10: {}\nnets:\n  N: [R1.1, R10.1]\n")
    records = [rec("value_x10:R1", ["R1"], simulation="detected:F1", structural_netlist="missed:S-NET", verdicts={"F1": "fail"}),
               rec("value_x10:R10", ["R10"], structural_netlist="missed:S-NET", simulation="missed:F1")]
    res = R.recommend(coverage_report(records, VALUE_REQS), p)
    (value,) = [r for r in res["recommendations"] if r["missing_information"].startswith("the intended value")]
    assert value["affects"]["parts"] == ["R10"] and value["basis"] == "observed"
    assert "value_x10:R1" not in mutants_of(res["recommendations"])


def test_deliberate_exclusions_rank_after_everything_else_whatever_their_count(tmp_path):
    # the sensor_frontend case: ignore_parts excludes the holes and fiducials on purpose (value, footprint and removal of each of FID1, FID2,
    # H1, H2: 12 mutants), while the specification states no value for D2, J1, J2 and J3 (4 mutants). The values must come first.
    excl = "out of scope: {what} {ref}: {ref} is not named by the specification and matches ignore_parts '{glob}', so {rest}"
    mutants = []
    for ref in ("FID1", "FID2", "H1", "H2"):
        glob = "FID*" if ref.startswith("FID") else "H*"
        mutants += [mm(f"value_changed-{ref}", "ignored", excl.format(what="value of", ref=ref, glob=glob, rest="its value is not compared")),
                    mm(f"footprint_changed-{ref}", "ignored", excl.format(what="footprint of", ref=ref, glob=glob, rest="its footprint is not compared")),
                    mm(f"part_removed-{ref}", "ignored", excl.format(what="removed part", ref=ref, glob=glob, rest="it and its pins are not compared"))]
    for ref in ("D2", "J1", "J2", "J3"):
        mutants.append(mm(f"value_changed-{ref}", "ignored", f"out of scope: value of {ref}: the specification does not state a value for {ref}, "
                                                             "so no check compares it; no enabled check reads anything it changes"))
    recs = R.from_mutation(mutate_report(mutants))
    assert [(r["category"], r["priority"]["uncovered_defects"]) for r in recs] == [("missing_requirement", 4), ("requirement_scope", 12)]
    values, excluded = recs
    assert values["affects"]["parts"] == ["D2", "J1", "J2", "J3"] and not values["priority"]["deliberate_exclusion"]
    assert excluded["affects"]["parts"] == ["FID1", "FID2", "H1", "H2"] and excluded["priority"]["deliberate_exclusion"]
    assert "deliberate" in excluded["why"] and "confirmed" in excluded["why"] and "FID*, H*" in excluded["why"]
    assert "deliberate exclusion, listed to be confirmed" in R.render_text(R.recommend(mutate_report(mutants)))
    # after general recommendations too: a project that names a BOM nothing compares gives one with no observed defect at all
    for f in ("x.net", "bom.csv"):
        (tmp_path / "proj").mkdir(exist_ok=True)
        (tmp_path / "proj" / f).write_text("")
    p = project_at(tmp_path, arts={"netlist": "x.net", "bom": "bom.csv"})
    order = [r["category"] for r in R.merge(recs, R.from_configuration(p), project=p)]
    assert order[-1] == "requirement_scope" and "artifact_currency" in order[:-1]
    # an exclusion that is not stated as one (net names are not compared by default) keeps its place by count
    names = [mm(f"pin_swap-{i}", "ignored", f"out of scope: net of U1.{i} renamed (A -> B) with the same connections; net names are not compared")
             for i in range(1, 6)]
    first = R.from_mutation(mutate_report(names + mutants[-4:]))[0]
    assert first["missing_information"] == "whether the net names are part of the design intent" and not first["priority"]["deliberate_exclusion"]


# ---- targeted or not; helpers for the reports and the interface

def test_only_selectors_or_named_targets_make_a_campaign_targeted():
    rep = coverage_report(VALUE_RECORDS[:2], VALUE_REQS)
    assert not R.targeted(rep) and not R.targeted({**rep, "selection": None})
    # --engine alone: every mutant of an untargeted campaign, so a requirement that never failed is still a finding
    engines_only = {**rep, "selection": {"selectors": [], "clauses": [], "named": [], "engines": ["structural"]}}
    assert not R.targeted(engines_only)
    assert [r["category"] for r in R.recommend(engines_only)["recommendations"]] == [r["category"] for r in R.recommend(rep)["recommendations"]]
    assert any(n.startswith("only structural was run") for n in R.recommend(engines_only)["notes"])
    named = {**rep, "selection": {"selectors": [], "clauses": [["part=R10"]], "named": [{"name": "r10"}], "engines": None}}
    assert R.targeted(named) and "requirement_scope" not in [r["category"] for r in R.recommend(named)["recommendations"]]


@pytest.mark.parametrize("cmd, want", [
    ("circuitique coverage project.yaml --select part=R10,C10 --select operator=value_x10",
     {"select": ["part=R10,C10", "operator=value_x10"], "engines": []}),
    ("circuitique coverage 'my project.yaml' --engine ngspice --select 'net=/A B'", {"select": ["net=/A B"], "engines": ["ngspice"]}),
    ("circuitique coverage project.yaml --engine ngspice", None),          # no selector: that would be a whole campaign
    ("circuitique coverage project.yaml --select part=R1 --checkpoint x", None),
    ("circuitique coverage project.yaml --select", None),
    ("circuitique verify project.yaml --engine ngspice", None),
    ("circuitique mutate spec.yaml d.net --json after.json", None),
    ("circuitique coverage project.yaml --select 'part=R1", None), (None, None),
])
def test_the_selection_of_a_targeted_command(cmd, want):
    assert R.targeted_run(cmd) == want


def test_a_brief_list_puts_observed_before_general():
    recs = [{"id": "R1", "basis": "general", "category": "missing_requirement", "gap": "g1", "missing_information": "m1", "targeted_test": None},
            {"id": "R2", "basis": "observed", "category": "requirement_scope", "gap": "g2", "missing_information": "m2", "targeted_test": "circuitique coverage p --select part=R2"},
            {"id": "R3", "basis": "observed", "category": "incomplete_model", "gap": "g3", "missing_information": "m3", "targeted_test": None}]
    lines = R.brief(recs, limit=2, source="see the JSON")
    assert lines[0] == "  Recommendations: 2 observed (from what was run), 1 general (from the project file alone); see the JSON"
    assert [x.split()[0] for x in lines[1:] if x.startswith("    R")] == ["R2", "R3"] and lines[-1] == "    ... 1 more"
    assert "      test: circuitique coverage p --select part=R2" in lines
    assert R.brief([], ["a note"]) == ["  Recommendations: none; a note"]


def test_attaching_never_costs_the_report():
    rep = {"kind": "coverage", "mutants": [], "analysis": {"residual": [{"id": "x"}]}}      # damaged: no mutant x, no kind of record
    assert R.attach(rep) is rep and rep["recommendations"] == [] and isinstance(rep["recommendation_notes"], list)
    broken = {"kind": "coverage", "mutants": "not a list", "analysis": {}}
    R.attach(broken)
    assert broken["recommendations"] == [] and broken["recommendation_notes"][0].startswith("no recommendation could be made: ")


# ---- corrections after the independent review

NOT_RUN = ("not_verified", "not selected for this run", "not_run", {})


def test_a_currency_requirement_that_did_not_run_is_never_asked_for_again(tmp_path):
    # `verify --engine manufacturing`: A-NET and A-FAB exist but did not run, so the runner says nothing established either file
    p = project_at(tmp_path, intent="circuitique_intent: 1\nrequirements:\n  - {id: A-NET, kind: artifact.netlist_current}\n"
                                    "  - {id: A-FAB, kind: artifact.fabrication_current}\n",
                   arts={"schematic": "x.kicad_sch", "netlist": "x.net", "board": "x.kicad_pcb", "gerbers": "fab"})
    rep = verify_report([("A-NET", "artifact.netlist_current", {}, *NOT_RUN), ("A-FAB", "artifact.fabrication_current", {}, *NOT_RUN)],
                        lineage=["nothing established that the netlist file was exported from the current schematic",
                                 "nothing established that the gerbers file was exported from the current board"],
                        engines=(("manufacturing", "completed"), ("kicad", "not_run")))
    res = R.recommend(rep, p)
    assert [r for r in res["recommendations"] if r["category"] == "artifact_currency"] == []
    assert "kind: artifact." not in json.dumps([r["template"] for r in res["recommendations"]])
    assert any("A-NET" in n and "A-FAB" in n and "execution status" in n for n in res["notes"])     # the note covers what did not run


def test_a_currency_requirement_that_does_not_pass_is_named_with_its_reason(tmp_path):
    # every currency requirement passes, but M-POS (which the runner takes as showing the assembly file current) is not verified,
    # because the assembler's zero rotation of J3 is not established; its finding carries the footprint's coordinates
    p = project_at(tmp_path, intent="circuitique_intent: 1\nrequirements:\n  - {id: A-POS, kind: artifact.placement_current, role: kicad_pos}\n"
                                    "  - {id: M-POS, kind: mfg.placement_position}\n",
                   arts={"board": "x.kicad_pcb", "placement": "pos.csv", "kicad_pos": "kpos.csv"})
    why = ("J3 (Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical): the assembler's zero rotation is not established; state "
           "rotation_offset for the part or a group, a convention-file entry, or rotation_zero: footprint")
    found = [{"engine": "manufacturing", "kind": "mfg.placement_position.information_missing", "message": why, "items": ["J3"], "severity": "warning"}]
    rep = verify_report([("A-POS", "artifact.placement_current", {"role": "kicad_pos"}, "pass", "same", "completed", {}),
                         ("M-POS", "mfg.placement_position", {}, "not_verified", why, "completed", {})],
                        lineage=["nothing established that the placement file was exported from the current board"], findings=found,
                        engines=(("manufacturing", "completed"), ("kicad", "completed")))
    recs = R.recommend(rep, p)["recommendations"]
    assert "kind: mfg.placement_position" not in json.dumps([r["template"] for r in recs])      # M-POS exists: nothing new to add
    (named,) = [r for r in recs if r["category"] == "artifact_currency"]
    assert named["requirement_kind"] == "mfg.placement_position" and named["affects"]["requirements"] == ["M-POS"] and named["template"] is None
    assert "M-POS (mfg.placement_position) is not verified" in named["gap"] and "zero rotation is not established" in named["gap"]
    assert named["missing_information"] == "what M-POS needs to pass on this project" and "2.54" not in named["gap"]
    # the finding itself asks for the convention, with a template of placeholders
    (info,) = [r for r in recs if r["category"] == "missing_requirement"]
    assert yaml.safe_load(info["template"].split("\n", 1)[1])["manufacturing"]["placement"]["parts"]["J3"]["rotation_offset"].startswith("<ENGINEER")


def test_findings_lose_the_designs_coordinates_and_are_one_recommendation(tmp_path):
    msgs = {"J1": "J1 (Conn:Header): the reference point is not established; candidates from the footprint, for information: the footprint anchor "
                  "(27.0000, -13.4000), the pad centre (28.2700, -13.4000); the row gives (27.0000, -13.4000)",
            "J3": "J3 (Conn:Header): the reference point is not established; candidates from the footprint, for information: the footprint anchor "
                  "(54.0000, 22.0000), the pad centre (55.2700, 22.0000); the row gives 54.0, 22.0"}
    found = [{"engine": "manufacturing", "kind": "mfg.placement_position.information_missing", "message": m, "items": [r], "severity": "warning"}
             for r, m in msgs.items()]
    rep = verify_report([("M-POS", "mfg.placement_position", {}, "not_verified", msgs["J1"], "completed", {})], findings=found,
                        engines=(("manufacturing", "completed"),))
    (r,) = R.from_verification(rep)
    assert r["affects"]["parts"] == ["J1", "J3"] and r["addresses"] == 2
    assert r["missing_information"] == "the information mfg.placement_position says it needs for each listed part"
    text = json.dumps({k: r[k] for k in ("gap", "why", "missing_information", "template", "evidence")})
    for number in {x for m in msgs.values() for x in re.findall(r"-?\d+\.\d+", m)}:      # 27.0000, -13.4000, 28.2700, 54.0, ...
        assert number not in text
    assert "the reference point is not established" in r["gap"]


def test_a_targeted_run_lists_only_what_it_mutated(tmp_path):
    # a targeted run on C2 and C4; the specification leaves the values of C2, C4, J1 and J2 open, and only C2 and C4 were mutated
    p = project_at(tmp_path, spec="parts:\n  C2: {}\n  C4: {}\n  J1: {}\n  J2: {}\nnets:\n  N: [C2.1, C4.1, J1.1, J2.1]\n")
    records = [rec(f"value_x10:{c}", [c], structural_netlist="missed:S-NET") for c in ("C2", "C4")]
    rep = {**coverage_report(records, VALUE_REQS), "selection": {"selectors": ["part=C2,C4", "operator=value_x10"]}}
    recs = R.recommend(rep, p)["recommendations"]
    observed = [r for r in recs if r["basis"] == "observed"]
    (value,) = observed
    assert value["affects"]["parts"] == ["C2", "C4"] and set(yaml.safe_load(value["template"])["parts"]) == {"C2", "C4"}
    (general,) = [r for r in recs if r["basis"] == "general" and r["missing_information"].startswith("the intended value")]
    assert general["affects"]["parts"] == ["J1", "J2"] and recs.index(value) < recs.index(general)


def test_a_selection_that_names_no_subject_is_capped():
    rep = coverage_report(VALUE_RECORDS[:2], VALUE_REQS)
    never = [r for r in R.from_coverage(rep) if r["category"] == "requirement_scope"]
    assert never and all(r["targeted_test"].endswith("--select category=design --max-per-operator 4") for r in never)
    named = next(r for r in R.from_coverage(rep) if r["category"] == "missing_requirement")
    assert "--max-per-operator" not in named["targeted_test"]          # part= names its subjects: every matching target is made
    wire = rec("wire_deleted:x.kicad_sch:7", ["U1"], aspects=("connectivity",), structural_netlist="missed:S-NET")
    (w,) = on_mutants(R.from_coverage(coverage_report([wire], VALUE_REQS)))
    assert w["targeted_test"] == "circuitique coverage project.yaml --select operator=wire_deleted --max-per-operator 4"
    assert R.targeted_run(w["targeted_test"]) == {"select": ["operator=wire_deleted"], "engines": [], "cap": 4}
    assert R.targeted_run("circuitique coverage p --select part=R1 --max-per-operator x") is None
    assert R.targeted_run("circuitique coverage p --select part=R1 --max-per-operator 2 --max-per-operator 3") is None


def test_passive_parts_are_known_by_their_stock_symbol_too(tmp_path):
    from helpers import make_net
    net = make_net({"RF1": ("10k", "R_0603"), "CG1": ("1n", "C_0603"), "X1": ("thing", "X")},
                   {"A": [("RF1", "1"), ("CG1", "1"), ("X1", "1")], "B": [("RF1", "2"), ("CG1", "2"), ("X1", "2")]})
    for ref, symbol in (("RF1", 'Device") (part "R_Small'), ("CG1", 'Device") (part "C')):
        head, rest = net.split(f'(ref "{ref}")', 1)
        net = head + f'(ref "{ref}")' + rest.replace('L") (part "P', symbol, 1)
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "x.net").write_text(net)
    # RF1 and CG1 are a resistor and a capacitor by their symbols although their references do not say so: the value operators change
    # them, so the targeted test is a coverage selection; X1 is neither, so its test is the structural mutation run
    p = project_at(tmp_path, spec="parts:\n  RF1: {}\n  CG1: {}\n  X1: {value: thing}\nnets:\n  A: [RF1.1, CG1.1, X1.1]\n  B: [RF1.2, CG1.2, X1.2]\n",
                   arts={"netlist": "x.net"})
    (value,) = [r for r in R.from_configuration(p) if r["missing_information"].startswith("the intended value")]
    assert value["affects"]["parts"] == ["CG1", "RF1"]
    assert value["targeted_test"] == ("circuitique coverage project.yaml --select part=CG1,RF1 "
                                      "--select operator=value_div10,value_plus20pct,value_x10")
    p2 = project_at(tmp_path, spec="parts:\n  RF1: {value: 10k}\n  CG1: {value: 1n}\n  X1: {}\nnets:\n  A: [RF1.1, CG1.1, X1.1]\n"
                                   "  B: [RF1.2, CG1.2, X1.2]\n", arts={"netlist": "x.net"})
    (other,) = [r for r in R.from_configuration(p2) if r["missing_information"].startswith("the intended value")]
    assert other["affects"]["parts"] == ["X1"] and other["targeted_test"].startswith("circuitique mutate spec.yaml x.net")
