# Release checks (pre-publication, run locally)

Re-run on 2026-11-29 (local time) at package version 0.1.0 after the Codex review 7 pass. Nothing has been published, tagged, pushed or uploaded. The local development history is kept unchanged, and the results below describe it. The repository published on GitHub carries a targeted rewrite of that history: the historical hits listed below are redacted, superseded drafts of `docs/FUTURE_ROADMAP.md` are replaced by its public version, and AI co-author trailers follow the maintainer's attribution policy (Codex credited on review-driven commits). The published history is scanned separately before any push; blob and commit ids quoted here are those of the local history. Re-run before any publication.

## Privacy and licensing scan

Command (repository root): `python tools/release_scan.py` (extra private words can be added with `--term`; local user, home-directory and host names are read from the machine at run time and are never stored in the scanner). What it covers: every tracked file at HEAD (NUL-separated `git ls-files -z`, contents and names); every commit header and full message (including trailers, read directly with `git cat-file --batch` so no in-band delimiter such as `@@DIFF` can evade scanning); every ref (`git for-each-ref`), every annotated and nested tag object (including tags pointing directly to trees or blobs), every lightweight tag pointing to trees or blobs, and git notes; every reachable commit, tree and blob (`git rev-list --all --objects` plus `HEAD` and direct ref/tag targets); every path name under which a blob or directory appears in ANY reachable tree (from commits, lightweight/annotated/nested tags, or `rev-list`) via `git ls-tree -r -t -z`; and every unreachable git object (`git fsck --unreachable --no-reflogs`, including unreachable trees). Accepted e-mail addresses: the Anthropic no-reply address, the GitHub no-reply form used by the commit identity, and addresses given with `--allow-email`. Co-author attribution exemptions are exact line matches only (configurable via `--allow-coauthor` and `--no-default-coauthors`), never wildcard model-name patterns; every other trailer is scanned like any other text.

Result at the commit preceding this documentation update (112 commits, 57 tracked files, one branch, no tags, no remote; default machine local identifiers, 2 terms searched):

| Group | HEAD tree | Full local history (all refs, objects & commits) |
|---|---:|---|
| home paths | 0 | 3 hits (2 historical blobs) |
| host names / usernames | 0 | 0 |
| IPv4 addresses | 0 | 0 |
| tokens / keys | 0 | 1 hit (1 historical blob) |
| supplier / datasheet pages | 0 | 16 hits (6 historical blobs) |
| other URLs | 2 (the KiCad libraries licence link in `NOTICE` and the kicad-source-mirror link in `docs/KICAD_RECORDS.md`, both intended) | 18 hits (the 16 listed before plus 2 in superseded Review 7 test blobs `7d46438` / `077baf7`, `tests/test_review7_polarity.py`: a public footprint-generator reference URL copied into a fixture string, removed at HEAD) |
| project-private notes | 0 | 21 hits (2 historical commit messages, 7 historical blobs listed below, plus the roadmap blobs `30e7474` / `6aa7807` of `docs/FUTURE_ROADMAP.md`, written outside this pass) |
| local identifiers (this machine) | 0 | 0 |
| e-mail addresses (not accepted) | 0 | 5 hits (1 historical blob) |
| binary / unreadable files | 0 | 0 |

### Historical hits (local history)

All HEAD checks are clean (0 non-URL hits). History hits are pre-existing earlier commits/blobs plus one ordinary-word local variable in `values.py` (`blob 6110113`, renamed in the following commit `1d00243`):

- **Earlier scanner versions** (`blob 2e5512b`, `tools/release_scan.py`): earlier pattern strings spelled out without character classes (home paths, token prefixes, supplier names). Replaced at HEAD.
- **Earlier scanner test fixtures** (`blob b2fb8d7`, `tests/test_release_scan.py`): literal fixture strings before they were reassembled from fragments at HEAD.
- **Example's first KiCad files** (`blobs 9ed1f49`, `1da2613`, `345a7e7`): manufacturer datasheet / standards links embedded by KiCad before removal at HEAD.
- **Ordinary-word matches in docs, code comments, local variables and commit messages** (`commits 9b0504b`, `b869af1`; `blobs 416ca3f`, `14340c0`, `86103e3`, `4994ca6`, `6110113`): ordinary English words matching the project-private-notes patterns.

**HEAD is clean** (0 non-URL hits; only the intended KiCad libraries licence URL in `NOTICE` and the KiCad source link in `docs/KICAD_RECORDS.md`). The local history is kept unchanged; the published copy removes the historical hits above by the targeted rewrite described at the top of this document.

### Other checks of the tree

- **S-expression parser inspection (`src/circuitverify/sexp.py`)**: inspected in full (118 lines, Python standard-library `re` only). It was derived from the maintainer's own earlier project code, is MIT-licensed by him (Jay Kumar, as stated in `NOTICE`), and **contains no third-party code**.
- **Historical record (`docs/HISTORY.md`)**: retains the earlier project's aggregate 124 / 127 result, the three named missed capacitor-rating mutants and the source summary's SHA-256 per the maintainer's decision.
- No KiCad library files (`.kicad_sym`, `.kicad_mod`, `.pretty`), datasheet documents, SPICE libraries or archives are tracked. The example schematic and board embed only symbol / footprint data that KiCad itself writes into project files; `NOTICE` states this and links the KiCad libraries licence and its exception.
- Example files contain no absolute paths (enforced by `tests/test_example.py`); the default `kicad-cli` install location in `regenerate.sh` is a generic application path.
- Licence: MIT (`LICENSE`, `pyproject.toml`, `NOTICE`); the only runtime dependency is PyYAML (MIT; not bundled). Development-only dependencies are `pytest` and `hypothesis`.

## Functional checks

See [TEST_RESULTS.md](TEST_RESULTS.md): editable install (`pip install -e ".[dev]"`) tested across **Python 3.10.22** (`.venv-py310/`), **Python 3.11.18** (`.venv-py311/`), and **Python 3.13.9** (`.venv-neon/`), `circuitverify 0.1.0`, full suite **1021 passed, 1 skipped** on all three versions (the skipped test requires `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`, not on `PATH` for this run); `check` (PASS) and `mutate` (233 / 233 genuine detected, 100%, 16 equivalent all flagged as false alarms, 2 ignored — the connector value changes the spec does not state, genuine misses before Review 7 — 0 invalid, 0 genuine misses) verified on `examples/opamp_buffer`. `.github/workflows/test.yml` is written but has not been run on GitHub. Record allow-lists: derived from the KiCad board writer (`pcb_plugin.cpp` at 6.0.11 / 7.0.11, `pcb_io_kicad_sexpr.cpp` at 8.0.0 / 8.0.9 / 9.0.0 / 9.0.9 / 10.0.8) and netlist exporter (`netlist_exporter_xml.cpp`, `netlist_exporter_kicad.cpp`) sources at those tags of kicad-source-mirror, read 2026-11-29; native KiCad demo boards and QA netlists were parsed locally and not committed ([KICAD_RECORDS.md](KICAD_RECORDS.md)).
