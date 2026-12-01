# Circuitique

Automated circuit verification and mutation testing for KiCad projects.

**Python 3.10+ | MIT License | v0.1.0 (Experimental)**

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

## Installation

```sh
git clone https://github.com/JayKumar0104/circuitique.git
cd circuitique
python -m pip install .
```

Requires Python 3.10 or newer. It has been tested with files from KiCad 10.0.8.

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

## Documentation

- [Specification format and methodology](docs/METHODOLOGY.md)
- [Test results](docs/TEST_RESULTS.md)
- [Limitations](docs/LIMITATIONS.md)
- [Supported KiCad formats](docs/KICAD_RECORDS.md)

## Scope

Circuitique currently focuses on structural verification. It does not check component ratings, simulate circuit behavior or verify routed copper connectivity. As such, it should be used alongside existing verification methods, not as a replacement for them.

The comparison is also pin-specific, so a resistor drawn the other way round from the specification gets reported even though the circuit is electrically the same.

## License

[MIT](LICENSE)

A substantial amount of the code was developed with heavy assistance from AI.
