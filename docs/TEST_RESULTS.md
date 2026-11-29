# Test results

Results of running the test suite and the mutation test on the bundled example. They describe the tool exercised on synthetic fixtures and one small example design; they say nothing about any hardware. The suite was extended after the independent review of 2026-11-28 (commits beginning "Review"); each review finding has regression tests that failed before its fix.

- Date: 2026-11-28 (local time)
- Code state tested: commit `6602181` (documentation-only commits follow it)
- Platform: macOS, KiCad 10.0.8 installed (used to create the example and in the optional regeneration test)
- Python versions **actually tested** (a fresh virtual environment each, `pip install ".[dev]"` from a clean clone, then the full suite against the *installed* package): **3.10.22, 3.11.18, 3.12.14, 3.13.9, 3.14.7**, all `299 passed, 1 skipped`. Python 3.9.6 was tried and `pip` refuses the install (`requires-python >= 3.10`). The GitHub Actions workflow lists 3.10-3.13 but has **not been run** anywhere.

## Unit and end-to-end tests

`python -m pytest -q`: **299 passed, 1 skipped** (the skipped test needs `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`; with it set, **300 passed**: the committed netlist is reproduced byte for byte by `regenerate.sh` with KiCad 10.0.8). Before the review: 152 passed, 1 skipped.

| File | Tests | Covers |
|---|---|---|
| `tests/test_sexp.py` | 17 | s-expression parser: nesting, quoting, KiCad escapes (`\n \r \t \\ \" \xHH`, octal); malformed input raises `ParseError` |
| `tests/test_netlist.py` | 22 | netlist loader: names, quoting, unconnected nets, malformed / repeated records, undeclared references, duplicate names and codes, `A` versus `/A` |
| `tests/test_pcb.py` | 25 | board reader: KiCad 10 and legacy pad net forms, net table cross-check, token types, malformed records, the example board |
| `tests/test_spec.py` | 38 | specification loader: validation errors, duplicate YAML keys, key collisions, option types |
| `tests/test_values.py` | 34 | tolerant value comparison, unit agreement, absurd numbers |
| `tests/test_provenance.py` | 4 | SHA-256 known answer, manifest fields, time, `kicad-cli` detection |
| `tests/test_check.py` | 39 | one known-answer test per finding kind, negative cases, net identity, singleton merges, footprint / `ignore_parts` exemptions |
| `tests/test_mutate.py` | 57 | every operator's exact model change, fresh names, board pads, classification (genuine / equivalent / invalid), the generator's known answers and golden mutant lists |
| `tests/test_cli.py` | 49 | exit codes 0 / 1 / 2, argument domains, exact threshold, single read of each input, output-over-input refusal, `SOURCE_DATE_EPOCH` |
| `tests/test_example.py` | 8 | `check` on the example, files match `manifest.json`, no absolute paths, a wrong spec is caught, exact example scores, optional KiCad regeneration |
| `tests/test_release_scan.py` | 7 | the release scan: trailers, history including its own, local identifiers, accepted addresses |

Test counts measure how many behaviours have an assertion, not how correct the software is. The parser and reader tests use synthetic KiCad-style text for KiCad 8 / 9 forms, not real files.

## Packaging checks (clean clone, scratch directory)

