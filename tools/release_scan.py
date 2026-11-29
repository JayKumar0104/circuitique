#!/usr/bin/env python3
"""Privacy / licensing scan of the tracked working tree and of the whole git repository (every commit diff, commit
message including trailers, author / committer field, file name, ref name, and unreachable object).

Usage: python tools/release_scan.py [--term TEXT ...] [--allow-email ADDR ...] [--show-text]

Nothing identifying is stored in this file. Local identifiers (user name, home-directory name, host name) are read from
the machine the scan runs on and searched for; further private terms can be given with --term or the environment
variable CIRCUITVERIFY_SCAN_TERMS (comma separated). The only e-mail addresses accepted are the Anthropic no-reply
address, the GitHub no-reply form "<digits>+<handle>@users.noreply.github.com" (the documented commit identity) and
addresses given with --allow-email. The one accepted trailer line is "Co-Authored-By: Claude <model> <noreply@anthropic.com>";
every other trailer is scanned like any other text.

Output: per scope and group, the number of hits and the distinct (location, pattern) pairs. Text of a hit is printed only
with --show-text (so the output can be pasted into a report without reproducing private content). Exit code 1 if any hit
other than "other URLs" remains. Pattern strings use character classes (for example "tm[p]") so that this file does not
match its own patterns.
"""
import argparse
import getpass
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
ANTHROPIC = "noreply@anthropic.com"
GITHUB_NOREPLY = re.compile(r"^\d+\+[A-Za-z0-9-]+@users\.noreply\.github\.com$")
ATTRIBUTION = re.compile(r"^Co-Authored-By: Claude [A-Za-z0-9. ]+ <noreply@anthropic\.com>$")


def git(*a, check=True):
    return subprocess.run(["git", *a], capture_output=True, text=True, errors="replace", check=check).stdout


def local_terms(extra):
    """Identifiers of the machine running the scan (never stored) plus caller-supplied terms."""
    terms = set()
    for t in (getpass.getuser(), os.path.basename(os.path.expanduser("~")), socket.gethostname().split(".")[0]):
        terms.add(t)
    terms |= {t.strip() for t in extra if t.strip()}
    skip = {"root", "user", "runner", "localhost", "home", "admin", "ubuntu"}
    return sorted(t for t in terms if len(t) >= 3 and t.lower() not in skip)


class Scanner:
    def __init__(self, terms, allow_email):
        self.groups = {g: [(p, re.compile(p)) for p in pats] for g, pats in GROUPS.items()}
        self.groups["local identifiers"] = [(f"local term #{i + 1}", re.compile(rf"(?i){re.escape(t)}(?![0-9A-Za-z])"))
                                            for i, t in enumerate(terms)]
        self.allow = set(allow_email) | {ANTHROPIC}
        self.hits = {}

    def text(self, scope, loc, body, skip_attribution=False):
        for i, line in enumerate(body.splitlines(), 1):
            if skip_attribution and ATTRIBUTION.match(line.strip()):
                continue
            for grp, pats in self.groups.items():
                for label, rx in pats:
                    if rx.search(line):
                        self.hits.setdefault(scope, {}).setdefault(grp, []).append((loc, i, label, line.strip()[:140]))
            for m in EMAIL.findall(line):
                if m not in self.allow and not GITHUB_NOREPLY.match(m):
                    self.hits.setdefault(scope, {}).setdefault("e-mail addresses", []).append((loc, i, "email", m))

    def unreadable(self, scope, loc):
        self.hits.setdefault(scope, {}).setdefault("binary / unreadable files", []).append((loc, 0, "", ""))


def scan_tree(sc):
    scope = "HEAD tree (tracked files, as on disk)"
    for f in git("ls-files").splitlines():
        sc.text(scope, f"file name {f}", f)
        try:
            with open(f, encoding="utf-8") as fh:
                sc.text(scope, f, fh.read())
        except (UnicodeDecodeError, OSError):
            sc.unreadable(scope, f)


def scan_history(sc):
    scope = "history (all refs)"
    fmt = "@@COMMIT %h%n@@AUTHOR %an <%ae>%n@@COMMITTER %cn <%ce>%n@@MSG%n%B@@DIFF"
    for h in git("rev-list", "--all").split():
        out = git("show", "--no-color", "--first-parent", f"--format={fmt}", h)
        head, _, rest = out.partition("@@DIFF")
        short = head.split("\n", 1)[0].replace("@@COMMIT ", "").strip()
        meta, _, msg = head.partition("@@MSG\n")
        sc.text(scope, f"commit {short} author/committer", meta)
        sc.text(scope, f"commit {short} message", msg, skip_attribution=True)
        added = "\n".join(l[1:] for l in rest.splitlines() if l.startswith("+") and not l.startswith("+++"))
        sc.text(scope, f"commit {short} diff", added)
        for name in git("show", "--no-color", "--name-only", "--format=", h).splitlines():
            sc.text(scope, f"commit {short} file name", name)
    for ref in git("for-each-ref", "--format=%(refname)").splitlines() + git("tag", "-l").splitlines():
        sc.text(scope, "ref name", ref)
    # annotated tags: the tag object (tagger, message) is not a commit, so rev-list does not reach it; notes refs are
    # ordinary commits and are covered by rev-list --all above
    for line in git("for-each-ref", "--format=%(objecttype) %(refname)", "refs/tags").splitlines():
        kind, _, ref = line.partition(" ")
        if kind == "tag":
            sc.text(scope, f"annotated {ref.replace('refs/', '', 1)}", git("cat-file", "tag", ref, check=False))
    for line in git("fsck", "--unreachable", "--no-reflogs", "--no-progress", check=False).splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] == "unreachable" and parts[1] in ("blob", "commit", "tag"):
            sc.text(scope, f"unreachable {parts[1]} {parts[2][:7]}", git("cat-file", "-p", parts[2], check=False))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--allow-email", action="append", default=[])
    ap.add_argument("--term", action="append", default=[], help="extra private term to search for (not stored anywhere)")
    ap.add_argument("--show-text", action="store_true", help="print the matching text (may reproduce private content)")
    a = ap.parse_args(argv)
    extra = a.term + os.environ.get("CIRCUITVERIFY_SCAN_TERMS", "").split(",")
    sc = Scanner(local_terms(extra), a.allow_email)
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
    print("files tracked:", len(git("ls-files").splitlines()), " commits:", len(git("rev-list", "--all").splitlines()),
          " local terms searched:", len(sc.groups["local identifiers"]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
