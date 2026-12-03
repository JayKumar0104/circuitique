# Requirement verification

`check` compares connectivity, values and footprints. `verify` answers a wider question: which of the requirements I wrote down does the actual design meet, and which of them has nothing really evaluated? It runs several engines, some of them external programs, and keeps their answers apart.

## Files

A project is described by two YAML files, in addition to the specification. `project.yaml` names the actual design files, with paths relative to its own directory:

```yaml
circuitique_project: 1
name: rc_filter
intent: requirements.yaml
artifacts:
  spec: spec.yaml            # connectivity specification (see METHODOLOGY.md)
  schematic: rc.kicad_sch
  netlist: rc.net
  board: rc.kicad_pcb
  bom: fab/bom.csv
  kicad_pos: fab/pos.csv     # KiCad's position export
  placement: fab/assembly.csv   # the file the assembler receives
  gerbers: fab/gerbers       # directory; add drill: if the drill files are elsewhere
  ipc356: fab/board.ipc
```

`requirements.yaml` states what the design should do, as structured entries with a `kind` and its parameters. Free text such as `text` and `source` is reported but not interpreted. Like the specification, the file has to be written without reading the design, otherwise it repeats whatever mistakes the design contains.

```yaml
circuitique_intent: 1
source: design notes, section 2
models:
  J*: {expect_symbol: "Connector_Generic:*", open: true}
scenarios:
  bode:
    ground: J1.2
    sources: {VIN: {kind: V, plus: J1.1, minus: J1.2, dc: 0 V, ac: 1 V}}
    analysis: {type: ac, start: 10 Hz, stop: 100 kHz, points_per_decade: 50}
requirements:
  - {id: S1, kind: structure.netlist, text: connections and values}
  - {id: F1, kind: sim.ac_cutoff, scenario: bode, at: R1.2, reference_frequency: 10 Hz,
     direction: low_pass, min: 150 Hz, max: 170 Hz, text: "cutoff 1/(2 pi 10k 100n) = 159 Hz"}
```

```sh
circuitique engines                                   # what can be evaluated on this machine
circuitique verify project.yaml --json r.json --html r.html
circuitique status project.yaml r.json                # is that report still about these files?
```

