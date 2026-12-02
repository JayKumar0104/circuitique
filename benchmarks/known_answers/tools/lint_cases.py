#!/usr/bin/env python3
"""Consistency checks of the case files (my own, not Circuitique's): YAML parses, keys are those used by the
repository's examples, every anchor names a pin that exists in the netlist, scenarios / requirement references exist,
bindings name existing parts, model files and subcircuits, and each binding's pin list matches the subckt's ports.

Usage: lint_cases.py WORKDIR   (run with a Python that has PyYAML)
"""
import os
import re
import sys

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_netlists import read_netlist  # noqa: E402

# keys seen in examples/opamp_buffer and examples/sensor_frontend requirement files
TOP = {"circuitique_intent", "title", "source", "models", "scenarios", "requirements", "components", "tolerances",
       "faults", "manufacturing"}
MODEL = {"expect_value", "expect_footprint", "expect_field", "expect_symbol", "include", "subckt", "model", "type",
         "pins", "source", "fidelity", "valid_range", "assumes", "open"}
SCEN = {"ground", "temperature", "sources", "loads", "analysis"}
SRC = {"kind", "plus", "minus", "dc", "ac", "pulse"}
PULSE = {"initial", "pulsed", "delay", "rise", "fall", "width"}
LOAD = {"kind", "a", "b", "value"}
ANALYSIS = {"op": {"type"}, "ac": {"type", "start", "stop", "points_per_decade"}, "tran": {"type", "stop", "max_step"},
            "dc": {"type", "source", "start", "stop", "step"}}
REQ = {
    "sim.voltage": {"scenario", "at", "ref", "min", "max"},
    "sim.current": {"scenario", "through", "pin", "min", "max"},
    "sim.ac_gain": {"scenario", "at", "input", "frequency", "unit", "min", "max"},
    "sim.ac_cutoff": {"scenario", "at", "reference_frequency", "direction", "min", "max"},
    "sim.tran_value": {"scenario", "at", "time", "min", "max"},
    "sim.settling_time": {"scenario", "at", "after", "until", "final", "band", "max"},
    "sim.overshoot": {"scenario", "at", "after", "initial", "final", "max"},
    "rating.power": {"scenario", "part", "basis"},
    "stat.corners": {"of", "parts"},
    "stat.violation_rate": {"of", "samples", "seed", "max_rate", "confidence"},
}
COMMON = {"id", "kind", "text", "source"}
PROJECT = {"circuitique_project", "name", "intent", "artifacts", "engines"}


def subckt_ports(path, name):
    for line in open(path):
        m = re.match(r"\.subckt\s+(\S+)\s+(.*)", line.strip(), re.I)
        if m and m.group(1) == name:
            return m.group(2).split()
    return None


def lint(case_dir):
    errs = []
    proj = yaml.safe_load(open(os.path.join(case_dir, "project.yaml")))
    errs += [f"project key {k}" for k in set(proj) - PROJECT]
    req = yaml.safe_load(open(os.path.join(case_dir, proj["intent"])))
    errs += [f"top key {k}" for k in set(req) - TOP]
    comps, nets, libs = read_netlist(os.path.join(case_dir, proj["artifacts"]["netlist"]))
    pins = set().union(*nets.values())

    def anchor(a, what):
        if a not in pins:
            errs.append(f"{what}: anchor {a} not a pin of the netlist")

    for ref, b in req.get("models", {}).items():
        errs += [f"model {ref} key {k}" for k in set(b) - MODEL]
        if "*" in ref:
            continue
        if ref not in comps:
            errs.append(f"binding for missing part {ref}")
            continue
        if b.get("expect_value") and comps[ref]["value"] != b["expect_value"]:
            errs.append(f"{ref} expect_value {b['expect_value']} vs {comps[ref]['value']}")
        if b.get("expect_footprint") and comps[ref]["fp"] != b["expect_footprint"]:
            errs.append(f"{ref} expect_footprint")
        if "include" in b:
            path = os.path.join(case_dir, b["include"])
            if not os.path.exists(path):
                errs.append(f"{ref} include missing {b['include']}")
            else:
                ports = subckt_ports(path, b["subckt"])
                if ports is None:
                    errs.append(f"{ref} subckt {b['subckt']} not in {b['include']}")
                elif len(ports) != len(b["pins"]):
                    errs.append(f"{ref} pins {len(b['pins'])} vs ports {len(ports)}")
            for num in b["pins"]:
                anchor(f"{ref}.{num}", f"{ref} binding pin")
        for v in b.get("valid_range", {}).get("voltage", []):
            for num in v["between"]:
                anchor(f"{ref}.{num}", f"{ref} valid_range")
        for rid in b.get("assumes", []):
            if rid not in {r["id"] for r in req["requirements"]}:
                errs.append(f"{ref} assumes unknown {rid}")
    for name, sc in req["scenarios"].items():
        errs += [f"scenario {name} key {k}" for k in set(sc) - SCEN]
        anchor(sc["ground"], f"{name} ground")
        for sname, s in sc["sources"].items():
            errs += [f"{name}.{sname} key {k}" for k in set(s) - SRC]
            errs += [f"{name}.{sname} pulse key {k}" for k in set(s.get("pulse", {})) - PULSE]
            anchor(s["plus"], f"{name}.{sname}")
            anchor(s["minus"], f"{name}.{sname}")
        for lname, ld in sc.get("loads", {}).items():
            errs += [f"{name}.{lname} key {k}" for k in set(ld) - LOAD]
            anchor(ld["a"], f"{name}.{lname}")
            anchor(ld["b"], f"{name}.{lname}")
        an = sc["analysis"]
        errs += [f"{name} analysis key {k}" for k in set(an) - ANALYSIS[an["type"]]]
    ids = set()
    for r in req["requirements"]:
        if r["id"] in ids:
            errs.append(f"duplicate id {r['id']}")
        ids.add(r["id"])
        allowed = REQ.get(r["kind"])
        if allowed is None:
            errs.append(f"{r['id']}: kind {r['kind']} not used by the examples")
            continue
        errs += [f"{r['id']} key {k}" for k in set(r) - allowed - COMMON]
        if "scenario" in r and r["scenario"] not in req["scenarios"]:
            errs.append(f"{r['id']}: unknown scenario")
        if "at" in r:
            anchor(r["at"], r["id"])
        if "part" in r and r["part"] not in comps:
            errs.append(f"{r['id']}: unknown part")
        if "through" in r and r["through"] not in req["scenarios"][r["scenario"]]["sources"]:
            errs.append(f"{r['id']}: through is not a source")
        if r.get("input") and r["input"] not in req["scenarios"][r["scenario"]]["sources"]:
            errs.append(f"{r['id']}: input is not a source")
        if "of" in r and r["of"] not in ids:
            errs.append(f"{r['id']}: of refers to a later or unknown requirement")
        for p in r.get("parts", []):
            if p not in comps:
                errs.append(f"{r['id']}: unknown part {p}")
    for ref in comps:
        bound = ref in req.get("models", {}) or any(
            "*" in k and re.fullmatch(k.replace("*", ".*"), ref) for k in req.get("models", {}))
        if comps[ref]["lib"] != "Device" and not bound:
            errs.append(f"{ref}: non-Device part without a binding")
    return errs


def main():
    work = os.path.abspath(sys.argv[1])
    bad = 0
    for case in sorted(os.listdir(os.path.join(work, "cases"))):
        errs = lint(os.path.join(work, "cases", case))
        print(f"{case}: {'OK' if not errs else errs}")
        bad += bool(errs)
    print("cases with problems:", bad)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
