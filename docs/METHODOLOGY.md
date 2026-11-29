# Methodology

CircuitVerify applies three ideas. None of them is new; the tool packages them so they are cheap to use.

## 1. An independent specification

The specification (`spec.yaml`) states what the circuit *should* be: which parts exist, optionally their values and footprints, and which pins are on the same net.

```yaml
parts:
  R1: {value: 10k, footprint: "Resistor_SMD:R_0603_1608Metric"}   # value / footprint are optional
  J1: {}
nets:
  SIG_IN: [J1.1, R1.1]          # net name -> REF.PIN list (the name is a label for humans)
  GND:    [J1.2, R1.2]
options:
  compare_net_names: false      # default: names are not compared
  ignore_parts: ["FID*", "H*"]  # fnmatch globs: may exist in the design without being in the spec
  ignore_pins: []               # fnmatch globs over REF.PIN
```

The value of the check comes entirely from the specification being written **separately** from the design: from a written circuit description, a reference design, a datasheet application circuit or a sketch, and ideally by a different person or at a different time than the schematic. A specification generated from, or copied out of, the netlist agrees with the netlist by construction and verifies nothing.

Every pin of a listed part that the specification does not mention is expected to be unconnected. Values and footprints are checked only for parts where the specification states them; a part with no stated value can have any value.

## 2. Comparison as partitions of pins

A net is a set of pins that are electrically common. `check` compares the **partition** of pins into nets in the specification with the partition in the netlist; net names are optional because a rename does not change the circuit. For each pin the check classifies the difference:

| Finding | Meaning |
|---|---|
| `missing_part` / `extra_part` | part in the spec but not the netlist, or the reverse (except `ignore_parts`) |
| `value_mismatch`, `footprint_mismatch` | stated value or footprint differs (values are compared tolerantly: `4k7` = `4.7k`, `100nF` = `0.1uF`; a unit stated on both sides must agree, so `4.7kF` differs from `4.7kΩ`, while `4.7kΩ` equals `4.7k`; numbers beyond 1e-15..1e15 are compared as text; a footprint with no library prefix in the spec matches on the name part) |
| `missing_pin` | a pin the spec puts on a net is unconnected (open) in the netlist |
| `extra_pin` | a pin the spec lists nowhere is connected in the netlist |
| `moved_pin` | a pin is on a different net from the spec's, in a net that belongs to other pins |
| `merged_nets` | two or more complete spec nets are one net in the netlist |
| `split_net` | one spec net is spread over several netlist nets |
| `net_name_mismatch` | only with `compare_net_names` / `--compare-net-names` |

Pins of missing or extra parts are left out of the pin comparison so one missing part is one finding, not many.

How the differences are labelled is a diagnostic heuristic; the check fails whenever the partitions differ. A whole spec net (even a single pin) that ends up inside another net is a `merged_nets`; a piece of a spec net that joins a *larger* net of other pins is reported as `moved_pin` for each of its pins (it is then a split and a merge at once, and only the moved pins are named); a piece that forms a net of its own is a `split_net`. Use the finding text to find the difference; do not rely on the label to classify it.

Net identity: a netlist whose net records repeat a name or a code, or whose two different nets would both be called `A` once the leading `/` is removed (`A` and `/A`), is rejected as ambiguous (exit 2) instead of being compared. Spec net names are normalised in the same way as netlist names (`/A` and `A` are the same name).

With `--pcb`, the board is compared with the netlist: every numbered pad's net against the netlist's net for that pin (`pad_net_mismatch`, `pad_missing`), footprints present on one side only (`board_missing_part`, `board_extra_part`), and footprint identifiers (`board_footprint_mismatch`). Exemptions, all tested: a board-only footprint is reported (`board_extra_part`) only if one of its numbered pads carries a net, so mounting holes and fiducials are ignored automatically; a netlist part whose footprint field is empty gets no footprint-identifier comparison; pads without a number are skipped; a part matched by `ignore_parts` is exempt from the board comparison **unless the spec names it** (a specified `U1` missing from the board is reported even with `ignore_parts: ['U*']`); `ignore_pins` exempts the matching pads. This is the same idea as KiCad's schematic-parity DRC, applied to files rather than a live project, and stamped with file hashes.

