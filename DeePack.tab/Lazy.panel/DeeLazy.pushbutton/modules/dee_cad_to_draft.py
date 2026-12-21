# -*- coding: utf-8 -*-
"""
DeeLazy - CAD to Draft View module
DWG / DXF files, and CAD files already LINKED in the project, become
Drafting Views holding REAL Revit detail lines - one view per source,
under the name typed in the list.

A linked CAD is only read, never changed: its curves are turned back into
the drawing's own coordinates (the inverse of the link's placement), so a
link placed in a section or rotated in plan comes out as drawn in the file.
"Visible layers only" leaves out layers hidden in the link's view (in the
active view for a link placed in the whole model).

--------------------------------------------------------------------
Why nothing of the CAD file ends up in the project
--------------------------------------------------------------------
Importing a CAD file and exploding it leaves one line style per CAD
layer, imported line patterns and often text/fill types behind, and
deleting the import does not remove them. So the file is only ever
imported inside a TransactionGroup that is ROLLED BACK:
  1. open the group, import into a temporary drafting view, commit
  2. copy the curves of the imported geometry into memory
  3. roll the group back - the view, the import, its layers and its
     line patterns never happened
  4. in a second transaction make the real view and draw the copies as
     detail lines in the one Revit line style the user picked
The same drafting view / import helpers as DeeDWG2Draft are used
(lib/dee_draft_import_service).

Text (modules/dee_cad_text): Revit's geometry API returns no CAD text,
so it is read from the source file - DXF directly, DWG through AutoCAD's
console - and written as Revit text notes, either at the CAD's own size or
at one size chosen in the window. This adds "Dee CAD x mm" text types,
the only thing besides the view that the tool adds to the project.

Monochrome overrides every line to black in the new view and uses black
text types; no line style is created.
"""
import math
import os
import shutil
import time

import clr
clr.AddReference("System.Windows.Forms")
from System.Windows.Forms import FolderBrowserDialog, OpenFileDialog, DialogResult
from System.Windows.Controls import DataGridEditingUnit

from Autodesk.Revit.DB import (
    BuiltInCategory, BuiltInParameter, Color, Curve, Element, ElementId,
    ElementTypeGroup, FailureProcessingResult, FilteredElementCollector,
    GeometryInstance, GraphicsStyleType, HorizontalTextAlignment,
    IFailuresPreprocessor, ImportInstance, Line, ModelPathUtils, Options,
    OverrideGraphicSettings, PolyLine, Solid, TextNote, TextNoteOptions,
    TextNoteType, Transaction, TransactionGroup, Transform,
    VerticalTextAlignment, XYZ,
)

from pyrevit import forms, script

import dee_branding
import deew_settings
import dee_ui
import dee_draft_import_service as core
from modules import dee_cad_text

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "CadToDraft.xaml")
_SETTINGS = "cad_to_draft"
_EXTENSIONS = (".dwg", ".dxf")
_DEFAULT_STYLE = u"(Revit default)"
_FLAT = 1e-6          # feet
_UNIT_KEYS = [None, "mm", "cm", "m", "in", "ft"]      # core.UNIT_CHOICES order
_FEET = {"mm": 1.0 / 304.8, "cm": 10.0 / 304.8, "m": 1000.0 / 304.8, "in": 1.0 / 12.0, "ft": 1.0}
_TEXT_MM = (0.5, 200.0)       # paper size limits of a text note type


# --------------------------------------------------------------------------
# Line styles
# --------------------------------------------------------------------------
def line_styles(doc):
    """[(name, GraphicsStyle)] - the project's own line styles."""
    found = []
    lines = doc.Settings.Categories.get_Item(BuiltInCategory.OST_Lines)
    for sub in lines.SubCategories:
        gs = sub.GetGraphicsStyle(GraphicsStyleType.Projection)
        if gs is not None:
            found.append((sub.Name, gs))
    return sorted(found, key=lambda t: t[0].lower())


