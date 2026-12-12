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
          TransactionGroup=TransactionGroup, Options=Anything, IFailuresPreprocessor=object)
for n in ("BuiltInCategory", "ElementId", "FailureProcessingResult", "GraphicsStyleType"):
    db[n] = Anything
fake("Autodesk")
fake("Autodesk.Revit")
fake("Autodesk.Revit.DB", **db)
fake("System.Windows.Forms", FolderBrowserDialog=Anything, OpenFileDialog=Anything, DialogResult=Anything)
fake("System.Windows.Controls", DataGridEditingUnit=Anything)
fake("clr", AddReference=lambda n: None)
fake("pyrevit", forms=Anything(), script=Anything())
fake("dee_branding", DeeBrandedWindow=object)
fake("dee_settings_file")
fake("dee_ui")


class BatchResult(object):
    def __init__(self):
        self.created, self.skipped, self.notes, self.seconds = [], [], [], 0.0


GEOMETRY = {}


class View(object):
    Id = 7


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


class Detail(object):
    pass


DRAWN = []


class Create(object):
    def NewDetailCurve(self, view, curve):
        DRAWN.append(Detail())
        return DRAWN[-1]


class Doc(object):
    Create = Create()

    class Application(object):
        ShortCurveTolerance = 0.0025

    def GetElement(self, key):
        return Element(key)


class Row(object):
    def __init__(self, path, name):
        self.path, self.file_name, self.view_name = path, path, name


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
assert res.created == [("Plan (2)", "a.dxf")], res.created
assert len(res.skipped) == 1 and res.skipped[0][0] == "empty.dwg", res.skipped
assert len(DRAWN) == 3 and all(d.LineStyle is style for d in DRAWN)
assert res.view_ids == [7]
assert "1 non-line object(s) ignored" in res.notes[0], res.notes
# the only commit that survives is the drawing: each temporary import was in a
# group that got rolled back
assert LOG.count(("rollback", "DeeLazy - read CAD")) == 2, LOG
assert LOG.count(("commit", "DeeLazy - CAD to Draft View")) == 1, LOG

print("PASS")
