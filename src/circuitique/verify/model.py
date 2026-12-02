"""Shared vocabulary of the verification layer.

Four things are kept apart on purpose, because confusing them is how a tool reports a pass it has not earned:

- ``Status``    what happened when an engine was executed (exit code 0 is not a pass);
- ``Verdict``   what is known about an engineering requirement;
- ``Validity``  whether the evidence behind a verdict still describes the files at hand;
- scope         which artifacts, scenario and models a verdict covers (free text and structured references).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, is_dataclass
from enum import Enum


class Status(str, Enum):
    """Execution status of an engine or of one job it ran."""

    COMPLETED = "completed"        # ran to completion and produced output that parsed completely
    UNAVAILABLE = "unavailable"    # the tool is not installed / not found
    UNSUPPORTED = "unsupported"    # the inputs are outside what the engine can evaluate
    FAILED = "failed"              # the tool ran and reported an error
    TIMEOUT = "timeout"
    MALFORMED = "malformed"        # output missing, truncated, unparseable or not finite
    CANCELLED = "cancelled"
    NOT_RUN = "not_run"


class Verdict(str, Enum):
    """What is known about one requirement."""

    PASS = "pass"
    FAIL = "fail"
    NOT_VERIFIED = "not_verified"      # nothing evaluated it (no engine, missing data, engine failure)
    INDETERMINATE = "indeterminate"    # evaluated, but the result does not decide it
    NOT_APPLICABLE = "not_applicable"


class Validity(str, Enum):
    VALID = "valid"
    STALE = "stale"            # an input changed since the evidence was produced
    INCOMPLETE = "incomplete"  # produced, but not all of it (truncated, partial)
    UNBOUND = "unbound"        # not tied to the actual design (for example a model binding that does not match)
    NONE = "none"              # no evidence exists


@dataclass
class Requirement:
    """One independently stated requirement. ``params`` holds the kind-specific fields, as written."""

    id: str
    kind: str
    text: str = ""
    source: str = ""           # where the requirement comes from (document, section, datasheet)
    scenario: str | None = None
    params: dict = field(default_factory=dict)


@dataclass
class Finding:
    """A discrepancy reported by an engine. ``key`` is stable between runs, so two runs can be compared. ``detail``: structured
    data behind the message (a diagnosis), not part of the key and written to a report only when there is some."""

    engine: str
    kind: str
    message: str
    items: list = field(default_factory=list)
    severity: str = "error"      # error | warning | info
    detail: dict = field(default_factory=dict, metadata={"omit_empty": True})

    @property
    def key(self) -> tuple:
        return (self.engine, self.kind, tuple(self.items))


@dataclass
class Measurement:
    name: str
    value: float | None
    unit: str = ""
    scenario: str | None = None
    detail: str = ""


@dataclass
class Gap:
    """A fact that a simulated verdict needs and that is not established. ``layer``: 'model' (model applicability) or
    'scenario' (scenario validity). ``blocks``: 'pass' where a failure still stands without the fact, because what was
    simulated is a case the requirement covers; 'verdict' where the number itself may not describe the design."""

    layer: str
    fact: str
    how: str = ""
    blocks: str = "verdict"


@dataclass
class RequirementResult:
    requirement: str
    verdict: Verdict
    reason: str
    engine: str | None = None
    validity: Validity = Validity.NONE
    status: Status = Status.NOT_RUN       # execution status of the job this verdict rests on
    measurements: list = field(default_factory=list)
    limits: dict = field(default_factory=dict)
    scope: dict = field(default_factory=dict)      # scenario, models, parts and nets the verdict covers
    caveats: list = field(default_factory=list)
    evaluation: dict = field(default_factory=dict)  # simulated requirements: the five layers the verdict rests on (see spice.contract)


@dataclass
class Capability:
    """What an engine can do here and now."""

    engine: str
    available: bool
    version: str | None = None
    executable: str | None = None
    origin: str = "circuitique"      # circuitique | external
    kinds: tuple = ()                # requirement kinds it evaluates
    detail: str = ""


@dataclass
class EngineResult:
    engine: str
    status: Status
    message: str = ""
    version: str | None = None
    results: list = field(default_factory=list)        # RequirementResult
    findings: list = field(default_factory=list)       # Finding
    measurements: list = field(default_factory=list)   # Measurement
    inputs: list = field(default_factory=list)         # artifact roles the engine read
    extra_inputs: dict = field(default_factory=dict)   # path -> sha256 of other files read (models, rule files)
    config: dict = field(default_factory=dict)         # options, seeds, model identities: part of the evidence identity
    waveforms: dict = field(default_factory=dict)      # scenario -> decimated plot data, for reports only
    runtime_s: float = 0.0
    evidence: dict = field(default_factory=dict)       # filled in by the runner


def plain(obj):
    """Convert dataclasses / enums / tuples to JSON-ready structures. Non-finite floats become text, never bare NaN."""
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: plain(v) for k, v in _fields(obj).items()}
    if isinstance(obj, dict):
        return {str(k): plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        seq = sorted(obj) if isinstance(obj, (set, frozenset)) else obj
        return [plain(v) for v in seq]
    if isinstance(obj, float) and (obj != obj or obj in (float("inf"), float("-inf"))):
        return repr(obj)
    return obj


def _fields(obj) -> dict:
    """Every field, except one marked ``omit_empty`` while it is empty: a report without it reads exactly as before it existed."""
    return {f: getattr(obj, f) for f, d in obj.__dataclass_fields__.items() if not (d.metadata.get("omit_empty") and not getattr(obj, f))}


__all__ = ["Status", "Verdict", "Validity", "Requirement", "Finding", "Measurement", "Gap", "RequirementResult", "Capability",
           "EngineResult", "plain", "asdict"]
