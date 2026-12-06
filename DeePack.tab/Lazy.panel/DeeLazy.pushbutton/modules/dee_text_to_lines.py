# -*- coding: utf-8 -*-
"""
DeeLazy - Text to Lines module
Type a text, pick a font, and the letters are drawn in the active view
- an "explode text" for Revit, which has no built-in way to do it. They
can become detail / annotation lines, model lines, symbolic lines, or the
sketch of a solid or void extrusion.

--------------------------------------------------------------------
How the outline is obtained
--------------------------------------------------------------------
WPF already knows every installed font's glyph outlines:
FormattedText.BuildGeometry() returns them as a geometry made of
LineSegments and Bezier segments (cubic for OpenType/CFF fonts,
quadratic for TrueType). That geometry is normalised with
PathGeometry.CreateFromGeometry and walked figure by figure:
  - straight segments  -> Revit Line
  - cubic Bezier       -> Revit NurbSpline (a cubic Bezier IS a degree-3
                          NURBS with knots 0,0,0,0,1,1,1,1 - exact, not
                          an approximation)
  - quadratic Bezier   -> raised to cubic first (exact), then as above
  - ArcSegment         -> fonts never produce these; treated as a line
                          to its end point so the outline still closes
The same geometry feeds the preview Path in the window, so what the
preview shows is exactly what gets drawn. For extrusions the outline is
first unioned (GetOutlinedPathGeometry): joined scripts such as Arabic
have overlapping glyphs, and a sketch's loops may not cross.

--------------------------------------------------------------------
Revit's short-curve limit
--------------------------------------------------------------------
Revit refuses curves shorter than Application.ShortCurveTolerance
(~0.8 mm). Tiny glyph pieces (serif tips, small text) are therefore
MERGED into the next piece rather than dropped: the builder keeps the
last vertex actually used and only emits a curve once the distance from
it is long enough, so the outline never gets a gap. Closed outlines are
snapped to close EXACTLY, which an extrusion sketch requires. Text whose
whole letters are below the limit simply cannot be drawn - the window
warns when the model-size height is that small.

Size convention: "Text height" is the cap height (height of a capital
letter), the same thing Revit's own Text Size measures, via
Typeface.CapsHeight.

--------------------------------------------------------------------
What Revit allows where (measured in Revit 2024)
--------------------------------------------------------------------
  document                           detail  model  symbolic  extrusion
  model family (Generic Model...)      no     yes     yes        yes
  annotation / detail item / profile   yes    no      no         no
  conceptual mass                      no     yes     no         no
  project                              yes    yes     no         no
The window does not rely on this table: check_kinds() tries each one in a
transaction that is rolled back, and offers only what Revit accepted.

A void extrusion does not cut anything by itself. "Cut the solid" joins
it to the solid with doc.CombineElements (SolidSolidCutUtils refuses
ordinary family documents). Loops cannot be added to the sketch of an
extrusion that already exists: SketchEditScope is project-only.

--------------------------------------------------------------------
Two things that must stay as they are (found in a Revit 2024 crash dump)
--------------------------------------------------------------------
* In a FAMILY document elements are created with doc.FamilyCreate;
  doc.Create refuses every curve there (and Detail Groups do not exist
  in the family editor).
* A try/except around a Revit call that runs once per curve lives in
  _try() and returns. An `except: ...; continue` inside the loop leaves
  every caught exception on the stack under IronPython 2.7; ~200
  refusals overflow Revit's 1 MB UI stack and kill Revit outright.
tools/checks/test_text_to_lines_place.py covers both.
"""
import os

import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")

from System.Collections.Generic import List
from System.Globalization import CultureInfo
from System.Windows import FlowDirection, FontStyles, FontWeights, FontStretches, Point, TextAlignment
from System.Windows.Controls import ComboBoxItem, ToolTipService
from System.Windows.Media import (
    Brushes, FontFamily, Fonts, FormattedText, Typeface, PathGeometry, ToleranceType,
    LineSegment, PolyLineSegment, BezierSegment, PolyBezierSegment,
    QuadraticBezierSegment, PolyQuadraticBezierSegment,
)

from pyrevit import forms
import dee_branding
import deew_settings

from Autodesk.Revit.DB import (
    XYZ, Line, NurbSpline, Transaction, SubTransaction, ViewType, SketchPlane, Plane,
    GraphicsStyleType, ElementId, UnitUtils, UnitTypeId, CurveArray, CurveArrArray,
    FilteredElementCollector, GroupType, GenericForm, GeomCombination,
    CombinableElementArray, Options, Solid, Element,
)
from Autodesk.Revit.Exceptions import OperationCanceledException

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "TextToLines.xaml")
_SETTINGS = "dee_text_to_lines"
_EM = 100.0   # em size the outline is built at; scaled to the real height afterwards

# what the text can become: (key, label)
KINDS = (
    ("detail", u"Detail / annotation lines"),
    ("model", u"Model lines"),
    ("symbolic", u"Symbolic lines"),
    ("extrusion", u"Extrusion (solid)"),
    ("void", u"Extrusion (void)"),
)
_KIND_LABEL = dict(KINDS)
_SOLID_KINDS = ("extrusion", "void")
_FAMILY_ONLY = ("symbolic", "extrusion", "void")
_DEFAULT_STYLE = u"(default)"

