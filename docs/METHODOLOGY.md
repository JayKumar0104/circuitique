# Methodology

CircuitVerify applies three ideas. None of them is new; the tool packages them so they are cheap to use.

## 1. An independent specification

The specification (`spec.yaml`) states what the circuit *should* be: which parts exist, optionally their values and footprints, and which pins are on the same net.

```yaml
parts:
  R1: {value: 10k, footprint: "Resistor_SMD:R_0603_1608Metric"}   # value / footprint / symmetric / polarized are optional
  C1: {value: 10uF, polarized: true}                              # optional boolean (or 'polarised') for polarity conflict checks
  X1: {value: 1k, symmetric: true}                                # optional boolean to mark a non-stock two-terminal part symmetric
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
| `value_mismatch`, `footprint_mismatch` | stated value or footprint differs (the YAML spec loader treats all scalars as exact strings except explicit `null`/`~`/empty and YAML 1.2 `true`/`false`, so ratios like `1:10`, leading zeros like `010`, hex/binary text like `0x10`, and YAML 1.1 boolean-looking words like `yes`/`no`/`on` keep their written text; explicit YAML tags, merge keys, duplicate keys, cyclic aliases, container nesting deeper than 32 levels — including resolved alias chains — or expanded alias graphs exceeding 100,000 nodes, lone UTF-16 surrogates, non-finite float tokens, out-of-range plain scientific notation and oversized unquoted numeric literals exit 2. Values are then compared with an exact-Decimal SI-prefix normaliser under an explicit 100-digit Decimal context: `4k7` = `4.7k`, `100nF` = `0.1uF`, `4.7e+3` = `4.7k`; R / k / K / M / G infix implies ohms, p / n / u / µ / μ infix implies Farads, and explicit units on both sides must agree so `4.7kF` differs from `4.7kΩ` and `4n7` differs from `4.7nH`, while `4.7kΩ` equals `4.7k`; any value that cannot be parsed as a quantity — including ratios, leading-zero strings like `010`, non-finite text, strings over 64 characters or non-zero magnitudes outside `1e-15..1e15` — is compared strictly as exact text; a footprint with no library prefix in the spec matches on the name part) |
| `missing_pin` | a pin the spec puts on a net is unconnected (open) in the netlist |
| `extra_pin` | a pin the spec lists nowhere is connected in the netlist |
| `moved_pin` | a pin is on a different net from the spec's, in a net that belongs to other pins |
| `merged_nets` | two or more complete spec nets are one net in the netlist |
| `split_net` | one spec net is spread over several netlist nets |
| `net_name_mismatch` | only with `compare_net_names` / `--compare-net-names` |

Pins of missing or extra parts are left out of the pin comparison so one missing part is one finding, not many.

How the differences are labelled is a diagnostic heuristic; the check fails whenever the partitions differ. A whole spec net (even a single pin) that ends up inside another net is a `merged_nets`; a piece of a spec net that joins a *larger* net of other pins is reported as `moved_pin` for each of its pins (it is then a split and a merge at once, and only the moved pins are named); a piece that forms a net of its own is a `split_net`. Use the finding text to find the difference; do not rely on the label to classify it.

Net identity and strict record validation: a netlist or board whose net records repeat a name or code, or whose two different nets would have the same name once leading `/` characters are stripped (for example `A` and `/A`, `sheet/A` and `/sheet/A`, `/A` and `//A`, or `unconnected-x` and `/unconnected-x`), is rejected as ambiguous (exit 2) instead of being compared—including in a legacy board net table even when pads reference only one of the colliding nets. Every record at every parsed level of a netlist (`export`, `design`, `components`, `comp`, `libsource`, `fields`, `property`, `groups`, `variants`, `libparts`, `libpart`, `pins`, `pin`, `libraries`, `library`, `nets`, `net`, `node`) and board (`kicad_pcb` root, `footprint`, `pad`) must use an unquoted keyword matching an explicit, exact (case-sensitive) allow-list derived from KiCad's own board and netlist writers at 6.0.11, 7.0.11, 8.0.0, 8.0.9, 9.0.0, 9.0.9 and 10.0.8 (every accepted name and the writer versions that emit it are listed in [KICAD_RECORDS.md](KICAD_RECORDS.md), which a test keeps equal to the code); unknown record names, case variants (such as `Footprint` or `FOOTPRINT`), quoted keywords (such as `("node" ...)`), legacy `(module ...)` footprints, s-expression nesting deeper than 256, invalid escape sequences and lone UTF-16 surrogates are all rejected with exit 2 instead of silently skipped. Spec net names are normalised in the same idempotent way. A reserved `unconnected-*` net is treated as "no net" only when at most one distinct terminal carries it; if two or more distinct terminals share the same `unconnected-*` net name (in the netlist or on the board), it is treated as a real connection and compared.

