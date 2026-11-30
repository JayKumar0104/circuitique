# Release checks (pre-publication, run locally)

Re-run on 2026-11-29 (local time) at package version 0.1.0 after the Codex review 9 corrections. Nothing has been published, tagged, pushed or uploaded. Two histories exist. The **local development history** is kept unchanged; the first table and list below describe it, and the blob and commit ids quoted there are local ids. The **published history** is a copy rewritten with `git filter-repo`; its scan result is recorded separately below, together with what the rewrite removed and which harmless scanner matches it deliberately keeps. In both, AI co-author trailers follow the maintainer's attribution policy (Codex credited on about a third of the commits, chosen from those that implement Codex review findings; no other AI trailers in the published copy). Re-run both scans before any publication.

## Privacy and licensing scan

Command (repository root): `python tools/release_scan.py` (extra private words can be added with `--term`; local user, home-directory and host names are read from the machine at run time and are never stored in the scanner). What it covers: every tracked file at HEAD (NUL-separated `git ls-files -z`, contents and names); every commit header and full message (including trailers, read directly with `git cat-file --batch` so no in-band delimiter such as `@@DIFF` can evade scanning); every ref (`git for-each-ref`), every annotated and nested tag object (including tags pointing directly to trees or blobs), every lightweight tag pointing to trees or blobs, and git notes; every reachable commit, tree and blob (`git rev-list --all --objects` plus `HEAD` and direct ref/tag targets); every path name under which a blob or directory appears in ANY reachable tree (from commits, lightweight/annotated/nested tags, or `rev-list`) via `git ls-tree -r -t -z`; and every unreachable git object (`git fsck --unreachable --no-reflogs`, including unreachable trees). Accepted e-mail addresses: the Anthropic no-reply address, the GitHub no-reply form used by the commit identity, and addresses given with `--allow-email`. Co-author attribution exemptions are exact line matches only (configurable via `--allow-coauthor` and `--no-default-coauthors`), never wildcard model-name patterns; every other trailer is scanned like any other text.

Result for the local history at the commit preceding this documentation update (128 commits, 59 tracked files, one branch, no tags, no remote; default machine local identifiers, no extra terms):

| Group | HEAD tree | Full local history (all refs, objects & commits) |
|---|---:|---|
| home paths | 0 | 3 hits (2 historical blobs) |
| host names / usernames | 0 | 0 |
| IPv4 addresses | 0 | 0 |
| tokens / keys | 0 | 1 hit (1 historical blob) |
| supplier / datasheet pages | 0 | 21 hits (16 in 6 historical blobs, plus 5 in the superseded Review 8 test blob `45b38de`, `tests/test_review8_evidence.py`: invented datasheet file names with a document extension in fixture strings, removed at HEAD) |
| other URLs | 2 (the KiCad libraries licence link in `NOTICE` and the kicad-source-mirror link in `docs/KICAD_RECORDS.md`, both intended) | 19 hits (the intended links in earlier versions of `NOTICE` and `docs/KICAD_RECORDS.md`, the earlier example and scanner blobs listed below, and the superseded Review 7 test blobs `7d46438` / `077baf7`, `tests/test_review7_polarity.py`: a public footprint-generator reference URL copied into a fixture string, removed at HEAD) |
| project-private notes | 0 | 21 hits (2 historical commit messages, 7 historical blobs listed below, plus earlier versions of `docs/FUTURE_ROADMAP.md`) |
| local identifiers (this machine) | 0 | 0 |
| e-mail addresses (not accepted) | 0 | 5 hits (1 historical blob) |
| binary / unreadable files | 0 | 0 |

### Historical hits (local history)

All HEAD checks are clean (0 non-URL hits). History hits are earlier commits and blobs:

- **Earlier scanner versions** (`blob 2e5512b`, `tools/release_scan.py`): pattern strings spelled out without character classes (home paths, token prefixes, supplier names) and the names of the development machine and user. Replaced at HEAD.
- **Earlier scanner test fixtures** (`blob b2fb8d7`, `tests/test_release_scan.py`): literal fixture strings (a placeholder e-mail address, home path, URL and trailer) before they were reassembled from fragments at HEAD.
- **Example's first KiCad files** (`blobs 9ed1f49`, `1da2613`, `345a7e7`): manufacturer datasheet / standards links embedded by KiCad before removal at HEAD.
- **Withdrawn roadmap** (`docs/FUTURE_ROADMAP.md`): internal drafts with project-private planning detail and later public versions that still described specific earlier-project findings. The file is removed at HEAD; README keeps a short list of possible future directions.
- **Earlier history document** (`docs/HISTORY.md`, earlier versions): named the earlier private project or narrated its incidents. Reduced at HEAD to the approved summary.
- **Ordinary-word matches in docs, code comments, local variables and commit messages** (`commits 9b0504b`, `b869af1`; `blobs 416ca3f`, `14340c0`, `86103e3`, `4994ca6`, `6110113`): ordinary English words matching the project-private-notes patterns.
- **Fixture strings** (`blobs 7d46438`, `077baf7`, `45b38de`): the public footprint-generator URL and invented datasheet file names described in the table.

### Published history (the rewritten copy)

