"""The browser application's server: who may talk to it, what it may touch, and what it does, driven over real HTTP."""
import http.client
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

import pytest

from circuitique.model import LoadError
from circuitique.netlist import load_netlist
from circuitique.verify.engines.base import Engine
from circuitique.verify.engines.structural import StructuralEngine
from circuitique.verify.gui import kinds, spec_tools
from circuitique.verify.gui.server import MAX_BODY, STATIC, App, Refused, Server, requirements_csv
from circuitique.verify.model import Capability, EngineResult, RequirementResult, Status, Validity, Verdict
from circuitique.verify.registry import all_engines
from helpers import make_net

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "opamp_buffer"
EVIL = '<script>alert(1)</script><img src=x onerror=alert(2)>'
INTENT = """# intent header
circuitique_intent: 1
requirements:
  # why S1
  - {id: S1, kind: structure.netlist}   # trailing
  - {id: F1, kind: fake.slow}
"""
PROJECT = """circuitique_project: 1
name: demo
intent: intent.yaml
artifacts: {spec: spec.yaml, netlist: opamp_buffer.net, board: opamp_buffer.kicad_pcb, schematic: opamp_buffer.kicad_sch}
"""


class Slow(Engine):
    """Runs until released or cancelled."""

    name, kinds = "slow", ("fake.slow",)
    release = threading.Event()

    def probe(self, project=None):
        return Capability(self.name, True, "1", None, "external", self.kinds)

    def run(self, ctx, reqs):
        while not self.release.is_set() and not ctx.cancel.is_set():
            time.sleep(0.01)
        ok = not ctx.cancel.is_set()
        return EngineResult(self.name, Status.COMPLETED if ok else Status.CANCELLED, "", "1", results=[
            RequirementResult(r.id, Verdict.PASS, EVIL, self.name, Validity.VALID, Status.COMPLETED) for r in reqs] if ok else [])


class Client:
    def __init__(self, server):
        self.server, self.port = server, server.server_port

    def raw(self, method="POST", path="/api/state", body=b"{}", **over):
        h = {"Host": f"localhost:{self.port}", "X-Circuitique-Token": self.server.token, "Content-Type": "application/json", "Content-Length": str(len(body))}
        h.update({k.replace("_", "-"): v for k, v in over.items()})
        c = http.client.HTTPConnection("localhost", self.port, timeout=10)
        c.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for k, v in h.items():
            if v is not None:
                c.putheader(k, v)
        c.endheaders()
        if body:
            c.send(body)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data, r.headers

    def call(self, api, status=200, /, **args):
        code, data, _ = self.raw(path=f"/api/{api}", body=json.dumps(args).encode())
        out = json.loads(data)
        assert code == status, out
        return out

    def finish(self):
        for _ in range(1000):
            job = self.call("job")["job"]
            if job["state"] != "running":
                return job
            time.sleep(0.01)
        raise AssertionError("the job did not end")


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / "design"
    d.mkdir()
    for f in ("spec.yaml", "opamp_buffer.net", "opamp_buffer.kicad_pcb", "opamp_buffer.kicad_sch"):
        shutil.copy(EXAMPLE / f, d / f)
    (d / "intent.yaml").write_text(INTENT)
    (d / "project.yaml").write_text(PROJECT)
    (tmp_path / "secret.yaml").write_text("circuitique_project: 1\nname: secret\nartifacts: {}\n")
    return d


@pytest.fixture
def gui(proj):
    Slow.release = threading.Event()
    server = Server(App(str(proj), engines=lambda: [StructuralEngine(), Slow()]))
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    yield Client(server)
    Slow.release.set()
    server.app.close()
    server.shutdown()
    server.server_close()


# ---- who may talk to it

def test_binds_the_loopback_interface_only(gui):
    import ipaddress
    assert ipaddress.ip_address(gui.server.socket.getsockname()[0]).is_loopback


@pytest.mark.parametrize("token", [None, "", "wrong", "é"])
def test_token_is_required(gui, token):
    code, data, _ = gui.raw(X_Circuitique_Token=token.encode() if token else token)
    assert code == 401 and b"root" not in data


def test_tokens_differ_between_sessions(gui, proj):
    other = Server(App(str(proj)))
    other.server_close()
    assert other.token != gui.server.token and len(other.token) >= 32


@pytest.mark.parametrize("host", ["evil.example", "evil.example:{port}", "localhost", "localhost:1", "localhost.evil.example:{port}", None, "LOCALHOST@evil:{port}"])
@pytest.mark.parametrize("method, path", [("POST", "/api/state"), ("GET", "/")])
def test_wrong_host_is_refused(gui, host, method, path):
    code, _, _ = gui.raw(method, path, Host=host.format(port=gui.port) if host else None)
    assert code in (400, 403)


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://localhost", "http://localhost:1", "https://localhost:{port}", ""])
def test_cross_origin_is_refused(gui, origin):
    assert gui.raw(Origin=origin.format(port=gui.port))[0] == 403


def test_same_origin_is_accepted(gui):
    assert gui.raw(Origin=f"http://localhost:{gui.port}", Sec_Fetch_Site="same-origin")[0] == 200


@pytest.mark.parametrize("site", ["cross-site", "same-site", "none"])
def test_fetch_metadata_is_checked(gui, site):
    assert gui.raw(Sec_Fetch_Site=site)[0] == 403


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "application/jsonx"])
def test_only_json_is_accepted(gui, ctype):
    assert gui.raw(Content_Type=ctype)[0] == 415