# --------------------------------------------------------------------------
# Reading the CAD geometry
# --------------------------------------------------------------------------
class _Quiet(IFailuresPreprocessor):
    """Warnings ('line slightly off axis', import notices) must not stop a batch."""

    def PreprocessFailures(self, accessor):
        accessor.DeleteAllWarnings()
        return FailureProcessingResult.Continue


def _start(doc, name):
    t = Transaction(doc, name)
    t.Start()
    options = t.GetFailureHandlingOptions()
    options.SetFailuresPreprocessor(_Quiet())
    t.SetFailureHandlingOptions(options)
    return t


def _walk(geometry, curves, polylines, skipped, hidden=None):
    """Collect independent copies of every curve and polyline.
    hidden(graphics style id) -> True leaves that object's layer out."""
    for g in geometry:
        if isinstance(g, GeometryInstance):
            _walk(g.GetInstanceGeometry(), curves, polylines, skipped, hidden)
        elif hidden is not None and hidden(g.GraphicsStyleId):
            continue
        elif isinstance(g, Curve):
            curves.append(g.Clone())
        elif isinstance(g, PolyLine):
            polylines.append(list(g.GetCoordinates()))
        elif isinstance(g, Solid):          # solid hatches: their outline
            for edge in g.Edges:
                curves.append(edge.AsCurve().Clone())
        else:
            skipped[0] += 1


def read_cad(doc, path, unit, visible_only):
    """-> (curves, polylines, n_unreadable). Leaves no trace in the project."""
    curves, polylines, skipped = [], [], [0]
    group = TransactionGroup(doc, "DeeLazy - read CAD")
    group.Start()
    t = None
    try:
        t = _start(doc, "DeeLazy - temporary CAD import")
        view = core.make_drafting_view(doc, "zz_dee_cad_{0}".format(int(time.time() * 1000)), 1)
        import_id = core.place_dwg(doc, view, path, core.MODE_IMPORT, unit,
                                   core.COLOR_CHOICES[0][1], visible_only)
        t.Commit()
        options = Options()
        options.View = view
        geometry = doc.GetElement(import_id).get_Geometry(options)
        if geometry is not None:
            _walk(geometry, curves, polylines, skipped)
    finally:
        if t is not None and t.HasStarted() and not t.HasEnded():
            t.RollBack()
        group.RollBack()
    return curves, polylines, skipped[0]


# --------------------------------------------------------------------------
# CAD files already linked in the project
# --------------------------------------------------------------------------
class LinkRow(object):
    """One linked CAD in the grid (same columns as core.FileRow)."""

    def __init__(self, link, name, where, check_view):
        self.link_id = link.Id
        self.check_view = check_view      # view whose hidden layers count
        self.path = u"link:{0}".format(link.Id)
        self.selected = True
        self.file_name = name
        self.folder = where
        self.view_name = core.clean_view_name(os.path.splitext(name)[0])
        self.status = ""


def linked_rows(doc, active_view):
    """A row for every CAD link in the project (imports are not listed)."""
    rows = []
    for link in FilteredElementCollector(doc).OfClass(ImportInstance):
        if not link.IsLinked:
            continue
        name = link.Category.Name if link.Category is not None else u"Linked CAD"
        owner = doc.GetElement(link.OwnerViewId) if link.ViewSpecific else None
        if owner is None:
            where, check_view = u"Linked - whole model", active_view
        else:
            where, check_view = u"Linked - in view '{0}'".format(owner.Name), owner
        rows.append(LinkRow(link, name, where, check_view))
    return sorted(rows, key=lambda r: (r.file_name.lower(), r.folder.lower()))


def _hidden_in(doc, view):
    """hidden(style id) for `view`, remembering each layer's answer."""
    seen = {}

    def hidden(style_id):
        key = u"{0}".format(style_id)
        if key not in seen:
            try:
                category = doc.GetElement(style_id).GraphicsStyleCategory
                seen[key] = bool(view.GetCategoryHidden(category.Id))
            except Exception:
                seen[key] = False
        return seen[key]
    return hidden


