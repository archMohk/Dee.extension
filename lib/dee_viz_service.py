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

Opening DeeViz only reads the model. The window can ask for its issues and
comments to be written into it (lib/dee_viz_revit.py, over the line in
lib/dee_viz_link.py), and those already kept there are read back. The page
is written to the Windows temp folder and old ones are removed.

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
import io
import json
import math
import os
import tempfile
import time
import traceback

from Autodesk.Revit.DB import (
    BuiltInCategory, BuiltInParameter, FilteredElementCollector, Level,
    View, View3D, ViewSheet, XYZ,
)

import dee_3d_export_service as core
import dee_viz_revit as sync

FEET_TO_M = core.FEET_TO_M

TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deeviz_viewer.html")
SETTINGS_NAME = "deeviz"
DEFAULTS = {"quality": 0, "include_links": True, "include_cad": False,
            "include_data": True, "include_views": True}

# (label, ViewDetailLevel, triangulation level, triangle ceiling)
QUALITY = [
    ("Normal", "Medium", 0.35, 4000000),
    ("Fine - smoother curves", "Fine", 0.75, 6000000),
    ("Draft - very large models", "Coarse", 0.12, 4000000),
]

_NEVER_SHOWN = ("OST_Rooms", "OST_MEPSpaces", "OST_Areas", "OST_HVAC_Zones")
_TERRAIN = ("OST_Topography", "OST_Toposolid")
_MAX_CAMERAS = 60
_KEEP_DAYS = 2
_PARAM_LIMIT = 80          # per element or type
_MAX_VIEWS = 600
_MAX_SHEETS = 600
_VIEW_KINDS = {"FloorPlan": "plan", "EngineeringPlan": "plan", "CeilingPlan": "rcp",
               "Section": "section", "Elevation": "elevation", "Detail": "section",
               "ThreeD": "3d"}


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


def transform_point(origin, bx, by, bz, p):
    """A crop box's local point in model coordinates (feet)."""
    return tuple(origin[i] + bx[i] * p[0] + by[i] * p[1] + bz[i] * p[2] for i in range(3))


def view_frame(o, r, u, n, corners, lo, hi, scene_origin):
    """How the window draws a 2D view: a point p is inside it when its
    offsets from o along r and u lie in x and y, and along n (toward the
    person looking) in z. o, corners, lo and hi are in feet; the result
    is in viewer metres. x and y are None for an uncropped view, z for a
    view with no depth limits."""
    frame = {
        "o": [o[i] * FEET_TO_M - scene_origin[i] for i in range(3)],
        "r": [float(v) for v in r],
        "u": [float(v) for v in u],
        "d": [float(v) for v in n],
        "x": None,
        "y": None,
        "z": None if lo is None else [lo * FEET_TO_M, hi * FEET_TO_M],
    }
    if corners:
        for key, axis in (("x", r), ("y", u)):
            values = [sum((c[i] - o[i]) * axis[i] for i in range(3)) * FEET_TO_M for c in corners]
            frame[key] = [min(values), max(values)]
    return frame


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
            pass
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


def is_cad(element):
    """An imported or linked drawing (DWG, DXF, DGN...)."""
    return type(element).__name__ == "ImportInstance"


def choose_categories(view, elements, include_cad=False):
    """(category names to read, whether the view has its own terrain).
    Categories switched off in the view stay off for linked models too.
    Imported drawings are left out unless asked for: they are not
    building geometry, and one large DWG can use up the whole budget."""
    skip = _category_ids(_NEVER_SHOWN)
    terrain_ids = _category_ids(_TERRAIN)
    allowed, seen, terrain = set(), set(), False
    for element in elements:
        if not include_cad and is_cad(element):
            continue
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
                pass
    except Exception:
        return None
    return None if best is None else best[1] * FEET_TO_M - scene_origin[2]


def _params_of(element, scene, group):
    """[name, value, group] string-table indices; group 1 = type."""
    out = []
    try:
        parameters = element.Parameters
    except Exception:
        return out
    for p in parameters:
        if len(out) >= _PARAM_LIMIT:
            break
        try:
            value = p.AsValueString() or p.AsString()
            if value is None and str(p.StorageType) == "Integer":
                value = str(p.AsInteger())
            if not value:
                continue
            out.append([scene.strings.add(core.to_text(p.Definition.Name)),
                        scene.strings.add(core.to_text(value)), group])
        except Exception:
            pass
    return out


