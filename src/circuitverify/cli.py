"""Command-line interface: check, mutate, hash."""
from __future__ import annotations

import argparse
import json
import sys

from . import __version__
from .check import run_checks
from .model import LoadError
from .netlist import load_netlist
from .pcb import load_pcb
from .provenance import make_manifest
from .mutate import run_mutation, summarise
from .report import check_report, check_text, mutate_report, mutate_text, write_json
from .spec import load_spec

EXIT_OK, EXIT_DIFF, EXIT_ERR = 0, 1, 2


def _stats(spec, design, board):
    return {
        "spec_parts": len(spec.parts), "spec_nets": len(spec.nets), "spec_pins": sum(len(v) for v in spec.nets.values()),
        "netlist_parts": len(design.parts), "netlist_nets": len(design.nets()),
        "board_pads": None if board is None else sum(len(v) for v in board.pads.values()),
    }


def _load_inputs(args):
    spec = load_spec(args.spec)
    design = load_netlist(args.netlist)
    board = load_pcb(args.pcb) if args.pcb else None
    paths = [args.spec, args.netlist] + ([args.pcb] if args.pcb else [])
    roles = {args.spec: "spec", args.netlist: "netlist"}
    if args.pcb:
        roles[args.pcb] = "board"
    return spec, design, board, make_manifest(paths, roles)


def cmd_check(args) -> int:
    spec, design, board, identity = _load_inputs(args)
    cmp_names = True if args.compare_net_names else None
    findings = run_checks(spec, design, board, cmp_names)
    rep = check_report(findings, identity, _stats(spec, design, board), spec.compare_net_names or bool(args.compare_net_names), board is not None)
    print(check_text(rep))
    if args.json:
        write_json(args.json, rep)
    return EXIT_OK if not findings else EXIT_DIFF


def cmd_mutate(args) -> int:
    spec, design, board, identity = _load_inputs(args)
    cmp_names = True if args.compare_net_names else None
    result = run_mutation(spec, design, board, seed=args.seed, cap=args.max_per_operator, compare_net_names=cmp_names)
    summary = summarise(result) if result["baseline_clean"] else None
    rep = mutate_report(result, summary, identity, _stats(spec, design, board), spec.compare_net_names or bool(args.compare_net_names), board is not None)
    print(mutate_text(rep))
    if args.json:
        write_json(args.json, rep)
    if not result["baseline_clean"]:
        return EXIT_DIFF
    if args.fail_under is not None and summary["score"] is not None and 100 * summary["score"] < args.fail_under:
        return EXIT_DIFF
    return EXIT_OK


def cmd_hash(args) -> int:
    man = make_manifest(args.paths)
    if args.output:
        write_json(args.output, man)
    else:
        print(json.dumps(man, indent=2))
    return EXIT_OK


def _add_inputs(p):
    p.add_argument("spec", help="specification YAML (independently written)")
    p.add_argument("netlist", help="KiCad netlist (.net, s-expression)")
    p.add_argument("--pcb", help="KiCad board (.kicad_pcb) for pad-net parity with the netlist")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="circuitverify", description="Check a KiCad netlist (and board pads) against an independently written specification.",
                                 epilog="Exit codes: 0 pass, 1 differences found, 2 usage or input error. A pass is not proof of a working or safe design.")
    ap.add_argument("--version", action="version", version=f"circuitverify {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="compare spec, netlist and (optionally) board pads")
    _add_inputs(c)
    c.add_argument("--compare-net-names", action="store_true", help="also require net names to equal the spec's (leading '/' ignored)")
    c.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    c.set_defaults(func=cmd_check)
    m = sub.add_parser("mutate", help="inject deterministic single faults and report how many the checks detect")
    _add_inputs(m)
    m.add_argument("--compare-net-names", action="store_true", help="as for check")
    m.add_argument("--seed", type=int, default=0, help="seed for the sampled choices (default 0)")
    m.add_argument("--max-per-operator", type=int, default=60, metavar="N", help="at most N mutants per operator (default 60)")
    m.add_argument("--fail-under", type=float, metavar="PCT", help="exit 1 if the mutation score is below PCT percent")
    m.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    m.set_defaults(func=cmd_mutate)
    h = sub.add_parser("hash", help="write an identity manifest (SHA-256 of files, tool and KiCad versions, UTC time)")
    h.add_argument("paths", nargs="+")
    h.add_argument("-o", "--output", metavar="manifest.json")
    h.set_defaults(func=cmd_hash)
    return ap


def main(argv=None) -> int:
    ap = build_parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return EXIT_ERR if e.code not in (0, None) else EXIT_OK
    try:
        return args.func(args)
    except LoadError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERR
    except OSError as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
