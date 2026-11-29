"""Design-identity manifest: which exact files a result belongs to."""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
import shutil
import subprocess

from . import __version__
from .model import LoadError


def sha256_file(path: str) -> tuple:
    """Return (hex digest, size in bytes). Raises LoadError if the file cannot be read."""
    h = hashlib.sha256()
    n = 0
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
                n += len(chunk)
    except OSError as e:
        raise LoadError(f"cannot hash {path}: {e}") from e
    return h.hexdigest(), n


def kicad_cli_version():
    """Version string of ``kicad-cli`` if it is on PATH, else None. Never required."""
    exe = shutil.which("kicad-cli")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    out = (r.stdout or "").strip().splitlines()
    return out[0].strip() if r.returncode == 0 and out else None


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


def make_manifest(paths, roles=None) -> dict:
    """Manifest for ``paths`` (a list). ``roles`` optionally maps path -> role label (spec, netlist, board)."""
    files = []
    for p in paths:
        digest, size = sha256_file(p)
        entry = {"path": p, "sha256": digest, "bytes": size}
        if roles and p in roles:
            entry["role"] = roles[p]
        files.append(entry)
    return {
        "tool": "circuitverify",
        "tool_version": __version__,
        "kicad_cli_version": kicad_cli_version(),
        "created_utc": utc_now(),
        "files": files,
    }
