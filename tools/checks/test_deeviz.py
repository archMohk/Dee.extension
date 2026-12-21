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
              "CategoryType", "RevitLinkInstance", "StorageType", "Level", "XYZ"):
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

# ---- the viewer takes a payload -------------------------------------------
template = read(viz.TEMPLATE)
page = core.render_html({"viz": {"site": {"place": u"\u0627\u0644\u0631\u064a\u0627\u0636"}}}, template)
check("template has one payload slot and stays ASCII-safe for data",
      "__DEE3D_PAYLOAD__" not in page and u"\u0627\u0644\u0631" not in page)
check("template has no external references",
      not re.search(r"""(src|href)\s*=\s*["']https?:""", template))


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
          and store[viz.SETTINGS_NAME] == {"quality": 2, "include_links": True})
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
