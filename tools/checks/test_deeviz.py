# -*- coding: utf-8 -*-
"""DeeViz outside Revit: the pure helpers, the viewer template, the sun
position maths (needs node, CPython only) and the Shift+Click options
window (IronPython only).

    python tools/checks/test_deeviz.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_deeviz.py

Set DEE_SHOT to a .png path to also get a picture of the options window.
"""
import datetime
import io
import json
import math
import os
import re
import shutil
import sys
import tempfile
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIB = os.path.join(ROOT, "lib")
BUTTON = os.path.join(ROOT, "DeePack.tab", "ViewsDatums.panel", "DeeViz.pushbutton")
IRONPYTHON = sys.platform == "cli"

# ---- stand-ins for Revit --------------------------------------------------
db = types.ModuleType("Autodesk.Revit.DB")
for _name in ("FilteredElementCollector", "View3D", "ViewDetailLevel", "Options",
              "GeometryInstance", "Solid", "Mesh", "Element", "BuiltInParameter",
              "CategoryType", "RevitLinkInstance", "StorageType", "Level", "XYZ", "View", "ViewSheet"):
    setattr(db, _name, type(str(_name), (object,), {}))


class _BuiltInCategory(object):
    OST_Rooms = -2000160
    OST_MEPSpaces = -2003600
    OST_Areas = -2003200
    OST_HVAC_Zones = -2008107
    OST_Topography = -2001340
    OST_Toposolid = -2001341


db.BuiltInCategory = _BuiltInCategory
sys.modules.update({"Autodesk": types.ModuleType("Autodesk"),
                    "Autodesk.Revit": types.ModuleType("Autodesk.Revit"),
                    "Autodesk.Revit.DB": db})
sys.path.insert(0, LIB)

import dee_3d_export_service as core
import dee_viz_service as viz

FAILED = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        FAILED.append(name)


def close(a, b, tolerance=1e-6):
    return len(a) == len(b) and all(abs(p - q) <= tolerance for p, q in zip(a, b))


def read(path):
    with io.open(path, encoding="utf-8") as handle:
        return handle.read()


# ---- every new Python file compiles in this interpreter -------------------
for path in (os.path.join(LIB, "dee_viz_service.py"),
             os.path.join(BUTTON, "script.py"),
             os.path.join(BUTTON, "config.py")):
    source = re.sub(r"^#.*coding.*\n", "\n", read(path))
    try:
        compile(source, path, "exec")
        check("compiles " + os.path.basename(path), True)
    except SyntaxError as err:
        check("compiles {0}: {1}".format(os.path.basename(path), err), False)

# ---- true north -----------------------------------------------------------
x, y = viz.axes_from_shared((0, 0), (100, 0), (0, 100))
check("axes: model aligned with north", close(x, [1, 0]) and close(y, [0, 1]))
x, y = viz.axes_from_shared((500, 900), (500, 1000), (400, 900))
check("axes: quarter turn, offset origin", close(x, [0, 1]) and close(y, [-1, 0]))
c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
x, y = viz.axes_from_shared((0, 0), (100 * c, 100 * s), (-100 * s, 100 * c))
check("axes: 30 degrees stays unit and square",
      close(x, [c, s]) and close(y, [-s, c]))
x, y = viz.axes_from_shared((0, 0), (0, 0), (0, 0))
check("axes: degenerate input falls back", close(x, [1, 0]) and close(y, [0, 1]))


# ---- section box and camera -----------------------------------------------
def to_box(params, p):
    r, t = params["r"], params["t"]
    return [sum(r[row * 3 + i] * p[i] for i in range(3)) + t[row] for row in range(3)]


origin = (100.0, 200.0, 3.0)              # scene origin, metres
corner = (10.0, 20.0, 5.0)                # box origin, feet
bx, by, bz = (0, 1, 0), (-1, 0, 0), (0, 0, 1)
params = viz.box_params(corner, bx, by, bz, (0, 0, 0), (10, 10, 10), origin)
local = (2.0, 3.0, 4.0)                   # feet, in the box's own axes
world = [corner[i] + local[0] * bx[i] + local[1] * by[i] + local[2] * bz[i] for i in range(3)]
point = [world[i] * 0.3048 - origin[i] for i in range(3)]
check("section box: rotated box round trip",
      close(to_box(params, point), [v * 0.3048 for v in local]))
check("section box: extents in metres", close(params["max"], [3.048] * 3))

camera = viz.camera_entry("A", 1, (10, 0, 0), (0, 1, 0), (0, 0, 1), (1.0, 0.0, 0.0))
check("camera: eye in viewer metres",
      close(camera["e"], [2.048, 0, 0]) and camera["p"] is True and camera["n"] == "A")

# ---- time, views, browser, files ------------------------------------------
check("site time crosses midnight",
      viz.site_time(datetime.datetime(2026, 6, 21, 22, 30), 3) == ("2026-06-22", 1.5))
check("site time west of Greenwich",
      viz.site_time(datetime.datetime(2026, 1, 1, 2, 0), -5) == ("2025-12-31", 21.0))

names = ["Lobby", "{3D}", "{3D - sara}"]
check("view: own 3D first", viz.default_view_index(names, "Sara") == 2)
check("view: then shared 3D", viz.default_view_index(names, "omar") == 1)
check("view: then the first", viz.default_view_index(["Lobby"], "omar") == 0)
check("view: none", viz.default_view_index([], "omar") is None)

env = {"ProgramFiles(x86)": "P86", "ProgramFiles": "P"}
edge = os.path.join("P86", "Microsoft", "Edge", "Application", "msedge.exe")
chrome = os.path.join("P", "Google", "Chrome", "Application", "chrome.exe")
check("browser: Edge preferred", viz.browser_path(env, lambda p: True) == edge)
check("browser: Chrome next", viz.browser_path(env, lambda p: p == chrome) == chrome)
check("browser: neither", viz.browser_path(env, lambda p: False) is None)

name = viz.page_name(u"Tower #2 100%", u"{3D}: test/1", "101500")
check("page name is safe for a file and a URL",
      name.startswith("DeeViz_") and name.endswith("_101500.html")
      and not set(name) & set('#%:/\\?*"<>|'))

folder = tempfile.mkdtemp(prefix="dee_viz_test_")
try:
    long_ago = time.time() - 10 * 86400
    for entry in ("DeeViz_old.html", "DeeViz_new.html", "other.html"):
        path = os.path.join(folder, entry)
        with open(path, "w") as handle:
            handle.write("x")
        if entry != "DeeViz_new.html":
            os.utime(path, (long_ago, long_ago))
    check("prune removes only DeeViz's old pages",
          viz.prune_old(folder) == 1
          and sorted(os.listdir(folder)) == ["DeeViz_new.html", "other.html"])
finally:
    shutil.rmtree(folder, ignore_errors=True)


# ---- which categories are read --------------------------------------------
class _Id(object):
    def __init__(self, value):
        self.Value = value


class _Category(object):
    def __init__(self, name, value):
        self.Name, self.Id = name, _Id(value)


class _Element(object):
    def __init__(self, category):
        self.Category = category


class _View(object):
    def GetCategoryHidden(self, category_id):
        return category_id.Value == 5


elements = [_Element(_Category("Walls", 1)), _Element(_Category("Furniture", 5)),
            _Element(_Category("Rooms", _BuiltInCategory.OST_Rooms)),
            _Element(_Category("Toposolid", _BuiltInCategory.OST_Toposolid)),
            _Element(None)]
allowed, terrain = viz.choose_categories(_View(), elements)
check("categories: rooms and hidden ones left out",
      "Walls" in allowed and "Furniture" not in allowed and "Rooms" not in allowed)
check("categories: terrain noticed, uncategorised kept",
      terrain and core.NO_CATEGORY in allowed)

class ImportInstance(_Element):
    pass


drawing = ImportInstance(_Category("plan.dwg", 7))
allowed = viz.choose_categories(_View(), elements + [drawing])[0]
check("categories: imported drawings left out", "plan.dwg" not in allowed and viz.is_cad(drawing))
allowed = viz.choose_categories(_View(), elements + [drawing], True)[0]
check("categories: imported drawings on request", "plan.dwg" in allowed)


# ---- precise positions: each element measured in its own box ---------------
def precision():
    scene = core.Scene()
    scene.origin = (0.0, 0.0, 0.0)
    # a small slab, and something a kilometre away that stretches the model
    for index, tri in enumerate(([0.0, 0.0, 3.0, 4.0, 0.0, 3.0, 4.0, 2.0, 3.0005],
                                 [-1200.0, 0.0, 0.0, -1199.0, 0.0, 0.0, -1199.0, 1.0, 0.0])):
        scene.els.append([0, 0, 0, 0, index, 0])
        scene.ebox.extend([min(tri[a::3]) for a in range(3)] + [max(tri[a::3]) for a in range(3)])
        scene.parts_opaque.append([index, 0, index, 1])
        scene.f_opaque.extend(tri)
    scene.tri_opaque = 2
    scene.book = core.ColorBook(None, core.COLOR_BY_MATERIAL)
    values = core.quantise_by_element(scene)
    worst = 0.0
    for i, value in enumerate(values):
        element, axis = i // 9, i % 3
        lo, hi = scene.ebox[element * 6 + axis], scene.ebox[element * 6 + 3 + axis]
        worst = max(worst, abs(lo + value * (hi - lo) / 65535.0 - scene.f_opaque[i]))
    check("precision: well under a millimetre on a 1.2 km model", worst < 0.0002)

    class Doc(object):
        pass

    payload = core.build_payload(Doc(), scene, {"local_quant": True})
    check("precision: the boxes travel with the positions", "ebf" in payload)
    check("precision: Dee3D pages are unchanged", "ebf" not in core.build_payload(Doc(), scene, {}))


precision()


# ---- materials the viewer changes one at a time ----------------------------
def material_names():
    grey = (120, 120, 120, 255)
    plain = core.ColorBook(None, core.COLOR_BY_MATERIAL)
    check("materials: Dee3D still merges equal colours",
          plain.intern(grey, u"Concrete") == plain.intern(grey, u"Steel"))
    named = core.ColorBook(None, core.COLOR_BY_MATERIAL, named=True)
    first, second = named.intern(grey, u"Concrete"), named.intern(grey, u"Steel")
    check("materials: same colour, two materials kept apart",
          first != second and named.intern(grey, u"Concrete") == first
          and named.names == [u"Concrete", u"Steel"])

    class Doc(object):
        pass

    scene = core.Scene()                              # one triangle is enough
    scene.origin, scene.book, scene.tri_opaque = (0.0, 0.0, 0.0), named, 1
    scene.els.append([0, 0, 0, 0, 1, 0])
    scene.ebox.extend([0.0, 0.0, 0.0, 1.0, 1.0, 0.0])
    scene.parts_opaque.append([0, first, 0, 1])
    scene.f_opaque.extend([0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0])
    check("materials: names travel with the colours",
          core.build_payload(Doc(), scene, {}).get("mats") == [u"Concrete", u"Steel"])
    scene.book = plain
    check("materials: Dee3D pages carry no names",
          "mats" not in core.build_payload(Doc(), scene, {}))


