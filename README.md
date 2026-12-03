# Circuitique

Automated circuit verification and mutation testing for KiCad projects.

**Python 3.10+ | MIT License | v0.2.0 (Experimental)**

## Functionality

Circuitique originated from a PCB project I was developing based on a working breadboard prototype. I wanted a way to verify that the PCB design matched the intended circuit before manufacturing it.

A circuit passing existing automated checks (ERC and DRC, for example) doesn't necessarily mean that it functions as intended. A resistor could accidentally be specified as 100 kΩ instead of 10 kΩ without violating any electrical or manufacturing rules, despite significantly changing the behavior of the circuit.

Circuitique addresses part of this problem by comparing the actual circuit against an independently written specification of the intended design.

It currently supports:

- Component value, footprint and connectivity verification.
- Detection of missing components, disconnected pins and unintended connections.
- Comparison of PCB pad assignments against the schematic netlist.
- Mutation testing to evaluate the effectiveness of the verification checks.
- JSON reports tied to the exact design files being checked.

Beyond the structure, it can check a design against independently written requirements using several engines:

- KiCad's ERC, DRC and schematic parity, and whether exported files still match the design.
- Simulation of the actual circuit with ngspice: DC, AC and transient limits, component stress, tolerances and faults.
- Manufacturing files: BOM, placement coordinates under the assembler's stated conventions, orientation, board edges, and Gerber and drill files.
- Coverage analysis: which deliberately introduced defects each check notices, and what nothing notices, for the whole design or for the parts, pins and nets you choose.
- Recommendations: which independent fact or requirement would close a gap that coverage or verification found.
- A browser interface that runs locally, and standalone HTML reports.

Only the structural and manufacturing checks work on their own. The others need KiCad, ngspice or spicefault installed.

## Workflow

1. Write down what the circuit is meant to be, independently of the KiCad files: its connectivity, and the requirements it has to meet, from your notes, calculations, data sheets and the assembler's guide.
2. Develop the PCB in KiCad as usual and export the netlist and fabrication files.
3. Configure Circuitique: which files are the design, which simulation models stand for which parts, and the scenarios and conventions the requirements are judged under.
4. Verify the requirements with `circuitique verify`.
5. Ask what those checks would notice, with `circuitique coverage` aimed at the parts and nets that matter.
6. Close the gaps with facts from your design intent. `circuitique recommend` lists what is missing.
7. Repeat after every design change.

Expect preparation. On a new board the first runs usually leave requirements not verified until models, pin roles, supply ranges, loads and assembly conventions are stated, and the report says which. Nothing here certifies a PCB on its own.

## Installation

```sh
git clone https://github.com/JayKumar0104/circuitique.git
cd circuitique
python -m pip install .
```

Requires Python 3.10 or newer. It has been tested with files from KiCad 10.0.8. The [getting-started guide](docs/GETTING_STARTED.md) covers the optional tools, the bundled examples and what their output looks like.

## Usage

### 1. Define the intended circuit

Consider an RC low-pass filter with a 10 kΩ resistor and a 100 nF capacitor. The intended circuit can be represented in YAML:

```yaml
parts:
  J1: {}
  J2: {}
  R1: {value: 10k}
  C1: {value: 100nF}

nets:
  VIN:  [J1.1, R1.1]
  VOUT: [R1.2, C1.1, J2.1]
  GND:  [J1.2, C1.2, J2.2]
```

Each net is essentially a list of pins that should be electrically connected. Since the values of R1 and C1 are also specified, Circuitique can check those in addition to connectivity.

The specification should be written independently of the KiCad design. Otherwise, mistakes in the design could simply be reproduced in the specification itself.

### 2. Export the KiCad netlist

```sh
kicad-cli sch export netlist --format kicadsexpr \
  -o design.net design.kicad_sch
```

### 3. Verify the design

```sh
circuitique check spec.yaml design.net \
  --pcb design.kicad_pcb
```

Circuitique reports discrepancies between the specification and the exported netlist. The PCB file is optional and allows for additional verification of the PCB's pad assignments.

The exit status is 0 on a pass, 1 if there are differences and 2 for a usage or input error. Adding `--json report.json` also writes a JSON report, which includes a SHA-256 hash of each input file. To record just those hashes, use `circuitique hash spec.yaml design.net design.kicad_pcb`.

