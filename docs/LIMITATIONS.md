# Limitations and failure modes

CircuitVerify is a connectivity checker with a self-test. Read this list before relying on a result.

## What a pass does and does not mean

1. **A pass means only** that, for the supplied files, the connectivity (and the stated values and footprints) equal what the specification says. It does not establish that the circuit works, is safe or can be manufactured.
2. **The specification can be wrong, or not independent.** A spec copied or generated from the design passes whatever the design contains. A spec written by the same person, from the same misunderstanding, shares the mistake. The bundled example's description, spec and KiCad files were all produced in one AI-assisted session; its independence is nominal and the example demonstrates the mechanics, not the independence.
3. **Component ratings are not checked.** There is no check of capacitor voltage ratings, resistor power, current limits, temperature, tolerances or dielectric. In the project this tool was derived from, the three faults its netlist verifier missed were all capacitor voltage-rating changes ([HISTORY.md](HISTORY.md)); CircuitVerify v0.1 would miss that class for the same reason. If a rating is encoded only in a field that the netlist does not carry, or in a value string the specification does not state, it is invisible.
4. **Values are checked only where the spec states them**, using exact-Decimal SI-prefix and unit normalisation (R/k/M/G infix implies ohms; p/n/u infix implies Farads; differing explicit units never compare equal); a value string does not tell you which part number or tolerance is fitted.
5. **Electrical equivalence is not understood.** Parallel / series reorderings, jumper pins, symmetric parts: the comparison is pin-specific. A functionally equivalent but differently wired design fails; swapped pins of a symmetric part are reported as moved pins.
6. **Mutation score is limited** to the operator set and the specification, see [METHODOLOGY.md](METHODOLOGY.md). Equivalent mutants (ONLY the swap of the two pins or pads of a non-polarised two-terminal R / C / L / FB part) are decided electrically and excluded from the score. Polarity is decided from all available evidence (netlist footprint/value/description/symbol, board footprint/value/description, and spec `polarized`/footprint/value); when evidence conflicts or a capacitor lacks non-polarised evidence, it is classified genuine, and diodes, LEDs, ICs, connectors and multi-pin parts are never equivalent. Limit: a polarised part carrying only a non-polarised footprint name and no polarised text or spec flag would still be mislabelled, so equivalents are listed by name for review. Equivalents flagged by pin-specific checks are listed as false alarms, not detections; partition-preserving swaps on multi-pin or polarised parts are genuine; `part_added` mutants are detected by the new reference alone; targets are a seeded sample. Mutants are made on the in-memory model derived from the netlist, not by editing the KiCad files, so they test the checker, not KiCad.

## Input handling

7. **Netlists only; no schematic reader.** Hierarchical sheets appear in the netlist with sheet-path net names (`/sheet/NET`); CircuitVerify strips leading `/` characters idempotently and rejects colliding names (`A` vs `/A`, `sheet/A` vs `/sheet/A`) in netlists, boards and specs. Specification net names for sub-sheet nets must be written as KiCad exports them when names are compared; when names are not compared (the default), only the pin partition matters.
8. **Unnamed and unconnected nets.** A net whose name begins with `unconnected-` is treated as "no net". KiCad's auto-named nets (`Net-(R1-Pad1)`) are ordinary nets. A design that intentionally names a net `unconnected-...` would be misread.
9. **Buses, differential pairs and net classes** are not understood; bus members are ordinary nets with their own names.
10. **Power symbols and global labels** merge nets by name in KiCad; the netlist already shows the result. CircuitVerify cannot tell you that two net names were joined by accident, only that the partition differs from the spec.
11. **Multi-unit symbols, DNP and "exclude from board" flags** are not interpreted. Parts marked do-not-populate appear as normal parts; a board whose DNP footprints are absent will report `board_missing_part`.
12. **Pad parity** compares net names as written in the board file. Pads with no number are skipped; several pads with one number must all carry the netlist's net. It does not check copper (tracks, zones, connectivity of routed copper) or that nets are actually routed.
13. **KiCad versions.** Only KiCad 10.0.8 netlist and board files have been used. KiCad 8 and 9 forms are handled in the reader and covered by synthetic fixtures only. File formats change between KiCad releases; a new release can break the parsers.
14. **Footprint names** are compared as strings (`Library:Name`), not by pad geometry; two differently named but identical footprints differ, and a renamed library entry with changed geometry does not.

## Process and software limits

15. **No signing or tamper evidence.** Hashes identify files; they do not prove who produced them or when.
16. **Pre-release software, written mostly with AI assistance**, exercised on one small example and synthetic fixtures. Expect defects; see the test results for what is actually covered.
17. **Not a substitute** for ERC, DRC, datasheet review, simulation, independent review or hardware testing.
