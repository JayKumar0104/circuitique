"""Reader for SPICE model files: a strict allow-list, because ngspice executes what it reads.

A model file can contain a ``.control`` block, which can run shell commands, and can include other files. Nothing of the
file is handed to ngspice unless every line is on the allow-list below, and the accepted text is copied into the deck, so
ngspice itself never opens a file. The second purpose is correctness: ngspice silently reads ``4k7`` as 4 kohm, ``1M`` as
1 milliohm, ``10k 5k`` as 5 kohm and drops malformed lines, so number and card forms that it would misread are refused.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from ...model import LoadError

MAX_BYTES = 1_000_000
FIRM_OHM = 1e5      # a divider or a pull-up inside a part is below it, the input resistance of an amplifier above
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.\-]{0,63}\Z")
_PART_NAME = re.compile(r"[1-9][A-Za-z]{1,3}\d{2,5}[A-Za-z0-9_\-]{0,24}\Z")       # 2N3904, 1N4148W, 2SC1815: a name, not a number
_NODE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_+\-.#]{0,63}\Z")
# anything that looks like a number, with whatever is glued to it
_NUMBERISH = re.compile(r"(?<![\w.])(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?[\w.]*")
_NUMBER = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d{1,3})?(?:[tTgGkKmunpfUNP]|[mM][eE][gG])?\Z")
_SIGNED = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d{1,3})?(?:[tTgGkKmunpfUNP]|[mM][eE][gG])?\Z")
_KV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.+\Z")
MODEL_TYPES = {"d": "D", "npn": "Q", "pnp": "Q", "nmos": "M", "pmos": "M", "vdmos": "M", "vdmosn": "M", "vdmosp": "M", "njf": "J",
               "pjf": "J", "sw": "S", "csw": "S", "r": "R", "c": "C", "l": "L"}
_FORBIDDEN = re.compile(r"\b(?:system|shell|control|endc|csparam|include|lib|source|load|write|wrdata|codemodel|pre_osdi|osdi|"
                        r"file|alterparam|alter|set|echo|optran|fopen|cd|edit|pwlfile|filesource|table_file|"
                        r"agauss|gauss|unif|aunif|sgauss|sunif|limit_random|random|rnd|poisson|exponential|time|hertz)\b|//", re.I)
_BEHAVIOURAL_RISK = re.compile(r"/|\*\*|\^|\b(?:ln|log|log10|sqrt|pow|pwr|exp|tan)\s*\(", re.I)


class ModelError(LoadError):
    """The model file is missing, malformed or contains something that is not allowed."""


@dataclass
class Subckt:
    name: str
    ports: list
    params: dict = field(default_factory=dict)
    nodes: set = field(default_factory=set)
    dc: list = field(default_factory=list)        # (node, node) pairs joined by something that conducts at DC
    firm: list = field(default_factory=list)      # those of them that give a node a voltage: no junctions, and no resistor that is not known to be at most FIRM_OHM
    calls: list = field(default_factory=list)     # (subckt name, nodes)
    names: list = field(default_factory=list)     # element name of each call
    computed: list = field(default_factory=list)  # R, C, L elements whose value is an expression: read back after parsing


@dataclass
class ModelFile:
    text: str = ""                                # the accepted logical lines, normalised
    subckts: dict = field(default_factory=dict)   # lower-case name -> Subckt
    models: dict = field(default_factory=dict)    # lower-case name -> element letter (top level only)
    risky: bool = False                           # behavioural expressions whose domain errors ngspice reports as 0 or 1e99

    def computed(self, name: str, inst: str) -> list:
        """ngspice's names of every R, C and L with a computed value inside instance ``inst`` of a subcircuit."""
        s = self.subckts[name.lower()]
        out = [f"{e[0]}.{inst}.{e}" for e in s.computed]
        for (callee, _), x in zip(s.calls, s.names):
            out += self.computed(callee, f"{inst}.{x}")
        return out

    def uses_ground(self, name: str) -> bool:
        s = self.subckts[name.lower()]
        return "0" in s.nodes or any(self.uses_ground(c) for c, _ in s.calls)

    def held_ports(self, name: str) -> list:
        """For each port, whether the model itself gives it a voltage, with at most FIRM_OHM in each step, from another port or ground."""
        g = self.port_groups(name, firm=True)
        return [x == "0" or g.count(x) > 1 for x in g]

    def units(self, name: str) -> list:
        """For each port, the calls of the subcircuit's own body that it reaches through what conducts there, not through ground (a
        package of two or four amplifiers is usually one call each), as a set of call indices."""
        s = self.subckts[name.lower()]
        parent: dict = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for a, b in s.dc:
            if "0" not in (a, b):
                parent[find(a)] = find(b)
        return [{k for k, (_, nodes) in enumerate(s.calls) if any(n != "0" and find(n) == find(p) for n in nodes)} for p in s.ports]

    def port_groups(self, name: str, firm: bool = False) -> list:
        """For each port, a label; ports with the same label are joined by a DC path inside. Ground is label '0'."""
        parent: dict = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def walk(sub: Subckt, outer: dict, depth: int) -> None:
            def node(n):
                return "0" if n == "0" else outer.get(n, (depth, id(outer), n))
            for a, b in sub.firm if firm else sub.dc:
                parent[find(node(a))] = find(node(b))
            for callee, nodes in sub.calls:
                inner = self.subckts[callee]
                walk(inner, {p: node(n) for p, n in zip(inner.ports, nodes)}, depth + 1)

        s = self.subckts[name.lower()]
        walk(s, {p: ("port", p) for p in s.ports}, 0)
        zero = find("0")
        return ["0" if find(("port", p)) == zero else repr(find(("port", p))) for p in s.ports]