material_names()


class _UserDoc(object):
    Application = type("App", (object,), {"Username": u"sara"})()


check("comments are signed with the Revit user",
      viz.revit_user(_UserDoc()) == u"sara" and viz.revit_user(object()) == u"")


# ---- how a 2D view frames the model -----------------------------------------
FT = viz.FEET_TO_M
frame = viz.view_frame((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0),
                       [(0.0, 0.0, 0.0), (10.0, 20.0, 0.0)], 8.0, 12.0, (1.0, 2.0, 0.0))
check("view frame: plan origin, crop and cut range",
      close(frame["o"], [-1.0, -2.0, 0.0]) and close(frame["x"], [0.0, 10 * FT])
      and close(frame["y"], [0.0, 20 * FT]) and close(frame["z"], [8 * FT, 12 * FT]))
frame = viz.view_frame((0.0, 30.0, 0.0), (1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0),
                       None, -50.0, 0.25, (0.0, 0.0, 0.0))
check("view frame: uncropped section keeps its depth only",
      frame["x"] is None and frame["y"] is None and close(frame["z"], [-50 * FT, 0.25 * FT]))
check("crop box corner in model space",
      close(viz.transform_point((1, 2, 3), (0, 1, 0), (-1, 0, 0), (0, 0, 1), (5, 7, 0)), [-6, 7, 3]))

# ---- reading views, sheets and parameters, against stand-ins --------------
# The readers skip whatever Revit refuses, so a slip in them would only show
# up as an empty list. These run them end to end.
class _P(object):
    """a point, a vector or a paper coordinate"""
    def __init__(self, x=0.0, y=0.0, z=0.0):
        self.X, self.Y, self.Z, self.U, self.V = x, y, z, x, y


class _Box(object):
    def __init__(self, low, high, transform=None):
        self.Min, self.Max, self.Transform = low, high, transform
        self.MinimumPoint, self.MaximumPoint = low, high


class _Frame(object):
    Origin, BasisX, BasisY, BasisZ = _P(), _P(1), _P(0, 1), _P(0, 0, 1)


class _Map(object):
    """model to view to sheet: a plain scale and shift"""
    def __init__(self, scale, dx=0.0, dy=0.0):
        self.k, self.dx, self.dy = scale, dx, dy

    def OfPoint(self, p):
        return _P(p.X * self.k + self.dx, p.Y * self.k + self.dy, p.Z * self.k)


class _Region(object):
    def GetModelToProjectionTransform(self):
        return _Map(1.0)


class _Range(object):
    offsets = {"cut": 4.0, "depth": 0.0, "top": 8.0}

    def GetLevelId(self, plane):
        return _Id(99) if plane != "top" else _Id(-1)

    def GetOffset(self, plane):
        return self.offsets[plane]


class _FakeView(object):
    CropBox = _Box(_P(0, 0, -20), _P(10, 6, 0), _Frame())
    CropBoxActive, IsTemplate, IsPerspective, IsSectionBoxActive = True, False, False, False
    Origin, RightDirection, UpDirection = _P(), _P(1), _P(0, 1)
    ViewDirection = _P(0, 0, 1)

    def __init__(self, number, kind, name, **extra):
        self.Id, self.ViewType, self.Name = _Id(number), kind, name
        self.__dict__.update(extra)

    def GetViewRange(self):
        return _Range()

    @property
    def GenLevel(self):
        return type("Level", (object,), {"ProjectElevation": 10.0})()

    def get_Parameter(self, which):
        value = 0 if which == "clipping" else 30.0
        return type("Param", (object,), {"AsInteger": lambda s: 2, "AsDouble": lambda s: value})()

    def GetModelToProjectionTransforms(self):
        return [_Region()]


class _Port(object):
    def __init__(self, view_id):
        self.ViewId = _Id(view_id)

    def GetBoxOutline(self):
        return _Box(_P(1.0, 1.0), _P(3.0, 2.0))

    def GetProjectionToSheetTransform(self):
        return _Map(0.01, 2.0, 1.5)


class _Sheet(object):
    IsPlaceholder, SheetNumber, Name = False, "A1", "Ground"
    Outline = _Box(_P(0.5, 0.5), _P(3.5, 2.5))

    def GetAllViewports(self):
        return [21, 22]


model_views = [
    _FakeView(1, "FloorPlan", "Level 1"),
    _FakeView(2, "Section", "A-A"),
    _FakeView(3, "ThreeD", "Axo", CropBoxActive=False),
    _FakeView(4, "ThreeD", "Camera", IsPerspective=True),
    _FakeView(5, "FloorPlan", "Template", IsTemplate=True),
    _FakeView(6, "Legend", "Legend"),
    _FakeView(7, "FloorPlan", "Empty"),
]
visible = {1: [100, 101, 999], 2: [101], 3: [100], 4: [100], 7: [999]}


class _Collector(object):
    def __init__(self, doc, view_id=None):
        self.view_id = view_id

    def OfClass(self, kind):
        if kind is db.Level:
            return [type("L", (object,), {"Name": n, "ProjectElevation": z})()
                    for n, z in (("Roof", 30.0), ("Ground", 0.0))]
        return model_views if kind is db.View else [_Sheet()]

    def WhereElementIsNotElementType(self):
        return self

    def ToElementIds(self):
        return [_Id(i) for i in visible.get(self.view_id.Value, [])]


class _Doc(object):
    def GetElement(self, element_id):
        if element_id == 21:
            return _Port(1)
        if element_id == 22:
            return _Port(6)                      # a legend: not a view we draw
        if isinstance(element_id, _Id):
            if element_id.Value == 99:
                return type("Level", (object,), {"ProjectElevation": 10.0})()
            for view in model_views:
                if view.Id.Value == element_id.Value:
                    return view
        return None


viz.FilteredElementCollector = _Collector
viz.View, viz.ViewSheet, viz.XYZ, viz.Level = db.View, db.ViewSheet, _P, db.Level
viz.BuiltInParameter = type("BIP", (object,), {"VIEWER_BOUND_FAR_CLIPPING": "clipping",
                                               "VIEWER_BOUND_OFFSET_FAR": "offset"})
db.PlanViewPlane = type("Planes", (object,), {"CutPlane": "cut", "ViewDepthPlane": "depth",
                                              "TopClipPlane": "top"})

scene = core.Scene()
scene.origin = (0.0, 0.0, 0.0)
host = scene.strings.add("Host model")
linked_from = scene.strings.add("Link.rvt")
for element_id, source in ((100, host), (101, host), (500, linked_from)):
    scene.els.append([0, 0, 0, 0, element_id, source])
views, view_index = viz.read_views(_Doc(), scene)
by_name = dict((v["n"], v) for v in views)
check("views: plans, sections and parallel 3D views only",
      sorted(by_name) == ["A-A", "Axo", "Empty", "Level 1"])
check("views: what each one shows, links included",
      by_name["Level 1"]["s"] == [0, 1, 2] and by_name["A-A"]["s"] == [1, 2])
check("views: plan cut and depth from the view range",
      close(by_name["Level 1"]["z"], [10 * FT, 14 * FT]))
check("views: section looks from its origin to the far clip",
      close(by_name["A-A"]["z"], [-30 * FT, 0.25 * FT]))
check("views: 3D view has no depth limits and no crop",
      by_name["Axo"]["z"] is None and by_name["Axo"]["x"] is None and by_name["Axo"]["box"] is None)

levels = viz.read_levels(_Doc(), (0.0, 0.0, 1.0))
check("levels: lowest first, in viewer metres",
      [l["n"] for l in levels] == ["Ground", "Roof"] and close([l["z"] for l in levels], [-1.0, 30 * FT - 1.0]))

sheets = viz.read_sheets(_Doc(), views, view_index, scene.origin)
check("sheets: viewports of drawable views, measured from the paper corner",
      len(sheets) == 1 and len(sheets[0]["vp"]) == 1 and sheets[0]["n"] == "A1"
      and close(sheets[0]["vp"][0]["box"], [0.5 * FT, 0.5 * FT, 2.5 * FT, 1.5 * FT])
      and close([sheets[0]["w"], sheets[0]["h"]], [3 * FT, 2 * FT]))
check("sheets: exact view-to-paper mapping",
      close(sheets[0]["vp"][0]["m"], [1.5 * FT, 1.0 * FT, 0.01, 0.0, 0.0, 0.01]))


class _Param(object):
    StorageType = "String"

    def __init__(self, name, value):
        self.Definition = type("Definition", (object,), {"Name": name})()
        self.value = value

    def AsValueString(self):
        return None

    def AsString(self):
        return self.value


class _Typed(object):
    Parameters = [_Param("Mark", "M1"), _Param("Empty", None)]

    def GetTypeId(self):
        return _Id(7)


class _TypeDoc(object):
    PathName, Title, reads = "", "model", 0

    def GetElement(self, element_id):
        _TypeDoc.reads += 1
        return type("Type", (object,), {"Parameters": [_Param("Fire Rating", "60")]})()


reader, scene, source = viz.element_data_reader(), core.Scene(), _TypeDoc()
rows = reader(_Typed(), source, scene)
reader(_Typed(), source, scene)
check("parameters: own then type, empty ones skipped, each type read once",
      [r[2] for r in rows] == [0, 1] and _TypeDoc.reads == 1)


# ---- the viewer takes a payload -------------------------------------------
template = read(viz.TEMPLATE)
page = core.render_html({"viz": {"site": {"place": u"\u0627\u0644\u0631\u064a\u0627\u0636"}}}, template)
check("template has one payload slot and stays ASCII-safe for data",
      "__DEE3D_PAYLOAD__" not in page and u"\u0627\u0644\u0631" not in page)
check("template has no external references",
      not re.search(r"""(src|href)\s*=\s*["']https?:""", template))


check("viewer has its tool buttons",
      all('id="{0}"'.format(i) in template for i in
          ("b_proj", "t_measure", "t_section", "t_clash", "t_issue", "t_mat", "t_param", "t_note",
           "t_preset", "t_acc", "b_capture", "r_export", "b_all", "f_all")))

rail = re.findall(r'<button[^>]*\sdata-tab="(\w+)"', template)
check("layout: five rail sections, and every panel section belongs to one",
      rail == ["view", "sun", "tools", "issues", "more"]
      and len(re.findall(r"<section\b", template)) == len(re.findall(r'<section[^>]*\sdata-tab="', template))
      and set(re.findall(r'<section[^>]*\sdata-tab="(\w+)"', template)) <= set(rail))
check("layout: every tool stands on the rail itself, one under the other",
      re.findall(r'<button[^>]*\sdata-tool="(\w+)"', template)
      == ["measure", "section", "clash", "mat", "param", "note", "preset", "acc"]
      and "#rail .pc,#rail hr{display:none}" in template and "#rail .tabtools{display:none}" in template)
check("layout: made for phones too",
      "viewport-fit=cover" in template and "@media (max-width:700px)" in template)

