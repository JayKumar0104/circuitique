# Supported KiCad formats

## Input files

- **Netlist:** the s-expression netlist written by `kicad-cli sch export netlist --format kicadsexpr` (`.net`).
- **Board:** `.kicad_pcb`. The KiCad 10 syntax (`(net "NAME")` on pads, no board-level net table) is tested. KiCad 9 and earlier write a board-level net table `(net N "NAME")` and pads written `(net N "NAME")`; that form is also read, but only covered by synthetic unit tests.
- **Specification:** YAML, see [METHODOLOGY.md](METHODOLOGY.md).

Only KiCad 10.0.8 files are tested. KiCad 8 and 9 netlists and boards are parsed the same way, using record names taken from KiCad's writers.

For the legacy board form, every pad's number and name is cross-checked against the net table. The board is rejected (exit 2) on a disagreement, a number missing from the table, a table declaring ambiguous names such as `A` and `/A` (even if no pad uses them), a numbered pad net on a board with no net table (only `(net 0 "")`, meaning no net, is accepted there), a quoted number or an unquoted non-numeric token. A quoted single token `(net "1")` is the net *named* `1`, while an unquoted `(net 1)` is net number 1.

## Record allow-lists

The board and netlist readers validate the record keyword of every direct child at each level they parse against an
exact, case-sensitive allow-list (`src/circuitique/pcb.py`, `src/circuitique/netlist.py`). An unknown keyword, a
quoted keyword (`("footprint" ...)`), a case variant (`Footprint`), an empty `()` or an unexpected bare token fails
closed (exit 2). Every accepted name below was taken from KiCad's own writers, read as source at these tags of
https://github.com/KiCad/kicad-source-mirror:

- Board: `pcbnew/plugins/kicad/pcb_plugin.cpp` at 6.0.11 and 7.0.11; `pcbnew/pcb_io/kicad_sexpr/pcb_io_kicad_sexpr.cpp`
  at 8.0.0, 8.0.9, 9.0.0, 9.0.9 and 10.0.8 (with the helpers they call: `page_info.cpp` (`paper`), `title_block.cpp`,
  `embedded_files.cpp`, `kicad_io_utils.cpp` (`uuid`), and `footprint.cpp` for the item types a footprint holds).
- Netlist: `eeschema/netlist_exporters/netlist_exporter_xml.cpp` (the element tree) and `netlist_exporter_kicad.cpp`
  (which writes it as s-expressions; every XML attribute becomes a `(name value)` child record) at the same tags.

"Written by" gives the first and last of those tags whose writer can emit the record at that level. Only the first and
last release of each series were read; a record added and removed again inside one series would be missed. The 6.0.11 / 7.0.11 names are accepted because those writers emit them, not because KiCad 6 / 7 files are supported.

These names are rejected (exit 2) because no writer of those versions emits them at that level: board root
`host`, `page`, `net_class` (KiCad 5 and earlier), `gr_bbox` (only inside pad primitives), `rule_area`, `teardrops`,
`component_classes`; footprint `allow_soldermask_bridges` (a token inside `attr`), `teardrops`, `rule_area`; pad
`copper_clearance`, `solder_mask_clearance`, `solder_paste_clearance`, `solder_paste_ratio`, `custom`, list-form
`(locked ...)`; netlist design `comment`, `title_block` (they sit under `sheet`); comp `tstamp`, `exclude_from_bom`,
`exclude_from_board`, `dnp` (these appear only as property names); libsource `docs`, `aliases`; libpart `aliases`.

## Connectivity-bearing records

`footprint`, `pad` and its `net`, the legacy board net table `net`, and the netlist `comp`, `net` and `node` records are
always parsed and compared; none is ever skipped. Everything else is validated by name only. Records accepted by name
that describe connectivity-related metadata but do not change any pad or node net, which the tool does not evaluate:
footprint `net_tie_pad_groups`, `duplicate_pad_numbers_are_jumpers` and `jumper_pad_groups`; netlist comp
`duplicate_pin_numbers_are_jumpers` and `jumper_pin_groups`; board and netlist `variants` / footprint `variant` (the
base design is checked, not a variant). Pad nets and node nets stay explicit in the files and are compared as written.

## Levels with a single record name

