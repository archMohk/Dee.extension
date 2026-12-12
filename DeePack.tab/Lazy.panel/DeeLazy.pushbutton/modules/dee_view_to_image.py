# -*- coding: utf-8 -*-
"""
DeeLazy - View to Image module
Each chosen view is exported to a PNG, previewed and cropped
(dee_view_to_image_preview), then inserted into one target view.

Revit API facts relied on (members checked in RevitAPI.dll 2024 by
reflection):
- Document.ExportImage with ExportRange.SetOfViews exports a view without
  opening it. Revit appends the view type/name to FilePath, so each view is
  exported into its own empty folder and whatever appears there is taken.
- Schedules are not exportable as images, so they are not offered.
- ImageInstance.IsValidView(view) says where an image may be placed (never a
  3D view).
- ImageInstance.GetLocation(TopLeft / TopRight) gives the placed picture's
  real width in the view, so the requested paper width is reached by a ratio
  - no assumption about the units of ImageInstance.Width in scaled views.

The export runs outside any transaction; all the pictures are then placed in
one transaction, so a single Undo removes them.
"""
import math
import os
import shutil
import tempfile

import clr

from System.Collections.Generic import List

from Autodesk.Revit.DB import (
    BoxPlacement, ElementId, ExportRange, FilteredElementCollector,
    FitDirectionType, ImageExportOptions, ImageFileType, ImageInstance,
    ImagePlacementOptions, ImageResolution, ImageType, ImageTypeOptions,
    ImageTypeSource, Transaction, View, Viewport, ViewSheet, ViewType,
    XYZ, ZoomFitType,
)

from pyrevit import forms

import dee_branding
import deew_settings
import dee_ui
from modules import dee_view_to_image_preview as preview

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "ViewToImage.xaml")
_SETTINGS = "view_to_image"
_QUALITY = [
    (u"Normal - 2000 px wide", 2000),
    (u"High - 4000 px wide", 4000),
    (u"Very high - 8000 px wide", 8000),
]
_WIDTH_MM = (10.0, 2000.0)
_GAP = 0.05           # space between pictures, as a share of their width

_NOT_PICTURES = (
    ViewType.Schedule, ViewType.ColumnSchedule, ViewType.PanelSchedule,
    ViewType.ProjectBrowser, ViewType.SystemBrowser, ViewType.Internal,
    ViewType.Undefined, ViewType.Report,
)


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------
class ViewRow(object):
    """One view in a grid. `selected` is two-way bound."""

    def __init__(self, view):
        self.view_id = view.Id
        self.selected = False
        if isinstance(view, ViewSheet):
            self.label = u"{0} - {1}".format(view.SheetNumber, view.Name)
            self.kind = u"Sheet"
        else:
            self.label = view.Name
            self.kind = u"{0}".format(view.ViewType)


def _key(element_id):
    return u"{0}".format(element_id)


def _usable(view):
    try:
        return (not view.IsTemplate and view.ViewType not in _NOT_PICTURES
                and view.CanBePrinted)
    except Exception:
        return False


def _can_hold_image(view):
    try:
        return ImageInstance.IsValidView(view)
    except Exception:
        return False


def list_views(doc):
    """-> (source rows, target rows), each sorted by type then name."""
    sources, targets = [], []
    for view in FilteredElementCollector(doc).OfClass(View):
        if not _usable(view):
            continue
        sources.append(ViewRow(view))
        if _can_hold_image(view):
            targets.append(ViewRow(view))
    order = lambda r: (r.kind, r.label.lower())
    return sorted(sources, key=order), sorted(targets, key=order)


def preselected_ids(uidoc):
    """Views selected in the Project Browser or as viewports on a sheet,
    otherwise the active view."""
    doc = uidoc.Document
    found = []
    for element_id in uidoc.Selection.GetElementIds():
        element = doc.GetElement(element_id)
        if isinstance(element, Viewport):
            found.append(element.ViewId)
        elif isinstance(element, View):
            found.append(element_id)
    if not found and uidoc.ActiveView is not None:
        found.append(uidoc.ActiveView.Id)
    return found