check("two placements of one link stay two sources",
      core.unique_label(u"STR.rvt", [u"Host model"]) == u"STR.rvt"
      and core.unique_label(u"STR.rvt", [u"STR.rvt", u"STR.rvt (2)"]) == u"STR.rvt (3)")

# "Export > HTML file" writes this page again with the work done in it, into
# one marked slot of its own script
code = re.findall(r"<script>([\s\S]*?)</script>", template)
check("viewer has one script and one slot for shared work",
      len(code) == 1 and code[0].count("/*SAVED*/null/*END-SAVED*/") == 1
      and "</script" not in code[0] and "<!--" not in code[0])
linked = viz.linked_template(template, {"port": 1234, "token": u"sesame", "doc": u"C:\\a </script> \u0646.rvt"})
check("viewer has one slot for the line to Revit, and filling it cannot end the script",
      code[0].count("/*LINK*/null/*END-LINK*/") == 1 and "sesame" in linked
      and len(re.findall(r"<script>([\s\S]*?)</script>", linked)) == 1 and linked.count("</script") == 1
      and viz.linked_template(template, None) == template)


# ---- Match Revit: which view, and what it shows ----------------------------
class _Eid(object):
    def __init__(self, value):
        self.Value = value

    def __eq__(self, other):
        return getattr(other, "Value", None) == self.Value

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return self.Value


class _Xyz(object):
    def __init__(self, x, y, z):
        self.X, self.Y, self.Z = float(x), float(y), float(z)


class _Named(object):
    def __init__(self, name, **more):
        self.Name = name
        self.__dict__.update(more)


class _Tab(object):
    def __init__(self, view, low, high):
        self.ViewId, self.corners = view.Id, [_Xyz(*low), _Xyz(*high)]

    def GetZoomCorners(self):
        return self.corners


class _Live(db.View3D):
    """A 3D view looking north, level."""

    def __init__(self, number, name, temporary=(), filters=()):
        self.Id, self.Name, self.number = _Eid(number), name, number
        self.IsTemplate = self.IsPerspective = self.IsSectionBoxActive = False
        self.temporary, self.filters = set(temporary), list(filters)

    def GetOrientation(self):
        return _Named("", EyePosition=_Xyz(0, -100, 0), ForwardDirection=_Xyz(0, 1, 0),
                      UpDirection=_Xyz(0, 0, 1))

    def GetTypeId(self):
        return _Eid(900 if self.number != 3 else 901)

    def IsTemporaryHideIsolateActive(self):
        return bool(self.temporary)

    def IsElementVisibleInTemporaryViewMode(self, _mode, element_id):
        return element_id.Value not in self.temporary

    def GetFilters(self):
        return self.filters

    def GetFilterVisibility(self, _filter_id):
        return False


class _Rule(object):
    def GetCategories(self):
        return [_Eid(-2000011)]

    def GetElementFilter(self):
        return _Named("", PassesFilter=lambda _doc, element_id: element_id.Value == 12)


own = _Live(3, "Issue 001")
shared, mine, clip = _Live(1, "{3D}"), _Live(2, "{3D - sara}"), _Live(4, "Lobby")
made = lambda v: v is own
check("match: the view being worked in wins", viz.pick_open_view(clip, [shared, mine], "{3D - sara}", made) is clip)
check("match: else the one DeeViz came from", viz.pick_open_view(None, [shared, mine], "{3D - sara}", made) is mine)
check("match: else one DeeViz did not make", viz.pick_open_view(None, [own, shared], "gone", made) is shared)
check("match: else whatever 3D view is open", viz.pick_open_view(None, [own], "gone", made) is own)
check("match: no 3D view open", viz.pick_open_view(None, [], "gone", made) is None)

frame = viz.frame_of((0, 0, 0), (10, 0, 6), (0, 1, 0), (0, 0, 1), (1.0, 0.0, 0.0))
check("match: what a tab shows, in metres",
      close([frame["w"], frame["h"]] + frame["c"], [3.048, 1.8288, 0.524, 0.0, 0.9144]))
check("match: a tab with no size gives no zoom",
      viz.frame_of((0, 0, 0), (0, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0)) is None)
lens = viz.lens_of(0.094, 0.07, 0.1)
check("match: lens from the picture at a distance", close([lens["x"], lens["y"]], [0.47, 0.35]))
check("match: no lens from nothing", viz.lens_of(1.0, 1.0, 0.0) is None)


def _match_checks():
    elements = dict((n, _Named("e", Category=_Named("c", Id=_Eid(c))))
                    for n, c in ((10, -2000011), (11, -2000023), (12, -2000011), (13, -2000011)))
    elements.update({1: shared, 3: own, 50: _Rule(), 900: _Named("3D View"), 901: _Named("3Dee Issue View")})
    link = _Named("Structure.rvt : 1", Id=_Eid(70))
    seen = {(1, None): [10, 11, 12, 13], (1, 70): [501, 502]}

    class Collector(object):
        def __init__(self, _doc, view_id, link_id=None):
            self.key = (view_id.Value, None if link_id is None else link_id.Value)

        def OfClass(self, _kind):
            return [link]

        def WhereElementIsNotElementType(self):
            return self

        def ToElementIds(self):
            return [_Eid(n) for n in seen[self.key]]

    doc = _Named("model", PathName=u"C:/tower.rvt", Title=u"tower",
                 GetElement=lambda element_id: elements.get(element_id.Value))
    shared.temporary, shared.filters = set([13]), [_Eid(50)]
    tabs = [_Tab(own, (0, 0, 0), (1, 0, 1)), _Tab(shared, (0, 0, 0), (10, 0, 6))]
    plan = _Named("Level 01", IsTemplate=False)
    uidoc = _Named("", Document=doc, ActiveGraphicalView=plan, GetOpenUIViews=lambda: tabs)
    uiapp = _Named("", ActiveUIDocument=uidoc)

    ui = types.ModuleType("Autodesk.Revit.UI")
    ui.UIDocument = lambda _doc: uidoc
    before = (viz.FilteredElementCollector, viz.core.collect_link_sources, viz.core.list_3d_views)
    sys.modules["Autodesk.Revit.UI"] = ui
    db.TemporaryViewMode = _Named("", TemporaryHideIsolate=1)
    viz.FilteredElementCollector = Collector
    viz.core.collect_link_sources = lambda _doc, _view: [(u"Structure.rvt : 1", None, None),
                                                          (u"Nested", None, None)]
    viz.core.list_3d_views = lambda _doc: [shared, own]
    try:
        got = viz.match_view(uiapp, doc, u"{3D}", [1.0, 0.0, 0.0])
        check("match: a plan being worked in gives way to the open 3D view", got["cam"]["n"] == u"{3D}")
        check("match: the camera, in the window's coordinates",
              close(got["cam"]["e"], [-1.0, -30.48, 0.0]) and got["cam"]["p"] is False)
        check("match: the zoom of its tab", close([got["frame"]["w"]], [3.048]) and got["lens"] is None)
        check("match: temporary hide and switched-off filters count as hidden", got["ids"] == [10, 11])
        check("match: a link's own elements where Revit says, else the whole link",
              got["links"] == {u"Structure.rvt : 1": [501, 502], u"Nested": None})
        check("match: no section box, none sent", got["box"] is None)

        del tabs[:]
        got = viz.match_view(uiapp, doc, u"{3D}", None)
        check("match: the view DeeViz came from, even closed, without a zoom",
              got["cam"]["n"] == u"{3D}" and got["frame"] is None)
        try:
            viz.match_view(uiapp, doc, u"no such view", None)
            said = u""
        except ValueError as error:
            said = u"{0}".format(error)
        check("match: with no 3D view it says to open one", u"Open the 3D view" in said)
    finally:
        viz.FilteredElementCollector, viz.core.collect_link_sources, viz.core.list_3d_views = before
        del sys.modules["Autodesk.Revit.UI"]
        del db.TemporaryViewMode


_match_checks()

# ---- Send to Revit: the other way round ------------------------------------
import dee_viz_revit as sync

sent = viz.box_params((10.0, 20.0, 5.0), (0, 1, 0), (-1, 0, 0), (0, 0, 1), (0, 0, 0), (10, 8, 6), origin)
axes, zero, low, high = sync.section_of(sent, origin)
check("send: Revit's own turned box comes back as it was",
      close(sum((list(a) for a in axes), []), [0, 1, 0, -1, 0, 0, 0, 0, 1])
      and close(zero, [10.0, 20.0, 5.0]) and close(low + high, [0, 0, 0, 10, 8, 6]))
axes, zero, low, high = sync.section_of({"lo": [0.3048, 0, 0], "hi": [3.048, 0.6096, 0]}, [3.048, 0, 0])
check("send: cuts go as one box, never a flat one",
      close(zero, [10.0, 0, 0]) and close(low, [1.0, 0, 0]) and close(high, [10.0, 2.0, 0.1]))
low, high = sync.zoom_corners({"c": [0.524, 0.0, 0.9144], "x": 1.524, "y": 0.9144},
                              (0, 1, 0), (0, 0, 1), [1.0, 0.0, 0.0])
back = viz.frame_of(low, high, (0, 1, 0), (0, 0, 1), [1.0, 0.0, 0.0])
check("send: the zoom read back is the zoom sent",
      close([back["w"], back["h"]] + back["c"], [3.048, 1.8288, 0.524, 0.0, 0.9144]))
lower, upper = sync.crop_of({"x": 0.5, "y": 0.25, "dy": -0.1}, 0.1)
check("send: the lens at Revit's distance, moved by two-point",
      close(list(lower) + list(upper), [-0.05, -0.035, 0.05, 0.015]))