## 3. Design identity

`circuitverify hash` records the SHA-256 and size of each input, the tool version, the `kicad-cli` version when available, and the UTC time (`SOURCE_DATE_EPOCH` is honoured). Every report embeds this manifest. A result is therefore a statement about particular files; if a file changes, its hash changes and the old result no longer applies. CircuitVerify does not sign or store results; keep the JSON with the design.

## 4. Mutation testing: measuring the checks

A passing check might be a weak check. `mutate` takes the baseline design (which must pass), applies **one** fault at a time to an in-memory copy, re-runs the checks, and counts a mutant as *detected* if at least one finding appears.

Operators (all deterministic; seeded choices where a target must be picked; at most `--max-per-operator` mutants per operator, sampled by seed when more exist):

- `pin_swap`: two pins of one part exchange nets (pairs on the same net are skipped).
- `pin_moved`: one pin moves to another existing net.
- `pin_open`: one pin is disconnected.
- `nets_merged`: two nets are joined.
- `net_split`: a net is cut into two non-empty parts.
- `value_changed`: a value is multiplied by ten (numbers) or loses its last character (text).
- `footprint_changed`: a footprint is replaced by another one in use.
- `part_removed`, `part_added` (an extra resistor bridging two nets).
- Board (`--pcb`): `pad_net_changed`, `pad_net_cleared`, `pad_swap`, `board_footprint_removed`, `pad_removed`.

Netlist mutants are judged by the specification-versus-netlist check only. Board mutants are judged by pad parity on an unmutated netlist. (If netlist mutants were also compared with the unmutated board, most connectivity mutants would be "detected" by parity alone and the score would say nothing about the specification. Value-only and footprint-only netlist mutants would still not be seen by pad parity; the statement that parity catches every netlist mutant would be false.)

### Genuine, equivalent and invalid mutants

Every mutant is classified before it is counted:

- **genuine**: a real change of connectivity, value, footprint or part list that a specification could notice. Only these are in the headline score, **genuine detected / genuine total**.
- **equivalent**: it changes nothing the specification can express. Two cases are recognised: the pin (or pad) partition into nets is unchanged (for example a swap between two single-pin nets), and the two pins (pads) of a two-terminal R, C, L or FB part are swapped, because a specification cannot know which end of such a part is which. The second rule assumes non-polarised parts; a polarised capacitor swap would be a genuine fault that this heuristic hides, so the equivalent mutants are **listed by name** in every report for review. Equivalent mutants that the checks flag anyway (the specification is pin-specific) are not counted as detections.
- **invalid**: the mutation left the model unchanged, so it did not apply.

Other limits stated beside every score: `part_added` mutants (an extra resistor between two nets) are detected by the new reference designator alone, since the pins of an unspecified part are not compared, so they say nothing about the bridging connection; the reports flag them. Targets (which pin, net or part, when more than `--max-per-operator` exist) are a seeded sample, not an exhaustive enumeration; the generator is a SHA-256 based sequence defined in `mutate.py`, so a seed gives the same mutants on every Python version (the standard `random` module does not promise that for `sample` and `choice`).

### Reading a score

- The score is `genuine detected / genuine total` for this operator set, this specification and this design. It measures how much of *this kind* of fault the specification would notice.
- Every undetected mutant is listed. Each one is either a genuine gap in the specification (for example, a value the specification does not state), or an operator effect the checks cannot see by design (for example, equivalent circuits). Read them; they are the useful output.
- A score of 100 % does not mean the design is correct, and a lower score does not mean it is wrong. It is not a probability of detecting real defects: real faults are not drawn from this operator set, and the set contains no rating, parametric or behavioural faults.
- Mutants that swap the two pins of a symmetric part (a resistor or capacitor) are electrically equivalent; they are classified as such and kept out of the score (see above) instead of inflating it.
