# -*- coding: utf-8 -*-
"""
The text of a CAD drawing, for DeeLazy's CAD to Draft View.

Revit's geometry API returns a CAD file's curves but none of its text, so
the text is read from the file itself:
  - .dxf (ASCII) is parsed here
  - .dwg is first saved as a temporary DXF by AutoCAD's headless engine
    (accoreconsole.exe - needs full AutoCAD on the PC)
read_texts() returns model-space TEXT, MTEXT and block attributes,
including the text inside blocks and dimensions, in drawing units.
No Revit dependency; works on IronPython 2.7 and CPython.
"""
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

_BINARY = b"AutoCAD Binary DXF"
_TIMEOUT = 180          # seconds for one DWG -> DXF
_MAX_DEPTH = 8          # nested blocks


# --------------------------------------------------------------------------
# DWG -> DXF
# --------------------------------------------------------------------------
def dwg_to_dxf(dwg, accoreconsole):
    """Path of a temporary DXF of `dwg`. The caller removes its folder."""
    work = tempfile.mkdtemp(prefix="dee_cadtext_")
    try:
        source = os.path.join(work, "in.dwg")
        out = os.path.join(work, "out.dxf")
        script = os.path.join(work, "dxfout.scr")
        shutil.copyfile(dwg, source)        # never open the user's own file
        with io.open(script, "w", encoding="mbcs" if os.name == "nt" else "utf-8") as f:
            f.write(u'FILEDIA\n0\n_DXFOUT\n"{0}"\n16\n_QUIT\n_Y\n'.format(out.replace(u"\\", u"/")))
        with open(os.devnull, "rb") as quiet, open(os.path.join(work, "log.txt"), "wb") as log:
            process = subprocess.Popen([accoreconsole, "/i", source, "/s", script],
                                       stdin=quiet, stdout=log, stderr=subprocess.STDOUT,
                                       creationflags=0x08000000)    # no window
            waited = time.time() + _TIMEOUT
            while process.poll() is None:
                if time.time() > waited:
                    process.kill()
                    raise Exception("AutoCAD took too long to read the drawing")
                time.sleep(0.2)
        if not os.path.isfile(out):
            raise Exception("AutoCAD could not save the drawing as DXF")
        return out
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise


# --------------------------------------------------------------------------
# DXF parsing
# --------------------------------------------------------------------------
def _decode(raw):
    """AutoCAD 2007+ writes UTF-8, older files the drawing's ANSI code page."""
    head = raw[:4096].decode("latin-1")
    version = re.search(r"\$ACADVER\s+1\s+(AC\d+)", head)
    if version is None or version.group(1) >= "AC1021":
        return raw.decode("utf-8", "replace")
    page = re.search(r"\$DWGCODEPAGE\s+3\s+ANSI_(\d+)", head)
    try:
        return raw.decode("cp" + (page.group(1) if page else "1252"), "replace")
    except LookupError:
        return raw.decode("latin-1")


def _pairs(text):
    lines = text.split(u"\n")
    for i in range(0, len(lines) - 1, 2):
        skip = False
        try:
            code = int(lines[i])
        except ValueError:
            skip = True
        if skip:
            continue
        yield code, lines[i + 1].rstrip(u"\r")


class _Entity(object):
    def __init__(self, kind):
        self.kind = kind
        self.tags = []

    def get(self, code, default=None):
        for c, v in self.tags:
            if c == code:
                return v
        return default

    def number(self, code, default=0.0):
        try:
            return float(self.get(code, default))
        except ValueError:
            return default


def _load(path):
    """-> (header {name: value}, hidden layer names, blocks {name: (base, entities)},
    model-space entities)."""
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith(_BINARY):
        raise Exception("binary DXF - save it as an ASCII DXF")
    header, hidden, blocks, entities = {}, set(), {}, []
    section = variable = current = block = None

    def close():
        if current is None:
            return
        if current.kind == "LAYER":
            if int(current.number(70)) & 1 or current.number(62, 7) < 0:
                hidden.add(current.get(2, u"").lower())
        elif section == "BLOCKS":
            if current.kind == "BLOCK":
                block[0] = (current.number(10), current.number(20))
                blocks[current.get(2, u"")] = block
            elif block is not None and current.kind != "ENDBLK":
                block[1].append(current)
        elif section == "ENTITIES":
            entities.append(current)

    for code, value in _pairs(_decode(raw)):
        if code == 0:
            close()
            current = None
            word = value.strip()
            if word == "SECTION":
                section = None
            elif word in ("ENDSEC", "EOF"):
                section = None
            elif word == "BLOCK":
                block = [(0.0, 0.0), []]
                current = _Entity(word)
            elif section in ("BLOCKS", "ENTITIES") or (section == "TABLES" and word == "LAYER"):
                current = _Entity(word)
            continue
        if section is None and code == 2:
            section = value.strip()
        elif section == "HEADER":
            if code == 9:
                variable = value.strip()
            elif variable and variable not in header:
                header[variable] = value.strip()
        elif current is not None:
            current.tags.append((code, value))
    close()
    return header, hidden, blocks, entities