def _send_checks():
    class Eid(_Eid):
        def __init__(self, value):
            _Eid.__init__(self, int(value))

    class Box(object):
        pass

    class Transaction(object):
        done = []

        def __init__(self, _doc, name):
            self.name, self.state = name, None

        def Start(self):
            self.state = "started"

        def Commit(self):
            self.state = "Committed"
            Transaction.done.append(self.name)
            return self.state

        def RollBack(self):
            self.state = "RolledBack"

        def HasStarted(self):
            return self.state is not None

        def HasEnded(self):
            return self.state != "started"

    class View(_Live):
        IsLocked = False

        def SetOrientation(self, way):
            self.way = way

        def SetSectionBox(self, box):
            self.box, self.IsSectionBoxActive = box, True

        def DisableTemporaryViewMode(self, _mode):
            self.temporary = set()

        def HideElementsTemporary(self, ids):
            self.hidden = sorted(i.Value for i in ids)

        def ToggleToPerspective(self):
            self.IsPerspective = True

        def ToggleToIsometric(self):
            self.IsPerspective = False

    def thing(number, **more):
        return _Named("e", Id=Eid(number), CanBeHidden=lambda _view: True, **more)

    elements = {10: thing(10), 11: thing(11), 12: thing(12), 13: thing(13),
                14: thing(14, CurtainGrid=_Named("g", GetPanelIds=lambda: [Eid(13)],
                                                 GetMullionIds=lambda: []))}
    link = _Named("Structure.rvt : 1", Id=Eid(70), CanBeHidden=lambda _view: True)
    user = View(1, "{3D}")
    locked = View(5, "Locked")
    locked.IsLocked = True
    views, made, tabs, zoomed = [user, locked], [], [], []

    def make(perspective):
        view = View(80, "3D View 1")
        view.IsPerspective = perspective
        views.append(view)
        made.append(view)
        return view

    class Collector(object):
        def __init__(self, _doc, view_id=None):
            self.view_id, self.kind = view_id, None

        def OfClass(self, kind):
            if kind is db.RevitLinkInstance:
                return [link]
            if kind is db.ViewFamilyType:
                return [_Named("3D View", ViewFamily=1, Id=Eid(900))]
            return list(views)

        def WhereElementIsNotElementType(self):
            return self

        def ToElementIds(self):
            return [Eid(n) for n in (10, 11, 13, 14, 70)]        # 12 is not on screen

    def tab_of(view):
        return _Named("t", ViewId=view.Id, ZoomToFit=lambda: zoomed.append("fit"),
                      ZoomAndCenterRectangle=lambda a, b: zoomed.append((a, b)))

    by_id = lambda element_id: ([v for v in views if v.Id == element_id]
                                + [elements.get(element_id.Value)])[0]
    doc = _Named("model", PathName=u"C:/tower.rvt", Title=u"tower", IsReadOnly=False,
                 GetElement=by_id, Regenerate=lambda: None)

    class UiDoc(object):
        Document = doc

        def __init__(self):
            self.ActiveGraphicalView = _Named("Level 01", IsTemplate=False)
            self.shown = None

        def GetOpenUIViews(self):
            return [tab_of(v) for v in tabs]

        def RefreshActiveView(self):
            pass

        def _show(self, view):
            self.shown = view
            if view not in tabs:          # Revit opens a tab only once
                tabs.append(view)

        ActiveView = property(lambda self: self.shown, _show)

    uidoc = UiDoc()
    uiapp = _Named("", ActiveUIDocument=uidoc)
    stubs = {"BoundingBoxXYZ": Box, "ElementId": Eid, "Transaction": Transaction, "XYZ": _Xyz,
             "Transform": _Named("t", Identity=Box()), "ViewOrientation3D": lambda *a: a,
             "TemporaryViewMode": _Named("", TemporaryHideIsolate=1), "ViewFamily": _Named("f", ThreeDimensional=1),
             "ViewFamilyType": type("ViewFamilyType", (object,), {}), "FilteredElementCollector": Collector,
             "Element": _Named("e", Name=_Named("n", GetValue=lambda x: x.Name))}
    had = dict((name, getattr(db, name, None)) for name in stubs)
    for name, value in stubs.items():
        setattr(db, name, value)
    db.View3D.CreateIsometric = staticmethod(lambda _doc, _type: make(False))
    db.View3D.CreatePerspective = staticmethod(lambda _doc, _type: make(True))
    if not IRONPYTHON:
        system, generic = types.ModuleType("System"), types.ModuleType("System.Collections.Generic")
        system.Int64 = int
        generic.List = type("Lists", (object,), {"__getitem__": lambda self, kind: list})()
        sys.modules.update({"System": system, "System.Collections": types.ModuleType("System.Collections"),
                            "System.Collections.Generic": generic})
    before = viz.core.list_3d_views
    viz.core.list_3d_views = lambda _doc: list(views)
    try:
        tabs.append(user)
        data = {"persp": False, "name": u"{3D}", "origin": [1.0, 0.0, 0.0],
                "cam": {"eye": [2.048, -3.0, 4.0], "yaw": math.pi / 2, "pitch": 0.0},
                "frame": {"c": [0, 0, 0], "x": 2.0, "y": 1.0},
                "hide": [10, 12, 14, 999], "links": [u"Structure.rvt : 1", u"Nested"],
                "box": {"lo": [0, 0, 0], "hi": [1, 1, 1]}}
        got = sync.send_view(uiapp, doc, data)
        eye, up, forward = user.way
        check("send: the open 3D view is turned, in one step",
              got["view"] == u"{3D}" and got["own"] is False and Transaction.done == ["DeeViz: send view"]
              and not made and uidoc.shown is user)
        check("send: the eye back in the model's coordinates",
              close([eye.X, eye.Y, eye.Z], [10.0, -3.0 / 0.3048, 4.0 / 0.3048])
              and close([forward.X, forward.Y, forward.Z, up.Z], [0, 1, 0, 1]))
        check("send: what is on screen there is hidden, curtain panels and links with it",
              user.hidden == [10, 13, 14, 70] and got["partial"] is True)
        check("send: the box and the zoom", user.IsSectionBoxActive and close([user.box.Max.X, user.box.Transform.Origin.X], [1 / 0.3048, 1 / 0.3048])
              and len(zoomed) == 1 and close([zoomed[0][1].X - zoomed[0][0].X], [4.0 / 0.3048]))

        data.update({"persp": True, "lens": {"x": 0.5, "y": 0.25}, "box": None, "hide": [], "links": []})
        user.hidden, user.way = None, None
        user.CropBox = None
        del tabs[:]
        tabs.append(user)
        crop = _Named("c", Transform="t", Min=_Xyz(-1, -1, -50), Max=_Xyz(1, 1, -1))
        View.CropBox = crop
        del user.CropBox
        got = sync.send_view(uiapp, doc, data)
        view = made[0]
        check("send: a perspective never turns your flat view: DeeViz gets its own",
              got["view"] == sync.SEND_VIEW and got["own"] is True and view.IsPerspective
              and user.way is None and not user.IsPerspective and uidoc.shown is view)
        check("send: its lens, and no box", close([view.CropBox.Max.X, view.CropBox.Max.Y], [0.05, 0.025])
              and view.IsSectionBoxActive is False and zoomed[-1] == "fit")

        data["persp"] = False
        uidoc.ActiveGraphicalView = view
        sync.send_view(uiapp, doc, data)
        check("send: DeeViz's own view does change kind",
              len(made) == 1 and view.IsPerspective is False and user.way is None)

        uiapp.ActiveUIDocument = None
        try:
            sync.send_view(uiapp, doc, data)
            said = u""
        except ValueError as error:
            said = u"{0}".format(error)
        check("send: the model has to be the active one", u"active one" in said)
    finally:
        viz.core.list_3d_views = before
        for name, value in had.items():
            if value is None:
                delattr(db, name)
            else:
                setattr(db, name, value)
        del db.View3D.CreateIsometric, db.View3D.CreatePerspective
        if not IRONPYTHON:
            for name in ("System", "System.Collections", "System.Collections.Generic"):
                del sys.modules[name]


_send_checks()

def press_button():
    """script.py and config.py as pyRevit runs them, up to the reading of the
    model. Testing the functions one by one missed that the button itself had
    stopped working."""
    alerts, opened = [], []
    fakes = dict((name, types.ModuleType(name)) for name in
                 ("pyrevit", "pyrevit.forms", "dee_branding", "deew_settings", "dee_telemetry"))
    fakes["pyrevit"].forms = fakes["pyrevit.forms"]
    fakes["pyrevit.forms"].alert = lambda message, **kwargs: alerts.append(message)
    fakes["dee_branding"].DeeBrandedWindow = object
    fakes["deew_settings"].load = lambda key, default=None: default
    fakes["dee_telemetry"].check_access = lambda tool: None

    class Shown(db.View3D):
        IsTemplate, Name = False, u"{3D}"

    active, default = Shown(), Shown()

    def revit(view):
        doc = _Named("tower", IsFamilyDocument=False)
        return _Named("", ActiveUIDocument=_Named("", Document=doc, ActiveView=view),
                      Application=_Named("", Username=u"sara"))

    class Window(object):
        def __init__(self, _xaml, _views, current):
            self.chosen, self.settings, self.wants_import = current, {}, False

        def ShowDialog(self):
            pass

    had = dict((name, sys.modules.get(name)) for name in fakes)
    real = viz.run_with_ui, viz.core.list_3d_views, viz.core.element_name
    sys.modules.update(fakes)
    viz.run_with_ui = lambda doc, view, settings: opened.append(view)
    viz.core.list_3d_views = lambda doc: [default]
    viz.core.element_name = lambda view: view.Name

    def press(script, view):
        path = os.path.join(BUTTON, script)
        source = re.sub(r"^#.*coding.*\n", "\n", read(path))
        scope = {"__file__": path, "__name__": script[:-3], "__revit__": _Named("", ActiveUIDocument=None)}
        try:
            if script == "config.py":
                # loaded with no project, then pressed with the real window stood in for
                exec(compile(source, path, "exec"), scope)
                scope.update({"__revit__": revit(view), "DeeVizOptions": Window})
                scope["main"]()
            else:
                scope["__revit__"] = revit(view)
                exec(compile(source, path, "exec"), scope)
        except Exception as error:
            print("      {0}: {1}".format(script, error))
        return opened.pop() if opened else None

    try:
        check("press: DeeViz opens the 3D view in front", press("script.py", active) is active)
        check("press: from a plan it opens the default 3D view", press("script.py", object()) is default)
        check("press: Shift+Click opens too", press("config.py", active) is active)
    finally:
        viz.run_with_ui, viz.core.list_3d_views, viz.core.element_name = real
        for name, module in had.items():
            if module is None:
                del sys.modules[name]
            else:
                sys.modules[name] = module


press_button()

def script_errors():
    """what node says about the viewer's scripts; empty when they parse"""
    import subprocess
    handle, path = tempfile.mkstemp(suffix=".js")
    os.close(handle)
    try:
        with io.open(path, "w", encoding="utf-8") as target:
            target.write(u"\n".join(re.findall(r"<script>([\s\S]*?)</script>", page)))
        run = subprocess.Popen(["node", "--check", path], stderr=subprocess.PIPE)
        said = run.communicate()[1]
        return said if run.returncode else b""
    finally:
        os.remove(path)


if not IRONPYTHON and shutil.which("node"):
    check("viewer scripts parse", not script_errors())


def run_node(script):
    import subprocess
    handle, path = tempfile.mkstemp(suffix=".js")
    os.close(handle)
    try:
        with io.open(path, "w", encoding="utf-8") as target:
            target.write(script)
        return subprocess.check_output(["node", path]).decode("utf-8")
    finally:
        os.remove(path)


def function_source(name):
    return re.search(r"^function %s\([\s\S]*?^}" % name, template, re.M).group(0)


def shared_page():
    """export twice over, with text that could end a script or a comment"""
    awkward = u"</script><!-- /*END-SAVED*/ $& \u2028 end"
    linked = viz.linked_template(template, {"port": 1, "token": u"sesame-token", "doc": u"d"})
    script = (u"var SHELL = { html:'<html><body></body></html>', code:{ textContent:"
              + json.dumps(re.findall(r"<script>([\s\S]*?)</script>", linked)[0]) + u" } };\n"
              + u"function sharedData(){ return { text:" + json.dumps(awkward) + u" }; }\n"
              + function_source("sharedPage") + u"""
var out = [];
for (var turn = 0; turn < 2; turn++){
  var page = sharedPage(), found = page.match(/<script>([\\s\\S]*?)<\\/script>/g);
  var code = found[0].slice(8, -9);
  new Function(code.replace('__DEE3D_PAYLOAD__', '{}'));
  var slot = code.match(/var SAVED = \\/\\*SAVED\\*\\/([\\s\\S]*?)\\/\\*END-SAVED\\*\\/;/)[1];
  out.push({ scripts:found.length, text:JSON.parse(slot).text, size:page.length,
             line:page.indexOf('sesame-token') >= 0 });
  SHELL.code.textContent = code;
}
console.log(JSON.stringify(out));
""")
    first, second = json.loads(run_node(script))
    check("shared page: the work goes in once and survives a second export",
          first == second and first["scripts"] == 1 and first["text"] == awkward)
    check("shared page: the line to this PC's Revit is left out", not first["line"])


