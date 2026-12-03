# Getting started

This walks through installing Circuitique, running the bundled examples and setting up a project of your own. Everything here works from a clone of this repository.

## Install

```sh
git clone https://github.com/JayKumar0104/circuitique.git
cd circuitique
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
circuitique --version        # circuitique 0.2.0
```

Python 3.10 or newer: check `python3 --version` first, since the Python that comes with macOS is older. PyYAML is the only required dependency.

## Optional tools

| Tool | Used for | Qualified with | How it is found |
|---|---|---|---|
| KiCad (`kicad-cli`) | ERC, DRC, parity, whether exports are current, and coverage mutants that edit the schematic or board | 10.0.8 | `CIRCUITIQUE_KICAD_CLI`, then `PATH`, then the usual install location |
| ngspice | simulated requirements and component ratings | 47 | `CIRCUITIQUE_NGSPICE`, then `PATH`; another release runs with a caveat after a self-test |
| spicefault | sampling for `stat.violation_rate` | 0.6.0 | `python -m pip install ".[stats]"` |

Install KiCad and ngspice as their own projects describe. It has been tested on macOS and on Linux (in continuous integration); Windows hasn't been tried.

```sh
circuitique engines          # what this machine can evaluate
```

Whatever is missing leaves its requirements not verified.

## Run the examples

Work on a copy, so that reports and edits stay out of the clone:

```sh
cp -R examples ../circuitique-examples
cd ../circuitique-examples
```

The outputs below are excerpts. They assume KiCad 10.0.8, ngspice 47 and spicefault.

### 1. Structural verification (no external tools)

```sh
cd opamp_buffer
circuitique check spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb
```

```text
Result: PASS (no differences found)
```

Now make a mistake in a copy of the netlist, R1 as 100k instead of 10k, and leave the specification alone:

```sh
python - <<'EOF'
import re, pathlib
text = pathlib.Path("opamp_buffer.net").read_text()
text = re.sub(r'(\(ref "R1"\)\s*\(value )"10k"', r'\1"100k"', text, count=1)
pathlib.Path("r1_wrong.net").write_text(text)
EOF
circuitique check spec.yaml r1_wrong.net --pcb opamp_buffer.kicad_pcb
```

```text
Result: FAIL (1 finding(s): value_mismatch x1)
  [value_mismatch] R1 value: spec '10k', netlist '100k'
```

How much do these checks notice? `mutate` injects single faults into in-memory copies:

```sh
circuitique mutate spec.yaml opamp_buffer.net --pcb opamp_buffer.kicad_pcb --seed 0
```

```text
Mutation score (genuine mutants only): 233/233 detected (100.0%)
Not in the score: 16 equivalent, 2 ignored and 0 invalid mutant(s); all mutants generated: 251 (249 flagged by the checks)
```

The example's specification and design were written by the same author, so this shows how the tool works, not what an independent specification would catch.

### 2. Electrical requirements (ngspice, and KiCad for ERC, DRC and exports)

```sh
circuitique verify project.yaml --json report.json --html report.html
circuitique status project.yaml report.json
```

```text
Result: INCOMPLETE (12 pass, 0 fail, 0 not verified, 1 indeterminate, 0 not applicable)
...
All evidence still describes the current files.
```

The indeterminate requirement is deliberate: the op-amp model is simply given the quantity it asks about, so its simulated value is no evidence. `verify` exits with 3 for that. `report.html` shows every result, the numbers behind it and what is missing.

The larger example uses more engines:

```sh
circuitique verify ../sensor_frontend/project.yaml
```

```text
Result: INCOMPLETE (37 pass, 0 fail, 1 not verified, 9 indeterminate, 0 not applicable)
```

Again on purpose. Its generic models assume some answers, and its design notes don't say which rotation the assembler calls zero, so the placement check `M-POS` isn't verified.

### 3. Manufacturing (no external tools)

```sh
cd ..
python placement_demo.py
```

The script copies the sensor amplifier and states a convention for an invented assembler. The result lines are, in order:

