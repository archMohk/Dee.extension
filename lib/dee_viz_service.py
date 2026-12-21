# -*- coding: utf-8 -*-
"""
dee_viz_service
DeeViz: open one Revit 3D view in a separate real-time window, with view
styles and full control of the sun.

The geometry comes from dee_3d_export_service (the same reader Dee3D
uses). What this module adds is everything that makes the window match
Revit - the view's camera, its section box, the project's location and
true north, the view's solar study - and it opens the result as its own
window. The renderer is lib/deeviz_viewer.html.

The model is only read. There is no Transaction anywhere in DeeViz. The
page is written to the Windows temp folder and old ones are removed.

--------------------------------------------------------------------
NEEDS LIVE-REVIT VERIFICATION (written without Revit access)
--------------------------------------------------------------------
  1. SunAndShadowSettings.GetFrameTime / StartDateAndTime being UTC, which
     read_sun() assumes. Only used when the view has a solar study; the
     window shows the time, and it can be changed there.
  2. ProjectLocation.GetProjectPosition east/north values giving the true
     north direction of the model axes (read_site).
  3. View3D.GetOrientation() for the starting camera, and GetSectionBox()
     with its Transform for the cut.
"""
import datetime
import math
import os
import tempfile
import time
import traceback

from Autodesk.Revit.DB import (
    BuiltInCategory, FilteredElementCollector, Level, View3D, XYZ,
)

import dee_3d_export_service as core

FEET_TO_M = core.FEET_TO_M

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deeviz_viewer.html")
SETTINGS_NAME = "deeviz"
DEFAULTS = {"quality": 0, "include_links": True}

# (label, ViewDetailLevel, triangulation level, triangle ceiling)
QUALITY = [
    ("Normal - opens fastest", "Medium", 0.35, 2500000),
    ("Fine - smoother curves", "Fine", 0.75, 5000000),
    ("Draft - very large models", "Coarse", 0.12, 1500000),
]

_NEVER_SHOWN = ("OST_Rooms", "OST_MEPSpaces", "OST_Areas", "OST_HVAC_Zones")
_TERRAIN = ("OST_Topography", "OST_Toposolid")
_MAX_CAMERAS = 60
_KEEP_DAYS = 2


# ==========================================================================
# pure helpers - no Revit API, directly unit-testable
# ==========================================================================
def axes_from_shared(origin, along_x, along_y):
    """Model +X and +Y written as (east, north) unit vectors, from the
    shared (east, north) of the internal origin and of a point one step
    along each axis. Measuring it this way needs no sign convention for
    Revit's project-north angle."""
    def unit(a, b):
        e, n = b[0] - a[0], b[1] - a[1]
        length = math.sqrt(e * e + n * n)
        return None if length < 1e-9 else [e / length, n / length]
    x, y = unit(origin, along_x), unit(origin, along_y)
    if x is None or y is None:
        return [1.0, 0.0], [0.0, 1.0]
    return x, y


def box_params(box_origin, bx, by, bz, box_min, box_max, scene_origin):
    """A section box in the viewer's terms: q = R p + t is the box's own
    coordinates, in metres, of a viewer point p. box_* are in feet,
    scene_origin in metres."""
    rows = [bx, by, bz]
    delta = [scene_origin[i] - box_origin[i] * FEET_TO_M for i in range(3)]
    return {
        "r": [float(c) for row in rows for c in row],
        "t": [sum(rows[a][i] * delta[i] for i in range(3)) for a in range(3)],
        "min": [v * FEET_TO_M for v in box_min],
        "max": [v * FEET_TO_M for v in box_max],
    }


def camera_entry(name, perspective, eye, forward, up, scene_origin):
    return {
        "n": name,
        "p": bool(perspective),
        "e": [eye[i] * FEET_TO_M - scene_origin[i] for i in range(3)],
        "d": [float(v) for v in forward],
        "u": [float(v) for v in up],
    }


def site_time(utc, tz_hours):
    """("YYYY-MM-DD", clock hour) at the site for a UTC datetime."""
    local = utc + datetime.timedelta(hours=tz_hours)
    return local.strftime("%Y-%m-%d"), round(local.hour + local.minute / 60.0, 4)


def default_view_index(names, username=""):
    """The view to open when the active one is not 3D: this user's own
    {3D}, then the shared {3D}, then the first in the list."""
    lowered = [(n or "").lower() for n in names]
    for wanted in (u"{{3d - {0}}}".format((username or "").lower()), u"{3d}"):
        if wanted in lowered:
            return lowered.index(wanted)
    return 0 if names else None


