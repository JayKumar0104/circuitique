# Example design: 12 V input to 5 V sensor amplifier (`sensor_frontend`)

**Example only.** A demonstration design for Circuitique. It has not been built or measured, and it is not offered as
suitable for any purpose. `verify` simulates it with generic behavioural models, which is not physical validation.

This text was written first. `spec.yaml` was authored from it, not from the KiCad files, which were made afterwards.
Numbers below are calculations or stated requirements, not simulation results. Part limits marked *assumed* come from
general knowledge of the part and were not checked against a manufacturer data sheet for this example.

## 1. What it does

A 12 V supply comes in on a screw terminal, through a series Schottky diode (reverse-polarity protection), to a fixed
5 V linear regulator. The 5 V rail feeds an external sensor, an op-amp and a power LED. The sensor voltage is low-pass
filtered (R1, C3), amplified by 2 (U1, R2, R3) and sent through a series resistor and capacitor (R4, C5) to the output
connector.

## 2. Nets

| Net | Connections |
|---|---|
| `VIN_12V` | J1 pin 1, D1 pin 2 (anode) |
| `VIN_PROT` | D1 pin 1 (cathode), C1 pin 1, U2 pin 3 (input) |
| `+5V` | U2 pin 2 (output), C2 pin 1 (positive), J2 pin 1, J3 pin 1, U1 pin 5 (V+), C4 pin 1, R5 pin 1 |
| `GND` | J1 pin 2, J2 pin 3, J3 pin 3, U2 pin 1, U1 pin 2 (V-), C1 pin 2, C2 pin 2, C3 pin 2, C4 pin 2, C5 pin 2, R2 pin 2, R6 pin 2, D2 pin 1 (cathode) |
| `SENSOR` | J2 pin 2, R1 pin 1 |
| `SENSOR_FILT` | R1 pin 2, C3 pin 1, R6 pin 1, U1 pin 3 (+) |
| `FB` | U1 pin 4 (-), R2 pin 1, R3 pin 1 |
| `AMP_OUT` | U1 pin 1 (output), R3 pin 2, R4 pin 1 |
| `OUT` | R4 pin 2, C5 pin 1, J3 pin 2 |
| `LED_A` | R5 pin 2, D2 pin 2 (anode) |

## 3. Parts

| Ref | Function | Value | Tolerance | Voltage | Footprint |
|---|---|---|---|---|---|
| J1 | 12 V input: 1 = +12 V, 2 = GND | 12V_IN | | | 5.08 mm 2-pin screw terminal, Phoenix MKDS 1,5 |
| D1 | series Schottky, reverse polarity | SS14 | | 40V | SMA |
| C1 | regulator input capacitor | 10uF | 10% | 25V | 1206 |
| U2 | 5 V regulator: 1 GND, 2 out, 3 in | AMS1117-5.0 | | | SOT-223-3, tab = pin 2 |
| C2 | regulator output capacitor, tantalum | 22uF | 10% | 16V | 3528-21 (case B) |
| J2 | sensor: 1 = +5V, 2 = SENSOR, 3 = GND | SENSOR | | | 2.54 mm 1x3 vertical header |
| R1 | input filter resistor | 10k | 1% | | 0603 |
| C3 | input filter capacitor | 10nF | 10% | 50V | 0603 |
| R6 | option: attenuator to ground, **not fitted** | 100k | 1% | | 0603 |
| U1 | op-amp, plain (not R) pinout: 1 out, 2 V-, 3 +, 4 -, 5 V+ | MCP6001-OT | | | SOT-23-5 |
| C4 | op-amp decoupling | 100nF | 10% | 50V | 0603 |
| R2 | gain resistor, FB to GND | 10k | 1% | | 0603 |
| R3 | feedback resistor | 10k | 1% | | 0603 |
| R4 | output series resistor | 1k | 1% | | 0603 |
| C5 | output capacitor | 10nF | 10% | 50V | 0603 |
| J3 | output: 1 = +5V, 2 = OUT, 3 = GND | OUTPUT | | | 2.54 mm 1x3 right-angle header |
| R5 | LED series resistor | 1k | 1% | | 0603 |
| D2 | power LED, red | LED_RED | | | 0603 |
| H1, H2 | M2.5 mounting holes, 2.7 mm, no pad | MountingHole | | | |
| FID1, FID2 | fiducials, 1 mm copper, 2 mm mask opening | Fiducial | | | |

