# Test results

Results of running the test suite and the mutation test on the bundled example. They describe the tool exercised on synthetic fixtures and one small example design; they say nothing about any hardware.

- Date: 2026-11-28 (local time)
- Commit: `7353e4a` (the working tree equals this commit when the numbers below were taken; this document and the release-check document were added afterwards)
- Platform: macOS, KiCad 10.0.8 installed (used only to create the example and in the optional regeneration test)
- Python: 3.13 and 3.12 (both ran the full suite). Python 3.10 and 3.11 are **not** tested here; the CI workflow is written for 3.10-3.13 but has not been run.

## Unit and end-to-end tests

`python -m pytest -q`: **152 passed, 1 skipped** (the skipped test needs `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli`; with it set, **153 passed**: the committed netlist is reproduced byte for byte by `regenerate.sh`).

| File | Tests | Covers |
|---|---|---|
| `tests/test_sexp.py` | 9 | s-expression parser: nesting, quoting, escapes; unbalanced / unterminated / empty / trailing input raise `ParseError` |
| `tests/test_netlist.py` | 10 | netlist loader: names, quoting, unconnected nets, duplicates, malformed and missing files, the example netlist |
| `tests/test_pcb.py` | 6 | board reader: KiCad 10 and legacy pad net forms, number-only nets, repeated pad numbers, errors, the example board |
| `tests/test_spec.py` | 18 | specification loader and its validation errors |
| `tests/test_values.py` | 21 | tolerant value comparison |
| `tests/test_provenance.py` | 4 | SHA-256 known answer, manifest fields, time, `kicad-cli` detection |
| `tests/test_check.py` | 28 | one known-answer test per finding kind (every kind in `check.KINDS` appears), plus negative cases |
| `tests/test_mutate.py` | 29 | one known-answer test per mutation operator (all 14), determinism and seeding, baseline abort, a weak-spec experiment |
| `tests/test_cli.py` | 22 | exit codes 0 / 1 / 2, JSON reports, usage errors, missing / malformed / binary inputs, `hash`, `mutate` options |
| `tests/test_example.py` | 6 | end-to-end `check` on the example, example files match `manifest.json`, no absolute paths in example files, a wrong spec is caught, optional KiCad regeneration |

Test counts measure how many behaviours have an assertion, not how correct the software is. The parser and reader tests use synthetic KiCad-style text for KiCad 8 / 9 forms, not real files.

## Mutation test on the example (`examples/opamp_buffer`)

Command: `circuitverify mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0` (default 60 mutants per operator cap; no operator reached the cap).

| Operator | Mutants | Detected | Undetected |
|---|---:|---:|---:|
| pin_swap | 21 | 21 | 0 |
| pin_moved | 26 | 26 | 0 |
| pin_open | 26 | 26 | 0 |
| nets_merged | 21 | 21 | 0 |
| net_split | 7 | 7 | 0 |
| value_changed | 11 | 9 | 2 |
| footprint_changed | 11 | 11 | 0 |
| part_removed | 11 | 11 | 0 |
| part_added | 7 | 7 | 0 |
| pad_net_changed | 26 | 26 | 0 |
| pad_net_cleared | 26 | 26 | 0 |
| pad_swap | 21 | 21 | 0 |
| board_footprint_removed | 11 | 11 | 0 |
| pad_removed | 26 | 26 | 0 |
| **Total** | **251** | **249** | **2** |

Score: **249 / 251 (99.2 %)** for this operator set, this specification and this design. Without `--pcb` (netlist operators only): 139 / 141 (98.6 %).

Undetected mutants, both explained:

- `value_changed-005`: value of connector J1 changed (`Conn_01x03` to `Conn_01x0`).
- `value_changed-006`: value of connector J2 changed.

Cause: the specification states **no value** for J1 and J2 (their value text is just the symbol name; the circuit description deliberately leaves it open), so a change to it is outside what the specification claims. This is a gap in the specification, correctly reported, not in the netlist.

### What the score does and does not show

- It shows that, for these single faults, the checks notice them whenever the specification says something about the faulted item.
- 21 of the 251 mutants are pin swaps, of which the ones on two-terminal resistors and capacitors are electrically equivalent; they count as detected because the specification is pin-specific (see [METHODOLOGY.md](METHODOLOGY.md)).
- A weaker specification scores lower, as it should. With the same example and a copy of the spec that lists no values or footprints, `mutate` (netlist operators, no `--pcb`) detects 119 / 141 (84.4 %): all 11 `value_changed` and all 11 `footprint_changed` mutants go undetected, the connectivity operators are unaffected.
- The score is not a measure of the example circuit's correctness, and no rating, parametric or behavioural fault is in the operator set.

## Not covered

KiCad 8 / 9 real files; hierarchical sheets; buses; large designs (performance not measured beyond the 11-part example); Windows; Python 3.10 and 3.11.
