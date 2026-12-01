"""Manufacturing engine: builders shared by the test_mfg_* files, and the parts every check uses."""
from pathlib import Path
import shutil

import pytest
import yaml

from circuitique.model import LoadError
from circuitique.verify.engines.base import Context
from circuitique.verify.engines.manufacturing import KINDS, ManufacturingEngine
from circuitique.verify.mfg.common import Check, Unreadable, Unsupported, length, netlist_parts, ref_list
from circuitique.verify.model import Status, Verdict
from circuitique.verify.project import load_project
from circuitique.verify.runner import run_project

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
SENSOR = EXAMPLES / "sensor_frontend"


def netlist(comps, nets=()):
    """comps: (ref, value, footprint, fields, flags)."""
    out = ['(export (version "E")\n (components']
    for ref, value, fp, fields, flags in comps:
        f = "".join(f'(field (name "{k}") "{v}")' for k, v in fields.items())
        p = "".join(f'(property (name "{k}"))' for k in flags)
        out.append(f'  (comp (ref "{ref}") (value "{value}") (footprint "{fp}") (fields {f}) {p})')
    out.append(" )\n (nets")
    for i, (name, nodes) in enumerate(nets, 1):
        out.append(f'  (net (code "{i}") (name "{name}")' + "".join(f'(node (ref "{r}") (pin "{p}"))' for r, p in nodes) + ")")
    return "\n".join(out) + " ))\n"


def pad(num, x, y, w=1.0, h=1.0, shape="rect", kind="smd", drill=None, net=None, side="F", angle=0, extra=""):
    layers = '"*.Cu" "*.Mask"' if kind in ("thru_hole", "np_thru_hole") else f'"{side}.Cu" "{side}.Mask" "{side}.Paste"'
    d = f"(drill {drill})" if drill else ""
    n = f'(net "{net}")' if net else ""
    return f'(pad "{num}" {kind} {shape} (at {x} {y} {angle}) (size {w} {h}) {d} (layers {layers}) {n} {extra})'


def fp(ref, x, y, rot=0, side="F", attr="smd", fab=(-1, -0.5, 1, 0.5), pads=(), extra="", name="lib:X"):
    box = "" if fab is None else f'(fp_rect (start {fab[0]} {fab[1]}) (end {fab[2]} {fab[3]}) (layer "{side}.Fab"))'
    a = f"(attr {attr})" if attr else ""
    return (f'(footprint "{name}" (layer "{side}.Cu") (at {x} {y} {rot}) (property "Reference" "{ref}") (property "Value" "v") '
            f'{a} {box} {extra} {" ".join(pads)})')


def rect_edges(x1, y1, x2, y2):
    pts = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    return "\n".join(f'(gr_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "Edge.Cuts"))' for a, b in zip(pts, pts[1:] + pts[:1]))


def board(*items, outline=rect_edges(100, 100, 150, 130), aux="(aux_axis_origin 100 130)"):
    return (f'(kicad_pcb (version 20260206) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) (setup {aux})\n' + "\n".join(items) + "\n" + outline + ")\n")


def run(tmp, intent, **files):
    """Write the files, run the engine and return (results by id, findings as (kind, items)). ``files``: role -> text/bytes or
    {name: text/bytes} for a directory."""
    arts = {}
    for role, data in files.items():
        if isinstance(data, dict):
            shutil.rmtree(tmp / role, ignore_errors=True)
            (tmp / role).mkdir()
            for n, d in data.items():
                (tmp / role / n).write_bytes(d if isinstance(d, bytes) else d.encode())
        elif data is not None:
            (tmp / f"{role}.dat").write_bytes(data if isinstance(data, bytes) else data.encode())
        arts[role] = role if isinstance(data, dict) else f"{role}.dat"
    (tmp / "intent.yaml").write_text("circuitique_intent: 1\n" + (intent if isinstance(intent, str) else yaml.safe_dump(stringify(intent))))
    (tmp / "project.yaml").write_text("circuitique_project: 1\nname: t\nintent: intent.yaml\nartifacts: " + str(arts).replace("'", '"') + "\n")
    rep = run_project(load_project(str(tmp / "project.yaml")), engines=[ManufacturingEngine()])
    res = {r["id"]: r for r in rep["requirements"]}
    return res, {(f["kind"], tuple(f["items"])) for f in rep["findings"]}, rep