Netlist `(components ...)`: `comp`; `(nets ...)`: `net`; `(libparts ...)`: `libpart`; `(libraries ...)`: `library`;
`(fields ...)`: `field`; libpart `(footprints ...)`: `fp`; libpart `(pins ...)`: `pin`; `(groups ...)`: `group`
(10.0.8); `(variants ...)`: `variant` (10.0.8). Board pads may also carry the positional type (`thru_hole`, `smd`,
`connect`, `np_thru_hole`) and shape (`circle`, `rect`, `oval`, `trapezoid`, `roundrect`, `custom`).

## Accepted names per level

### Board root `(kicad_pcb ...)`

| Record | Written by |
|---|---|
| `arc` | 6.0.11 - 10.0.8 |
| `barcode` | 10.0.8 |
| `dimension` | 6.0.11 - 10.0.8 |
| `embedded_files` | 9.0.0 - 10.0.8 |
| `embedded_fonts` | 9.0.0 - 10.0.8 |
| `footprint` | 6.0.11 - 10.0.8 |
| `general` | 6.0.11 - 10.0.8 |
| `generated` | 8.0.0 - 10.0.8 |
| `generator` | 6.0.11 - 10.0.8 |
| `generator_version` | 8.0.0 - 10.0.8 |
| `gr_arc` | 6.0.11 - 10.0.8 |
| `gr_circle` | 6.0.11 - 10.0.8 |
| `gr_curve` | 6.0.11 - 10.0.8 |
| `gr_line` | 6.0.11 - 10.0.8 |
| `gr_poly` | 6.0.11 - 10.0.8 |
| `gr_rect` | 6.0.11 - 10.0.8 |
| `gr_text` | 6.0.11 - 10.0.8 |
| `gr_text_box` | 7.0.11 - 10.0.8 |
| `group` | 6.0.11 - 10.0.8 |
| `image` | 7.0.11 - 10.0.8 |
| `layers` | 6.0.11 - 10.0.8 |
| `net` | 6.0.11 - 9.0.9 |
| `paper` | 6.0.11 - 10.0.8 |
| `point` | 10.0.8 |
| `property` | 6.0.11 - 10.0.8 |
| `segment` | 6.0.11 - 10.0.8 |
| `setup` | 6.0.11 - 10.0.8 |
| `table` | 9.0.0 - 10.0.8 |
| `target` | 6.0.11 - 10.0.8 |
| `title_block` | 6.0.11 - 10.0.8 |
| `variants` | 10.0.8 |
| `version` | 6.0.11 - 10.0.8 |
| `via` | 6.0.11 - 10.0.8 |
| `zone` | 6.0.11 - 10.0.8 |

### Footprint `(footprint ...)`

| Record | Written by |
|---|---|
| `at` | 6.0.11 - 10.0.8 |
| `attr` | 6.0.11 - 10.0.8 |
| `autoplace_cost180` | 6.0.11 |
| `autoplace_cost90` | 6.0.11 |
| `barcode` | 10.0.8 |
| `clearance` | 6.0.11 - 10.0.8 |
| `component_classes` | 9.0.0 - 10.0.8 |
| `descr` | 6.0.11 - 10.0.8 |
| `dimension` | 6.0.11 - 10.0.8 |
| `duplicate_pad_numbers_are_jumpers` | 10.0.8 |
| `embedded_files` | 9.0.0 - 10.0.8 |
| `embedded_fonts` | 9.0.0 - 10.0.8 |
| `fp_arc` | 6.0.11 - 10.0.8 |
| `fp_circle` | 6.0.11 - 10.0.8 |
| `fp_curve` | 6.0.11 - 10.0.8 |
| `fp_line` | 6.0.11 - 10.0.8 |
| `fp_poly` | 6.0.11 - 10.0.8 |
| `fp_rect` | 6.0.11 - 10.0.8 |
| `fp_text` | 6.0.11 - 10.0.8 |
| `fp_text_box` | 7.0.11 - 10.0.8 |
| `generator` | 6.0.11 - 10.0.8 |
| `generator_version` | 8.0.0 - 10.0.8 |
| `group` | 6.0.11 - 10.0.8 |
| `image` | 7.0.11 - 10.0.8 |
| `jumper_pad_groups` | 10.0.8 |
| `layer` | 6.0.11 - 10.0.8 |
| `locked` | 8.0.0 - 10.0.8 |
| `model` | 6.0.11 - 10.0.8 |
| `net_tie_pad_groups` | 7.0.11 - 10.0.8 |
| `pad` | 6.0.11 - 10.0.8 |
| `path` | 6.0.11 - 10.0.8 |
| `placed` | 8.0.0 - 10.0.8 |
| `point` | 10.0.8 |
| `private_layers` | 7.0.11 - 10.0.8 |
| `property` | 6.0.11 - 10.0.8 |
| `sheetfile` | 8.0.0 - 10.0.8 |
| `sheetname` | 8.0.0 - 10.0.8 |
| `solder_mask_margin` | 6.0.11 - 10.0.8 |
| `solder_paste_margin` | 6.0.11 - 10.0.8 |
| `solder_paste_margin_ratio` | 9.0.0 - 10.0.8 |
| `solder_paste_ratio` | 6.0.11 - 8.0.9 |
| `stackup` | 10.0.8 |
| `table` | 9.0.0 - 10.0.8 |
| `tags` | 6.0.11 - 10.0.8 |
| `tedit` | 6.0.11 |
| `thermal_gap` | 6.0.11 |
| `thermal_width` | 6.0.11 |
| `tstamp` | 6.0.11 - 7.0.11 |
| `units` | 10.0.8 |
| `uuid` | 8.0.0 - 10.0.8 |
| `variant` | 10.0.8 |
| `version` | 6.0.11 - 10.0.8 |
| `zone` | 6.0.11 - 10.0.8 |
| `zone_connect` | 6.0.11 - 10.0.8 |
| bare token `locked` | 6.0.11 - 7.0.11 |
| bare token `placed` | 6.0.11 - 7.0.11 |

