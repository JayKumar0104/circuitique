# Release checks (pre-publication, run locally)

Re-run on 2026-11-29 (local time) at package version 0.1.0 after the Codex review 3 defect-class pass. Nothing has been published, tagged, pushed or uploaded. History has **not** been rewritten; what to do about the pre-existing history hits below is the maintainer's decision. Re-run before any publication.

## Privacy and licensing scan

Command (repository root): `python tools/release_scan.py` (extra private words can be added with `--term`; local user, home-directory and host names are read from the machine at run time and are never stored in the scanner). What it covers: every tracked file at HEAD (NUL-separated `git ls-files -z`, contents and names); every commit header and full message (including trailers, read directly with `git cat-file --batch` so no in-band delimiter such as `@@DIFF` can evade scanning); every blob reachable from every ref (`git rev-list --all --objects`, covering all branches, tags and git notes, including binary blobs); every historical file and directory path a blob or tree ever had by traversing every commit's tree with `git ls-tree -r -t -z`; every annotated tag object (including nested annotated tags) and ref name; and every unreachable git object (`git fsck --unreachable --no-reflogs`, including unreachable trees). Accepted e-mail addresses: the Anthropic no-reply address, the GitHub no-reply form used by the commit identity, and addresses given with `--allow-email`. Co-author attribution exemptions are exact line matches only (configurable via `--allow-coauthor` and `--no-default-coauthors`), never wildcard model-name patterns; every other trailer is scanned like any other text.

Result at the commit preceding this documentation update (83 commits, 50 tracked files, one branch, no tags, no remote; default machine local identifiers, 2 terms searched):

| Group | HEAD tree | Full history (all refs, objects & commits) |
|---|---:|---|
| home paths | 0 | 3 hits (2 historical blobs) |
| host names / usernames | 0 | 0 |
| IPv4 addresses | 0 | 0 |
| tokens / keys | 0 | 1 hit (1 historical blob) |
| supplier / datasheet pages | 0 | 16 hits (6 historical blobs) |
| other URLs | 1 (the KiCad libraries licence link in `NOTICE`, intended) | 15 hits (6 historical blobs) |
| project-private notes | 0 | 11 hits (2 historical commit messages, 6 historical blobs) |
| local identifiers (this machine) | 0 | 0 |
| e-mail addresses (not accepted) | 0 | 5 hits (1 historical blob) |
| binary / unreadable files | 0 | 0 |

### Pre-existing history hits (history not rewritten)

All history hits come from earlier pre-pass commits and blobs; the Review 3 pass commits add **0** hits on HEAD and **0** hits in history.

- **Earlier scanner versions** (`blob 2e5512b`, `tools/release_scan.py`): earlier pattern strings spelled out without character classes (home paths, token prefixes, supplier names). Replaced at HEAD.
- **Earlier scanner test fixtures** (`blob b2fb8d7`, `tests/test_release_scan.py`): literal fixture strings before they were reassembled from fragments at HEAD.
- **Example's first KiCad files** (`blobs 9ed1f49`, `1da2613`, `345a7e7`): manufacturer datasheet / standards links embedded by KiCad before removal at HEAD.
- **Earlier wording in docs, code comments and commit messages** (`commits 9b0504b`, `b869af1`; `blobs 416ca3f`, `14340c0`, `86103e3`, `4994ca6`): ordinary words matching the project-private-notes patterns.

**HEAD is clean** (0 non-URL hits; only the intended KiCad libraries licence URL in `NOTICE`). Publishing from a fresh squashed history would remove the pre-existing history hits above; history was not rewritten here because the repository rules forbid rewriting history.

### Other checks of the tree

- **S-expression parser inspection (`src/circuitverify/sexp.py`)**: inspected in full (112 lines, Python standard-library `re` only). It was derived from the maintainer's own earlier project code, is MIT-licensed by him (Jay Kumar, as stated in `NOTICE`), and **contains no third-party code**.
- **Historical record (`docs/HISTORY.md`)**: retains the earlier project's aggregate 124 / 127 result, the three named missed capacitor-rating mutants and the source summary's SHA-256 per the maintainer's decision.
- No KiCad library files (`.kicad_sym`, `.kicad_mod`, `.pretty`), datasheet documents, SPICE libraries or archives are tracked. The example schematic and board embed only symbol / footprint data that KiCad itself writes into project files; `NOTICE` states this and links the KiCad libraries licence and its exception.
- Example files contain no absolute paths (enforced by `tests/test_example.py`); the default `kicad-cli` install location in `regenerate.sh` is a generic application path.
- Licence: MIT (`LICENSE`, `pyproject.toml`, `NOTICE`); the only runtime dependency is PyYAML (MIT; not bundled). Development-only dependencies are `pytest` and `hypothesis`.

## Functional checks

See [TEST_RESULTS.md](TEST_RESULTS.md): editable install (`pip install -e ".[dev]"`) in `.venv-neon/` on **Python 3.13.9 only** (`circuitverify 0.1.0`), full suite **612 passed, 1 skipped** (the skipped test requires `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`, not on `PATH` for this run); `check` (PASS) and `mutate` (233 / 235 genuine detected, 99.1%, 16 equivalent all flagged as false alarms, 0 invalid, 2 genuine misses) verified on `examples/opamp_buffer`. `.github/workflows/test.yml` is written but has not been run on GitHub.
