# Release checks (pre-publication, run locally)

Run on 2026-11-28 (local time) on the tree as of the commit that last changed this file; the first section was re-run after the final edits. Nothing has been published, tagged, pushed or uploaded. Re-run before any publication.

## Privacy and licensing scan

Command (from the repository root): `python tools/release_scan.py`. It scans every tracked file at HEAD and every added line, commit message and author / committer field in `git log -p --all` (the script's own diffs are excluded from the history part because its first version spelled patterns out literally). Pattern groups: home-directory paths, host names and the local user name, IPv4 addresses, tokens and keys, supplier and datasheet pages, other URLs, project-private notes (cost, planning and agent / model-name remarks), e-mail addresses other than the commit identity and the Anthropic no-reply trailer, and non-text files.

| Group | HEAD tree | Full history |
|---|---:|---:|
| home paths | 0 | 0 |
| host names / usernames | 0 | 0 |
| IPv4 addresses | 0 | 0 |
| tokens / keys | 0 | 0 |
| supplier / datasheet pages | 0 | 15 (see below) |
| other URLs | 0 | 12 (see below) |
| project-private notes | 0 | 6 (see below) |
| e-mail addresses (other than allowed) | 0 | 0 |
| binary / unreadable tracked files | 0 | 0 |

Author and committer on all commits: the single configured identity (a GitHub no-reply address). No tags exist.

### Findings in history only (benign, not removed)

History was not rewritten. The first commit of the example's KiCad files (`Add opamp_buffer example ...`) embedded text that KiCad copies from its own stock libraries: the manufacturer datasheet link of the op-amp symbol and standards-document URLs in footprint descriptions (IPC / JEDEC). They are links, not copies of datasheets, and were removed from HEAD by the commit `Example: remove datasheet links and footprint descriptions ...`. Six "project-private notes" hits are a helper function named after an English word, one commit message quoting it, and an earlier wording of this document that listed the scan's own keywords; one of the 15 page hits is the same earlier wording. **Decision for the maintainer:** if a history without those URLs is wanted before publication, publish from a fresh squashed history; this was not done because the work instructions forbid rewriting history.

### Other checks of the tree

- No KiCad library files (`.kicad_sym`, `.kicad_mod`, `.pretty`), datasheet documents (PDF files), SPICE libraries or archives are tracked. The example schematic and board embed only symbol / footprint data that KiCad itself writes into project files; `NOTICE` states this.
- Largest tracked files: the example schematic (46 kB), board (40 kB) and netlist (17 kB).
- Example files contain no absolute paths (also enforced by `tests/test_example.py`; the netlist export's source path and date fields are normalised by `regenerate.sh`).
- Licence: MIT (`LICENSE`, copyright line `Copyright (c) 2026 Jay Kumar`), `pyproject.toml` declares MIT, `NOTICE` carries the attribution text. The only runtime dependency is PyYAML (MIT licence; not bundled).
- The parser in `src/circuitverify/sexp.py` was adapted from the author's earlier private project; no other code, data, path or document from that project is present, apart from the quoted historical summary (with file hash) in `docs/HISTORY.md`.
- Every commit message ends with the required `Co-Authored-By` line.

## Functional checks

- `python -m pytest -q`: 152 passed, 1 skipped on Python 3.13 and on Python 3.12 (3.10 and 3.11 not available here); 153 passed with `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli` on PATH.
- `pip install .` into a fresh virtual environment (Python 3.12 with the dev extra, Python 3.13 without) succeeded; `circuitverify --help` and `circuitverify --version` run from an unrelated directory.
- The three quick-start commands in the README run on the example: `check` exit 0, `mutate` 249 / 251, `hash` writes a manifest.
- `.github/workflows/test.yml` is written but has not been run on GitHub.
