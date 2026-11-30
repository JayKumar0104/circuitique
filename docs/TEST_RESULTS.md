# Test results

Results of running the test suite and the mutation test on the bundled example. They describe the tool exercised on synthetic fixtures, bounded property-based tests and one small example design; they say nothing about any hardware. The suite was extended after the independent review of 2026-11-28 (commits beginning "Review"), its targeted re-review (commits beginning "Re-review"), the first v0.1.0 defect-class pass (commits beginning "Class 1"–"Class 8" and "Tests"), the Codex review 3 defect-class pass (commits beginning "Review 3:"), the Codex review 4 defect-class pass (commits beginning "Review 4:"), and the Codex review 5 defect-class pass (commits beginning "Review 5:").

- Date: 2026-11-29 (local time)
- Package version: **0.1.0**.
- Platform: macOS (arm64).
- Python versions **actually run** (editable install `pip install -e ".[dev]"` in each local venv; full suite run on all three):
  - **Python 3.10.22** (`.venv-py310/`): **815 passed, 1 skipped** (816 collected)
  - **Python 3.11.18** (`.venv-py311/`): **815 passed, 1 skipped** (816 collected)
  - **Python 3.13.9** (`.venv-neon/`): **815 passed, 1 skipped** (816 collected)
  - Python 3.12 and 3.14 were not run on this pass, and the GitHub Actions workflow has **not been run** on GitHub.

## Unit, end-to-end and property-based tests

`pytest -q` across Python 3.10.22, 3.11.18, and 3.13.9: **815 passed, 1 skipped** on every version (816 collected; the skipped test needs `CIRCUITVERIFY_TEST_KICAD=1` and `kicad-cli` on `PATH`, which was not installed on `PATH` for this run; the committed example netlist is unchanged from its KiCad 10.0.8 export). History: 152 passed before the first review, 299 after its fixes, 349 after the re-review fixes, 539 after the first defect-class pass, 612 after the Review 3 pass, 750 after the Review 4 pass, 815 after the Review 5 pass.

