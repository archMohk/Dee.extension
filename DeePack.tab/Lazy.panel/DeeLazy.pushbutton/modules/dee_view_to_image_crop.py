# -*- coding: utf-8 -*-
"""
Crop box arithmetic and presets for View to Image - no Revit, no WPF, so it
is testable outside Revit.

A box is (left, top, right, bottom) as fractions 0..1 of the picture, which is
why one box (or one preset) fits every picture whatever its size.
"""
MIN_SIDE = 0.02
FULL = (0.0, 0.0, 1.0, 1.0)

BUILT_IN = [
    (u"No crop", FULL),
    (u"Trim 3% all round", (0.03, 0.03, 0.97, 0.97)),
    (u"Trim 8% all round", (0.08, 0.08, 0.92, 0.92)),
    (u"Cut title block on the right (18%)", (0.0, 0.0, 0.82, 1.0)),
    (u"Cut title strip at the bottom (18%)", (0.0, 0.0, 1.0, 0.82)),
    (u"Centre half", (0.25, 0.25, 0.75, 0.75)),
]


def _clamp(value, low, high):
    return min(max(value, low), high)


def clean(box):
    """A valid box whatever came in (bad settings file, typed values)."""
    try:
        x0, y0, x1, y1 = [float(v) for v in box]
    except Exception:
        return FULL
    x0 = _clamp(x0, 0.0, 1.0 - MIN_SIDE)
    y0 = _clamp(y0, 0.0, 1.0 - MIN_SIDE)
    x1 = _clamp(x1, x0 + MIN_SIDE, 1.0)
    y1 = _clamp(y1, y0 + MIN_SIDE, 1.0)
    return (x0, y0, x1, y1)


def same(a, b):
    return all(abs(p - q) < 0.0005 for p, q in zip(a, b))


def from_trims(left, top, right, bottom):
    """Box from the percentages cut off each edge, or None if nothing is left."""
    values = [left / 100.0, top / 100.0, right / 100.0, bottom / 100.0]
    if min(values) < 0.0:
        return None
    x0, y0, x1, y1 = values[0], values[1], 1.0 - values[2], 1.0 - values[3]
    if x1 - x0 < MIN_SIDE or y1 - y0 < MIN_SIDE:
        return None
    return (x0, y0, x1, y1)


def trims(box):
    """(left, top, right, bottom) percentages cut off each edge."""
    x0, y0, x1, y1 = box
    return tuple(round(v * 100.0, 1) for v in (x0, y0, 1.0 - x1, 1.0 - y1))


def hit(box, x, y, tol_x, tol_y):
    """What the mouse is on: a string of the edges 'l' 't' 'r' 'b' it grabs
    (two for a corner), 'move' inside the box, or 'new' outside it."""
    x0, y0, x1, y1 = box
    mode = ""
    if y0 - tol_y <= y <= y1 + tol_y:
        if abs(x - x0) <= tol_x:
            mode += "l"
        elif abs(x - x1) <= tol_x:
            mode += "r"
    if x0 - tol_x <= x <= x1 + tol_x:
        if abs(y - y0) <= tol_y:
            mode += "t"
        elif abs(y - y1) <= tol_y:
            mode += "b"
    if mode:
        return mode
    return "move" if x0 < x < x1 and y0 < y < y1 else "new"


def drag(mode, box, start, now):
    """The box after dragging from `start` to `now` (points in fractions),
    `box` being the box when the drag began."""
    x0, y0, x1, y1 = box
    nx, ny = _clamp(now[0], 0.0, 1.0), _clamp(now[1], 0.0, 1.0)
    dx, dy = now[0] - start[0], now[1] - start[1]
    if mode == "new":
        sx, sy = _clamp(start[0], 0.0, 1.0), _clamp(start[1], 0.0, 1.0)
        if abs(nx - sx) < MIN_SIDE or abs(ny - sy) < MIN_SIDE:
            return box            # a click, not a drag
        return (min(sx, nx), min(sy, ny), max(sx, nx), max(sy, ny))
    if mode == "move":
        dx = _clamp(dx, -x0, 1.0 - x1)
        dy = _clamp(dy, -y0, 1.0 - y1)
        return (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
    if "l" in mode:
        x0 = _clamp(x0 + dx, 0.0, x1 - MIN_SIDE)
    if "r" in mode:
        x1 = _clamp(x1 + dx, x0 + MIN_SIDE, 1.0)
    if "t" in mode:
        y0 = _clamp(y0 + dy, 0.0, y1 - MIN_SIDE)
    if "b" in mode:
        y1 = _clamp(y1 + dy, y0 + MIN_SIDE, 1.0)
    return (x0, y0, x1, y1)


def pixel_rect(box, width, height):
    """(x, y, w, h) in whole pixels, always inside the picture."""
    x0, y0, x1, y1 = box
    x = _clamp(int(round(x0 * width)), 0, width - 1)
    y = _clamp(int(round(y0 * height)), 0, height - 1)
    w = _clamp(int(round(x1 * width)) - x, 1, width - x)
    h = _clamp(int(round(y1 * height)) - y, 1, height - y)
    return (x, y, w, h)


class Presets(object):
    """Built-in presets followed by the user's own. `data` is what gets saved:
    {"presets": {name: [x0, y0, x1, y1]}, "last": [x0, y0, x1, y1]}"""

    def __init__(self, data):
        data = data if isinstance(data, dict) else {}
        saved = data.get("presets")
        self.own = dict((name, clean(box)) for name, box in saved.items()) \
            if isinstance(saved, dict) else {}
        self.last = clean(data.get("last") or FULL)

    def names(self):
        return [n for n, _box in BUILT_IN] + sorted(self.own, key=lambda n: n.lower())

    def box(self, name):
        for built_in, box in BUILT_IN:
            if built_in == name:
                return box
        return self.own.get(name)

    def name_of(self, box):
        for name in self.names():
            if same(self.box(name), box):
                return name
        return None

    def save(self, name, box):
        """-> None, or why the name cannot be used."""
        name = (name or u"").strip()
        if not name:
            return u"Type a name for the preset first."
        if any(name.lower() == built_in.lower() for built_in, _box in BUILT_IN):
            return u"'{0}' is a built-in preset - use another name.".format(name)
        self.own[name] = clean(box)
        return None

    def delete(self, name):
        return self.own.pop(name, None) is not None

    def data(self):
        return {"presets": dict((n, list(b)) for n, b in self.own.items()),
                "last": list(self.last)}