External programs are found on `PATH` or through `CIRCUITIQUE_KICAD_CLI` and `CIRCUITIQUE_NGSPICE`. kicad-cli runs with a private configuration directory (seeded with your library tables, or KiCad's own) and the C locale; everything else, `HOME`, `TMPDIR` and `PATH` included, comes from the environment Circuitique runs in. `python -m pip install ".[stats]"` adds the sampler used by `stat.violation_rate`. Everything is optional: what can't be run is reported as not verified.

Exit status of `verify`: 0 all requirements pass, 1 at least one fails, 2 input error, 3 nothing fails but something was not verified or indeterminate.

## Verdicts

| Verdict | Meaning |
|---|---|
| pass | the engine ran to completion on the current files and the requirement holds |
| fail | it was evaluated and does not hold |
| indeterminate | it was evaluated, but the result doesn't decide it (too close to the limit for the numerical uncertainty, a model outside its stated range, a rule switched off in the project) |
| not verified | nothing evaluated it: the tool is missing, an input is missing, a part has no model, the output was incomplete |
| not applicable | the requirement doesn't apply |

Engine status, verdict and evidence validity are separate fields in the report. An engine exiting with 0 isn't a pass: the runner downgrades any pass whose job didn't complete or whose evidence isn't valid, and withdraws passes that rest on an exported file (netlist, BOM, placement, fabrication set) found not to match its source. If the project names a source and nothing shows that the exported file matches it, the run is incomplete even when every requirement passes.

## Engines and requirement kinds

| Engine | Kinds | Needs |
|---|---|---|
| structural | `structure.netlist`, `structure.board` | nothing |
| kicad | `erc.clean`, `drc.clean`, `drc.connected`, `drc.parity`, `artifact.netlist_current`, `artifact.bom_current`, `artifact.placement_current`, `artifact.fabrication_current` | KiCad (`kicad-cli`) |
| ngspice | `sim.voltage`, `sim.current`, `sim.power`, `sim.ac_gain`, `sim.ac_cutoff`, `sim.tran_value`, `sim.tran_bounds`, `sim.settling_time`, `sim.overshoot`, `sim.dc_sweep_bounds`, `rating.voltage`, `rating.power`, `rating.current`, `sim.deck_matches_kicad` | ngspice |
| manufacturing | `mfg.bom_consistency`, `mfg.bom_intent`, `mfg.placement_rows`, `mfg.placement_position`, `mfg.orientation`, `mfg.edge`, `mfg.board_size`, `mfg.keepout`, `mfg.fab_files` | nothing |
| statistics | `stat.violation_rate`, `stat.corners`, `fault.response`, `fault.coverage` | ngspice, and spicefault for sampling |

The two examples use most of them; [`examples/sensor_frontend/requirements.yaml`](../examples/sensor_frontend/requirements.yaml) is the best reference for how each kind is written. Unknown or misspelled parameters are errors.

### KiCad

ERC, DRC and parity are KiCad's. A finding fails the requirement unless the requirement waives it with a reason (`waive: [{type, match, reason}]`). An exclusion or an ignored rule in the KiCad project is not a waiver: exclusions still count, a lowered severity is judged by KiCad's default, and a rule that was switched off makes a clean result indeterminate (`accept_ignored`, `accept_relaxed: true` and `default_rules: accept` say that it's intended). KiCad silently drops a `.kicad_dru` file with a mistake in it, so a rule that must report something is added to a copy first, to see whether custom rules take effect. Library findings about libraries this KiCad doesn't have are indeterminate rather than failures. The `artifact.*` kinds export again and compare, with the same export options stated in the requirement.

### Simulation

The circuit that is simulated comes from the netlist, never from the specification. Resistors, capacitors and inductors from KiCad's `Device` library are taken with their actual values. Every other part needs a binding in `models`, and the binding applies only if the actual part is the one it expects:

```yaml
models:
  U1:
    expect_value: MCP6001-OT
    include: models/opamp.lib
    subckt: GENERIC_OPAMP
    pins: ["3", "4", "5", "2", "1"]     # actual pin numbers in the order of the model's ports
    source: behavioural model, not a vendor model
    fidelity: single pole, no slew limit
    valid_range: {voltage: [{between: ["5", "2"], min: 1.8 V, max: 6 V}]}
    assumes: [E1]                       # requirements this model is simply given the answer to
```

A connector or test point is bound with `{expect_symbol: "Connector_Generic:*", open: true}`; if its value says more than the symbol's name (a part number, a description), add `expect_value` or `expect_field`, so that the binding can't quietly cover another part. If parts from `Device` aren't recognised ("the netlist does not show that library 'Device' is KiCad's stock library"), the netlist was exported without KiCad's symbol library table; export it from a KiCad with its default tables, or bind the parts with `primitive` and `expect_value`.

A part without a matching binding makes every requirement of the scenario not verified.

A model outside its `valid_range` gives an indeterminate result, and so does a pass of a requirement the model `assumes`. Each analysis is run a second time with a finer step to estimate the numerical error, and a value closer to its limit than that error is indeterminate. A behavioural model often works on without power, so a part with supply pins needs the supply range its model was made for, stated as in the example and excluding zero, and every pin of a subcircuit model needs a known role (see *Supported domain* below). Pin order and roles in a binding can't be checked by the tool, so they have to come from the data sheet.

Some kinds need more than a limit:

- `sim.current` judges the magnitude unless a `pin` or `sign: signed` is stated.
- `sim.ac_cutoff` is measured against the response at `reference_frequency`, which has to be in a flat part of the passband and at most 60 dB below the source (`min_reference` lowers that). Where the response jumps in phase between two sweep points, too fast for the sweep to follow, the scenario is run again with four and then sixteen times the points per decade (never above 2000), and the result says so.
- `rating.voltage` of a polarised capacitor also fails on more than 0.5 V of reverse voltage (`reverse_max`).
- `sim.tran_bounds`, `rating.*` and `sim.dc_sweep_bounds` take a window as `from` / `to`. A sweep requirement without one can't pass, because shortening the sweep would otherwise quietly shorten the requirement.
- `sim.settling_time` and `sim.overshoot` take `after` / `until`. Overshoot is how far the signal goes beyond the value it settles at by the end of the window, as a share of the step it makes; a settled value a little off `final` (a gain error, a part at the end of its tolerance) is no overshoot.
- A fault or sample is only compared with requirements that pass nominally, and a timed fault needs an `until` unless the requirement also holds with the fault present from the start.

Operating points and transient states are disturbed slightly to see whether the circuit returns to them, so an op-amp with swapped inputs isn't judged at an equilibrium it would never hold. A state is called unstable only if the disturbance grows; if stability can't be established either way, the requirements that rest on it are indeterminate. That only sees the dynamics the models contain. `stability: assumed` in a scenario switches the check off for circuits that are meant to oscillate or latch, and says so in every result. Model files are read strictly: `.include`, `.lib`, `.control` and shell access, POLY sources and LTspice extensions are refused, because ngspice would misread some of them without a word.

A source has to do what the scenario says: a sine, pulse or pwl in an analysis that isn't a transient needs an explicit `dc`, a pulse has to reach its level and a sine complete a period before the end, and a `dc` value may not contradict the shape or lie outside the sweep. Otherwise the scenario's requirements aren't verified. Quantities that an analysis makes zero (capacitor current, inductor voltage at an operating point) never pass, and neither does a result with a model's output outside its supply, unless the binding states a range for that pin.

Scenarios state the ground pin, sources, loads and one analysis (`op`, `ac`, `tran` or `dc`). Anchors are pins (`J1.2`) of the actual design.

Nodes without a DC path to ground leave the operating point undefined, and the scenario's requirements aren't verified. The report then says, for each group of such nodes, which pins are attached, why none of them gives a path (a capacitor, a connector the scenario leaves open, a part bound open, a model pin without a path) and where the gap lies:
- In the scenario: a connector is left open; state a load there, such as `loads: {J4_T: {kind: R, a: J4.T, b: J2.1, value: 10 Mohm}}` with your own value.
- In the bindings: a part that would conduct isn't simulated.
- In the netlist itself: there is no resistor or source path, so leakage that the models leave out would set the level.

A node held only through diode or transistor junctions is named when the fine and the coarse run disagree on it, which is what makes such a result indeterminate. None of this changes a verdict.

### Supported domain

In short: requirements on the operating point, DC sweeps, AC response and transients of circuits built from bound models whose pin roles and supply ranges are established (dividers, filters, amplifier stages with DC feedback, comparators, regulators through behavioural models, transistor and diode stages). Anything else keeps its numbers but gets no verified verdict, and the reason says which fact is missing.

Every simulated result keeps five things apart, in the JSON report (`evaluation`), the text report (`basis:`) and the HTML report and interface:

1. **execution**: ngspice ran, converged and wrote a complete result, and the read-back and the second, finer run agree;
2. **measurement**: the numbers. They are always kept; where there is no verdict they are labelled simulation output, never styled as a pass;
3. **model applicability**: every model that matters is used inside what it was made for, and the facts needed to know that come from the design and the bindings;
4. **scenario validity**: the stimuli and the analysis exercise what the requirement asks about;
5. **the limits**: within or violated.

A pass needs 1, 3 and 4. A failure stands unless something could have made the number itself wrong: a model outside what it was made for can fail a requirement as easily as pass it. A gap that only leaves part of the requirement unexamined (tolerances that weren't covered, a window that ends before the response) withholds the pass and leaves a failure, because what was simulated is a case the requirement covers. Everything else is indeterminate, with the number kept, the missing fact named and how to state it.

The facts a verdict needs:

| Fact | Where it comes from | How to state it when it's missing |
|---|---|---|
| what each pin of a subcircuit model is for | the symbol's pin types (input, output, power_in, no_connect, ...); passive or no type says nothing, except on a part with two pins, which is passive | `roles: {"3": input, "4": input, "1": output, "5": supply, "2": ground}` in the binding; also `biased_input`, `open_collector`, `open_emitter`, `passive`, `nc`. The reason suggests roles from the model's port names and the pin names; `nc` is refused for a pin bound to a model port, because the model uses every port |
| the supply the model was made for | `valid_range` with a minimum above 0 V | add it to the binding |
| what feeds every supply and input pin | the design: a path to ground that doesn't run through the model itself | connect the pin; an input the part really biases itself (a timer's control pin) is `biased_input` |
| the stated tolerance of a part | its `Tolerance` field, or the intent's `tolerances` | write it as a percentage |
| that the board is the circuit that was simulated | `drc.connected`, `drc.clean` and `drc.parity` (or `structure.board`) requirements | add them |

Without one of the first three facts the result is indeterminate whatever the numbers say, a failure included. Without the tolerance only the pass is withheld. The board is below.

Pin names (VCC, GND, V-) are only hints: they are used to find more problems, never to establish a role. Diodes and transistors bound with `model` and `type` need no roles.

Outside the supported domain, so indeterminate whatever the numbers say:

- a model outside its stated range, or an output beyond its supply;
- a pin fed by nothing but the model;
- a result of an amplifier without DC feedback that rests on the model's zero offset. The analysis is run again with 1 mV of either sign at each of its inputs, as a real part's offset; where the verdict changes, the value lands on the other side of a limit, or it follows the offset while the model leaves its range, the result is indeterminate. So an integrator resting at exactly 0 V is indeterminate, while a comparator whose inputs are apart at the time judged, or an integrator whose starting state the scenario states, is decided;
- a state not known to be stable (anything meant to oscillate is outside the domain);
- a supply coming up from 0 V through a model whose range starts above it.

Not exercised, so no pass (a failure stands): a window whose only change of the scenario begins in its last tenth, such as an edge at the very end of the run; a quantity the analysis makes zero or a source of the scenario holds; nothing arriving at the probe; an initial condition read back; a sweep requirement without `from` and `to`; a model that `assumes` the requirement.

Stated tolerances are covered automatically. A pass at the netlist's values isn't a pass of the part that will be fitted, so every toleranced part that can move the value is simulated at both ends of its tolerance, and the corner towards each limit too. Every value simulated is compared with both limits, and one beyond a limit is a failure: the tolerances allow that combination. Where both ends of a part move the value the same way, its extreme lies inside the range, where no corner is simulated, and the pass on that side is withheld (`stat.violation_rate` samples the inside); where a corner doesn't agree with the single changes added up, too. Parts joined to what is measured only through nodes a source holds don't count; more than 40 parts that can move the value withhold the pass. In an operating point or a DC sweep only resistors vary, because capacitors and inductors don't enter the result. A requirement that a `stat.violation_rate` or `stat.corners` names in `of`, or that states `tolerances: nominal`, is about the netlist's values: its tolerances are judged there, or not at all. Sources, loads, temperature and model outputs don't vary: a regulator model that `assumes` its output gives that one value, not the range its requirement allows.

A simulation is evidence about the netlist. Where the project names a board, a pass holds for the board only if its copper implements that netlist. If `drc.connected`, `drc.parity` or `structure.board` fails, or KiCad's DRC finds copper joining two nets, simulated passes are withdrawn and failures stay (`board: differs`). If nothing shows it either way, every simulated result keeps its verdict as one about the netlist and says so (`board: not established`), and the run's outcome is incomplete.

Ratings compare a simulated stress with data you supply: an entry in `components` with its source, or a field of the actual part (`rating_from: field`). Without that data the requirement isn't verified. With `components`, `basis` says which limit is meant, since they aren't interchangeable:

```yaml
components:
  C1:
    expect_value: 10uF
    source: manufacturer's data sheet, table 3
    voltage: {absolute_maximum: 25 V, recommended: 20 V, derating: 80 %}
requirements:
  - {id: RV1, kind: rating.voltage, scenario: high_line, part: C1, basis: derated}   # or absolute_maximum, recommended
```

### Tolerances and faults

`stat.violation_rate` draws component values from distributions you state, simulates each draw and compares an exact confidence interval with the accepted rate. A sample that couldn't be simulated counts against the result. `stat.corners` runs every combination of the tolerance limits and checks whether the response is monotonic in between. `fault.response` asks whether given requirements notice a fault (`expect: detected`) or survive it (`expect: tolerated`), and `fault.coverage` lists which single opens, shorts and drifts they notice.

```yaml
tolerances:
  "R*": {dist: uniform, from: field, source: Tolerance field of the part}
  "C*": {dist: normal, tolerance: 10 %, sigma_at_limit: 3, source: assumption}
  correlation: [{parts: [R2, R3], coefficient: 0.9, source: one array}]
faults:
  R1_open: {open: R1.1}
  OUT_short: {short: [J3.2, J3.3], resistance: 1 ohm, time: 1 ms, until: 1.2 ms}
requirements:
  - {id: M6, kind: stat.violation_rate, of: E6, samples: 300, seed: 1, max_rate: 2 %, confidence: 95 %}
  - {id: C6, kind: stat.corners, of: E6, parts: [R1, C3]}
  - {id: F1, kind: fault.response, of: [E6], faults: [R1_open], expect: detected}
```

The distributions are your claim, the sampled extremes aren't worst-case bounds, and only resistors, capacitors and inductors vary. [`requirements_tolerance.yaml`](../examples/sensor_frontend/requirements_tolerance.yaml) is a complete example.

### Manufacturing

Coordinates mean nothing without a convention. `manufacturing.placement` states the frame (origin, axis direction, units, rotation sense), which point of each part the file gives, where the assembler's zero rotation is for each part, and how far a row may be off:

```yaml
manufacturing:
  placement:
    convention: conventions/assembler.yaml   # optional, can be shared between projects
    origin: drill_origin
    point: anchor                  # for the parts nothing below covers
    rotation_zero: footprint       # the assembler's zero rotation is the footprint's, for the parts nothing below covers
    tolerance: 0.05 mm
    rotation_tolerance: 0.5 deg
    groups:
      - match: {footprint: "Connector_*:*"}
        point: pad_centre
        tolerance: 0.5 mm
        source: the assembler's placement accuracy for through-hole parts, from its guide
    parts:
      J3: {point: pad_centre, rotation_offset: 270, source: the assembler's preview of J3}
```

For every part and every field, the first of these that states it wins: the part, a group, the convention file's parts, its groups, its default, the placement block. Two entries at one level that disagree leave the part uncompared. For a part on the bottom, `bottom: {offset: part_frame}` says that its zero-rotation offset turns with the part when it's flipped, and `file_frame` that it's added in the file's frame. Under a negated or mirrored bottom rule the two differ by 180 degrees for offsets of 90 or 270, so without that statement such a part's rotation isn't compared. Nothing is assumed: a part whose reference point or zero rotation nobody states isn't compared in that respect, and the requirement can't pass. Assuming a zero rotation would let rows exported with KiCad's own rotations through, a common mistake in these files.

Tolerances are the requirement author's and come from the requirement file only; a rotation tolerance nobody states is 0.1 deg. Where a part's tolerance is so wide that a row at the footprint anchor would pass too, the result says so.

A convention file says once what an assembler does, and how each statement is known (`status: documented` with a `reference`, `derived`, or `user`):

```yaml
circuitique_convention: 1
name: assembler X, top side
source: assembler X, placement guide, issue 3
frame: {y_axis: up, units: mm, rotation: ccw}
groups:
  - {match: {footprint: "Package_SO:SOIC-*"}, rotation_offset: 270, status: documented, reference: "placement guide, issue 3, table 2"}
```

Each row in the result gives the expected and observed position and rotation, the difference, the tolerance used and where it came from, and where the point and the zero rotation came from and with what status. The tool doesn't check a reference or a status; it reports them. Through-hole connectors are the usual trap: KiCad's position file gives the anchor (pin 1 for most headers), while assemblers normally want the body centre.

`mfg.board_size` compares the extents of the outline. With `orientation: either`, width and height may be exchanged, as for a board drawn a quarter turn from the stated orientation; that still compares extents, not shapes. Overhang, orientation and keep-outs are checked against what the requirement file states. None of this shows that a board can be assembled or that a connector is mechanically supported.

## Evidence

Each engine's results carry an identity: hashes of the design files it read, of the files those were exported from, of rule files and project libraries, of the requirement, project and model files, the engine version, its configuration and Circuitique's own code. `status` compares that with the files as they are now. Any difference makes the evidence stale; nothing is reused because a change looks local. The library files a project brings along, its library tables and your global KiCad tables are included; the contents of KiCad's own stock libraries are not.

## Coverage

```sh
circuitique coverage project.yaml --max-per-operator 1 --workers 2 --json coverage.json
```

`mutate` tests the structural comparison on in-memory copies. `coverage` goes further: it makes defects in copies of the actual files, carries design defects through every export, confirms each one with a check that doesn't use the engines being judged, and runs all engines on it. The result is a matrix of what each check detects, misses, can't evaluate or is blind to, together with false alarms on harmless changes, defects nothing detected, requirements that never failed on any defect, and facts about the design whose change nothing noticed. A check that merely stops vouching for a result is listed as withheld, not as a detection. Whether a check is in scope is decided before the run, from what it declares to examine and which files it reads, so a check that happens to react to something else is counted apart.

A requirement that doesn't pass on the unmutated project can't detect anything, and the report starts by listing those. A connectivity or footprint defect can't be carried into a routed board without laying it out again, so for those the board and everything made from it are left out rather than credited.

Exit status: 0 done, 3 done but some requirement didn't pass to begin with or wasn't evaluated, nothing ran or the run was cancelled, 1 the project changed during the run, 2 not started.

The counts depend on which operators apply to the project. They say what happened to those mutants and nothing about defects that weren't tried. A campaign takes minutes to tens of minutes; `--checkpoint` lets it be resumed. A checkpoint is trusted like the program's own memory, so don't use one that came with somebody else's project; the interface keeps its own and drops it when it stops.

A campaign can be aimed at what matters instead of a random sample:

```sh
circuitique coverage project.yaml --select part=RF1,RG1 --select operator=value_*         # the gain resistors
circuitique coverage project.yaml --select pin=U1.3 --select operator=pin_disconnected    # one input pin left unconnected
circuitique coverage project.yaml --select part=D1 --select operator=polarity_reversed
circuitique coverage project.yaml --select part=J3 --select artifact=placement --engine manufacturing
```

A selector is `KEY=VALUE[,VALUE...]`, with `operator`, `category`, `part`, `pin`, `net`, `footprint`, `pad`, `artifact` (the file that is wrong), `requirement` or `scenario` (for changes of the requirement file) as keys. Values are globs. The values of one selector are alternatives, and every selector must hold. Every value has to name something the project has, so a typing error stops the campaign before anything runs. With a selection, every matching target is tried unless `--max-per-operator` says otherwise. `--engine` runs only the engines named, and the campaign then ends with exit status 3, since the other engines' requirements weren't evaluated. The project file can keep named selections for `--target`, and the parts that matter most, which come first among recommendations of equal weight:

```yaml
coverage:
  targets:
    afe: {select: {part: [RF1, RG1, C3, C4]}, engines: [structural, ngspice], text: gain and filter of the front end}
  critical: {RF1: sets the gain}
```

What each mutant changes is known before it is made only as far as its operator can tell: a deleted wire names no pin or net, so `pin=` and `net=` never select one. `pin_disconnected` pulls the wire end off one schematic pin. It is made only when a selection asks for it, and KiCad's own netlist export has to show that pin, and only that pin, moved. A selected mutant counts only if the independent check confirmed a change of what was selected, and a selected part, pin, net, footprint or pad that made no mutant is named, with the reason. The report of a targeted campaign states the selection and that its counts are about those mutants alone. Without a selection, a campaign is the same as before.

## Recommendations

```sh
circuitique recommend coverage.json --project project.yaml
```

reads a coverage, `mutate` or `verify` report and lists what to establish next, and why:
- an unstated value, footprint, connection or rating whose change nothing noticed;
- parts no placement requirement covers;
- a BOM column nothing compares;
- a file nothing shows to be current;
- a rating whose scenarios never reach the stress;
- a result withheld on a missing model or scenario fact;
- a requirement that never failed on any mutant it could have seen.

Each comes with the evidence, the kind of requirement that would examine it, a template whose values are placeholders, and a targeted coverage command to test the new requirement once it's written (capped at four mutants per operator when it names no part, pin or net). Gaps seen on mutants or in results come first, ordered by how many defects nothing noticed; suggestions from the project file alone come after them, and so do exclusions you made on purpose. Coverage and verify reports carry the same list.

None of this states a value or changes a verdict. The intended value has to come from the design intent, a data sheet or the assembler, never from the design: a value read from the schematic passes whatever the schematic says.

## Interface

```sh
circuitique gui path/to/project.yaml
```

opens a local page (this machine only, protected by a token, no external resources) for editing requirements and specifications, running engines and campaigns (all of them, or the parts, pins, nets and operators you name), and reading results and recommendations. The specification editor can import references and pin numbers from the netlist to save typing, but never connections or values, because a specification read from the design verifies nothing.
