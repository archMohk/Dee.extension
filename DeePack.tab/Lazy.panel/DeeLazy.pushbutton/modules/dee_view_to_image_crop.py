# -*- coding: utf-8 -*-
"""
Crop box arithmetic and presets for View to Image - no Revit, no WPF, so it
is testable outside Revit.

A box is (left, top, right, bottom) as fractions 0..1 of the picture, which is
why one box (or one preset) fits every picture whatever its size.

A circle crop uses the same box: the circle is the largest one centred in it
(see square), so it stays round on pictures of any proportions.
"""
import math

MIN_SIDE = 0.02
FULL = (0.0, 0.0, 1.0, 1.0)
RECT = "rect"
CIRCLE = "circle"

BUILT_IN = [
    (u"No crop", FULL, RECT),
    (u"Trim 3% all round", (0.03, 0.03, 0.97, 0.97), RECT),
    (u"Trim 8% all round", (0.08, 0.08, 0.92, 0.92), RECT),
    (u"Cut title block on the right (18%)", (0.0, 0.0, 0.82, 1.0), RECT),
    (u"Cut title strip at the bottom (18%)", (0.0, 0.0, 1.0, 0.82), RECT),
    (u"Centre half", (0.25, 0.25, 0.75, 0.75), RECT),
    (u"Circle - as large as fits", FULL, CIRCLE),
    (u"Circle - centre", (0.2, 0.2, 0.8, 0.8), CIRCLE),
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


# ---------------- circle ----------------
# Worked in picture pixels, (cx, cy, r), so that round stays round.
def circle_of(box, width, height):
    x0, y0, x1, y1 = box
    r = min((x1 - x0) * width, (y1 - y0) * height) / 2.0
    return ((x0 + x1) * width / 2.0, (y0 + y1) * height / 2.0, r)


def circle_box(circle, width, height):
    cx, cy, r = circle
    return ((cx - r) / float(width), (cy - r) / float(height),
            (cx + r) / float(width), (cy + r) / float(height))


def square(box, width, height):
    """The square (in pixels) around the circle that `box` stands for."""
    return circle_box(circle_of(box, width, height), width, height)


def circle_hit(box, x, y, width, height, tolerance):
    """'size' on the circle's edge, 'move' inside it, 'new' outside.
    x, y are fractions; tolerance is in picture pixels."""
    cx, cy, r = circle_of(box, width, height)
    distance = math.hypot(x * width - cx, y * height - cy)
    if abs(distance - r) <= tolerance:
        return "size"
    return "move" if distance < r else "new"


def circle_drag(mode, box, start, now, width, height):
    """circle_hit's mode dragged from `start` to `now` (fractions). 'size'
    resizes about the centre; 'new' draws from the centre outwards. The
    circle never leaves the picture."""
    cx, cy, r = circle_of(box, width, height)
    smallest = MIN_SIDE * min(width, height) / 2.0
    if mode == "move":
        cx = _clamp(cx + (now[0] - start[0]) * width, r, width - r)
        cy = _clamp(cy + (now[1] - start[1]) * height, r, height - r)
        return circle_box((cx, cy, r), width, height)
    if mode == "new":
        cx = _clamp(start[0], 0.0, 1.0) * width
        cy = _clamp(start[1], 0.0, 1.0) * height
    wanted = math.hypot(now[0] * width - cx, now[1] * height - cy)
    room = min(cx, width - cx, cy, height - cy)
    if mode == "new" and (wanted < smallest or room < smallest):
        return box                # a click, or on the very edge
    return circle_box((cx, cy, _clamp(wanted, smallest, max(smallest, room))), width, height)


def pixel_square(box, width, height):
    """(x, y, side, side) in whole pixels of the circle's square."""
    cx, cy, r = circle_of(box, width, height)
    side = _clamp(int(round(2 * r)), 1, min(width, height))
    x = _clamp(int(round(cx - side / 2.0)), 0, width - side)
    y = _clamp(int(round(cy - side / 2.0)), 0, height - side)
    return (x, y, side, side)


class Presets(object):
    """Built-in presets followed by the user's own. `data` is what gets saved:
    {"presets": {name: {"box": [..], "shape": ..}}, "last": [..],
     "last_shape": ..}   (a preset saved as a bare list is a rectangle)"""

    def __init__(self, data):
        data = data if isinstance(data, dict) else {}
        saved = data.get("presets")
        self.own = {}
        for name, entry in (saved.items() if isinstance(saved, dict) else []):
            if isinstance(entry, dict):
                self.own[name] = (clean(entry.get("box")), _shape(entry.get("shape")))
            else:
                self.own[name] = (clean(entry), RECT)
        self.last = clean(data.get("last") or FULL)
        self.last_shape = _shape(data.get("last_shape"))

    def names(self):
        return [p[0] for p in BUILT_IN] + sorted(self.own, key=lambda n: n.lower())

    def get(self, name):
        """(box, shape) or None."""
        for built_in, box, shape in BUILT_IN:
            if built_in == name:
                return (box, shape)
        return self.own.get(name)

    def matches(self, name, box, shape):
        found = self.get(name)
        return found is not None and found[1] == shape and same(found[0], box)

    def name_of(self, box, shape):
        for name in self.names():
            if self.matches(name, box, shape):
                return name
        return None

    def save(self, name, box, shape):
        """-> None, or why the name cannot be used."""
        name = (name or u"").strip()
        if not name:
            return u"Type a name for the preset first."
        if any(name.lower() == p[0].lower() for p in BUILT_IN):
            return u"'{0}' is a built-in preset - use another name.".format(name)
        self.own[name] = (clean(box), _shape(shape))
        return None

    def delete(self, name):
        return self.own.pop(name, None) is not None

    def data(self):
        return {"presets": dict((n, {"box": list(b), "shape": s})
                                for n, (b, s) in self.own.items()),
                "last": list(self.last), "last_shape": self.last_shape}


def _shape(value):
    return CIRCLE if value == CIRCLE else RECT
