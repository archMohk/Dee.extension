# -*- coding: utf-8 -*-
"""Test for DeeLazy's CAD to Draft View (modules/dee_cad_to_draft.py).
Runs the real flattening and convert() code inside pyRevit's IronPython 2.7
against a small fake of the Revit API - no Revit needed. It does not prove
what real Revit returns from a CAD import.

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_cad_to_draft.py
"""
import imp
import math
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MODULE = os.path.join(ROOT, "DeePack.tab", "Lazy.panel", "DeeLazy.pushbutton",
                      "modules", "dee_cad_to_draft.py")
LOG = []


class XYZ(object):
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.X, self.Y, self.Z = float(x), float(y), float(z)

    def DistanceTo(self, o):
        return ((self.X - o.X) ** 2 + (self.Y - o.Y) ** 2 + (self.Z - o.Z) ** 2) ** 0.5


class Curve(object):
    pass


class Line(Curve):
    IsBound = True

    def __init__(self, a, b):
        self.a, self.b = a, b

    @staticmethod
    def CreateBound(a, b):
        return Line(a, b)

    def GetEndPoint(self, i):
        return (self.a, self.b)[i]

    def Clone(self):
        return Line(self.a, self.b)

    def Tessellate(self):
        return [self.a, self.b]


class Arc(Curve):
    """Circle arc in a plane of constant z. Unbound = a whole circle."""
    IsCyclic = True
    Period = 2 * math.pi

    def __init__(self, r, z, a=None, b=None):
        self.r, self.z, self.a, self.b = r, z, a, b
        self.IsBound = a is not None

    def Evaluate(self, t, normalized):
        return XYZ(self.r * math.cos(t), self.r * math.sin(t), self.z)

    def GetEndPoint(self, i):
        return self.Evaluate((self.a, self.b)[i], False)

    def GetEndParameter(self, i):
        return (self.a, self.b)[i]

    def Clone(self):
        return Arc(self.r, self.z, self.a, self.b)

    def MakeBound(self, a, b):
        self.a, self.b, self.IsBound = a, b, True

    def Tessellate(self):
        return [self.Evaluate(self.a + (self.b - self.a) * i / 8.0, False) for i in range(9)]

    @property
    def Length(self):
        return self.r * (self.b - self.a)

    def CreateTransformed(self, move):
        return Arc(self.r, self.z + move.Z, self.a, self.b)


class Transform(object):
    @staticmethod
    def CreateTranslation(v):
        return v


class ImportInstance(object):
    pass


class GeometryInstance(object):
    def __init__(self, items):
        self.items = items

    def GetInstanceGeometry(self):
        return self.items


class PolyLine(object):
    def __init__(self, pts):
        self.pts = pts

    def GetCoordinates(self):
        return self.pts


class Solid(object):
    pass


class Transaction(object):
    def __init__(self, doc, name):
        self.name, self.started, self.ended = name, False, False

    def Start(self):
        self.started = True

    def Commit(self):
        self.ended = True
        LOG.append(("commit", self.name))

    def RollBack(self):
        self.ended = True
        LOG.append(("rollback", self.name))

    def HasStarted(self):
        return self.started

    def HasEnded(self):
        return self.ended

    def GetFailureHandlingOptions(self):
        return Anything()

    def SetFailureHandlingOptions(self, o):
        pass


class TransactionGroup(Transaction):
    pass


class Anything(object):
    def __init__(self, *a, **k):
        pass

    def __getattr__(self, name):
        return Anything()

    def __call__(self, *a, **k):
        return Anything()


def fake(name, **members):
    m = types.ModuleType(name)
    for k, v in members.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


db = dict(XYZ=XYZ, Curve=Curve, Line=Line, Transform=Transform, PolyLine=PolyLine, Solid=Solid,
          GeometryInstance=GeometryInstance, Transaction=Transaction,
          TransactionGroup=TransactionGroup, Options=Anything, IFailuresPreprocessor=object,
          ImportInstance=ImportInstance, FilteredElementCollector=Anything)
