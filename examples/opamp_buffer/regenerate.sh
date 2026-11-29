#!/bin/sh
# Re-export the netlist from the committed schematic with KiCad's command-line tool.
# Needs KiCad 10 (kicad-cli). Not needed to run CircuitVerify or its tests.
#
# Two header fields of the export are machine- and time-specific (the absolute
# schematic path and the export date); they are replaced with fixed text so the
# committed file does not contain a local path and is reproducible.
#
# Usage: ./regenerate.sh [path/to/kicad-cli]
set -eu
cd "$(dirname "$0")"
KICAD_CLI="${1:-$(command -v kicad-cli || echo /Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli)}"
"$KICAD_CLI" sch export netlist --format kicadsexpr -o opamp_buffer.net.tmp opamp_buffer.kicad_sch >/dev/null 2>&1
python3 - <<'PY'
import re
s = open("opamp_buffer.net.tmp").read()
s = re.sub(r'\(source "[^"]*"\)', '(source "opamp_buffer.kicad_sch")', s, count=1)
s = re.sub(r'\(date "[^"]*"\)', '(date "normalised")', s, count=1)
open("opamp_buffer.net", "w").write(s)
PY
rm -f opamp_buffer.net.tmp
sha256sum opamp_buffer.net 2>/dev/null || shasum -a 256 opamp_buffer.net