# Built by name so a member missing in some Revit version is just skipped.
_NO_DETAIL_VIEWS = tuple(getattr(ViewType, n) for n in (
    "ThreeD", "Schedule", "ColumnSchedule", "PanelSchedule", "Report", "ProjectBrowser",
    "SystemBrowser", "Internal", "Undefined", "Walkthrough", "Rendering", "CostReport",
    "LoadsReport", "PresureLossReport", "SystemsAnalysisReport") if hasattr(ViewType, n))
# Revit would create model geometry from these, but it could never be seen there.
_FLAT_ONLY_VIEWS = tuple(getattr(ViewType, n) for n in (
    "DraftingView", "DrawingSheet", "Legend", "Schedule") if hasattr(ViewType, n))


def _mm_to_ft(mm):
    try:
        return UnitUtils.ConvertToInternalUnits(float(mm), UnitTypeId.Millimeters)
    except Exception:
        return float(mm) / 304.8


def _float(text, default):
    try:
        v = float((text or "").strip().replace(",", "."))
        return v if v > 0 else default
    except Exception:
        return default


def _signed(text, default):
    """Like _float, but a negative number is allowed (extrude the other way)."""
    try:
        v = float((text or "").strip().replace(",", "."))
        return v if v != 0 else default
    except Exception:
        return default


def _error_text(e):
    try:
        return u"{0}".format(getattr(e, "Message", None) or e)
    except Exception:
        return e.__class__.__name__


def _try(fn):
    """-> (fn(), None) or (None, error text).

    The try/except is kept in its own function and RETURNS out of the handler.
    Do not replace this with `except: failed += 1; continue` inside a placing
    loop: on pyRevit's IronPython 2.7 a `continue` inside an `except` leaves
    every caught exception's dispatch on the stack, so a few hundred refused
    curves overflow Revit's 1 MB UI-thread stack - a hard crash no try/except
    can catch."""
    try:
        return fn(), None
    except Exception as e:
        return None, _error_text(e)


# --------------------------------------------------------------------------
# Glyph outlines (pure WPF - no Revit needed)
# --------------------------------------------------------------------------
def _typeface(font_name, bold, italic):
    return Typeface(FontFamily(font_name),
                    FontStyles.Italic if italic else FontStyles.Normal,
                    FontWeights.Bold if bold else FontWeights.Normal,
                    FontStretches.Normal)


def _formatted_text(text, typeface, align):
    def make():
        try:   # .NET 4.6.2+ overload (pixelsPerDip); the old one is obsolete
            return FormattedText(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight,
                                 typeface, _EM, Brushes.Black, 1.0)
        except Exception:
            return FormattedText(text, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight,
                                 typeface, _EM, Brushes.Black)
    ft = make()
    if align != "Left" and "\n" in text:
        # Centre/right each line within the widest one.
        ft.MaxTextWidth = ft.WidthIncludingTrailingWhitespace + 1.0
        ft.TextAlignment = TextAlignment.Center if align == "Center" else TextAlignment.Right
    return ft