### Pad `(pad NUMBER TYPE SHAPE ...)`

| Record | Written by |
|---|---|
| `at` | 6.0.11 - 10.0.8 |
| `back_post_machining` | 10.0.8 |
| `backdrill` | 10.0.8 |
| `chamfer` | 6.0.11 - 10.0.8 |
| `chamfer_ratio` | 6.0.11 - 10.0.8 |
| `clearance` | 6.0.11 - 10.0.8 |
| `die_delay` | 10.0.8 |
| `die_length` | 6.0.11 - 10.0.8 |
| `drill` | 6.0.11 - 10.0.8 |
| `front_post_machining` | 10.0.8 |
| `keep_end_layers` | 6.0.11 - 10.0.8 |
| `layers` | 6.0.11 - 10.0.8 |
| `net` | 6.0.11 - 10.0.8 |
| `options` | 6.0.11 - 10.0.8 |
| `padstack` | 9.0.0 - 10.0.8 |
| `pinfunction` | 6.0.11 - 10.0.8 |
| `pintype` | 6.0.11 - 10.0.8 |
| `primitives` | 6.0.11 - 10.0.8 |
| `property` | 6.0.11 - 10.0.8 |
| `rect_delta` | 6.0.11 - 10.0.8 |
| `remove_unused_layers` | 6.0.11 - 10.0.8 |
| `roundrect_rratio` | 6.0.11 - 10.0.8 |
| `size` | 6.0.11 - 10.0.8 |
| `solder_mask_margin` | 6.0.11 - 10.0.8 |
| `solder_paste_margin` | 6.0.11 - 10.0.8 |
| `solder_paste_margin_ratio` | 6.0.11 - 10.0.8 |
| `teardrops` | 8.0.0 - 10.0.8 |
| `tenting` | 10.0.8 |
| `tertiary_drill` | 10.0.8 |
| `thermal_bridge_angle` | 7.0.11 - 10.0.8 |
| `thermal_bridge_width` | 7.0.11 - 10.0.8 |
| `thermal_gap` | 6.0.11 - 10.0.8 |
| `thermal_width` | 6.0.11 |
| `tstamp` | 6.0.11 - 7.0.11 |
| `uuid` | 8.0.0 - 10.0.8 |
| `zone_connect` | 6.0.11 - 10.0.8 |
| `zone_layer_connections` | 7.0.11 - 10.0.8 |
| bare token `locked` | 6.0.11 - 7.0.11 |

### Netlist root `(export ...)`

| Record | Written by |
|---|---|
| `components` | 6.0.11 - 10.0.8 |
| `design` | 6.0.11 - 10.0.8 |
| `groups` | 10.0.8 |
| `libparts` | 6.0.11 - 10.0.8 |
| `libraries` | 6.0.11 - 10.0.8 |
| `nets` | 6.0.11 - 10.0.8 |
| `variants` | 10.0.8 |
| `version` | 6.0.11 - 10.0.8 |