@pytest.mark.parametrize("body", [b"", b"{", b"\xff", b"[" * 200000, b"null", b"[]", b'"x"', b"1"])
def test_malformed_bodies(gui, body):
    assert gui.raw(body=body)[0] == 400


def test_oversized_body_is_refused_unread(gui):
    assert gui.raw(body=b"", Content_Length=str(MAX_BODY + 1))[0] == 413


@pytest.mark.parametrize("over", [{"Content_Length": None}, {"Content_Length": "-1"}, {"Content_Length": "1e3"}, {"Transfer_Encoding": "chunked"}])
def test_length_must_be_stated(gui, over):
    assert gui.raw(body=b"", **over)[0] == 411


@pytest.mark.parametrize("path", ["/api/close", "/api/__init__", "/api/../state", "/api/", "/api/project", "/api/state/", "/api/state?x=1", "/state", "/api/inside"])
def test_only_listed_calls_exist(gui, path):
    assert gui.raw(path=path)[0] == 404


@pytest.mark.parametrize("path", ["/../server.py", "/static/app.js", "/..%2fserver.py", "//server.py", "/app.js/..", "/project.yaml", "/%2e%2e/%2e%2e/etc/passwd", "/app.js%00", "/server.py"])
def test_static_traversal(gui, path):
    assert gui.raw("GET", path, body=b"")[0] == 404


@pytest.mark.parametrize("method", ["PUT", "DELETE", "OPTIONS", "PATCH"])
def test_other_methods(gui, method):
    code, _, headers = gui.raw(method)
    assert code in (403, 501) and "Access-Control-Allow-Origin" not in headers


@pytest.mark.parametrize("path", sorted(STATIC))
def test_static_files_and_headers(gui, path):
    code, data, headers = gui.raw("GET", path, body=b"")
    csp = headers["Content-Security-Policy"]
    assert code == 200 and data and gui.server.token.encode() not in data
    assert "default-src 'none'" in csp and "unsafe" not in csp and "frame-ancestors 'none'" in csp
    assert headers["X-Content-Type-Options"] == "nosniff" and headers["Cache-Control"] == "no-store"


def test_front_end_loads_nothing_from_elsewhere():
    from circuitique.verify.html_report import STATIC as where
    for name in {n for n, _ in STATIC.values()}:
        text = (Path(where) / name).read_text(encoding="utf-8").replace("http://www.w3.org/2000/svg", "")
        assert "http:" not in text and "https:" not in text and "eval(" not in text and "document.write" not in text


# ---- what it may touch

@pytest.mark.parametrize("path", ["../secret.yaml", "/etc/hosts", "a/../../secret.yaml", "", None, 3, "x\0y", "project.yaml/../../secret.yaml"])
def test_open_stays_inside(gui, path):
    code, data, _ = gui.raw(path="/api/open", body=json.dumps({"path": path}).encode())
    assert code in (400, 403) and b"secret" not in data.replace(b"secret.yaml", b"")


def test_symlink_out_of_the_tree_is_refused(gui, proj):
    os.symlink(proj.parent / "secret.yaml", proj / "link.yaml")
    assert "outside" in gui.call("open", 403, path="link.yaml")["error"]


@pytest.mark.parametrize("line", ["artifacts: {spec: ../secret.yaml}", "artifacts: {spec: /etc/hosts.yaml}"])
def test_spec_outside_is_neither_read_nor_written(gui, proj, line):
    (proj / "project.yaml").write_text("circuitique_project: 1\nname: demo\n" + line + "\n")
    before = (proj.parent / "secret.yaml").read_bytes()
    gui.call("read", 403, which="spec")
    gui.call("save", 403, which="spec", text="nets: {A: [R1.1]}", etag="absent")
    assert (proj.parent / "secret.yaml").read_bytes() == before


def test_only_yaml_is_edited(gui, proj):
    (proj / "project.yaml").write_text("circuitique_project: 1\nname: demo\nartifacts: {spec: opamp_buffer.net}\n")
    assert "not a YAML file" in gui.call("read", 403, which="spec")["error"]


@pytest.mark.parametrize("which", ["netlist", "../secret.yaml", "", None, "board"])
def test_only_the_three_files_are_readable(gui, which):
    gui.call("read", 409, which=which)


def test_run_refuses_files_outside_the_tree(gui, proj):
    shutil.move(proj / "opamp_buffer.net", proj.parent / "x.net")
    (proj / "project.yaml").write_text(PROJECT.replace("opamp_buffer.net", "../x.net"))
    assert "outside" in gui.call("verify", 403, engines=["structural"])["error"]
    (proj / "project.yaml").write_text(PROJECT.replace("netlist: opamp_buffer.net, ", ""))
    (proj / "intent.yaml").write_text("circuitique_intent: 1\nmodels: {U1: {include: ../secret.yaml}}\n")
    assert "outside" in gui.call("verify", 403, engines=["structural"])["error"]


@pytest.mark.parametrize("name", ["../project.yaml", "verify-x.json", "/etc/passwd", None, "verify-20260101T000000Z.json/..", "coverage-checkpoint.jsonl"])
def test_report_names(gui, name):
    gui.call("report", 404, name=name)


