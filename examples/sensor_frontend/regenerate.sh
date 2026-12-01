#!/bin/sh
# Rebuild every generated file of this example from the scripts in tools/ and the project file.
# Needs KiCad 10.0 (kicad-cli and the Python that comes with it). Not needed to run Circuitique or its tests.
#
# Usage: ./regenerate.sh            rebuild the committed files
#        ./regenerate.sh --check    rebuild into a temporary directory and compare with the committed files
# Environment: KICAD_CLI, KICAD_PYTHON, KICAD_SHARE override the macOS locations.
#
# Routing takes about a minute. Dates, versions and paths in the exports are replaced with fixed text (tools/normalise.py),
# so a rebuild with the same KiCad release gives identical bytes.
set -eu
cd "$(dirname "$0")"
HERE=$(pwd)
APP=/Applications/KiCad/KiCad.app/Contents
KICAD_CLI="${KICAD_CLI:-$(command -v kicad-cli || echo $APP/MacOS/kicad-cli)}"
KICAD_PYTHON="${KICAD_PYTHON:-$APP/Frameworks/Python.framework/Versions/Current/bin/python3}"
KICAD_SHARE="${KICAD_SHARE:-$APP/SharedSupport}"
export PYTHONDONTWRITEBYTECODE=1
N=sensor_frontend
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
export KICAD_CONFIG_HOME="$TMP/config"
mkdir -p "$TMP/config/10.0" "$TMP/b/fab/gerbers"
cp "$KICAD_SHARE/template/sym-lib-table" "$KICAD_SHARE/template/fp-lib-table" "$TMP/config/10.0/"
B="$TMP/b"
run() { "$@" >"$TMP/log" 2>&1 || { cat "$TMP/log" >&2; echo "failed: $*" >&2; exit 1; }; }

# Schematic and netlist
cp $N.kicad_pro "$B/"
run python3 tools/make_schematic.py "$KICAD_SHARE/symbols" "$B/$N.kicad_sch"
run "$KICAD_CLI" sch upgrade --force "$B/$N.kicad_sch"
run "$KICAD_CLI" sch export netlist --format kicadsexpr -o "$B/$N.net" "$B/$N.kicad_sch"
# Board
run "$KICAD_PYTHON" "$HERE/tools/make_board.py" "$KICAD_SHARE/footprints" "$B/$N.net" "$B/$N.kicad_pcb"
# Fabrication files. R6 stays in the BOM with DNP set (DESCRIPTION.md section 3).
run "$KICAD_CLI" sch export bom -o "$B/fab/bom.csv" --ref-range-delimiter "" \
    --fields 'Reference,Value,Footprint,${QUANTITY},${DNP},MPN,Manufacturer,Tolerance,Voltage' \
    --labels 'Reference,Value,Footprint,Quantity,DNP,MPN,Manufacturer,Tolerance,Voltage' \
    --group-by 'Value,Footprint,${DNP},MPN,Manufacturer,Tolerance,Voltage' "$B/$N.kicad_sch"
run "$KICAD_CLI" pcb export pos --format csv --units mm --side both --use-drill-file-origin -o "$B/fab/pos.csv" "$B/$N.kicad_pcb"
run "$KICAD_CLI" pcb export gerbers --use-drill-file-origin -o "$B/fab/gerbers" \
    -l F.Cu,B.Cu,F.Paste,B.Paste,F.SilkS,B.SilkS,F.Mask,B.Mask,Edge.Cuts "$B/$N.kicad_pcb"
run "$KICAD_CLI" pcb export drill --format excellon --drill-origin plot --excellon-units mm --excellon-separate-th -o "$B/fab/gerbers/" "$B/$N.kicad_pcb"
run "$KICAD_CLI" pcb export ipcd356 -o "$B/fab/board.ipc" "$B/$N.kicad_pcb"
run python3 tools/normalise.py "$B"
run python3 tools/make_assembly_pos.py "$B/$N.kicad_pcb" "$B/fab/assembly_pos.csv"
rm -f "$B"/*.kicad_prl "$B"/*-bak "$B"/*.lck

FILES="$N.kicad_sch $N.kicad_pcb $N.net"
if [ "${1:-}" = "--check" ]; then
    for f in $FILES; do cmp "$B/$f" "$f" || { echo "DIFFERENT: $f"; exit 1; }; done
    diff -r "$B/fab" fab || { echo "DIFFERENT: fab"; exit 1; }
    echo "identical: $FILES fab/"
else
    rm -rf fab
    for f in $FILES; do cp "$B/$f" "$f"; done
    cp -R "$B/fab" fab
    shasum -a 256 $FILES $(find fab -type f | LC_ALL=C sort)
fi
