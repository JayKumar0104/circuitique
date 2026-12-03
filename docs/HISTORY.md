# History

Circuitique came out of a PCB project I was developing from a working breadboard prototype. Before manufacturing the board, I wanted a way to verify that the design actually matched the circuit I intended.

Circuitique generalizes one part of that project's verification tooling: comparing a netlist against an independent description of the circuit, then deliberately mutating the netlist to see whether the comparison notices. The small S-expression parser was adapted from the earlier code. Circuitique reimplements the rest and contains no files or design data from the earlier project. No board from that project was fabricated, assembled or physically qualified, so nothing here is evidence that a board works.

One of the main limitations also comes from there. The project's own netlist checker detected 124 of 127 mutations, and all three misses were changes to a capacitor's voltage rating. A netlist comparison that doesn't model ratings can't see those, and Circuitique's structural comparison doesn't either; its requirement checks (`rating.*`) can, where a stated scenario reaches the stress. (These figures are for the earlier checker, not Circuitique, and can't be reproduced from this repository.)

The tool was first released as CircuitVerify, which is the name the `v0.1.0` tag still uses.
