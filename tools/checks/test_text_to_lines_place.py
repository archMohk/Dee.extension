# -*- coding: utf-8 -*-
"""Regression test for DeeLazy's Text to Lines placement (modules/
dee_text_to_lines.py :: place). Runs the REAL place() inside pyRevit's
IronPython 2.7 against a small fake of the Revit API - no Revit needed.
It guards the two crash causes below; it does not prove what real Revit
accepts for model/symbolic lines or extrusions.

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_text_to_lines_place.py

What it protects against (both seen in a real Revit 2024 crash dump):
  * Family editor: doc.Create.NewDetailCurve refuses every curve in a family
    document, so the tool must use doc.FamilyCreate there.
  * Revit crash: an `except: ...; continue` inside the placing loop keeps every
    caught exception's dispatch on the stack under IronPython 2.7, so a few
    hundred refused curves overflowed Revit's 1 MB UI stack (StackOverflow -
    the process dies, nothing can catch it). Scenario 4 pushes thousands of
    refusals through a deliberately small 256 KB stack.

DEE_TTL_MODULE=<path> runs the scenarios against another copy of the module
(used to prove the test fails on the old code); DEE_TTL_ONLY=<n> runs one.
"""
import imp
import os
import sys
import types

import clr
clr.AddReference("System")
import System
from System.Threading import ApartmentState, Thread, ThreadStart

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
MODULE = os.environ.get("DEE_TTL_MODULE") or os.path.join(
    ROOT, "DeePack.tab", "Lazy.panel", "DeeLazy.pushbutton", "modules", "dee_text_to_lines.py")

ALERTS = []


# ---------------------------------------------------------------------------
# a small fake of the Revit API, just enough for place()
# ---------------------------------------------------------------------------
class XYZ(object):
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.X, self.Y, self.Z = float(x), float(y), float(z)

    def __add__(self, o):
        return XYZ(self.X + o.X, self.Y + o.Y, self.Z + o.Z)

    def __mul__(self, k):
        return XYZ(self.X * k, self.Y * k, self.Z * k)

    def DistanceTo(self, o):
        return ((self.X - o.X) ** 2 + (self.Y - o.Y) ** 2 + (self.Z - o.Z) ** 2) ** 0.5


class Line(object):
    @staticmethod
    def CreateBound(a, b):
        if a.DistanceTo(b) < 1e-9:
            raise System.ArgumentException("too short")
        return Line()


class NurbSpline(object):
    @staticmethod
    def CreateCurve(degree, knots, pts):
        return NurbSpline()


class ElementId(object):
    pass


class ViewType(object):
    DrawingSheet = 1
    FloorPlan = 2
    ThreeD = 3
    Schedule = 4


class SketchPlane(object):
    @staticmethod
    def Create(doc, plane):
        return SketchPlane()


class Plane(object):
    @staticmethod
    def CreateByNormalAndOrigin(n, o):
        return Plane()


class BuiltInCategory(object):
    OST_Lines = 1


class GraphicsStyleType(object):
    Projection = 1


class UnitTypeId(object):
    Millimeters = 1


class UnitUtils(object):
    @staticmethod
    def ConvertToInternalUnits(v, unit):
        return v / 304.8


class FilteredElementCollector(object):
    def __init__(self, doc):
        pass

    def OfClass(self, cls):
        return []


class GroupType(object):
    pass


class OperationCanceledException(Exception):
    pass


class Transaction(object):
    def __init__(self, doc, name):
        self.doc = doc

    def Start(self):
        self.doc.log.append("Start")

    def Commit(self):
        self.doc.log.append("Commit")

    def RollBack(self):
        self.doc.log.append("RollBack")


class _Unused(object):
    """Names the module imports but these detail-line scenarios never call."""


def _module(name, **attrs):
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    sys.modules[name] = m
    return m


def install_stubs():
    db = _module("Autodesk.Revit.DB", XYZ=XYZ, Line=Line, NurbSpline=NurbSpline, Transaction=Transaction,
                 ViewType=ViewType, SketchPlane=SketchPlane, Plane=Plane, BuiltInCategory=BuiltInCategory,
                 GraphicsStyleType=GraphicsStyleType, ElementId=ElementId, UnitUtils=UnitUtils,
                 UnitTypeId=UnitTypeId, FilteredElementCollector=FilteredElementCollector, GroupType=GroupType,
                 SubTransaction=_Unused, CurveArray=_Unused, CurveArrArray=_Unused, GenericForm=_Unused,
                 GeomCombination=_Unused, CombinableElementArray=_Unused, Options=_Unused, Solid=_Unused,
                 Element=_Unused)
    exc = _module("Autodesk.Revit.Exceptions", OperationCanceledException=OperationCanceledException)
    revit = _module("Autodesk.Revit", DB=db, Exceptions=exc)
    _module("Autodesk", Revit=revit)
    forms = _module("pyrevit.forms", alert=lambda msg, **kw: ALERTS.append(msg))
    _module("pyrevit", forms=forms)
    _module("dee_branding", DeeBrandedWindow=object)
    _module("deew_settings", load=lambda *a, **k: {}, save=lambda *a, **k: None)


class Factory(object):
    """doc.Create / doc.FamilyCreate: NewDetailCurve succeeds `ok` times, then
    (or from the start) refuses every curve with a real CLR exception."""

    def __init__(self, ok=0, refuse=True):
        self.ok, self.refuse, self.calls, self.groups = ok, refuse, 0, 0

    def NewDetailCurve(self, view, curve):
        self.calls += 1
        if self.refuse and self.calls > self.ok:
            System.Convert.ToInt32("x")          # a genuine CLR FormatException
        dc = types.ModuleType("dc")
        dc.Id = ElementId()
        dc.LineStyle = None
        return dc

    def NewGroup(self, ids):
        self.groups += 1
        grp = types.ModuleType("grp")
        grp.Id = ElementId()
        grp.GroupType = types.ModuleType("gt")
        return grp


