# Release checks (pre-publication, run locally)

Re-run on 2026-11-29 (local time) at package version 0.1.0 after the fixes for the independent review and its re-review (commits beginning "Review" and "Re-review"). Nothing has been published, tagged, pushed or uploaded. History has **not** been rewritten; what to do about the history hits below is the maintainer's decision. Re-run before any publication.

## Privacy and licensing scan

Command (repository root): `python tools/release_scan.py --term <private word> ...` (the private words used for this run are deliberately not recorded here; local user, home-directory and host names were read from the machine at run time and are not stored in the scanner). What it covers: every tracked file at HEAD (contents and names); for every commit on every ref, the author and committer fields, the full message including every trailer (the only exempt line is the exact Anthropic attribution line), the added lines of its diff (the scanner's own diffs included) and the file names it touches; ref names and tags, including the tagger and message of every annotated tag; and every unreachable git object. Accepted e-mail addresses: the Anthropic no-reply address, the GitHub no-reply form used by the commit identity, and addresses given with `--allow-email`; the configured git address is no longer trusted automatically. Pattern groups: home-directory paths, host / user names, IPv4 addresses, tokens and keys, supplier and datasheet pages, other URLs, project-private notes (cost, planning and agent / model-name remarks), local identifiers, e-mail addresses, non-text files.

Result at the commit that precedes this file (63 commits, 49 tracked files, one branch, no tags, no remote; run with extra private words for the earlier project, which are not recorded here. Adding the author's public handle or the reviewing tool's name as a term produces two more HEAD hits, the intended attribution in `NOTICE` and `README.md`):

| Group | HEAD tree | Full history (distinct commits) |
|---|---:|---|
| home paths | 0 | 3 hits in 2 commits |
| host names / usernames | 0 | 0 |
| IPv4 addresses | 0 | 0 |
| tokens / keys | 0 | 1 hit in 1 commit |
| supplier / datasheet pages | 0 | 16 hits in 4 commits |
| other URLs | 1 (the KiCad libraries licence link in `NOTICE`, intended) | 14 hits in 3 commits |
| project-private notes | 0 | 10 hits in 5 commits |
| local identifiers (this machine, plus the private words) | 0 | 9 hits in 3 commits |
| e-mail addresses (not accepted) | 0 | 5 hits in 1 commit |
| binary / unreadable tracked files | 0 | 0 |

Author and committer on all 63 commits: the single GitHub no-reply identity; all 63 messages end with the exact `Co-Authored-By` attribution line.

### History hits by category and commit (history not rewritten)

Short hashes are as of this run. Each category lists the commits whose added lines, message or file names still contain it; hit text is not reproduced here.

- **Earlier scanner versions that spelled their patterns out** (`b869af1` first scanner; `4153762` character-class version): home-path, token and supplier pattern strings, and strings from which this machine's user and host names can be recovered (local identifiers). Both are replaced at HEAD by a scanner that stores nothing local.
- **Earlier HISTORY.md** (`05cb3d5`): the private project's name, a summary file name and project metrics, which no pattern can detect, plus local-identifier hits for the private words. Redacted at HEAD by the commit `Review A10 ...`; the old text remains in that commit.
- **Example's first KiCad files** (`53ca2ae`): a manufacturer datasheet link and standards-document links that KiCad copies from its stock libraries (links, not copies of documents); removed at HEAD earlier by `Example: remove datasheet links ...`.
- **Wording in earlier documents and messages** (`ae21056`, `813bea8`, `b869af1` message): ordinary words that match the project-private-notes patterns (a cost word, the word for the maintainer in a code comment and a commit message).
- **Commits from this review pass** (`21aa3b2` the new scanner test with literal fixture strings, later made fragment-built; `9b0504b` a commit message and a test comment using the word for the maintainer; `c78cf83` the KiCad licence link): fixture strings, wording, and an intended link. The fixtures were reassembled from fragments at HEAD in the following commit.
- **Unreachable objects**: 3 commits and 4 trees left behind by a dropped local stash during this work; 0 hits. They are local only (they would not be pushed) and disappear with `git gc --prune=now`, which was not run.

**HEAD is clean; the history is unchanged by the re-review pass (the hit counts are the same as before it; the new commits add none).** **Decision for the maintainer:** the history contains the categories above, chiefly the early scanner versions, the first HISTORY.md and the example's library links. Publishing from a fresh squashed history would remove all of them; this was not done because the work instructions forbid rewriting history.

### Other checks of the tree

- No KiCad library files (`.kicad_sym`, `.kicad_mod`, `.pretty`), datasheet documents, SPICE libraries or archives are tracked. The example schematic and board embed only symbol / footprint data that KiCad itself writes into project files; `NOTICE` states this and links the KiCad libraries licence and its exception.
- Example files contain no absolute paths (enforced by `tests/test_example.py`, which now recognises more path forms); the default `kicad-cli` install location in `regenerate.sh` is a generic application path.
- Licence: MIT (`LICENSE`, `pyproject.toml`, `NOTICE`); the only runtime dependency is PyYAML (MIT; not bundled).
- The parser in `src/circuitverify/sexp.py` was adapted from the author's earlier private project; `docs/HISTORY.md` quotes only the aggregate 124 / 127 result, the three named capacitor-rating mutants and the summary's hash. Rights to the adapted parser and clearance to publish the history details remain for the maintainer to confirm.

## Functional checks

See [TEST_RESULTS.md](TEST_RESULTS.md): fresh-environment installs and the full suite (347 / 349 passed, 1 skipped; see TEST_RESULTS) on Python 3.12, 3.13 and 3.14 at 0.1.0 (3.10 and 3.11 at the earlier suite only); quick-start commands from the installed console script; wheel and sdist contents (and the `MANIFEST.in` fix); `regenerate.sh` with `kicad-cli` 10.0.8. `.github/workflows/test.yml` is written but has not been run on GitHub.