def _strip_comment(line: str) -> str:
    for mark in (";", "$"):
        i = line.find(mark)
        if i >= 0:
            line = line[:i]
    return line.rstrip()


def _logical(text: str) -> list:
    """(line number, joined text) of every non-comment line; '+' lines are joined to the one before."""
    out: list = []
    for no, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\r")
        if any(ord(c) < 32 and c != "\t" or ord(c) > 126 for c in line):
            if line.lstrip().startswith("*") and not any(ord(c) < 32 and c != "\t" for c in line):
                continue      # non-ASCII text in a comment does no harm
            raise ModelError(f"line {no}: control or non-ASCII character")
        if line.startswith("*"):
            continue
        if not line.strip():
            continue
        if line[0] in " \t":
            line = line.lstrip()
            if line.startswith("*"):
                continue
        if any(c in line for c in '"`\\!&|<>%@?'):
            if _strip_comment(line) != line and not any(c in _strip_comment(line) for c in '"`\\!&|<>%@?'):
                pass
            elif re.match(r"(?i)[beg]\w*\s", line) and not any(c in line for c in '"`\\%@'):
                pass      # comparison and logic operators inside a behavioural source
            else:
                raise ModelError(f"line {no}: character that has a special meaning to the simulator")
        line = _strip_comment(line)
        if not line.strip():
            continue
        if line.startswith("+"):
            if not out:
                raise ModelError(f"line {no}: continuation without a line to continue")
            out[-1] = (out[-1][0], out[-1][1] + " " + line[1:].strip())
        else:
            out.append((no, line.strip()))
    return out


def _tokens(line: str) -> list:
    """Split at blanks, keeping braces / quotes / parentheses together and ``a = b`` as one token."""
    s = re.sub(r"\s*=\s*", "=", line)
    out, cur, depth, quoted = [], "", 0, False
    for c in s:
        if c == "'":
            quoted = not quoted
        if not quoted:
            if c in "({":
                depth += 1
            elif c in ")}":
                depth -= 1
                if depth < 0:
                    raise ModelError("unbalanced parentheses or braces")
        if c in " \t," and depth == 0 and not quoted:
            if c == ",":
                raise ModelError("a comma outside parentheses (is it a decimal comma?)")
            if cur:
                out.append(cur)
            cur = ""
        else:
            cur += c
    if depth or quoted:
        raise ModelError("unbalanced parentheses, braces or quotes")
    if cur:
        out.append(cur)
    return out


