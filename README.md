# CircuitVerify

> **Read this first.** CircuitVerify provides **one form** of electrical design verification and **must not be your only verification source**. A passing result does **not** establish electrical functionality, component-rating adequacy, electrical safety, reliability or fabrication readiness. Its correctness depends on the accuracy and independence of the specification you give it. It complements, and does not replace, KiCad ERC / DRC, datasheet analysis, circuit simulation, independent engineering review and physical hardware validation. Mutation coverage applies only to the defined mutation suite and is not a universal defect-detection probability.

CircuitVerify is a small, pure-Python command-line tool for KiCad projects. It compares the connectivity of a design against a short specification that **you write independently of the design**, and it measures how good that comparison is by deliberately injecting faults into the design and counting how many are noticed.

Status: version 0.1 (pre-release, under review, not published). Only the bundled example has been used with it.

## What CircuitVerify does

- **`check`**: compares an independently written YAML specification (parts with optional value and footprint; nets as lists of `REF.PIN`) with a KiCad netlist. It reports missing, extra and moved pins, merged and split nets, missing and extra parts, and value and footprint mismatches. Nets are compared as partitions of pins, so net names are optional (`--compare-net-names` makes them mandatory). With `--pcb` it also compares the net on every numbered pad of a `.kicad_pcb` with the netlist (schematic-to-board pad parity).
- **`mutate`**: injects deterministic single faults (pin swap, pin moved, open pin, merged nets, split net, wrong value, wrong footprint, removed part, added part, and five board operators: pad net changed, pad net cleared, pad swap, footprint removed, pad removed), runs the same checks on each, and reports how many were detected and which were not. It first checks that the unmutated baseline passes. After generating each mutant, its post-mutation effective connectivity (including shared `unconnected-*` handling) and value constraints are verified against the operator's stated defect; any mutant whose effect diverges from its description is classified **invalid** and excluded from the score (with reports stating whether it was applied and evaluated or left unchanged). Each mutant is classified **genuine**, **equivalent**, **ignored** or **invalid**. A `pin_swap` or `pad_swap` is classified **equivalent** ONLY with positive, structured evidence of a symmetric non-polar two-terminal part and nothing against it: an explicit `symmetric: true` in the specification, or ALL of a stock symbol from the allow-list (`Device:R`, `Device:R_Small`, `Device:R_US`, `Device:R_Small_US`, `Device:C`, `Device:C_Small`, `Device:L`, `Device:L_Small`, `Device:FerriteBead`, `Device:FerriteBead_Small`), a stock KiCad library URI in `(libraries ...)`, a matching `(libparts ...)` entry with exactly two unnamed `passive` pins, and every metadata copy the reader collects (netlist component, libpart, board footprint, spec; gathered through one path; some accepted records are not consulted, see *Known limitations* below) consistent with the stock non-polar evidence — identical descriptions in the family's stock vocabulary, stock keywords and footprint filters (`C_*`, not `CP_*`), and identical netlist / field / board footprints in that family's stock non-polar footprint allow-list (such as `Capacitor_SMD:C_0603_1608Metric`), any disagreement between copies being genuine; AND it must not change anything an enabled check compares (for example, net names when `--compare-net-names` is on). Free text (values, every description, keyword, filter, datasheet, field and property copy, footprint and symbol names, board `descr`/`tags`, spec value/footprint) can only defeat equivalence, also against `symmetric: true`: it is split into words (underscores, hyphens, punctuation, camelCase; case-insensitive) and any polarity word (`polarized`, `pol`, `cp`, `elec`, `tant`, `electrolytic`, `diode`, `led` …) makes the swap genuine. Everything unrecognised (custom footprints, unknown or edited descriptions, project-local libraries, unknown symbols without `symmetric: true`, solar cells, diodes, LEDs, polarised parts, multi-pin parts) is classified **genuine**. Equivalent mutants are listed in two groups, not flagged and flagged-by-pin-specific-checks; the second group are false alarms of a pin-specific specification, not detections. A mutant of any operator whose entire effect is outside the configured scope (nothing the checks read, as configured, changes: ignored pins or parts, values or footprints the specification does not state, net-name-only changes with names not compared) is classified **ignored** with its reason, which names the exclusion that applied to each change (the `ignore_parts` / `ignore_pins` glob, the unstated value or footprint, a board-only footprint, or net names not compared; a merge or move that connects a compared pin to an excluded one says so). The headline score counts genuine mutants only; the equivalent, ignored and invalid ones are listed by name beside it, and the ignored list shows what the specification leaves unchecked. Limits of the score: `part_added` mutants take the first free candidate reference outside `ignore_parts` (falling back to the first free candidate, which matches `ignore_parts`, when every free candidate matches — candidates outside the globs that are already used by the netlist, spec or board are skipped; such a mutant is **ignored** and its reason says which rule applied) and are detected by that reference alone (the bridging connection is not examined); targets are a seeded *sample* of the possible faults; a polarised part carrying every piece of stock non-polar evidence and no polarity text anywhere would still be mislabelled, which is why equivalents are listed by name.
- **`hash`**: writes an identity manifest (SHA-256 of each input, tool version, Python version, KiCad version if `kicad-cli` is on `PATH`, UTC time). Every `check` and `mutate` report embeds one, parsed and hashed from a single read of each input, so a result can always be tied to the exact bytes it came from.

