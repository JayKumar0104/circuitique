"""Review A10: the release scan covers trailers, its own history and local identifiers, and stores none of them."""
import getpass
import importlib.util
import os
import socket
import subprocess
import sys

import pytest

SCAN = os.path.join(os.path.dirname(__file__), "..", "tools", "release_scan.py")

# Account and host names that identify nobody (GitHub Actions runs as "runner"). The scanner has to spell them out in
# order to skip them, so finding one in its source is not a leak. Written out here rather than imported, so that
# widening the scanner's own list does not silently widen what these tests accept.
GENERIC = frozenset({"root", "user", "runner", "localhost", "home", "admin", "ubuntu"})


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
GOOD = "Co-Authored-By: Contributor <2+contributor@users.noreply.github.com>"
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
    assert scan(repo)[0] == 1 or getpass.getuser().lower() in GENERIC


def scanner_source():
    with open(SCAN, encoding="utf-8") as fh:
        return fh.read()


def private_identifiers_in(source, identifiers):
    """The identifiers (three characters or more, not generic) that occur in ``source``, ignoring case."""
    source = source.lower()
    return sorted(i for i in identifiers if len(i) >= 3 and i.lower() not in GENERIC and i.lower() in source)


def test_the_scanner_does_not_contain_this_machine_s_identifiers():
    here = {getpass.getuser(), os.path.basename(os.path.expanduser("~")), socket.gethostname().split(".")[0]}
    assert private_identifiers_in(scanner_source(), here) == []


def test_source_check_allows_generic_names_but_still_finds_private_ones():
    src = scanner_source()
    assert "runner" in src  # the scanner's skip list: why the check failed on GitHub Actions
    assert private_identifiers_in(src, GENERIC) == []
    planted = src + "\n# written on Zebrafish-PC by zfisher\n"
    assert private_identifiers_in(planted, {"runner", "zebrafish-pc", "ZFisher"}) == ["ZFisher", "zebrafish-pc"]


@pytest.mark.parametrize("user, home, host, searched", [
    ("runner", "runner", "localhost", []),
    ("runner", "runner", "Zebrafish-PC.example", ["Zebrafish-PC"]),
    ("zfisher", "zfisher-home", "Zebrafish-PC", ["Zebrafish-PC", "zfisher", "zfisher-home"]),
    ("runnerbob", "Admin", "ubuntu-zed", ["runnerbob", "ubuntu-zed"]),  # only exact names are generic
])
def test_local_terms_skips_only_exactly_generic_identifiers(monkeypatch, user, home, host, searched):
    spec = importlib.util.spec_from_file_location("release_scan", SCAN)
    release_scan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(release_scan)
    monkeypatch.setattr(getpass, "getuser", lambda: user)
    monkeypatch.setattr(os.path, "expanduser", lambda path: os.path.join("somewhere", home))
    monkeypatch.setattr(socket, "gethostname", lambda: host)
    assert release_scan.local_terms([]) == searched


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


# ---- Class 8: adversarial commit messages, git notes, non-HEAD refs, nested tags, binary blobs

def test_adversarial_diff_marker_in_commit_message_does_not_evade_scan(tmp_path):
    """Reported case: text after @@DIFF inside a commit message must still be scanned."""
    msg = f"Normal subject\n\n@@DIFF\nZebrafish\n\n{GOOD}"
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, msg)
    assert scan(repo)[0] == 0
    code, out = scan(repo, "--term", "Zebrafish")
    hist = out.split("== history")[1]
    assert code == 1 and "local identifiers: 1" in hist and "message:" in hist
    assert "Zebrafish" not in out


@pytest.mark.parametrize("msg", [
    f"Subject\n\n@@MSG\n@@DIFF\n+++ b/a.txt\nZebrafish\n\n{GOOD}",
    f"Subject\n\n@@COMMIT deadbee\n@@AUTHOR x\n@@DIFF\nZebrafish\n\n{GOOD}",
    f"Subject\n\n{GOOD} Zebrafish",
    f"Subject\n\n{GOOD} Zebrafish",
])
def test_adversarial_markers_and_spoofed_attribution_trailers_are_caught(tmp_path, msg):
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, msg)
    code, out = scan(repo, "--term", "Zebrafish")
    assert code == 1 and "local identifiers: 1" in out.split("== history")[1]


