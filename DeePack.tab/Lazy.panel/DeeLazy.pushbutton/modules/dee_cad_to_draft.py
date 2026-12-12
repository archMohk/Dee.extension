# -*- coding: utf-8 -*-
"""
DeeLazy - CAD to Draft View module
DWG / DXF files become Drafting Views holding REAL Revit detail lines -
one view per file, under the name typed in the list.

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

Not converted: CAD text and dimension text (Revit's geometry API does
not return them).
"""
import os
import time

import clr
clr.AddReference("System.Windows.Forms")
from System.Windows.Forms import FolderBrowserDialog, OpenFileDialog, DialogResult
from System.Windows.Controls import DataGridEditingUnit

from Autodesk.Revit.DB import (
    BuiltInCategory, Curve, ElementId, FailureProcessingResult, GeometryInstance,
    GraphicsStyleType, IFailuresPreprocessor, Line, Options, PolyLine, Solid,
    Transaction, TransactionGroup, Transform, XYZ,
)

from pyrevit import forms, script

import dee_branding
import dee_settings_file as deew_settings
import dee_ui
import dee_draft_import_service as core

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "CadToDraft.xaml")
_SETTINGS = "cad_to_draft"
_EXTENSIONS = (".dwg", ".dxf")
_DEFAULT_STYLE = u"(Revit default)"
_FLAT = 1e-6          # feet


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


def _walk(geometry, curves, polylines, skipped):
    """Collect independent copies of every curve and polyline."""
    for g in geometry:
        if isinstance(g, GeometryInstance):
            _walk(g.GetInstanceGeometry(), curves, polylines, skipped)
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


def build_curves(curves, polylines, to_origin, tol):
    """Flat Revit curves, exact duplicate lines removed."""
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
        try:
            curves, polylines, unreadable = read_cad(doc, row.path, o["unit"], o["visible_only"])
            flat = build_curves(curves, polylines, o["to_origin"], tol)
            if not flat:
                result.skipped.append((row.file_name, "no linework found in the file"))
                continue
            view_id, drawn, failed, first_error = _draw(doc, name, o["scale"], flat, style)
        except Exception as ex:
            result.skipped.append((row.file_name, str(ex)))
            continue
        if view_id is None:
            result.skipped.append((row.file_name, "Revit refused every line: {0}".format(first_error)))
            continue
        taken.add(name)
        result.created.append((name, row.file_name))
        result.view_ids.append(view_id)
        note = u"{0}: {1} detail line(s)".format(name, drawn)
        if failed:
            note += u", {0} could not be drawn ({1})".format(failed, first_error)
        if unreadable:
            note += u", {0} non-line object(s) ignored".format(unreadable)
        result.notes.append(note)
    result.seconds = time.time() - start
    return result


def _draw(doc, name, scale, curves, style):
    """-> (view id or None, lines drawn, lines failed, first error)."""
    t = _start(doc, "DeeLazy - CAD to Draft View")
    try:
        view = core.make_drafting_view(doc, name, scale)
        drawn = failed = 0
        first_error = None
        for c in curves:
            try:
                detail = doc.Create.NewDetailCurve(view, c)
                if style is not None:
                    detail.LineStyle = style
                drawn += 1
            except Exception as ex:
                failed += 1
                if first_error is None:
                    first_error = str(ex)
        if not drawn:
            t.RollBack()
            return None, 0, failed, first_error
        view_id = view.Id
        t.Commit()
        return view_id, drawn, failed, first_error
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


# --------------------------------------------------------------------------
# Window
# --------------------------------------------------------------------------
class CadToDraftWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, doc):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.doc = doc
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
            self.status_tb.Text = "Add and check at least one DWG or DXF file first."
            return
        for r in rows:
            r.view_name = core.clean_view_name(r.view_name)
        try:
            scale = max(1, int(self.scale_tb.Text))
        except Exception:
            self.status_tb.Text = "View scale must be a whole number, e.g. 50."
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
    window = CadToDraftWindow(_XAML_FILE, doc)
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
    "description": "Turn DWG / DXF files into Drafting Views of real Revit lines, under the names you choose - no CAD import, layers or line patterns left in the project.",
    "icon": u"\U0001F4D0",  # set square - drawing converted to drafting
    "category": "Drafting & Annotation",
    "launch": launch,
}