def test_redirected_store_is_refused(gui, proj):
    os.symlink(proj.parent, proj / ".circuitique")
    gui.call("save", 403, which="intent", text=INTENT + "# x\n", etag=gui.call("read", which="intent")["etag"])
    assert (proj / "intent.yaml").read_text() == INTENT


# ---- editing

def test_save_writes_a_backup(gui, proj):
    d = gui.call("read", which="intent")
    out = gui.call("save", which="intent", text=d["text"] + "# more\n", etag=d["etag"])
    assert (proj / "intent.yaml").read_text() == INTENT + "# more\n"
    assert (proj / out["backup"]).read_text() == INTENT
    assert gui.call("read", which="intent")["etag"] == out["etag"]
    assert not [f for f in os.listdir(proj) if f.startswith(".circuitique-")]


def test_save_is_refused_if_the_file_changed(gui, proj):
    d = gui.call("read", which="intent")
    (proj / "intent.yaml").write_text(INTENT + "# by someone else\n")
    assert "changed on disk" in gui.call("save", 409, which="intent", text=INTENT, etag=d["etag"])["error"]
    gui.call("save", 409, which="intent", text=INTENT)
    gui.call("save", 409, which="intent", text=INTENT, etag="absent")
    assert (proj / "intent.yaml").read_text().endswith("someone else\n")


def test_save_of_text_that_does_not_load(gui, proj):
    d = gui.call("read", which="intent")
    gui.call("save", 422, which="intent", text="requirements: [", etag=d["etag"])
    assert (proj / "intent.yaml").read_text() == INTENT
    gui.call("save", which="intent", text="requirements: [", etag=d["etag"], anyway=True)
    p = gui.call("read", which="project")
    gui.call("save", 422, which="project", text="name: x", etag=p["etag"], anyway=True)
    assert (proj / "project.yaml").read_text() == PROJECT


def test_line_endings_and_mode_are_kept(gui, proj):
    (proj / "intent.yaml").write_bytes(INTENT.replace("\n", "\r\n").encode())
    os.chmod(proj / "intent.yaml", 0o600)
    d = gui.call("read", which="intent")
    gui.call("save", which="intent", text=d["text"] + "# x\n", etag=d["etag"])
    data = (proj / "intent.yaml").read_bytes()
    assert data == (INTENT + "# x\n").replace("\n", "\r\n").encode() and os.stat(proj / "intent.yaml").st_mode & 0o777 == 0o600


def test_invalid_text_is_refused(gui):
    gui.call("check", 400, which="intent", text="\ud800")
    gui.call("check", 400, which="intent", text=None)


def test_check_uses_the_loaders_and_the_engines(gui):
    out = gui.call("check", which="intent", text="circuitique_intent: 1\nrequirements:\n  - {id: A, kind: x.y}\n")
    assert not out["fatal"] and out["problems"][0] | {"message": ""} == {"message": "", "section": "requirements", "id": "A", "field": "kind"}
    out = gui.call("check", which="intent", text="circuitique_intent: 1\nrequirements:\n  - {id: A, kind: x.y, scenario: up}\n")
    assert out["fatal"][0]["id"] == "A" and out["fatal"][0]["field"] == "scenario"


def test_engine_messages_are_put_next_to_their_field(proj):
    app = App(str(proj))
    text = ("circuitique_intent: 1\nscenarios: {up: {ground: J1.2, sources: {V1: {kind: V, plus: J1.1, minus: J1.2, dc: 5}}, analysis: {type: op}}}\n"
            "requirements:\n  - {id: V1, kind: sim.voltage, scenario: up, at: J1.1, min: 5 A}\n")
    if not any("sim.voltage" in e.kinds for e in app.engines()):
        pytest.skip("no simulation engine")
    got = [p for p in app.do_check({"which": "intent", "text": text})["problems"] if p.get("engine") == "ngspice"]
    assert [(p["section"], p["id"], p["field"]) for p in got] == [("requirements", "V1", "min")]


def test_edit_keeps_everything_else(gui):
    out = gui.call("edit", text=INTENT, section="requirements", key="S1", value={"id": "S1", "kind": "structure.netlist", "text": "null", "n": {"$yaml": "[1, a]"}, "x": "", "$merge": {"$yaml": "{z: 1}"}})
    assert out["text"] == INTENT.replace("{id: S1, kind: structure.netlist}", "{id: S1, kind: structure.netlist, text: 'null', n: ['1', a], z: '1'}".replace("'1'", "1"))
    assert out["lost"] == []