```text
The example as published: no convention for the zero rotation.
   M-POS: not verified: ... the assembler's zero rotation is not established ...
The same files with the demonstration's convention stated.
   M-POS: pass: 17 item(s) compared, no differences
The assembly file turns the regulator U2 by 180 degrees.
   M-POS: fail: 1 difference(s); first: U2: ...
The assembly file gives pin 1 of the header J2 (KiCad's anchor) instead of the centre of its body.
   M-POS: fail: 1 difference(s); first: J2: ...
```

The convention is part of the demonstration only. In your project, state what your assembler actually does ([VERIFICATION.md](VERIFICATION.md), *Manufacturing*).

`python demo.py` goes further: eight deliberate mistakes, one at a time, across every engine.

### 4. Targeted mutation (KiCad, and ngspice for the simulated checks)

```sh
cd opamp_buffer
circuitique coverage project.yaml --select part=R1 --select operator=value_x10 --json coverage.json
```

```text
    value_x10:R1 (executed): R1 value 10k -> 100k in every artifact
      detected by: S-NET (structural netlist); O3, O4 (simulation)
```

This changes R1 in copies of the actual files, carries it through KiCad's exports and runs the checks. The exit status is 3, because one requirement doesn't pass before any mutation. Without `--select`, `coverage` samples every operator, which takes minutes.

### 5. Closing a gap

```sh
circuitique recommend coverage.json --project project.yaml
cd ..
python recommend_demo.py --out recommend-demo     # inside your copy of the examples
```

The demonstration works on a copy whose specification leaves C4's value open. Changing C4 tenfold goes unnoticed; the recommendation asks for its intended value; the value is taken from the example's design notes; and the same mutant is then caught.

### 6. The interface

```sh
circuitique gui sensor_frontend/project.yaml
```

This opens a local page, reachable only from this machine, for editing requirements, running verification and coverage and reading the results. Ctrl-C stops it. It can edit the project's files.

## Your own project

1. **Write the connectivity specification** from your design intent, not from the schematic ([METHODOLOGY.md](METHODOLOGY.md)).
2. **Export the netlist**: `kicad-cli sch export netlist --format kicadsexpr -o design.net design.kicad_sch`. For manufacturing checks, export the BOM, placement and fabrication files you actually send.
3. **Write `project.yaml`**, naming those files, and **`requirements.yaml`** ([VERIFICATION.md](VERIFICATION.md)). [`examples/sensor_frontend/requirements.yaml`](../examples/sensor_frontend/requirements.yaml) shows most requirement kinds.
4. **State what a simulation needs**: which model stands for each part, its pin order and pin roles and supply range, the sources and the loads at open connectors, part ratings and tolerances. For placement, state your assembler's reference points and zero rotations.
5. **Run `verify`** and read the reasons. Anything not verified or indeterminate names what is missing. Fill it in from data sheets and notes, then run again. A few rounds of this are normal.
6. **Run `coverage`** on the parts and nets that matter, and follow `recommend`.

## Exit status

| Command | 0 | 1 | 2 | 3 |
|---|---|---|---|---|
| `check` | no differences | differences | usage or input error | |
| `mutate` | done | differences before any mutation, or a score below `--fail-under` | usage or input error, or nothing to score with `--fail-under` | |
| `verify` | every requirement passes | something fails | input error | nothing fails, something not verified or indeterminate |
| `status` | the report still describes the files | something needs a new run | input error | |
| `coverage` | every requirement was evaluated and passes before mutation | project files changed during the run | not started | done, but incomplete: something didn't pass before mutation or wasn't evaluated, nothing ran, or the run was cancelled |
| `recommend` | the report was read | | it couldn't be read | |

A 0 from `coverage` says the campaign was complete, not that every defect was detected.

## What it doesn't do

A pass covers the stated requirements, in the stated scenarios, with the stated models and conventions. It isn't a certification that a board works, is safe or can be assembled, and nothing here replaces a design review or testing hardware. Read the [limitations](LIMITATIONS.md) before relying on a result.
