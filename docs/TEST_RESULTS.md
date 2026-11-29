# Test results

Results of running the test suite and the mutation test on the bundled example. They describe the tool exercised on synthetic fixtures and one small example design; they say nothing about any hardware. The suite was extended after the independent review of 2026-11-28 (commits beginning "Review") and again after its targeted re-review (commits beginning "Re-review"); each finding has regression tests.

- Date: 2026-11-28 (local time)
- Package version: **0.1.0**. Code state tested: the commit `Re-review A9: classify equivalence electrically, not by detection` (documentation-only commits may follow it)
- Platform: macOS, KiCad 10.0.8 installed (used to create the example and in the optional regeneration test)
- Python versions **actually tested at 0.1.0** (a fresh virtual environment each, `pip install ".[dev]"` from a clean local clone, `circuitverify --version` printing `circuitverify 0.1.0`, then the full suite): **3.12.14, 3.13.9, 3.14.7**, all `347 passed, 1 skipped` at commit `5dc39f3` (before the last classification change); the final 349-test suite was run on Python 3.13.9 only. Python 3.10 and 3.11 were not available for this last run; they passed the previous suite (`299 passed, 1 skipped`, 3.10.22 and 3.11.18, before the re-review fixes) and have **not** been re-run at 0.1.0. The GitHub Actions workflow lists 3.10-3.13 but has **not been run** anywhere.

## Unit and end-to-end tests

`python -m pytest -q`: **349 passed, 1 skipped** (the skipped test needs `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`; it was run at the previous commit set and reproduced the committed netlist byte for byte with KiCad 10.0.8, and has not been re-run since the version bump, which does not touch the netlist). History: 152 passed before the first review, 299 after its fixes, 347 after the re-review fixes.

| File | Tests | Covers |
|---|---|---|
| `tests/test_sexp.py` | 17 | s-expression parser: nesting, quoting, KiCad escapes (`\n \r \t \\ \" \xHH`, octal); malformed input raises `ParseError` |
| `tests/test_netlist.py` | 22 | netlist loader: names, quoting, unconnected nets, malformed / repeated records, undeclared references, duplicate names and codes, `A` versus `/A` |
| `tests/test_pcb.py` | 40 | board reader: KiCad 10 and legacy pad net forms, net table cross-check, legacy pads without a table, token types, malformed and disagreeing reference records, oversize numbers, `A` versus `/A` board names, the example board |
| `tests/test_spec.py` | 41 | specification loader: validation errors, duplicate YAML keys, merge keys, key collisions, option types |
| `tests/test_values.py` | 46 | tolerant value comparison, unit agreement (including R / k / M infix codes), absurd numbers |
| `tests/test_provenance.py` | 4 | SHA-256 known answer, manifest fields, time, `kicad-cli` detection |
| `tests/test_check.py` | 39 | one known-answer test per finding kind, negative cases, net identity, singleton merges, footprint / `ignore_parts` exemptions |
| `tests/test_mutate.py` | 74 | every operator's exact model change, fresh names, board pads, classification (electrical: genuine / equivalent / invalid; flagged and not-flagged equivalents), exact `value_changed` output, the generator's known answers and golden mutant lists |
| `tests/test_cli.py` | 49 | exit codes 0 / 1 / 2, argument domains, exact threshold, single read of each input, output-over-input refusal, `SOURCE_DATE_EPOCH` |
| `tests/test_example.py` | 8 | `check` on the example, files match `manifest.json`, no absolute paths, a wrong spec is caught, exact example scores, optional KiCad regeneration |
| `tests/test_release_scan.py` | 10 | the release scan: trailers, history including its own, annotated tag messages, local identifiers, accepted addresses |

Test counts measure how many behaviours have an assertion, not how correct the software is. The parser and reader tests use synthetic KiCad-style text for KiCad 8 / 9 forms, not real files.

## Packaging checks (clean clone, scratch directory)