C2 is tantalum on purpose: regulators of the 1117 family want some series resistance in the output capacitor.

**R6 is do-not-populate.** It is marked DNP in the schematic and on the board. It stays in the BOM, with DNP set, so
that the assembler sees an explicit "do not fit" line; it is absent from the assembly placement file. H1, H2, FID1 and
FID2 are excluded from the BOM.

MPN and Manufacturer are filled in only where the number is well known; J2, J3 are generic headers and have none.
The numbers were written from memory and not looked up for this example; check them before buying anything.

## 4. Electrical requirements

Operating conditions: input 12 V +/- 10 % (10.8 to 13.2 V); external load on +5V 0 to 30 mA in total (20 mA at J2, 10 mA at
J3); OUT drives 1 Mohm or more; SENSOR comes from a source of 100 ohm or less, 0 to 2.3 V; 0 to 50 degC. Capacitors stated
to +/- 10 %, resistors to +/- 1 %.

| # | Requirement | Nominal | Accept |
|---|---|---|---|
| E1 | `+5V` rail, all input and load conditions | 5.00 V | 4.90 to 5.10 V |
| E2 | D1 forward drop, `VIN_12V` - `VIN_PROT`, at 5 to 50 mA | 0.3 V | 0.10 to 0.50 V |
| E3 | `VIN_PROT` | 11.7 V | 10.3 to 13.2 V |
| E4 | gain `SENSOR` to `OUT` at 10 Hz | 2.000 V/V | 1.96 to 2.04 V/V |
| E5 | input filter -3 dB, `SENSOR` to `SENSOR_FILT` | 1591.5 Hz | 1400 to 1800 Hz |
| E6 | total -3 dB (relative to 10 Hz), `SENSOR` to `OUT` | 1576.0 Hz | 1400 to 1800 Hz |
| E7 | settling of `OUT` to 1 % after a 0.1 to 1.1 V step on `SENSOR` | 471 us | 600 us or less |
| E8 | overshoot of `OUT` in E7 | 0 | 1 % or less |
| E9 | `OUT` at `SENSOR` = 2.3 V | 4.60 V | 4.50 to 4.70 V |
| E10 | `OUT` for any `SENSOR` from 0 to 5 V | | never above 5.10 V |
| E11 | current in D2 | 3.0 mA | 2.3 to 3.5 mA |
| E12 | reverse input, -13.2 V on J1: `VIN_PROT` | 0 V | -0.3 V or higher |

Calculations:

- **E1.** Regulator with 2 % total tolerance (*assumed*): 5 x 0.98 = 4.90, 5 x 1.02 = 5.10 V. Minimum headroom:
  10.3 - 5.1 = 5.2 V, against an *assumed* dropout of 1.3 V.
- **E2, E3.** Current through D1: 30 mA load + 3.5 mA LED + 0.2 mA op-amp + 0.3 mA feedback + up to 11 mA regulator
  (*assumed*) = 45 mA, so 50 mA is the limit considered. A 1 A Schottky is *assumed* to drop 0.5 V at 1 A, so less here.
  10.8 - 0.5 = 10.3 V; the upper limit is the input itself.
- **E4.** 1 + R3/R2 = 2. With 1 %: 1 + 0.99/1.01 = 1.980 and 1 + 1.01/0.99 = 2.020. At 10 Hz the filters reduce it by
  1 - 1/sqrt(1 + (10/1591.5)^2) = 0.002 %. With R6 fitted by mistake it would be 2 x 100/110 = 1.818, outside the range.