def element_data_reader():
    """params_reader for build_scene: an element's instance parameters
    followed by its type's. Each type is read once."""
    types = {}

    def read(element, source_doc, scene):
        out = _params_of(element, scene, 0)
        try:
            type_id = element.GetTypeId()
            key = (source_doc.PathName or source_doc.Title, core._eid(type_id))
            if key not in types:
                element_type = source_doc.GetElement(type_id)
                types[key] = [] if element_type is None else _params_of(element_type, scene, 1)
            out = out + types[key]
        except Exception:
            pass
        return out

    return read


def _plan_heights(doc, view):
    """(cut, view depth, top) of a plan view, in model feet."""
    from Autodesk.Revit.DB import PlanViewPlane
    base = view.GenLevel.ProjectElevation
    view_range = view.GetViewRange()

    def height(plane, fallback):
        try:
            level = doc.GetElement(view_range.GetLevelId(plane))
            if level is None:                      # "unlimited"
                return fallback
            return level.ProjectElevation + view_range.GetOffset(plane)
        except Exception:
            return fallback

    cut = height(PlanViewPlane.CutPlane, base + 4.0)
    return (cut, height(PlanViewPlane.ViewDepthPlane, base - 0.5),
            height(PlanViewPlane.TopClipPlane, cut + 12.0))


def _far_clip(view):
    """How deep a section or elevation looks, in feet."""
    try:
        clipping = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_FAR_CLIPPING)
        if clipping is not None and clipping.AsInteger() == 0:
            return 10000.0
        offset = view.get_Parameter(BuiltInParameter.VIEWER_BOUND_OFFSET_FAR)
        if offset is not None and offset.AsDouble() > 0:
            return offset.AsDouble()
    except Exception:
        pass
    return 10000.0


def _read_view(doc, view, kind, scene_origin):
    """One view's frame, or None for a view the preview cannot draw."""
    if kind == "3d" and view.IsPerspective:
        return None
    corners = None
    box = view.CropBox
    if box is not None and view.CropBoxActive:
        t = box.Transform
        axes = (_xyz(t.Origin), _xyz(t.BasisX), _xyz(t.BasisY), _xyz(t.BasisZ))
        corners = [transform_point(axes[0], axes[1], axes[2], axes[3], (x, y, 0.0))
                   for x in (box.Min.X, box.Max.X) for y in (box.Min.Y, box.Max.Y)]
    if kind in ("plan", "rcp"):
        cut, depth, top = _plan_heights(doc, view)
        right, up = _xyz(view.RightDirection), _xyz(view.UpDirection)
        if kind == "plan":
            frame = view_frame((0.0, 0.0, 0.0), right, up, (0.0, 0.0, 1.0), corners,
                               min(depth, cut - 0.5), cut, scene_origin)
        else:
            frame = view_frame((0.0, 0.0, 0.0), right, up, (0.0, 0.0, -1.0), corners,
                               -max(top, cut + 0.5), -cut, scene_origin)
    else:
        # a section's cut plane passes through its origin; a 3D view has no
        # depth limits of its own, only its section box
        lo, hi = (None, None) if kind == "3d" else (-_far_clip(view), 0.25)
        frame = view_frame(_xyz(view.Origin), _xyz(view.RightDirection),
                           _xyz(view.UpDirection), _xyz(view.ViewDirection), corners,
                           lo, hi, scene_origin)
        if kind == "3d":
            frame["box"] = read_section_box(view, scene_origin)
    frame["n"] = core.to_text(core.element_name(view))
    frame["k"] = kind
    return frame


def read_levels(doc, scene_origin):
    """[{n, z}]: every level and its height in viewer metres, lowest first,
    for the key plan."""
    out = []
    try:
        for level in FilteredElementCollector(doc).OfClass(Level):
            out.append({"n": core.to_text(core.element_name(level)),
                        "z": level.ProjectElevation * FEET_TO_M - scene_origin[2]})
    except Exception:
        return []
    out.sort(key=lambda entry: entry["z"])
    return out


def _indices_of(scene):
    """(host element id -> index in the page, indices of linked elements)."""
    host_name = scene.strings.add("Host model")
    host, linked = {}, []
    for index, row in enumerate(scene.els):
        if row[5] == host_name:
            host[row[4]] = index
        else:
            linked.append(index)
    return host, linked