def bcf_zip():
    """the archive behind the BCF export opens in another zip reader"""
    import base64
    import zipfile
    table = re.search(r"var CRC_TABLE = \(function\(\)\{[\s\S]*?\}\)\(\);", template).group(0)
    script = (table + u"\n" + function_source("crc32") + u"\n" + function_source("zipStore") + u"""
var enc = new TextEncoder();
zipStore([['bcf.version', enc.encode('<a/>')], ['1/markup.bcf', enc.encode('<b>\\u0646</b>')]])
  .arrayBuffer().then(function(a){ console.log(Buffer.from(a).toString('base64')); });
""")
    archive = zipfile.ZipFile(io.BytesIO(base64.b64decode(run_node(script).strip())))
    check("BCF: a zip that other tools can open",
          archive.testzip() is None and archive.namelist() == ["bcf.version", "1/markup.bcf"]
          and archive.read("1/markup.bcf").decode("utf-8") == u"<b>\u0646</b>")


def one_function(name):
    """a whole function of the viewer, whether written on one line or many"""
    first = re.search(r"^function %s\(.*$" % name, template, re.M).group(0).rstrip()
    if first.endswith(u"}") and first.count(u"{") == first.count(u"}"):
        return first
    return function_source(name)


def sections_and_revit():
    """section boxes, cuts, and what Revit is told"""
    names = ("v3add", "v3sub", "v3mul", "isPoint3", "shiftOf", "validSection", "sectionHere", "refreshClip",
             "sectionClipped", "sectionBounds", "v3dot", "v3len", "v3norm", "v3cross", "facePlane", "planePoints", "planeBox",
             "planeOutline", "gone", "sentMap", "noteGone", "removal", "forget", "toModel", "fromModel",
             "sectionShifted", "cameraToModel", "cameraFromModel", "regionOf", "revitIssue", "numberNotes",
             "revitNote", "signature", "revitItems", "pendingItems", "markSent", "readFromModel", "pictureOf")
    script = u"""
var KEPT = {}, MAX_BOXES = 8, MAX_PLANES = 8, ORIGIN = [100, 200, 0];
function stored(k, d){ return k in KEPT ? JSON.parse(KEPT[k]) : d; }
function store(k, v){ KEPT[k] = JSON.stringify(v); return true; }
function modelKey(p){ return p; }
var bmin = [0,0,0], bmax = [20,10,8];
function keyIndex(){ return new Map([["Host model/1", 0]]); }
function boxOfElements(){ return { lo:[1,1,0], hi:[4,2,3] }; }
var SECTIONS = { list:[] }, CLIPNOW = { boxes:[], lo:null, hi:null, cutting:false };
var ISSUES = { list:[] }, NOTES = { list:[] };
var LINK = {}, REMOVED = [], VIZ = {};
function removeFromRevit(item){ REMOVED.push(item); }
function dropBase(){}
function validNote(n){ return !!n; }
function validIssue(i){ return !!i; }
function cleanIssue(i){ return i; }
function saveNotes(){}
function saveIssues(){}
function nextIssueNumber(){ return 99; }
/* Revit saying it did everything it was asked */
function done(items){
  var out = { views:{}, gone:[] };
  items.forEach(function(i){ if (i.deleted) out.gone.push(i.id); else out.views[i.id] = 1; });
  return out;
}
""" + u"\n".join(one_function(n) for n in names) + u"""
var out = {};
SECTIONS.list = [{ id:"a", type:"box", on:true, lo:[0,0,0], hi:[5,10,8] },
                 { id:"b", type:"box", on:true, lo:[10,0,0], hi:[15,10,3] },
                 { id:"c", type:"cut", on:true, axis:2, at:6 },
                 { id:"d", type:"cut", on:false, axis:0, at:1 }];
refreshClip();
out.clip = [sectionClipped(2,4,2), sectionClipped(7,4,2), sectionClipped(12,4,2), sectionClipped(12,4,5),
            sectionClipped(2,4,7)];
out.bounds = sectionBounds(bmin, bmax);
SECTIONS.list[2].flip = true; refreshClip();
out.flipped = [sectionClipped(2,4,2), sectionClipped(2,4,7)];

/* a wall face at x = 8 seen from +x, cut half a metre into it */
SECTIONS.list = [{ id:"f", type:"face", on:true, n:[1,0,0], p:[8,3,2], depth:0.5 }];
refreshClip();
out.face = [sectionClipped(9,1,1), sectionClipped(7.8,1,1), sectionClipped(7.4,1,1), CLIPNOW.cutting];
out.faceBounds = sectionBounds(bmin, bmax);
SECTIONS.list[0].flip = true; refreshClip();
out.faceFlipped = [sectionClipped(9,1,1), sectionClipped(7.4,1,1)];
/* a face turned 45 degrees in plan: kept is x + y <= 10 */
var r = Math.SQRT1_2;
SECTIONS.list = [{ id:"t", type:"face", on:true, n:[r,r,0], p:[5,5,0], depth:0 }];
refreshClip();
out.tilted = [sectionClipped(4,4,1), sectionClipped(6,6,1), sectionClipped(9.9,0,1), sectionClipped(0,10.1,1)];
out.ring = planeOutline([0,0,0], [20,10,8], facePlane(SECTIONS.list[0])).length;
var moved = sectionShifted(SECTIONS.list[0], [100,200,0]);
out.shifted = [moved.p, moved.n, moved.depth, validSection(moved)];
out.region = regionOf({ els:[], cam:{ sec:[{ id:"f", type:"face", on:true, n:[1,0,0], p:[8,3,2], depth:1,
                                              o:[100,200,0] }] } });

ISSUES.list = [{ id:"i1", n:1, title:"Door", desc:"", status:"Open", priority:"High", who:"", due:"", by:"A",
  at:"2026-01-01", els:["Host model/1"], p:[2,3,1], o:[100,200,0], replies:[],
  cam:{ mode:"orbit", eye:[1,1,5], yaw:0, pitch:0, dist:4, fov:55, o:[100,200,0],
        sec:[{ id:"s", type:"cut", on:true, axis:0, at:4, o:[100,200,0] }] } }];
NOTES.list = [{ id:"n1", p:[1,2,3], o:[100,200,0], text:"Sill", at:"2026-01-01", done:false, el:"" }];
var first = pendingItems();
out.first = first.map(function(i){ return [i.kind, i.n, i.p, i.cam ? i.cam.eye : null, i.box]; });
out.cut = first[0].cam.sec[0].at;
out.kinds = [pendingItems("issue").map(function(x){ return x.id; }),
             pendingItems("comment").map(function(x){ return x.id; })];
markSent(pendingItems("comment"), done(pendingItems("comment")));
out.one = pendingItems().map(function(x){ return x.id; });
markSent(first, done(first));
out.after = pendingItems().length;
/* the same model opened again, its scene now starting somewhere else */
ORIGIN = [110, 205, 0];
var i = ISSUES.list[0], n = NOTES.list[0];
i.p = [-8,-2,1]; i.o = ORIGIN.slice(); i.cam = cameraFromModel(cameraToModel(i.cam));
n.p = [-9,-3,3]; n.o = ORIGIN.slice();
out.moved = pendingItems().length;
i.title = "Door swing";
out.edited = pendingItems().map(function(x){ return x.id; });
ISSUES.list = []; forget("i1", "issue");
out.atOnce = REMOVED.map(function(x){ return [x.id, x.kind, x.deleted]; });
out.deleted = pendingItems().map(function(x){ return [x.id, !!x.deleted]; });
markSent(pendingItems(), { views:{}, gone:[] });
out.refused = pendingItems().length;
markSent(pendingItems(), done(pendingItems()));
out.done = pendingItems().length;
forget("never-sent", "comment");
out.unsent = REMOVED.length;

/* what the model holds from before: a shared view type, and a view only renamed Deleted */
KEPT = {}; NOTES.list = [];
VIZ.revit = [{ id:"c9", kind:"comment", n:3, desc:"Old", p:[111,206,1], at:"2026-01-01", mod:"2", els:[], stale:true },
             { id:"i9", kind:"issue", n:4, deleted:true, stale:true, mod:"3" },
             { id:"i8", kind:"issue", n:5, deleted:true, mod:"3" }];
readFromModel();
out.tidy = pendingItems().map(function(x){ return [x.id, !!x.deleted]; });
out.read = NOTES.list.length;
markSent(pendingItems(), done(pendingItems()));
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    check("section: boxes add up and cuts trim",
          out["clip"] == [False, True, False, True, True] and out["flipped"] == [True, False])
    check("section: a face cut removes the side it was picked from, depth counted inwards",
          out["face"] == [True, True, False, True] and out["faceFlipped"] == [False, True]
          and out["faceBounds"] == {"lo": [0, 0, 0], "hi": [7.5, 10, 8]})
    check("section: a turned face cuts on the slant",
          out["tilted"] == [False, True, False, True] and out["ring"] == 4)
    check("section: a face cut travels to the model and boxes the Revit view",
          out["shifted"][0] == [105, 205, 0] and out["shifted"][3] is True
          and out["region"] == [100, 200, 0, 107, 210, 8])
    check("section: the view is framed on what is left",
          out["bounds"] == {"lo": [0, 0, 0], "hi": [15, 10, 6]})
    check("revit: items go out in the model's own coordinates",
          out["first"][0][:4] == ["issue", 1, [102, 203, 1], [101, 201, 5]]
          and out["first"][0][4] == [100, 200, 0, 104, 210, 8] and out["cut"] == 104
          and out["first"][1][:3] == ["comment", 1, [101, 202, 3]])
    check("revit: only what changed is sent, whatever the scene's origin",
          out["after"] == 0 and out["moved"] == 0 and out["edited"] == ["i1"])
    check("revit: issues and comments are pushed apart",
          out["kinds"] == [["i1"], ["n1"]] and out["one"] == ["i1"])
    check("revit: a deletion goes to Revit at once, and is told once",
          out["atOnce"] == [["i1", "issue", True]] and out["deleted"] == [["i1", True]] and out["done"] == 0
          and out["unsent"] == 1)
    check("revit: a view Revit would not remove is tried again", out["refused"] == 1)
    check("revit: views written the old way are tidied by the next push",
          out["tidy"] == [["c9", False], ["i9", True]] and out["read"] == 1)


def plan_view():
    """the floor plan: what it cuts, what is under the pointer, how it is saved"""
    names = ("v3add", "v3sub", "v3mul", "v3dot", "v3len", "v3norm", "v3cross", "clamp", "isPoint3", "shiftOf",
             "validSection", "sectionShifted", "toModel", "fromModel", "cameraToModel", "cameraFromModel",
             "regionOf", "nearestLevel", "planCrosses", "planLevelZ", "planTop", "planFloor", "rayTriangle",
             "vert", "faceNormal", "cutUnder")
    skip = re.search(r"^var PLAN_SKIP = .*$", template, re.M).group(0)
    script = u"""
