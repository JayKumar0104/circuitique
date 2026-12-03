# Circuitique

Automated circuit verification and mutation testing for KiCad projects.

**Python 3.10+ | MIT License | v0.2.0 (Experimental)**

## Functionality

Circuitique originated from a PCB project I was developing based on a working breadboard prototype. Before manufacturing the board, I wanted a way to verify that the PCB matched the circuit I intended.

Passing ERC and DRC doesn't necessarily mean that a circuit functions as intended. A resistor could accidentally be specified as 100 kΩ instead of 10 kΩ without violating any electrical or manufacturing rules, despite significantly changing the circuit's behavior.

Circuitique compares KiCad design files against independently written specifications and engineering requirements. It supports:

- Component value, footprint, connectivity and PCB pad verification.
- KiCad's ERC, DRC and schematic parity checks, and whether exported files still match the design.
- Electrical simulation, component ratings, tolerances and fault analysis through ngspice.
- BOM, component placement and fabrication-file verification.
- Mutation testing to determine which mistakes the verification checks would detect, with recommendations for addressing gaps.

## Installation

```sh
git clone https://github.com/JayKumar0104/circuitique.git
cd circuitique
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

Python 3.10 or newer is required. The structural and manufacturing checks need no external programs. Other functionality uses KiCad, ngspice and optionally spicefault. Circuitique has been tested with files from KiCad 10.0.8. See the [getting-started guide](docs/GETTING_STARTED.md) for installation and configuration.

## Usage

Circuitique does not interpret natural-language descriptions of circuits. The intended design has to be written as structured YAML. For example, an RC low-pass filter could be specified as follows:

**`spec.yaml`**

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

Each net lists the component pins that should be electrically connected. Component values and, optionally, footprints can also be specified. A pin of a listed part that appears in no net is expected to be unconnected.

The specification should be written separately from the KiCad implementation, using design notes, calculations or other reference material. Generating it from the netlist would reproduce any mistakes already present in the design.

For structural verification, export a KiCad netlist and compare it with the specification:

```sh
kicad-cli sch export netlist --format kicadsexpr -o design.net design.kicad_sch
circuitique check spec.yaml design.net --pcb design.kicad_pcb
```

If R1 had the value 100 kΩ in the design, Circuitique would report:

```text
[value_mismatch] R1 value: spec '10k', netlist '100k'
```

The PCB file is optional. Once a design passes, mutation testing evaluates which deliberately introduced errors the structural checks detect:

```sh
circuitique mutate spec.yaml design.net --pcb design.kicad_pcb
```

Electrical and manufacturing verification require more engineering information, in two additional files:

- `requirements.yaml`: functional requirements, simulation models, operating scenarios and manufacturing conventions.
- `project.yaml`: the paths of the specification, the requirements file and the actual design artifacts.

```sh
circuitique verify project.yaml --html report.html
circuitique coverage project.yaml --select part=R1 --json coverage.json
circuitique recommend coverage.json --project project.yaml
```

Verification and mutation testing do not modify the design files. Circuitique also includes a local browser interface for running these checks and editing the specification and requirements:

```sh
circuitique gui project.yaml
```

## Examples

The repository includes an [op-amp buffer](examples/opamp_buffer/) and a [sensor amplifier](examples/sensor_frontend/), with the necessary KiCad and YAML files.

To try the structural checker from the repository root:

```sh
cd examples/opamp_buffer
circuitique check spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb
```

The op-amp buffer's specification and design were written by the same author, so it demonstrates how the tool works rather than what an independent specification would catch. The [getting-started guide](docs/GETTING_STARTED.md) covers the other verification engines, the manufacturing examples and the recommendation system.

## Scope

Circuitique evaluates the requirements that are stated, under the specified conditions and models. A simulation result is not physical validation, and a pass does not establish that a PCB is electrically safe, functional or ready for manufacturing. Known limitations include ways to obtain a pass that isn't warranted, and mutation scores only reflect the defects tested.

## Documentation

- [Getting started](docs/GETTING_STARTED.md)
- [Configuration and verification](docs/VERIFICATION.md)
- [Specification format and methodology](docs/METHODOLOGY.md)
- [Test results](docs/TEST_RESULTS.md)
- [Limitations](docs/LIMITATIONS.md)
- [Supported KiCad formats](docs/KICAD_RECORDS.md)

## License

[MIT](LICENSE)

A substantial amount of the code was developed with heavy assistance from AI.