def read_link(doc, row, visible_only):
    """-> (curves, polylines, n_unreadable) of a linked CAD, in the drawing's
    own coordinates. Changes nothing."""
    link = doc.GetElement(row.link_id)
    options = Options()
    if link.ViewSpecific:
        options.View = doc.GetElement(link.OwnerViewId)
    geometry = link.get_Geometry(options)
    curves, polylines, skipped = [], [], [0]
    if geometry is not None:
        hidden = _hidden_in(doc, row.check_view) if visible_only and row.check_view is not None else None
        _walk(geometry, curves, polylines, skipped, hidden)
    back = link.GetTotalTransform().Inverse
    curves = [c.CreateTransformed(back) for c in curves]
    polylines = [[back.OfPoint(p) for p in points] for points in polylines]
    return curves, polylines, skipped[0]


# --------------------------------------------------------------------------
# Flattening onto the view plane
# --------------------------------------------------------------------------
def _flat(p, shift):
    return XYZ(p.X - shift[0], p.Y - shift[1], 0.0)


def _segments(points, shift, tol):
    """Straight lines through `points`; pieces too short for Revit are merged
    into the next one, so the chain stays connected."""
    out = []
    if not points:
        return out
    last = _flat(points[0], shift)
    for p in points[1:]:
        q = _flat(p, shift)
        if last.DistanceTo(q) >= tol:
            out.append(Line.CreateBound(last, q))
            last = q
    return out


def _open_pieces(curve, tol):
    """Revit draws no closed curve: a circle or ellipse becomes two halves."""
    if not curve.IsBound:
        if not curve.IsCyclic:
            return []
        start, end = 0.0, curve.Period
    elif curve.GetEndPoint(0).DistanceTo(curve.GetEndPoint(1)) < tol:
        start, end = curve.GetEndParameter(0), curve.GetEndParameter(1)
    else:
        return [curve]
    middle = (start + end) / 2.0
    halves = []
    for a, b in ((start, middle), (middle, end)):
        half = curve.Clone()
        half.MakeBound(a, b)
        halves.append(half)
    return halves


def flatten_curve(curve, shift, tol):
    """The curve as Revit curves lying on the z = 0 plane, moved by -shift."""
    if isinstance(curve, Line):
        if not curve.IsBound:
            return []
        return _segments([curve.GetEndPoint(0), curve.GetEndPoint(1)], shift, tol)
    try:
        pieces = _open_pieces(curve, tol)
    except Exception:       # a closed curve Revit will not split
        return _segments(list(curve.Tessellate()), shift, tol)
    out = []
    for piece in pieces:
        points = list(piece.Tessellate())
        heights = [p.Z for p in points]
        if max(heights) - min(heights) > _FLAT:     # tilted: project it
            out.extend(_segments(points, shift, tol))
        elif piece.Length >= tol:
            move = Transform.CreateTranslation(XYZ(-shift[0], -shift[1], -heights[0]))
            out.append(piece.CreateTransformed(move))
    return out


def _centre(curves, polylines):
    xs, ys = [], []
    for points in polylines:
        for p in points:
            xs.append(p.X)
            ys.append(p.Y)
    for c in curves:
        if c.IsBound or c.IsCyclic:
            try:
                points = c.Tessellate() if c.IsBound else [c.Evaluate(c.Period * i / 4.0, False) for i in range(4)]
                for p in points:
                    xs.append(p.X)
                    ys.append(p.Y)
            except Exception:
                pass
    if not xs:
        return (0.0, 0.0)
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0)


def _line_key(line):
    ends = sorted((round(p.X, 6), round(p.Y, 6)) for p in (line.GetEndPoint(0), line.GetEndPoint(1)))
    return (ends[0], ends[1])


def build_curves(curves, polylines, to_origin, tol, shift=None):
    """Flat Revit curves, exact duplicate lines removed."""
    if shift is None:
        shift = _centre(curves, polylines) if to_origin else (0.0, 0.0)
    made = []
    for c in curves:
        try:
            made.extend(flatten_curve(c, shift, tol))
        except Exception:
            pass
    for points in polylines:
        made.extend(_segments(points, shift, tol))
    seen, unique = set(), []
    for c in made:
        if isinstance(c, Line):
            key = _line_key(c)
            if key in seen:
                continue
            seen.add(key)
        unique.append(c)
    return unique