- `pip install .` into fresh virtual environments for Python 3.10, 3.11, 3.12, 3.13 and 3.14 succeeded; `circuitverify --version` ran from an unrelated directory and imported the installed copy from `site-packages`.
- The three README quick-start commands ran from an installed Python 3.13 on a copy of the example: `check` exit 0 (PASS), `mutate` 233 / 235, `hash -o identity.json` wrote the manifest; `check --json spec.yaml` (an output equal to an input) exited 2 without touching the file.
- `python -m build`: the wheel holds the 14 `circuitverify/` modules plus licence files; the first sdist lacked `examples/`, `docs/`, `tools/` and `tests/helpers.py` (fixed by `MANIFEST.in`); the corrected sdist installed with the `dev` extra in a fresh Python 3.11 environment and the full suite passed there (`299 passed, 1 skipped`).
- `regenerate.sh` with `kicad-cli` 10.0.8 reproduced `opamp_buffer.net` byte for byte (SHA-256 `b8b6ec76...71d9`). ERC / DRC of the example were run earlier (see the example's `DESCRIPTION.md`).

## Mutation test on the example (`examples/opamp_buffer`)

> **Independence disclosure.** The example's description, specification, schematic and board were produced in one AI-assisted session by the same author. The specification is therefore not independent of the design in the sense this tool requires; the numbers below show that the mechanics work, not that an independent specification would score this well.

Command: `circuitverify mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0` (default cap of 60 mutants per operator; no operator reached the cap).

Mutants are classified **genuine** (a real fault the specification could notice), **equivalent** (changes nothing the specification can express) or **invalid** (changed nothing). Only genuine mutants are in the score.

| Operator | Genuine | Detected | Undetected | Equivalent |
|---|---:|---:|---:|---:|
| pin_swap | 13 | 13 | 0 | 8 |
| pin_moved | 26 | 26 | 0 | 0 |
| pin_open | 26 | 26 | 0 | 0 |
| nets_merged | 21 | 21 | 0 | 0 |
| net_split | 7 | 7 | 0 | 0 |
| value_changed | 11 | 9 | 2 | 0 |
| footprint_changed | 11 | 11 | 0 | 0 |
| part_removed | 11 | 11 | 0 | 0 |
| part_added | 7 | 7 | 0 | 0 |
| pad_net_changed | 26 | 26 | 0 | 0 |
| pad_net_cleared | 26 | 26 | 0 | 0 |
| pad_swap | 13 | 13 | 0 | 8 |
| board_footprint_removed | 11 | 11 | 0 | 0 |
| pad_removed | 26 | 26 | 0 | 0 |
| **Total** | **235** | **233** | **2** | **16** |

**Meaningful score: 233 / 235 genuine mutants detected (99.1 %).** Invalid mutants: 0. All 251 generated mutants: 249 flagged by the checks (the 16 equivalent ones are all flagged only because the specification is pin-specific; they are not counted as detections). Netlist operators only (no `--pcb`): 131 / 133 genuine, 8 equivalent, 141 generated. With a copy of the specification that lists no values or footprints (netlist only): 111 / 133 genuine, all 11 `value_changed` and all 11 `footprint_changed` mutants undetected.

Limits of this score, stated with it:

- **Equivalent mutants (16, listed by name in every report):** `pin_swap-001..004, 009..012` (the two pins of C1-C4 and R1-R4) and `pad_swap-001..004, 009..012` (the two pads of the same parts). A specification cannot know which end of a resistor or capacitor is which. The classification assumes non-polarised parts (a polarised capacitor swap would be genuine; none is in this design).
- **Trivially detected:** all 7 `part_added` mutants are detected by the new reference designator alone (`extra_part`); the bridging connection they add is not examined.
- **Genuine undetected, named:** `value_changed-005` (J1 `Conn_01x03` to `Conn_01x0`) and `value_changed-006` (J2 `Conn_01x02` to `Conn_01x0`). The specification states no value for the connectors (their value text is just the symbol name), so a change to it is outside what the specification claims: a gap in the specification, correctly reported.
- Targets are a seeded **sample**, not an enumeration of all faults; the generator is version-independent (golden hashes of the mutant lists for seeds 0 and 1 are tested on every Python version above).
- The score is not a measure of the example circuit's correctness, and no rating, parametric or behavioural fault is in the operator set. Before the review the same run was reported as 249 / 251 (99.2 %), which counted the 16 equivalent mutants as detections and used a different (Python-version dependent) sampler.

## Not covered

KiCad 8 / 9 real files; hierarchical sheets; buses; large designs (performance not measured beyond the 11-part example); Windows; hosted CI.