def _one_group(t: str) -> bool:
    """Whether ``t`` is exactly one balanced {...}, (...) or '...' group. ngspice joins '{1k}{2k}' or uses the last one."""
    if len(t) < 3 or t[0] not in "{('":
        return False
    if t[0] == "'":
        return t.find("'", 1) == len(t) - 1
    depth = 0
    for i, c in enumerate(t):
        depth += (c == t[0]) - (c == {"{": "}", "(": ")"}[t[0]])
        if depth == 0:
            return i == len(t) - 1
    return False


def _is_value(t: str) -> bool:
    return bool(_SIGNED.match(t)) or (t[:1] in ("{", "'") and _one_group(t))


def _clean_kv(t: str) -> bool:
    """A name=value whose value is one group, or an expression without braces and quotes."""
    v = t.split("=", 1)[1]
    return _one_group(v) if v[:1] in ("{", "'") else not any(c in v for c in "{}'")


def _positive(t: str) -> bool:
    return bool(_NUMBER.match(t)) and float(re.match(r"[\d.]+(?:[eE][+-]?\d+)?", t).group(0)) > 0


def _number(t: str) -> float:
    m = re.match(r"([+-]?[\d.]+(?:[eE][+-]?\d+)?)([A-Za-z]*)\Z", t)
    return float(m.group(1)) * {"": 1, "t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}[m.group(2).lower()]


def _is_name(t: str) -> bool:
    return bool(_NAME.match(t) or (_PART_NAME.match(t) and not _NUMBER.match(t)))


def _check_numbers(toks: list, names: set) -> None:
    """``names``: the names of models and subcircuits, which may look like numbers where they stand alone."""
    line = " ".join("x" if t.lower() in names and not _SIGNED.match(t) else t for t in toks)
    for m in _NUMBERISH.finditer(line):
        if not _NUMBER.match(m.group(0)):
            raise ModelError(f"{m.group(0)!r}: ngspice would misread this number; write it plainly, for example 4.7k, 1meg or "
                             "1e-12, without a unit and without an upper-case M or F suffix")


def _nodes(toks, n) -> list:
    nodes = toks[1:1 + n]
    if len(nodes) < n or any(not _NODE.match(x) or "=" in x for x in nodes):
        raise ModelError(f"{toks[0]}: expected {n} nodes")
    if any(x.lower() == "gnd" for x in nodes):
        raise ModelError(f"{toks[0]}: ngspice turns a node named gnd into the global ground; rename it")
    return [x.lower() for x in nodes]


def _element(toks, sub: Subckt, pend_models: list, pend_calls: list, pend_v: list) -> None:
    k = toks[0][0].upper()
    if not _NAME.match(toks[0]):
        raise ModelError(f"{toks[0]!r} is not an element name")
    if k in "RCL":
        nd = _nodes(toks, 2)
        rest = toks[3:]
        if not rest or not _is_value(rest[0]) or any(not re.match(r"(?i)tc[12]=", t) for t in rest[1:]):
            raise ModelError(f"{toks[0]}: expected two nodes and exactly one value (only tc1 and tc2 may follow)")
        if not _SIGNED.match(rest[0]):
            sub.computed.append(toks[0].lower())
        if rest[0].startswith("-") or (_SIGNED.match(rest[0]) and float(re.match(r"[+-]?[\d.]+(?:[eE][+-]?\d+)?", rest[0]).group(0)) == 0):
            raise ModelError(f"{toks[0]}: value must be positive")
        if k != "C":
            sub.dc.append(tuple(nd))
            if _SIGNED.match(rest[0]) and _number(rest[0]) <= FIRM_OHM:      # what an expression comes to is not known here
                sub.firm.append(tuple(nd))
    elif k in "VI":
        nd = _nodes(toks, 2)
        rest = toks[3:]
        if rest[:1] and rest[0].lower() == "dc":
            rest = rest[1:]
        if len(rest) != 1 or not _is_value(rest[0]):
            raise ModelError(f"{toks[0]}: a source inside a model needs exactly one DC value and nothing else")
        if k == "V":
            sub.dc.append(tuple(nd))
            sub.firm.append(tuple(nd))
    elif k in "EG":
        nd = _nodes(toks, 2)
        rest = toks[3:]
        if len(rest) == 3 and all(_NODE.match(x) and "=" not in x for x in rest[:2]) and _is_value(rest[2]):
            nd += [x.lower() for x in rest[:2]]
        elif len(rest) == 1 and re.match(r"(?i)(value|vol|cur)=[{'(].+[})']\Z", rest[0]) and _one_group(rest[0].split("=", 1)[1]):
            pass
        else:
            raise ModelError(f"{toks[0]}: expected four nodes and a gain, or value={{...}}")
        if k == "E":
            sub.dc.append((nd[0], nd[1]))
            sub.firm.append((nd[0], nd[1]))
    elif k in "FH":
        nd = _nodes(toks, 2)
        if len(toks) != 5 or not _is_value(toks[4]):
            raise ModelError(f"{toks[0]}: expected two nodes, a source name and a gain")
        pend_v.append((toks[0], toks[3].lower()))
        if k == "H":
            sub.dc.append(tuple(nd))
            sub.firm.append(tuple(nd))
    elif k == "B":
        nd = _nodes(toks, 2)
        body = " ".join(toks[3:])
        if not re.match(r"(?i)[vi]=.+", body):
            raise ModelError(f"{toks[0]}: expected V=... or I=...")
        if body[0].lower() == "v":
            sub.dc.append(tuple(nd))
            sub.firm.append(tuple(nd))
    elif k in "DQJMS":
        n, options = {"D": (2, (3,)), "Q": (3, (4, 5)), "J": (3, (4,)), "M": (3, (4, 5)), "S": (4, (5,))}[k]
        nd = _nodes(toks, n)
        at = next((i for i in options if len(toks) > i and _is_name(toks[i]) and (k, toks[i].lower()) in pend_models[0]), None)
        if at is None:
            raise ModelError(f"{toks[0]}: no model of the right type named at the expected position")
        nd = _nodes(toks, at - 1)
        bad = [t for t in toks[at + 1:] if not (re.match(r"(?i)(area|m|w|l|ad|as|pd|ps|nrd|nrs)=", t) and _positive(t.split("=", 1)[1]))]
        if bad and k != "S" or k == "S" and len(toks) > at + 1:
            raise ModelError(f"{toks[0]}: unexpected {toks[at + 1] if k == 'S' else bad[0]!r} (only positive area, m, w, l, ad, as, pd, ps)")
        pairs = {"D": [(0, 1)], "Q": [(0, 1), (0, 2)], "J": [(0, 1), (0, 2)], "M": [(0, 2)], "S": [(0, 1)]}[k]
        if k == "M" and at == 5:
            pairs = pairs + [(0, 3)]
        sub.dc += [(nd[a], nd[b]) for a, b in pairs]
        sub.firm += [(nd[a], nd[b]) for a, b in pairs if (a, b) == (0, 2) or k == "S"]
    elif k == "K":
        if len(toks) != 4 or not _positive(toks[3]) or not re.match(r"(?:0?\.\d+|1|1\.0*|0\.\d+)\Z", toks[3]) or toks[1].lower() == toks[2].lower():
            raise ModelError(f"{toks[0]}: expected two inductors and a factor above 0 and at most 1")
        pend_v += [(toks[0], toks[1].lower()), (toks[0], toks[2].lower())]
        nd = []
    elif k == "X":
        plain = [t for t in toks[1:] if not _KV.match(t) and t.lower() != "params:"]
        if len(plain) < 2 or not _is_name(plain[-1]):
            raise ModelError(f"{toks[0]}: expected nodes and a subcircuit name")
        nd = _nodes(["x", *plain[:-1]], len(plain) - 1)
        if any(not _NODE.match(x) for x in nd):
            raise ModelError(f"{toks[0]}: malformed node name")
        pend_calls.append((toks[0], plain[-1].lower(), nd))
        sub.calls.append((plain[-1].lower(), nd))
        sub.names.append(toks[0].lower())
    else:
        raise ModelError(f"element type {k!r} is not allowed in a model file")
    sub.nodes |= set(nd)


def read_model(data: bytes, where: str = "model file") -> ModelFile:
    """Parse a model file. Raises ``ModelError`` for anything outside the allow-list."""
    if len(data) > MAX_BYTES:
        raise ModelError(f"{where}: larger than {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8")
        if "\x00" in text:
            raise ModelError("NUL character")
        return _read(text)
    except UnicodeDecodeError:
        raise ModelError(f"{where}: not UTF-8 text") from None
    except ModelError as e:
        raise ModelError(f"{where}: {e}") from None


def _read(text: str) -> ModelFile:
    lines = _logical(text)
    out = ModelFile()
    kept, sub, local, seen_elems = [], None, set(), set()
    parsed = []
    for no, line in lines:
        try:
            parsed.append((no, line, _tokens(line)))
        except ModelError as e:
            raise ModelError(f"line {no}: {e}") from None
    # models first: elements refer to them in any order
    models: set = set()
    depth_names: list = []
    for no, line, toks in parsed:
        t0 = toks[0].lower()
        if t0 == ".subckt":
            depth_names.append(toks[1].lower() if len(toks) > 1 else "")
        elif t0 == ".ends":
            depth_names = depth_names[:-1]
        elif t0 == ".model" and len(toks) >= 3:
            typ = re.match(r"[A-Za-z]+", toks[2])
            letter = MODEL_TYPES.get(typ.group(0).lower()) if typ else None
            if letter:
                models.add((letter, toks[1].lower(), depth_names[-1] if depth_names else ""))
    calls, vrefs = [], []
    names = {toks[1].lower() for _, _, toks in parsed if toks[0].lower() in (".model", ".subckt", ".ends") and len(toks) > 1 and _is_name(toks[1])}
    try:
        for no, line, toks in parsed:
            t0 = toks[0].lower()
            if _FORBIDDEN.search(line):
                raise ModelError(f"{_FORBIDDEN.search(line).group(0)!r} is not allowed in a model file")
            if t0.startswith(".") and t0 not in (".subckt", ".ends", ".model", ".param"):
                raise ModelError(f"{toks[0]!r} is not allowed in a model file (allowed: .subckt, .ends, .model, .param inside a subcircuit)")
            _check_numbers(toks, names)
            bad = next((t for t in toks[1:] if t0 in (".subckt", ".param") or t0[0] in "xrcl" if _KV.match(t) and not _clean_kv(t)), None)
            if bad:
                raise ModelError(f"{bad!r}: a value must be one number or one balanced group")
            if _BEHAVIOURAL_RISK.search(line) and ("{" in line or "'" in line or line[0] in "bB"):
                out.risky = True
            if t0 == ".subckt":
                if sub is not None:
                    raise ModelError("nested .subckt")
                words = [t for t in toks[1:] if not _KV.match(t) and t.lower() != "params:"]
                if len(words) < 2 or not _is_name(words[0]) or any(not _NODE.match(n) for n in words[1:]):
                    raise ModelError("malformed .subckt")
                ports = [n.lower() for n in words[1:]]
                if "gnd" in ports:
                    raise ModelError(f".subckt {words[0]}: ngspice turns a port named gnd into the global ground; rename it")
                if len(set(ports)) != len(ports) or "0" in ports:
                    raise ModelError(f".subckt {words[0]}: a port is repeated or is node 0")
                if words[0].lower() in out.subckts:
                    raise ModelError(f".subckt {words[0]} is defined twice")
                sub = Subckt(words[0], ports, dict(t.lower().split("=", 1) for t in toks[1:] if _KV.match(t)))
                local, seen_elems, elem_seen = set(), set(), []
                out.subckts[words[0].lower()] = sub
            elif t0 == ".ends":
                if sub is None or (len(toks) > 1 and toks[1].lower() != sub.name.lower()) or len(toks) > 2:
                    raise ModelError(".ends does not match")
                for who, ref in vrefs:
                    if ref not in seen_elems:
                        raise ModelError(f"{who}: refers to {ref!r}, which is not in the subcircuit")
                inner = next((n for n in sub.nodes if "." in n and n.split(".")[0] in sub.names), None)
                if inner:
                    raise ModelError(f".subckt {sub.name}: node {inner!r} would become a node inside {inner.split('.')[0]!r}; rename it")
                unused = [p for p in sub.ports if p not in sub.nodes]
                if unused:
                    raise ModelError(f".subckt {sub.name}: port {unused[0]!r} is not connected to anything inside")
                vrefs.clear()
                sub = None
            elif t0 == ".model":
                if len(toks) < 3 or not _is_name(toks[1]):
                    raise ModelError("malformed .model")
                typ = re.match(r"([A-Za-z]+)(\(.*\))?\Z", toks[2])
                if not typ or typ.group(1).lower() not in MODEL_TYPES or any(not _KV.match(t) and not re.match(r"\(.*\)\Z", t) for t in toks[3:]):
                    raise ModelError(f".model {toks[1]}: unknown type or malformed parameters")
                inner = " ".join([typ.group(2) or "", *toks[3:]]).replace("(", " ").replace(")", " ").split()
                if any(not _KV.match(t) for t in inner):
                    raise ModelError(f".model {toks[1]}: parameters must be written name=value")
                key = toks[1].lower()
                if key in local if sub is not None else key in out.models:
                    raise ModelError(f".model {toks[1]} is defined twice")
                if sub is not None:
                    local.add(key)
                else:
                    out.models[key] = MODEL_TYPES[typ.group(1).lower()]
            elif t0 == ".param":
                if sub is None:
                    raise ModelError(".param outside a subcircuit would change the whole deck")
                if len(toks) < 2 or any(not _KV.match(t) for t in toks[1:]):
                    raise ModelError("malformed .param")
            else:
                if sub is None:
                    raise ModelError(f"{toks[0]!r}: only .model and .subckt are allowed outside a subcircuit")
                visible = {(k, n) for k, n, scope in models if scope in ("", sub.name.lower())}
                if toks[0].lower() in seen_elems:
                    raise ModelError(f"element {toks[0]} is defined twice")
                seen_elems.add(toks[0].lower())
                _element(toks, sub, [visible], calls, vrefs)
            kept.append(line)
    except ModelError as e:
        raise ModelError(f"line {no}: {e}") from None
    if sub is not None:
        raise ModelError(f".subckt {sub.name} is not closed")
    for who, callee, nodes in calls:
        if callee not in out.subckts:
            raise ModelError(f"{who}: subcircuit {callee!r} is not defined in this file")
        if len(out.subckts[callee].ports) != len(nodes):
            raise ModelError(f"{who}: {callee} has {len(out.subckts[callee].ports)} ports, {len(nodes)} nodes given")
    _no_recursion(out)
    out.text = "\n".join(kept)
    return out


def _no_recursion(f: ModelFile) -> None:
    state: dict = {}

    def visit(n):
        if state.get(n) == 1:
            raise ModelError(f"subcircuit {n!r} calls itself")
        if state.get(n) == 2:
            return
        state[n] = 1
        for callee, _ in f.subckts[n].calls:
            visit(callee)
        state[n] = 2

    for n in f.subckts:
        visit(n)