def read_views(doc, scene, progress=None):
    """(views, {view id: index}) for the window's preview. Each view lists
    the elements Revit shows in it, so hidden categories, isolations and
    filters are honoured; linked elements are taken as visible."""
    out, index = [], {}
    try:
        views = [v for v in FilteredElementCollector(doc).OfClass(View)
                 if not v.IsTemplate and str(v.ViewType) in _VIEW_KINDS]
    except Exception:
        return out, index
    host, linked = _indices_of(scene)
    for done, view in enumerate(views):
        if len(out) >= _MAX_VIEWS:
            break
        if progress and progress(done, len(views), "views") is False:
            break
        try:
            entry = _read_view(doc, view, _VIEW_KINDS[str(view.ViewType)], scene.origin)
            if entry is None:
                continue
            ids = (FilteredElementCollector(doc, view.Id)
                   .WhereElementIsNotElementType().ToElementIds())
            shown = sorted(host[k] for k in (core._eid(i) for i in ids) if k in host)
            if not shown and not linked:
                continue                  # nothing in it that the window has
            entry["s"] = shown + linked
        except Exception:
            entry = None
        if entry is None:       # not "continue" in the except: see test_waiting_loops
            continue
        index[core._eid(view.Id)] = len(out)
        out.append(entry)
    return out, index


def sheet_mapping(view, port, frame, sheet_min, scene_origin):
    """Where the view lands on the sheet, exactly: [x, y of the frame's
    origin in metres from the sheet corner, then the sheet direction of
    the view's right and up]. None if Revit cannot say."""
    try:
        to_view = view.GetModelToProjectionTransforms()[0].GetModelToProjectionTransform()
        to_sheet = port.GetProjectionToSheetTransform()

        def place(p):
            q = to_sheet.OfPoint(to_view.OfPoint(XYZ(p[0], p[1], p[2])))
            return (q.X, q.Y)

        o = [(frame["o"][a] + scene_origin[a]) / FEET_TO_M for a in range(3)]
        at = place(o)
        right = place([o[a] + frame["r"][a] for a in range(3)])
        up = place([o[a] + frame["u"][a] for a in range(3)])
        return [(at[0] - sheet_min[0]) * FEET_TO_M, (at[1] - sheet_min[1]) * FEET_TO_M,
                right[0] - at[0], right[1] - at[1], up[0] - at[0], up[1] - at[1]]
    except Exception:
        return None


def read_sheets(doc, views, view_index, scene_origin):
    """Sheets that carry any of those views: paper size and where each
    viewport sits, in metres from the sheet's lower left corner."""
    sheets = []
    try:
        found = list(FilteredElementCollector(doc).OfClass(ViewSheet))
    except Exception:
        return sheets
    for sheet in found:
        try:
            if sheet.IsPlaceholder:
                continue
            outline = sheet.Outline
            x0, y0 = outline.Min.U, outline.Min.V
            width, height = outline.Max.U - x0, outline.Max.V - y0
            ports = []
            for port_id in sheet.GetAllViewports():
                port = doc.GetElement(port_id)
                i = view_index.get(core._eid(port.ViewId))
                if i is None:
                    continue
                box = port.GetBoxOutline()
                entry = {"v": i, "box": [
                    (box.MinimumPoint.X - x0) * FEET_TO_M, (box.MinimumPoint.Y - y0) * FEET_TO_M,
                    (box.MaximumPoint.X - x0) * FEET_TO_M, (box.MaximumPoint.Y - y0) * FEET_TO_M]}
                mapping = sheet_mapping(doc.GetElement(port.ViewId), port, views[i],
                                        (x0, y0), scene_origin)
                if mapping:
                    entry["m"] = mapping
                ports.append(entry)
            if ports and width > 0 and height > 0:
                sheets.append({"n": core.to_text(sheet.SheetNumber),
                               "t": core.to_text(core.element_name(sheet)),
                               "w": width * FEET_TO_M, "h": height * FEET_TO_M, "vp": ports})
        except Exception:
            pass
    sheets.sort(key=lambda s: s["n"])
    return sheets[:_MAX_SHEETS]