for n in ("BuiltInCategory", "BuiltInParameter", "Color", "Element", "ElementId",
          "ElementTypeGroup", "FailureProcessingResult", "GraphicsStyleType",
          "HorizontalTextAlignment", "ModelPathUtils", "OverrideGraphicSettings",
          "TextNoteType", "VerticalTextAlignment"):
    db[n] = Anything


class TextNoteOptions(object):
    def __init__(self, type_id):
        self.type_id = type_id


class TextNote(object):
    made = []

    @staticmethod
    def Create(doc, view_id, point, text, options):
        TextNote.made.append((point, text, options))


db["TextNote"], db["TextNoteOptions"] = TextNote, TextNoteOptions


class Collector(object):
    def __init__(self, doc):
        pass

    def OfClass(self, cls):
        return []


db["FilteredElementCollector"] = Collector
for n in ("BuiltInParameter", "Element", "ElementTypeGroup", "HorizontalTextAlignment",
          "VerticalTextAlignment"):
    db[n] = Anything()
fake("Autodesk")
fake("Autodesk.Revit")
fake("Autodesk.Revit.DB", **db)
fake("System.Windows.Forms", FolderBrowserDialog=Anything, OpenFileDialog=Anything, DialogResult=Anything)
fake("System.Windows.Controls", DataGridEditingUnit=Anything())
fake("clr", AddReference=lambda n: None)
fake("pyrevit", forms=Anything(), script=Anything())
class Control(Anything):
    """A WPF control: remembers what is set on it."""
    SelectedIndex, IsChecked, Text, SelectedItem = -1, False, u"", None


class Window(object):
    def __init__(self, xaml_file):
        for name in ("unit_cb", "style_cb", "scale_tb", "exists_cb", "visible_cb", "origin_cb",
                     "text_cb", "textsize_tb", "mono_cb", "status_tb", "file_grid", "subfolders_cb"):
            setattr(self, name, Control())

    def Close(self):
        pass


fake("dee_branding", DeeBrandedWindow=Window)
# the REAL settings module (a fake one once hid a wrong import), writing to temp
import tempfile
_settings = imp.load_source("deew_settings", os.path.join(ROOT, "lib", "deew_settings.py"))
_settings._SETTINGS_DIR = tempfile.mkdtemp(prefix="dee_test_settings_")
fake("dee_ui")


class BatchResult(object):
    def __init__(self):
        self.created, self.skipped, self.notes, self.seconds = [], [], [], 0.0


GEOMETRY = {}


class View(object):
    Id = 7

    def SetElementOverrides(self, element_id, overrides):
        pass


core = fake("dee_draft_import_service", BatchResult=BatchResult, MODE_IMPORT="import",
            COLOR_CHOICES=[("Preserved", 0)],
            existing_view_names=lambda doc: set(["Plan"]),
            unique_name=lambda b, taken, how: (b if b not in taken else
                                               (None if how == "skip" else b + " (2)")),
            make_drafting_view=lambda doc, name, scale: View(),
            place_dwg=lambda doc, view, path, *a: path)


class Element(object):
    def __init__(self, key):
        self.key = key

    def get_Geometry(self, options):
        return GEOMETRY[self.key]

    def Duplicate(self, name):          # a text note type
        return Anything()


class Detail(object):
    Id = 8


DRAWN = []


class Create(object):
    def NewDetailCurve(self, view, curve):
        DRAWN.append(Detail())
        return DRAWN[-1]


class Doc(object):
    Create = Create()

    def GetDefaultElementTypeId(self, group):
        return "base"

    class Application(object):
        ShortCurveTolerance = 0.0025

    def GetElement(self, key):
        return Element(key)


class Row(object):
    def __init__(self, path, name):
        self.path, self.file_name, self.view_name = path, path, name


cad_text = imp.load_source("dee_cad_text", os.path.join(os.path.dirname(MODULE), "dee_cad_text.py"))
fake("modules", dee_cad_text=cad_text)
mod = imp.load_source("dee_cad_to_draft_under_test", MODULE)
TOL = 0.0025


def near(a, b):
    assert abs(a - b) < 1e-9, "%r != %r" % (a, b)