With `--pcb`, the board is compared with the netlist: every numbered pad's net against the netlist's net for that pin (`pad_net_mismatch`, `pad_missing`), footprints present on one side only (`board_missing_part`, `board_extra_part`), and footprint identifiers (`board_footprint_mismatch`). Exemptions, all tested: a board-only footprint is reported (`board_extra_part`) only if one of its numbered pads carries a net, so mounting holes and fiducials are ignored automatically; a netlist part whose footprint field is empty gets no footprint-identifier comparison; unnumbered pads without a net are skipped (an unnumbered pad carrying a net is rejected with exit 2); a part matched by `ignore_parts` is exempt from the board comparison **unless the spec names it** (a specified `U1` missing from the board is reported even with `ignore_parts: ['U*']`); `ignore_pins` exempts the matching pads. This is the same idea as KiCad's schematic-parity DRC, applied to files rather than a live project, and stamped with file hashes.

## 3. Design identity

`circuitverify hash` records the SHA-256 and size of each input, the tool version, the Python version, the `kicad-cli` version when available, and the UTC time (`SOURCE_DATE_EPOCH` is honoured). Every report embeds this manifest, computed from the exact single-read byte snapshot that was parsed. A result is therefore a statement about particular files; if a file changes, its hash changes and the old result no longer applies. CircuitVerify does not sign or store results; keep the JSON with the design.

## 4. Mutation testing: measuring the checks

A passing check might be a weak check. `mutate` takes the baseline design (which must pass), applies **one** fault at a time to an in-memory copy, re-runs the checks, and counts a mutant as *detected* if at least one finding appears.

Operators (all deterministic; seeded choices where a target must be picked; at most `--max-per-operator` mutants per operator, sampled by seed when more exist):