@pytest.mark.parametrize("trailer", [
    "Co-Authored-By: Claude Son" + "net 5.5 <noreply@" + "anthropic.com>",
    "Co-Authored-By: Claude Op" + "us 5.5 <noreply@" + "anthropic.com>",
    "Co-Authored-By: Gemini 4 Neon <noreply@" + "google.com>",
])
def test_former_default_attributions_require_explicit_exemption(tmp_path, trailer):
    repo = make_repo(tmp_path, {"a.txt": "clean\n"}, f"Add a\n\n{trailer}")
    code, out = scan(repo)
    assert code == 1 and "e-mail addresses: 1" in out
    assert scan(repo, "--allow-coauthor", trailer)[0] == 0


def test_git_notes_and_other_branches_and_nested_tags_are_scanned(tmp_path):
    # Git notes
    r1 = tmp_path / "notes"
    r1.mkdir()
    make_repo(r1, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    run_git(r1, "notes", "add", "-m", "secret Zebrafish in git note")
    assert scan(r1)[0] == 0
    code, out = scan(r1, "--term", "Zebrafish")
    assert code == 1 and "local identifiers: 1" in out.split("== history")[1]

    # Non-HEAD branch blob
    r2 = tmp_path / "branch"
    r2.mkdir()
    make_repo(r2, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    run_git(r2, "checkout", "-q", "-b", "side")
    (r2 / "side.txt").write_text("Zebrafish on side branch\n")
    run_git(r2, "add", "side.txt")
    run_git(r2, "commit", "-q", "-m", f"Side\n\n{GOOD}")
    run_git(r2, "checkout", "-q", "-")
    code, out = scan(r2, "--term", "Zebrafish")
    assert code == 1 and "local identifiers: 0" in out.split("== history")[0]
    assert "local identifiers: 1" in out.split("== history")[1]

    # Nested annotated tag (v2 -> v1 -> commit)
    r3 = tmp_path / "nested_tag"
    r3.mkdir()
    make_repo(r3, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    run_git(r3, "tag", "-a", "v1", "-m", "inner tag Zebrafish")
    run_git(r3, "tag", "-a", "v2", "v1", "-m", "outer tag clean")
    run_git(r3, "tag", "-d", "v1")
    code, out = scan(r3, "--term", "Zebrafish")
    assert code == 1 and "local identifiers: 1" in out.split("== history")[1]


def test_binary_blob_in_history_is_flagged_as_unreadable_and_scanned(tmp_path):
    r = tmp_path / "bin"
    r.mkdir()
    run_git(r, "init", "-q")
    (r / "blob.bin").write_bytes(b"\xff\xfe\x00Zebrafish\n")
    run_git(r, "add", "blob.bin")
    run_git(r, "commit", "-q", "-m", f"Add bin\n\n{GOOD}")
    run_git(r, "rm", "-q", "blob.bin")
    (r / "clean.txt").write_text("ok\n")
    run_git(r, "add", "clean.txt")
    run_git(r, "commit", "-q", "-m", f"Remove bin\n\n{GOOD}")
    code, out = scan(r, "--term", "Zebrafish")
    hist = out.split("== history")[1]
    assert code == 1 and "binary / unreadable files: 1" in hist and "local identifiers: 1" in hist


# ---- Review 3: exact configurable co-author exemption and per-commit tree path scan

def test_review3_arbitrary_model_name_in_coauthor_trailer_is_caught(tmp_path):
    """Codex review 3: an arbitrary model name in a Co-Authored-By trailer must NOT be exempted."""
    r1 = tmp_path / "r1"; r1.mkdir()
    make_repo(r1, {"a.txt": "clean\n"}, "Add a\n\nCo-Authored-By: Gemini Zebrafish <noreply@" + "google.com>")
    code, out = scan(r1, "--term", "Zebrafish")
    hist = out.split("== history")[1]
    assert code == 1 and "local identifiers: 1" in hist and "e-mail addresses: 1" in hist

    r2 = tmp_path / "r2"; r2.mkdir()
    make_repo(r2, {"a.txt": "clean\n"}, "Add a\n\nCo-Authored-By: Claude Zebrafish <noreply@" + "anthropic.com>")
    code2, out2 = scan(r2, "--term", "Zebrafish")
    hist2 = out2.split("== history")[1]
    assert code2 == 1 and "local identifiers: 1" in hist2 and "e-mail addresses: 1" in hist2

    r3 = tmp_path / "r3"; r3.mkdir()
    make_repo(r3, {"a.txt": "clean\n"}, "Add a\n\nCo-Authored-By: Gemini 2.5 Pro <noreply@" + "google.com>")
    code3, out3 = scan(r3)
    assert code3 == 1 and "e-mail addresses: 1" in out3.split("== history")[1]


def test_coauthor_exemption_is_exact_and_configurable(tmp_path):
    custom = "Co-Authored-By: Custom Tool 1.0 <bot@" + EXAMPLE_ORG + ">"
    r = tmp_path / "cfg"; r.mkdir()
    make_repo(r, {"a.txt": "clean\n"}, f"Add a\n\n{custom}")
    # Rejected by default
    assert scan(r)[0] == 1
    # Accepted only when configured with exact line
    assert scan(r, "--allow-coauthor", custom)[0] == 0
    # Slight variation is still rejected
    assert scan(r, "--allow-coauthor", custom + "x")[0] == 1

    # Keep accepting the old flag for callers that explicitly opted out.
    assert scan(r, "--no-default-coauthors")[0] == 1
    assert scan(r, "--no-default-coauthors", "--allow-coauthor", custom)[0] == 0

    # The exception only applies to commit messages.
    (r / "a.txt").write_text(custom + "\n")
    run_git(r, "commit", "-qam", "Record attribution in a file")
    code, out = scan(r, "--allow-coauthor", custom)
    assert code == 1 and "e-mail addresses: 1" in out.split("== history")[0]


def test_review3_renamed_blob_retains_historical_path_in_scan(tmp_path):
    """Codex review 3: a blob once named Zebrafish.txt and later renamed to clean.txt shares one object ID."""
    r = tmp_path / "rename"; r.mkdir()
    make_repo(r, {"Zebrafish.txt": "identical content\n"}, "Add file")
    run_git(r, "mv", "Zebrafish.txt", "clean.txt")
    run_git(r, "commit", "-q", "-m", "Rename file")
    assert scan(r)[0] == 0
    code, out = scan(r, "--term", "Zebrafish")
    tree, hist = out.split("== history")
    assert code == 1
    assert "local identifiers: 0" in tree
    assert "local identifiers: 1" in hist


def test_renamed_directory_and_duplicate_blob_paths_are_scanned(tmp_path):
    # Directory rename where leaf blob and subtree SHAs stay identical
    r1 = tmp_path / "dirrename"; r1.mkdir()
    make_repo(r1, {"Zebrafish_dir/file.txt": "same\n"}, "Add in dir")
    run_git(r1, "mv", "Zebrafish_dir", "clean_dir")
    run_git(r1, "commit", "-q", "-m", "Rename dir")
    code1, out1 = scan(r1, "--term", "Zebrafish_dir")
    assert code1 == 1 and "local identifiers: 0" in out1.split("== history")[0]
    assert "local identifiers: 0" not in out1.split("== history")[1]

    # Duplicate identical blob under two names, private one later removed
    r2 = tmp_path / "dup"; r2.mkdir()
    make_repo(r2, {"clean.txt": "same\n", "Zebrafish.txt": "same\n"}, "Add both")
    run_git(r2, "rm", "-q", "Zebrafish.txt")
    run_git(r2, "commit", "-q", "-m", "Remove private name")
    code2, out2 = scan(r2, "--term", "Zebrafish")
    assert code2 == 1 and "local identifiers: 0" in out2.split("== history")[0]
    assert "local identifiers: 1" in out2.split("== history")[1]


# ---- Review 4 Class 7: tag-only trees, tag-only blobs, lightweight tags to trees/blobs

def _git_out(repo, *args, input_bytes=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="1+handle@" + "users.noreply." + "github.com",
             GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="1+handle@" + "users.noreply." + "github.com")
    r = subprocess.run(["git", *args], cwd=repo, input=input_bytes, capture_output=True, check=True, env=e)
    return r.stdout.decode("utf-8").strip()


def _make_tag_only_tree(repo, blob_bytes=b"identical content\n"):
    blob_sha = _git_out(repo, "hash-object", "-w", "--stdin", input_bytes=blob_bytes)
    tree_input = f"100644 blob {blob_sha}\tclean.txt\n100644 blob {blob_sha}\tz-Zebrafish.txt\n".encode("utf-8")
    tree_sha = _git_out(repo, "mktree", input_bytes=tree_input)
    return blob_sha, tree_sha


def test_review4_annotated_tag_pointing_to_tree_scans_all_paths(tmp_path):
    """Codex review 4: annotated tag -> tree (absent from commits) with one blob under clean.txt & z-Zebrafish.txt."""
    r = tmp_path / "tagtree"; r.mkdir()
    make_repo(r, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    _, tree_sha = _make_tag_only_tree(r)
    tag_obj = (
        f"object {tree_sha}\ntype tree\ntag tree-tag\n"
        f"tagger T <1+handle@users.noreply.github.com> 1700000000 +0000\n\nClean tag annotation\n"
    ).encode("utf-8")
    tag_sha = _git_out(r, "mktag", input_bytes=tag_obj)
    run_git(r, "update-ref", "refs/tags/tree-tag", tag_sha)

    assert scan(r)[0] == 0
    code, out = scan(r, "--term", "Zebrafish")
    tree_out, hist_out = out.split("== history")
    assert code == 1
    assert "local identifiers: 0" in tree_out
    assert "local identifiers: 1" in hist_out


def test_review4_lightweight_tag_to_tree_and_nested_tag_to_tree_are_scanned(tmp_path):
    # Lightweight tag pointing directly to a tree
    r1 = tmp_path / "lw_tree"; r1.mkdir()
    make_repo(r1, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    _, tree_sha = _make_tag_only_tree(r1)
    run_git(r1, "update-ref", "refs/tags/lw-tree", tree_sha)
    code1, out1 = scan(r1, "--term", "Zebrafish")
    assert code1 == 1 and "local identifiers: 1" in out1.split("== history")[1]

    # Nested annotated tag -> inner annotated tag -> tree
    r2 = tmp_path / "nested_tree"; r2.mkdir()
    make_repo(r2, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    _, tree_sha2 = _make_tag_only_tree(r2)
    inner_tag = _git_out(r2, "mktag", input_bytes=(
        f"object {tree_sha2}\ntype tree\ntag inner\n"
        f"tagger T <1+handle@users.noreply.github.com> 1700000000 +0000\n\nInner\n"
    ).encode("utf-8"))
    outer_tag = _git_out(r2, "mktag", input_bytes=(
        f"object {inner_tag}\ntype tag\ntag outer\n"
        f"tagger T <1+handle@users.noreply.github.com> 1700000000 +0000\n\nOuter\n"
    ).encode("utf-8"))
    run_git(r2, "update-ref", "refs/tags/outer", outer_tag)
    code2, out2 = scan(r2, "--term", "Zebrafish")
    assert code2 == 1 and "local identifiers: 1" in out2.split("== history")[1]


def test_review4_annotated_and_lightweight_tags_pointing_to_blob_are_scanned(tmp_path):
    # Annotated tag -> blob
    r1 = tmp_path / "ann_blob"; r1.mkdir()
    make_repo(r1, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    blob1 = _git_out(r1, "hash-object", "-w", "--stdin", input_bytes=b"secret Zebrafish blob\n")
    tag1 = _git_out(r1, "mktag", input_bytes=(
        f"object {blob1}\ntype blob\ntag blob-tag\n"
        f"tagger T <1+handle@users.noreply.github.com> 1700000000 +0000\n\nClean\n"
    ).encode("utf-8"))
    run_git(r1, "update-ref", "refs/tags/blob-tag", tag1)
    code1, out1 = scan(r1, "--term", "Zebrafish")
    assert code1 == 1 and "local identifiers: 1" in out1.split("== history")[1]

    # Lightweight tag -> blob
    r2 = tmp_path / "lw_blob"; r2.mkdir()
    make_repo(r2, {"a.txt": "clean\n"}, f"Init\n\n{GOOD}")
    blob2 = _git_out(r2, "hash-object", "-w", "--stdin", input_bytes=b"secret Zebrafish lw blob\n")
    run_git(r2, "update-ref", "refs/tags/lw-blob", blob2)
    code2, out2 = scan(r2, "--term", "Zebrafish")
    assert code2 == 1 and "local identifiers: 1" in out2.split("== history")[1]