- **E5.** f1 = 1/(2 pi R1 C3) = 1/(2 pi x 10k x 10n) = 1591.5 Hz. Extremes: 1591.5/(1.01 x 1.10) = 1432.5 Hz,
  1591.5/(0.99 x 0.90) = 1786.2 Hz.
- **E6.** Second pole f2 = 1/(2 pi R4 C5) = 15915 Hz = 10 f1. Solve (1 + u)(1 + u/100) = 2 with u = (f/f1)^2:
  u = (-1.01 + sqrt(1.01^2 + 0.04))/0.02 = 0.98058, f = 0.99024 f1 = 1576.0 Hz. The op-amp pole (1 MHz/2, *assumed*) is far
  above. Extremes, both poles low or both high: 1418.5 and 1768.8 Hz.
- **E7, E8.** t1 = R1 C3 = 100 us, t2 = R4 C5 = 10 us. Error = (t1 e^(-t/t1) - t2 e^(-t/t2))/(t1 - t2); 1 % at
  t = t1 ln(1.1111/0.01) = 471 us. With both time constants 11.1 % high: 523 us. Two real poles, so no overshoot.
- **E9.** 2 x 2.3 = 4.60 V; with the gain tolerance 4.55 to 4.65 V, plus an allowance of 0.05 V. The op-amp output must reach
  this with a rail as low as 4.90 V, so 0.25 V headroom in the worst case.
- **E10.** The output cannot exceed its own supply, 5.10 V.
- **E11.** (5.0 - 2.0)/1000 = 3.0 mA. Range: (4.90 - 2.4)/1010 = 2.48 mA to (5.10 - 1.8)/990 = 3.33 mA, with an *assumed*
  LED voltage of 1.8 to 2.4 V.
- **E12.** D1 is reverse biased. Only its leakage flows, returned through U2 and C1.

### Ratings

Rule for voltage: worst-case working voltage is at most **80 %** of the rated voltage (`Voltage` field).
Rule for resistor power: dissipation is at most **50 %** of the 0603 rating of 0.1 W, so 50 mW.

| Part | Worst working voltage | Rated | Used | Limit at 80 % |
|---|---|---|---|---|
| C1 | 13.2 V | 25 V | 52.8 % | 20 V |
| C2 | 5.10 V | 16 V | 31.9 % | 12.8 V |
| C3, C5, C4 | 5.10 V | 50 V | 10.2 % | 40 V |
| D1 (reverse, 13.2 V with the rail at 0) | 13.2 V | 40 V | 33 % | 32 V |

| Resistor | Case | Power |
|---|---|---|
| R1 | no DC current; 5.1 V across it as an upper bound: 5.1^2/9900 | 2.6 mW |
| R2, R3 | 5.1 V across 19.8k, half each: (5.1/19.8k)^2 x 9.9k | 0.66 mW |
| R4 | OUT shorted to ground: 5.1^2/990 | 26 mW |
| R5 | 3.33 mA squared x 990 | 11 mW |
| R6 | not fitted | 0 |

U2 dissipation: (13.2 - 4.9) x 34 mA + 13.2 x 11 mA = 0.43 W; at an *assumed* 90 degC/W that is 38 degC above ambient.

## 5. Mechanical and manufacturing requirements

- Board: rectangle, **56.0 x 32.0 mm**, 2 copper layers, 1.6 mm. All parts on the top side. Ground pour on the bottom.
- **Board frame**: origin at the lower-left board corner, X to the right, Y up, mm, angles counter-clockwise. The KiCad
  drill/place origin is put on that corner, and gerbers, drill and placement files all use it.
- H1 near the upper-left corner, at (4, 28); H2 near the lower-right corner, at (52, 4).
- FID1 near the upper left, at (12, 28); FID2 near the lower right, at (45, 4).
- Copper to board edge: 0.5 mm or more.
- **Overhang.** Only J1 and J3 may reach past the board edge.
  - J1, left edge: wire-entry face flush with the edge; at most 0.2 mm past it. Body otherwise on the board.
  - J3, right edge: right-angle header, plastic 2.04 mm and pins 8.04 mm past the edge; at most 2.2 mm (plastic) and
    8.2 mm (pin tips). Only 0.5 mm of the plastic rests on the board, so the **mechanical support of J3 is a review
    item**: the three solder joints carry the mating force unless the enclosure supports the connector.
  - The footprint outlines and silkscreen of J1 and J3 therefore cross or touch the board edge. This is intended.