def clean_text(value, multiline):
    """Plain text from a DXF string: special characters and MTEXT codes."""
    value = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: _char(int(m.group(1), 16)), value)
    for code, char in (("%%c", u"\u00d8"), ("%%d", u"\u00b0"), ("%%p", u"\u00b1"), ("%%%", u"%")):
        value = value.replace(code, char).replace(code.upper(), char)
    value = re.sub(r"%%[uUoOkK]", u"", value)
    if multiline:
        keep = {u"\\\\": u"\x01", u"\\{": u"\x02", u"\\}": u"\x03"}
        for code, mark in keep.items():
            value = value.replace(code, mark)
        value = value.replace(u"\\P", u"\n").replace(u"\\~", u" ")
        value = re.sub(r"\\S([^;]*?)[\^#/]([^;]*);", u"\\1/\\2", value)     # stacked text
        value = re.sub(r"\\[ACcFfHQTWp][^;]*;", u"", value)                 # formatting
        value = re.sub(r"\\[LlOoKkNX]", u"", value).replace(u"{", u"").replace(u"}", u"")
        for code, mark in keep.items():
            value = value.replace(mark, code[1])
    return value.strip()


def _char(number):
    try:
        return unichr(number)       # noqa: F821 - IronPython 2.7
    except NameError:
        return chr(number)


def _place(matrix, x, y):
    a, b, c, d, e, f = matrix
    return (a * x + c * y + e, b * x + d * y + f)


def _text_of(entity, matrix):
    """One TEXT / MTEXT / ATTRIB as a dict, or None."""
    mtext = entity.kind == "MTEXT"
    if mtext:
        raw = u"".join(v for c, v in entity.tags if c == 3) + entity.get(1, u"")
    else:
        raw = entity.get(1, u"")
    text = clean_text(raw, mtext)
    height = entity.number(40)
    if not text or height <= 0:
        return None
    mirrored = entity.number(230, 1.0) < 0 and not mtext    # drawn on a flipped plane
    if mtext:
        x, y = entity.number(10), entity.number(20)
        attach = int(entity.number(71, 1)) - 1
        halign = ("left", "center", "right")[attach % 3]
        valign = ("top", "middle", "bottom")[min(max(attach // 3, 0), 2)]
        if entity.get(11) is not None:
            angle = math.atan2(entity.number(21), entity.number(11))
        else:
            angle = math.radians(entity.number(50))
    else:
        h = int(entity.number(72))
        v = int(entity.number(74 if entity.kind == "ATTRIB" else 73))
        point = 11 if (h or v) and h not in (3, 5) and entity.get(11) is not None else 10
        x, y = entity.number(point), entity.number(point + 10)
        halign = {1: "center", 2: "right", 4: "center"}.get(h, "left")
        valign = "middle" if h == 4 or v == 2 else ("top" if v == 3 else "bottom")
        angle = math.radians(entity.number(50))
    dx, dy = math.cos(angle), math.sin(angle)
    if mirrored:
        x, dx = -x, -dx
    a, b, c, d = matrix[:4]
    px, py = _place(matrix, x, y)
    ux, uy = a * dx + c * dy, b * dx + d * dy               # text direction
    up = math.hypot(a * -dy + c * dx, b * -dy + d * dx)     # height stretch
    return {"text": text, "x": px, "y": py, "height": height * up,
            "angle": math.atan2(uy, ux), "halign": halign, "valign": valign}


def _insert_matrix(entity, base, outer):
    sx, sy = entity.number(41, 1.0) or 1.0, entity.number(42, 1.0) or 1.0
    angle = math.radians(entity.number(50))
    cos, sin = math.cos(angle), math.sin(angle)
    flip = -1.0 if entity.number(230, 1.0) < 0 else 1.0
    a, b = flip * cos * sx, sin * sx
    c, d = flip * -sin * sy, cos * sy
    e = flip * entity.number(10) - a * base[0] - c * base[1]
    f = entity.number(20) - b * base[0] - d * base[1]
    ox, oy = _place(outer, e, f)
    return (outer[0] * a + outer[2] * b, outer[1] * a + outer[3] * b,
            outer[0] * c + outer[2] * d, outer[1] * c + outer[3] * d, ox, oy)


def _collect(entities, matrix, parent_layer, blocks, skip, found, depth):
    for e in entities:
        if e.kind == "SEQEND" or int(e.number(67)) == 1 or int(e.number(60)) == 1:
            continue                                    # paper space / invisible
        layer = e.get(8, u"0").lower()
        if layer == u"0" and parent_layer:
            layer = parent_layer                        # block content on layer 0
        if e.kind in ("TEXT", "MTEXT", "ATTRIB"):
            if layer in skip or (e.kind == "ATTRIB" and int(e.number(70)) & 1):
                continue
            item = _text_of(e, matrix)
            if item:
                found.append(item)
        elif e.kind in ("INSERT", "DIMENSION") and depth < _MAX_DEPTH and layer not in skip:
            block = blocks.get(e.get(2, u""))
            if block is None:
                continue
            # a dimension's block is already in the coordinates of its space
            inner = matrix if e.kind == "DIMENSION" else _insert_matrix(e, block[0], matrix)
            _collect(block[1], inner, layer, blocks, skip, found, depth + 1)


def read_header_units(header):
    """"in" / "ft" / "mm" / "cm" / "m" from $INSUNITS, else from $MEASUREMENT."""
    units = {"1": "in", "2": "ft", "4": "mm", "5": "cm", "6": "m"}
    known = units.get(header.get("$INSUNITS"))
    if known:
        return known
    return "mm" if header.get("$MEASUREMENT") == "1" else "in"


def read_texts(path, visible_only=True, extra_hidden=()):
    """-> (texts, units). texts: {"text", "x", "y", "height", "angle" (radians),
    "halign", "valign"} in drawing units."""
    header, hidden, blocks, entities = _load(path)
    skip = set(n.lower() for n in extra_hidden)
    if visible_only:
        skip |= hidden
    found = []
    _collect(entities, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), None, blocks, skip, found, 0)
    return found, read_header_units(header)