class Doc(object):
    def __init__(self, family, create, family_create):
        self.IsFamilyDocument = family
        self.Create, self.FamilyCreate = create, family_create
        self.log = []
        self.ActiveView = None

        self.Regenerate = lambda: None
        self.Application = types.ModuleType("app")
        self.Application.ShortCurveTolerance = 0.00256
        sub = types.ModuleType("sub")
        sub.Name = "Thin Lines"
        sub.GetGraphicsStyle = lambda kind: "thin-lines-style"
        cat = types.ModuleType("cat")
        cat.SubCategories = [sub]
        cats = types.ModuleType("cats")
        cats.get_Item = lambda bic: cat
        self.Settings = types.ModuleType("settings")
        self.Settings.Categories = cats


def make_case(family, create, family_create):
    doc = Doc(family, create, family_create)
    view = types.ModuleType("view")
    view.ViewType, view.Scale, view.Name = ViewType.FloorPlan, 100, "Ref. Level"
    view.RightDirection, view.UpDirection = XYZ(1, 0, 0), XYZ(0, 1, 0)
    view.SketchPlane = object()
    doc.ActiveView = view
    uidoc = types.ModuleType("uidoc")
    uidoc.Document = doc
    uidoc.ActiveView = view
    uidoc.Selection = types.ModuleType("sel")
    uidoc.Selection.PickPoint = lambda prompt: XYZ(0, 0, 0)
    uidoc.Selection.SetElementIds = lambda ids: None
    uidoc.Selection.GetElementIds = lambda: []
    return uidoc, doc


def options(text="SMC", lines_only=False, group=True):
    return {"text": text, "font": "Arial", "bold": True, "italic": False, "height": 5.0, "paper": True,
            "align": "Center", "lines_only": lines_only, "segments": 6, "group": group, "style": "Thin Lines"}


def run_on_thread(fn, stack_kb):
    """Revit runs commands on its UI thread (1 MB stack); a small one here
    makes a stack leak show up with far fewer iterations."""
    box = {}

    def body():
        try:
            box["r"] = fn()
        except Exception as e:
            box["e"] = e
    t = Thread(ThreadStart(body), stack_kb * 1024)
    t.SetApartmentState(ApartmentState.STA)   # WPF text geometry wants STA
    t.Start()
    t.Join()
    if "e" in box:
        raise box["e"]
    return box.get("r")


# ---------------------------------------------------------------------------
# scenarios
# ---------------------------------------------------------------------------
def scenario_1(mod):
    """Family document: curves go through doc.FamilyCreate, never doc.Create; no group."""
    create, fam = Factory(refuse=True), Factory(refuse=False)
    uidoc, doc = make_case(True, create, fam)
    mod.place(uidoc, options())
    assert create.calls == 0, "doc.Create used in a family document (%d calls)" % create.calls
    assert fam.calls > 20, "FamilyCreate drew only %d curves" % fam.calls
    assert fam.groups == 0 and create.groups == 0, "tried to make a Detail Group in a family"
    assert doc.log == ["Start", "Commit"], doc.log
    assert not ALERTS, ALERTS


def scenario_2(mod):
    """Project document: doc.Create is used and the result is grouped."""
    create, fam = Factory(refuse=False), Factory(refuse=True)
    uidoc, doc = make_case(False, create, fam)
    mod.place(uidoc, options(group=True))
    assert fam.calls == 0, "FamilyCreate used in a project"
    assert create.calls > 20 and create.groups == 1, (create.calls, create.groups)
    assert doc.log == ["Start", "Commit"], doc.log
    assert not ALERTS, ALERTS


def scenario_3(mod):
    """Revit refuses every curve: stop after a few tries, roll back, show Revit's own error."""
    create, fam = Factory(refuse=True), Factory(refuse=True)
    uidoc, doc = make_case(False, create, fam)
    mod.place(uidoc, options())
    assert create.calls <= 6, "kept hammering a refusing view: %d calls" % create.calls
    assert doc.log == ["Start", "RollBack"], doc.log
    assert len(ALERTS) == 1 and "Input string" in ALERTS[0], repr(ALERTS)


def scenario_4(mod):
    """Thousands of refused curves on a 256 KB stack must not overflow it."""
    create, fam = Factory(ok=1, refuse=True), Factory(refuse=True)
    uidoc, doc = make_case(False, create, fam)
    text = " ".join(["SMC"] * 8)
    run_on_thread(lambda: mod.place(uidoc, options(text=text, lines_only=True, group=False)), 256)
    assert create.calls > 1500, "scenario too small to prove anything (%d calls)" % create.calls
    assert doc.log == ["Start", "Commit"], doc.log
    assert len(ALERTS) == 1 and "could not be created" in ALERTS[0], ALERTS


SCENARIOS = [scenario_1, scenario_2, scenario_3, scenario_4]


def main():
    install_stubs()
    mod = imp.load_source("dee_text_to_lines_under_test", MODULE)
    only = os.environ.get("DEE_TTL_ONLY")
    ran = 0
    for i, sc in enumerate(SCENARIOS, 1):
        if only and str(i) != only:
            continue
        del ALERTS[:]
        run_on_thread(lambda: sc(mod), 4096)
        print("PASS  %d  %s" % (i, sc.__doc__.strip()))
        ran += 1
    print("%d scenario(s) passed" % ran)


main()