- `pip install .` into fresh virtual environments for Python 3.10, 3.11, 3.12, 3.13 and 3.14 succeeded; `circuitverify --version` ran from an unrelated directory and imported the installed copy from `site-packages`.
- The three README quick-start commands ran from an installed Python 3.13 on a copy of the example: `check` exit 0 (PASS), `mutate` 233 / 235 (at the earlier commit set), `hash -o identity.json` wrote the manifest; `check --json spec.yaml` (an output equal to an input) exited 2 without touching the file.
- `python -m build`: the wheel holds the 14 `circuitverify/` modules plus licence files; the first sdist lacked `examples/`, `docs/`, `tools/` and `tests/helpers.py` (fixed by `MANIFEST.in`); the corrected sdist installed with the `dev` extra in a fresh Python 3.11 environment and the full suite passed there (`299 passed, 1 skipped`, at that time).
- `regenerate.sh` with `kicad-cli` 10.0.8 reproduced `opamp_buffer.net` byte for byte (SHA-256 `b8b6ec76...71d9`). ERC / DRC of the example were run earlier (see the example's `DESCRIPTION.md`).

## Mutation test on the example (`examples/opamp_buffer`)

> **Independence disclosure.** The example's description, specification, schematic and board were produced in one AI-assisted session by the same author. The specification is therefore not independent of the design in the sense this tool requires; the numbers below show that the mechanics work, not that an independent specification would score this well.

Command: `circuitverify mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0` (default cap of 60 mutants per operator; no operator reached the cap).

Mutants are classified electrically, independent of any check: **equivalent** = the swap of the two pins (or pads) of a non-polarised two-terminal R / C / L / FB part; **invalid** = changed nothing; **genuine** = everything else, including partition-preserving swaps on multi-pin or polarised parts. Only genuine mutants are in the score. Equivalent mutants are reported in two lists (not flagged / flagged by pin-specific checks, the latter being false alarms, not detections). Rule: [METHODOLOGY.md](METHODOLOGY.md).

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

**Meaningful score: 233 / 235 genuine mutants detected (99.1 %).** Invalid: 0. All 251 generated mutants: 249 flagged by the checks (the 16 equivalent ones are all flagged only because the specification is pin-specific; they are false alarms and are not counted as detections). Netlist operators only (no `--pcb`): 131 / 133 genuine, 8 equivalent, 141 generated. With a copy of the specification that lists no values or footprints (netlist only): 111 / 133 genuine, all 11 `value_changed` and all 11 `footprint_changed` mutants undetected.

Limits of this score, stated with it:

- **Equivalent mutants (16, all in the "flagged by pin-specific checks" list, none in "not flagged"):** `pin_swap-001..004, 009..012` (the two pins of C1-C4 and R1-R4) and `pad_swap-001..004, 009..012` (the two pads of the same parts). A specification cannot know which end of a resistor or capacitor is which. The polarity test is by footprint name only; none of these capacitors is polarised.
- **Trivially detected:** all 7 `part_added` mutants are detected by the new reference designator alone (`extra_part`); the bridging connection they add is not examined. With only two nets the generator can produce both orientations of one bridge (a documented counting quirk; this example has seven nets).
- **Genuine undetected, named:** `value_changed-005` (J1 `Conn_01x03` to `Conn_01x0`) and `value_changed-006` (J2 `Conn_01x02` to `Conn_01x0`). The specification states no value for the connectors (their value text is just the symbol name), so a change to it is outside what the specification claims: a gap in the specification, correctly reported.
- Targets are a seeded **sample**, not an enumeration of all faults; the generator is version-independent (golden hashes of the mutant lists for seeds 0 and 1 are tested on every Python version above).
- The score is not a measure of the example circuit's correctness, and no rating, parametric or behavioural fault is in the operator set. The score is unchanged by the re-review fixes.

## Not covered

KiCad 8 / 9 real files; hierarchical sheets; buses; large designs (performance not measured beyond the 11-part example); Windows; hosted CI.