var ORIGIN = [100, 200, 10], MAX_BOXES = 8, MAX_PLANES = 8;
var bmin = [0,0,0], bmax = [20,10,8];
function keyIndex(){ return new Map(); }
var LEVELS = [{ n:"L1", z:0 }, { n:"L2", z:3.5 }, { n:"Roof", z:7 }];
var PLAN = { on:true, level:1, cut:1.2, depth:0.5, cross:null };
var els = [], vis = [], eboxF = [], elemParts = [], parts = [], pos = [];
function clipped(x, y, z){ return z > 1000; }
function cutZ(){ return planTop(); }
/* a closed box, its faces looking outwards */
function solid(x0, y0, z0, x1, y1, z1){
  var p = [];
  for (var i = 0; i < 8; i++) p.push([i & 1 ? x1 : x0, i & 2 ? y1 : y0, i & 4 ? z1 : z0]);
  var start = pos.length/9;
  [[0,2,3,1],[4,5,7,6],[0,1,5,4],[2,6,7,3],[0,4,6,2],[1,3,7,5]].forEach(function(f){
    [f[0],f[1],f[2],f[0],f[2],f[3]].forEach(function(k){ pos.push(p[k][0], p[k][1], p[k][2]); });
  });
  var part = parts.length/4;
  parts.push(els.length, 0, start, 12);
  elemParts.push([part]); eboxF.push(x0, y0, z0, x1, y1, z1); vis.push(1); els.push(1);
}
""" + skip + u"\n" + u"\n".join(one_function(n) for n in names) + u"""
var out = {};
solid(0, 0, 3.5, 10, 8, 6.5);              /* 0: a big solid through the cut */
solid(2, 2, 3.5, 2.4, 2.4, 7);             /* 1: a column inside it */
solid(12, 0, 3.5, 14, 2, 4);               /* 2: below the cut */
PLAN.cross = [1, 1, 0];
var down = [0, 0, -1], at = function(x, y){ return cutUnder([x, y, 30], down); };
out.under = [at(5, 5), at(2.2, 2.2), at(13, 1), at(11, 5)].map(function(h){ return h ? h.el : null; });
out.hit = at(5, 5).p;
out.other = [cutUnder([5,5,4], down), cutUnder([5,5,30], [0,0,1]), cutUnder([5,5,30], [0.6,0,-0.8])];
vis[1] = 0;
out.hidden = at(2.2, 2.2).el;
out.crosses = [planCrosses([3, 7], "Walls", 4.7), planCrosses([0, 3], "Walls", 4.7),
               planCrosses([5, 7], "Walls", 4.7), planCrosses([0, 7], "Topography", 4.7),
               planCrosses([0, 7], "Toposolid", 4.7), planCrosses([0, 7], "Planting", 4.7),
               planCrosses([0, 7], "Import Symbol", 4.7), planCrosses([0, 7], "site.dwg", 4.7)];
out.level = [nearestLevel(-9), nearestLevel(1.8), nearestLevel(3.4), nearestLevel(99)];
out.span = [planFloor(), planTop()];
var cam = { mode:"orbit", eye:[1,1,30], yaw:1.5708, pitch:-1.5708, dist:20, fov:55, ortho:true, o:[100,200,10],
            plan:{ z:3.5, cut:1.2, depth:0.5 } };
var there = cameraToModel(cam);
ORIGIN = [90, 190, 0];                     /* the same model, opened again */
out.kept = [there.plan, cameraFromModel(there).plan];
out.region = regionOf({ els:[], p:[5,4,4], o:[100,200,10], cam:cam });
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    check("plan: a click on the black fill picks what is cut, the smallest first",
          out["under"] == [0, 1, None, None] and out["hit"] == [5, 5, 4.7] and out["hidden"] == 0)
    check("plan: nothing is picked from under the cut, upwards or on a slant",
          out["other"] == [None, None, None])
    check("plan: only what the cut goes through is filled, never land, planting or imports",
          out["crosses"] == [True, False, False, False, False, False, False, False])
    check("plan: levels and heights", out["level"] == [0, 1, 1, 2] and close(out["span"], [3.0, 4.7]))
    check("plan: a saved view keeps its plan in the model's own coordinates",
          out["kept"][0] == {"z": 13.5, "cut": 1.2, "depth": 0.5} and out["kept"][1]["z"] == 13.5)
    check("plan: a comment made in a plan cuts its Revit view at the same heights",
          close([out["region"][2], out["region"][5]], [13.0, 14.7]))


def drawing():
    """drawing on the picture of a comment or issue"""
    names = ("v3add", "clamp", "safeImage", "mkShape", "mkDraw", "mkHit", "baseFits", "pictureOf", "isPoint3",
             "toModel", "signature", "revitNote")
    script = u"""
var ORIGIN = [0,0,0];
function cameraToModel(c){ return c; }
function regionOf(){ return null; }
""" + u"\n".join(one_function(n) for n in names) + u"""
var out = {};
var line = { t:"line", c:"#e5322d", w:0.006, a:[0.1,0.5], b:[0.9,0.5] };
var box = { t:"box", c:"#111111", w:0.006, a:[0.2,0.2], b:[0.8,0.8] };
var text = { t:"text", c:"#ffffff", f:0.05, a:[0.1,0.1], s:"Fix this" };
var dot = { t:"pen", c:"#1d6fe8", w:0.006, pts:[[0.5,0.5]] };
out.valid = [line, box, text, dot].map(mkShape);
out.invalid = [null, {}, { t:"line", c:"red", w:1, a:[0,0], b:[1,1] }, { t:"pen", c:"#000000", w:0.01, pts:[] },
               { t:"pen", c:"#000000", w:0.01, pts:[["a",0]] }, { t:"text", c:"#000000", a:[0,0], s:"x" },
               { t:"blob", c:"#000000", a:[0,0] }].map(mkShape);
function hit(shape, x, y){ return mkHit(shape, x, y, 1000, 500, 8); }
out.line = [hit(line, 500, 252), hit(line, 500, 290), hit(line, 40, 250)];
out.box = [hit(box, 200, 250), hit(box, 500, 100), hit(box, 500, 250)];
out.text = [hit(text, 150, 70), hit(text, 600, 70)];
out.dot = [hit(dot, 505, 250), hit(dot, 560, 250)];
var did = [];
var g = new Proxy({}, { get:function(t, k){ return k in t ? t[k] : function(){ did.push(k); }; },
                        set:function(t, k, v){ t[k] = v; return true; } });
[line, { t:"arrow", c:"#e5322d", w:0.006, a:[0,0], b:[1,1] }, box, text, dot].forEach(function(x){
  did = []; mkDraw(g, x, 1000, 500);
  (out.drawn = out.drawn || []).push(did.filter(function(k){ return k !== "beginPath"; }).join(" "));
});
var pic = "data:image/jpeg;base64,AA", rec = { pic:pic, over:"" };
out.base = [baseFits({}, rec), baseFits({ ink:"t1", marks:[] }, rec), baseFits({ ink:"t1" }, rec),
            baseFits({ ink:"t1", marks:[], over:"t0" }, rec), baseFits({ ink:"t1", marks:[], over:"t0" },
            { pic:pic, over:"t0" }), baseFits({}, null), baseFits({}, { pic:"javascript:1" })];
var mine = { img:pic + "BIG", thumb:pic + "T", marks:[line], ink:"t1" };
out.same = pictureOf({}, { img:pic + "T", ink:"t1" }, mine);
out.theirs = pictureOf({}, { img:pic + "NEW", ink:"t2" }, mine);
out.none = pictureOf({}, { img:"", ink:"t2" }, mine);
out.fresh = pictureOf({}, { img:pic }, null);
var note = { id:"n", p:[1,2,3], text:"a", img:pic, at:"x", cam:null };
var before = signature(revitNote(note));
note.thumb = pic + "T"; note.img = pic + "BIG"; note.ink = "t1";
var sent = revitNote(note);
out.sent = [sent.img, sent.ink];
out.pending = [before !== signature(sent), before === signature(Object.assign({}, sent, { ink:"" }))];
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    pic = u"data:image/jpeg;base64,AA"
    check("drawing: only whole shapes are taken", out["valid"] == [True] * 4 and out["invalid"] == [False] * 7)
    check("drawing: the eraser finds lines, box edges, text and dots, not empty room",
          out["line"] == [True, False, False] and out["box"] == [True, True, False]
          and out["text"] == [True, False] and out["dot"] == [True, False])
    check("drawing: each shape is drawn, the arrow with its head",
          out["drawn"] == [u"moveTo lineTo stroke", u"moveTo lineTo moveTo lineTo moveTo lineTo stroke",
                           u"rect stroke", u"strokeText fillText", u"moveTo lineTo stroke"])
    check("drawing: the clean picture is only used when the shapes are all known",
          out["base"] == [True, True, False, False, True, False, False])
    check("drawing: the same drawing back from Revit keeps our sharp, editable copy",
          out["same"]["img"] == pic + u"BIG" and len(out["same"]["marks"]) == 1
          and out["theirs"] == {"img": pic + u"NEW", "ink": u"t2"} and out["none"]["img"] == pic + u"BIG"
          and out["fresh"] == {"img": pic})
    check("drawing: Revit gets the small drawn picture and hears that it changed",
          out["sent"] == [pic + u"T", u"t1"] and out["pending"] == [True, True])
    missing = [i for i in ("planbar", "pl_level", "pl_cut", "pl_cutn", "pl_depth", "pl_depthv", "pl_down", "pl_up",
                           "pl_exit", "b_plan", "f_plan", "mk", "mk_stage", "mk_cv", "mk_tools", "mk_colours",
                           "mk_sizes", "mk_undo", "mk_redo", "mk_clear", "mk_cancel", "mk_save")
               if u'id="{0}"'.format(i) not in template]
    check("plan and drawing: their controls are on the page", not missing)


def picture_views():
    """the large drawn picture sent with a push, for Revit's drafting view"""
    names = ("mkShape", "bigPicture", "withPictures", "markSent", "signature")
    script = u"""
var KEPT = {}, NOTES = { list:[] }, ISSUES = { list:[] };
function sentMap(){ return KEPT; }
function store(k, v){ KEPT = v; }
function modelKey(p){ return p; }
var BASE = { a:{ pic:"data:image/jpeg;base64,CLEAN" }, b:{ pic:"data:image/jpeg;base64,CLEAN" } };
function findBase(id){ return Promise.resolve(BASE[id] || null); }
function baseFits(item, rec){ return !!rec; }
var drawn = [];
function mkDraw(g, x){ drawn.push(x.t); }
function node(){ return { getContext:function(){ return { drawImage:function(){} }; },
  toDataURL:function(){ return "data:image/jpeg;base64,BIG" + this.width + "x" + this.height; } }; }
function Image(){ var me = this; me.width = 480; me.height = 270;
  Object.defineProperty(me, "src", { set:function(){ setTimeout(me.onload, 0); } }); }
""" + u"\n".join(one_function(n) for n in names) + u"""
var line = { t:"line", c:"#e5322d", w:0.006, a:[0,0], b:[1,1] };
NOTES.list = [{ id:"a", ink:"t1", marks:[line], img:"small" }, { id:"plain", img:"small" },
              { id:"other", ink:"t1", img:"theirs" }];
ISSUES.list = [{ id:"b", ink:"t2", marks:[], img:"small" }, { id:"c", ink:"t3", marks:[line], img:"small" }];
var items = ["a", "plain", "other", "b", "c"].map(function(id){ return { id:id, kind:"comment" }; })
  .concat({ id:"d", deleted:true });
withPictures(items).then(function(all){
  markSent(items, { views:{ a:1, plain:2, other:3, b:4, c:5 }, unpictured:["c"] });
  console.log(JSON.stringify({ pictures:all.map(function(i){ return i.picture === undefined ? null : i.picture; }),
    untouched:items.every(function(i){ return !("picture" in i); }), drawn:drawn,
    again:items.slice(0, 5).map(function(i){ return KEPT[i.id] !== signature(i); }) }));
});
"""
    out = json.loads(run_node(script))
    check("picture views: drawn items take the large picture, an emptied drawing takes nothing",
          out["pictures"] == [u"data:image/jpeg;base64,BIG960x540", None, None, u"", u"small", None]
          and out["drawn"] == [u"line"] and out["untouched"])
    check("picture views: a refused picture is pushed again, the rest are done",
          out["again"] == [False, False, False, False, True])