@pytest.mark.parametrize("text, section, key, value, lost", [
    (INTENT, "requirements", "N", {"id": "N", "kind": "k"}, 0),
    (INTENT, "requirements", "F1", None, 0),
    (INTENT, "requirements", "S1", None, 1),
    (INTENT, "scenarios", "up", {"ground": "J1.2", "sources": {"V": {"kind": "V"}}}, 0),
    ("a: 1 # c\nrequirements: [{id: A}]\n", "requirements", "B", {"id": "B"}, 1),
    ("a: 1 # c\nrequirements: []\n", "requirements", "B", {"id": "B"}, 0),
    ("a: 1 # c\nrequirements:\n", "requirements", "B", {"id": "B"}, 0),
    ("models:\n  U1:\n    open: true # c\n  U2: {open: true}\n", "models", "U1", {"short": [["1", "2"]]}, 0),
    ("models:\n  U1:\n    open: true # c\n    source: x\n  U2: {open: true}\n", "models", "U1", {"short": [["1", "2"]]}, 1),
    ("models:\n  U1: # c\n    open: true\n", "models", "U1", None, 1),
    ("nets:\n  GND: [J1.1]   # c\n", "nets", "GND", ["J1.1", "J1.2"], 0),
    ("# c\nnets:\n  GND:\n    - J1.1\n    - J1.2\n", "nets", "VCC", ["J2.1"], 0),
    ("", "nets", "VCC", ["J2.1"], 0),
])
def test_edit_changes_exactly_the_data_and_reports_lost_comments(text, section, key, value, lost):
    out, gone = spec_tools.edit(text, section, key, value)
    want = spec_tools.load(text) or {}
    if section == "requirements":
        items = [r for r in want.get(section) or [] if r["id"] != key]
        assert {r["id"]: r for r in spec_tools.load(out)[section]} == {r["id"]: r for r in items + ([value] if value else [])}
    else:
        want = {**(want.get(section) or {}), key: value}
        assert (spec_tools.load(out)[section] or {}) == {k: v for k, v in want.items() if v is not None}
    assert len(gone) == lost
    kept = [c for _, c in spec_tools._comments(out)]
    assert len(kept) + lost == len(spec_tools._comments(text))
    assert {k: v for k, v in (spec_tools.load(out)).items() if k != section} == {k: v for k, v in (spec_tools.load(text) or {}).items() if k != section}


@pytest.mark.parametrize("value", ["null", "true", "~", "", "10k", "1e-9", "a: b", "# no", "- x", "'", '"', "é", "010", "yes", "0x10", "line\nbreak", " pad ", "{", "a, b", "[x]", "*a", "&a", "!t", "%d", "@", "`"])
def test_text_survives_a_round_trip(value):
    for flow in (True, False):
        assert spec_tools.load(spec_tools.dump({"k": [value, {value + "k": value}]}, flow)) == {"k": [value, {value + "k": value}]}


def test_an_edit_that_changes_nothing_leaves_the_text_alone():
    text = "models:\n  U1:   # c\n    pins: [\"1\",   '2']\n    source: x\n"
    assert spec_tools.edit(text, "models", "U1", {"source": "x", "pins": ["1", "2"]}) == (text, [])


def test_rename_keeps_the_order_and_refuses_a_clash():
    out, _ = spec_tools.edit("nets:\n  A: [R1.1]\n  B: [R1.2]\n", "nets", "A", ["R1.1"], rename="C")
    assert list(spec_tools.load(out)["nets"]) == ["C", "B"]
    with pytest.raises(LoadError):
        spec_tools.edit(out, "nets", "C", ["R1.1"], rename="B")


# ---- specification: vocabulary and snippets

def vocabulary_net(nets, value="10k", fp="R_0603"):
    return make_net({"R1": (value, fp), "R2": (value, fp), "R10": (value, fp)}, nets)


def test_vocabulary_carries_no_connectivity_value_or_net_name(gui, proj):
    """Two designs with the same pins but different connectivity, net names and values give byte-identical vocabularies."""
    a = vocabulary_net({"ALPHA_NET": [("R1", "1"), ("R2", "2")], "BETA_NET": [("R1", "2"), ("R10", "1"), ("R2", "1")], "Net-(R10-Pad2)": [("R10", "2")]})
    b = vocabulary_net({"OTHER": [("R10", "2"), ("R2", "1"), ("R1", "1")], "X": [("R2", "2"), ("R10", "1")], "unconnected-(R1-Pad2)": [("R1", "2")]}, "47uF_SECRET", "C_0805_SECRET")
    got = []
    for text in (a, b):
        (proj / "opamp_buffer.net").write_text(text)
        out = gui.call("vocabulary", text="nets: {}\n")
        assert set(out) == {"parts", "file", "sha256", "text"}
        assert all(set(p) == {"ref", "pins"} and all(set(x) == {"num", "name"} for x in p["pins"]) for p in out["parts"])
        blob = json.dumps(out)
        assert not any(x in blob for x in ("ALPHA", "BETA", "OTHER", "Net-(", "unconnected", "SECRET", "10k", "0603"))
        got.append(out["parts"])
    assert got[0] == got[1]
    assert [p["ref"] for p in got[0]] == ["R1", "R2", "R10"]


def test_vocabulary_of_the_example_is_complete(gui):
    design = load_netlist(str(EXAMPLE / "opamp_buffer.net"))
    pins = {(p["ref"], x["num"]) for p in gui.call("vocabulary")["parts"] for x in p["pins"]}
    assert set(design.pins) <= pins


def test_import_is_recorded_once_in_the_header():
    text = spec_tools.mark_vocabulary("# mine\nnets: {}\n", "a\nb.net", "ab" * 32, "2026-01-01")
    text = spec_tools.mark_vocabulary(text, "b.net", "cd" * 32, "2026-01-02")
    assert text.count(spec_tools.HEADER) == 1 and text.split("\n")[0].endswith("were not imported.") and "cdcdcdcdcdcdcdcd" in text
    assert text.endswith("# mine\nnets: {}\n")


