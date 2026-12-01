"""What a project somebody else wrote may make Circuitique read and write. Found by the acceptance review; every victim is a sentinel file."""
import hashlib
import os
import stat
import sys

import pytest

from circuitique.model import LoadError
from circuitique.verify import kicad_cli, mutators
from circuitique.verify.coverage import Checkpoint
from circuitique.verify.gui.server import App, Refused, Server
from circuitique.verify.kicad_cli import KicadCli
from circuitique.verify.model import Status
from circuitique.verify.project import hash_path, library_files, load_project, local_libraries

posix = pytest.mark.skipif(os.name != "posix", reason="links, pipes and shell scripts")
SCH, PCB = '(kicad_sch (version 1) (generator "t"))\n', '(kicad_pcb (version 1) (generator "t"))\n'


def tree(d):
    out = {}
    for base, _, names in os.walk(d):
        for n in names:
            p = os.path.join(base, n)
            out[os.path.relpath(p, d)] = hashlib.sha256(open(p, "rb").read()).hexdigest() if os.path.isfile(p) else "?"
    return out


def stub(tmp_path):
    """Stands for kicad-cli: writes an empty report to the file after -o, like the real one."""
    exe = tmp_path / "stub"
    exe.write_text(f'#!{sys.executable}\nimport sys\na = sys.argv[1:]\nif a == ["version"]:\n    print("10.0.8")\nelse:\n'
                   '    open(a[a.index("-o") + 1], "w").write(\'{"sheets": [], "violations": [], "unconnected_items": [], "schematic_parity": []}\')\n')
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def design(tmp_path, sch="b.kicad_sch", tables=()):
    p = tmp_path / "p"
    p.mkdir()
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "victim").write_text("SENTINEL")
    (p / sch).write_text(SCH)
    (p / "b.kicad_pcb").write_text(PCB)
    for t, uri in tables:
        (p / t).write_text(f'(t (lib (name "a")(type "KiCad")(uri "${{KIPRJMOD}}/{uri}")))')
    return p


def drc(tmp_path, p, sch="b.kicad_sch"):
    (tmp_path / "work").mkdir()
    k = KicadCli(str(tmp_path / "work"), exe=stub(tmp_path))
    before = tree(p), tree(tmp_path / "outside")
    o = k.drc(str(p / "b.kicad_pcb"), str(p / sch), extra_rules="(rule probe)")
    e = k.erc(str(p / sch))
    assert (tree(p), tree(tmp_path / "outside")) == before
    return o, e


@posix
@pytest.mark.parametrize("uri", ["b.kicad_dru", "circuitique-out", "../outside/victim", "b.kicad_sch", "."])
def test_a_library_table_cannot_turn_a_design_file_into_a_link_that_is_written_through(tmp_path, uri):
    p = design(tmp_path, tables=[("fp-lib-table", uri), ("sym-lib-table", uri)])
    (p / "b.kicad_dru").write_text("(version 1)\n")
    (p / "circuitique-out").mkdir()
    (p / "circuitique-out" / "erc.json").write_text("MINE")
    (p / "circuitique-out" / "drc.json").write_text("MINE")
    for o in drc(tmp_path, p):
        assert o.status is Status.COMPLETED, o.message


@posix
def test_the_schematic_twin_is_not_copied_through_a_link(tmp_path):
    p = design(tmp_path, sch="main.kicad_sch", tables=[("sym-lib-table", "b.kicad_sch")])
    os.symlink("../outside/victim", p / "b.kicad_sch")
    drc(tmp_path, p, "main.kicad_sch")


@posix
@pytest.mark.parametrize("name", ["circuitique-out", "b.kicad_dru"])
def test_links_beside_the_design_are_not_written_through(tmp_path, name):
    p = design(tmp_path, tables=[("fp-lib-table", name)])
    os.symlink("../outside" if name == "circuitique-out" else "../outside/victim", p / name)
    drc(tmp_path, p)


