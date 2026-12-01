#!/usr/bin/env python3
"""Privacy / licensing scan of the tracked working tree and of the whole git repository (every commit header and
message including trailers, every blob and path reachable from every ref including branches, tags and notes,
every annotated tag object, every ref name, and every unreachable object).

Usage: python tools/release_scan.py [--term TEXT ...] [--allow-email ADDR ...] [--allow-coauthor LINE ...] [--no-default-coauthors] [--show-text]

Nothing identifying is stored in this file. Local identifiers (user name, home-directory name, host name) are read from
the machine the scan runs on and searched for; further private terms can be given with --term or the environment
variable CIRCUITIQUE_SCAN_TERMS (comma separated). The only e-mail addresses accepted are the Anthropic no-reply
address, the GitHub no-reply form "<digits>+<handle>@users.noreply.github.com" (the documented commit identity) and
addresses given with --allow-email. Attribution trailer exemptions are exact line matches only (configurable via
--allow-coauthor / --no-default-coauthors), never wildcard model-name patterns; every other trailer is scanned like any
other text.

Objects are read directly from Git via ``git cat-file --batch`` (no printable in-band record delimiters), so text
inside commit messages such as ``@@DIFF`` or ``@@MSG`` can never evade scanning. Every reachable tree (from commits,
lightweight or annotated tags, nested tags, notes, or unreachable trees) is traversed with ``git ls-tree -r -t -z`` so
every path name under which a blob or directory appears is scanned, even when a blob was renamed, duplicated across
paths with the same object ID, or referenced only through a tag-only tree.

Output: per scope and group, the number of hits and the distinct (location, pattern) pairs. Text of a hit is printed only
with --show-text (so the output can be pasted into a report without reproducing private content). Exit code 1 if any hit
other than "other URLs" remains. Pattern strings use character classes (for example "tm[p]") so that this file does not
match its own patterns.
"""
import argparse
import getpass
import io
import os
import re
import socket
import subprocess
import sys