# --------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------
def _source_path(doc, row):
    """The CAD file behind a row, or None."""
    if getattr(row, "link_id", None) is None:
        return row.path
    try:
        link = doc.GetElement(row.link_id)
        reference = doc.GetElement(link.GetTypeId()).GetExternalFileReference()
        return ModelPathUtils.ConvertModelPathToUserVisiblePath(reference.GetAbsolutePath())
    except Exception:
        return None


def _hidden_layer_names(doc, row):
    """Layers of a linked CAD that are switched off in its view."""
    try:
        link = doc.GetElement(row.link_id)
        return [layer.Name for layer in link.Category.SubCategories
                if row.check_view.GetCategoryHidden(layer.Id)]
    except Exception:
        return []


def read_text(doc, row, visible_only):
    """-> (texts, units). Raises with a reason the user can act on."""
    path = _source_path(doc, row)
    if not path or not os.path.isfile(path):
        raise Exception("the CAD file is not available on this PC")
    hidden = []
    if visible_only and getattr(row, "link_id", None) is not None:
        hidden = _hidden_layer_names(doc, row)
    if not path.lower().endswith(".dwg"):
        return dee_cad_text.read_texts(path, visible_only, hidden)
    import dee_super_dwg
    console = dee_super_dwg.find_autocad()
    if console is None:
        raise Exception("reading DWG text needs full AutoCAD on this PC (or use a DXF)")
    dxf = dee_cad_text.dwg_to_dxf(path, console)
    try:
        return dee_cad_text.read_texts(dxf, visible_only, hidden)
    finally:
        shutil.rmtree(os.path.dirname(dxf), ignore_errors=True)


def _paper_mm(model_feet, scale, fixed):
    mm = fixed if fixed else model_feet * 304.8 / scale
    return round(min(max(mm, _TEXT_MM[0]), _TEXT_MM[1]), 1)


def _text_type(doc, mm, black, cache):
    """Id of the text type for this paper size, made once per project."""
    name = u"Dee CAD {0:g}mm{1}".format(mm, u" black" if black else u"")
    if not cache:
        for t in FilteredElementCollector(doc).OfClass(TextNoteType):
            cache[Element.Name.GetValue(t)] = t.Id
    if name not in cache:
        base = doc.GetElement(doc.GetDefaultElementTypeId(ElementTypeGroup.TextNoteType))
        made = base.Duplicate(name)
        made.get_Parameter(BuiltInParameter.TEXT_SIZE).Set(mm / 304.8)
        made.get_Parameter(BuiltInParameter.TEXT_BACKGROUND).Set(1)     # transparent
        if black:
            made.get_Parameter(BuiltInParameter.LINE_COLOR).Set(0)
        cache[name] = made.Id
    return cache[name]


def _write_texts(doc, view, texts, scale, fixed_mm, black):
    """texts carry model feet. -> (written, failed)."""
    cache = {}
    written = failed = 0
    across = {"left": HorizontalTextAlignment.Left, "center": HorizontalTextAlignment.Center,
              "right": HorizontalTextAlignment.Right}
    upward = {"top": VerticalTextAlignment.Top, "middle": VerticalTextAlignment.Middle,
              "bottom": VerticalTextAlignment.Bottom}
    for item in texts:
        try:
            options = TextNoteOptions(_text_type(doc, _paper_mm(item["height"], scale, fixed_mm), black, cache))
            options.HorizontalAlignment = across[item["halign"]]
            options.VerticalAlignment = upward[item["valign"]]
            options.Rotation = item["angle"] % (2 * math.pi)
            TextNote.Create(doc, view.Id, XYZ(item["x"], item["y"], 0.0),
                            item["text"].replace(u"\n", u"\r"), options)
            written += 1
        except Exception:
            failed += 1
    return written, failed


