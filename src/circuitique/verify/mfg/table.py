"""Strict reading of the CSV files that go to an assembler (BOM and placement)."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import io

import re

from .common import Check, Incomplete, Unreadable, choice, keys, text

DELIMITERS = {",": ",", ";": ";", "tab": "\t", "comma": ",", "semicolon": ";"}


@dataclass
class Table:
    header: list
    rows: list             # (line number, cells); blank rows are left out
    cols: dict             # role -> column index
    delimiter: str

    def cell(self, row, role: str) -> str:
        i = self.cols.get(role)
        return "" if i is None else row[1][i].strip()


NEGATIVE = ("dnp", "dni", "dnf", "dnm", "dns", "nm", "ni", "nf", "np", "nc", "nofit", "nostuff", "nopop", "nomount", "nopopulate", "noload",
            "unpopulated", "unfitted", "unmounted", "unstuffed", "omit", "omitted", "exclude", "excluded", "skip", "depopulate", "depopulated")
POSITIVE = ("fit", "fitted", "populate", "populated", "population", "pop", "mount", "mounted", "mounting", "stuff", "stuffed", "stuffing", "install",
            "installed", "place", "placed", "assemble", "assembled", "assembly", "load", "loaded", "solder", "soldered", "include", "included")
OTHER = ("config", "configuration", "variant", "variants", "option", "options", "buildoption", "assemblyoption", "assemblyvariant", "fitting",
         "populationstatus", "status", "bomstatus", "state")
_NOT_WORDS = ("not", "no", "non", "un")
_VERB = "(?:populate|place|fit|mount|install|stuff|assemble|solder|load)"
NOT_FITTED_TEXT = re.compile(rf"\b(?:dnp|dni|dnf|dnm|dns|nofit|nostuff|unpopulated|unfitted|do not {_VERB}|don t {_VERB}|no (?:fit|pop|stuff|mount|load)|"
                             r"not (?:to be )?(?:fitted|populated|mounted|placed|installed|assembled|stuffed))\b")


def population(heading: str) -> str | None:
    """Does a heading look as if its column says which parts are fitted? 'negative' (DNP ...), 'positive' (Fitted ...), 'other'."""
    split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", heading)
    words = [w for w in re.split(r"[^a-z]+", split.lower()) if w]
    joined = "".join(words)
    if joined in NEGATIVE or joined.endswith("s") and joined[:-1] in NEGATIVE:
        return "negative"
    for i, w in enumerate(words):
        if w in _NOT_WORDS and any(x in POSITIVE for x in words[i + 1:]):
            return "negative"
    if joined in POSITIVE:
        return "positive"
    if joined in OTHER:
        return "other"
    core = [w for w in words if w not in ("is", "to", "be", "part", "parts", "component", "components", "flag", "in", "this", "build", "pcba", "pcb",
                                          "smt", "smd", "tht", "yes", "y", "n", "status", "option", "should", "or", "the", "on", "board", "for",
                                          "do", "not", "no")]
    if any(w in NEGATIVE for w in core):
        return "negative"
    if core and all(w in POSITIVE for w in core):
        return "negative" if any(w in _NOT_WORDS for w in words) else "positive"
    if core and all(w in POSITIVE + OTHER for w in core):
        return "other"
    return None


def other_columns(c: Check, t: Table, section: str, kind: str, dnp_role: bool = True) -> None:
    """Columns nothing is compared with are named; one that seems to say which parts are fitted leaves the result open."""
    used = set(t.cols.values())
    rest = []
    for i, h in enumerate(t.header):
        if i == t.cols.get("dnp") or i == t.cols.get("reference"):
            continue
        marks = sorted({(line, cells[i].strip()) for line, cells in t.rows if NOT_FITTED_TEXT.search(" ".join(re.split(r"[^a-z0-9]+", cells[i].lower())))})
        if marks and i in used:
            c.unsure(f"{kind}.population_text", f"line {marks[0][0]}: {marks[0][1]!r} in the column {h!r} may say that the part is not fitted; "
                     "what is fitted must be said in the DNP column" if dnp_role else
                     f"line {marks[0][0]}: {marks[0][1]!r} in the column {h!r} may say that the part is not fitted", h)
        if i in used:
            continue
        if population(h) and any(cells[i].strip() for _, cells in t.rows):
            how = f"name it under manufacturing.{section}.columns as dnp, or remove it" if dnp_role else "remove it"
            c.unsure(f"{kind}.population_column", f"the column {h!r} may say which parts are fitted, and is not used; {how}", h)
        elif marks:
            how = f"name it under manufacturing.{section}.columns as dnp, or remove it" if dnp_role else "remove it"
            c.unsure(f"{kind}.population_column", f"the column {h!r} marks a part as not fitted ({marks[0][1]!r}, line {marks[0][0]}), and is not used; {how}", h)
        if any(cells[i].strip() for _, cells in t.rows):
            rest.append(h.strip() or f"column {i + 1}")
    if rest:
        c.caveat(f"columns of the file that are not compared with anything: {', '.join(rest)}")


def _columns(header: list, aliases: dict, stated: dict, what: str) -> dict:
    cols: dict = {}
    low = [h.strip().lower() for h in header]
    for role, names in aliases.items():
        if role in stated:
            hits = [i for i, h in enumerate(header) if h.strip() == stated[role]]
            if not hits:
                raise Unreadable(f"{what}: there is no column {stated[role]!r} (stated for {role}); columns: {', '.join(header)}")
        else:
            hits = [i for i, h in enumerate(low) if h in names]
        if len(hits) > 1:
            raise Unreadable(f"{what}: more than one column could be the {role} ({', '.join(header[i] for i in hits)}); state which")
        if hits:
            cols[role] = hits[0]
    seen: dict = {}
    for role, i in cols.items():
        if i in seen:
            raise Unreadable(f"{what}: the column {header[i]!r} is used for both {seen[i]} and {role}")
        seen[i] = role
    return cols


def read_table(data: bytes, what: str, aliases: dict, stated: dict, delimiter: str | None, required) -> Table:
    """A delimited table with one header row. Rows of another width than the header are an error, never padded or cut."""
    if not data.strip():
        raise Incomplete(f"{what}: the file is empty")
    if b"\0" in data:
        raise Unreadable(f"{what}: the file contains NUL bytes")
    try:
        body = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise Unreadable(f"{what}: not UTF-8 text ({e})") from e
    body = body.replace("\r\n", "\n")
    if "\r" in body:
        raise Unreadable(f"{what}: stray carriage returns")
    if delimiter is None:
        first = next((x for x in body.split("\n") if x.strip()), "")
        counts = {d: len(_split(first, d, what)) for d in (",", ";", "\t")}
        best = max(counts.values())
        hits = [d for d, n in counts.items() if n == best]
        if best < 2 or len(hits) != 1:
            raise Unreadable(f"{what}: cannot tell the delimiter from the header {first[:60]!r}; state it")
        delimiter = hits[0]
    header, rows = None, []
    reader = csv.reader(io.StringIO(body, newline=""), delimiter=delimiter, strict=True)
    try:
        for cells in reader:
            if not any(c.strip() for c in cells):
                continue
            if header is None:
                header = cells
                continue
            if len(cells) != len(header):
                raise Unreadable(f"{what}: line {reader.line_num} has {len(cells)} cells, the header has {len(header)}")
            rows.append((reader.line_num, cells))
    except csv.Error as e:
        raise Unreadable(f"{what}: line {reader.line_num}: {e}") from e
    if header is None:
        raise Incomplete(f"{what}: there is no header")
    cols = _columns(header, aliases, stated, what)
    for role in required:
        if role not in cols:
            raise Unreadable(f"{what}: no {role} column found among: {', '.join(header)}")
    return Table(header, rows, cols, delimiter)


def _split(line: str, delimiter: str, what: str) -> list:
    try:
        return next(csv.reader([line], delimiter=delimiter, strict=True), [])
    except csv.Error:
        return []


def table_options(cfg: dict, where: str, aliases: dict) -> tuple:
    """(stated columns, delimiter) of an intent section, validated."""
    cols = {k: text(v, f"{where}: columns: {k}") for k, v in keys(cfg.get("columns"), f"{where}: columns", aliases).items()}
    d = cfg.get("delimiter")
    return cols, None if d is None else DELIMITERS[choice(d, f"{where}: delimiter", tuple(DELIMITERS))]
