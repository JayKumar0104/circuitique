"""Design-identity manifest: which exact files a result belongs to."""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import platform
import re
import shutil
import subprocess
import tempfile

from . import __version__
from .model import LoadError, read_input


def sha256_bytes(data: bytes) -> tuple:
    """Return (hex digest, size in bytes)."""
    return hashlib.sha256(data).hexdigest(), len(data)


def sha256_file(path: str) -> tuple:
    """Return (hex digest, size in bytes). Raises LoadError if the file cannot be read."""
    return sha256_bytes(read_input(path))


def kicad_cli_version() -> str | None:
    """Version string of the ``kicad-cli`` named by CIRCUITIQUE_KICAD_CLI (as the verify engines use it) or else found on PATH;
    None if there is none; ``"unknown"`` if the probe fails."""
    given = os.environ.get("CIRCUITIQUE_KICAD_CLI")
    exe = (given if os.path.isfile(given) and os.access(given, os.X_OK) else None) if given else shutil.which("kicad-cli")
    if not exe:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="circuitique-") as cfg:     # kicad-cli writes a configuration even for this
            r = subprocess.run([exe, "--version"], capture_output=True, text=False, timeout=15, env={**os.environ, "KICAD_CONFIG_HOME": cfg})
    except (OSError, subprocess.SubprocessError, ValueError):
        return "unknown"
    if r.returncode != 0:
        return "unknown"
    text = (r.stdout or b"").decode("utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[0] if lines else "unknown"


def utc_now() -> str:
    """UTC time as ISO-8601; honours SOURCE_DATE_EPOCH (whole seconds, 0 to year 9999) for reproducible output.

    An empty variable counts as unset; any other invalid value is a LoadError (exit 2), never silently ignored.
    """
    sde = os.environ.get("SOURCE_DATE_EPOCH")
    if sde:
        if not re.fullmatch(r"[0-9]{1,12}", sde) or int(sde) > _MAX_EPOCH:
            raise LoadError(f"SOURCE_DATE_EPOCH={sde[:40]!r} is not a whole number of seconds between 0 and {_MAX_EPOCH}")
        t = _dt.datetime.fromtimestamp(int(sde), _dt.timezone.utc)
    else:
        t = _dt.datetime.now(_dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


_MAX_EPOCH = 253402300799   # 9999-12-31T23:59:59Z


def make_manifest(paths, roles=None, contents=None) -> dict:
    """Manifest for ``paths`` (a list). ``roles`` optionally maps path -> role label (spec, netlist, board).
    ``contents`` optionally maps path -> the bytes already read; a path not in it is read here, once."""
    cache = dict(contents) if contents else {}
    files = []
    for p in paths:
        if p not in cache:
            cache[p] = read_input(p)
        digest, size = sha256_bytes(cache[p])
        entry = {"path": p, "sha256": digest, "bytes": size}
        if roles and p in roles:
            entry["role"] = roles[p]
        files.append(entry)
    return {
        "tool": "circuitique",
        "tool_version": __version__,
        "python_version": platform.python_version(),
        "kicad_cli_version": kicad_cli_version(),
        "created_utc": utc_now(),
        "files": files,
    }