# a line is flattened onto z = 0
out = mod.flatten_curve(Line(XYZ(0, 0, 5), XYZ(1, 0, 9)), (0.0, 0.0), TOL)
assert len(out) == 1
near(out[0].a.Z, 0)
near(out[0].b.Z, 0)
# a line that is only vertical disappears
assert mod.flatten_curve(Line(XYZ(0, 0, 0), XYZ(0, 0, 3)), (0.0, 0.0), TOL) == []
# whole circle (unbound or closed) becomes two halves lying on z = 0
for circle in (Arc(2.0, 4.0), Arc(2.0, 4.0, 0.0, 2 * math.pi)):
    halves = mod.flatten_curve(circle, (0.0, 0.0), TOL)
    assert len(halves) == 2
    for h in halves:
        near(h.z, 0)
        near(h.b - h.a, math.pi)
# an open arc stays one arc
assert len(mod.flatten_curve(Arc(1.0, 0.0, 0.0, 1.0), (0.0, 0.0), TOL)) == 1
# duplicates (also reversed) are removed; polyline pieces below tolerance merge
curves = [Line(XYZ(0, 0), XYZ(1, 0)), Line(XYZ(1, 0), XYZ(0, 0))]
poly = [[XYZ(0, 0), XYZ(0.001, 0), XYZ(1, 0), XYZ(1, 1)]]
assert len(mod.build_curves(curves, poly, False, TOL)) == 2
# far-away drawings are centred on the view origin
far = mod.build_curves([Line(XYZ(1e6, 2e6), XYZ(1e6 + 4, 2e6 + 2))], [], True, TOL)[0]
near(far.a.X, -2)
near(far.a.Y, -1)

# convert(): nested block geometry read, import rolled back, lines drawn and styled
GEOMETRY["a.dxf"] = [GeometryInstance([GeometryInstance([Line(XYZ(0, 0), XYZ(1, 0))]),
                                       PolyLine([XYZ(0, 1), XYZ(1, 1), XYZ(1, 2)]),
                                       Anything()])]
GEOMETRY["empty.dwg"] = []
opts = dict(unit=0, visible_only=True, to_origin=True, scale=50, when_exists="suffix")
style = object()
res = mod.convert(Doc(), [Row("a.dxf", "Plan"), Row("empty.dwg", "E")], opts, style)
assert res.created == [("Plan (2)", "a.dxf")], str((res.created, res.skipped))
assert len(res.skipped) == 1 and res.skipped[0][0] == "empty.dwg", res.skipped
assert len(DRAWN) == 3 and all(d.LineStyle is style for d in DRAWN)
assert res.view_ids == [7]
assert "1 non-line object(s) ignored" in res.notes[0], res.notes
# the only commit that survives is the drawing: each temporary import was in a
# group that got rolled back
assert LOG.count(("rollback", "DeeLazy - read CAD")) == 2, LOG
assert LOG.count(("commit", "DeeLazy - CAD to Draft View")) == 1, LOG



# linked CAD: read from the link (no import), put back in drawing coordinates,
# hidden layers left out only when asked
class Shift(object):
    """A link moved 10 in X; .Inverse moves it back."""
    def __init__(self, dx):
        self.dx = dx

    @property
    def Inverse(self):
        return Shift(-self.dx)

    def OfPoint(self, p):
        return XYZ(p.X + self.dx, p.Y, p.Z)


class LinkedLine(Line):
    def __init__(self, a, b, layer):
        Line.__init__(self, a, b)
        self.GraphicsStyleId = layer

    def Clone(self):
        return LinkedLine(self.a, self.b, self.GraphicsStyleId)

    def CreateTransformed(self, t):
        return Line(t.OfPoint(self.a), t.OfPoint(self.b))


class Link(object):
    ViewSpecific = False

    def get_Geometry(self, options):
        return [GeometryInstance([LinkedLine(XYZ(10, 0), XYZ(11, 0), "on"),
                                  LinkedLine(XYZ(10, 5), XYZ(11, 5), "off")])]

    def GetTotalTransform(self):
        return Shift(10)


class Layer(object):
    def __init__(self, name):
        self.GraphicsStyleCategory = types.SimpleNamespace(Id=name) if hasattr(types, "SimpleNamespace") else Anything()
        self.GraphicsStyleCategory.Id = name


class ActiveView(object):
    def GetCategoryHidden(self, category_id):
        return category_id == "off"