def browser_path(environ=None, exists=os.path.isfile):
    """Edge, else Chrome - either can show a page as a plain app window."""
    environ = os.environ if environ is None else environ
    for parts in (("Microsoft", "Edge", "Application", "msedge.exe"),
                  ("Google", "Chrome", "Application", "chrome.exe")):
        for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
            base = environ.get(var)
            if base:
                path = os.path.join(base, *parts)
                if exists(path):
                    return path
    return None


def page_name(model_name, view_name, stamp):
    base = u"{0}_{1}".format(core.sanitize_filename(model_name), core.sanitize_filename(view_name))
    # '#' and '%' would be read as URL syntax when the browser opens it
    base = base.replace("#", "_").replace("%", "_")[:90]
    return u"DeeViz_{0}_{1}.html".format(base, stamp)


def prune_old(folder, now=None, keep_days=_KEEP_DAYS):
    """Removes DeeViz's own old pages from its temp folder."""
    now = time.time() if now is None else now
    removed = 0
    if not os.path.isdir(folder):
        return removed
    for name in os.listdir(folder):
        if not (name.startswith("DeeViz_") and name.endswith(".html")):
            continue
        path = os.path.join(folder, name)
        try:
            if now - os.path.getmtime(path) > keep_days * 86400:
                os.remove(path)
                removed += 1
        except Exception:
            continue
    return removed


# ==========================================================================
# Revit reads
# ==========================================================================
def _xyz(p):
    return (p.X, p.Y, p.Z)


def _category_ids(names):
    ids = set()
    for name in names:
        member = getattr(BuiltInCategory, name, None)
        if member is not None:
            ids.add(int(member))
    return ids


def pick_view(doc, active_view, username=""):
    """The active view when it is 3D, else the default 3D view."""
    try:
        if isinstance(active_view, View3D) and not active_view.IsTemplate:
            return active_view
    except Exception:
        pass
    views = core.list_3d_views(doc)
    index = default_view_index([core.element_name(v) for v in views], username)
    return None if index is None else views[index]


def choose_categories(view, elements):
    """(category names to read, whether the view has its own terrain).
    Categories switched off in the view stay off for linked models too."""
    skip = _category_ids(_NEVER_SHOWN)
    terrain_ids = _category_ids(_TERRAIN)
    allowed, seen, terrain = set(), set(), False
    for element in elements:
        name = core._category_name(element)
        if name in seen:
            continue
        seen.add(name)
        try:
            category = element.Category
        except Exception:
            category = None
        if category is None:
            allowed.add(name)
            continue
        cid = core._eid(category.Id)
        if cid in skip:
            continue
        try:
            if view.GetCategoryHidden(category.Id):
                continue
        except Exception:
            pass
        if cid in terrain_ids:
            terrain = True
        allowed.add(name)
    return allowed, terrain


def read_site(doc):
    site = {"lat": 24.71, "lon": 46.68, "tz": 3.0, "place": u"",
            "x": [1.0, 0.0], "y": [0.0, 1.0]}
    try:
        location = doc.SiteLocation
        site["lat"] = round(math.degrees(location.Latitude), 5)
        site["lon"] = round(math.degrees(location.Longitude), 5)
        site["tz"] = float(location.TimeZone)
        site["place"] = core.to_text(location.PlaceName)
    except Exception:
        pass
    try:
        project = doc.ActiveProjectLocation

        def shared(x, y):
            position = project.GetProjectPosition(XYZ(x, y, 0))
            return (position.EastWest, position.NorthSouth)

        site["x"], site["y"] = axes_from_shared(shared(0, 0), shared(100, 0), shared(0, 100))
    except Exception:
        pass
    return site


def read_camera(view, scene_origin):
    try:
        o = view.GetOrientation()
        return camera_entry(core.to_text(core.element_name(view)), view.IsPerspective,
                            _xyz(o.EyePosition), _xyz(o.ForwardDirection),
                            _xyz(o.UpDirection), scene_origin)
    except Exception:
        return None


def read_section_box(view, scene_origin):
    try:
        if not view.IsSectionBoxActive:
            return None
        box = view.GetSectionBox()
        t = box.Transform
        return box_params(_xyz(t.Origin), _xyz(t.BasisX), _xyz(t.BasisY), _xyz(t.BasisZ),
                          _xyz(box.Min), _xyz(box.Max), scene_origin)
    except Exception:
        return None


def read_sun(view, tz_hours):
    """Date and time of the view's solar study. None for plain 'Lighting'
    sun settings, which describe a direction rather than a moment."""
    try:
        settings = view.SunAndShadowSettings
        if str(settings.SunAndShadowType) == "Lighting":
            return None
        try:
            moment = settings.GetFrameTime(settings.ActiveFrame)
        except Exception:
            moment = settings.StartDateAndTime
        if str(moment.Kind) == "Local":
            moment = moment.ToUniversalTime()
        if moment.Year < 1900:
            return None
        utc = datetime.datetime(moment.Year, moment.Month, moment.Day,
                                moment.Hour, moment.Minute, moment.Second)
        date, hour = site_time(utc, tz_hours)
        return {"date": date, "hour": hour}
    except Exception:
        return None