def test_generated_specifications_are_labelled(gui):
    design = load_netlist(str(EXAMPLE / "opamp_buffer.net"))
    nets: dict = {}
    for (r, p), n in design.connected_pins().items():
        nets.setdefault(n, []).append(f"{r}.{p}")
    copied = gui.call("check", which="spec", text=spec_tools.dump({"nets": nets}))
    assert any("exactly the netlist's" in p["message"] for p in copied["problems"])
    auto = gui.call("check", which="spec", text="nets:\n  Net-(R1-Pad1): [R1.1]\n")
    assert any("KiCad generates" in p["message"] for p in auto["problems"])
    said = gui.call("check", which="spec", text="# exported from the schematic\nnets: {A: [R1.1]}\n")
    assert any("comment says" in p["message"] for p in said["problems"])


@pytest.mark.parametrize("text", [(EXAMPLE / "spec.yaml").read_text(), "# This file was NOT\n# generated from the KiCad files; written before they existed.\nnets: {A: [R1.1]}\n"])
def test_independent_specifications_are_not_accused(gui, text):
    out = gui.call("check", which="spec", text=text)
    assert out["problems"] == [] and out["fatal"] == []


@pytest.mark.parametrize("name, fields, nets", [
    ("decoupling", {"C": {"ref": "C1", "a": "1", "b": "2"}, "supply": "+5V", "ground": "GND"}, {"+5V": ["C1.1"], "GND": ["C1.2"]}),
    ("series", {"R": {"ref": "R1", "a": "1", "b": "2"}, "in": "A", "out": "B"}, {"A": ["R1.1"], "B": ["R1.2"]}),
    ("divider", {"R_top": {"ref": "R1", "a": "1", "b": "2"}, "R_bottom": {"ref": "R2", "a": "1", "b": "2"}, "top": "V", "tap": "M", "bottom": "G"},
     {"V": ["R1.1"], "M": ["R1.2", "R2.1"], "G": ["R2.2"]}),
    ("rc_lowpass", {"R": {"ref": "R1", "a": "1", "b": "2"}, "C": {"ref": "C1", "a": "1", "b": "2"}, "in": "I", "out": "O", "ground": "G"}, {"I": ["R1.1"], "O": ["R1.2", "C1.1"], "G": ["C1.2"]}),
    ("rc_highpass", {"R": {"ref": "R1", "a": "1", "b": "2"}, "C": {"ref": "C1", "a": "1", "b": "2"}, "in": "I", "out": "O", "reference": "G"}, {"I": ["C1.1"], "O": ["C1.2", "R1.1"], "G": ["R1.2"]}),
    ("pull", {"R": {"ref": "R1", "a": "1", "b": "2"}, "signal": "S", "to": "V"}, {"S": ["R1.1"], "V": ["R1.2"]}),
])
def test_snippets(gui, name, fields, nets):
    fields["R" if "R" in fields else "C" if "C" in fields else "R_top"]["value"] = "4k7"
    out = gui.call("connect", text="# mine\n", snippet=name, fields=fields)
    obj = spec_tools.load(out["text"])
    assert obj["nets"] == nets and [v["value"] for v in obj["parts"].values()] == ["4k7"] and out["text"].startswith("# mine\n")
    assert spec_tools.spec_problems(out["text"]) == []


def test_a_pin_is_never_put_on_two_nets(gui):
    text = "nets:\n  A: [R1.1]\n"
    assert "already on net A" in gui.call("connect", 422, text=text, joins={"B": ["R1.1"]})["error"]
    gui.call("connect", 422, text=text, snippet="series", fields={"R": {"ref": "R1", "a": "1", "b": "1"}, "in": "A", "out": "B"})
    gui.call("connect", 422, text=text, snippet="series", fields={"R": {"ref": "R1", "a": "1", "b": "2"}, "in": "A", "out": "A"})
    gui.call("connect", 422, text="parts:\n  R1: {value: 1k}\n", joins={}, values={"R1": "2k"})


def test_every_snippet_has_parts_for_its_fields():
    assert set(spec_tools._TWO) == set(spec_tools.SNIPPETS)
    for name, (_, _, fields) in spec_tools.SNIPPETS.items():
        assert {x for t in spec_tools._TWO[name] for x in t} == set(fields)


def test_every_installed_kind_has_a_form():
    missing = [k for e in all_engines() for k in e.kinds if k not in kinds.KINDS]
    assert not missing


# ---- project

def test_files_are_found_and_roles_guessed(gui, proj):
    (proj / "fab" / "gerbers").mkdir(parents=True)
    (proj / "fab" / "gerbers" / "x-F_Cu.gtl").write_text("G04*")
    (proj / "fab" / "bom.csv").write_text("a")
    (proj / "fab" / "assembly_pos.csv").write_text("a")
    (proj / "fab" / "pos.csv").write_text("a")
    got = {f["path"]: f["role"] for f in gui.call("files")["files"]}
    assert got == {"project.yaml": "circuitique_project", "intent.yaml": "intent", "spec.yaml": "spec", "opamp_buffer.net": "netlist", "opamp_buffer.kicad_pcb": "board",
                   "opamp_buffer.kicad_sch": "schematic", "fab/bom.csv": "bom", "fab/assembly_pos.csv": "placement", "fab/pos.csv": "kicad_pos", "fab/gerbers": "gerbers"}


