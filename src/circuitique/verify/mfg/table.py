"""Strict reading of the CSV files that go to an assembler (BOM and placement)."""
from __future__ import annotations

import csv
from dataclasses import dataclass
import io

from .common import Incomplete, Unreadable, choice, keys, text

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