# --------------------------------------------------------------------------
# Conversion
# --------------------------------------------------------------------------
def convert(doc, rows, o, style=None, progress=None):
    """One drafting view of detail lines per row. Returns core.BatchResult
    plus .view_ids (the views made)."""
    result = core.BatchResult()
    result.view_ids = []
    start = time.time()
    taken = core.existing_view_names(doc)
    tol = doc.Application.ShortCurveTolerance * 1.01
    total = len(rows)
    for i, row in enumerate(rows):
        if progress is not None:
            if progress.cancelled:
                result.notes.append("Cancelled - {0} file(s) not converted.".format(total - i))
                break
            progress.update_progress(i, total)
        name = core.unique_name(row.view_name, taken, o["when_exists"])
        if name is None:
            result.skipped.append((row.file_name, "a view named '{0}' already exists".format(row.view_name)))
            continue
        skip = False
        try:
            texts, unit, factor, text_problem = [], o.get("unit"), None, None
            if o.get("text"):
                try:
                    texts, file_units = read_text(doc, row, o["visible_only"])
                    key = _UNIT_KEYS[o.get("unit_index", 0)]
                    if getattr(row, "link_id", None) is not None:
                        key = file_units
                    elif key is None:           # make Revit and the text agree
                        key = file_units
                        unit = core.UNIT_CHOICES[_UNIT_KEYS.index(key)][1]
                    factor = _FEET[key]
                except Exception as ex:
                    texts, text_problem = [], str(ex)
            if getattr(row, "link_id", None) is not None:
                curves, polylines, unreadable = read_link(doc, row, o["visible_only"])
            else:
                curves, polylines, unreadable = read_cad(doc, row.path, unit, o["visible_only"])
            texts = [dict(t, x=t["x"] * factor, y=t["y"] * factor, height=t["height"] * factor)
                     for t in texts]
            shift = (0.0, 0.0)
            if o["to_origin"]:
                anchors = [[XYZ(t["x"], t["y"], 0.0) for t in texts]]
                shift = _centre(curves, polylines) if curves or polylines else _centre([], anchors)
            for t in texts:
                t["x"] -= shift[0]
                t["y"] -= shift[1]
            flat = build_curves(curves, polylines, o["to_origin"], tol, shift)
            if not flat and not texts:
                result.skipped.append((row.file_name, text_problem or "no linework or text found"))
                continue
            view_id, drawn, failed, first_error, written, text_failed = _draw(
                doc, name, o, flat, texts, style)
        except Exception as ex:
            result.skipped.append((row.file_name, str(ex)))
            skip = True
        if skip:
            continue
        if view_id is None:
            result.skipped.append((row.file_name, "Revit refused everything: {0}".format(first_error)))
            continue
        taken.add(name)
        result.created.append((name, row.file_name))
        result.view_ids.append(view_id)
        note = u"{0}: {1} detail line(s), {2} text note(s)".format(name, drawn, written)
        if text_failed:
            note += u", {0} text(s) could not be written".format(text_failed)
        if text_problem:
            note += u" - text skipped: {0}".format(text_problem)
        if written and flat and _text_far_off(flat, texts):
            note += u" - CHECK the text positions against the linework (units of the source)"
        if failed:
            note += u", {0} could not be drawn ({1})".format(failed, first_error)
        if unreadable:
            note += u", {0} non-line object(s) ignored".format(unreadable)
        result.notes.append(note)
    result.seconds = time.time() - start
    return result


def _text_far_off(curves, texts):
    """True when most texts lie well outside the linework: a unit mismatch."""
    points = [c.GetEndPoint(i) for c in curves if c.IsBound for i in (0, 1)]
    if not points:
        return False
    xs, ys = [p.X for p in points], [p.Y for p in points]
    mx, my = (max(xs) - min(xs)) * 0.25 + 1.0, (max(ys) - min(ys)) * 0.25 + 1.0
    out = [t for t in texts if not (min(xs) - mx <= t["x"] <= max(xs) + mx and
                                    min(ys) - my <= t["y"] <= max(ys) + my)]
    return len(out) * 2 > len(texts)


