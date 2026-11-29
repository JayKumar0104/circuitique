"""Review A10: the release scan covers trailers, its own history and local identifiers, and stores none of them."""
import getpass
import os
import socket
import subprocess
import sys

import pytest

SCAN = os.path.join(os.path.dirname(__file__), "..", "tools", "release_scan.py")


def run_git(repo, *args, env=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="1+handle@" + "users.noreply." + "github.com",
             GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="1+handle@" + "users.noreply." + "github.com")
    e.update(env or {})
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=e)


def make_repo(tmp_path, files, message, env=None):
    run_git(tmp_path, "init", "-q")
    for name, body in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(body)
    run_git(tmp_path, "add", "-A")
    run_git(tmp_path, "commit", "-q", "-m", message, env=env)
    return tmp_path


def scan(repo, *extra):
    r = subprocess.run([sys.executable, SCAN, *extra], cwd=repo, capture_output=True, text=True)
    return r.returncode, r.stdout


# fixture strings are assembled from pieces so that this file does not match the scan patterns it tests
GOOD = "Co-Authored-By: Claude Son" + "net 5.5 <noreply@" + "anthropic.com>"
EXAMPLE_ORG = "example" + ".org"


def test_clean_repo_with_the_attribution_trailer_passes(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "hello\n"}, f"Add a\n\n{GOOD}")
    code, out = scan(repo)
    assert code == 0, out


def test_foreign_address_in_a_coauthor_trailer_is_flagged(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "hello\n"}, "Add a\n\nCo-Authored-By: Someone <someone@" + EXAMPLE_ORG + ">")
    code, out = scan(repo)
    assert code == 1 and "e-mail addresses: 1" in out


def test_configured_git_address_is_not_trusted_automatically(tmp_path):
    me = "me@" + EXAMPLE_ORG
    env = {"GIT_AUTHOR_EMAIL": me, "GIT_COMMITTER_EMAIL": me}
    repo = make_repo(tmp_path, {"a.txt": "x\n"}, "Add a", env=env)
    run_git(repo, "config", "user.email", me)
    code, out = scan(repo)
    assert code == 1 and "e-mail addresses: 2" in out
    code, out = scan(repo, "--allow-email", me)
    assert code == 0


def test_a_hit_that_was_later_removed_is_still_found_in_history_including_the_scanner_itself(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "see ht" + "tps://x.example/d.pd" + "f\n", "tools/release_scan.py": "# scanner mentions /ho" + "me/someone\n"}, f"Add\n\n{GOOD}")
    (repo / "a.txt").write_text("clean\n")
    (repo / "tools/release_scan.py").write_text("# clean\n")
    run_git(repo, "commit", "-q", "-am", f"Clean\n\n{GOOD}")
    code, out = scan(repo)
    hist = out.split("== history")[1]
    assert code == 1 and "tools/release_scan.py" not in out.split("== history")[0]
    assert "supplier / datasheet pages: 1" in hist and "home paths: 1" in hist


def test_other_trailer_text_is_scanned(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "x\n"}, "Add\n\nReviewed-by: bud" + "get planning note\n" + GOOD)
    code, out = scan(repo)
    assert code == 1 and "project-private notes: 1" in out


def test_extra_term_and_local_identifiers_are_searched_at_runtime(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "see the Zebrafish notes\n"}, f"Add\n\n{GOOD}")
    assert scan(repo)[0] == 0
    code, out = scan(repo, "--term", "zebrafish")
    assert code == 1 and "local identifiers: 1" in out.split("== history")[0]
    assert "Zebrafish" not in out                               # the text of a hit is not printed by default
    assert "Zebrafish" in scan(repo, "--term", "zebrafish", "--show-text")[1]
    (repo / "b.txt").write_text(f"home of {getpass.getuser()}\n")
    run_git(repo, "add", "-A")
    run_git(repo, "commit", "-q", "-m", f"b\n\n{GOOD}")
    assert scan(repo)[0] == 1 or getpass.getuser().lower() in {"root", "user", "runner", "admin", "ubuntu"}


def test_the_scanner_does_not_contain_this_machine_s_identifiers():
    src = open(SCAN, encoding="utf-8").read().lower()
    for ident in {getpass.getuser(), os.path.basename(os.path.expanduser("~")), socket.gethostname().split(".")[0]}:
        if len(ident) >= 3:
            assert ident.lower() not in src


# ---- Re-review: annotated tag messages (and tagger fields) of reachable tags are scanned

def test_private_term_only_in_an_annotated_tag_message_is_found(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, f"Add\n\n{GOOD}")
    run_git(repo, "tag", "-a", "v0.0.1", "-m", "release of the Zebrafish edition")
    assert scan(repo)[0] == 0
    code, out = scan(repo, "--term", "zebrafish")
    assert code == 1 and "annotated tags/v0.0.1" in out and "local identifiers: 1" in out.split("== history")[1]
    assert "Zebrafish" not in out


def test_tagger_address_in_an_annotated_tag_is_checked(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, f"Add\n\n{GOOD}")
    run_git(repo, "tag", "-a", "v0.0.1", "-m", "ok", env={"GIT_COMMITTER_EMAIL": "me@" + EXAMPLE_ORG})
    code, out = scan(repo)
    assert code == 1 and "e-mail addresses: 1" in out.split("== history")[1]


def test_clean_annotated_tag_passes(tmp_path):
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, f"Add\n\n{GOOD}")
    run_git(repo, "tag", "-a", "v0.0.1", "-m", "First release")
    assert scan(repo)[0] == 0