def returned_page():
    """a shared page sent back: what is taken from it, and what is never run"""
    names = ("safeImage", "mkShape", "sharedFrom", "cleanPicture", "plain", "returnedItems", "joinReplies",
             "mergeReturned", "validPreset", "returnedPresets", "validNote", "signNew")
    picture = re.search(r"^var PICTURE = .*$", template, re.M).group(0)
    script = u"""
""" + picture + u"\n" + u"\n".join(one_function(n) for n in names) + u"""
var out = {}, pic = "data:image/jpeg;base64,AA";
function file(data){
  var json = JSON.stringify(data).replace(/\\x3c/g, "\\\\u003c").replace(/\\//g, "\\\\/");
  return "<html><script>var SAVED = /*SAVED*/" + json + "/*END-SAVED*/;</scr" + "ipt></html>";
}
var sent = { id:"s1", state:{ notes:[{ id:"n1", text:"x </script> /*END-SAVED*/", p:[0,0,0] }] } };
var got = sharedFrom(file(sent));
out.read = [got.state.notes[0].text, sharedFrom("<html></html>"), sharedFrom("var SAVED = /*SAVED*/{oops/*END-SAVED*/;"),
            sharedFrom(file(null))];
var clean = returnedItems([
  { id:"ok", text:"a", p:[1,2,3], img:"javascript:alert(1)", thumb:"http://x/y.png", ink:5, over:{},
    marks:[{ t:"line", c:"#000000", w:0.01, a:[0,0], b:[1,1] }, { t:"text", c:"url(x)", a:[0,0], s:"y", f:1 }] },
  { id:"__proto__ x", text:"b", p:[1,2,3] }, { id:7, text:"c", p:[1,2,3] }, { id:"no", p:[1,2,3] }, null], validNote);
out.clean = [clean.length, clean[0].img, clean[0].thumb === undefined, clean[0].marks.length, clean[0].ink === undefined,
             clean[0].over === undefined];

var mine = [{ id:"a", n:1, title:"mine", mod:"2", img:pic, replies:[{ at:"1", by:"Me", text:"one" }], acc:{ no:4 } },
            { id:"b", n:2, title:"mine newer", mod:"9", img:pic, replies:[] },
            { id:"c", n:3, title:"same", at:"1", img:pic, replies:[] }];
var theirs = [{ id:"a", n:8, title:"theirs", mod:"3", img:pic + "B", ink:"3", marks:[], replies:[{ at:"2", by:"Sara", text:"two" }] },
              { id:"b", n:2, title:"older", mod:"4", img:pic + "C", ink:"4", marks:[], replies:[] },
              { id:"c", n:3, title:"same", at:"1", img:pic, replies:[] },
              { id:"d", n:1, title:"new", at:"5", img:pic, replies:[] },
              { id:"e", n:4, title:"deleted here", at:"5" }];
var merged = mergeReturned(mine, theirs, { e:"issue" });
var by = {}; merged.list.forEach(function(x){ by[x.id] = x; });
out.counts = [merged.added.length, merged.updated.length, merged.left, merged.list.length];
out.newer = [by.a.title, by.a.n, by.a.acc.no, by.a.img === pic + "B", by.a.replies.map(function(r){ return r.text; })];
out.drawn = [by.b.title, by.b.img === pic + "C", by.b.ink];
out.numbered = by.d.n === undefined;
out.again = mergeReturned(merged.list, theirs, { e:"issue" });
out.again = [out.again.added.length, out.again.updated.length];

var mineP = [{ id:"p", name:"Set", at:"1", look:{} }, { id:"q", name:"Kept", at:"5", look:{} }];
var theirP = { id:"z9", by:"Sara", at:"2026-12-22T10:00:00Z", state:{ id:"st", look:{}, notes:[1], issues:[1], name:"Shared view" },
               presets:[{ id:"p", name:"Set", at:"2", look:{} }, { id:"q", name:"Older", at:"4", look:{} },
                        { id:"r", name:"Theirs", at:"1", look:{} }, { name:"broken" }] };
var added = returnedPresets(theirP, mineP);
out.presets = added.map(function(p){ return [p.id, p.name.split(" \\u00b7 ")[0]]; });
out.view = [added[2].notes.length, added[2].issues.length];
out.twice = returnedPresets(theirP, mineP.concat(added)).length;

var state = { notes:[{ id:"old", who:"" }, { id:"new", who:"" }], issues:[{ id:"i", by:"" }, { id:"j", by:"Ann" }] };
signNew(state, "Sara", { notes:[{ id:"old" }] });
out.signed = [state.notes.map(function(n){ return n.who; }), state.issues.map(function(i){ return i.by; })];
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    check("returned page: its data is read, a broken or unrelated file is refused",
          out["read"] == [u"x </script> /*END-SAVED*/", None, None, None])
    check("returned page: only whole items, real pictures and known shapes come in",
          out["clean"] == [1, u"", True, 1, True, True])
    check("returned page: newer words win, replies from both are kept, deleted stays deleted",
          out["counts"] == [1, 2, 1, 4] and out["newer"] == [u"theirs", 1, 4, True, [u"one", u"two"]]
          and out["numbered"])
    check("returned page: their drawing comes in even where my words are newer",
          out["drawn"] == [u"mine newer", True, u"4"])
    check("returned page: loading the same file again changes nothing",
          out["again"] == [0, 0] and out["twice"] == 0)
    check("returned page: presets are added beside mine, never over them",
          out["presets"] == [[u"p-2", u"Set (from Sara)"], [u"r", u"Theirs"], [u"view-z9", u"View from Sara"]]
          and out["view"] == [0, 0])
    check("returned page: what the sender added carries their name",
          out["signed"] == [[u"", u"Sara"], [u"Sara", u"Ann"]])


def match_camera():
    """Match Revit, the window's half: the camera and what to hide"""
    names = ("clamp", "v3add", "v3sub", "v3mul", "v3dot", "v3len", "v3norm", "v3cross",
             "revitCamera", "revitHidden")
    script = u"var RAD = Math.PI/180;\n" + u"\n".join(one_function(n) for n in names) + u"""
function cam(d, u, p){ return { d:d, u:u, p:!!p, e:[0,-50,0], n:"v" }; }
var out = {};
var top = revitCamera({ cam:cam([0,0,-1],[0,1,0]) }, 2, 55, [0,0,0]);
var turned = revitCamera({ cam:cam([0,0,-1],[1,0,0]) }, 2, 55, [0,0,0]);
var front = revitCamera({ cam:cam([0,1,0],[0,0,1]) }, 2, 55, [0,0,0]);
out.top = [top.yaw, top.pitch]; out.turned = [turned.yaw, turned.pitch]; out.front = [front.yaw, front.pitch];
out.unframed = front.eye;
var wide = revitCamera({ cam:cam([0,1,0],[0,0,1]), frame:{ c:[5,-200,3], w:40, h:10 } }, 2, 55, [1,7,1]);
out.half = Math.tan(55*RAD/2)*wide.dist;
out.line = [wide.eye[0], wide.eye[2], wide.eye[1] + wide.dist];
var tall = revitCamera({ cam:cam([0,1,0],[0,0,1]), frame:{ c:[5,-200,3], w:8, h:30 } }, 2, 55, [1,7,1]);
out.halfTall = Math.tan(55*RAD/2)*tall.dist;
var seen = { cam:cam([0,1,0],[0,0,1],true), lens:{ x:0.47, y:0.35 } };
out.fov = revitCamera(seen, 2, 55, [0,0,0]).fov;
out.narrow = revitCamera(seen, 0.8, 55, [0,0,0]).fov;
out.eye = revitCamera(seen, 2, 55, [0,0,0]).eye;
out.kept = revitCamera({ cam:cam([0,1,0],[0,0,1],true), lens:null }, 2, 55, [0,0,0]).fov;
var src = ["Host model","Host model","Str","Str","Nested","Gone","Host model"];
var ids = [10, 11, 501, 503, 7, 8, 0];
out.hidden = revitHidden({ ids:[10], links:{ Str:[501], Nested:null } }, ids.length,
                         function(i){ return src[i]; }, function(i){ return ids[i]; });
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    half = math.pi / 2
    check("match: straight down, north stays where Revit has it",
          close(out["top"], [half, -half]) and close(out["turned"], [0.0, -half]))
    check("match: a front view", close(out["front"], [half, 0.0]) and out["unframed"] is None)
    check("match: a wide view fits across, a tall one up",
          close([out["half"], out["halfTall"]], [10.0, 15.0]))
    check("match: the middle of Revit's view is the middle of ours", close(out["line"], [5.0, 3.0, 7.0]))
    check("match: the lens, opened wider in a narrow window",
          close([out["fov"], out["narrow"]], [38.6, 60.9], 0.001)
          and out["eye"] == [0, -50, 0] and out["kept"] == 55)
    check("match: hidden is what Revit does not show", out["hidden"] == [1, 3, 5])


def send_window():
    """Send to Revit, the window's half"""
    names = ("clamp", "hiddenForRevit", "viewForRevit")
    script = u"var RAD = Math.PI/180;\n" + u"\n".join(one_function(n) for n in names) + u"""
var src = ["Host model","Host model","Str","Str","Gone","Host model"];
var els = [10, 11, 501, 502, 7, 0].map(function(id){ return [0,0,0,0,id]; });
var vis = [1,0,1,0,0,0];
function sourceOf(i){ return src[i]; }
var viewRef = { w:200, h:100 }, ORIGIN = [1,2,3], DATA = { view:"{3D}" };
var cam = { eye:[5,6,7], yaw:1, pitch:-0.5 };
var lens = { shift:0, f:[0, Math.cos(-0.5), Math.sin(-0.5)] };
function basis(){ return lens; }
function orthoHalf(){ return 4; }
function target(){ return [9,9,9]; }
function visibleBounds(){ return { lo:[0,0,0], hi:[1,2,3] }; }
var S = { ortho:false, fov:90, cut:1000, sbox:false };
var CLIPNOW = { cutting:false, boxes:[], planes:[] };
var PLAN = { on:false };
var VIZ = { box:{ r:[1,0,0,0,1,0,0,0,1], t:[0,0,0], min:[0,0,0], max:[1,1,1], other:9 } };
var out = {};
var a = viewForRevit();
out.hide = a.hide; out.links = a.links; out.partial = a.partial; out.pitch = a.cam.pitch;
out.lens = [a.lens.x, a.lens.y, a.lens.dy]; out.box = a.box;
S.sbox = true; S.ortho = true;
var b = viewForRevit();
out.frame = [b.frame.x, b.frame.y].concat(b.frame.c); out.own = [Object.keys(b.box).join(), b.rough, b.persp];
CLIPNOW.boxes = [1, 2];
var c = viewForRevit();
out.cut = [c.box.lo, c.box.hi, c.rough];
S.ortho = false; lens = { shift:-0.5, f:[0,1,0] };
var d = viewForRevit();
out.two = [d.cam.pitch, d.lens.dy];
CLIPNOW.boxes = []; S.sbox = false; PLAN.on = true;          /* a plan goes with its cut */
out.plan = viewForRevit().box;
console.log(JSON.stringify(out));
"""
    out = json.loads(run_node(script))
    check("send: what is hidden, and links shown in part",
          out["hide"] == [11] and out["links"] == [u"Gone"] and out["partial"] is True)
    check("send: a lens and no box when nothing is cut",
          close([out["pitch"]] + out["lens"], [-0.5, 2.0, 1.0, 0.0]) and out["box"] is None)
    check("send: in parallel, what fills the window; Revit's box as it came",
          close(out["frame"], [8, 4, 9, 9, 9]) and out["own"] == [u"r,t,min,max", False, False])
    check("send: cuts made here go as one box", out["cut"] == [[0, 0, 0], [1, 2, 3], True])
    check("send: two-point perspective looks level with the picture moved",
          close(out["two"], [0.0, -0.5]))
    check("send: a plan goes to Revit cut at its own heights", out["plan"] == {"lo": [0, 0, 0], "hi": [1, 2, 3]})