# ==========================================================================
# build and open
# ==========================================================================
def build(doc, view, settings, progress=None):
    """(scene, has_terrain, imported drawings left out) for the view."""
    index = max(0, min(len(QUALITY) - 1, int(settings.get("quality", 0))))
    _label, detail, lod, ceiling = QUALITY[index]
    links = bool(settings.get("include_links", True))
    elements = core.collect_view_elements(doc, view)
    if links:
        elements = elements + core.collect_link_elements(doc, view)
    include_cad = bool(settings.get("include_cad", False))
    categories, terrain = choose_categories(view, elements, include_cad)
    left_out = 0 if include_cad else sum(1 for e in elements if is_cad(e))
    scene = core.build_scene(doc, view, {
        "detail": detail,
        "lod": lod,
        "categories": categories,
        "include_links": links,
        "include_params": bool(settings.get("include_data", True)),
        "params_reader": element_data_reader(),
        "include_filters": False,
        "material_names": True,
        "max_triangles": ceiling,
    }, progress)
    return scene, terrain, left_out


def read_ifc_guids(doc, scene):
    """The IFC GlobalId of each element of this model ('' for linked ones),
    so that a BCF file can name elements for other tools."""
    out = [u""] * len(scene.els)
    try:
        from Autodesk.Revit.DB import ExportUtils
        host, _linked = _indices_of(scene)
        for number, index in host.items():
            try:
                element_id = sync._element_id(number)
                out[index] = sync.ifc_guid(ExportUtils.GetExportId(doc, element_id))
            except Exception:
                pass
    except Exception:
        pass
    return out


# ---- "Match Revit": what the 3D view in Revit shows now ------------------

def pick_open_view(active, open_views, named, is_own):
    """The Revit 3D view to copy: the one being worked in; else, among those
    open in tabs, the one DeeViz was opened from, then one DeeViz did not
    make itself. None when no 3D view is open."""
    if active is not None:
        return active
    same = [v for v in open_views if core.to_text(core.element_name(v)) == named]
    others = [v for v in open_views if not is_own(v)]
    for found in (same, others, open_views):
        if found:
            return found[0]
    return None


def frame_of(low, high, forward, up, scene_origin):
    """What a parallel view's tab shows, from its two zoom corners (feet):
    the middle in the window's coordinates, the width and height in metres."""
    right = (forward[1] * up[2] - forward[2] * up[1],
             forward[2] * up[0] - forward[0] * up[2],
             forward[0] * up[1] - forward[1] * up[0])
    span = [high[i] - low[i] for i in range(3)]
    width = abs(sum(span[i] * right[i] for i in range(3))) * FEET_TO_M
    height = abs(sum(span[i] * up[i] for i in range(3))) * FEET_TO_M
    if not (width > 0 and height > 0):
        return None
    middle = [(low[i] + high[i]) / 2.0 * FEET_TO_M - scene_origin[i] for i in range(3)]
    return {"c": middle, "w": width, "h": height}


def lens_of(across, up, distance):
    """The tangents of half the lens angle, from the size of the picture at
    a distance from the eye."""
    if not (across > 0 and up > 0 and distance > 0):
        return None
    return {"x": across / 2.0 / distance, "y": up / 2.0 / distance}


_LENS_CLASS = []


def _lens_class():
    if not _LENS_CLASS:
        from Autodesk.Revit.DB import IExportContext, RenderNodeAction

        class Lens(IExportContext):
            """Takes a view's camera and skips the model. Nothing here may
            raise: Revit is the caller."""
            tangents = None

            def OnViewBegin(self, node):
                try:
                    camera = node.GetCameraInfo()
                    self.tangents = lens_of(camera.HorizontalExtent, camera.VerticalExtent,
                                            camera.TargetDistance)
                except Exception:
                    pass
                return RenderNodeAction.Skip

            def Start(self):
                return True

            def IsCanceled(self):
                return False

            def Finish(self):
                pass

            def OnElementBegin(self, element_id):
                return RenderNodeAction.Skip

            def OnInstanceBegin(self, node):
                return RenderNodeAction.Skip

            def OnLinkBegin(self, node):
                return RenderNodeAction.Skip

            def OnFaceBegin(self, node):
                return RenderNodeAction.Skip

            def OnViewEnd(self, element_id):
                pass

            def OnElementEnd(self, element_id):
                pass

            def OnInstanceEnd(self, node):
                pass

            def OnLinkEnd(self, node):
                pass

            def OnFaceEnd(self, node):
                pass

            def OnRPC(self, node):
                pass

            def OnLight(self, node):
                pass

            def OnMaterial(self, node):
                pass

            def OnPolymesh(self, node):
                pass

        _LENS_CLASS.append(Lens)
    return _LENS_CLASS[0]


