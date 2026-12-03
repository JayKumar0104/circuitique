"""Command-line interface: check, mutate, hash, and the commands of the verification layer."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from fractions import Fraction

from . import __version__
from .check import run_checks
from .model import LoadError, read_input
from .netlist import load_netlist
from .pcb import load_pcb
from .provenance import make_manifest
from .mutate import run_mutation, summarise
from .report import check_report, check_text, mutate_report, mutate_text, no_score_message, write_json
from .spec import load_spec

EXIT_OK, EXIT_DIFF, EXIT_ERR = 0, 1, 2


def _write_line(text: str, stream=None) -> None:
    """Write ``text`` followed by a newline without ever raising ``UnicodeEncodeError``."""
    target = sys.stdout if stream is None else stream
    enc = getattr(target, "encoding", None) or "utf-8"
    try:
        text.encode(enc)
        safe = text
    except UnicodeEncodeError:
        safe = text.encode(enc, errors="backslashreplace").decode(enc)
    print(safe, file=target)


def _stats(spec, design, board):
    return {
        "spec_parts": len(spec.parts), "spec_nets": len(spec.nets), "spec_pins": sum(len(v) for v in spec.nets.values()),
        "netlist_parts": len(design.parts), "netlist_nets": len(design.nets()),
        "board_pads": None if board is None else sum(len(v) for v in board.pads.values()),
    }


def _same_file(a: str, b: str) -> bool:
    try:
        if os.path.samefile(a, b):    # symlinks, hard links, "..", case-insensitive file systems
            return True
    except OSError:
        pass
    return os.path.realpath(a) == os.path.realpath(b)


def _refuse_output_over_input(outputs, inputs):
    for out in outputs:
        for inp in inputs:
            if _same_file(out, inp):
                raise LoadError(f"refusing to overwrite the input file {inp} with the output {out}")


def _load_inputs(args):
    paths = [args.spec, args.netlist] + ([args.pcb] if args.pcb else [])
    if args.json:
        _refuse_output_over_input([args.json], paths)
    data = {}
    for p in paths:
        if p not in data:
            data[p] = read_input(p)   # each input is read exactly once; parsed and hashed from these bytes
    spec = load_spec(args.spec, data[args.spec])
    design = load_netlist(args.netlist, data[args.netlist])
    board = load_pcb(args.pcb, data[args.pcb]) if args.pcb else None
    roles = {args.spec: "spec", args.netlist: "netlist"}
    if args.pcb:
        roles[args.pcb] = "board"
    return spec, design, board, make_manifest(paths, roles, data)


def cmd_check(args) -> int:
    spec, design, board, identity = _load_inputs(args)
    cmp_names = True if args.compare_net_names else None
    findings = run_checks(spec, design, board, cmp_names)
    rep = check_report(findings, identity, _stats(spec, design, board), spec.compare_net_names or bool(args.compare_net_names), board is not None)
    _write_line(check_text(rep))
    if args.json:
        write_json(args.json, rep)
    return EXIT_OK if not findings else EXIT_DIFF


def score_gate(detected: int, total: int, fail_under) -> str:
    """Compare the mutation score with a threshold in exact (rational) arithmetic.

    ``fail_under`` is a Fraction in percent or None. Returns "ok", "below", or "no_score" (a gate was requested but
    no mutant exists, so there is nothing to compare: the CLI treats this as an error, exit 2).
    """
    if fail_under is None:
        return "ok"
    if total == 0:
        return "no_score"
    return "below" if 100 * detected < fail_under * total else "ok"


def cmd_mutate(args) -> int:
    spec, design, board, identity = _load_inputs(args)
    cmp_names = True if args.compare_net_names else None
    result = run_mutation(spec, design, board, seed=args.seed, cap=args.max_per_operator, compare_net_names=cmp_names)
    summary = summarise(result) if result["baseline_clean"] else None
    rep = mutate_report(result, summary, identity, _stats(spec, design, board), spec.compare_net_names or bool(args.compare_net_names), board is not None)
    _write_line(mutate_text(rep))
    if args.json:
        write_json(args.json, rep)
    if not result["baseline_clean"]:
        return EXIT_DIFF
    gate = score_gate(summary["detected"], summary["total"], args.fail_under)
    if gate == "no_score":
        _write_line(f"error: {no_score_message(summary)}, so --fail-under has no score to compare with", sys.stderr)
        return EXIT_ERR
    return EXIT_DIFF if gate == "below" else EXIT_OK


def cmd_hash(args) -> int:
    if args.output:
        _refuse_output_over_input([args.output], args.paths)
    man = make_manifest(args.paths)
    if args.output:
        write_json(args.output, man)
    else:
        _write_line(json.dumps(man, indent=2))
    return EXIT_OK


def _percent(text: str) -> Fraction:
    """A decimal percentage 0..100 (exact; nan, inf, exponents and fractions are refused)."""
    if not re.fullmatch(r"[0-9]{1,6}(\.[0-9]{1,6})?", text) or Fraction(text) > 100:
        raise argparse.ArgumentTypeError(f"{text!r} is not a percentage between 0 and 100 (plain decimal, for example 95 or 99.5)")
    return Fraction(text)


def _positive_int(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,9}", text) or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive integer")
    return int(text)


def _seed_int(text: str) -> int:
    if not re.fullmatch(r"-?[0-9]{1,18}", text):
        raise argparse.ArgumentTypeError(f"{text[:40]!r} is not an integer seed (up to 18 digits)")
    return int(text)


def _add_inputs(p):
    p.add_argument("spec", help="specification YAML (independently written)")
    p.add_argument("netlist", help="KiCad netlist (.net, s-expression)")
    p.add_argument("--pcb", help="KiCad board (.kicad_pcb) for pad-net parity with the netlist")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="circuitique", description="Verify a KiCad design against independently written intent: its connectivity (check, mutate), its requirements (verify) and what the checks would notice (coverage, recommend).",
                                 epilog="Exit codes: 0 pass, 1 differences found, 2 usage or input error, 3 incomplete (verify: nothing failed, but not every requirement was verified). A pass is not proof of a working or safe design.")
    ap.add_argument("--version", action="version", version=f"circuitique {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="compare spec, netlist and (optionally) board pads")
    _add_inputs(c)
    c.add_argument("--compare-net-names", action="store_true", help="also require net names to equal the spec's (leading '/' ignored)")
    c.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    c.set_defaults(func=cmd_check)
    m = sub.add_parser("mutate", help="inject deterministic single faults and report how many the checks detect")
    _add_inputs(m)
    m.add_argument("--compare-net-names", action="store_true", help="as for check")
    m.add_argument("--seed", type=_seed_int, default=0, help="seed for the sampled choices (default 0)")
    m.add_argument("--max-per-operator", type=_positive_int, default=60, metavar="N", help="at most N mutants per operator (default 60)")
    m.add_argument("--fail-under", type=_percent, metavar="PCT",
                   help="exit 1 if the mutation score is below PCT percent (0-100, exact comparison); exit 2 if there is no "
                        "genuine mutant to score (none generated, or all equivalent / ignored / invalid)")
    m.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    m.set_defaults(func=cmd_mutate)
    h = sub.add_parser("hash", help="write an identity manifest (SHA-256 of files, tool and KiCad versions, UTC time)")
    h.add_argument("paths", nargs="+")
    h.add_argument("-o", "--output", metavar="manifest.json")
    h.set_defaults(func=cmd_hash)
    from .verify.cli import add_commands
    add_commands(sub)
    from .verify.coverage import add_coverage_command
    add_coverage_command(sub)
    from .verify.gui.server import add_gui_command
    add_gui_command(sub)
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
        _write_line(f"error: {e}", sys.stderr)
        return EXIT_ERR
    except RecursionError:
        _write_line("error: input nesting exceeds maximum supported depth", sys.stderr)
        return EXIT_ERR
    except OSError as e:
        _write_line(f"error: {e}", sys.stderr)
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