def test_create_a_project(gui, proj):
    out = gui.call("create", path="new.yaml", name="n", intent="req.yaml", artifacts={"netlist": "opamp_buffer.net", "spec": "spec.yaml", "board": ""})
    assert out["project"] == "new.yaml" and out["name"] == "n"
    assert (proj / "req.yaml").read_text() == "circuitique_intent: 1\nrequirements: []\n"
    gui.call("create", 409, path="new.yaml", name="n", artifacts={})
    gui.call("create", 403, path="../new2.yaml", name="n", artifacts={})
    gui.call("create", 403, path="new3.yaml", name="n", artifacts={"netlist": "../secret.yaml"})
    gui.call("create", 400, path="new.net", name="n", artifacts={})
    gui.call("create", 422, path="new4.yaml", name="", artifacts={})
    assert not (proj / "new3.yaml").exists() and not (proj.parent / "new2.yaml").exists()


def test_artifacts_show_lineage_and_missing_files(gui, proj):
    os.unlink(proj / "opamp_buffer.kicad_pcb")
    rows = {r["role"]: r for r in gui.call("artifacts")["artifacts"]}
    assert rows["board"]["exists"] is False and rows["board"]["sha256"] is None and rows["netlist"]["derived_from"] == ["schematic"]
    assert len(rows["netlist"]["sha256"]) == 64


def test_directory_without_a_project(tmp_path):
    app = App(str(tmp_path))
    assert app.do_state({})["project"] is None and app.do_files({})["files"] == []
    with pytest.raises(LoadError):
        App(str(tmp_path / "nothing"))


# ---- runs

def test_run_results_and_evidence(gui, proj):
    Slow.release.set()
    gui.call("verify", engines=["structural", "slow"])
    job = gui.finish()
    assert job["state"] == "done" and job["done"] == 2
    rows = gui.call("reports")["reports"]
    assert rows[0]["name"] == job["report"] and rows[0]["outcome"] == "incomplete"    # nothing shows that the netlist is an export of the schematic
    rep = gui.call("report", name=job["report"])
    html = "".join(h for _, _, h in rep["sections"])
    assert EVIL not in html and "&lt;script&gt;alert(1)" in html and "<img" not in html
    assert all(r["validity"] == "valid" for r in gui.call("evidence", name=job["report"])["rows"] if r["engine"] == "structural")
    (proj / "spec.yaml").write_text((proj / "spec.yaml").read_text() + "\n# edited\n")
    row = next(r for r in gui.call("evidence", name=job["report"])["rows"] if r["engine"] == "structural")
    assert row["validity"] == "stale" and "spec changed" in row["reasons"]


def test_engines_left_out_are_not_verified(gui):
    gui.call("verify", engines=["structural"])
    rep = gui.call("report", name=gui.finish()["report"])
    assert rep["outcome"] == "incomplete"
    gui.call("verify", 400, engines=[])
    gui.call("verify", 400, engines=["nobody"])
    gui.call("verify", 400, engines=["structural"], timeout=True)
    gui.call("verify", 400, engines=["structural"], timeout=1e9)


def test_one_run_at_a_time_and_nothing_is_written_meanwhile(gui, proj):
    d = gui.call("read", which="intent")
    gui.call("verify", engines=["slow"])
    codes = []

    def again():
        codes.append(gui.raw(path="/api/verify", body=b'{"engines": ["slow"]}')[0])
    threads = [threading.Thread(target=again) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert codes == [409] * 6
    gui.call("coverage", 409)
    gui.call("save", 409, which="intent", text=INTENT + "#\n", etag=d["etag"])
    gui.call("open", 409, path="project.yaml")
    assert (proj / "intent.yaml").read_text() == INTENT
    Slow.release.set()
    assert gui.finish()["state"] == "done"


def test_concurrent_starts_give_one_run(gui):
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(gui.raw(path="/api/verify", body=b'{"engines": ["slow"]}')[0])) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200] + [409] * 7


def test_cancel(gui):
    job = gui.call("verify", engines=["slow"])
    gui.call("cancel", id="another")
    assert gui.call("job")["job"]["cancelling"] is False
    gui.call("cancel", id=job["id"])
    done = gui.finish()
    assert done["state"] == "cancelled"
    assert gui.call("report", name=done["report"])["outcome"] == "incomplete"


def test_failing_run_is_reported_and_releases_the_lock(gui, proj, monkeypatch):
    import circuitique.verify.gui.server as s
    monkeypatch.setattr(s, "run_project", lambda *a, **k: 1 / 0)
    gui.call("verify", engines=["slow"])
    job = gui.finish()
    assert job["state"] == "failed" and "ZeroDivisionError" in job["error"] and job["report"] is None
    gui.call("verify", engines=["slow"])


def test_coverage_campaign(gui, proj, monkeypatch):
    import circuitique.verify.coverage as cov
    seen = {}

    def fake(project, **kw):
        seen.update(kw)
        kw["progress"](done=1, total=2, id="m1", state="executed")
        return {"tool": "circuitique", "kind": "coverage", "cancelled": False, "columns": [], "mutants": [], "states": {}, "analysis": {"defects_detected": 0, "defects_executed": 0}}
    monkeypatch.setattr(cov, "run_coverage", fake)
    gui.call("coverage", seed=7, cap=2, workers=3, categories=["design"], timeout=9)
    job = gui.finish()
    assert job["state"] == "done" and (seen["seed"], seen["cap"], seen["workers"], seen["categories"], seen["timeout"]) == (7, 2, 3, ["design"], 9)
    assert gui.call("report", name=job["report"])["changed"] == []
    (proj / "intent.yaml").write_text(INTENT + "#\n")
    assert gui.call("report", name=job["report"])["changed"] == ["intent"]
    for bad in ({"categories": ["x"]}, {"workers": 0}, {"workers": 99}, {"seed": -1}, {"cap": "4"}):
        gui.call("coverage", 400, **bad)


