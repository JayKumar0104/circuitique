# History: where CircuitVerify comes from

CircuitVerify is a small, generic re-authoring of one part of the verification tooling of an earlier private hardware project.

**No board from that project was ever fabricated, assembled or physically qualified, and nothing in it is validated hardware. Nothing below is evidence that a board works.**

Nothing from that project was copied into this repository except (a) a roughly 50-line KiCad s-expression parser, reviewed and then fixed here as separate commits, and (b) the general idea of checking a netlist against an independent description and measuring that check by mutation testing, re-implemented generically. The project's files, case names and design data are not published here.

## The earlier mutation result

The earlier project's own netlist verifier was run against deliberately mutated netlists to see whether it noticed. Its summary, whose SHA-256 (computed from the file) is `1f8006dc0948678d40b3102f7a4c9a1ce91c4e8d7ca973e21a9619e327980635`, reads:

```
mutations: 127   detected: 124   undetected: 3   not_applied_or_error: 0   baseline_clean: true
blind_spots: D6N_4_C150_cap_wrong_voltage, D6D_8_C209_6V3, AT11_C115_6V3_consistent
```

**This result was produced by the earlier project's own verifier, not by CircuitVerify, and the original artifact was not available for independent verification when this repository was reviewed.** All three misses were capacitor voltage-rating mutations: a netlist-level comparison that does not model ratings cannot see them. That is why CircuitVerify documents "ratings are not checked" as a limitation. CircuitVerify's own mutation score on its own example is recorded separately in [TEST_RESULTS.md](TEST_RESULTS.md).

## What CircuitVerify takes from this

1. Keep the part that is generic (identity checks, mutation sensitivity of the checker, provenance stamps).
2. Make the specification-independence requirement explicit.
3. Report undetected mutants by name; do not hide them in a score.
4. Verify that the checker detects faults before trusting its passes.
5. Say what is not covered, up front.
