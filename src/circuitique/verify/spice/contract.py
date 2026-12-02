"""The contract a simulated verdict rests on: five questions, kept apart in every simulated result.

1. execution    the simulator ran, converged and wrote a complete result (and the echo and second runs agreed);
2. measurement  the numbers taken from it, always kept and shown, and labelled as simulation output;
3. model        every model that matters is used inside what it was made for, and the facts needed to know that (pin roles,
                supply range, what feeds an input, that the board's copper is the netlist that was simulated) are established
                from the design and the bindings, not assumed;
4. scenario     the stimuli and the analysis exercise what the requirement asks about: a stimulus acts inside the window, the
                quantity is not fixed by the analysis or by the scenario, the stated tolerances of the parts are covered;
5. limits       the measured value against the limits.

A pass needs 1, 3 and 4 established and the value within the limits. A failure needs 1 and a violated limit, and no gap that
could have made the number itself wrong (``Gap.blocks == 'verdict'``: an inapplicable model can fail a requirement as easily
as pass it). A gap that only leaves part of what the requirement covers unexamined (``blocks == 'pass'``: tolerances not
covered, a window that sees no change) does not stop a failure, because what was simulated is a case the requirement covers.
Everything else is indeterminate, and the numbers stay in the result.
"""
from __future__ import annotations

from ..model import Gap, Verdict, plain

ESTABLISHED, NOT_ESTABLISHED, NOT_ASSESSED, NOT_NEEDED = "established", "not_established", "not_assessed", "not_needed"
COMPARED = {Verdict.PASS: "within", Verdict.FAIL: "violated", Verdict.INDETERMINATE: "undecided"}


def model(fact: str, how: str = "", blocks: str = "verdict") -> Gap:
    return Gap("model", fact, how, blocks)


def scenario(fact: str, how: str = "", blocks: str = "pass") -> Gap:
    return Gap("scenario", fact, how, blocks)


def decide(compared: Verdict, gaps: list) -> Verdict:
    """The verdict from what the numbers say against the limits (``compared``) and the gaps of layers 3 and 4."""
    if compared is Verdict.PASS and gaps:
        return Verdict.INDETERMINATE
    if compared is Verdict.FAIL and any(g.blocks == "verdict" for g in gaps):
        return Verdict.INDETERMINATE
    return compared


def reason(verdict: Verdict, compared: Verdict, gaps: list, text: str) -> str:
    """The reason of a result: what the numbers say, and first what stops them from being a verdict."""
    if verdict is compared or not gaps:
        return text
    first = [g for g in gaps if g.blocks == "verdict"] or gaps
    head = "; ".join(g.fact for g in first[:2]) + (f" (and {len(first) - 2} more)" if len(first) > 2 else "")
    how = first[0].how
    return f"{head}. " + (f"{how[:1].upper()}{how[1:]}. " if how else "") + f"Simulation output only: {text}"


def layer(gaps: list, which: str, detail: str = "", assessed: bool = True) -> dict:
    mine = [g for g in gaps if g.layer == which]
    state = NOT_ESTABLISHED if mine else ESTABLISHED if assessed else NOT_ASSESSED
    out = {"state": state, "detail": detail}
    if mine:
        out["missing"] = [{"fact": g.fact, "how": g.how, "withholds": "a pass" if g.blocks == "pass" else "a pass and a failure"} for g in mine]
    return out


def evaluation(*, executed: str, measured: str, gaps: list, compared: Verdict | None, limits: str = "", model_detail: str = "",
               scenario_detail: str = "", assessed: bool = True, extra: dict | None = None) -> dict:
    """The five layers as plain data. ``executed``/``measured``: '' if not, else what. ``compared``: None if nothing was compared."""
    out = {
        "execution": {"state": ESTABLISHED if executed else NOT_ESTABLISHED, "detail": executed},
        "measurement": {"state": "measured" if measured else "none", "detail": measured},
        "model": layer(gaps, "model", model_detail, assessed),
        "scenario": layer(gaps, "scenario", scenario_detail, assessed),
        "limits": {"state": COMPARED.get(compared, "not_compared"), "detail": limits},
    }
    for k, v in (extra or {}).items():
        out[k] = plain(v)
    return out


def connectivity(compared: Verdict, text: str) -> dict:
    """The layers of a result that the connectivity of the actual design decides before anything is simulated."""
    return {"execution": {"state": NOT_NEEDED, "detail": "decided from the connectivity of the actual design, not simulated"},
            "measurement": {"state": "none", "detail": text},
            "model": {"state": NOT_NEEDED, "detail": ""}, "scenario": {"state": NOT_NEEDED, "detail": ""},
            "limits": {"state": COMPARED.get(compared, "not_compared"), "detail": text}}


def withdraw(ev: dict, gap: Gap) -> dict:
    """The layers after a fact found outside the engine (the board's copper) takes a pass back."""
    ev = dict(ev or {})
    lay = dict(ev.get(gap.layer) or {"state": ESTABLISHED, "detail": ""})
    lay["state"] = NOT_ESTABLISHED
    lay["missing"] = [*lay.get("missing", []), {"fact": gap.fact, "how": gap.how, "withholds": "a pass" if gap.blocks == "pass" else "a pass and a failure"}]
    ev[gap.layer] = lay
    return ev
