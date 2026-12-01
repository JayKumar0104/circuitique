"""Part list of the sensor_frontend example, used by make_schematic.py (and by nothing that checks the design).

Plain data, transcribed from DESCRIPTION.md. Not needed to USE Circuitique.
"""
R0603, C0603 = "Resistor_SMD:R_0603_1608Metric", "Capacitor_SMD:C_0603_1608Metric"
HDR = "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_"

YAGEO, MICROCHIP = "Yageo", "Microchip"
RES = {"10k": "RC0603FR-0710KL", "1k": "RC0603FR-071KL", "100k": "RC0603FR-07100KL"}
CAP = {"10nF": "CC0603KRX7R9BB103", "100nF": "CC0603KRX7R9BB104"}


def res(value):
    return ("Device:R", value, R0603, {"MPN": RES[value], "Manufacturer": YAGEO, "Tolerance": "1%"})


def cap(value):
    return ("Device:C", value, C0603, {"MPN": CAP[value], "Manufacturer": YAGEO, "Tolerance": "10%", "Voltage": "50V"})


# ref -> (library symbol, value, footprint, fields)
PARTS = {
    "J1": ("Connector:Screw_Terminal_01x02", "12V_IN",
           "TerminalBlock_Phoenix:TerminalBlock_Phoenix_MKDS-1,5-2-5.08_1x02_P5.08mm_Horizontal",
           {"MPN": "1715721", "Manufacturer": "Phoenix Contact"}),
    "J2": ("Connector_Generic:Conn_01x03", "SENSOR", HDR + "Vertical", {"MPN": "", "Manufacturer": ""}),
    "J3": ("Connector_Generic:Conn_01x03", "OUTPUT", HDR + "Horizontal", {"MPN": "", "Manufacturer": ""}),
    "D1": ("Diode:SS14", "SS14", "Diode_SMD:D_SMA", {"MPN": "SS14-E3/61T", "Manufacturer": "Vishay", "Voltage": "40V"}),
    "D2": ("Device:LED", "LED_RED", "LED_SMD:LED_0603_1608Metric", {"MPN": "150060RS75000", "Manufacturer": "Wurth Elektronik"}),
    "U1": ("Amplifier_Operational:MCP6001-OT", "MCP6001-OT", "Package_TO_SOT_SMD:SOT-23-5",
           {"MPN": "MCP6001T-I/OT", "Manufacturer": MICROCHIP}),
    "U2": ("Regulator_Linear:AMS1117-5.0", "AMS1117-5.0", "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
           {"MPN": "AMS1117-5.0", "Manufacturer": "Advanced Monolithic Systems"}),
    "C1": ("Device:C", "10uF", "Capacitor_SMD:C_1206_3216Metric",
           {"MPN": "GRM31CR61E106KA12L", "Manufacturer": "Murata", "Tolerance": "10%", "Voltage": "25V"}),
    "C2": ("Device:C_Polarized", "22uF", "Capacitor_Tantalum_SMD:CP_EIA-3528-21_Kemet-B",
           {"MPN": "T491B226K016AT", "Manufacturer": "KEMET", "Tolerance": "10%", "Voltage": "16V"}),
    "C3": cap("10nF"), "C4": cap("100nF"), "C5": cap("10nF"),
    "R1": res("10k"), "R2": res("10k"), "R3": res("10k"), "R4": res("1k"), "R5": res("1k"), "R6": res("100k"),
    "H1": ("Mechanical:MountingHole", "MountingHole", "MountingHole:MountingHole_2.7mm_M2.5", {}),
    "H2": ("Mechanical:MountingHole", "MountingHole", "MountingHole:MountingHole_2.7mm_M2.5", {}),
    "FID1": ("Mechanical:Fiducial", "Fiducial", "Fiducial:Fiducial_1mm_Mask2mm", {}),
    "FID2": ("Mechanical:Fiducial", "Fiducial", "Fiducial:Fiducial_1mm_Mask2mm", {}),
}
DNP = {"R6"}                              # kept in the BOM, not fitted
NOT_IN_BOM = {"H1", "H2", "FID1", "FID2"}
NOT_IN_POS = {"H1", "H2"}                 # mounting holes are not placed; KiCad keeps fiducials in its position file
