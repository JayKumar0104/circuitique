#!/usr/bin/env python3
"""Privacy / licensing scan of the tracked working tree and the full git history.

Usage: python tools/release_scan.py [--allow-email ADDR ...]

Reports, for every pattern group, the number of hits in (a) tracked files at HEAD and (b) all added lines in
`git log -p --all`. Exit code 1 if any hit is not on the allow-list. The pattern strings are written with
character classes (for example "host[-]placeholder") so that this file does not match its own patterns. The history scan
excludes this file's own diffs (its first committed version spelled some patterns out literally).
"""
import argparse
import re
import subprocess
import sys

GROUPS = {
    "home paths": [r"/Users/[A-Za-z]", r"/home/[a-z]", r"C:\\Users", r"/private/va[r]", r"/private/tm[p]"],
    "host names / usernames": [r"host[-]placeholder", r"user[-]placeholder", r"\.lo[c]al\b", r"ssh [a-z]"],
    "IPv4 addresses": [r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b"],
    "tokens / keys": [r"gh[pousr]_[A-Za-z0-9]{20,}", r"github_pa[t]_", r"sk-[A-Za-z0-9]{20,}", r"AKIA[0-9A-Z]{16}", r"xox[baprs]-",
                      r"BEGIN [A-Z ]*PRIVATE KEY", r"(?i)api[_-]?key\s*[:=]", r"(?i)bearer\s+[A-Za-z0-9._-]{16,}", r"(?i)password\s*[:=]"],
    "supplier / datasheet pages": [r"(?i)lcs[c]\.com", r"(?i)jlcp[c]b\.com", r"(?i)digike[y]", r"(?i)mouse[r]", r"(?i)adafrui[t]", r"(?i)microchi[p]\.com",
                                   r"(?i)\bti\.co[m]", r"(?i)\.pd[f]\b", r"(?i)datasheet\s*[:=]?\s*https?:/[/]"],
    "other URLs": [r"https?:/[/]"],
    "project-private notes": [r"(?i)\bbudg[e]t\b", r"(?i)\bowne[r]\b", r"(?i)claud[e]\.md", r"(?i)\bsonne[t]\b", r"(?i)\bopu[s]\b"],
}
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOW_EMAIL = {"noreply@anthropic.com"}


def git(*a):
    return subprocess.run(["git", *a], capture_output=True, text=True, check=True).stdout


def scan_text(label, text, results):
    for i, line in enumerate(text.splitlines(), 1):
        for grp, pats in GROUPS.items():
            for p in pats:
                if re.search(p, line):
                    results.setdefault(grp, []).append((label, i, p, line.strip()[:140]))
        for m in EMAIL.findall(line):
            if m not in ALLOW_EMAIL and m not in ALLOWED:
                results.setdefault("e-mail addresses", []).append((label, i, "email", m))


def main():
    global ALLOWED
    ap = argparse.ArgumentParser()
    ap.add_argument("--allow-email", action="append", default=[])
    a = ap.parse_args()
    ALLOWED = set(a.allow_email) | {git("config", "user.email").strip()}
    out = {}
    for scope, getter in (("HEAD tree", None), ("history", None)):
        res = {}
        if scope == "HEAD tree":
            for f in git("ls-files").splitlines():
                try:
                    text = open(f, encoding="utf-8").read()
                except (UnicodeDecodeError, OSError):
                    res.setdefault("binary / unreadable files", []).append((f, 0, "", ""))
                    continue
                scan_text(f, text, res)
        else:
            added = [l[1:] for l in git("log", "-p", "--all", "--no-color", "--format=%H%n%an <%ae>%n%cn <%ce>%n%B", "--", ".", ":(exclude)tools/release_scan.py").splitlines()
                     if l.startswith("+") and not l.startswith("+++")]
            scan_text("history(added lines)", "\n".join(added), res)
            msgs = "\n".join(l for l in git("log", "--all", "--format=%B").splitlines() if not l.startswith("Co-Authored-By:"))
            scan_text("history(commit messages)", msgs, res)
            hdr = git("log", "--all", "--format=%an <%ae>|%cn <%ce>")
            scan_text("history(author/committer)", hdr, res)
        out[scope] = res
    bad = 0
    for scope, res in out.items():
        print(f"== {scope}")
        for grp in list(GROUPS) + ["e-mail addresses", "binary / unreadable files"]:
            hits = res.get(grp, [])
            print(f"  {grp}: {len(hits)} hit(s)")
            seen = set()
            for f, i, p, l in hits:
                key = (f, p, l)
                if key in seen:
                    continue
                seen.add(key)
                if len(seen) <= 12:
                    print(f"      {f}:{i} [{p}] {l}")
            if grp not in ("other URLs",) and hits:
                bad += 1
    print("files tracked:", len(git("ls-files").splitlines()), " commits:", len(git("rev-list", "--all").splitlines()))
    return 1 if bad else 0


ALLOWED = set()
if __name__ == "__main__":
    sys.exit(main())