def _draw(doc, name, o, curves, texts, style):
    """-> (view id or None, lines drawn, lines failed, first error,
    texts written, texts failed)."""
    t = _start(doc, "DeeLazy - CAD to Draft View")
    try:
        view = core.make_drafting_view(doc, name, o["scale"])
        drawn = failed = 0
        first_error = None
        black = None
        if o.get("monochrome"):
            black = OverrideGraphicSettings()
            black.SetProjectionLineColor(Color(0, 0, 0))
        for c in curves:
            try:
                detail = doc.Create.NewDetailCurve(view, c)
                if style is not None:
                    detail.LineStyle = style
                if black is not None:
                    view.SetElementOverrides(detail.Id, black)
                drawn += 1
            except Exception as ex:
                failed += 1
                if first_error is None:
                    first_error = str(ex)
        written, text_failed = _write_texts(doc, view, texts, o["scale"],
                                            o.get("text_size"), bool(o.get("monochrome")))
        if not drawn and not written:
            t.RollBack()
            return None, 0, failed, first_error, 0, text_failed
        view_id = view.Id
        t.Commit()
        return view_id, drawn, failed, first_error, written, text_failed
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class CadToDraftWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, doc, active_view=None, selected_ids=()):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.doc = doc
        self.active_view = active_view
        self.request = None          # (rows, options, style), run after closing
        self._rows = []
        saved = deew_settings.load(_SETTINGS, {}) or {}

        for i, (label, _unit) in enumerate(core.UNIT_CHOICES):
            self.unit_cb.Items.Add("From the file" if i == 0 else label)
        self.unit_cb.SelectedIndex = min(int(saved.get("unit_index", 0)), len(core.UNIT_CHOICES) - 1)

        self._styles = line_styles(doc)
        self.style_cb.Items.Add(_DEFAULT_STYLE)
        self.style_cb.SelectedIndex = 0
        wanted = saved.get("style") or u"Thin Lines"
        for i, (label, _gs) in enumerate(self._styles, 1):
            self.style_cb.Items.Add(label)
            if label.strip(u"<>").lower() == wanted.strip(u"<>").lower():
                self.style_cb.SelectedIndex = i

        self.scale_tb.Text = str(saved.get("scale", 1))
        self.exists_cb.SelectedIndex = 1 if saved.get("when_exists") == "skip" else 0
        self.visible_cb.IsChecked = bool(saved.get("visible_only", True))
        self.origin_cb.IsChecked = bool(saved.get("to_origin", True))
        self.text_cb.IsChecked = bool(saved.get("text", True))
        self.textsize_tb.Text = u"{0:g}".format(saved["text_size"]) if saved.get("text_size") else u""
        self.mono_cb.IsChecked = bool(saved.get("monochrome", False))

        # links selected in Revit before the tool was started are listed at once
        chosen = set(u"{0}".format(i) for i in selected_ids)
        picked = [r for r in linked_rows(doc, active_view) if u"{0}".format(r.link_id) in chosen]
        if picked:
            self._rows = picked
            self._refresh()

    def _commit_edits(self):
        """A view name still being typed must reach its row."""
        self.file_grid.CommitEdit(DataGridEditingUnit.Cell, True)
        self.file_grid.CommitEdit(DataGridEditingUnit.Row, True)

    def _refresh(self):
        self.file_grid.ItemsSource = None
        self.file_grid.ItemsSource = self._rows
        self.status_tb.Text = "{0} CAD file(s) listed - {1} checked.".format(
            len(self._rows), sum(1 for r in self._rows if r.selected))

    def _add_paths(self, paths):
        self._commit_edits()
        known = set(r.path.lower() for r in self._rows)
        for p in paths:
            if p.lower().endswith(_EXTENSIONS) and p.lower() not in known:
                self._rows.append(core.FileRow(p))
                known.add(p.lower())
        self._refresh()

    def add_files_click(self, sender, args):
        dlg = OpenFileDialog()
        dlg.Filter = "CAD drawings (*.dwg;*.dxf)|*.dwg;*.dxf"
        dlg.Multiselect = True
        if dlg.ShowDialog() == DialogResult.OK:
            self._add_paths(list(dlg.FileNames))

    def add_folder_click(self, sender, args):
        dlg = FolderBrowserDialog()
        if dlg.ShowDialog() != DialogResult.OK:
            return
        found = []
        for ext in _EXTENSIONS:
            found.extend(core.list_files(dlg.SelectedPath, ext, bool(self.subfolders_cb.IsChecked)))
        self._add_paths(found)

    def add_links_click(self, sender, args):
        self._commit_edits()
        found = linked_rows(self.doc, self.active_view)
        if not found:
            self.status_tb.Text = "This project has no linked DWG / DXF files."
            return
        known = set(r.path for r in self._rows)
        self._rows.extend(r for r in found if r.path not in known)
        self._refresh()

    def select_all_click(self, sender, args):
        self._set_all(True)

    def select_none_click(self, sender, args):
        self._set_all(False)

    def _set_all(self, value):
        self._commit_edits()
        for r in self._rows:
            r.selected = value
        self._refresh()

    def remove_unchecked_click(self, sender, args):
        self._commit_edits()
        self._rows = [r for r in self._rows if r.selected]
        self._refresh()

    def convert_click(self, sender, args):
        self._commit_edits()
        rows = [r for r in self._rows if r.selected]
        if not rows:
            self.status_tb.Text = "Add and check at least one DWG / DXF file or link first."
            return
        for r in rows:
            r.view_name = core.clean_view_name(r.view_name)
        try:
            scale = max(1, int(self.scale_tb.Text))
        except Exception:
            self.status_tb.Text = "View scale must be a whole number, e.g. 50."
            return
        text_size = (self.textsize_tb.Text or u"").strip().replace(u",", u".")
        try:
            text_size = float(text_size) if text_size else None
            if text_size is not None and not _TEXT_MM[0] <= text_size <= _TEXT_MM[1]:
                raise ValueError()
        except ValueError:
            self.status_tb.Text = "Text size: a number of mm from 0.5 to 200, or empty for the CAD's own size."
            return
        unit_index = max(0, self.unit_cb.SelectedIndex)
        style_index = max(0, self.style_cb.SelectedIndex)
        options = {
            "unit_index": unit_index,
            "scale": scale,
            "when_exists": "skip" if self.exists_cb.SelectedIndex == 1 else "suffix",
            "visible_only": bool(self.visible_cb.IsChecked),
            "to_origin": bool(self.origin_cb.IsChecked),
            "style": self.style_cb.SelectedItem,
            "text": bool(self.text_cb.IsChecked),
            "text_size": text_size,
            "monochrome": bool(self.mono_cb.IsChecked),
        }
        try:
            deew_settings.save(_SETTINGS, options)
        except Exception:
            pass
        options["unit"] = core.UNIT_CHOICES[unit_index][1]
        style = self._styles[style_index - 1][1] if style_index else None
        self.request = (rows, options, style)
        self.Close()

    def close_click(self, sender, args):
        self.Close()