def stringify(o):
    if isinstance(o, dict):
        return {k: stringify(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [stringify(v) for v in o]
    return o if isinstance(o, bool) or o is None else str(o)


def one(tmp, kind, section=None, params=None, **files):
    res, found, rep = run(tmp, {"manufacturing": section or {}, "requirements": [{"id": "R", "kind": kind, **(params or {})}]}, **files)
    return res["R"], found, rep


def engine_status(rep):
    return rep["engines"][0]["status"], rep["engines"][0]["message"]


# ---- tests

@pytest.mark.parametrize("cell,want", [
    ("R1", ["R1"]), ("C1,C2", ["C1", "C2"]), ("C1, C2;C3 C4", ["C1", "C2", "C3", "C4"]), ("R1-R4", ["R1", "R2", "R3", "R4"]),
    ("R1 - R3, R7", ["R1", "R2", "R3", "R7"]), ("R9-R11", ["R9", "R10", "R11"]), ("", []), ("R1–R2", ["R1", "R2"]), ("R1-4", ["R1-4"]),
])
def test_reference_lists(cell, want):
    assert ref_list(cell) == want


@pytest.mark.parametrize("cell", ["R4-R1", "R1-R1", "R1-C4", "R1-R99999"])
def test_bad_ranges_are_not_guessed(cell):
    with pytest.raises(Unreadable):
        ref_list(cell)


def test_a_known_reference_containing_a_dash_is_not_a_range():
    assert ref_list("TP1-TP3", {"TP1-TP3"}) == ["TP1-TP3"]


@pytest.mark.parametrize("v", ["5m", "5u", "1 in", "x", "", "1e400", "5 V", True, None, ["1"]])
def test_lengths_refuse_prefixes_and_other_units(v):
    with pytest.raises(LoadError):
        length(v, "x")


def test_flags_are_read_from_valueless_properties():
    p = netlist_parts(netlist([("R1", "1k", "l:f", {"MPN": "A"}, ["dnp"]), ("H1", "h", "l:h", {}, ["exclude_from_bom", "exclude_from_pos_files"]),
                               ("C1", "1n", "l:c", {}, [])]).encode(), "n")
    assert [p[r].dnp for r in ("R1", "H1", "C1")] == [True, False, False]
    assert (p["H1"].not_in_bom, p["H1"].not_in_pos, p["C1"].not_in_bom) == (True, True, False)
    assert p["R1"].fields == {"MPN": "A"}


def test_a_user_field_called_dnp_is_ambiguous():
    text = netlist([("R1", "1k", "l:f", {}, [])]).replace("(fields )", '(fields (field (name "dnp") "no"))(property (name "dnp") (value "no"))')
    with pytest.raises(Unsupported):
        netlist_parts(text.encode(), "n")


def test_verdict_precedence():
    c = Check("k")
    assert c.result("R").verdict is Verdict.NOT_VERIFIED          # nothing compared
    c.compared = 3
    assert c.result("R").verdict is Verdict.PASS
    c.unsure("k.x", "?", "R1")
    assert c.result("R").verdict is Verdict.INDETERMINATE
    c.need("information")
    assert c.result("R").verdict is Verdict.NOT_VERIFIED
    c.fail("k.y", "differs", "R2")
    r = c.result("R")
    assert r.verdict is Verdict.FAIL and "could not be evaluated" in r.caveats[0]


BAD_SECTIONS = [
    {"bogus": {}}, {"bom": {"colums": {}}}, {"bom": {"columns": {"sku": "x"}}}, {"bom": {"footprint": "none"}}, {"parts": {"R1": {}}},
    {"parts": {"R1": {"mpn": "a"}, "R1,R2": {"mpn": "b"}}}, {"parts": {"R1": {"populated": "maybe"}}}, {"placement": {"origin": "centre"}},
    {"placement": {"origin": ["1"]}}, {"placement": {"tolerance": "0.1 in"}}, {"placement": {"tolerance": "-1"}},
    {"placement": {"parts": {"J1": {"point": "anchor", "offset": ["1", "2"]}}}}, {"placement": {"parts": {"J1": {}}}},
    {"placement": {"include": {"tht": True}}}, {"placement": {"bottom": {"mirror": True}}}, {"placement": {"bottom": {"mirror_x": "perhaps"}}},
    {"orientation": {"D1": {"direction": "left"}}}, {"orientation": {"D1": {"pin": "1", "direction": "west"}}},
    {"orientation": {"D1": {"at": ["1", "2"]}}},
    {"bodies": {"J1": {}}}, {"bodies": {"J1": {"from": "fab", "rect": ["0", "0", "1", "1"]}}}, {"bodies": {"J1": {"rect": ["0", "0", "1", "1"]}}},
    {"bodies": {"J1": {"rect": ["0", "0", "0", "1"], "source": "x"}}}, {"bodies": {"J1": {"from": "fab", "max_overhang": {"up": "1"}}}},
    {"bodies": {"J1": [{"from": "fab", "name": "a"}, {"from": "fab", "name": "a"}]}},
    {"keepouts": {"a": {}}}, {"keepouts": {"a": {"edge": "left"}}}, {"keepouts": {"a": {"rect": ["0", "0", "1", "1"], "line": ["0", "0", "1", "1"]}}},
    {"board_frame": {"origin": "page"}}, {"fabrication": {"origin": "middle"}}, {"source": ["x"]},
]


@pytest.mark.parametrize("section", BAD_SECTIONS, ids=range(len(BAD_SECTIONS)))
def test_malformed_intent_sections_stop_the_engine(tmp_path, section):
    r, _, rep = one(tmp_path, "mfg.board_size", section, {"width": 50, "height": 30, "tolerance": "0.1"}, board=board())
    assert r["verdict"] == "not_verified" and engine_status(rep)[0] == "unsupported" and "manufacturing" in engine_status(rep)[1]


BAD_PARAMS = [
    ("mfg.bom_consistency", {"compare": ["price"]}), ("mfg.bom_consistency", {"strict": True}), ("mfg.bom_intent", {"parts": []}),
    ("mfg.placement_rows", {"tolerance": "1"}), ("mfg.placement_position", {"parts": "J1"}), ("mfg.orientation", {"pin": "1"}),
    ("mfg.edge", {"others": "silk"}), ("mfg.edge", {"clearance": "-1"}), ("mfg.board_size", {"width": "50", "height": "30"}),
    ("mfg.board_size", {"width": "50", "height": "30", "tolerance": "0.1", "rectangular": "oui"}), ("mfg.keepout", {"areas": ["a", "a"]}),
    ("mfg.fab_files", {"layers": ["Copper"]}), ("mfg.fab_files", {"checks": ["all"]}), ("mfg.fab_files", {"width": "50"}),
    ("mfg.fab_files", {"drill": ["both"]}), ("mfg.fab_files", {"creation_spread": "5 mm"}), ("mfg.fab_files", {"job_file": "maybe"}),
]


@pytest.mark.parametrize("kind,params", BAD_PARAMS, ids=range(len(BAD_PARAMS)))
def test_malformed_parameters_stop_the_engine(tmp_path, kind, params):
    r, _, rep = one(tmp_path, kind, {}, params, board=board())
    assert r["verdict"] == "not_verified" and engine_status(rep)[0] == "unsupported" and "R" in engine_status(rep)[1]


def test_run_validates_by_itself(tmp_path):
    (tmp_path / "i.yaml").write_text("circuitique_intent: 1\nmanufacturing: {bogus: {}}\nrequirements: [{id: A, kind: mfg.edge}]\n")
    (tmp_path / "p.yaml").write_text("circuitique_project: 1\nname: t\nintent: i.yaml\nartifacts: {}\n")
    p = load_project(str(tmp_path / "p.yaml"))
    res = ManufacturingEngine().run(Context(p), p.intent.requirements)
    assert res.status is Status.UNSUPPORTED and res.results[0].verdict is Verdict.NOT_VERIFIED


@pytest.mark.parametrize("kind", KINDS)
def test_no_artifacts_is_never_a_pass(tmp_path, kind):
    params = {"width": 50, "height": 30, "tolerance": "0.1"} if kind == "mfg.board_size" else {}
    r, _, _ = one(tmp_path, kind, {}, params)
    assert r["verdict"] == "not_verified" and r["scope"]["inputs"] == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("junk", [b"", b"\0\1\2", b"\xff\xfe\x00", b"(kicad_pcb", b"hello,world\n1\n", b"(" * 5000])
def test_hostile_files_are_never_a_pass(tmp_path, kind, junk):
    params = {"width": 50, "height": 30, "tolerance": "0.1"} if kind == "mfg.board_size" else {}
    section = {"parts": {"R1": {"mpn": "x"}}, "orientation": {"R1": {"rotation": 0}}, "bodies": {"R1": {"from": "fab"}},
               "keepouts": {"a": {"edge": "left", "width": 5}}, "fabrication": {"origin": "page", "tolerance": "0.01"},
               "placement": {"origin": "page", "y_axis": "up", "units": "mm", "rotation": "ccw", "point": "anchor", "tolerance": "0.1"}}
    r, _, rep = one(tmp_path, kind, section, params, netlist=junk, board=junk, bom=junk, placement=junk, gerbers={"a.gbr": junk, "b.drl": junk},
                    ipc356=junk)
    assert r["verdict"] in ("not_verified", "indeterminate", "fail")
    assert engine_status(rep)[0] == "completed"


def test_inputs_are_exactly_what_was_read(tmp_path):
    files = dict(board=board(fp("R1", 110, 110)), netlist=netlist([("R1", "1k", "l:f", {}, [])]),
                 bom="Ref,Value,Footprint,Qty\nR1,1k,l:f,1\n", placement="Ref,PosX,PosY,Rot,Side\nR1,1,1,0,top\n")
    intent = {"requirements": [{"id": "B", "kind": "mfg.bom_consistency"}, {"id": "P", "kind": "mfg.placement_rows"},
                               {"id": "S", "kind": "mfg.board_size", "width": 50, "height": 30, "tolerance": "0.1"}]}
    res, _, rep = run(tmp_path, intent, **files)
    assert {k: sorted(v["scope"]["inputs"]) for k, v in res.items()} == {
        "B": ["bom", "netlist"], "P": ["board", "netlist", "placement"], "S": ["board"]}
    assert rep["engines"][0]["evidence"]["config"]["B"]["bom"]["columns"]["reference"] == "Ref"