Exit codes: `0` pass, `1` differences found, `2` usage or input error. For `mutate`, `--fail-under PCT` (a plain decimal 0-100, compared exactly) exits `1` when the score is below PCT; if there is no genuine mutant (none was generated, or every one is equivalent, ignored or invalid) there is no score, the report says how many were generated and how they were classified, and with `--fail-under` that is exit `2`, never a pass. An invalid `SOURCE_DATE_EPOCH` is exit `2`. Reports are printed as text and can be written as JSON (`--json OUT`).

## What it does not do

It does not simulate anything, check component ratings (voltage, current, power, temperature), check that a part is the right part for the job, check electrical rules, clearances or manufacturability, read schematics directly, or understand what the circuit is for. It cannot tell you that the specification itself is wrong. See [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Supported KiCad versions and input formats

- Netlist: the KiCad s-expression netlist written by `kicad-cli sch export netlist --format kicadsexpr` (`.net`). **Tested with KiCad 10.0.8 only.**
- Board: `.kicad_pcb`, KiCad 10 syntax (`(net "NAME")` on pads, no board-level net table) **tested**. KiCad 9 (checked against the 9.0.8 board writer by the independent review) and earlier versions write the legacy form: a board-level net table `(net N "NAME")` and pads written `(net N "NAME")`. That form is also read, covered by synthetic unit tests only. The legacy reader cross-checks every pad's number and name against the table and **rejects** a disagreement, a number missing from the table, a legacy net table declaring ambiguous names such as `A` and `/A` (even if unused by pads), a pad `(net N "NAME")` on a board that has no net table (only `(net 0 "")`, no net, is accepted there), a quoted number or an unquoted non-numeric token (exit 2); a quoted single token `(net "1")` is the net *named* `1`, an unquoted `(net 1)` is net number 1.
- KiCad 8 and 9 netlists and boards are parsed the same way. The accepted record names at every level come from KiCad's own writers at 6.0.11, 7.0.11, 8.0.0, 8.0.9, 9.0.0, 9.0.9 and 10.0.8 ([docs/KICAD_RECORDS.md](docs/KICAD_RECORDS.md)); unknown records exit 2. Native KiCad 8 / 9 / 10 demo boards and QA netlists from the KiCad source tree were parsed locally for validation but are not committed, so the committed real-file tests are KiCad 10.0.8 only.
- Specification: YAML, see [docs/METHODOLOGY.md](docs/METHODOLOGY.md).
- Python 3.10 or newer; runtime dependency: PyYAML only (dev dependencies: pytest and Hypothesis). The final v0.1.0 suite was run locally on **Python 3.10.22, 3.11.18, and 3.13.9** (see [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md)); Python 3.12 and 3.14 were not run on this pass, and the CI workflow has not been run on GitHub.
- KiCad is needed only to export the netlist. It is not needed to run CircuitVerify or its tests.

## Installation and quick start

```sh
pip install .            # from a clone of this repository; not published to PyPI
cd examples/opamp_buffer
circuitverify check  spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb
circuitverify mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0
circuitverify hash   spec.yaml opamp_buffer.net opamp_buffer.kicad_pcb -o identity.json
```

The first command should print `Result: PASS`. The second prints a table of mutants per operator, the score, and the mutants left out of it by name. On the bundled example no genuine mutant goes undetected; two value changes on connectors are listed as **ignored** because the specification deliberately states no connector values (see [docs/TEST_RESULTS.md](docs/TEST_RESULTS.md)). That is the tool working as intended: a fault the specification does not describe cannot be detected, and it is reported as out of scope rather than counted.

To use it on your own design: export the netlist (`kicad-cli sch export netlist --format kicadsexpr -o design.net design.kicad_sch`), write the specification from your written circuit description (not from the netlist), and run `check`.

## Verification methodology

See [docs/METHODOLOGY.md](docs/METHODOLOGY.md): independent specification, partition-based comparison, design identity, mutation testing and how to read a score.

## Supported mutation types

Netlist (judged by the specification check): `pin_swap`, `pin_moved`, `pin_open`, `nets_merged`, `net_split`, `value_changed`, `footprint_changed`, `part_removed`, `part_added`.
Board, with `--pcb` (judged by pad parity): `pad_net_changed`, `pad_net_cleared`, `pad_swap`, `board_footprint_removed`, `pad_removed`.
Mutants are generated deterministically from a seed (a version-independent SHA-256 based generator, so the same seed gives the same mutants on every Python version; targets are a seeded sample, not an enumeration of all faults); each applies exactly one fault.

## Reproducible examples

`examples/opamp_buffer/` is a new, tiny KiCad 10 project (about 11 parts: input connector, RC input filter, bias divider, op-amp buffer with decoupling, output connector). It contains the schematic, a placed (unrouted) board, the exported netlist, a written circuit description ([DESCRIPTION.md](examples/opamp_buffer/DESCRIPTION.md)) and a hand-written `spec.yaml`. `regenerate.sh` re-exports the netlist with `kicad-cli`; a test checks the committed files against `manifest.json` so CI does not need KiCad. **It is an example only: it was not simulated, built or validated as hardware.**

**Example score and its limits.** On this example `circuitverify mutate` reports 233 / 233 genuine mutants detected (100 %), with 16 equivalent mutants (swapped pins / pads of two-terminal resistors and capacitors; all 16 are flagged by the pin-specific checks, which makes them false alarms, not detections) listed separately, and two **ignored** (out-of-scope) value changes on connectors whose values the specification does not state; those two were counted as undetected genuine mutants (233 / 235) before Review 7. The score is over in-scope mutants only, so read the ignored list beside it: it shows what the specification leaves unchecked. **Independence disclosure:** the description, the specification, the schematic and the board of this example were all produced in one AI-assisted session by the same author, so the specification is *not* independent of the design in the sense this tool requires; the score shows that the mechanics work, not that an independent specification would score this well. Parts of the score are by construction: `part_added` mutants are detected by the new reference alone, and the targets are a seeded sample.

## Demonstrated test coverage

[docs/TEST_RESULTS.md](docs/TEST_RESULTS.md) records the test counts and the mutation score on the example, with the date and commit. The suite contains a known-answer test for every finding kind and every mutation operator, parser tests, CLI exit-code tests and malformed-input tests.

## Known limitations and failure modes

See [docs/LIMITATIONS.md](docs/LIMITATIONS.md). In brief:

- A specification copied or generated from the design proves nothing: it will pass whatever the design contains. The specification must be written independently, from the intended circuit.
- Component ratings are not checked. In the earlier project this tool grew out of, the three faults its netlist verifier missed were all capacitor voltage-rating changes ([docs/HISTORY.md](docs/HISTORY.md)).
- Hierarchical sheets, buses and net-name conventions need care: only the leading `/` of a net name is normalised.
- Only KiCad 10.0.8 files are in the committed tests; native KiCad 8 / 9 / 10 demo files were parsed locally only. Boards with duplicate footprint references (such as `REF**` logos) are rejected.
- **Known polarity-classification limitation.** Whether a pin or pad swap is "equivalent" is decided from the polarity evidence in the metadata records CircuitVerify collects. Some accepted KiCad records are not consulted (for example netlist component classes, a polarity property with an empty value, board text boxes, or a library pin list that contradicts a two-pin part), so a polarised part marked only there can be classified equivalent. Its swaps are then left out of the score, which reads higher than it should; the checks still flag those swaps, so this does not turn a real connectivity difference into a pass. Review the printed equivalent list; setting `polarized: true` (or `symmetric: false`) for that part in the specification makes its swaps genuine. Details are in [docs/LIMITATIONS.md](docs/LIMITATIONS.md).
- The mutation score measures these checks against these synthetic operators on the specification supplied. It is not a measure of electrical fault coverage in general.

## Appropriate use alongside other methods

Use it as one inexpensive check that the design you are about to review, simulate or send to a board house is the circuit you wrote down. Keep using ERC and DRC, read the datasheets, simulate the parts of the circuit whose behaviour matters, have someone else review the design, and test real hardware.

## Possible future directions (not implemented)

None of these exist in CircuitVerify today; they are ideas for later versions, with no schedule:

- **Rating checks:** compare each part's stated ratings with stresses stated in the specification, with the source of every limit recorded.
- **Board-to-fabrication checks:** compare board pads with BOM and placement files, including part orientation.
- **Simulation support:** generate circuit-simulation decks from the checked netlist and grade waveforms against stated limits, including fault injection, worst-case and Monte Carlo variation.
- **Evidence integrity for larger campaigns:** identity stamps that cover tool versions and models, and checks that a test scenario actually exercised what it claims before its result is graded.
- **More formats and automation:** other EDA formats and a ready-made CI action.

## AI-assisted development attribution

CircuitVerify was designed and directed by Jay Kumar (GitHub: JayKumar0104). It was developed with substantial AI assistance: most code and documentation were drafted by AI coding agents, and the code went through a series of independent AI-assisted reviews (Codex is credited as co-author on commits that implement review findings), all under the maintainer's direction and review. Provided as is, without warranty. See [NOTICE](NOTICE).

## License

MIT, see [LICENSE](LICENSE). The example project is covered by the same licence; it embeds only what KiCad itself writes into schematic and board files, and no KiCad library files are redistributed (see [NOTICE](NOTICE) for the KiCad libraries licence and its exception).