def fake_coverage(seen, **extra):
    def fake(project, **kw):
        seen.update(kw)
        return {"tool": "circuitique", "kind": "coverage", "cancelled": False, "columns": [], "mutants": [], "states": {}, "planned": 1,
                "analysis": {"defects_detected": 0, "defects_executed": 1}, **extra}
    return fake


def test_targeted_coverage_takes_selectors_and_engines(gui, proj, monkeypatch):
    import circuitique.verify.coverage as cov
    seen = {}
    rec = {"id": "R1", "basis": "observed", "category": "missing_requirement", "gap": EVIL, "missing_information": "the intended value of R1",
           "evidence": [{"mutant": "value_x10:R1", "outcome": "missed", "checks": ["structural netlist"]}], "template": EVIL, "requirement_kind": "structure.netlist",
           "targeted_test": "circuitique coverage project.yaml --select part=R1 --select operator=value_x10", "why": "", "addresses": 1,
           "priority": {"uncovered_defects": 1, "critical": [], "engine_available": True}}
    monkeypatch.setattr(cov, "run_coverage", fake_coverage(seen, selection={"selectors": ["part=R1"], "clauses": [["part=R1"]], "named": [], "engines": ["structural"],
                                                                             "operators": [], "unmatched_operators": []}, recommendations=[rec], recommendation_notes=[]))
    gui.call("coverage", select={"part": " R1, C1 ", "pin": "", "operator": ["value_x10"]}, engines=["structural"], workers=2, timeout=9)
    job = gui.finish()
    s = seen["selection"]
    # what the form gave, as the command line would have it; empty fields are no selector; with selectors every matching target is made
    assert (s.text(), s.engines, seen["cap"]) == ("part=R1,C1 and operator=value_x10", ("structural",), 0)
    assert gui.call("reports")["reports"][0]["targeted"] is True
    html = gui.call("report", name=job["report"])["sections"][0][2]
    assert "Targeted campaign." in html and EVIL not in html and hr_esc(EVIL) in html
    run = re.search(r'class="run-targeted" data-run="([^"]*)"', html).group(1).replace("&quot;", '"')
    assert json.loads(run) == {"select": ["part=R1", "operator=value_x10"], "engines": []}
    # the button's selection is what the call takes
    gui.call("coverage", select=json.loads(run)["select"], engines=[])
    gui.finish()
    assert seen["selection"].text() == "part=R1 and operator=value_x10" and seen["selection"].engines == () and seen["cap"] == 0
    gui.call("coverage", select=["pin=U1.3"], cap=2)
    gui.finish()
    assert seen["cap"] == 2
    gui.call("coverage", engines=["slow"])      # engines alone: the whole campaign, other engines not evaluated
    gui.finish()
    assert not seen["selection"].selects and seen["selection"].engines == ("slow",) and seen["cap"] == 4
    gui.call("coverage")
    gui.finish()
    assert seen["selection"] is None


@pytest.mark.parametrize("args, message", [
    ({"select": {"colour": "red"}}, "unknown key 'colour'"), ({"select": {"pin": "R1"}}, "a pin is written REF.PIN, for example R1.2 (not 'R1')"),
    ({"select": ["part"]}, "expected KEY=VALUE"), ({"select": "part=R1"}, "select: expected"), ({"select": {"part": 3}}, "part: expected text"),
    ({"select": {"part": "R1"}, "engines": ["nobody"]}, "no such engine: nobody"), ({"engines": "structural"}, "engines: expected a list"),
    ({"select": {"part": "R1"}, "cap": -1}, "limit per operator"),
])
def test_a_malformed_selection_is_refused_before_anything_runs(gui, monkeypatch, args, message):
    import circuitique.verify.coverage as cov
    seen = {}
    monkeypatch.setattr(cov, "run_coverage", fake_coverage(seen))
    out = gui.call("coverage", 400, **args)
    assert message in out["error"] and seen == {} and gui.call("job")["job"] is None


def test_a_selector_that_names_nothing_ends_the_run_with_that_message(gui, monkeypatch):
    from circuitique.verify import kicad_cli
    monkeypatch.setenv(kicad_cli.ENV_VAR, "/no/such/kicad-cli")       # parts and nets then come from the netlist and the board
    gui.call("coverage", select={"part": "RX9"}, engines=["structural"], workers=1)
    job = gui.finish()
    assert job["state"] == "failed" and "part=RX9 matches nothing in this project" in job["error"] and job["report"] is None


def test_verify_results_carry_recommendations(gui):
    Slow.release.set()
    gui.call("verify", engines=["structural", "slow"])
    rep = gui.call("report", name=gui.finish()["report"])
    secs = {i: h for i, _, h in rep["sections"]}
    assert "<h3>Observed" in secs["recommendations"] and "<h3>General" in secs["recommendations"]


def hr_esc(text):
    from circuitique.verify.html_report import esc
    return esc(text)


def test_exports(gui, proj):
    Slow.release.set()
    gui.call("verify", engines=["structural", "slow"])
    name = gui.finish()["report"]
    html = gui.call("export", name=name, format="html", save=True)
    assert html["content"].startswith("<!doctype html>") and EVIL not in html["content"] and (proj / html["saved"]).read_text() == html["content"]
    assert json.loads(gui.call("export", name=name, format="json")["content"])["outcome"] == "incomplete"
    assert "Result: INCOMPLETE (2 pass, 0 fail, 0 not verified, 0 indeterminate" in gui.call("export", name=name, format="text")["content"]
    assert gui.call("export", name=name, format="csv")["content"].count("\n") == 3
    gui.call("export", 400, name=name, format="exe")