def read_lens(doc, view):
    """A perspective view's lens, or None. Revit tells it only to an exporter."""
    try:
        from Autodesk.Revit.DB import CustomExporter
        context = _lens_class()()
        exporter = CustomExporter(doc, context)
        exporter.IncludeGeometricObjects = False
        exporter.ShouldStopOnError = False
        exporter.Export(view)
        return context.tangents
    except Exception:
        return None


def filter_test(doc, view):
    """f(element id) -> True when a filter switched off in the view takes the
    element; None when no filter is switched off."""
    rules = []
    try:
        for filter_id in view.GetFilters():
            if not view.GetFilterVisibility(filter_id):
                rule = doc.GetElement(filter_id)
                if hasattr(rule, "GetElementFilter"):
                    rules.append((set(core._eid(c) for c in rule.GetCategories()),
                                  rule.GetElementFilter(), None))
                else:
                    rules.append((None, None, set(core._eid(i) for i in rule.GetElementIds())))
    except Exception:
        return None
    if not rules:
        return None

    def taken(element_id):
        element = doc.GetElement(element_id)
        category = None if element.Category is None else core._eid(element.Category.Id)
        for categories, element_filter, ids in rules:
            if ids is not None:
                if core._eid(element_id) in ids:
                    return True
            elif category in categories and (element_filter is None
                                             or element_filter.PassesFilter(doc, element_id)):
                return True
        return False

    return taken


def shown_ids(doc, view):
    """The ids of what a view shows, its temporary hide/isolate and its
    switched-off filters counted in."""
    from Autodesk.Revit.DB import TemporaryViewMode
    temporary = view.IsTemporaryHideIsolateActive()
    filtered = filter_test(doc, view)
    out = []
    collector = FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType()
    for element_id in collector.ToElementIds():
        if temporary and not view.IsElementVisibleInTemporaryViewMode(
                TemporaryViewMode.TemporaryHideIsolate, element_id):
            pass
        elif filtered is None or not filtered(element_id):
            out.append(core._eid(element_id))
    return out


def shown_links(doc, view):
    """{source name: ids shown, or None for the whole link} for the links a
    view shows, named as the export names them."""
    from Autodesk.Revit.DB import RevitLinkInstance
    out, taken = {}, [u"Host model"]
    for name, _link_doc, _xf in core.collect_link_sources(doc, view):
        label = core.unique_label(name, taken)
        taken.append(label)
        out[core.to_text(label)] = None
    try:
        # Revit 2024 and later also say which of a link's elements show
        for instance in FilteredElementCollector(doc, view.Id).OfClass(RevitLinkInstance):
            label = core.to_text(core.element_name(instance))
            if label in out:
                seen = FilteredElementCollector(doc, view.Id, instance.Id)
                ids = seen.WhereElementIsNotElementType().ToElementIds()
                out[label] = [core._eid(i) for i in ids] or None
    except Exception:
        pass
    return out


def made_by_deeviz(doc, view):
    try:
        if core.to_text(core.element_name(view)).startswith(sync.SEND_VIEW):
            return True
        return core.to_text(core.element_name(doc.GetElement(view.GetTypeId()))).startswith(u"3Dee ")
    except Exception:
        return False


def three_d_tabs(doc, uidoc):
    """[(view, its tab)] for the model's 3D views open in Revit."""
    out = []
    for tab in uidoc.GetOpenUIViews():
        view = doc.GetElement(tab.ViewId)
        if isinstance(view, View3D) and not view.IsTemplate:
            out.append((view, tab))
    return out