def build_outline(text, font_name, bold, italic, align, union=False):
    """union=True merges overlapping glyph contours (needed for a sketch).
    Returns (geometry, figures, baseline, cap_height) in WPF units at
    _EM size, y pointing DOWN. figures = list of (start_pt, closed, items),
    items = ('L', p) or ('C', c1, c2, p) with points as (x, y) tuples."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return None, [], 0.0, 1.0
    tf = _typeface(font_name, bold, italic)
    ft = _formatted_text(text, tf, align)
    geom = ft.BuildGeometry(Point(0, 0))
    if union:
        geom = geom.GetOutlinedPathGeometry(0.01, ToleranceType.Absolute)
    pg = PathGeometry.CreateFromGeometry(geom)
    figures = []
    for fig in pg.Figures:
        start = (fig.StartPoint.X, fig.StartPoint.Y)
        cur = start
        items = []
        for seg in fig.Segments:
            if isinstance(seg, LineSegment):
                cur = (seg.Point.X, seg.Point.Y)
                items.append(("L", cur))
            elif isinstance(seg, PolyLineSegment):
                for p in seg.Points:
                    cur = (p.X, p.Y)
                    items.append(("L", cur))
            elif isinstance(seg, BezierSegment):
                cur = (seg.Point3.X, seg.Point3.Y)
                items.append(("C", (seg.Point1.X, seg.Point1.Y), (seg.Point2.X, seg.Point2.Y), cur))
            elif isinstance(seg, PolyBezierSegment):
                pts = list(seg.Points)
                for i in range(0, len(pts) - 2, 3):
                    cur = (pts[i + 2].X, pts[i + 2].Y)
                    items.append(("C", (pts[i].X, pts[i].Y), (pts[i + 1].X, pts[i + 1].Y), cur))
            elif isinstance(seg, QuadraticBezierSegment):
                q = (seg.Point1.X, seg.Point1.Y)
                end = (seg.Point2.X, seg.Point2.Y)
                items.append(_quad_to_cubic(cur, q, end))
                cur = end
            elif isinstance(seg, PolyQuadraticBezierSegment):
                pts = list(seg.Points)
                for i in range(0, len(pts) - 1, 2):
                    q = (pts[i].X, pts[i].Y)
                    end = (pts[i + 1].X, pts[i + 1].Y)
                    items.append(_quad_to_cubic(cur, q, end))
                    cur = end
            else:   # ArcSegment etc. - not produced by fonts
                try:
                    cur = (seg.Point.X, seg.Point.Y)
                    items.append(("L", cur))
                except Exception:
                    pass
        if items:
            figures.append((start, bool(fig.IsClosed), items))
    try:
        cap = tf.CapsHeight * _EM
    except Exception:
        cap = 0.7 * _EM
    return pg, figures, ft.Baseline, (cap if cap > 0 else 0.7 * _EM)


def _quad_to_cubic(p0, q, p3):
    c1 = (p0[0] + 2.0 / 3.0 * (q[0] - p0[0]), p0[1] + 2.0 / 3.0 * (q[1] - p0[1]))
    c2 = (p3[0] + 2.0 / 3.0 * (q[0] - p3[0]), p3[1] + 2.0 / 3.0 * (q[1] - p3[1]))
    return ("C", c1, c2, p3)


def _bezier_point(p0, c1, c2, p3, t):
    u = 1.0 - t
    a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return (a * p0[0] + b * c1[0] + c * c2[0] + d * p3[0],
            a * p0[1] + b * c1[1] + c * c2[1] + d * p3[1])


def _dist(a, b):
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


def _off_chord(p, a, b):
    """Distance of p from the straight line a-b."""
    L = _dist(a, b)
    if L < 1e-12:
        return _dist(p, a)
    return abs((b[0] - a[0]) * (a[1] - p[1]) - (a[0] - p[0]) * (b[1] - a[1])) / L


def count_items(figures, lines_only, segments):
    lines = curves = 0
    for _start, closed, items in figures:
        for it in items:
            if it[0] == "L":
                lines += 1
            elif lines_only:
                lines += segments
            else:
                curves += 1
        if closed:
            lines += 1
    return lines, curves


# --------------------------------------------------------------------------
# Revit side
# --------------------------------------------------------------------------
class _Builder(object):
    """Turns outline figures (local 2D units) into Revit curves, merging
    pieces shorter than Revit's short-curve tolerance into the next one.
    A piece is (p0, p3) for a straight line or (p0, c1, c2, p3) for a Bezier."""

    def __init__(self, to_world, tol, lines_only, segments):
        self.to_world = to_world     # (x, y) local -> XYZ
        self.tol = tol               # in local units
        self.lines_only = lines_only
        self.segments = max(2, segments)
        self.curves = []             # every Revit Curve, in drawing order
        self.loops = []              # closed outlines: (curves, local points)
        self.n_fallback = 0

    def _line(self, a, b):
        try:
            return Line.CreateBound(self.to_world(a), self.to_world(b))
        except Exception:
            return None

    def _spline(self, p0, c1, c2, p3):
        pts = List[XYZ]([self.to_world(p) for p in (p0, c1, c2, p3)])
        knots = List[float]([0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0])
        try:
            return NurbSpline.CreateCurve(3, knots, pts)
        except Exception:
            return None

    def figure(self, start, closed, items):
        pieces = []
        cur = start      # last vertex actually used
        for it in items:
            if it[0] == "L":
                cur = self._to(pieces, cur, it[1])
                continue
            c1, c2, end = it[1], it[2], it[3]
            flat = max(_off_chord(c1, cur, end), _off_chord(c2, cur, end)) < self.tol * 0.05
            if flat:
                cur = self._to(pieces, cur, end)
            elif self.lines_only or _dist(cur, end) < self.tol * 3:
                cur = self._flatten(pieces, cur, c1, c2, end)
            else:
                pieces.append((cur, c1, c2, end))
                cur = end
        if closed:
            cur = self._to(pieces, cur, start)
            self._snap(pieces, cur, start)

        made, points, splines = [], [], 0
        for p in pieces:
            parts = [p]
            if len(p) == 4:
                curve = self._spline(p[0], p[1], p[2], p[3])
                if curve is not None:
                    made.append(curve)
                    splines += 1
                    points.extend(_bezier_point(p[0], p[1], p[2], p[3], i / 4.0) for i in range(4))
                    parts = []
                else:
                    self.n_fallback += 1
                    parts = []
                    self._snap(parts, self._flatten(parts, p[0], p[1], p[2], p[3]), p[3])
                    parts = parts or [(p[0], p[3])]
            for a, b in parts:
                curve = self._line(a, b)
                if curve is not None:
                    made.append(curve)
                    points.append(a)
        self.curves.extend(made)
        # a loop needs an area: three sides, or two when one of them is round
        if closed and (len(made) >= 3 or (len(made) == 2 and splines)):
            self.loops.append((made, points))

    def _snap(self, pieces, cur, target):
        """Make the last piece end EXACTLY on target (the gap left over is
        shorter than Revit can draw, but a sketch loop may not have one)."""
        while pieces and cur != target:
            last = pieces.pop()
            if _dist(last[0], target) >= self.tol:
                pieces.append(last[:-1] + (target,))
                return
            cur = last[0]

    def _flatten(self, pieces, p0, c1, c2, p3):
        cur = p0
        for i in range(1, self.segments + 1):
            cur = self._to(pieces, cur, _bezier_point(p0, c1, c2, p3, float(i) / self.segments))
        return cur

    def _to(self, pieces, cur, p):
        if _dist(cur, p) >= self.tol:
            pieces.append((cur, p))
            return p
        return cur   # too short: keep the old vertex, the next piece bridges it


def _inside(pt, poly):
    """Ray casting: is pt inside the polygon?"""
    x, y, hit = pt[0], pt[1], False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i - 1], poly[i]
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _group_loops(polys):
    """[[outer, hole, hole], ...] as indices into polys: each outline with its
    holes, so one bad letter does not stop the others from being extruded."""
    around = [[j for j in range(len(polys)) if j != i and _inside(polys[i][0], polys[j])]
              for i in range(len(polys))]
    groups = dict((i, [i]) for i in range(len(polys)) if len(around[i]) % 2 == 0)
    for i in range(len(polys)):
        if len(around[i]) % 2:
            parent = [j for j in around[i] if len(around[j]) == len(around[i]) - 1]
            if parent and parent[0] in groups:
                groups[parent[0]].append(i)
    return [groups[i] for i in sorted(groups)]


def _view_scale(view):
    if view.ViewType == ViewType.DrawingSheet:
        return 1
    try:
        return max(1, int(view.Scale))
    except Exception:
        return 1


# --------------------------------------------------------------------------
# The plane the text is written on, and what Revit allows here
# --------------------------------------------------------------------------
def _work_plane(view):
    """(SketchPlane, Plane) of the view's active work plane if text written on
    it would be readable in the view (in 3D any will do), else (None, None)."""
    def get():
        sp = view.SketchPlane
        plane = sp.GetPlane()
        facing = view.RightDirection.CrossProduct(view.UpDirection)
        if view.ViewType == ViewType.ThreeD or abs(plane.Normal.DotProduct(facing)) > 0.999:
            return sp, plane
        return None, None
    found, _err = _try(get)
    return found or (None, None)


def _frame(view):
    """-> (right, up, normal, a point on the plane, SketchPlane or None)."""
    sp, plane = _work_plane(view)
    if view.ViewType == ViewType.ThreeD and plane is not None:
        right, up = _upright(plane.Normal)
        return right, up, plane.Normal, plane.Origin, sp
    right, up = view.RightDirection, view.UpDirection
    if plane is not None:
        return right, up, plane.Normal, plane.Origin, sp
    return right, up, right.CrossProduct(up), view.Origin, None


def _upright(normal):
    """(right, up) for text on a work plane seen in 3D: flat planes read from
    above, any other plane keeps the letters standing."""
    if abs(normal.Z) > 0.999:
        return XYZ(1, 0, 0), XYZ(0, 1, 0)
    up = XYZ(0, 0, 1) - normal * normal.Z
    up = up.Normalize()
    return up.CrossProduct(normal).Normalize(), up


def _new_sketch_plane(doc, normal, origin):
    return SketchPlane.Create(doc, Plane.CreateByNormalAndOrigin(normal, origin))


def _style_label(gs):
    if gs.GraphicsStyleType == GraphicsStyleType.Cut:
        return u"{0} (cut)".format(gs.Name)
    return u"{0}".format(gs.Name)


def _plain(name):
    return (name or u"").replace(u"<", u"").replace(u">", u"").strip().lower()


def _styles_of(doc, curve_element):
    """[(label, GraphicsStyle)] Revit accepts for this curve element."""
    def get():
        found = [doc.GetElement(i) for i in curve_element.GetLineStyleIds()]
        return sorted([(_style_label(gs), gs) for gs in found if gs is not None], key=lambda t: t[0].lower())
    styles, _err = _try(get)
    return styles or []


def _sample(doc, view, kind):
    """Create one tiny element of this kind -> its line styles. Raises if Revit
    does not allow the kind here. The caller rolls the transaction back."""
    right, up, normal, base, _sp = _frame(view)
    factory = doc.FamilyCreate if doc.IsFamilyDocument else doc.Create
    if kind == "detail":
        return _styles_of(doc, factory.NewDetailCurve(view, Line.CreateBound(base, base + right)))
    plane = _new_sketch_plane(doc, normal, base)
    if kind == "model":
        return _styles_of(doc, factory.NewModelCurve(Line.CreateBound(base, base + right), plane))
    if kind == "symbolic":
        return _styles_of(doc, doc.FamilyCreate.NewSymbolicCurve(Line.CreateBound(base, base + right), plane))
    corners = [base, base + right, base + right + up, base + up]
    loop = CurveArray()
    for i in range(4):
        loop.Append(Line.CreateBound(corners[i], corners[(i + 1) % 4]))
    profile = CurveArrArray()
    profile.Append(loop)
    doc.FamilyCreate.NewExtrusion(kind == "extrusion", profile, plane, 1.0)
    return []


def _check_kind(doc, view, kind):
    """-> (line styles, None) when allowed here, else (None, reason)."""
    if kind in _FAMILY_ONLY and not doc.IsFamilyDocument:
        return None, u"Only in the family editor."
    if kind == "detail" and view.ViewType in _NO_DETAIL_VIEWS:
        return None, u"This view can't hold detail lines."
    if kind != "detail" and view.ViewType in _FLAT_ONLY_VIEWS:
        return None, u"Model geometry would not show in this view."
    if kind == "symbolic" and view.ViewType == ViewType.ThreeD:
        return None, u"Symbolic lines don't show in 3D views."
    t = Transaction(doc, "DeeLazy - Text to Lines check")
    t.Start()
    styles, err = _try(lambda: _sample(doc, view, kind))
    t.RollBack()
    return styles, err


def check_kinds(doc, view):
    return dict((key, _check_kind(doc, view, key)) for key, _label in KINDS)


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class TextToLinesWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, uiapp):
        self._ready = False
        self._family = False
        self._group_pref = True
        self._style_pref = u"Thin Lines"
        self._heights = {"height": u"5", "model_height": u"100"}
        self._slot = "height"
        self._kinds = {}
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.uiapp = uiapp
        self.uidoc = uiapp.ActiveUIDocument
        self.doc = self.uidoc.Document
        self.view = self.uidoc.ActiveView
        self.request = None      # filled by Place; read by launch() after ShowDialog
        self._settings = deew_settings.load(_SETTINGS, {}) or {}
        st = self._settings

        names = sorted(set(f.Source for f in Fonts.SystemFontFamilies), key=lambda s: s.lower())
        for n in names:
            self.font_cb.Items.Add(n)
        want = st.get("font") or "Arial"
        self.font_cb.SelectedItem = want if want in names else ("Arial" if "Arial" in names else (names[0] if names else None))

        if st.get("text"):
            self.text_tb.Text = st["text"]
        self._style_pref = st.get("style") or u"Thin Lines"
        for slot in ("height", "model_height"):
            if st.get(slot):
                self._heights[slot] = u"{0:g}".format(float(st[slot]))
        self.depth_tb.Text = u"{0:g}".format(float(st.get("depth", 20)))
        self.cut_cb.IsChecked = bool(st.get("cut", True))
        self.bold_cb.IsChecked = bool(st.get("bold", False))
        self.italic_cb.IsChecked = bool(st.get("italic", False))
        self.paper_cb.IsChecked = bool(st.get("paper", True))
        self._group_pref = bool(st.get("group", True))
        self._family = bool(self.doc.IsFamilyDocument)
        self.group_cb.IsChecked = self._group_pref and not self._family
        self.segments_tb.Text = str(st.get("segments", "6"))
        if st.get("lines_only"):
            self.mode_lines_rb.IsChecked = True
        align = st.get("align", "Left")
        for i, label in enumerate(("Left", "Center", "Right")):
            if label == align:
                self.align_cb.SelectedIndex = i

        self._fill_kinds(st.get("kind") or "detail")
        self.height_tb.Text = self._heights[self._slot]
        self._kind_ui()
        try:
            self.text_tb.Focus()
            self.text_tb.SelectAll()
        except Exception:
            pass

    # ---------------- what to create ----------------
    def _fill_kinds(self, wanted):
        """Offer every kind, greying out the ones Revit refuses here."""
        self._kinds = check_kinds(self.doc, self.view)
        usable = []
        for key, label in KINDS:
            styles, reason = self._kinds[key]
            item = ComboBoxItem()
            item.Tag = key
            if styles is None:
                item.Content = u"{0}  (not here)".format(label)
                item.IsEnabled = False
                item.ToolTip = reason
                ToolTipService.SetShowOnDisabled(item, True)
            else:
                item.Content = label
                usable.append(key)
            self.kind_cb.Items.Add(item)
        pick = wanted if wanted in usable else (usable[0] if usable else None)
        if pick is not None:
            self.kind_cb.SelectedIndex = [k for k, _l in KINDS].index(pick)
            self._slot = "height" if pick == "detail" else "model_height"

    def _kind(self):
        item = self.kind_cb.SelectedItem
        return item.Tag if item is not None else None

    def _kind_ui(self):
        """Show the settings that matter for the chosen kind."""
        kind = self._kind()
        solid = kind in _SOLID_KINDS
        self.paper_cb.IsEnabled = kind == "detail"
        self.depth_tb.IsEnabled = solid
        self.cut_cb.IsEnabled = kind == "void"
        self.group_cb.IsEnabled = not self._family and not solid

        self._ready = False       # repopulating must not overwrite the preference
        self.style_cb.Items.Clear()
        styles = (self._kinds.get(kind) or (None, None))[0] or []
        self.style_cb.Items.Add(_DEFAULT_STYLE)
        self.style_cb.SelectedIndex = 0
        for i, (label, _gs) in enumerate(styles, 1):
            self.style_cb.Items.Add(label)
            if _plain(label) == _plain(self._style_pref):
                self.style_cb.SelectedIndex = i
        self.style_cb.IsEnabled = bool(styles)
        self._ready = True
        self._refresh()

    def kind_changed(self, sender, args):
        if not getattr(self, "_ready", False):
            return
        # lines in a view are sized like text; model geometry in real size
        slot = "height" if self._kind() == "detail" else "model_height"
        if slot != self._slot:
            self._heights[self._slot] = self.height_tb.Text
            self._slot = slot
            self._ready = False
            self.height_tb.Text = self._heights[slot]
            self._ready = True
        self._kind_ui()

    def style_changed(self, sender, args):
        if getattr(self, "_ready", False) and self.style_cb.SelectedItem is not None:
            self._style_pref = self.style_cb.SelectedItem

    # ---------------- options ----------------
    def _align(self):
        item = self.align_cb.SelectedItem
        try:
            return str(item.Content)
        except Exception:
            return "Left"

    def _opts(self):
        heights = dict(self._heights)
        heights[self._slot] = self.height_tb.Text
        return {
            "kind": self._kind(),
            "text": self.text_tb.Text or "",
            "font": self.font_cb.SelectedItem or "Arial",
            "bold": bool(self.bold_cb.IsChecked),
            "italic": bool(self.italic_cb.IsChecked),
            "height": _float(heights["height"], 5.0),
            "model_height": _float(heights["model_height"], 100.0),
            "depth": _signed(self.depth_tb.Text, 20.0),
            "cut": bool(self.cut_cb.IsChecked),
            "paper": bool(self.paper_cb.IsChecked),
            "align": self._align(),
            "lines_only": bool(self.mode_lines_rb.IsChecked),
            "segments": int(_float(self.segments_tb.Text, 6)),
            "group": self._group_pref if self._family else bool(self.group_cb.IsChecked),
            "style": self._style_pref,
        }

    def option_changed(self, sender, args):
        if getattr(self, "_ready", False):
            self._refresh()

    def _refresh(self):
        o = self._opts()
        kind = o["kind"]
        try:
            geom, figures, _base, _cap = build_outline(o["text"], o["font"], o["bold"], o["italic"], o["align"])
        except Exception as e:
            self.preview_path.Data = None
            self.status_tb.Text = u"Could not read that font: {0}".format(e)
            return
        self.preview_path.Data = geom
        if kind is None:
            self.status_tb.Text = u"Nothing can be drawn in '{0}' - open a plan, section or drafting view.".format(
                self.view.Name)
            return
        if not figures:
            self.status_tb.Text = "Type some text to draw."
            return
        lines, curves = count_items(figures, o["lines_only"], o["segments"])
        scale = _view_scale(self.view) if o["paper"] and kind == "detail" else 1
        model_mm = o["height"] * scale if kind == "detail" else o["model_height"]
        msg = u"About {0} lines + {1} curves.  Model height {2:g} mm in '{3}'".format(
            lines, curves, model_mm, self.view.Name)
        if scale != 1:
            msg += u" (1:{0})".format(scale)
        msg += "."
        if kind in _SOLID_KINDS:
            msg += u"  {0} {1:g} mm deep, on the active work plane.".format(
                u"Extruded" if kind == "extrusion" else u"Void", o["depth"])
        if model_mm < 4:
            msg += u"  Warning: very small - Revit can't draw lines under ~0.8 mm, so fine detail will be simplified."
        self.status_tb.Text = msg

    # ---------------- buttons ----------------
    def place_click(self, sender, args):
        o = self._opts()
        if not (o["text"] or "").strip():
            self.status_tb.Text = "Type some text first."
            return
        if o["kind"] is None:
            forms.alert("Nothing can be drawn in the active view.\n"
                        "Open a plan, section, elevation or drafting view and run it again.")
            return
        try:
            deew_settings.save(_SETTINGS, o)
        except Exception:
            pass
        self.request = o
        self.Close()

    def close_click(self, sender, args):
        o = self._opts()
        o["kind"] = o["kind"] or self._settings.get("kind") or "detail"
        try:
            deew_settings.save(_SETTINGS, o)
        except Exception:
            pass
        self.Close()


# --------------------------------------------------------------------------
# Placement (runs after the window has closed)
# --------------------------------------------------------------------------
_GIVE_UP_AFTER = 5   # consecutive refusals (with nothing drawn yet) before stopping


def _set_style(curve_element, style):
    try:
        curve_element.LineStyle = style
    except Exception:
        pass


def _ensure_work_plane(doc, view, kind):
    """PickPoint needs a work plane, and model geometry is written ON it, so
    for those kinds it also has to face the view."""
    try:
        if view.ViewType == ViewType.DrawingSheet:
            return
        if kind == "detail" and view.SketchPlane is not None:
            return
        if kind != "detail" and _work_plane(view)[0] is not None:
            return
    except Exception:
        return
    t = Transaction(doc, "DeeLazy - Text to Lines work plane")
    t.Start()
    try:
        view.SketchPlane = _new_sketch_plane(doc, view.ViewDirection, view.Origin)
        t.Commit()
    except Exception:
        t.RollBack()


def _result(message=None, ids=None):
    return {"message": message, "ids": ids if ids is not None else List[ElementId]()}


def draw(doc, view, origin, o, selected_ids=()):
    """Create the text at `origin`. Shows nothing itself; returns
    {"ids": new element ids, "message": text for the user or None}."""
    kind = o.get("kind") or "detail"
    solid_kind = kind in _SOLID_KINDS
    _geom, figures, baseline, cap = build_outline(
        o["text"], o["font"], o["bold"], o["italic"], o["align"], union=solid_kind)
    if not figures:
        return _result()

    if kind == "detail":
        height_mm = o["height"] * (_view_scale(view) if o["paper"] else 1)
    else:   # model geometry: the height is the real size
        height_mm = o["model_height"]
    k = _mm_to_ft(height_mm) / cap                    # local WPF unit -> feet

    sketch = normal = None
    if kind == "detail":
        right, up = view.RightDirection, view.UpDirection
    else:
        right, up, normal, base, sketch = _frame(view)
        # a snapped point can be off the plane: drop it back on
        origin = origin - normal * (origin - base).DotProduct(normal)

    xs = [p[0] for _s, _c, items in figures for it in items for p in it[1:]]
    xs += [s[0] for s, _c, _i in figures]
    x0 = {"Left": min(xs), "Center": (min(xs) + max(xs)) / 2.0, "Right": max(xs)}[o["align"]]

    def to_world(p):
        return origin + right * ((p[0] - x0) * k) + up * ((baseline - p[1]) * k)

    tol = doc.Application.ShortCurveTolerance * 1.01 / k
    b = _Builder(to_world, tol, o["lines_only"], o["segments"])
    for start, closed, items in figures:
        b.figure(start, closed, items)
    if not b.curves:
        return _result(u"The text is too small to draw - make it higher.")

    t = Transaction(doc, "DeeLazy - Text to Lines")
    t.Start()
    try:
        if kind != "detail" and sketch is None:
            sketch = _new_sketch_plane(doc, normal, origin)
        if solid_kind:
            result = _make_extrusion(doc, view, b, o, sketch, selected_ids)
        else:
            result = _make_lines(doc, view, b, o, sketch)
        if result["ids"].Count:
            t.Commit()
        else:
            t.RollBack()
    except Exception as e:
        t.RollBack()
        return _result(u"Text to Lines failed:\n{0}".format(_error_text(e)))
    return result


def _make_lines(doc, view, b, o, sketch):
    kind = o.get("kind") or "detail"
    # The family editor has its own creation factory: doc.Create refuses
    # every curve in a family document.
    is_family = bool(doc.IsFamilyDocument)
    factory = doc.FamilyCreate if is_family else doc.Create
    if kind == "model":
        make = lambda c: factory.NewModelCurve(c, sketch)
    elif kind == "symbolic":
        make = lambda c: doc.FamilyCreate.NewSymbolicCurve(c, sketch)
    else:
        make = lambda c: factory.NewDetailCurve(view, c)

    ids = List[ElementId]()
    made_lines = made_splines = failed = fail_run = 0
    first_error = style = None
    style_looked_up = False
    for c in b.curves:
        element, err = _try(lambda: make(c))
        if element is None:
            failed += 1
            fail_run += 1
            if first_error is None:
                first_error = err
            if not ids.Count and fail_run >= _GIVE_UP_AFTER:
                break               # nothing works here: don't try the rest
            continue
        fail_run = 0
        if isinstance(c, Line):
            made_lines += 1
        else:
            made_splines += 1
        if not style_looked_up:
            style_looked_up = True
            wanted = _plain(o.get("style"))
            for label, gs in _styles_of(doc, element):
                if _plain(label) == wanted:
                    style = gs
                    break
        if style is not None:
            _set_style(element, style)
        ids.Add(element.Id)

    if not ids.Count:
        return _result(u"Revit would not create {0} in this view.\n\n{1}".format(
            _KIND_LABEL[kind].lower(), first_error or u"(no details)"))

    # Groups don't exist in the family editor
    if o.get("group") and ids.Count > 1 and not is_family:
        try:
            # settle the style changes first, or Revit warns that "a group has
            # been changed outside group edit mode" on commit
            doc.Regenerate()
            grp = doc.Create.NewGroup(ids)
            ids = List[ElementId]([grp.Id])
            _name_group(doc, grp, o["text"])
        except Exception:
            pass

    message = None
    if failed or b.n_fallback:
        message = u"Drawn: {0} lines, {1} curves.\n{2} piece(s) could not be created{3}.{4}".format(
            made_lines, made_splines, failed,
            u"; {0} curve(s) were drawn as straight lines instead".format(b.n_fallback) if b.n_fallback else "",
            u"\n\nFirst error: {0}".format(first_error) if first_error else "")
    return _result(message, ids)


def _make_extrusion(doc, view, b, o, sketch, selected_ids):
    """One extrusion with every letter in its sketch; if Revit rejects that,
    one extrusion per letter outline so the good ones are still made."""
    if not b.loops:
        return _result(u"No closed outline is big enough to extrude - make the text higher.")
    solid = o.get("kind") == "extrusion"
    # a positive depth comes towards you, whichever way the work plane faces
    facing = 1.0 if sketch.GetPlane().Normal.DotProduct(view.ViewDirection) >= 0 else -1.0
    end = _mm_to_ft(o["depth"]) * facing

    def extrude(indices):
        profile = CurveArrArray()
        for i in indices:
            loop = CurveArray()
            for c in b.loops[i][0]:
                loop.Append(c)
            profile.Append(loop)
        return doc.FamilyCreate.NewExtrusion(solid, profile, sketch, end)

    made, failed = [], 0
    whole, first_error = _try(lambda: extrude(range(len(b.loops))))
    if whole is not None:
        made.append(whole)
    else:
        for group in _group_loops([points for _curves, points in b.loops]):
            one, _err = _try(lambda: extrude(group))
            if one is None:
                failed += 1
            else:
                made.append(one)
    if not made:
        return _result(u"Revit would not create the extrusion.\n\n{0}".format(first_error or u"(no details)"))
    doc.Regenerate()

    notes = []
    if failed:
        notes.append(u"{0} letter outline(s) could not be extruded.\nRevit said: {1}".format(failed, first_error))
    if not solid and o.get("cut"):
        note = _cut_into_solid(doc, made, selected_ids)
        if note:
            notes.append(note)
    ids = List[ElementId]()
    for form in made:
        ids.Add(form.Id)
    return _result(u"\n\n".join(notes) or None, ids)


def _volume(element):
    total = 0.0
    for g in element.get_Geometry(Options()) or []:
        if isinstance(g, Solid):
            total += g.Volume
    return total


def _boxes_overlap(a, b):
    one, two = a.get_BoundingBox(None), b.get_BoundingBox(None)
    if one is None or two is None:
        return False
    return all(getattr(one.Min, axis) < getattr(two.Max, axis) - 1e-6 and
               getattr(two.Min, axis) < getattr(one.Max, axis) - 1e-6 for axis in "XYZ")


def _solids_in(doc):
    """What a void can be joined to: solid forms on their own, and earlier
    joined results (joining into one of those adds a member to it). Note a
    GeomCombination lists ITSELF in .Combinations - don't filter on that."""
    plain = [e for e in FilteredElementCollector(doc).OfClass(GenericForm)
             if e.IsSolid and e.Combinations.IsEmpty]
    return plain + list(FilteredElementCollector(doc).OfClass(GeomCombination))