def read_ground(doc, scene_origin):
    """Viewer height of the level nearest to elevation zero."""
    best = None
    try:
        for level in FilteredElementCollector(doc).OfClass(Level):
            try:
                key = abs(level.Elevation)
                if best is None or key < best[0]:
                    best = (key, level.ProjectElevation)
            except Exception:
                continue
    except Exception:
        return None
    return None if best is None else best[1] * FEET_TO_M - scene_origin[2]


# ==========================================================================
# build and open
# ==========================================================================
def build(doc, view, settings, progress=None):
    """(scene, has_terrain) for the view."""
    index = max(0, min(len(QUALITY) - 1, int(settings.get("quality", 0))))
    _label, detail, lod, ceiling = QUALITY[index]
    links = bool(settings.get("include_links", True))
    elements = core.collect_view_elements(doc, view)
    if links:
        elements = elements + core.collect_link_elements(doc, view)
    categories, terrain = choose_categories(view, elements)
    scene = core.build_scene(doc, view, {
        "detail": detail,
        "lod": lod,
        "categories": categories,
        "include_links": links,
        "include_params": False,
        "include_filters": False,
        "max_triangles": ceiling,
    }, progress)
    return scene, terrain


def make_payload(doc, view, scene, terrain, model_name):
    payload = core.build_payload(doc, scene, {
        "model": model_name,
        "view": core.element_name(view),
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "mode": "material",
    })
    origin = scene.origin
    site = read_site(doc)
    cameras = []
    for other in core.list_3d_views(doc)[:_MAX_CAMERAS]:
        camera = read_camera(other, origin)
        if camera is not None:
            cameras.append(camera)
    payload["viz"] = {
        "site": site,
        "cam": read_camera(view, origin),
        "cams": cameras,
        "box": read_section_box(view, origin),
        "sun": read_sun(view, site["tz"]),
        "ground": read_ground(doc, origin),
        "groundOn": not terrain,
    }
    return payload


def output_folder():
    return os.path.join(tempfile.gettempdir(), "DeeViz")


def write_page(payload, model_name, view_name):
    folder = output_folder()
    prune_old(folder)
    stamp = datetime.datetime.now().strftime("%H%M%S")
    path = os.path.join(folder, page_name(model_name, view_name, stamp))
    core.write_html(payload, path, template_file=TEMPLATE)
    return path


def launch(path):
    """Own window in Edge/Chrome app mode; the default browser otherwise."""
    exe = browser_path()
    if exe:
        try:
            from System import Uri
            from System.Diagnostics import Process
            Process.Start(exe, '--app="{0}" --start-maximized'.format(Uri(path).AbsoluteUri))
            return "window"
        except Exception:
            pass
    os.startfile(path)
    return "browser"


def model_name_of(doc):
    try:
        return os.path.splitext(doc.Title)[0] or "Model"
    except Exception:
        return "Model"


def run_with_ui(doc, view, settings):
    """Read the view, write the page and open it, with a progress bar.
    Shared by the button and its Shift+Click options window."""
    import dee_ui
    from pyrevit import forms

    if not os.path.isfile(TEMPLATE):
        forms.alert("The DeeViz viewer file is missing:\n\n{0}".format(TEMPLATE), title="DeeViz")
        return
    path, scene = None, None
    try:
        name = model_name_of(doc)
        with dee_ui.SafeProgress(title="DeeViz - reading the model, {value} of {max_value}",
                                 cancellable=True) as bar:
            def progress(done, total, _label):
                if bar.cancelled:
                    return False
                bar.update_progress(done, total)
                return True

            scene, terrain = build(doc, view, settings, progress)
            if not scene.cancelled:
                bar.title = "DeeViz - opening the window..."
                payload = make_payload(doc, view, scene, terrain, name)
                path = write_page(payload, name, core.element_name(view))
        if path is None:
            return
        launch(path)
    except ValueError as err:
        # build_payload's own "this view shows no 3D geometry" message
        forms.alert(str(err), title="DeeViz")
        return
    except Exception as err:
        forms.alert(u"DeeViz could not open this view:\n\n{0}\n\n{1}".format(
            err, traceback.format_exc()[-900:]), title="DeeViz")
        return
    if scene.hit_budget:
        forms.alert("This view is very large, so the smallest elements were left out to keep "
                    "it fast. Hide categories you do not need, or Shift+Click DeeViz and choose "
                    "a different quality.", title="DeeViz")