| File | Tests | Covers |
|---|---:|---|
| `tests/test_sexp.py` | 33 | s-expression parser: nesting, depth cap (256), quoting, adjacent quote/atom rejection, KiCad escapes (`\a \b \f \n \r \t \v \\ \" \xHH`, octal `<= 0o377`), strict rejection of invalid escapes (`\q`, `\uD800`, `\8`, `\9`) and lone UTF-16 surrogates |
| `tests/test_netlist.py` | 70 | netlist loader: names, idempotent `norm_net`, quoting, unconnected nets, exact case-sensitive allow-list validation across every netlist section (`export`, `design`, `components`, `comp`, `libsource`, `fields`, `property`, `groups`, `variants`, `libparts`, `libpart`, `pins`, `pin`, `libraries`, `library`, `nets`, `net`, `node`), parsing and duplicate rejection for `libparts`/`libraries` and node `pinfunction`/`pintype`, undeclared references, duplicate names and codes (`"1"` vs `"01"`), `A` versus `/A`, `sheet/A` versus `/sheet/A`, `unconnected-*` versus `/unconnected-*`, oversized codes |
| `tests/test_pcb.py` | 107 | board reader: KiCad 10 and legacy pad net forms, exact case-sensitive allow-list validation at board root (accepting known KiCad 6–10 metadata records while rejecting unknown names, quoted keywords, and case variants such as `Footprint`/`FOOTPRINT`/`Net`), footprint and pad levels, legacy `(module ...)` footprints, incomplete pads such as `(pad "2")`, unnumbered pads carrying a net, footprint `(descr ...)` and `(tags ...)` parsing/validation, net table cross-check, legacy net tables declaring `A` and `/A` even when unused, legacy pads without a table, token types, quoted `fp_text "reference"` and malformed/disagreeing `property`/`fp_text` records, oversize numbers, the example board |
| `tests/test_spec.py` | 141 | specification loader: string-scalar YAML loader preserving written meaning for ratios (`1:10`, `1:20.5`), leading zeros (`010`, `007`), hex/binary text (`0x10`, `0b10`), `1_000`, YAML 1.1 boolean-looking text (`yes`/`no`/`on`/`off`) and date-looking text; bounded YAML nesting depth (32 levels including resolved alias chains), cyclic alias and exponential expansion rejection, deep sequences/mappings/alias chains/merge keys across every spec section, non-recursive error formatting and CLI `RecursionError` safety net (verified on 3.10, 3.11, and 3.13); validation errors, falsy non-mapping types, duplicate YAML keys, key collisions, option types, lone UTF-16 surrogate and invalid escape rejection, out-of-range plain scientific notation (`1.0e-400`, `1.0e+9999`), explicit YAML tag rejection, oversized numeric literals, optional `polarized`/`polarised` and `symmetric` boolean validation |
| `tests/test_values.py` | 112 | unified exact-Decimal value normaliser under an explicit 100-digit Decimal context, R/k/M/G ohm infix and p/n/u capacitor infix semantics, scientific notation (`4.7e+3`, `1.0e-6`), exact-text fallback for non-quantities (ratios, multi-digit leading zeros `010`/`007`/`04k7`, hex/binary, absurd magnitudes/exponents), explicit unit agreement, underflow rejection |
| `tests/test_provenance.py` | 6 | SHA-256 known answer, manifest fields (including `python_version`), single read on duplicate paths, time, robust `kicad-cli` version probe (raw bytes with `errors="replace"`, non-zero exit, empty output, timeout, and `OSError` returning `"unknown"`) |
| `tests/test_check.py` | 48 | one known-answer test per finding kind, negative cases, shared `unconnected-*` shorts on netlist and board (including legacy boards and cross-footprint shorts), net identity, singleton merges, footprint / `ignore_parts` exemptions |
| `tests/test_mutate.py` | 196 | every operator's exact model change, post-generation effective-connectivity verification for all 14 operators, shared `unconnected-*` preservation (`pin_open`, `pin_moved`, `net_split`, `part_removed`) and divergent board-mutant invalidation, text-vs-JSON consistency for applied/not-applied invalid and equivalent mutants, near-limit 64-character and boundary-magnitude value mutations, consistent positive-evidence equivalence (stock `Device:R`/`C`/`L`/`FerriteBead` allow-list + stock KiCad `libraries` URI + matching consistent `libparts` description/pins/types + node `pinfunction`/`pintype`, or spec `symmetric: true`, rejecting project-local libraries, missing/contradictory `libparts`, polarised pin names/descriptions/footprints), `--compare-net-names` net-name-swap guard, solar-cell/unknown-symbol/polarised genuine classification, full-model re-parsing, golden mutant lists |
| `tests/test_cli.py` | 58 | exit codes 0 / 1 / 2, argument domains, exact threshold, single read of each input on `check` and `mutate`, output-over-input refusal through symlinks/hardlinks/relative paths, non-UTF-8 `kicad-cli` shim safety, lone YAML surrogates and invalid KiCad escapes exiting 2 cleanly, ASCII stdout `backslashreplace` encoding safety, `SOURCE_DATE_EPOCH` |
| `tests/test_example.py` | 8 | `check` on the example, files match `manifest.json`, no absolute paths, a wrong spec is caught, exact example scores, optional KiCad regeneration |
| `tests/test_release_scan.py` | 25 | the release scan: exact configurable co-author exemptions, per-commit and tag-only tree path scanning (annotated tags pointing to trees/blobs, lightweight tags pointing to trees/blobs, nested tags to trees, duplicate/renamed blob paths and renamed directories), git notes, non-HEAD branches, binary blobs, adversarial `@@DIFF`/`@@MSG` commit messages, local identifiers, accepted addresses |
| `tests/test_properties.py` | 12 | bounded deterministic Hypothesis property tests (`derandomize=True`, `database=None`): s-expression round-trips, junk, truncation and nesting depth; value normaliser round-trips, RKM infix, unit-mismatch and near-64-char limit mutation invariants; full-model `Design`/`Board` (including Value, Description, `descr`, `tags`) mutation re-parsing and operator invariants |

