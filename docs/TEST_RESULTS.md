# Test results

These results cover synthetic fixtures, property-based tests and one small example design. They say nothing about any hardware.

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

Those are the structural checker's results. The `verify` code (see below) was tested on 2026-12-01 on the same laptop, with the external tools available:

| Python | Result | Tools |
|---|---|---|
| 3.12.14 | 3769 passed, 1 skipped | KiCad, ngspice, spicefault (`33c6628`) |
| 3.11.18 | 3713 passed, 57 skipped | KiCad, ngspice (`33c6628`) |
| 3.10.22, 3.13.9 | 3711 passed, 57 skipped (`a43109e`, one commit earlier); on `33c6628` the simulation tests passed, 778 on each | KiCad, ngspice |

spicefault was installed only for 3.12, so nearly all the skips elsewhere are tests that need it. None of this has been run on GitHub Actions.

The GitHub Actions figures are from [run 46554764478](https://github.com/JayKumar0104/circuitique/actions/runs/46554764478) (commit `a84ad62`), where each job also ran `check`, `mutate` and `hash` on the bundled example. The skipped test passes locally when enabled with KiCad 10.0.8.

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

Everything in this section was produced on one shared, heavily loaded laptop (macOS, arm64) with KiCad 10.0.8, ngspice 47 and spicefault 0.6.0. The designs, requirements, defects, expected answers and checks were all written with heavy AI assistance in one campaign, so nobody independent of the tool wrote the cases. These numbers show what the checks notice on designs like these and nothing more.

### Benchmark

`benchmarks/` holds 101 cases built from five small designs. The expected answers were frozen (SHA-256 of `expected.yaml` begins `c0e6c3ba`, ends `3aad26`) after a harness check that ran tools only on the three clean tiny circuits. No defect case had been given to any tool. After the freeze, and before the first full run, Circuitique was run on five of the cases (C04, D36 to D39) to test the harness again. 34 cases are marked held out. Fixes in between came from code review, not from benchmark results. The author of the cases ran native KiCad on all of them, held-out included, after the answers were frozen, and rebuilt the routing of three cases (D11, D16, D25) afterwards. Counts are cases: detected / withheld (a passing result was taken back) / silent.

| Kind of case | Cases | Circuitique | Native KiCad (ERC, DRC, parity) |
|---|---:|---|---|
| design defect | 39 | 38 / 0 / 1 | 6 / 0 / 33 |
| artifact inconsistency (BOM, placement, fabrication, exports) | 27 | 27 / 0 / 0 | 1 / 0 / 26 |
| infrastructure or evidence defect | 9 | 5 / 3 / 1 | 0 / 1 / 7 of 8 |
| clean design | 5 | 0 false alarms | 0 false alarms |
| harmless change | 13 | 3 false alarms | 0 false alarms |
| out of scope for every tool | 8 | 0 / 0 / 8 | 0 / 0 / 8 |

On the held-out part alone: design defects 9 of 10, artifact inconsistencies 11 of 11. The other tools compared, Agni 0.15.2 and netspec 0.9.1, read different things (netspec is shown the clean revision), so they're not ranked against these.

- **Missed:** D10 lowers C2's rating to 6.3 V. It carries 5.0 V, below 80 % of 6.3 V, because the regulator model has no tolerance. I03 shrinks a simulation sweep from 5 V to 1 V; nothing checks whether a stimulus covers the range that matters.
- **False alarms:** two are a resistor turned round (the connectivity specification names its pins), one is a part renamed from R5 to R15 everywhere.
- **What the simulator adds:** 7 of the 38 detected design defects are found by the connectivity specification alone and by nothing else here; 16 by both that and other checks, 15 by other checks only. "Detected" doesn't mean that simulation was needed, or that the value found wrong is the one that matters.
- **Three runs:** the cases were first run twice (identical), then again after a later review had changed the simulator's stability check and other things, then once more on the final commit. All three gave every case the same outcome and the same failed requirements. What was withheld differs on two cases: in D12 and D24, requirement E10, withheld in the first run by the stability check, is now evaluated. Agni, netspec and KiCad ran only in the first.

### Coverage campaigns

`circuitique coverage` introduces defects into every artifact and records which checks notice. At most 2 targets per operator, seed 0.

| Project | Defects found | Harmless controls flagged | Not found |
|---|---:|---:|---|
| `examples/sensor_frontend` | 79 of 81 | 0 of 10 | C3's rating lowered to 6.3 V (not a violation), one redundant track removed |
| `examples/opamp_buffer` | 24 of 30 | 2 of 10 (a resistor's pins swapped) | parts moved or rotated; this project has no manufacturing requirements |

Run three times too, with the same counts. Comparing every mutant's verdicts with the first run, two differ. A truncated KiCad export is now withheld instead of failed. With the op-amp's V- pin unconnected, five simulation requirements were withheld in the first run only because an over-sensitive stability check happened to trip; with that check fixed they passed, which wasn't evidence of anything. Now a requirement is indeterminate if a pin that a model's stated range depends on isn't connected, so they are withheld again, with the other results of that scenario. The structural specification and ERC failed all along.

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

KiCad 8 and 9 real files in the committed tests, boards with duplicate footprint references, hierarchical sheets, buses, designs larger than the 11-part example, Windows and Python 3.14.