if not IRONPYTHON and shutil.which("node"):
    send_window()
    match_camera()
    shared_page()
    bcf_zip()
    sections_and_revit()
    plan_view()
    drawing()
    picture_views()
    returned_page()


# ---- sun maths, run by node -----------------------------------------------
def sun_maths():
    import subprocess
    block = template.split("/*SUN-BEGIN*/")[1].split("/*SUN-END*/")[0]
    helpers = re.search(r"function sunVector[\s\S]*?(?=function sunAt)", template).group(0)
    script = block + "var RAD = Math.PI/180, S = {north:0}, SITE;\n" + helpers + """
var out = {};
out.equinox = sunPosition("2026-03-20", 12, 24.71, 46.68, 3);
out.june = sunPosition("2026-06-21", 12, 24.71, 46.68, 3);
out.december = sunPosition("2026-12-21", 12, 24.71, 46.68, 3);
out.morning = sunPosition("2026-03-20", 6.05, 24.71, 46.68, 3);
out.evening = sunPosition("2026-03-20", 18, 24.71, 46.68, 3);
out.south = sunPosition("2026-06-21", 12, -33.87, 151.21, 10);
out.london = daylight("2026-06-21", 51.51, -0.13, 0);
out.night = daylight("2026-12-21", 78, 15, 1);
out.day = daylight("2026-06-21", 78, 15, 1);
SITE = {x:[1,0], y:[0,1]};
out.east = sunVector(0, 90);
out.back = bearingOf(sunVector(30, 135));
SITE = {x:[0,1], y:[-1,0]};
out.turned = sunVector(0, 90);
out.turnedBack = bearingOf(sunVector(30, 135));
console.log(JSON.stringify(out));
"""
    handle, path = tempfile.mkstemp(suffix=".js")
    os.close(handle)
    try:
        with io.open(path, "w", encoding="utf-8") as target:
            target.write(script)
        return json.loads(subprocess.check_output(["node", path]).decode("utf-8"))
    finally:
        os.remove(path)


if IRONPYTHON or not shutil.which("node"):
    print("skip  sun maths (run this file with python, with node on PATH)")
else:
    sun = sun_maths()
    check("sun: equinox noon is 90 - latitude, due south",
          abs(sun["equinox"]["alt"] - 65.3) < 0.6 and abs(sun["equinox"]["az"] - 180) < 3)
    check("sun: June noon nearly overhead", abs(sun["june"]["alt"] - 88.7) < 0.6)
    check("sun: December noon low", abs(sun["december"]["alt"] - 41.85) < 0.6)
    check("sun: rises due east at the equinox",
          abs(sun["morning"]["alt"]) < 1.5 and abs(sun["morning"]["az"] - 90) < 2)
    check("sun: sets due west at the equinox",
          abs(sun["evening"]["alt"]) < 2 and abs(sun["evening"]["az"] - 270) < 2)
    check("sun: southern hemisphere noon is in the north",
          min(sun["south"]["az"], 360 - sun["south"]["az"]) < 5)
    check("sun: London midsummer day length",
          abs(sun["london"]["rise"] - 3.72) < 0.1 and abs(sun["london"]["set"] - 20.35) < 0.1)
    check("sun: polar night and midnight sun",
          sun["night"] is None and sun["day"]["set"] - sun["day"]["rise"] > 23.9)
    check("north: aligned model, east is +X",
          close(sun["east"], [1, 0, 0]) and abs(sun["back"] - 135) < 1e-6)
    check("north: model X pointing north, east is -Y",
          close(sun["turned"], [0, -1, 0]) and abs(sun["turnedBack"] - 135) < 1e-6)


# ---- Shift+Click options window -------------------------------------------
def options_window():
    import clr
    clr.AddReference("PresentationFramework")
    clr.AddReference("PresentationCore")
    clr.AddReference("WindowsBase")
    from System.IO import FileMode, FileStream
    from System.Windows.Markup import XamlReader
    from System.Windows.Media import PixelFormats
    from System.Windows.Media.Imaging import BitmapFrame, PngBitmapEncoder, RenderTargetBitmap

    xaml = os.path.join(BUTTON, "ui.xaml")
    handlers = re.findall(r'\sClick="(\w+)"', read(xaml))

    class Window(object):
        def __init__(self, xaml_file):
            text = re.sub(r'\sClick="\w+"', "", read(xaml_file))
            self.window = XamlReader.Parse(text)
            for found in re.findall(r'x:Name="(\w+)"', text):
                setattr(self, found, self.window.FindName(found))

        def Close(self):
            self.closed = True

    store, alerts = {}, []
    branding = types.ModuleType("dee_branding")
    branding.DeeBrandedWindow = Window
    settings = types.ModuleType("deew_settings")
    settings.load = lambda key, default=None: store.get(key, default)
    settings.save = lambda key, data: store.__setitem__(key, data)
    telemetry = types.ModuleType("dee_telemetry")
    telemetry.check_access = lambda tool: None
    pyrevit = types.ModuleType("pyrevit")
    pyrevit.forms = types.ModuleType("pyrevit.forms")
    pyrevit.forms.alert = lambda message, **kwargs: alerts.append(message)
    sys.modules.update({"dee_branding": branding, "deew_settings": settings,
                        "dee_telemetry": telemetry, "pyrevit": pyrevit,
                        "pyrevit.forms": pyrevit.forms})

    class Revit(object):
        ActiveUIDocument = None

    path = os.path.join(BUTTON, "config.py")
    scope = {"__file__": path, "__name__": "config", "__revit__": Revit()}
    exec(compile(re.sub(r"^#.*coding.*\n", "\n", read(path)), path, "exec"), scope)
    check("options: no project open is reported", len(alerts) == 1)

    class View(object):
        def __init__(self, title):
            self.Name, self.IsPerspective, self.Id = title, False, None

    core.view_label = lambda view: view.Name
    views = [View("Lobby"), View("{3D}")]
    store[viz.SETTINGS_NAME] = {"quality": 1, "include_links": False}
    window = scope["DeeVizOptions"](xaml, views, views[1])
    check("options: every Click has a method",
          handlers and all(hasattr(window, handler) for handler in handlers))
    check("options: current view and saved choices shown",
          window.view_cb.SelectedIndex == 1 and window.quality_cb.SelectedIndex == 1
          and window.links_cb.IsChecked is False and window.quality_cb.Items.Count == len(viz.QUALITY))
    check("options: element data on and CAD off by default",
          window.data_cb.IsChecked is True and window.cad_cb.IsChecked is False)

    shot = os.environ.get("DEE_SHOT")
    if shot:
        from System.Windows import Rect, Size
        from System.Windows.Media import Brushes, DrawingVisual, VisualBrush
        root = window.window.Content
        root.Measure(Size(480, 600))
        height = int(root.DesiredSize.Height)
        root.Arrange(Rect(0, 0, 480, height))
        root.UpdateLayout()
        visual = DrawingVisual()
        context = visual.RenderOpen()
        context.DrawRectangle(Brushes.White, None, Rect(0, 0, 480, height))
        context.DrawRectangle(VisualBrush(root), None, Rect(14, 14, 452, height - 28))
        context.Close()
        target = RenderTargetBitmap(480, height, 96, 96, PixelFormats.Pbgra32)
        target.Render(visual)
        encoder = PngBitmapEncoder()
        encoder.Frames.Add(BitmapFrame.Create(target))
        stream = FileStream(shot, FileMode.Create)
        encoder.Save(stream)
        stream.Close()

    window.view_cb.SelectedIndex = 0
    window.quality_cb.SelectedIndex = 2
    window.links_cb.IsChecked = True
    window.open_click(None, None)
    check("options: Open saves the choices and picks the view",
          window.chosen is views[0] and window.closed
          and store[viz.SETTINGS_NAME] == {"quality": 2, "include_links": True,
                                           "include_data": True, "include_views": True,
                                           "include_cad": False})
    window = scope["DeeVizOptions"](xaml, views, None)
    window.cancel_click(None, None)
    check("options: Cancel opens nothing", window.chosen is None)


if IRONPYTHON:
    options_window()
else:
    print("skip  options window (needs IronPython)")

print("")
print("{0} failed".format(len(FAILED)) if FAILED else "all passed")
if FAILED:
    raise SystemExit(1)