### Netlist `(design ...)`

| Record | Written by |
|---|---|
| `date` | 6.0.11 - 10.0.8 |
| `sheet` | 6.0.11 - 10.0.8 |
| `source` | 6.0.11 - 10.0.8 |
| `textvar` | 6.0.11 - 10.0.8 |
| `tool` | 6.0.11 - 10.0.8 |

### Netlist `(comp ...)`

| Record | Written by |
|---|---|
| `component_classes` | 9.0.0 - 10.0.8 |
| `datasheet` | 6.0.11 - 10.0.8 |
| `description` | 8.0.0 - 10.0.8 |
| `duplicate_pin_numbers_are_jumpers` | 10.0.8 |
| `fields` | 6.0.11 - 10.0.8 |
| `footprint` | 6.0.11 - 10.0.8 |
| `jumper_pin_groups` | 10.0.8 |
| `libsource` | 6.0.11 - 10.0.8 |
| `property` | 6.0.11 - 10.0.8 |
| `ref` | 6.0.11 - 10.0.8 |
| `sheetpath` | 6.0.11 - 10.0.8 |
| `tstamps` | 6.0.11 - 10.0.8 |
| `units` | 10.0.8 |
| `value` | 6.0.11 - 10.0.8 |
| `variants` | 10.0.8 |

### Netlist `(libsource ...)`

| Record | Written by |
|---|---|
| `description` | 6.0.11 - 10.0.8 |
| `lib` | 6.0.11 - 10.0.8 |
| `part` | 6.0.11 - 10.0.8 |

### Netlist `(property ...)`

| Record | Written by |
|---|---|
| `name` | 6.0.11 - 10.0.8 |
| `value` | 6.0.11 - 10.0.8 |

### Netlist `(libpart ...)`

| Record | Written by |
|---|---|
| `description` | 6.0.11 - 10.0.8 |
| `docs` | 6.0.11 - 10.0.8 |
| `fields` | 6.0.11 - 10.0.8 |
| `footprints` | 6.0.11 - 10.0.8 |
| `lib` | 6.0.11 - 10.0.8 |
| `part` | 6.0.11 - 10.0.8 |
| `pins` | 6.0.11 - 10.0.8 |

### Netlist libpart `(pin ...)`

| Record | Written by |
|---|---|
| `name` | 6.0.11 - 10.0.8 |
| `num` | 6.0.11 - 10.0.8 |
| `type` | 6.0.11 - 10.0.8 |

### Netlist `(library ...)`

| Record | Written by |
|---|---|
| `logical` | 6.0.11 - 10.0.8 |
| `uri` | 6.0.11 - 10.0.8 |

### Netlist `(net ...)`

| Record | Written by |
|---|---|
| `class` | 9.0.0 - 10.0.8 |
| `code` | 6.0.11 - 10.0.8 |
| `name` | 6.0.11 - 10.0.8 |
| `node` | 6.0.11 - 10.0.8 |

### Netlist `(node ...)`

| Record | Written by |
|---|---|
| `pin` | 6.0.11 - 10.0.8 |
| `pinfunction` | 6.0.11 - 10.0.8 |
| `pintype` | 6.0.11 - 10.0.8 |
| `ref` | 6.0.11 - 10.0.8 |

## Native files used for validation (not committed)

Demo boards (`demos/` at 8.0.9, 9.0.9 and 10.0.8) and QA netlists (`qa/data/eeschema/netlists/`) from the KiCad source
tree were also parsed locally; they are third-party files and aren't part of this repository. All their record names are
accepted. All 7 netlists and 15 of the 19 boards load. The other four are rejected for reasons other than record names:
duplicate footprint references (`STITCH1` in tinytapeout-demo, `REF**` in jetson-agx-thor-baseboard), a footprint with
an empty Reference (One-Air-Max), and a malformed file (the 9.0.9 copy of RoyalBlue54L-Feather; the 10.0.8 copy loads).
Most boards at the 10.0.8 tag were saved by 9.0 or 9.99 builds, and `video.kicad_pcb` (version 20260206) is the one
true 10.0 board. See [LIMITATIONS.md](LIMITATIONS.md).