- `pin_swap`: two pins of one part exchange nets (pairs on the same net are skipped).
- `pin_moved`: one pin moves to another existing net.
- `pin_open`: one pin is disconnected.
- `nets_merged`: two nets are joined.
- `net_split`: a net is cut into two non-empty parts.
- `value_changed`: numeric quantities are multiplied by ten (or divided by ten when ×10 would exceed `1e15`, or changed from `0` to `10` in the same prefix/unit, staying within the normaliser's 64-character and `1e-15..1e15` limits by trimming excess fractional precision or selecting an alternate valid magnitude when needed) while preserving any explicit or infix-implied unit (`4k7` -> `47kΩ`, `4n7` -> `47nF`, `0R` -> `10R`); if a quantity cannot be mutated within limits, the mutant is classified `invalid`. Non-quantity text loses its last character.
- `footprint_changed`: a footprint is replaced by another one in use.
- `part_removed`, `part_added` (an extra resistor bridging two nets; one bridge is generated per net, to a seeded partner net, so a design with exactly two nets gets both orientations of the same bridge and counts them twice, and other designs can repeat a pair; this is a known counting quirk of the generator and is not corrected).
- Board (`--pcb`): `pad_net_changed`, `pad_net_cleared`, `pad_swap`, `board_footprint_removed`, `pad_removed`.

After generating each mutant, `mutate` recomputes effective connectivity (including shared `unconnected-*` handling) and verifies that the mutant's actual change equals the operator's stated defect (and stays within value-normaliser limits). When a netlist edit leaves a single surviving pin on a formerly-shared `unconnected-*` net, that surviving pin is promoted to a fresh ordinary net so it does not disappear from effective connectivity; when a board edit cannot avoid unsharing a 2-pad `unconnected-*` net on another pad, or if any mutant otherwise diverges from its stated change, it is classified `invalid` with a reason and excluded from the score.

Netlist mutants are judged by the specification-versus-netlist check only. Board mutants are judged by the specification check on the unmutated netlist plus pad parity (netlist versus the MUTATED board). If netlist mutants were also compared with the unmutated board, any mutant that changes a pin's net, a footprint or a part would be "detected" by parity alone and the score would say nothing about the specification. (Parity compares pad nets, footprint names and part presence, so it would flag footprint-only and part-removal mutants too; value-only mutants are the ones it could not see.)

### Genuine, equivalent, ignored and invalid mutants

Every mutant is verified and classified before it is counted:

- **genuine**: a real change of connectivity, value, footprint or part list that a specification could notice. Only these are in the headline score, **genuine detected / genuine total**.
- **equivalent**: ONLY a `pin_swap` (or `pad_swap`) of the two terminals of a part where **ALL available evidence consistently** identifies it as a symmetric non-polar two-terminal part, AND that does not change anything an enabled check compares:
  - **Consistent positive identification (required):** the part must have exactly two pins in the netlist (and the same two numbered pads on the board if present) AND either:
    1. its netlist `libsource` is in the explicit stock non-polar allow-list (`Device:R`, `Device:R_Small`, `Device:R_US`, `Device:R_Small_US`, `Device:C`, `Device:C_Small`, `Device:L`, `Device:L_Small`, `Device:FerriteBead`, `Device:FerriteBead_Small`), **AND** the netlist `(libraries ...)` section maps that library nickname to a stock KiCad library URI (such as `${KICAD10_SYMBOL_DIR}/Device.kicad_sym` or a standard KiCad system symbol path, never a project-local or relative path), **AND** the netlist `(libparts ...)` section contains a matching entry with a non-polar description matching that passive family and exactly two pins matching the netlist pin numbers with `passive` pin types and symmetric non-polar pin names; OR
    2. the specification explicitly marks the part `symmetric: true`.
  - **No conflicting polarity, asymmetry, or opt-out:** `symmetric: false` or `polarized: true` (`polarised: true`) in the spec, or any polar or asymmetric indicator in ANY inspected field — `libsource`, matching `libparts` entry (description, pin count, pin names such as `+`/`-`/`−`/`A`/`K` or differing names, non-passive pin types), `(libraries ...)` URI, node `(pinfunction ...)` / `(pintype ...)` of every occurrence of the pin (a pin listed more than once with different metadata is itself contrary evidence), board pad `(pinfunction ...)` / `(pintype ...)` (a polarity label such as `+`/`-`/`−`/`A`/`K`/anode/cathode, a non-passive type, pads sharing a number with different metadata, or board metadata that differs from the netlist node's: a pad carrying metadata must carry exactly the netlist's), netlist footprint/value/description, board footprint/`Value`/`Description`/`descr`/`tags`, spec footprint/value — overrides equivalence and classifies the swap as **genuine** with an explicit reason.
  - **No change to compared properties:** when `--compare-net-names` (`options.compare_net_names: true`) is enabled, if swapping the two terminals exchanges the names of two nets that have no other compared pins anchoring their names, the swap changes compared net names and is classified **genuine**.
  - **Everything else is genuine:** project-local library mappings (even under nickname `Device`), missing `(libraries ...)` or `(libparts ...)` data, unknown or custom symbols without `symmetric: true`, stock parts outside the allow-list (such as `Device:Solar_Cell`, `Device:D`, `Device:LED`, `Device:C_Polarized`, `Device:Fuse`, `Device:Thermistor`), multi-pin parts, connectors, and polarised parts are always **genuine** regardless of reference designator prefix.
  - **Limits:** a polarised part that carries a stock non-polar symbol (e.g. `Device:C` or `Device:R`) with stock `libraries`/`libparts` metadata and no polarised footprint, text, pin names, `descr`/`tags` or spec flag would still be mislabelled, which is why all equivalents are **listed by name** in every report. Equivalent mutants are reported in two lists: *not flagged* (no check reports them) and *flagged by pin-specific checks* (the specification names pins, so a swap is reported as a moved pin; these are false alarms of a pin-specific specification, not detections, and are not in the score).
- **genuine**, in particular: every other change to the netlist or board, including a swap that keeps the partition of pins into nets on a multi-pin, polarised, or unverified part (for example `U1.1` and `U1.2` on two singleton nets `A` and `B`, which changes the circuit; it is detected only if net names are compared, `--compare-net-names`, or by board pad parity, and is an undetected genuine mutant otherwise).
- **ignored**: an otherwise genuine pin-level mutant (`pin_swap`, `pin_moved`, `pin_open`, `nets_merged`, `net_split`, `pad_net_changed`, `pad_net_cleared`, `pad_swap`, `pad_removed`) that (1) involves at least one pin excluded from the comparison by declaration (matched by `ignore_pins`, or on a part the spec does not list, which with a clean baseline means `ignore_parts`; on the board, the same exemptions as pad parity), where the involved pins are the pins whose net changed plus the other pins of the nets they leave or join, and (2) leaves exactly unchanged what the checks read about compared pins (with `--compare-net-names`: every compared pin's net name; without: the partition of compared pins into nets; on the board: every compared pad's effective net). Such a mutant cannot be detected by declaration, so it is listed (text and JSON `summary.ignored`, per-operator `ignored` counts) with its reason and left out of the score. A partially ignored mutant that changes what the checks read about any compared pin stays **genuine**. Equivalence is decided first: a swap that is equivalent stays equivalent.
- **invalid**: the mutation left the model unchanged (`applied: false`, not evaluated), exceeded supported normaliser constraints, or was applied and evaluated but produced an effective connectivity change that diverged from its stated single-fault operator (`applied: true`, `evaluated: true`); listed in both text and JSON with its exact applied/evaluated/flagged state and reason, and excluded from the score.

Other limits stated beside every score: `part_added` mutants (an extra resistor between two nets) are detected by the new reference designator alone, since the pins of an unspecified part are not compared, so they say nothing about the bridging connection; the reports flag them. Targets (which pin, net or part, when more than `--max-per-operator` exist) are a seeded sample, not an exhaustive enumeration; the generator is a SHA-256 based sequence defined in `mutate.py`, so a seed gives the same mutants on every Python version (the standard `random` module does not promise that for `sample` and `choice`).

### Reading a score

- The score is `genuine detected / genuine total` for this operator set, this specification and this design. It measures how much of *this kind* of fault the specification would notice.
- Every undetected mutant is listed. Each one is either a genuine gap in the specification (for example, a value the specification does not state), or an operator effect the checks cannot see by design (for example, equivalent circuits). Mutants confined to ignored pins are not in this list: they are classified ignored. Read them; they are the useful output.
- A score of 100 % does not mean the design is correct, and a lower score does not mean it is wrong. It is not a probability of detecting real defects: real faults are not drawn from this operator set, and the set contains no rating, parametric or behavioural faults.
- Mutants that swap the two pins of a symmetric part (a resistor or capacitor) are electrically equivalent; they are classified as such and kept out of the score, and when the pin-specific checks flag them they are listed as false alarms, not counted as detections.