GROUPS = {
    "home paths": [r"/Users/[A-Za-z]", r"/home/[a-z]", r"C:\\Users", r"/private/va[r]", r"/private/tm[p]"],
    "host names / usernames": [r"\.lo[c]al\b", r"ssh [a-z]"],
    "IPv4 addresses": [r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"],
    "tokens / keys": [r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pa[t]_", r"sk-[A-Za-z0-9]{20,}", r"AKIA[0-9A-Z]{16}", r"xox[baprs]-",
                      r"BEGIN [A-Z ]*PRIVATE KEY", r"(?i)api[_-]?key\s*[:=]", r"(?i)bearer\s+[A-Za-z0-9._-]{16,}", r"(?i)password\s*[:=]"],
    "supplier / datasheet pages": [r"(?i)lcs[c]\.com", r"(?i)jlcp[c]b\.com", r"(?i)digike[y]", r"(?i)mouse[r]",
                                   r"(?i)\.pd[f]\b", r"(?i)datasheet\s*[:=]?\s*https?:/[/]"],
    "other URLs": [r"https?:/[/]"],
    "project-private notes": [r"(?i)\bbudg[e]t\b", r"(?i)\bowne[r]\b", r"(?i)claud[e]\.md", r"(?i)\bsonne[t]\b", r"(?i)\bopu[s]\b"],
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ANTHROPIC = "noreply@" + "anthropic.com"
GITHUB_NOREPLY = re.compile(r"^\d+\+[A-Za-z0-9-]+@users\.noreply\.github\.com$")
# Exact allowed co-author trailer lines (assembled so this file does not match its own patterns).
DEFAULT_COAUTHORS = frozenset({
    "Co-Authored-By: Claude Son" + "net 5.5 <noreply@" + "anthropic.com>",
    "Co-Authored-By: Claude Op" + "us 5.5 <noreply@" + "anthropic.com>",
    "Co-Authored-By: Gemini 4 Neon <noreply@" + "google.com>",
})


def git(*a, check=True):
    return subprocess.run(["git", "-c", "core.quotepath=false", *a], capture_output=True, text=True, errors="replace", check=check).stdout


def git_bytes(*a, input_bytes=None, check=True):
    return subprocess.run(["git", "-c", "core.quotepath=false", *a], input=input_bytes, capture_output=True, check=check).stdout


def cat_objects(shas):
    """Fetch raw ``(sha, kind, payload_bytes)`` tuples for ``shas`` using ``git cat-file --batch``."""
    unique = list(dict.fromkeys(shas))
    if not unique:
        return []
    req = ("\n".join(unique) + "\n").encode("ascii")
    raw = git_bytes("cat-file", "--batch", input_bytes=req, check=False)
    buf = io.BytesIO(raw)
    out = []
    while True:
        hdr = buf.readline()
        if not hdr:
            break
        parts = hdr.rstrip(b"\r\n").split()
        if len(parts) == 3:
            sha = parts[0].decode("ascii", errors="replace")
            kind = parts[1].decode("ascii", errors="replace")
            size = int(parts[2])
            payload = buf.read(size)
            buf.read(1)  # trailing LF
            out.append((sha, kind, payload))
    return out


def local_terms(extra):
    """Identifiers of the machine running the scan (never stored) plus caller-supplied terms."""
    terms = set()
    for t in (getpass.getuser(), os.path.basename(os.path.expanduser("~")), socket.gethostname().split(".")[0]):
        terms.add(t)
    terms |= {t.strip() for t in extra if t.strip()}
    skip = {"root", "user", "runner", "localhost", "home", "admin", "ubuntu"}
    return sorted(t for t in terms if len(t) >= 3 and t.lower() not in skip)


class Scanner:
    def __init__(self, terms, allow_email, allow_coauthors=None):
        self.groups = {g: [(p, re.compile(p)) for p in pats] for g, pats in GROUPS.items()}
        self.groups["local identifiers"] = [(f"local term #{i + 1}", re.compile(rf"(?i){re.escape(t)}(?![0-9A-Za-z])"))
                                            for i, t in enumerate(terms)]
        self.allow = set(allow_email) | {ANTHROPIC}
        self.allow_coauthors = set(DEFAULT_COAUTHORS if allow_coauthors is None else allow_coauthors)
        self.hits = {}

    def text(self, scope, loc, body, skip_attribution=False):
        for i, line in enumerate(body.splitlines(), 1):
            if skip_attribution and line.strip() in self.allow_coauthors:
                continue
            for grp, pats in self.groups.items():
                for label, rx in pats:
                    if rx.search(line):
                        self.hits.setdefault(scope, {}).setdefault(grp, []).append((loc, i, label, line.strip()[:140]))
            for m in EMAIL.findall(line):
                if m not in self.allow and not GITHUB_NOREPLY.match(m):
                    self.hits.setdefault(scope, {}).setdefault("e-mail addresses", []).append((loc, i, "email", m))

    def payload(self, scope, loc, raw_bytes, skip_attribution=False):
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            self.unreadable(scope, loc)
            text = raw_bytes.decode("utf-8", errors="replace")
        self.text(scope, loc, text, skip_attribution=skip_attribution)

    def unreadable(self, scope, loc):
        self.hits.setdefault(scope, {}).setdefault("binary / unreadable files", []).append((loc, 0, "", ""))


def scan_tree(sc):
    scope = "HEAD tree (tracked files, as on disk)"
    raw = git_bytes("ls-files", "-z")
    files = [p.decode("utf-8", errors="surrogateescape") for p in raw.split(b"\x00") if p]
    for f in files:
        sc.text(scope, f"file name {f}", f)
        try:
            with open(f, "rb") as fh:
                data = fh.read()
        except OSError:
            sc.unreadable(scope, f)
            continue
        sc.payload(scope, f, data)


def _commit_tree_sha(raw_bytes):
    text = raw_bytes.decode("utf-8", errors="replace")
    header, _, _ = text.partition("\n\n")
    for hline in header.splitlines():
        if hline.startswith("tree "):
            return hline.split(" ", 1)[1].strip()
    return None


def _scan_commit_bytes(sc, scope, label, raw_bytes):
    text = raw_bytes.decode("utf-8", errors="replace")
    header, _, msg = text.partition("\n\n")
    sc.text(scope, f"{label} header", header)
    sc.text(scope, f"{label} message", msg, skip_attribution=True)
    return _commit_tree_sha(raw_bytes)


def scan_history(sc):
    scope = "history (all refs)"
    scanned_shas = set()
    seen_paths = set()
    seen_trees = set()
    obj_paths = {}
    pending_blobs = []

    def scan_tree_paths(tree_sha):
        if not tree_sha or tree_sha in seen_trees:
            return
        seen_trees.add(tree_sha)
        raw = git_bytes("ls-tree", "-r", "-t", "-z", tree_sha, check=False)
        for rec in raw.split(b"\x00"):
            if b"\t" not in rec:
                continue
            meta_bytes, path_bytes = rec.split(b"\t", 1)
            try:
                path = path_bytes.decode("utf-8")
            except UnicodeDecodeError:
                path = path_bytes.decode("utf-8", errors="replace")
                sc.unreadable(scope, f"history path {path}")
            if path and path not in seen_paths:
                seen_paths.add(path)
                sc.text(scope, f"history path {path}", path)
            meta_parts = meta_bytes.decode("ascii", errors="replace").split()
            if len(meta_parts) == 3 and meta_parts[1] == "blob":
                bsha = meta_parts[2]
                if path and bsha not in obj_paths:
                    obj_paths[bsha] = path
                if bsha not in scanned_shas:
                    pending_blobs.append(bsha)

    # 1. All ref names and direct targets (branches, lightweight/annotated/nested tags, notes, etc.)
    tag_labels = {}   # tag sha -> label
    tag_queue = []
    tree_queue = []
    extra_shas = []
    for line in git("for-each-ref", "--format=%(objecttype) %(objectname) %(refname)").splitlines():
        parts = line.split(" ", 2)
        if len(parts) != 3:
            continue
        kind, sha, ref = parts
        sc.text(scope, "ref name", ref)
        if kind == "tag":
            tag_labels[sha] = f"annotated {ref.replace('refs/', '', 1)}"
            tag_queue.append(sha)
        elif kind == "tree":
            tree_queue.append(sha)
        elif kind in ("commit", "blob"):
            extra_shas.append(sha)

    def _follow_tag_payload(payload):
        text = payload.decode("utf-8", errors="replace")
        hdr, _, _ = text.partition("\n\n")
        target_sha, target_type = None, None
        for hline in hdr.splitlines():
            if hline.startswith("object "):
                target_sha = hline.split(" ", 1)[1].strip()
            elif hline.startswith("type "):
                target_type = hline.split(" ", 1)[1].strip()
        if not target_sha:
            return
        if target_type == "tag" and target_sha not in scanned_shas:
            tag_labels.setdefault(target_sha, f"nested tag {target_sha[:7]}")
            tag_queue.append(target_sha)
        elif target_type == "tree":
            tree_queue.append(target_sha)
        elif target_type in ("commit", "blob") and target_sha not in scanned_shas:
            extra_shas.append(target_sha)

    while tag_queue:
        batch = [s for s in tag_queue if s not in scanned_shas]
        tag_queue = []
        for sha, kind, payload in cat_objects(batch):
            scanned_shas.add(sha)
            if kind == "tag":
                label = tag_labels.get(sha, f"annotated tag {sha[:7]}")
                sc.payload(scope, label, payload)
                _follow_tag_payload(payload)

    # 2. All objects (commits, trees, blobs, tags) reachable from EVERY ref (and HEAD if detached)
    rev_args = ["rev-list", "--all", "--objects"]
    if git("rev-parse", "--verify", "--quiet", "HEAD", check=False).strip():
        rev_args.append("HEAD")
    obj_shas = list(extra_shas)
    for line in git(*rev_args).splitlines():
        if not line:
            continue
        sha, _, path = line.partition(" ")
        if path and path not in seen_paths:
            seen_paths.add(path)
            sc.text(scope, f"history path {path}", path)
        if sha not in scanned_shas:
            obj_shas.append(sha)
            if path and sha not in obj_paths:
                obj_paths[sha] = path

    for sha, kind, payload in cat_objects([s for s in obj_shas if s not in scanned_shas]):
        scanned_shas.add(sha)
        short = sha[:7]
        if kind == "commit":
            tree_sha = _scan_commit_bytes(sc, scope, f"commit {short}", payload)
            if tree_sha:
                tree_queue.append(tree_sha)
        elif kind == "tree":
            tree_queue.append(sha)
        elif kind == "blob":
            path = obj_paths.get(sha, "")
            loc = f"blob {short} ({path})" if path else f"blob {short}"
            sc.payload(scope, loc, payload)
        elif kind == "tag":
            sc.payload(scope, f"annotated tag {short}", payload)
            _follow_tag_payload(payload)

    # Traverse every reachable tree (from commits, lightweight/annotated/nested tags, and rev-list)
    for tree_sha in tree_queue:
        scan_tree_paths(tree_sha)

    # Scan any blob discovered via tree traversal that wasn't already scanned
    for sha, kind, payload in cat_objects([s for s in pending_blobs if s not in scanned_shas]):
        scanned_shas.add(sha)
        if kind == "blob":
            short = sha[:7]
            path = obj_paths.get(sha, "")
            loc = f"blob {short} ({path})" if path else f"blob {short}"
            sc.payload(scope, loc, payload)
    pending_blobs.clear()

    # 3. All unreachable objects (blobs, commits, tags, trees)
    unreach = []
    unreach_trees = []
    for line in git("fsck", "--unreachable", "--no-reflogs", "--no-progress", check=False).splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "unreachable":
            if parts[1] in ("blob", "commit", "tag") and parts[2] not in scanned_shas:
                unreach.append(parts[2])
            elif parts[1] == "tree":
                unreach_trees.append(parts[2])
    for sha, kind, payload in cat_objects(unreach):
        scanned_shas.add(sha)
        short = sha[:7]
        if kind == "commit":
            tree_sha = _scan_commit_bytes(sc, scope, f"unreachable commit {short}", payload)
            scan_tree_paths(tree_sha)
        elif kind in ("blob", "tag"):
            sc.payload(scope, f"unreachable {kind} {short}", payload)
    for tree_sha in unreach_trees:
        scan_tree_paths(tree_sha)
    for sha, kind, payload in cat_objects([s for s in pending_blobs if s not in scanned_shas]):
        scanned_shas.add(sha)
        if kind == "blob":
            sc.payload(scope, f"unreachable blob {sha[:7]}", payload)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--allow-email", action="append", default=[])
    ap.add_argument("--allow-coauthor", action="append", default=[],
                    help="exact Co-Authored-By trailer line to exempt in commit messages (repeatable)")
    ap.add_argument("--no-default-coauthors", action="store_true",
                    help="disable built-in exact co-author exemptions; only --allow-coauthor lines are exempt")
    ap.add_argument("--term", action="append", default=[], help="extra private term to search for (not stored anywhere)")
    ap.add_argument("--show-text", action="store_true", help="print the matching text (may reproduce private content)")
    a = ap.parse_args(argv)
    extra = a.term + os.environ.get("CIRCUITIQUE_SCAN_TERMS", "").split(",")
    coauthors = set() if a.no_default_coauthors else set(DEFAULT_COAUTHORS)
    coauthors |= {c.strip() for c in a.allow_coauthor if c.strip()}
    sc = Scanner(local_terms(extra), a.allow_email, allow_coauthors=coauthors)
    if git("status", "--porcelain").strip():
        print("warning: the working tree has uncommitted changes; the tree scan reads the files on disk")
    scan_tree(sc)
    scan_history(sc)
    bad = 0
    for scope in ("HEAD tree (tracked files, as on disk)", "history (all refs)"):
        res = sc.hits.get(scope, {})
        print(f"== {scope}")
        for grp in list(sc.groups) + ["e-mail addresses", "binary / unreadable files"]:
            hits = res.get(grp, [])
            print(f"  {grp}: {len(hits)} hit(s)")
            seen = []
            for loc, i, label, line in hits:
                key = (loc, label)
                if key not in seen:
                    seen.append(key)
                    print(f"      {loc}:{i} [{label}]" + (f" {line}" if a.show_text else ""))
            if hits and grp != "other URLs":
                bad += 1
    tracked = [p for p in git_bytes("ls-files", "-z").split(b"\x00") if p]
    print("files tracked:", len(tracked), " commits:", len(git("rev-list", "--all").splitlines()),
          " local terms searched:", len(sc.groups["local identifiers"]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