def match_view(uiapp, doc, name, scene_origin):
    """What the model's 3D view in Revit shows now, in the window's terms:
    camera, zoom or lens, section box and what is visible. Reads only."""
    from Autodesk.Revit.UI import UIDocument
    import dee_viz_link
    origin = [float(v) for v in scene_origin or (0.0, 0.0, 0.0)]
    uidoc = uiapp.ActiveUIDocument
    active = None
    if uidoc is not None and dee_viz_link.doc_key(uidoc.Document) == dee_viz_link.doc_key(doc):
        # not ActiveView: that can be the Project Browser
        active = uidoc.ActiveGraphicalView
    else:
        uidoc = UIDocument(doc)
    tabs = three_d_tabs(doc, uidoc)
    if not (isinstance(active, View3D) and not active.IsTemplate):
        active = None
    view = pick_open_view(active, [v for v, _tab in tabs], name, lambda v: made_by_deeviz(doc, v))
    if view is None:
        closed = [v for v in core.list_3d_views(doc)
                  if core.to_text(core.element_name(v)) == name]
        if not closed:
            raise ValueError("Open the 3D view you want in Revit, then press Match Revit again.")
        view = closed[0]
    camera = read_camera(view, origin)
    if camera is None:
        raise ValueError("Revit did not give this view's camera.")
    frame = lens = None
    if camera["p"]:
        lens = read_lens(doc, view)
    else:
        for other, tab in tabs:
            if other.Id == view.Id:
                corners = tab.GetZoomCorners()
                orientation = view.GetOrientation()
                frame = frame_of(_xyz(corners[0]), _xyz(corners[1]),
                                 _xyz(orientation.ForwardDirection),
                                 _xyz(orientation.UpDirection), origin)
    return {"cam": camera, "frame": frame, "lens": lens,
            "box": read_section_box(view, origin),
            "ids": shown_ids(doc, view), "links": shown_links(doc, view)}


def make_payload(doc, view, scene, terrain, model_name, cad_left_out=0,
                 settings=None, progress=None):
    payload = core.build_payload(doc, scene, {
        "model": model_name,
        "view": core.element_name(view),
        "date": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "mode": "material",
        "local_quant": True,
    })
    origin = scene.origin
    views, sheets = [], []
    if (settings or DEFAULTS).get("include_views", True):
        views, view_index = read_views(doc, scene, progress)
        sheets = read_sheets(doc, views, view_index, origin)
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
        "levels": read_levels(doc, origin),
        "views": views,
        "sheets": sheets,
        "cad": cad_left_out,
        "user": revit_user(doc),
        # what was taken off every position, so that viewpoints can be given
        # back to other tools in the model's own coordinates (metres)
        "origin": list(scene.origin or (0.0, 0.0, 0.0)),
        "ifc": read_ifc_guids(doc, scene),
        # issues and comments kept in the model, in its own coordinates
        "revit": sync.read_items(doc),
    }
    return payload


def revit_user(doc):
    """The name new comments are signed with."""
    try:
        return u"{0}".format(doc.Application.Username)
    except Exception:
        return u""


def output_folder():
    return os.path.join(tempfile.gettempdir(), "DeeViz")


LINK_SLOT = u"/*LINK*/null/*END-LINK*/"


def linked_template(template, link):
    """The viewer's text with this Revit session's address in its slot."""
    if not link:
        return template
    blob = core._ascii_script_safe(json.dumps(link, ensure_ascii=False))
    return template.replace(LINK_SLOT, u"/*LINK*/{0}/*END-LINK*/".format(blob))


def write_page(payload, model_name, view_name, link=None):
    folder = output_folder()
    prune_old(folder)
    stamp = datetime.datetime.now().strftime("%H%M%S")
    path = os.path.join(folder, page_name(model_name, view_name, stamp))
    with io.open(TEMPLATE, "r", encoding="utf-8") as source:
        template = source.read()
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8", newline="") as target:
        target.write(core.render_html(payload, linked_template(template, link)))
    return path


def revit_link(doc):
    """The window's line back to this Revit, or None: without it DeeViz
    still opens, and offers files instead."""
    try:
        import dee_viz_link
        return dee_viz_link.start_for(doc)
    except Exception:
        return None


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

            scene, terrain, cad = build(doc, view, settings, progress)
            if not scene.cancelled:
                bar.title = "DeeViz - reading views and sheets, {value} of {max_value}"
                payload = make_payload(doc, view, scene, terrain, name, cad, settings, progress)
                path = write_page(payload, name, core.element_name(view), revit_link(doc))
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
        forms.alert("This view is very large: DeeViz took {0:,} elements and left the smallest "
                    "ones out.\n\nHide categories you do not need in this view, or Shift+Click "
                    "DeeViz and choose Draft.".format(len(scene.els)), title="DeeViz")