### 4. Evaluate the checks

```sh
circuitique mutate spec.yaml design.net \
  --pcb design.kicad_pcb --seed 0
```

To determine how effective the checks actually are, Circuitique deliberately introduces faults (incorrect component values, disconnected pins, etc.) into in-memory copies of the design and checks which ones are detected.

The original design files are not modified.

### 5. Check requirements

A project file names the design files, and a requirements file states what the circuit should do:

```yaml
requirements:
  - {id: F1, kind: sim.ac_cutoff, scenario: bode, at: R1.2, reference_frequency: 10 Hz,
     direction: low_pass, min: 150 Hz, max: 170 Hz}
```

```sh
circuitique engines                                # what can run on this machine
circuitique verify project.yaml --html report.html
circuitique coverage project.yaml                  # how much do these checks notice?
circuitique coverage project.yaml --select part=R1 --json coverage.json   # only defects of R1
circuitique recommend coverage.json --project project.yaml                # what to establish next
circuitique gui project.yaml                       # the same in a browser
```

A requirement that Circuitique can't evaluate is meant to come out as not verified or indeterminate rather than as a pass. Reviews have found ways to get an unearned pass anyway; some known ones remain ([Limitations](docs/LIMITATIONS.md), item 29), so a pass is only as good as the stated requirements, scenarios and models. Recommendations ask for a fact (an intended value, a rating, the assembler's convention) and never supply it: it has to come from the design intent, not from the design. The simulated circuit is built from the KiCad netlist, so a wrong value in the design is a wrong value in the simulation. [VERIFICATION.md](docs/VERIFICATION.md) describes the files and every engine.

## Example

An [op-amp buffer circuit](examples/opamp_buffer/) is included with its KiCad schematic, PCB, netlist and specification.

To try Circuitique with the example:

```sh
cd examples/opamp_buffer

circuitique check spec.yaml opamp_buffer.net \
  --pcb opamp_buffer.kicad_pcb

circuitique mutate spec.yaml opamp_buffer.net \
  --pcb opamp_buffer.kicad_pcb --seed 0
```

The check passes on the files as they are. If R1 is changed from 10k to 100k in a copy of the netlist (leaving the specification alone), the output includes:

```text
Result: FAIL (1 finding(s): value_mismatch x1)
  [value_mismatch] R1 value: spec '10k', netlist '100k'
```

The example's specification and design were written together by the same author, so the two aren't truly independent. It shows how the tool works, not what an independently written specification would catch.

A larger example, a [sensor amplifier](examples/sensor_frontend/) with a routed board and fabrication files, uses all engines: `circuitique verify examples/sensor_frontend/project.yaml`. Some of its requirements come out indeterminate or not verified on purpose: the simulation models are generic ones that simply assume the answer, and its notes don't say where the assembler's zero rotation is, so placement rotations aren't verified.

Three scripts demonstrate more, each on copies of the examples:

```sh
python examples/demo.py                                    # eight deliberate mistakes on the sensor amplifier
python examples/placement_demo.py                          # placement rotations, once an assembler's convention is stated
python examples/recommend_demo.py --out ../recommend-demo  # a missed change, the recommendation, and the rerun (needs KiCad)
```

## Documentation

- [Getting started](docs/GETTING_STARTED.md)
- [Requirements, engines and coverage](docs/VERIFICATION.md)
- [Specification format and methodology](docs/METHODOLOGY.md)
- [Test results](docs/TEST_RESULTS.md)
- [Limitations](docs/LIMITATIONS.md)
- [Supported KiCad formats](docs/KICAD_RECORDS.md)

## Scope

`check` and `mutate` are structural only: no ratings, behavior or routed copper. `verify` evaluates what the requirements state, in the scenarios they state, with the models they name, and nothing beyond that. Circuitique should be used alongside existing verification methods, not as a replacement for them. It doesn't establish that a board works, is safe or can be assembled. Coverage counts are about the defects that were tried; they aren't the chance that a real mistake would be caught.

The comparison is also pin-specific, so a resistor drawn the other way round from the specification gets reported even though the circuit is electrically the same.

## License

[MIT](LICENSE)

A substantial amount of the code was developed with heavy assistance from AI.
