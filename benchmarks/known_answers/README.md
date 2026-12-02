# Known-answer circuits

29 small projects with 57 requirements, written for the last correction pass by an author who had the documentation and
the examples but not the source, the tests or the benchmark, and who never ran Circuitique. Every expected outcome was
worked out in closed form and cross-checked with raw ngspice decks; `NOTES.md` has the derivations and the judgement calls,
`expected.csv` the outcome each requirement should get. The set was frozen before it was first run (SHA-256 of
`expected.csv`: `5c8351011ae52e8ce4371f1ebfc5864986e5792324ca31de060cba33367dfbaa`) and is kept here unchanged.
`tools/` holds the author's generators and checks; they expect a local KiCad 10 and write outside this directory, so they
are a record, not something to rerun casually.

```sh
python benchmarks/known_answers/score.py "$(mktemp -d)/known"     # needs ngspice; CIRCUITIQUE_NGSPICE if it isn't on PATH
```

Results are in [TEST_RESULTS.md](../../docs/TEST_RESULTS.md). Two expectations are disputed there rather than changed:
the integrator cases 23 and 24 expect a pass, but an integrator without DC feedback rests wherever a real part's offset puts
it, so the tool gives no verdict; and `models/ldo5.lib` in cases 07 and 25 names a port `gnd`, which ngspice reads as its
global ground node, so the tool refuses that model.