**Genuinely private or third-party material removed from every published commit and blob:** the roadmap (`docs/FUTURE_ROADMAP.md` is removed from every published commit, so none of its versions can be recovered; commits that only changed the roadmap became empty and were dropped); every earlier version of `docs/HISTORY.md` (each is replaced by the reduced HEAD version, so the earlier narrative and the text naming the private project cannot be recovered); the machine and user names and literal patterns in the earlier scanner and its fixtures; the third-party datasheet links in the example's first KiCad files (the example manifest hashes are recomputed to match); the ordinary-word matches in an earlier helper name, earlier release-check wording and two commit messages; and all AI co-author trailers other than Codex. Author and committer of every commit are the maintainer's GitHub no-reply identity; dates are unchanged.

**Harmless scanner matches intentionally retained** (rewriting genuine development commits for them would add risk without protecting anything): the intended KiCad licence and source links in earlier versions of `NOTICE` and `docs/KICAD_RECORDS.md`; the public footprint-generator URL in the two superseded Review 7 fixture blobs; the invented datasheet file names in the superseded Review 8 fixture blob; an ordinary local variable name in an earlier `values.py` blob that matches a project-private-notes pattern; and the word `neon`, a project term supplied with `--term`, which occurs only as part of the development virtual-environment directory name `.venv-neon/` (in `.gitignore`, `docs/TEST_RESULTS.md` and this file) and in the scanner's own built-in exact-match exemption string for one AI co-author trailer form and its test (`tools/release_scan.py`, `tests/test_release_scan.py`), and in two commit messages about that directory and this record; no such trailer occurs in any published commit.

Scan of the published copy (all refs, with only the exact Codex trailer exempt and the private project terms supplied with `--term`): home paths, host names, IPv4 addresses, tokens / keys, e-mail addresses and binary files 0; local identifiers (machine names plus the supplied terms) 9 at HEAD and 34 in history, all of them the word `neon` in the places listed above (no other supplied term occurs anywhere); supplier / datasheet pages 5 (the Review 8 fixture names); other URLs 6 (the intended links in the current and two earlier `NOTICE` blobs and in `docs/KICAD_RECORDS.md`, and the two footprint-generator fixture hits); project-private notes 5 (the local variable name above). Only `refs/heads/main`; no `refs/original`, reflog or other refs.

**HEAD is clean** in both histories with the default scan (0 non-URL hits; only the intended KiCad libraries licence URL in `NOTICE` and the KiCad source link in `docs/KICAD_RECORDS.md`). With the extra project terms supplied, the only HEAD matches are the `neon` occurrences listed above.

### Other checks of the tree

- **S-expression parser inspection (`src/circuitverify/sexp.py`)**: inspected in full (118 lines, Python standard-library `re` only). It was derived from the maintainer's own earlier project code, is MIT-licensed by its author (Jay Kumar, as stated in `NOTICE`), and **contains no third-party code**.
- **Historical record (`docs/HISTORY.md`)**: reduced to the earlier project's aggregate 124 / 127 result, the three named missed capacitor-rating mutants and the source summary's SHA-256 (the summary the maintainer approved), plus the parser provenance and general lessons.
- No KiCad library files (`.kicad_sym`, `.kicad_mod`, `.pretty`), datasheet documents, SPICE libraries or archives are tracked. The example schematic and board embed only symbol / footprint data that KiCad itself writes into project files; `NOTICE` states this and links the KiCad libraries licence and its exception.
- Example files contain no absolute paths (enforced by `tests/test_example.py`); the default `kicad-cli` install location in `regenerate.sh` is a generic application path.
- Licence: MIT (`LICENSE`, `pyproject.toml`, `NOTICE`); the only runtime dependency is PyYAML (MIT; not bundled). Development-only dependencies are `pytest` and `hypothesis`.

## Functional checks

See [TEST_RESULTS.md](TEST_RESULTS.md): editable install (`pip install -e ".[dev]"`) tested across **Python 3.10.22** (`.venv-py310/`), **Python 3.11.18** (`.venv-py311/`), and **Python 3.13.9** (`.venv-py313/`), `circuitverify 0.1.0`, full suite **1090 passed, 1 skipped** on all three versions (the skipped test requires `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`, not on `PATH` for this run); `check` (PASS) and `mutate` (233 / 233 genuine detected, 100%, 16 equivalent all flagged as false alarms, 2 ignored — the connector value changes the spec does not state, genuine misses before Review 7 — 0 invalid, 0 genuine misses) verified on `examples/opamp_buffer`. `.github/workflows/test.yml` is written but has not been run on GitHub. Record allow-lists: derived from the KiCad board writer (`pcb_plugin.cpp` at 6.0.11 / 7.0.11, `pcb_io_kicad_sexpr.cpp` at 8.0.0 / 8.0.9 / 9.0.0 / 9.0.9 / 10.0.8) and netlist exporter (`netlist_exporter_xml.cpp`, `netlist_exporter_kicad.cpp`) sources at those tags of kicad-source-mirror, read 2026-11-29; native KiCad demo boards and QA netlists were parsed locally and not committed ([KICAD_RECORDS.md](KICAD_RECORDS.md)).