Test counts measure how many behaviours have an assertion, not how correct the software is. The parser and reader tests use synthetic KiCad-style text for KiCad 8 / 9 forms, not real files.

## Mutation test on the example (`examples/opamp_buffer`)

> **Independence disclosure.** The example's description, specification, schematic and board were produced in one AI-assisted session by the same author. The specification is therefore not independent of the design in the sense this tool requires; the numbers below show that the mechanics work, not that an independent specification would score this well.

Command: `circuitverify mutate examples/opamp_buffer/spec.yaml examples/opamp_buffer/opamp_buffer.net --pcb examples/opamp_buffer/opamp_buffer.kicad_pcb --seed 0` (default cap of 60 mutants per operator; no operator reached the cap).

Every mutant is verified post-generation against effective connectivity and normaliser limits before classification: **equivalent** = ONLY a `pin_swap` (or `pad_swap`) of a two-terminal part where ALL available evidence consistently identifies it as symmetric and non-polar (a stock allow-list symbol `Device:R`/`C`/`L`/`FerriteBead` and `_Small`/`_US` variants mapped to a stock KiCad library URI in `(libraries ...)` with a consistent matching `(libparts ...)` entry, or spec `symmetric: true`, with no conflicting polarity/asymmetry evidence in `libsource`, `libparts`, `libraries`, node `pinfunction`/`pintype`, footprints, values, descriptions, board `descr`/`tags` or spec, and no change to compared properties such as net names when `--compare-net-names` is on); **invalid** = left the model unchanged, exceeded normaliser limits, or diverged from the operator's stated change; **genuine** = everything else (project-local libraries, missing/contradictory `libparts` data, unknown symbols, solar cells, diodes, polarised parts, multi-pin parts, swaps changing compared net names). Only genuine mutants are in the score. Equivalent mutants are reported in two lists (not flagged / flagged by pin-specific checks, the latter being false alarms, not detections). Rule: [METHODOLOGY.md](METHODOLOGY.md).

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

- **Equivalent mutants (16, all in the "flagged by pin-specific checks" list, none in "not flagged"):** `pin_swap-001..004, 009..012` (the two pins of C1–C4 and R1–R4) and `pad_swap-001..004, 009..012` (the two pads of the same parts). All four capacitors carry `Device:C` and all four resistors carry `Device:R` in the netlist, with `(libraries ...)` mapping `Device` to `${KICAD10_SYMBOL_DIR}/Device.kicad_sym`, matching `(libparts ...)` entries with `"Unpolarized capacitor"` / `"Resistor"` descriptions and two unnamed `passive` pins each, non-polarised `C_0603`/`C_0805`/`R_0603` footprints, empty board `Description` properties with no `descr` or `tags`, and `compare_net_names` off.
- **Trivially detected:** all 7 `part_added` mutants are detected by the new reference designator alone (`extra_part`); the bridging connection they add is not examined. With only two nets the generator can produce both orientations of one bridge (a documented counting quirk; this example has seven nets).
- **Genuine undetected, named:** `value_changed-005` (J1 `Conn_01x03` to `Conn_01x0`) and `value_changed-006` (J2 `Conn_01x02` to `Conn_01x0`). The specification states no value for the connectors (their value text is just the symbol name), so a change to it is outside what the specification claims: a gap in the specification, correctly reported.
- Targets are a seeded **sample**, not an enumeration of all faults; the generator is version-independent (golden hashes of the mutant lists for seeds 0 and 1 are tested).
- The score is not a measure of the example circuit's correctness, and no rating, parametric or behavioural fault is in the operator set.

## Not covered

KiCad 8 / 9 real files; hierarchical sheets; buses; large designs (performance not measured beyond the 11-part example); Python versions other than 3.10.22, 3.11.18, and 3.13.9 on this final pass (e.g. 3.12, 3.14); Windows; hosted CI.
