# Test results

These results cover synthetic fixtures, property-based tests, small example designs and, under [Real boards](#real-boards), the design files of two real boards. None of it is a measurement of hardware.

Results are tied to source trees rather than commits, because commit ids differ between the development history and the published one. `git log --format='%h %T %s'` shows both. v0.2.0 differs from the tree `f85873572a`, on which the newest figures below were measured, in its version number and help text, its documentation, two docstrings that named commits, a demonstration script and the CI step that runs the demonstrations; the checks themselves are unchanged.

## Running the tests

```sh
python -m pip install -e ".[dev]"
python -m pytest -q
```

One test re-exports the example netlist with `kicad-cli` and compares it with the committed file. It is skipped unless `CIRCUITIQUE_TEST_KICAD=1` is set and `kicad-cli` is on `PATH`.

## Results

Run on 2026-11-30:

| Environment | Python | Result |
|---|---|---|
| GitHub Actions (`ubuntu-latest`) | 3.10.22, 3.11.18, 3.12.16, 3.13.18 | 1095 passed, 1 skipped on each |
| macOS (arm64) | 3.10.22, 3.11.18, 3.12.14, 3.13.9 | 1095 passed, 1 skipped on each |

Those are the structural checker's results for v0.1. The whole suite, with the tests of `verify`, on tree `5c33f784ef` (2026-12-01):

| Environment | Python | Tools | Result |
|---|---|---|---|
| macOS (arm64) | 3.10.22, 3.11.18, 3.12.14, 3.13.9, 3.14.7 | KiCad 10.0.8, ngspice 47, spicefault 0.6.0 | 3968 passed on each |
| GitHub Actions, Ubuntu 24.04 (x86-64) | 3.12.16 | KiCad 10.0.8 (KiCad's Ubuntu packages), ngspice 47 built from source, spicefault | 3968 passed |
| same run | 3.10 to 3.13 | ngspice and spicefault | 3808 passed, 160 skipped on each |
| same run | 3.10 to 3.13 | ngspice | 3752 passed, 216 skipped on each |
| same run | 3.10 to 3.13 | none | 3036 passed, 932 skipped on each |

With the changes from the real boards, on tree `f85873572a` (2026-12-02):

| Environment | Python | Tools | Result |
|---|---|---|---|
| macOS (arm64) | 3.10.22, 3.11.18, 3.12.14, 3.13.9, 3.14.7 | KiCad 10.0.8, ngspice 47, spicefault 0.6.0 | 4360 passed on each |
| GitHub Actions, Ubuntu 24.04 (x86-64) | 3.12 | KiCad 10.0.8 (KiCad's Ubuntu packages), ngspice 47 built from source, spicefault | 4360 passed |
| same run | 3.10 to 3.13 | ngspice and spicefault | 4191 passed, 169 skipped on each |
| same run | 3.10 to 3.13 | ngspice | 4135 passed, 225 skipped on each |
| same run | 3.10 to 3.13 | none | 3387 passed, 973 skipped on each |

The skipped tests are those of tools that configuration doesn't install; the workflow checks that none is skipped for a tool it has. The same run installed the wheel on Ubuntu and macOS away from the checkout, ran `check`, `mutate` (233/233) and `hash` there, and on Ubuntu with KiCad ran both examples and the demonstration. The first runs on Linux found two product defects: the stability check called three stable circuits unstable on x86, and a distribution's version suffix (`10.0.8-10.0.8~ubuntu24.04.1`) made the netlist look unreproducible to `coverage`. The rest were in tests or CI: a stand-in crash that Ubuntu's crash reporter slowed beyond its time limit, a byte comparison that the same suffix broke, a test that looked for KiCad's libraries only where macOS keeps them, and KiCad processes of over 1 GB each that four test workers ran the runner out of memory with (the KiCad job now uses one).

v0.2.0 itself was checked on macOS (arm64) with Python 3.12.14, KiCad 10.0.8, ngspice 47 and spicefault 0.6.0: 4360 passed, none skipped; only documentation changed after that run, and continuous integration runs the suite on the release commit.

The v0.1 GitHub Actions figures in the first table are from tree `d672aaef9e`, where each job also ran `check`, `mutate` and `hash` on the bundled example. The skipped test passes locally when enabled with KiCad 10.0.8.

The `v0.1.0` tag predates a test fix. On GitHub Actions the tagged commit reports one failure, in a release-scanner test that didn't allow for the CI account's name.

## Coverage

| Area | Tests | Files |
|---|---:|---|
| S-expression parser | 33 | `test_sexp.py` |
| Netlist and board readers, record allow-lists | 240 | `test_netlist.py`, `test_pcb.py`, `test_kicad_records.py` |
| Specification loader and value comparison | 288 | `test_spec.py`, `test_values.py`, `test_review7_values.py` |
| Checks (every finding kind) | 48 | `test_check.py` |
| Mutation operators and classification | 373 | `test_mutate.py`, `test_review6.py` to `test_review9_reasons.py` (except the values file) |
| CLI, exit codes and identity manifest | 64 | `test_cli.py`, `test_provenance.py` |
| Bundled example | 8 | `test_example.py` |
| Property-based tests (Hypothesis) | 12 | `test_properties.py` |
| Repository privacy scanner | 30 | `test_release_scan.py` |

There is a known-answer test for every finding kind and every mutation operator. A test count only shows how many behaviours have an assertion, not how correct the software is. The KiCad 8 and 9 forms are tested with synthetic text rather than real files ([KICAD_RECORDS.md](KICAD_RECORDS.md) describes the native files that were parsed locally).

## Requirement verification

Everything in this section was measured on one laptop (macOS, arm64) with KiCad 10.0.8, ngspice 47 and spicefault 0.6.0. The designs, requirements, defects, expected answers and checks were written with heavy AI assistance, and almost all in one campaign. The numbers show what the checks notice on designs like these and nothing more.

### Benchmark

`benchmarks/` holds 101 cases built from five small designs: 39 design defects, 27 inconsistent artifacts, 9 infrastructure or evidence defects, 13 harmless changes, 5 clean designs and 8 defects that nothing here can see. The expected answers were frozen (SHA-256 of `expected.yaml` begins `c0e6c3ba`) after a harness check on three clean circuits and before any defect case was given to a tool. Afterwards, native KiCad was run on all cases, the routing of D11, D16 and D25 was rebuilt, and Circuitique was run on five cases (C04, D36 to D39) to test the harness. 34 cases are marked held out, but they are not independent of the tool's authors.

"Original" is the first full run, which two later runs repeated with the same outcomes. "Revised" is the code after the acceptance review, with the corrected example requirements. "Final" is a full rerun of all 101 cases on the code after the last correction pass (tree `23feb590e2`, whose source the following commits leave unchanged). "Pilots" is another full rerun, on the code with the changes from the real boards (tree `f85873572a`). Cells are detected / withheld (a pass was taken back) / silent.

| Kind of case | Cases | Original | Revised | Final | Pilots | Native KiCad |
|---|---:|---|---|---|---|---|
| design defect | 39 | 38 / 0 / 1 | 39 / 0 / 0 | 39 / 0 / 0 | 39 / 0 / 0 | 6 / 0 / 33 |
| inconsistent artifact | 27 | 27 / 0 / 0 | 27 / 0 / 0 | 27 / 0 / 0 | 25 / 0 / 2 | 1 / 0 / 26 |
| infrastructure or evidence defect | 9 | 5 / 3 / 1 | 5 / 4 / 0 | 5 / 4 / 0 | 5 / 4 / 0 | 0 / 1 / 7 of 8 |
| harmless change, false alarms | 13 | 3 | 3 | 3 | 3 | 0 |
| clean design, false alarms | 5 | 0 | 0 | 0 | 0 | 0 |
| out of scope for every tool | 8 | 0 / 0 / 8 | 0 / 0 / 8 | 0 / 0 / 8 | 0 / 0 / 8 | 0 / 0 / 8 |

- **The pilots' version is two detections worse, on purpose.** Of the 4204 verdicts in the 101 cases, the only ones that changed are the example's M-POS: the example's requirements don't say which rotation the assembler calls zero, and the tool no longer assumes it is KiCad's, so M-POS is now not verified on the clean design (76 cases) and can't notice a part turned in the assembly file. A08 (U1 a quarter turn off) and A09 (the tantalum C2 reversed) are therefore silent. Stating the convention would bring both back, but it would change the frozen inputs, so it wasn't done. In the 8 cases whose assembly file gives wrong positions, M-POS still fails, now as a requirement that wasn't a pass before.

- **The two differences come from the requirements, not from better detection.** D10 (C2 rated 6.3 V, worst case 5.10 V, so 81 % against a limit of 80 %) was a missed defect: the rating was judged at the regulator model's 5.00 V. The ratings on that rail now use 78.4 %, which is 80 % at 5.10 V, as `DESCRIPTION.md` calculates. With the original lines the revised code still misses it. I03 (a sweep shortened from 5 V to 1 V) passed because E10 didn't state the range its text names; it now does, and a sweep requirement without a range can't pass any more.
- **"Detected" means that something failed**, not that the violated requirement did. In 6 of the 39 design defects a requirement that the frozen answers call violated passed in the revised run, or no rating failed where one is violated: D05 and D06 violate E5, E6 or E7 only at a tolerance corner that the nominal scenarios don't cover, D32 and D33 are cuts and shorts in copper that a netlist simulation can't see, and D07 and D08 exceed power ratings only under conditions that the rating's scenario doesn't contain. Other checks caught all six. After the last correction pass only D07 and D08 remain: at the tolerance corners D05 now fails E5 and E6, and D06 fails E7, and D32 and D33 no longer claim simulated passes for a board whose copper differs. 7 of the 39 are noticed by the connectivity specification alone.
- **False alarms:** Q03 and Q04 turn a resistor round, and the specification names its pins. Q08 renames R5 to R15 everywhere, which the specification and the BOM requirement both name, so a report is arguable.
- **The last correction pass** changes no count in the table and no verdict on any control; 8 cases change within. D05, D06 and D23 now fail E5, E6 or E7 at a tolerance corner, as their frozen answers say. In D32, D33, D34 and A18 the board's copper is shown not to implement the simulated netlist, so the simulated passes are withdrawn. D13's operating point, which its answer calls meaningless, is no result instead of a failure. A requirement the frozen answers call violated still passes in D07 and D08 (power ratings under conditions no scenario states), and in A01, A05, I02 and X06, where the netlist that was simulated is in fact right and the fault lies in a BOM, a widened limit or a part number.
- **E7** was changed during development from a fixed final value of 2.2 V to `final: end`. With 1 % resistors the true final value moves by up to 22 mV, more than the 20 mV band, so half of the tolerance corners never settle, although E4 allows that gain. The description calculates against the final value (at most 523 us at the corners; limit 600 us). The original is in the history.

### Held-out set by another author

Twelve cases were written by a different AI system that had the documentation and the examples but neither the source nor any earlier result; the answers were frozen before anything was run. On the code before the acceptance review, 1 of 12 was a serious error (a shortened sweep passed). On the revised code none is, but one of the two harmless controls is no longer decided with its original requirement file, because that states no usable supply range; with the range added it passes. After the last correction pass none is either, but two defects that failed are now indeterminate, still not passed: in 03 the regulator's stated range includes 0 V (with the example's range the overstressed capacitor fails again), and in 08 only the model's own leakage network holds the amplifier's input, which by the case's own notes leaves the real circuit without an operating point. With the changes from the pilots there is still no serious error, but two placement cases lost their answer, because their requirement files don't say which rotation the assembler calls zero: in 10, an LED turned round in the assembly file no longer fails M-POS but leaves it not verified (a miss, not a pass), and in 12 a right pass is now not verified.

### Known-answer circuits

`benchmarks/known_answers/` holds 29 small projects with 57 requirements, written for the last correction pass by an author who had the documentation and examples but not the source and never ran Circuitique. Every expected outcome was derived in closed form and frozen before the first run. `score.py` counts a verdict as ok when the row accepts it, serious when a pass is wrong (or a fail where a pass is right), and useless when a right pass comes out as no result.

| Code | ok | serious | useless |
|---|---:|---:|---:|
| before the last correction pass | 55 | 1 | 1 |
| after it, before the review's corrections | 49 | 1 | 7 |
| final (tree `5c33f784ef`) | 50 | 0 | 7 |
| with the changes from the pilots | 50 | 0 | 7 (every row as before) |

The serious row before was an amplifier drawn with numbered pins only and no supply range, which passed; the one after was a nominal requirement failed at a tolerance corner although its project judges tolerances by a violation rate. Of the 50 final rows that are ok, 19 are passes, 13 failures and 18 results withheld where the project doesn't establish what a verdict needs. Of the 7 useless rows, five are the integrator cases 23 and 24, which expect a pass: an integrator without DC feedback rests wherever a real part's offset puts it, so the tool gives no verdict, and the independent review and I think that's right. Case 07 ships a regulator model with a port named `gnd`, which ngspice reads as its global ground, so the tool refuses it (so does case 25, where no verdict is acceptable; the reviewer confirmed both come out right with the port renamed). Case 20 states a supply range for a numbers-only symbol but not the roles of its other pins, so it stays undecided until they are stated.

### Coverage campaigns

`circuitique coverage`, at most 2 targets per operator, seed 0, on the code of 2026-12-01 (tree `7727f8e4af`):

| Project | Defects found | Harmless controls flagged | Not found |
|---|---:|---:|---|
| `examples/sensor_frontend` | 80 of 81 | 0 of 10 | one track segment whose loss KiCad doesn't report as a break either |
| `examples/opamp_buffer` | 24 of 30 | 2 of 10 (a resistor's pins swapped) | parts moved or rotated; no manufacturing requirements |

Before the requirements were corrected, sensor_frontend had 79 of 81. The other miss was C3 rated 6.3 V, described here as harmless at the time; by the description's own rule it is a violation.

With the changes from the real boards, the same campaigns give 68 of 81 and 0 of 10 for sensor_frontend, and 24 of 30 and 2 of 10, with the same misses, for opamp_buffer. The twelve new misses of sensor_frontend are all the placement mutants: the example's description doesn't say which rotation the assembler calls zero, so M-POS is no longer a pass on the unmutated project, and a requirement that doesn't pass there gets no credit in a campaign, although `verify` still fails the shifted, inch and origin rows. The earlier 80 rested on an assumed convention. The report says so and recommends stating the assembler's convention; the example was left as written.

### Independent reviews

The acceptance review found that `verify` could pass requirements on parts that weren't powered, on sources that never acted, on quantities that an analysis makes zero and on amplifiers far outside their supply, and that a project somebody else wrote could make it overwrite files. All have regression tests that fail on the earlier code. A final regression review then found more of the first kind, which the supply range rule answers for parts with recognisable supply pins. A last correction pass replaced the special rules by one contract for every simulated result ([VERIFICATION.md](VERIFICATION.md), *Supported domain*): it also answers inputs that only a model's own network holds, pins whose role nothing establishes, an ideal integrator at exactly 0 V, an edge at the very end of a window, stated part tolerances and a board whose copper isn't the simulated netlist. `tests/test_spice_contract.py` holds a test for each that fails on the code before it, next to the ordinary circuit that must stay decided. An independent review of that pass found ten more: an oscillator whose growth a span too coarse to resolve it cleared, corners that missed a value not monotonic in a part and called a corner's gain error overshoot, corners overruling a stated violation rate, one amplifier of a dual package without feedback, open-loop withholding that ignored the times judged, more than 40 toleranced parts blocking every pass, two-pin models needing roles, and board and statistics results that didn't say what they rest on. Each has a test there too. What is known to remain is in [LIMITATIONS.md](LIMITATIONS.md), items 20 to 29. No review has come back without a finding, so more should be expected.

The changes from the real boards had one independent review of their own: a reviewer with fresh context, the diff and the documentation, testing copies of the code before and after. It found no way to turn a missing fact into a pass, and three major and seven minor problems, all corrected in one pass: the order in which a bottom-side part's rotation offset applies was assumed (it must now be stated, or that rotation isn't compared); the documented connector example used a tolerance wide enough to pass the very anchor mistake it warns about; recommendations proposed requirements that already existed, quoted design coordinates, mixed observed with general advice and suggested campaigns without a limit; `coverage --engine` exited 0 although requirements were left unevaluated; placement limits showed the block's tolerance next to a pass that rested on a group's; the default rotation tolerance of 0.1° wasn't documented; and the identity manifest looked for `kicad-cli` in fewer places than the engines do. Replaying the real boards found one more: resistors and capacitors with references like RF1 or CG1 were never targets of the value operators, and selecting them silently gave nothing.

## Real boards

Two of my own boards were checked in separate pilots, before the changes in this version: the audio board with the code of 2026-12-01 (tree `c05e644419`). Their files, requirements and reports stay private; only outcomes are given here.

**An audio front-end carrier board**, with every engine and requirements written blind from the original design notes:

- *The real board:* no new material defect. One informational observation that the board's own reviews hadn't recorded: with nothing plugged into the input, supply noise couples through the clamp diodes' capacitance into the high-impedance input and is amplified. Known edge-clearance items were reproduced.
- *Synthetic defects in copies of the board:* 31 of 37 automatic mutants detected (seed 0, at most one target per operator) and 0 of 8 harmless controls flagged; separately, 8 of 8 hand-made defects detected and 0 of 2 hand-made controls flagged. Of seven single faults, five were detected and two withheld (a filter capacitor open, the input bias resistor open).
- *The earlier revision's real defects, replayed:* the wrong placement origins of three connectors (4 to 9 mm) were found from footprint geometry; the wrong rotation of a two-pin header only with a convention a person supplied; the missing support tab only through requirements that already described the corrected board.

**A measurement board**, structural `check` and `mutate` only (v0.1.0): pass; 118 of 118 genuine mutants detected, 3 equivalent, 19 ignored because the specification leaves those values and footprints open; 3 of 3 negative controls rejected.

### The same cases with this version

These reruns use copies of the pilots' files and this version's code (tree `f85873572a`).

| Case | Before | Now |
|---|---|---|
| Two-pin header rotation, no convention stated | the defective row passed, the corrected row failed | both not verified |
| Through-hole and surface-mount rows | two projects | one requirement file; the corrected board passes with 49 rows compared; all four placement errors of the earlier revision are found, including a 1.27 mm offset inside the earlier coarse bound |
| Board drawn with width and height exchanged | false failure | pass with `orientation: either`; the earlier revision (no tab) still fails |
| Scenarios without loads at open connectors | "no DC path from ..." with node names | the pins, why each gives no path, and the three pins where loads were eventually stated |
| Filter capacitor open | withheld: sweep too coarse | detected after refinement to 200 points per decade (one of the two cutoff requirements; the other is still withheld) |
| Input bias resistor open | withheld, unexplained | withheld, explained: the input is held only through diode junctions and the amplifier model's input |
| Coverage of the connector rows | 62 random mutants, 22 min, a header at its anchor and a connector turned round missed | 16 placement mutants in 52 s; both found; the two shifts it missed (0.25 mm and 1 mm) lie inside the stated 2.5 mm tolerance |
| Coverage of the front-end values | not reached by the random sample | 21 value mutants in 10 min, 19 detected; the two missed are parts whose values nothing states or uses. Two of the detected, one of them the input bias resistor ten times too large, fail only the connectivity specification; every simulated requirement still passes on them |
| Gaps of the campaign | listed per part | every miss covered by a recommendation; the 19 ignored mutants of the measurement board in two |

Five of the 21 value mutants exist only since this version's correction pass: before it, resistors and capacitors with references like RF1 weren't value targets at all.

## Mutation test on the example

> The example's description, specification, schematic and board were written together by the same author. The specification is therefore not independent of the design in the sense this tool requires. These numbers show that the mechanics work, not that an independent specification would score this well.

From `examples/opamp_buffer`:

```sh
circuitique mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0
```

| Operator | Genuine | Detected | Undetected | Equivalent |
|---|---:|---:|---:|---:|
| pin_swap | 13 | 13 | 0 | 8 |
| pin_moved | 26 | 26 | 0 | 0 |
| pin_open | 26 | 26 | 0 | 0 |
| nets_merged | 21 | 21 | 0 | 0 |
| net_split | 7 | 7 | 0 | 0 |
| value_changed | 9 | 9 | 0 | 0 |
| footprint_changed | 11 | 11 | 0 | 0 |
| part_removed | 11 | 11 | 0 | 0 |
| part_added | 7 | 7 | 0 | 0 |
| pad_net_changed | 26 | 26 | 0 | 0 |
| pad_net_cleared | 26 | 26 | 0 | 0 |
| pad_swap | 13 | 13 | 0 | 8 |
| board_footprint_removed | 11 | 11 | 0 | 0 |
| pad_removed | 26 | 26 | 0 | 0 |
| **Total** | **233** | **233** | **0** | **16** |

Removing the board or the specification's `parts` section (which holds the values and footprints) changes what is in scope:

| Specification | Inputs | Genuine detected | Equivalent | Ignored | Invalid | Generated |
|---|---|---:|---:|---:|---:|---:|
| as committed | netlist and board | 233 / 233 | 16 | 2 | 0 | 251 |
| as committed | netlist only | 131 / 131 | 8 | 2 | 0 | 141 |
| no `parts` section | netlist and board | 213 / 213 | 16 | 22 | 0 | 251 |
| no `parts` section | netlist only | 111 / 111 | 8 | 22 | 0 | 141 |

The score stays at 100 % while the ignored count rises, so the two need to be read together.

- **Equivalent:** the 16 are pin and pad swaps of C1–C4 and R1–R4. The pin-specific comparison still flags them, but they aren't counted as detections.
- **Ignored:** with the committed specification, these are `value_changed-005` and `value_changed-006`, which change the value text of J1 and J2. The specification doesn't state those values, so no check reads them.
- The 7 `part_added` mutants are detected by the new reference designator alone.
- Whether a swap counts as equivalent depends on which records are consulted ([LIMITATIONS.md](LIMITATIONS.md), item 6).
- Targets are a seeded sample (the same seed gives the same mutants on every Python version). There are no rating, parametric or behavioural faults in the operator set, and the score says nothing about whether the circuit is correct.

## Not covered

KiCad 8 and 9 real files in the committed tests, boards with duplicate footprint references, hierarchical sheets, buses, designs larger than the examples outside [Real boards](#real-boards) (whose files aren't in the repository), Windows, and Python 3.14 anywhere but macOS.