def test_csv_defuses_formulas():
    r = {"id": "A", "kind": "k", "text": "=HYPERLINK(1)", "scenario": None, "source": "@x", "verdict": "pass", "reason": "+1 V", "engine": "e", "status": "completed", "validity": "valid",
         "limits": {"min": "-3"}, "caveats": [], "measurements": [{"name": "v", "value": -2.5, "unit": "V"}]}
    row = requirements_csv({"requirements": [r]}).split("\n")[1]
    assert "'=HYPERLINK" in row and "'@x" in row and "'+1 V" in row and ",-2.5,V,-3," in row


def test_damaged_report_is_listed_with_its_error(gui, proj):
    (proj / ".circuitique").mkdir()
    (proj / ".circuitique" / "verify-20260101T000000Z.json").write_text("{")
    (proj / ".circuitique" / "coverage-20260101T000000Z.json").write_text("[]")
    assert all(r["error"] for r in gui.call("reports")["reports"]) and len(gui.call("reports")["reports"]) == 2


@pytest.mark.skipif(os.name != "posix", reason="signals")
@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM"])
def test_process_ends_cleanly_on_a_signal(proj, sig):
    import signal
    import subprocess
    import sys
    code = ("import argparse, sys; from circuitique.verify.gui.server import add_gui_command as add; p = argparse.ArgumentParser(); add(p.add_subparsers()); "
            "a = p.parse_args(['gui', sys.argv[1], '--no-browser']); sys.exit(a.func(a))")
    src = str(Path(__file__).resolve().parent.parent / "src")
    with subprocess.Popen([sys.executable, "-c", code, str(proj)], stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": src}) as p:
        try:
            line = p.stdout.readline()
            assert re.match(r"Circuitique is running at http://[0-9.]+:\d+/#token=", line), line
            p.stdout.readline()
            time.sleep(0.2)
            p.send_signal(getattr(signal, sig))
            assert p.wait(timeout=30) == 0
        finally:
            p.kill()               # only does something if the test failed; otherwise leaving the block would wait for ever


def test_command_line_arguments():
    import argparse
    from circuitique.verify.gui.server import add_gui_command
    p = argparse.ArgumentParser()
    add_gui_command(p.add_subparsers())
    a = p.parse_args(["gui", "x", "--port", "8080", "--no-browser"])
    assert (a.path, a.port, a.no_browser) == ("x", 8080, True)
    with pytest.raises(SystemExit):
        p.parse_args(["gui", "--port", "70000"])


# ---- found by review

EMPTY = "circuitique_intent: 1\nrequirements: []\n"


def two_projects(tmp_path):
    for n in ("a", "b"):
        (tmp_path / f"{n}.yaml").write_text(f"circuitique_project: 1\nname: {n}\nintent: {n}_req.yaml\nartifacts: {{}}\n")
        (tmp_path / f"{n}_req.yaml").write_text(EMPTY)
    return App(str(tmp_path / "a.yaml"))


def test_file_changed_between_comparison_and_replacement(tmp_path):
    app = two_projects(tmp_path)
    r, real = app.do_read({"which": "intent"}), app._store

    def slow(make=True):
        (tmp_path / "a_req.yaml").write_text(EMPTY + "# by another program\n")
        return real(make)
    app._store = slow
    with pytest.raises(Refused, match="changed on disk"):
        app.do_save({"which": "intent", "text": EMPTY + "# in the browser\n", "etag": r["etag"]})
    assert "another program" in (tmp_path / "a_req.yaml").read_text()


def test_save_from_a_tab_that_shows_another_project(tmp_path):
    app = two_projects(tmp_path)
    r = app.do_read({"which": "intent"})
    app.do_open({"path": "b.yaml"})
    with pytest.raises(Refused, match="another project"):
        app.do_save({"which": "intent", "text": EMPTY + "# for a\n", "etag": r["etag"], "project": r["project"]})
    assert (tmp_path / "b_req.yaml").read_text() == EMPTY


def test_intent_outside_the_directory_is_not_read(tmp_path):
    (tmp_path / "in").mkdir()
    (tmp_path / "secret.yaml").write_text("circuitique_intent: 1\ntitle: TOPSECRET\nrequirements: []\n")
    (tmp_path / "in" / "p.yaml").write_text("circuitique_project: 1\nname: p\nintent: ../secret.yaml\nartifacts: {}\n")
    app = App(str(tmp_path / "in"))
    seen = str(app.do_state({})) + str(app.do_check({"which": "project", "text": "circuitique_project: 1\nname: p\nintent: ../secret.yaml\nartifacts: {}\n"}))
    assert "TOPSECRET" not in seen and "outside" in seen


def test_broken_links_do_not_stop_the_directory_listing(tmp_path):
    two_projects(tmp_path)
    (tmp_path / "broken.yaml").symlink_to(tmp_path / "nowhere.yaml")
    (tmp_path / "escape.yaml").symlink_to("/etc/hosts")
    assert {f["path"] for f in App(str(tmp_path)).do_files({})["files"]} >= {"a.yaml", "b.yaml"}