- **Orientation, seen from the top.**
  - J1: wire entry faces left. Pin 1 (+12 V) is the upper pin.
  - J2: along the lower edge. Pin 1 (+5V) is the left pin; order left to right +5V, SENSOR, GND.
  - J3: pins point right. Pin 1 (+5V) is the upper pin; order top to bottom +5V, OUT, GND.
  - D1 cathode, D2 cathode, C2 positive: at pad 1 of the footprint in D1, D2, and C2 alike.

### Placement coordinates

The file sent to the assembler (`fab/assembly_pos.csv`) gives the **body centre** of each populated part, in the board frame.
The body centre is the centre of the rectangle enclosing the F.Fab component outline (for J3 that includes the pins).
For the surface-mount parts the KiCad anchor already is the body centre. For J1, J2 and J3 the KiCad anchor is **pin 1**,
so KiCad's own position file (`fab/pos.csv`) does not give the body centre for them.

Footprint dimensions, footprint frame as KiCad stores it (pin 1 at 0,0; x right, **y down**; rotation 0):

| Ref | F.Fab outline x | F.Fab outline y | Body centre from pin 1 |
|---|---|---|---|
| J1 | -2.54 to 7.62 | -5.20 to 4.60 | (+2.54, -0.30) |
| J2 | -1.27 to 1.27 | -1.27 to 6.35 | (0, +2.54) |
| J3 | -0.32 to 10.04 (plastic 1.50 to 4.04) | -1.27 to 6.35 | (+4.86, +2.54) |

For a part at (X, Y) in the board frame, with KiCad rotation a and offset (dx, dy) from the table, the body centre is
`X + dx cos a + dy sin a`, `Y + dx sin a - dy cos a`.

| Ref | Pin 1 intended at | Rotation | Offset in the board frame | Body centre |
|---|---|---|---|---|
| J1 | (4.60, 21.00) | 270 | (+0.30, -2.54) | (4.90, 18.46) |
| J2 | (12.00, 3.50) | 90 | (+2.54, 0) | (14.54, 3.50) |
| J3 | (54.00, 22.00) | 0 | (+4.86, -2.54) | (58.86, 19.46) |

J3's body centre is 2.86 mm outside the board. The centre of its plastic alone would be at (56.77, 19.46).

## 6. Files and KiCad checks (KiCad 10.0.8)

- `sensor_frontend.kicad_sch`, `.kicad_pcb`, `.net` and `fab/` are written by `./regenerate.sh` from the scripts in `tools/`
  and `sensor_frontend.kicad_pro`; they were not drawn by hand. `./regenerate.sh --check` rebuilds everything in a temporary
  directory and compares the bytes. Dates and versions in the exports are replaced with fixed text; the year 2000 date in
  the Gerber and drill files is a placeholder.
- `fab/bom.csv` and `fab/pos.csv` are KiCad's own exports. `pos.csv` is the raw KiCad list: anchors, fiducials and the unfitted
  R6 included. `fab/assembly_pos.csv` is the file for the assembler: body centres, populated parts only.
- ERC: 0 errors, 3 `lib_symbol_mismatch` warnings (D1, U1, U2). The stock symbols carry a datasheet link, which is removed
  from the embedded copies on purpose.
- DRC with schematic parity: 0 errors, 0 unconnected, 0 parity issues, 5 `silk_edge_clearance` warnings: two lines of J1 and
  three of J3 at or across the board edge. They follow from the intended positions in section 5; no rule is switched off.
- DRC does not examine whether the body of a connector is supported. The overhang of J3 is for a person to review.
