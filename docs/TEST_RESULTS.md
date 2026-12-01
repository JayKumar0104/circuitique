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