# --------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------
def _file_name(text):
    bad = u'\\/:*?"<>|{}[];~`'
    name = u"".join(u"-" if c in bad or ord(c) < 32 else c for c in text)
    return name.strip(u" .")[:100] or u"view"


def export_view(doc, view_id, label, pixels, folder):
    """PNG of one view, made in its own `folder`. -> path."""
    os.makedirs(folder)
    options = ImageExportOptions()
    options.ExportRange = ExportRange.SetOfViews
    ids = List[ElementId]()
    ids.Add(view_id)
    options.SetViewsAndSheets(ids)
    options.FilePath = os.path.join(folder, "img")
    options.HLRandWFViewsFileType = ImageFileType.PNG
    options.ShadowViewsFileType = ImageFileType.PNG
    options.ImageResolution = ImageResolution.DPI_300
    options.ZoomType = ZoomFitType.FitToPage
    options.FitDirection = FitDirectionType.Horizontal
    options.PixelSize = pixels
    doc.ExportImage(options)
    made = [f for f in os.listdir(folder) if f.lower().endswith(".png")]
    if not made:
        raise Exception("Revit produced no picture for this view.")
    # the file name becomes the image name in Revit's Manage Images
    path = os.path.join(folder, _file_name(label) + u".png")
    os.rename(os.path.join(folder, made[0]), path)
    return path


# --------------------------------------------------------------------------
# Placing
# --------------------------------------------------------------------------
def _anchor(view):
    """Model point the pictures are centred on."""
    if isinstance(view, ViewSheet):
        box = view.Outline
        return XYZ((box.Min.U + box.Max.U) / 2.0, (box.Min.V + box.Max.V) / 2.0, 0.0)
    if view.CropBoxActive:
        box = view.CropBox
        return box.Transform.OfPoint(XYZ((box.Min.X + box.Max.X) / 2.0,
                                         (box.Min.Y + box.Max.Y) / 2.0, 0.0))
    return view.Origin if view.Origin is not None else XYZ.Zero


def _place_one(doc, view, path, point, width):
    """-> (instance, height) of the picture, `width` feet wide in the view."""
    image_type = ImageType.Create(doc, ImageTypeOptions(path, False, ImageTypeSource.Import))
    instance = ImageInstance.Create(
        doc, view, image_type.Id, ImagePlacementOptions(point, BoxPlacement.Center))
    doc.Regenerate()
    instance.LockProportions = True
    actual = instance.GetLocation(BoxPlacement.TopLeft).DistanceTo(
        instance.GetLocation(BoxPlacement.TopRight))
    instance.Width = instance.Width * width / actual
    doc.Regenerate()
    height = instance.GetLocation(BoxPlacement.TopLeft).DistanceTo(
        instance.GetLocation(BoxPlacement.BottomLeft))
    return instance, height


