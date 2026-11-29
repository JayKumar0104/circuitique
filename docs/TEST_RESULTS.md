# Test results

Results of running the test suite and the mutation test on the bundled example. They describe the tool exercised on synthetic fixtures, bounded property-based tests and one small example design; they say nothing about any hardware. The suite was extended after the independent review of 2026-11-28 (commits beginning "Review"), its targeted re-review (commits beginning "Re-review"), the first v0.1.0 defect-class pass (commits beginning "Class 1"–"Class 8" and "Tests"), and the Codex review 3 defect-class pass (commits beginning "Review 3:").

- Date: 2026-11-29 (local time)
- Package version: **0.1.0**.
- Platform: macOS (arm64).
- Python version **actually run**: **Python 3.13.9 only** (editable install `pip install -e ".[dev]"` into `.venv-neon/`, `circuitverify --version` printing `circuitverify 0.1.0`, full suite `612 passed, 1 skipped`). No other Python versions were run for this pass, and the GitHub Actions workflow (listing 3.10–3.13) has **not been run** anywhere.

## Unit, end-to-end and property-based tests

`.venv-neon/bin/pytest -q`: **612 passed, 1 skipped** (613 collected; the skipped test needs `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli` on `PATH`, which was not installed on `PATH` for this run; the committed example netlist is unchanged from its KiCad 10.0.8 export). History: 152 passed before the first review, 299 after its fixes, 349 after the re-review fixes, 539 after the first defect-class pass, 612 after the Review 3 pass.

| File | Tests | Covers |
|---|---:|---|
| `tests/test_sexp.py` | 24 | s-expression parser: nesting, depth cap (256), quoting, adjacent quote/atom rejection, KiCad escapes (`\n \r \t \\ \" \xHH`, octal `<= 0o377`); malformed input raises `ParseError` |
| `tests/test_netlist.py` | 41 | netlist loader: names, idempotent `norm_net`, quoting, unconnected nets, malformed / repeated / unexpected records, undeclared references, duplicate names and codes (`"1"` vs `"01"`), `A` versus `/A`, `sheet/A` versus `/sheet/A`, and `unconnected-*` versus `/unconnected-*`, oversized codes |
| `tests/test_pcb.py` | 80 | board reader: KiCad 10 and legacy pad net forms, pad header (`NUMBER TYPE SHAPE`) and sub-record validation rejecting incomplete pads such as `(pad "2")`, footprint `(descr ...)` and `(tags ...)` parsing/validation, net table cross-check, legacy net tables declaring `A` and `/A` even when unused, legacy pads without a table, token types, quoted `fp_text "reference"` and malformed/disagreeing `property`/`fp_text` records, oversize numbers, the example board |
| `tests/test_spec.py` | 90 | specification loader: validation errors, falsy non-mapping types (`parts: {R1: []}`, `options: false`), duplicate YAML keys, merge keys, key collisions, option types, exact-Decimal bare float parsing and out-of-range exponent rejection (`1.0e-400`, `1.0e+9999`), explicit YAML tag rejection (`!!bool`, `!!int ""`, `!!float ""`, `!!timestamp`, etc.), oversized 4,301-digit YAML/Python integers, optional `polarized`/`polarised` boolean validation |
| `tests/test_values.py` | 98 | unified exact-Decimal value normaliser under an explicit 100-digit Decimal context (distinguishing values beyond 28 digits regardless of caller context), R/k/M/G ohm infix and p/n/u capacitor infix semantics, explicit unit agreement, underflow and absurd-magnitude rejection |
| `tests/test_provenance.py` | 6 | SHA-256 known answer, manifest fields (including `python_version`), single read on duplicate paths, time, robust `kicad-cli` version probe (raw bytes with `errors="replace"`, non-zero exit, empty output, timeout, and `OSError` returning `"unknown"`) |
| `tests/test_check.py` | 48 | one known-answer test per finding kind, negative cases, shared `unconnected-*` shorts on netlist and board (including legacy boards and cross-footprint shorts), net identity, singleton merges, footprint / `ignore_parts` exemptions |
| `tests/test_mutate.py` | 130 | every operator's exact model change, full-model re-parsing of all 14 operators' outputs, fresh names, board pads, electrical equivalence and multi-source polarity classification (netlist footprint/value/description/`libsource` including stock diode/LED/polarised symbols regardless of reference prefix; board footprint/Value/Description/`descr`/`tags`; spec polarity/footprint/value; conflicting/missing evidence -> genuine), `value_changed` unit preservation (`0R` -> `10R`, `4k7` -> `47kΩ`), golden mutant lists |
| `tests/test_cli.py` | 55 | exit codes 0 / 1 / 2, argument domains (including oversized `--seed` and `--max-per-operator`), exact threshold, single read of each input on `check` and `mutate`, output-over-input refusal through symlinks/hardlinks/relative paths, non-UTF-8 `kicad-cli` shim safety across `hash`/`check`/`mutate`, `SOURCE_DATE_EPOCH` |
| `tests/test_example.py` | 8 | `check` on the example, files match `manifest.json`, no absolute paths, a wrong spec is caught, exact example scores, optional KiCad regeneration |
| `tests/test_release_scan.py` | 22 | the release scan: exact configurable co-author exemptions (`--allow-coauthor`, `--no-default-coauthors`, rejecting arbitrary model names), per-commit tree path scanning catching renamed/duplicated blobs and renamed directories, history including its own, annotated and nested tag objects, git notes, non-HEAD branches, binary blobs, adversarial `@@DIFF`/`@@MSG` commit messages, local identifiers, accepted addresses |
| `tests/test_properties.py` | 11 | bounded deterministic Hypothesis property tests (`derandomize=True`, `database=None`): s-expression round-trips, junk, truncation and nesting depth; value normaliser round-trips, RKM infix and unit-mismatch invariants; full-model `Design`/`Board` (including Value, Description, `descr`, `tags`) mutation re-parsing and operator invariants |