@posix
def test_nothing_in_the_staged_copy_is_a_link_and_libraries_arrive(tmp_path):
    p = design(tmp_path, tables=[("sym-lib-table", "../shared/s.kicad_sym"), ("fp-lib-table", "../shared/f.pretty")])
    shared = tmp_path / "shared"
    (shared / "f.pretty").mkdir(parents=True)
    (shared / "s.kicad_sym").write_text("SYMBOLS")
    (shared / "f.pretty" / "R.kicad_mod").write_text("FOOTPRINT")
    (tmp_path / "work").mkdir()
    s, = KicadCli(str(tmp_path / "work"), exe=stub(tmp_path)).stage(str(p / "b.kicad_sch"))
    got = []
    for base, dirs, names in os.walk(tmp_path / "work"):
        assert not [n for n in [*dirs, *names] if os.path.islink(os.path.join(base, n))]
        got += names
    assert {"s.kicad_sym", "R.kicad_mod"} <= set(got)
    assert s.startswith(str(tmp_path / "work"))


@posix
def test_only_symbol_files_and_footprint_directories_are_libraries(tmp_path):
    p = design(tmp_path, tables=[("sym-lib-table", "../outside/victim"), ("fp-lib-table", "/")])
    assert local_libraries(str(p)) == []
    (p / "f.pretty").mkdir()
    (p / "f.pretty" / "notes.txt").write_text("x")
    assert library_files(local_libraries(str(p))) == []


@posix
@pytest.mark.parametrize("where", ["artifact", "intent", "in_directory"])
def test_a_pipe_is_refused_and_not_waited_for(tmp_path, where):
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "fab").mkdir()
    (tmp_path / "i.yaml").write_text("circuitique_intent: 1\nrequirements: []\n")
    (tmp_path / "n.net").write_text("(export)")
    if where == "in_directory":
        os.mkfifo(tmp_path / "fab" / "x.gbr")
    (tmp_path / "project.yaml").write_text("circuitique_project: 1\nname: t\nintent: " + ("pipe" if where == "intent" else "i.yaml") +
                                           "\nartifacts:\n  netlist: " + ("pipe" if where == "artifact" else "n.net") + "\n  gerbers: fab\n")
    with pytest.raises(LoadError, match="regular file"):
        load_project(str(tmp_path / "project.yaml"))
    with pytest.raises(LoadError, match="regular file"):
        hash_path(str(tmp_path / "pipe"))


@posix
@pytest.mark.parametrize("kind", ["dangling", "empty", "hard"])
def test_a_checkpoint_is_not_written_through_a_link(tmp_path, kind):
    victim, ck = tmp_path / "victim", tmp_path / "ck.jsonl"
    if kind != "dangling":
        victim.write_text("")
    os.link(victim, ck) if kind == "hard" else os.symlink(victim, ck)
    with pytest.raises(LoadError, match="link"):
        Checkpoint(str(ck), "id").put("k", {})
    assert not victim.exists() or victim.read_text() == ""


@posix
def test_a_checkpoint_that_becomes_a_link_later_is_not_followed(tmp_path):
    ck = Checkpoint(str(tmp_path / "ck.jsonl"), "id")
    ck.put("a", {"x": 1})
    os.rename(tmp_path / "ck.jsonl", tmp_path / "old")
    os.symlink(tmp_path / "victim", tmp_path / "ck.jsonl")
    with pytest.raises(OSError):
        ck.put("b", {"x": 2})
    assert not (tmp_path / "victim").exists()
    assert Checkpoint(str(tmp_path / "old"), "id").get("a") == {"x": 1}


def gui_project(tmp_path):
    p = tmp_path / "p"
    p.mkdir()
    (p / "i.yaml").write_text("circuitique_intent: 1\nrequirements: []\n")
    (p / "s.kicad_sch").write_text(SCH)
    (p / "project.yaml").write_text("circuitique_project: 1\nname: t\nintent: i.yaml\nartifacts:\n  schematic: s.kicad_sch\n")
    return p


@posix
@pytest.mark.parametrize("what", ["link", "library", "sheet", "gerber"])
def test_the_interface_reads_nothing_outside_the_opened_directory(tmp_path, what):
    p, out = gui_project(tmp_path), tmp_path / "out"
    out.mkdir()
    app = App(str(p / "project.yaml"), engines=lambda: [])
    app._contained(app.project())                  # as it is, it may be verified
    if what == "link":
        (out / "x").write_text("x")
        os.symlink(out / "x", p / "s.kicad_dru")
    elif what == "library":
        (out / "s.kicad_sym").write_text("x")
        (p / "sym-lib-table").write_text('(t (lib (uri "${KIPRJMOD}/../out/s.kicad_sym")))')
    elif what == "sheet":
        (out / "sub.kicad_sch").write_text(SCH)
        (p / "s.kicad_sch").write_text('(kicad_sch (sheet (property "Sheetfile" "../out/sub.kicad_sch")))')
    else:
        (p / "fab").mkdir()
        (out / "x.gbr").write_text("x")
        os.symlink(out / "x.gbr", p / "fab" / "x.gbr")
        (p / "project.yaml").write_text((p / "project.yaml").read_text() + "  gerbers: fab\n")
    with pytest.raises(Refused, match="outside the opened directory"):
        app._contained(app.project())


