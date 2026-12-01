"""Tiny hand-written circuits whose behaviour has a closed form: schematic, netlist and specification, no board.

The symbols are written here under the names of KiCad's stock symbols, so no library is needed. Pin 1 of a diode is the
cathode. project.yaml and requirements.yaml are written from the closed forms and docs/VERIFICATION.md only.
"""
import uuid

NS = uuid.UUID("5d0f5a1e-8c8e-4b39-9c43-6a1f0b7a2c11")
PINS = {"R": [("1", 0, 2.54), ("2", 0, -2.54)], "C": [("1", 0, 2.54), ("2", 0, -2.54)], "D": [("1", 0, 2.54), ("2", 0, -2.54)],
        "Conn2": [("1", 0, 2.54), ("2", 0, -2.54)], "Conn3": [("1", 0, 2.54), ("2", 0, 0), ("3", 0, -2.54)]}
LIB = {"R": "Device:R", "C": "Device:C", "D": "Device:LED", "Conn2": "Connector_Generic:Conn_01x02", "Conn3": "Connector_Generic:Conn_01x03"}
FP = {"R": "Resistor_SMD:R_0603_1608Metric", "C": "Capacitor_SMD:C_0603_1608Metric", "D": "Diode_SMD:D_SOD-123",
      "Conn2": "Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical", "Conn3": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical"}

# name -> {ref: (kind, value, {pin: net})}; the requirement and its closed form are in expected.yaml
CIRCUITS = {
    # 5 V divider: V(OUT) = 5 R2 / (R1 + R2) = 2.500 V, required 2.45 to 2.55 V
    "tiny_divider": {"J1": ("Conn3", "IO", {"1": "VIN", "2": "OUT", "3": "GND"}),
                     "R1": ("R", "10k", {"1": "VIN", "2": "OUT"}), "R2": ("R", "10k", {"1": "OUT", "2": "GND"})},
    # RC low pass: f = 1 / (2 pi R1 C1) = 1591.5 Hz, required 1400 to 1800 Hz
    "tiny_rc": {"J1": ("Conn3", "IO", {"1": "IN", "2": "OUT", "3": "GND"}),
                "R1": ("R", "1k", {"1": "IN", "2": "OUT"}), "C1": ("C", "100nF", {"1": "OUT", "2": "GND"})},
    # LED from 5 V: I = (5 - 2.0) / R1 = 9.09 mA, required 8 to 10 mA
    "tiny_led": {"J1": ("Conn2", "5V", {"1": "VCC", "2": "GND"}),
                 "R1": ("R", "330", {"1": "VCC", "2": "A"}), "D1": ("D", "LED_RED", {"1": "GND", "2": "A"})},
}


def uid(*p):
    return str(uuid.uuid5(NS, "/".join(map(str, p))))


def schematic(name, parts):
    eff = "(effects (font (size 1.27 1.27)))"
    libs, body = [], []
    for kind in sorted({k for k, _, _ in parts.values()}):
        pins = "".join(f'(pin passive line (at {x} {y} 0) (length 0) (name "~" {eff}) (number "{n}" {eff}))' for n, x, y in PINS[kind])
        props = "".join(f'(property "{k}" "{v}" (at 0 0 0) {eff})' for k, v in
                        (("Reference", kind[0]), ("Value", kind), ("Footprint", ""), ("Datasheet", "~"), ("Description", "")))
        libs.append(f'(symbol "{LIB[kind]}" (in_bom yes) (on_board yes) {props} (symbol "{LIB[kind].split(":")[1]}_1_1" {pins}))')
    root = uid(name)
    for i, (ref, (kind, value, nets)) in enumerate(sorted(parts.items())):
        x, y = round(50.8 + 25.4 * i, 2), 76.2
        props = "".join(f'(property "{k}" "{v}" (at {x + 5} {y} 0) {eff})' for k, v in
                        (("Reference", ref), ("Value", value), ("Footprint", FP[kind]), ("Datasheet", "~"), ("Description", "")))
        pins = "".join(f'(pin "{n}" (uuid "{uid(name, ref, n)}"))' for n, _, _ in PINS[kind])
        body.append(f'(symbol (lib_id "{LIB[kind]}") (at {x} {y} 0) (unit 1) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) '
                    f'(uuid "{uid(name, ref)}") {props} {pins} (instances (project "{name}" (path "/{root}" (reference "{ref}") (unit 1)))))')
        for n, px, py in PINS[kind]:
            body.append(f'(label "{nets[n]}" (at {x + px} {round(y - py, 2)} 0) {eff} (uuid "{uid(name, ref, n, "label")}"))')
    return (f'(kicad_sch (version 20250114) (generator "circuitique_benchmark") (generator_version "1") (uuid "{root}") (paper "A4")\n'
            f'(lib_symbols {" ".join(libs)})\n' + "\n".join(body) + '\n(sheet_instances (path "/" (page "1"))))\n')


def spec(parts):
    nets = {}
    for ref, (_, _, pins) in sorted(parts.items()):
        for n, net in pins.items():
            nets.setdefault(net, []).append(f"{ref}.{n}")
    out = ["# Written by the benchmark from the circuit's definition, before any defect is applied.", "parts:"]
    out += [f"  {r}: {{value: {v}, footprint: \"{FP[k]}\"" + (", polarized: true" if k == "D" else "") + "}" for r, (k, v, _) in sorted(parts.items())]
    return "\n".join(out + ["nets:"] + [f"  {n}: [{', '.join(p)}]" for n, p in nets.items()]) + "\n"


PROJECT = """circuitique_project: 1
name: {name}
intent: requirements.yaml
artifacts: {{spec: spec.yaml, schematic: {name}.kicad_sch, netlist: {name}.net}}
"""
HEAD = """circuitique_intent: 1
source: closed form in benchmarks/expected.yaml
models:
  J*: {{expect_symbol: "Connector_Generic:*", open: true}}
{models}scenarios:
  main:
    ground: J1.{gnd}
    sources: {{VIN: {{kind: V, plus: J1.1, minus: J1.{gnd}, dc: {dc}{ac}}}}}
    analysis: {{{analysis}}}
requirements:
  - {{id: S1, kind: structure.netlist, text: connections and values}}
  - {{id: N1, kind: artifact.netlist_current, text: the netlist is the schematic's}}
  - {{id: F1, {req}}}
"""
BEHAVIOUR = {
    "tiny_divider": dict(models="", gnd=3, dc="5 V", ac="", analysis="type: op",
                         req='kind: sim.voltage, scenario: main, at: R2.1, min: 2.45 V, max: 2.55 V, text: "5 R2/(R1+R2) = 2.5 V"'),
    "tiny_rc": dict(models="", gnd=3, dc="0 V", ac=", ac: 1 V", analysis="type: ac, start: 10 Hz, stop: 100 kHz, points_per_decade: 50",
                    req='kind: sim.ac_cutoff, scenario: main, at: C1.1, reference_frequency: 10 Hz, direction: low_pass, min: 1400 Hz, '
                        'max: 1800 Hz, text: "1/(2 pi R1 C1) = 1591.5 Hz"'),
}


def write(work, d, name, parts=None, with_spec=True):
    import lib
    parts = parts or CIRCUITS[name]
    (d / f"{name}.kicad_sch").write_text(schematic(name, parts))
    (d / f"{name}.kicad_pro").write_text('{"meta": {"filename": "%s.kicad_pro", "version": 3}}\n' % name)
    work.kicad("sch", "upgrade", "--force", d / f"{name}.kicad_sch")
    lib.export(work, d, d, ("net",))
    if with_spec:
        (d / "spec.yaml").write_text(spec(parts))
        if name in BEHAVIOUR:
            (d / "project.yaml").write_text(PROJECT.format(name=name))
            (d / "requirements.yaml").write_text(HEAD.format(**BEHAVIOUR[name]))
    for f in d.glob("*.kicad_prl"):
        f.unlink()