def launch(uiapp):
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None:
        forms.alert("Open a Revit project first.")
        return
    doc = uidoc.Document
    if doc.IsFamilyDocument or core.drafting_view_type_id(doc) is None:
        forms.alert("This needs a project with a Drafting View type.")
        return
    window = CadToDraftWindow(_XAML_FILE, doc, uidoc.ActiveView,
                              list(uidoc.Selection.GetElementIds()))
    window.ShowDialog()
    if window.request is None:
        return
    rows, options, style = window.request
    with dee_ui.SafeProgress(title="CAD to Draft View - {value} of {max_value}",
                             cancellable=True) as progress:
        result = convert(doc, rows, options, style, progress)
    if result.view_ids:
        try:
            uidoc.ActiveView = doc.GetElement(result.view_ids[0])
        except Exception:
            pass
    core.print_report(script.get_output(), "CAD to Draft View", result)


TOOL_INFO = {
    "id": "dee_cad_to_draft",
    "title": "CAD to Draft View",
    "description": "Turn DWG / DXF files, or CAD links already in the project, into Drafting Views of real Revit lines, with their text, under the names you choose - no CAD import, layers or line patterns left in the project.",
    "icon": u"\U0001F4D0",  # set square - drawing converted to drafting
    "category": "Drafting & Annotation",
    "launch": launch,
}