def _join_and_check(doc, target, voids):
    """Join the voids to the solid; keep it only if material really went away."""
    sub = SubTransaction(doc)
    sub.Start()

    def join():
        before = _volume(target)
        members = CombinableElementArray()
        members.Append(target)
        for v in voids:
            members.Append(v)
        combined = doc.CombineElements(members)
        doc.Regenerate()
        return _volume(combined) < before - 1e-9

    cut, _err = _try(join)
    if cut:
        sub.Commit()
    else:
        sub.RollBack()
    return bool(cut)


def _is_chosen(target, chosen_ids):
    """Selected itself, or (a joined result) one of its parts was selected."""
    parts, _err = _try(lambda: [m.Id for m in target.AllMembers])
    return any(u"{0}".format(i) in chosen_ids for i in [target.Id] + (parts or []))


def _cut_into_solid(doc, voids, selected_ids):
    """-> None when the void now cuts a solid, else what the user should know."""
    by_hand = u"Use Modify > Cut > Cut Geometry to cut a solid with it."
    targets, err = _try(lambda: [s for s in _solids_in(doc) if any(_boxes_overlap(s, v) for v in voids)])
    if targets is None:
        return u"The void was made but not cut: {0}\n{1}".format(err, by_hand)
    chosen = set(u"{0}".format(i) for i in selected_ids)
    targets = [s for s in targets if _is_chosen(s, chosen)] or targets
    if not targets:
        return (u"The void was made, but it doesn't overlap any solid so nothing is cut.\n"
                u"Put the work plane on the face you want to cut, or use a negative depth to go the other way.")
    if len(targets) > 1:
        return (u"The void was made, but it overlaps {0} solids. Select the one to cut before "
                u"starting the tool.\n{1}".format(len(targets), by_hand))
    if _join_and_check(doc, targets[0], voids):
        return None
    return u"The void was made, but Revit could not cut the solid with it.\n" + by_hand