Test counts measure how many behaviours have an assertion, not how correct the software is. The parser and reader tests use synthetic KiCad-style text for KiCad 8 / 9 forms, not real files.

## Mutation test on the example (`examples/opamp_buffer`)

> **Independence disclosure.** The example's description, specification, schematic and board were produced in one AI-assisted session by the same author. The specification is therefore not independent of the design in the sense this tool requires; the numbers below show that the mechanics work, not that an independent specification would score this well.

Command: `circuitverify mutate examples/opamp_buffer/spec.yaml examples/opamp_buffer/opamp_buffer.net --pcb examples/opamp_buffer/opamp_buffer.kicad_pcb --seed 0` (default cap of 60 mutants per operator; no operator reached the cap).

Mutants are classified electrically, independent of any check: **equivalent** = ONLY the swap of the two pins (or pads) of a non-polarised two-terminal R / C / L / FB part; **invalid** = changed nothing; **genuine** = everything else, including partition-preserving swaps on multi-pin or polarised parts, and any capacitor whose polarity evidence conflicts or is missing. Polarity is decided specifically from netlist footprint/value/description/`libsource` (`lib` and `part`, including stock diode, LED and polarised symbols regardless of reference prefix), board footprint/`Value`/`Description`/`descr`/`tags`, and spec `polarized`/`polarised`/footprint/value. Only genuine mutants are in the score. Equivalent mutants are reported in two lists (not flagged / flagged by pin-specific checks, the latter being false alarms, not detections). Rule: [METHODOLOGY.md](METHODOLOGY.md).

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

- **Equivalent mutants (16, all in the "flagged by pin-specific checks" list, none in "not flagged"):** `pin_swap-001..004, 009..012` (the two pins of C1–C4 and R1–R4) and `pad_swap-001..004, 009..012` (the two pads of the same parts). All four capacitors carry non-polarised SMD footprints (`C_0603`/`C_0805`) on both netlist and board, and `"Unpolarized capacitor"` descriptions (plus `Device:C` symbols) in the netlist (their board `Description` properties are empty, with no `descr` or `tags`), with no conflicting polarity evidence.
- **Trivially detected:** all 7 `part_added` mutants are detected by the new reference designator alone (`extra_part`); the bridging connection they add is not examined. With only two nets the generator can produce both orientations of one bridge (a documented counting quirk; this example has seven nets).
- **Genuine undetected, named:** `value_changed-005` (J1 `Conn_01x03` to `Conn_01x0`) and `value_changed-006` (J2 `Conn_01x02` to `Conn_01x0`). The specification states no value for the connectors (their value text is just the symbol name), so a change to it is outside what the specification claims: a gap in the specification, correctly reported.
- Targets are a seeded **sample**, not an enumeration of all faults; the generator is version-independent (golden hashes of the mutant lists for seeds 0 and 1 are tested).
- The score is not a measure of the example circuit's correctness, and no rating, parametric or behavioural fault is in the operator set.

## Not covered

KiCad 8 / 9 real files; hierarchical sheets; buses; large designs (performance not measured beyond the 11-part example); Python versions other than 3.13.9 on this final pass; Windows; hosted CI.
