# Example circuit: single-supply op-amp buffer with an RC input filter

**Example only. This is a teaching example for Circuitique. It has not been
built, measured or reviewed as a real design, and its component values are not
claimed to be suitable for any purpose. `verify` simulates it with a generic
behavioural op-amp model, which is not physical validation.**

This text is the *source of truth* for `spec.yaml`, which was authored from it
and not generated from the KiCad files. The same author produced the
description, the specification and the design, so the specification's
independence is nominal. The KiCad schematic, board and netlist are the
*design under test*.

## Circuit

A signal arrives on a 3-pin header J1 together with a 5 V supply. It passes
through a first-order RC low-pass filter, is AC-coupled into a unity-gain
op-amp buffer whose non-inverting input is held at mid-supply by a resistor
divider, and leaves on a 2-pin header J2.

Nets (all names are labels used in the schematic; GND and +5V are power nets):

| Net | What it is | Connections |
|---|---|---|
| `SIG_IN` | signal from the source | J1 pin 1, R1 pin 1 |
| `GND` | ground | J1 pin 2, J2 pin 2, C1 pin 2, C2 pin 2, C4 pin 2, R3 pin 2, U1 pin 5 |
| `+5V` | supply | J1 pin 3, R2 pin 1, C4 pin 1, U1 pin 2 |
| `FILT` | filter node | R1 pin 2, C1 pin 1, C3 pin 1 |
| `INP` | op-amp non-inverting input | C3 pin 2, R4 pin 1, U1 pin 3 |
| `VBIAS` | mid-supply bias | R2 pin 2, R3 pin 1, C2 pin 1, R4 pin 2 |
| `OUT` | buffer output (also the inverting input: unity gain) | U1 pin 1, U1 pin 4, J2 pin 1 |

Parts:

| Ref | Function | Value | Footprint |
|---|---|---|---|
| J1 | input header: 1 signal, 2 ground, 3 +5 V | not specified | 2.54 mm 1x3 pin header |
| J2 | output header: 1 output, 2 ground | not specified | 2.54 mm 1x2 pin header |
| R1 | input series resistor of the RC filter | 10k | 0603 |
| C1 | input filter capacitor to ground | 10nF | 0603 |
| C3 | AC-coupling capacitor, filter node to op-amp input | 1uF | 0805 |
| R4 | op-amp input bias resistor to the bias node | 100k | 0603 |
| R2 | bias divider, upper (supply to bias node) | 100k | 0603 |
| R3 | bias divider, lower (bias node to ground) | 100k | 0603 |
| C2 | bias node filter capacitor to ground | 100nF | 0603 |
| U1 | op-amp, SOT-23-5, MCP6001R | MCP6001R | SOT-23-5 |
| C4 | supply decoupling, at the op-amp | 100nF | 0603 |

Op-amp pin use (SOT-23-5, pin numbers as in the KiCad 10.0.8 stock symbol for
the reverse-pinout MCP6001R, which this repository did not cross-check against
the manufacturer datasheet): pin 1 output, pin 2 positive supply, pin 3
non-inverting input, pin 4 inverting input, pin 5 negative supply (ground).
Note that the plain MCP6001 has a different SOT-23-5 pin order; that is the
kind of mistake an independently written specification exists to catch.

All two-terminal parts (resistors, capacitors) are listed by pin number only
because the specification is pin-specific; electrically R and C are symmetric.

Header J2's output is the op-amp output directly (no series resistor).

## KiCad checks on the example files (KiCad 10.0.8)

- ERC: no errors; one `lib_symbol_mismatch` warning for U1, because the symbol copy embedded in the schematic has the stock library's datasheet link removed on purpose (so no third-party URLs are committed).
- DRC with schematic parity: 0 violations and 0 parity issues. The board is only placed, not routed, so DRC lists the 19 unconnected (unrouted) connections.
- The files were produced by the helper scripts in `tools/` (not needed to use Circuitique) and checked with `kicad-cli`; they were not drawn by hand in the KiCad GUI.
