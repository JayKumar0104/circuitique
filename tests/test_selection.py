"""Selectors of a targeted coverage campaign: syntax, matching, checking against the project, and the project file's section.
Every expectation is worked out by hand from the rules in selection.py; mutants are plain stand-ins."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from circuitique.verify import selection as S
from circuitique.verify.project import ProjectError, load_project, parse_coverage
from circuitique.verify.selection import Condition, SelectionError, Target, build, hit, parse


def mutant(operator="value_x10", category="design", where="design", requirement=None, scenario=None, **subjects):
    return SimpleNamespace(operator=operator, category=category, where=where, requirement=requirement, scenario=scenario,
                           subjects={k: tuple(subjects.get(k, ())) for k in ("parts", "pins", "nets", "pads")})


# ---- syntax

@pytest.mark.parametrize("text, key, values", [
    ("part=R10,C10", "part", ("R10", "C10")),
    ("part= R10 , C10", "part", ("R10", "C10")),          # blanks around a value are not part of it
    ("part=R1,R1", "part", ("R1",)),                       # the same value twice is one alternative
    ("pin=U1.3", "pin", ("U1.3",)), ("pin=U1*", "pin", ("U1*",)),     # a glob need not show the dot
    ("net=A=B", "net", ("A=B",)),                          # only the first "=" separates key and value
    ("operator=value_*", "operator", ("value_*",)),
])
def test_parse(text, key, values):
    assert parse(text) == Condition(key, values) and parse(text).text == f"{key}={','.join(values)}"


@pytest.mark.parametrize("text, words", [
    ("part", "expected KEY=VALUE"), ("R10", "expected KEY=VALUE"), ("parts=R10", "unknown key 'parts'"), ("=R10", "unknown key ''"),
    ("part=", "empty value"), ("part=R1,", "empty value"), ("part=,", "empty value"), ("pin=R1", "REF.PIN"), ("pad=U1", "REF.PAD"),
    (None, "expected KEY=VALUE"), (3, "expected KEY=VALUE"),
])
def test_malformed_selectors_are_refused(text, words):
    with pytest.raises(SelectionError, match=words.replace("(", r"\(").replace(".", r"\.")):
        parse(text)


@pytest.mark.parametrize("key, value, name, want", [
    ("part", "R10", "R10", True), ("part", "r10", "R10", False), ("part", "R1", "R10", False), ("part", "R1*", "R10", True),
    ("part", "R?", "R10", False), ("part", "C[12]", "C2", True),
    ("net", "INP", "/INP", True),             # a root-sheet net may be written without its "/"
    ("net", "/INP", "/INP", True), ("net", "/INP", "INP", False),
    ("net", "INP", "/amp/INP", False),        # only the root sheet's "/" may be left out
    ("net", "*INP", "/amp/INP", True), ("net", "amp/INP", "/amp/INP", True),
    ("net", "D[0]", "D[0]", True),            # a name equal to the value matches even where it reads as a glob
    ("footprint", "R_0603*", "Resistor_SMD:R_0603_1608Metric", True), ("footprint", "R_0603_1608Metric", "Resistor_SMD:R_0603_1608Metric", True),
    ("footprint", "Resistor_SMD:*", "Resistor_SMD:R_0603_1608Metric", True), ("footprint", "Capacitor_SMD:*", "Resistor_SMD:R_0603_1608Metric", False),
    ("footprint", "Other:R_0603_1608Metric", "Resistor_SMD:R_0603_1608Metric", False),
])
def test_hit(key, value, name, want):
    assert hit(key, value, name) is want


# ---- building a selection

T = {"afe": Target("afe", (Condition("part", ("R10", "C10")),), ("ngspice",), "front end"),
     "pwr": Target("pwr", (Condition("net", ("+5V",)),), ("kicad",)),
     "any": Target("any", (Condition("category", ("design",)),))}


def test_build_without_anything_is_no_selection():
    assert build() is None and build([], [], [], T) is None


def test_engines_alone_select_every_mutant():
    s = build(engines=["ngspice", "ngspice"])
    assert not s.selects and s.engines == ("ngspice",) and s.matches(mutant()) == ()


def test_select_conditions_form_one_clause():
    s = build(["part=R10,C10", "operator=value_x10"])
    assert s.clauses == ((Condition("part", ("R10", "C10")), Condition("operator", ("value_x10",))),) and s.engines == ()
    assert s.text() == "part=R10,C10 and operator=value_x10"


def test_targets_are_alternatives_and_select_applies_to_each():
    s = build(["operator=value_x10"], ["afe", "pwr"], defined=T)
    assert [[c.text for c in k] for k in s.clauses] == [["part=R10,C10", "operator=value_x10"], ["net=+5V", "operator=value_x10"]]
    assert s.engines == ("ngspice", "kicad")                      # both targets name engines: those are run
    assert build(targets=["afe", "any"], defined=T).engines == ()  # one names none: every engine
    assert build(targets=["afe"], engines=["kicad"], defined=T).engines == ("kicad",)      # named on the command line: those
    assert s.text() == "(part=R10,C10 and operator=value_x10) or (net=+5V and operator=value_x10)"


@pytest.mark.parametrize("args, words", [
    ({"targets": ["nope"], "defined": T}, "target 'nope' is not defined.*defined: afe, any, pwr"),
    ({"targets": ["afe"]}, "it defines no target"),
    ({"engines": ["no such"]}, "expected an engine name"),
])
def test_build_refuses(args, words):
    with pytest.raises(SelectionError, match=words):
        build(**args)


# ---- matching

def test_keys_and_values():
    s = build(["part=R10,C10"])
    assert s.matches(mutant(parts=["R10"])) == (0,) and s.matches(mutant(parts=["C10", "C11"])) == (0,)
    assert s.matches(mutant(parts=["R1"])) == () and s.matches(mutant()) == ()          # nothing known is nothing selected
    s = build(["part=R10", "operator=value_x10"])                                      # different keys: both must hold
    assert s.matches(mutant(parts=["R10"])) == (0,) and s.matches(mutant("value_div10", parts=["R10"])) == ()
    s = build(["part=R1", "part=R2"])                                                  # the same key twice: both must hold
    assert s.matches(mutant("value_swap", parts=["R1", "R2"])) == (0,) and s.matches(mutant(parts=["R1"])) == ()


@pytest.mark.parametrize("sel, m, want", [
    ("category=inconsistency", mutant("bom_value", "inconsistency", "bom", parts=["C1"]), True),
    ("artifact=bom", mutant("bom_value", "inconsistency", "bom", parts=["C1"]), True),
    ("artifact=board", mutant("bom_value", "inconsistency", "bom", parts=["C1"]), False),
    ("requirement=F1", mutant("limit_relaxed", "infrastructure", "intent", requirement="F1"), True),
    ("requirement=F*", mutant("requirement_deleted", "infrastructure", "intent", requirement="S1"), False),
    ("requirement=F1", mutant("stimulus_value", "infrastructure", "intent", scenario="bode"), False),
    ("scenario=bode", mutant("stimulus_value", "infrastructure", "intent", scenario="bode"), True),
    ("pin=U1.3", mutant("pin_disconnected", pins=["U1.3"], parts=["U1"]), True),
    ("pin=U1.*", mutant("polarity_reversed", pins=["U1.1", "U1.2"]), True),
    ("pad=C2.2", mutant("board_pad_net", "inconsistency", "board", pads=["C2.2"]), True),
    ("net=VBIAS", mutant("label_deleted", nets=["/VBIAS"]), True),
    ("net=VBIAS", mutant("wire_deleted"), False),          # a wire names no net
])
def test_other_keys(sel, m, want):
    assert bool(build([sel]).matches(m)) is want


def test_footprint_is_that_of_a_subject_part():
    fps = {"R10": ("Resistor_SMD:R_0603_1608Metric",), "C10": ("Capacitor_SMD:C_0805_2012Metric",)}.get
    s = build(["footprint=R_0603*"])
    assert s.matches(mutant(parts=["R10"]), lambda r: fps(r, ())) == (0,)
    assert s.matches(mutant(parts=["C10"]), lambda r: fps(r, ())) == () and s.matches(mutant(parts=["R10"])) == ()


def test_operators_made_only_for_a_selection():
    m = mutant("pin_disconnected", pins=["U1.3"], parts=["U1"], nets=["/OUT"])
    assert build(["category=design"]).matches(m, targeted=True) == ()           # names neither it nor a part, pin or net
    for sel in ("operator=pin_disconnected", "operator=pin_*", "part=U1", "pin=U1.3", "net=OUT"):
        assert build([sel]).matches(m, targeted=True) == (0,), sel
    s = build(["category=design"])
    assert s.excludes("pin_disconnected", "design", True).startswith("made only when it is named")
    assert s.excludes("pin_disconnected", "design", False) == "" and s.excludes("bom_value", "inconsistency") == "not selected by category=design"
    assert build(["part=U1"]).excludes("pin_disconnected", "design", True) == ""
    # two targets: one that excludes the operator does not stop the other
    two = build(targets=["afe", "any"], defined=T)
    assert two.excludes("bom_value", "inconsistency") == "" and two.matches(mutant("bom_value", "inconsistency", parts=["R10"])) == (0,)


def test_confirmation_uses_what_was_seen_for_the_subject_keys_only():
    s = build(["part=R10", "operator=value_x10"])
    m = mutant(parts=["R10"])
    assert s.confirms(m, (0,), {"parts": ["R10"]}) and not s.confirms(m, (0,), {"parts": ["R11"]}) and not s.confirms(m, (0,), {})
    s = build(["operator=value_x10"])               # nothing a witness has to show: its own confirmation is enough
    assert s.confirms(m, (0,), {})
    s = build(["net=OUT"])
    assert s.confirms(mutant("label_deleted", nets=["/OUT"]), (0,), {"nets": ["/OUT", "unconnected-(R1-Pad1)"]})
    assert not s.confirms(mutant("label_deleted", nets=["/OUT"]), (0,), {"nets": ["/FILT"]})
    fps = {"R10": ("Resistor_SMD:R_0603_1608Metric",)}.get
    s = build(["footprint=R_0603*"])
    assert s.confirms(m, (0,), {"parts": ["R10"]}, lambda r: fps(r, ())) and not s.confirms(m, (0,), {"parts": ["R11"]}, lambda r: fps(r, ()))


# ---- checking against the project

KNOWN = {"part": {"R1", "R9", "R10", "C1"}, "pin": {"R1.1", "R1.2", "U1.3"}, "net": {"/INP", "INP", "/OUT", "GND"},
         "footprint": {"Resistor_SMD:R_0603_1608Metric"}, "pad": {"R1.1"}, "artifact": {"design", "bom"}, "requirement": {"F1"},
         "scenario": {"bode"}, "operator": {"value_x10", "pin_disconnected"}, "category": {"design", "inconsistency"}}


def test_values_that_exist_pass():
    build(["part=R1*,C1", "pin=U1.3", "net=OUT,GND", "footprint=R_0603*", "pad=R1.1", "artifact=bom", "requirement=F1", "scenario=bode",
           "operator=value_*", "category=design"]).validate(KNOWN)


def test_a_value_that_names_nothing_stops_the_campaign_with_near_names():
    with pytest.raises(SelectionError) as e:
        build(["part=RF9,R1", "net=OUTPUT", "operator=value_x100", "scenario=Bode"]).validate(KNOWN)
    text = str(e.value)
    # every problem at once; near names where one is close (R9 for RF9, value_x10 for value_x100), none for a glob
    assert "part=RF9 matches nothing in this project (did you mean R9" in text and "net=OUTPUT matches nothing" in text
    assert "operator=value_x100 matches nothing in this project (did you mean value_x10?)" in text and "scenario=Bode matches nothing" in text
    assert "R1 " not in text.replace("(did you mean R9", "")
    with pytest.raises(SelectionError, match=r"part=Q\* matches nothing in this project\Z"):
        build(["part=Q*"]).validate(KNOWN)


def test_a_net_without_its_slash_must_not_stand_for_two_nets():
    with pytest.raises(SelectionError, match="net=INP is ambiguous: it stands for /INP, INP; write the full name"):
        build(["net=INP"]).validate(KNOWN)
    build(["net=/INP"]).validate(KNOWN)             # the full names are not ambiguous
    build(["net=*INP"]).validate(KNOWN)             # a glob means several


def test_engines_are_checked():
    s = build(["part=R1"], engines=["ngspice", "spice"])
    with pytest.raises(SelectionError, match=r"no such engine: spice \(known: structural, ngspice\)"):
        s.check_engines(["structural", "ngspice"])
    build(engines=["ngspice"]).check_engines(["ngspice"])


def test_describe_is_plain_data():
    s = build(["operator=value_x10"], ["afe"], defined=T)
    assert s.describe() == {"selectors": ["operator=value_x10"], "clauses": [["part=R10,C10", "operator=value_x10"]],
                            "named": [{"name": "afe", "select": {"part": ["R10", "C10"]}, "engines": ["ngspice"], "text": "front end"}],
                            "engines": ["ngspice"]}
    assert s.digest != build(["operator=value_x10"]).digest and s.digest == build(["operator=value_x10"], ["afe"], defined=T).digest


# ---- the project file

def test_coverage_section():
    d = parse_coverage({"targets": {"afe": {"select": {"part": ["R10", "C10"], "operator": "value_x10,value_div10"}, "engines": ["ngspice"],
                                            "text": "front end"}},
                        "critical": {"R10": "sets the gain"}}, "p")
    t = d["targets"]["afe"]
    assert t == Target("afe", (Condition("part", ("R10", "C10")), Condition("operator", ("value_x10", "value_div10"))), ("ngspice",), "front end")
    assert d["critical"] == {"R10": "sets the gain"} and parse_coverage(None, "p") == {"targets": {}, "critical": {}}


@pytest.mark.parametrize("obj, words", [
    ({"target": {}}, "unknown key 'target'"),
    ({"targets": {"afe": {"engines": ["ngspice"]}}}, "missing 'select'"),
    ({"targets": {"afe": {"select": {}}}}, "states no condition, so it would select every mutant"),
    ({"targets": {"afe": {"select": {"part": []}}}}, "expected a list of names"),
    ({"targets": {"afe": {"select": {"part": ["R1,R2"]}}}}, "expected a list of names"),
    ({"targets": {"afe": {"select": {"part": [3]}}}}, "expected a list of names"),
    ({"targets": {"afe": {"select": {"parts": ["R1"]}}}}, "unknown key 'parts'"),
    ({"targets": {"afe": {"select": {"pin": ["R1"]}}}}, "REF.PIN"),
    ({"targets": {"afe": {"select": {"part": ["R1"]}, "engines": "ngspice"}}}, "engines must be a list"),
    ({"targets": {"afe": {"select": {"part": ["R1"]}, "text": 3}}}, "text must be text"),
    ({"targets": {"afe": {"select": {"part": ["R1"]}, "what": 3}}}, "unknown key 'what'"),
    ({"targets": {"a b": {"select": {"part": ["R1"]}}}}, "not a valid identifier"),
    ({"targets": ["afe"]}, "expected a mapping"),
    ({"critical": {"R10": ""}}, "expected text"),
    ({"critical": {"R10": 3}}, "expected text"),
    ({"critical": ["R10"]}, "expected a mapping"),
])
def test_coverage_section_is_strict(obj, words):
    with pytest.raises(ProjectError, match=words):
        parse_coverage(obj, "p")


def test_a_project_file_with_a_coverage_section(tmp_path):
    (tmp_path / "x.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "project.yaml").write_text("circuitique_project: 1\nname: x\nartifacts: {schematic: x.kicad_sch}\ncoverage:\n"
                                           "  targets:\n    afe: {select: {part: [R10]}, engines: [ngspice]}\n  critical: {R10: sets the gain}\n")
    p = load_project(str(tmp_path / "project.yaml"))
    assert list(p.coverage["targets"]) == ["afe"] and p.coverage["critical"] == {"R10": "sets the gain"}
    s = build(["operator=value_x10"], ["afe"], defined=p.coverage["targets"])
    assert s.engines == ("ngspice",) and s.matches(mutant(parts=["R10"])) == (0,)
    (tmp_path / "project.yaml").write_text("circuitique_project: 1\nname: x\nartifacts: {schematic: x.kicad_sch}\ncoverage: {targets: {afe: {}}}\n")
    with pytest.raises(ProjectError, match="missing 'select'"):
        load_project(str(tmp_path / "project.yaml"))
    assert Path(tmp_path / "x.kicad_sch").read_text() == "(kicad_sch)"


def test_the_vocabulary_is_the_documented_one():
    assert S.KEYS == ("operator", "category", "part", "pin", "net", "footprint", "pad", "artifact", "requirement", "scenario")
    assert set(S.CONFIRMED) <= set(S.KEYS) and set(S.ENABLING) <= set(S.CONFIRMED)