def place(uidoc, o):
    doc = uidoc.Document
    view = uidoc.ActiveView
    kind = o.get("kind") or "detail"
    selected, _err = _try(lambda: list(uidoc.Selection.GetElementIds()))

    _ensure_work_plane(doc, view, kind)
    try:
        origin = uidoc.Selection.PickPoint("Text to Lines: click the insertion point (Esc to cancel)")
    except OperationCanceledException:
        return

    result = draw(doc, view, origin, o, selected or [])
    if result["ids"].Count:
        try:
            uidoc.Selection.SetElementIds(result["ids"])
        except Exception:
            pass
    if result["message"]:
        forms.alert(result["message"])


def _name_group(doc, grp, text):
    base = u"Text - " + u" ".join((text or "").split())[:40]
    # IronPython can't read .Name on an element TYPE directly (AttributeError)
    taken = set(Element.Name.GetValue(gt) for gt in FilteredElementCollector(doc).OfClass(GroupType))
    name, i = base, 2
    while name in taken:
        name = u"{0} ({1})".format(base, i)
        i += 1
    try:
        grp.GroupType.Name = name
    except Exception:
        pass


def launch(uiapp):
    if uiapp.ActiveUIDocument is None:
        forms.alert("Open a Revit project first.")
        return
    window = TextToLinesWindow(_XAML_FILE, uiapp)
    window.ShowDialog()
    if window.request is not None:
        place(uiapp.ActiveUIDocument, window.request)


TOOL_INFO = {
    "id": "dee_text_to_lines",
    "title": "Text to Lines",
    "description": "Type a text and turn it into detail, model or symbolic lines, or an extrusion, in any font - an 'explode text' for Revit.",
    "icon": u"\U0001F524",  # input latin letters - text turned into geometry
    "category": "Drafting & Annotation",
    "launch": launch,
}