def place_images(doc, view, files, width_mm, failed):
    """Lay the pictures out in a near-square grid centred on the view.
    files: [(label, path)]. -> ids of the placed images."""
    scale = 1 if isinstance(view, ViewSheet) else max(1, view.Scale)
    width = width_mm / 304.8 * scale
    gap = width * _GAP
    columns = int(math.ceil(math.sqrt(len(files))))

    t = Transaction(doc, "DeeLazy - View to Image")
    t.Start()
    try:
        anchor = _anchor(view)
        placed = []               # (instance, column, row, height)
        for label, path in files:
            index = len(placed)
            try:
                instance, height = _place_one(doc, view, path, anchor, width)
                placed.append((instance, index % columns, index // columns, height))
            except Exception as ex:
                failed.append((label, str(ex)))
        if not placed:
            t.RollBack()
            return []
        heights = {}
        for _inst, _col, row, height in placed:
            heights[row] = max(height, heights.get(row, 0.0))
        total_h = sum(heights.values()) + gap * (len(heights) - 1)
        used = min(columns, len(placed))
        total_w = used * width + gap * (used - 1)
        right, up = view.RightDirection, view.UpDirection
        for instance, column, row, _height in placed:
            x = -total_w / 2.0 + column * (width + gap) + width / 2.0
            above = sum(heights[r] + gap for r in range(row))
            y = total_h / 2.0 - above - heights[row] / 2.0
            target = anchor.Add(right.Multiply(x)).Add(up.Multiply(y))
            instance.SetLocation(target, BoxPlacement.Center)
        ids = [p[0].Id for p in placed]
        t.Commit()
        return ids
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


def export_all(doc, request, folder, progress=None):
    """-> (files [(label, path)], failed [(label, reason)], cancelled)."""
    failed, files = [], []
    total = len(request["sources"])
    for i, row in enumerate(request["sources"]):
        if progress is not None:
            if progress.cancelled:
                return files, failed, True
            progress.update_progress(i, total)
        try:
            files.append((row.label, export_view(
                doc, row.view_id, row.label, request["pixels"],
                os.path.join(folder, str(i)))))
        except Exception as ex:
            failed.append((row.label, str(ex)))
    return files, failed, False


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
def _matching(rows, text):
    words = (text or u"").lower().split()
    return [r for r in rows
            if all(w in u"{0} {1}".format(r.label, r.kind).lower() for w in words)]


class ViewToImageWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, uidoc, previous=None):
        """previous: the last request, to come back to it from the preview."""
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.request = None          # run after the window has closed
        self._sources, self._targets = list_views(uidoc.Document)
        self._target = None
        saved = deew_settings.load(_SETTINGS, {}) or {}

        for label, _pixels in _QUALITY:
            self.quality_cb.Items.Add(label)
        self.quality_cb.SelectedIndex = min(int(saved.get("quality", 1)), len(_QUALITY) - 1)
        self.width_tb.Text = u"{0:g}".format(saved.get("width_mm", 200.0))
        self.open_cb.IsChecked = bool(saved.get("open", True))

        if previous is None:
            chosen = set(_key(i) for i in preselected_ids(uidoc))
            wanted = uidoc.ActiveView.Id if uidoc.ActiveView is not None else None
            if _key(wanted) in chosen:
                wanted = None
        else:
            chosen = set(_key(r.view_id) for r in previous["sources"])
            wanted = previous["target_id"]
        for row in self._sources:
            row.selected = _key(row.view_id) in chosen
        self._sources.sort(key=lambda r: not r.selected)     # checked ones on top
        self.source_grid.ItemsSource = self._sources

        self.target_grid.ItemsSource = self._targets
        if wanted is not None:
            for row in self._targets:
                if _key(row.view_id) == _key(wanted):
                    self.target_grid.SelectedItem = row
                    self.target_grid.ScrollIntoView(row)
        self._show_status()

    def _show_status(self, message=None):
        if message is None:
            count = sum(1 for r in self._sources if r.selected)
            message = u"{0} view(s) checked - target: {1}".format(
                count, self._target.label if self._target else u"none picked")
        self.status_tb.Text = message

    def source_search_changed(self, sender, args):
        self.source_grid.ItemsSource = _matching(self._sources, self.source_search_tb.Text)

    def target_search_changed(self, sender, args):
        # filtering must not lose the picked target
        keep = self._target
        shown = _matching(self._targets, self.target_search_tb.Text)
        self.target_grid.ItemsSource = shown
        if keep in shown:
            self.target_grid.SelectedItem = keep
        else:
            self._target = keep
        self._show_status()

    def target_changed(self, sender, args):
        if self.target_grid.SelectedItem is not None:
            self._target = self.target_grid.SelectedItem
            self._show_status()

    def select_all_click(self, sender, args):
        self._set_shown(True)

    def select_none_click(self, sender, args):
        self._set_shown(False)

    def _set_shown(self, value):
        shown = _matching(self._sources, self.source_search_tb.Text)
        for row in shown:
            row.selected = value
        self.source_grid.ItemsSource = None
        self.source_grid.ItemsSource = shown
        self._show_status()

    def convert_click(self, sender, args):
        rows = [r for r in self._sources if r.selected]
        if not rows:
            self._show_status(u"Check at least one view to convert.")
            return
        if self._target is None:
            self._show_status(u"Pick the view to insert into (right-hand list).")
            return
        try:
            width_mm = float((self.width_tb.Text or u"").strip().replace(u",", u"."))
            if not _WIDTH_MM[0] <= width_mm <= _WIDTH_MM[1]:
                raise ValueError()
        except ValueError:
            self._show_status(u"Width: a number of mm from 10 to 2000.")
            return
        quality = max(0, self.quality_cb.SelectedIndex)
        open_after = bool(self.open_cb.IsChecked)
        try:
            deew_settings.save(_SETTINGS, {"quality": quality, "width_mm": width_mm,
                                           "open": open_after})
        except Exception:
            pass
        self.request = {
            "sources": rows,
            "target_id": self._target.view_id,
            "target_label": self._target.label,
            "pixels": _QUALITY[quality][1],
            "width_mm": width_mm,
            "open": open_after,
        }
        self.Close()

    def close_click(self, sender, args):
        self.Close()


def _insert(uidoc, request, files, box, shape, failed):
    doc = uidoc.Document
    ready = []
    for label, path in files:
        try:
            preview.crop_file(path, box, shape)
            ready.append((label, path))
        except Exception as ex:
            failed.append((label, u"could not be cropped: {0}".format(ex)))
    if not ready:
        return []
    target = doc.GetElement(request["target_id"])
    return place_images(doc, target, ready, request["width_mm"], failed)


def _show_result(uidoc, request, placed, failed):
    if placed and request["open"]:
        try:
            uidoc.ActiveView = uidoc.Document.GetElement(request["target_id"])
            ids = List[ElementId]()
            for element_id in placed:
                ids.Add(element_id)
            uidoc.Selection.SetElementIds(ids)      # ready to drag into place
        except Exception:
            pass
    if failed or not request["open"]:
        message = u"{0} picture(s) inserted into '{1}'.".format(len(placed), request["target_label"])
        if failed:
            message += u"\n\nNot converted:\n" + u"\n".join(
                u"- {0}: {1}".format(label, why) for label, why in failed[:15])
        forms.alert(message, title="View to Image")


def launch(uiapp):
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None:
        forms.alert("Open a Revit project first.")
        return
    if uidoc.Document.IsFamilyDocument:
        forms.alert("This needs a project, not a family.")
        return
    request = None
    while True:                                 # "Back" in the preview loops
        window = ViewToImageWindow(_XAML_FILE, uidoc, request)
        window.ShowDialog()
        request = window.request
        if request is None:
            return
        temp = tempfile.mkdtemp(prefix="dee_view_image_")
        try:
            # a cancel raised inside the bar just ends the block: stay "cancelled"
            files, failed, cancelled = [], [], True
            with dee_ui.SafeProgress(title="View to Image - preparing {value} of {max_value}",
                                     cancellable=True) as progress:
                files, failed, cancelled = export_all(uidoc.Document, request, temp, progress)
            if cancelled:
                return
            if not files:
                _show_result(uidoc, dict(request, open=False), [], failed)
                return
            shown = preview.PreviewWindow(files, request["width_mm"])
            if failed:
                shown.status_tb.Text = u"{0} view(s) could not be exported - details after inserting.".format(len(failed))
            shown.ShowDialog()
            if shown.action == "back":
                continue
            if shown.action == "insert":
                placed = _insert(uidoc, request, files, shown.box, shown.shape, failed)
                _show_result(uidoc, request, placed, failed)
            return
        finally:
            shutil.rmtree(temp, ignore_errors=True)   # the pictures are embedded


TOOL_INFO = {
    "id": "dee_view_to_image",
    "title": "View to Image",
    "description": "Turn any views or sheets into pictures and insert them into the view you pick - set the picture quality and the width on paper.",
    "icon": u"\U0001F5BC",  # framed picture
    "category": "Views & Sheets",
    "launch": launch,
}