def test_the_interface_keeps_its_checkpoint_outside_the_project(tmp_path):
    p = gui_project(tmp_path)
    app = App(str(p / "project.yaml"), engines=lambda: [])
    path = app._checkpoint(app.project())
    assert not os.path.realpath(path).startswith(os.path.realpath(p) + os.sep)
    assert os.path.isdir(os.path.dirname(path))
    app.close()
    assert not os.path.exists(os.path.dirname(path))


def test_the_printed_address_is_the_one_that_was_bound(tmp_path):
    server = Server(App(str(gui_project(tmp_path) / "project.yaml"), engines=lambda: []))
    try:
        host, port = server.socket.getsockname()[:2]
        assert server.url.startswith(f"http://{host}:{port}/#token=")
    finally:
        server.server_close()


@posix
@pytest.mark.parametrize("mode", ["hollow", "truncated"])
@pytest.mark.parametrize("args", [["version", "-o"], ["-v", "-o"], ["x", "-o"]])
def test_a_stand_in_writes_no_file_but_its_own(tmp_path, mode, args):
    owned = mutators.owned_directory(str(tmp_path))
    victim = tmp_path / "victim"
    victim.write_text("SENTINEL")
    exe, _ = mutators.make_wrapper(str(tmp_path / f"w_{mode}"), stub(tmp_path), mode, owned)
    out = str(victim)
    if args[0] == "x":                             # a hard link to the victim, planted inside the directory of the stand-in
        out = os.path.join(owned, "erc.json")
        os.link(victim, out)
    import subprocess
    r = subprocess.run([exe, *args, out], capture_output=True, text=True)
    assert victim.read_text() == "SENTINEL" and r.returncode == 97, r.stderr


def test_the_wrapper_still_answers_version(tmp_path):
    assert kicad_cli.version(stub(tmp_path)) == "10.0.8"


def test_a_footprint_directory_of_any_name_is_a_library_if_it_holds_footprints(tmp_path):
    p = design(tmp_path, tables=[("fp-lib-table", "footprints")])
    (p / "footprints").mkdir()
    assert local_libraries(str(p)) == []
    (p / "footprints" / "R.kicad_mod").write_text("F")
    (p / "footprints" / "other.txt").write_text("x")
    assert local_libraries(str(p)) == [str(p / "footprints")]
    assert library_files(local_libraries(str(p))) == [str(p / "footprints" / "R.kicad_mod")]


@posix
@pytest.mark.parametrize("kind", ["dangling", "symbolic", "hard"])
def test_a_report_is_not_written_through_a_link(tmp_path, kind):
    from circuitique.verify.cli import _guard_outputs
    p, out, victim = gui_project(tmp_path), tmp_path / "r.json", tmp_path / "victim"
    project = load_project(str(p / "project.yaml"))
    _guard_outputs(project, [str(out), None])
    if kind != "dangling":
        victim.write_text("")                      # looks like an earlier output that may be replaced
    os.link(victim, out) if kind == "hard" else os.symlink(victim, out)
    with pytest.raises(LoadError, match="link"):
        _guard_outputs(project, [str(out)])


@posix
def test_pipes_do_not_stop_the_interface_or_a_campaign(tmp_path):
    from circuitique.verify.coverage import _own_file
    p = gui_project(tmp_path)
    os.mkfifo(p / "pipe.yaml")
    app = App(str(p), engines=lambda: [])          # looks at every YAML file of the directory
    assert app.current == str(p / "project.yaml") or app.current.endswith("project.yaml")
    with pytest.raises(LoadError, match="regular file"):
        load_project(str(p / "pipe.yaml"))
    assert _own_file(str(p / "pipe.yaml"), app.project()) is False


@posix
def test_an_unrelated_link_beside_the_design_is_no_obstacle(tmp_path):
    p = gui_project(tmp_path)
    (tmp_path / "sheets").mkdir()
    os.symlink(tmp_path / "sheets", p / "datasheets")
    app = App(str(p / "project.yaml"), engines=lambda: [])
    app._contained(app.project())