class LinkDoc(Doc):
    def GetElement(self, key):
        return Link() if key == 99 else Layer(key)


class LinkedRow(object):
    link_id, check_view = 99, ActiveView()
    path = file_name = view_name = "site.dwg"


curves, polylines, unreadable = mod.read_link(LinkDoc(), LinkedRow(), False)
assert len(curves) == 2 and unreadable == 0
near(curves[0].a.X, 0)
assert len(mod.read_link(LinkDoc(), LinkedRow(), True)[0]) == 1
del LOG[:]
res = mod.convert(LinkDoc(), [LinkedRow()], opts)
assert res.created == [("site.dwg", "site.dwg")], res.skipped
assert LOG == [("commit", "DeeLazy - CAD to Draft View")], LOG

# DXF text: parsed, placed with the linework, sized, black on request
import tempfile
DXF = u"""0|SECTION|2|HEADER|9|$ACADVER|1|AC1032|9|$INSUNITS|70|4|0|ENDSEC|0|SECTION|2|BLOCKS|
0|BLOCK|2|TAG|10|0|20|0|0|TEXT|8|0|10|5|20|0|40|10|1|IN BLOCK|0|ENDBLK|0|ENDSEC|0|SECTION|2|ENTITIES|
0|TEXT|8|a|10|100|20|200|40|100|1|ROOM %%c100|
0|MTEXT|8|a|10|0|20|900|40|80|71|1|1|{\\fArial;One}\\PTwo|
0|INSERT|8|a|2|TAG|10|100|20|100|41|2|42|2|50|90|
0|TEXT|8|a|67|1|10|0|20|0|40|5|1|PAPER|0|ENDSEC|0|EOF"""
path = os.path.join(tempfile.gettempdir(), "dee_cad_text_test.dxf")
with open(path, "wb") as f:
    f.write(DXF.replace(u"\n", u"").replace(u"|", u"\n").encode("utf-8"))
texts, units = cad_text.read_texts(path)
assert units == "mm" and sorted(t["text"] for t in texts) == [u"IN BLOCK", u"One\nTwo", u"ROOM \xd8100"], texts
block = [t for t in texts if t["text"] == "IN BLOCK"][0]
near(block["x"], 100)
near(block["y"], 110)
near(block["height"], 20)
near(block["angle"], math.pi / 2)

near(mod._paper_mm(100 / 304.8, 50, None), 2.0)
near(mod._paper_mm(100 / 304.8, 50, 3.5), 3.5)

core.UNIT_CHOICES = [("", i) for i in range(6)]
GEOMETRY[path] = [Line(XYZ(0, 0), XYZ(1000 / 304.8, 900 / 304.8))]
del TextNote.made[:]
opts.update(text=True, text_size=3.5, monochrome=True, unit_index=0, to_origin=False)
res = mod.convert(Doc(), [Row(path, "Texts")], opts)
assert not res.skipped, str(res.skipped)
assert len(TextNote.made) == 3, str((res.notes, len(TextNote.made)))
assert "CHECK" not in res.notes[0], str(res.notes)
near([p for p, text, o in TextNote.made if text.startswith("ROOM")][0].X, 100 / 304.8)

# the window opens with the real settings module, and remembers its choices
core.UNIT_CHOICES = [("From the DWG file", 0), ("Millimeters", 1)]
core.clean_view_name = lambda n: n
mod.line_styles = lambda doc: [(u"Thin Lines", "gs")]
window = mod.CadToDraftWindow("x.xaml", Doc())
assert window.scale_tb.Text == "1" and window.style_cb.SelectedIndex == 1
window._rows = [Row("a.dxf", "A")]
window._rows[0].selected = True
window.scale_tb.Text, window.textsize_tb.Text = u"50", u"2,5"
window.mono_cb.IsChecked = window.text_cb.IsChecked = True
window.convert_click(None, None)
assert window.request is not None and window.request[2] == "gs"
again = mod.CadToDraftWindow("x.xaml", Doc())
assert again.scale_tb.Text == "50" and again.textsize_tb.Text == u"2.5", str((again.scale_tb.Text, again.textsize_tb.Text))
assert again.mono_cb.IsChecked

print("PASS")
