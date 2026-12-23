# -*- coding: utf-8 -*-
"""
DeePrinter
Batch-export selected sheets to PDF and/or DWG, in one combined window.

Three steps:
  1 Select           sheets or views in a table; the search box reads every
                     parameter value, a suggestion turns into a filter.
                     Saved Sheet Sets can tick rows.
  2 Name and Folder  two panels: the file name (ordered parameters,
                     separators, date/time, prefix, suffix, Advanced Rename)
                     and the folder levels, each with a preview of everything
                     ticked.
  3 Export           formats, DWG setup, PDF engine, destination, schedule.

Name, folder and export settings can be kept as presets, and presets can be
exported to a file and imported (lib/dee_print_core.py).

PDF export uses Revit's native PDFExportOptions API by default (driver-
free - no PDFCreator/Adobe PDF virtual printer needed, unlike the
reference), with an optional Combined PDF mode - all checked sheets in
one multi-page file named <Project>_<date>_<time>.pdf. Export PDF
(separated, one file per sheet) and Combined PDF are independent; with
BOTH ticked the outputs land in "PDF > Separated" and "PDF > Combined"
under the output folder. A per-project Prefix/Suffix pair wraps every
exported file name.

PDF Engine lets this default be swapped for whichever printer/driver is
already INSTALLED on this PC (Adobe PDF, Microsoft Print to PDF, a real
plotter, PDFCreator, ...), driven through PrintManager.SubmitPrint()
(_print_pdf_via_system_printer) - for print setups/paper handling only
the classic Print dialog route reproduces exactly, or to send straight
to a physical plotter. DeePrinter never bundles or installs a PDF
printer of its own - this only reaches drivers already on the machine.
Off by default: a virtual PDF driver not configured for silent output
pops up its own Save dialog per sheet, which this tool cannot see or
answer, so the dialog itself carries this warning in plain text.
DWG
export uses the project's own DWG Export Setting, same as Revit's own
Export > DWG (same approach as the reference) - except views on sheets
are ALWAYS merged into the sheet file (MergedViews=True), never exported
as separate per-view DWGs xref'd into it.
"""
import os
import shutil
import tempfile
import datetime
from pyrevit import forms, script, framework
import dee_branding
import acc_upload
import dee_export_package
import dee_super_dwg
import dee_print_core as print_core
import acc_file_browser as afb
import dee_rename_pipeline_dialog as rp_dialog
from dee_rename_pipeline import apply_methods, DEFAULT_METHODS
from Autodesk.Revit.DB import (
    FilteredElementCollector, View, ViewSheet, ExportDWGSettings, PDFExportOptions,
    ElementId, StorageType, DXFExportOptions, ViewSheetSet, ViewSet, PrintRange
)
from System.Collections.Generic import List

import clr
clr.AddReference("System.Windows.Forms")
clr.AddReference("System.Drawing")
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Data")
from System.Windows.Forms import FolderBrowserDialog, DialogResult, MessageBox, SaveFileDialog, OpenFileDialog
from System.Data import DataTable
from System.Drawing.Printing import PrinterSettings
from System.Windows import (DataObject, DragDropEffects, DragDrop, FontWeights, Point,
                            Visibility)
from System.Windows.Controls import DataGridTextColumn
from System.Windows.Data import Binding
from System.Windows.Input import Key, Keyboard, ModifierKeys, MouseButtonState
from System.Windows.Media import VisualTreeHelper
from System.Windows.Controls import ListBoxItem
import dee_telemetry
# Set by lib/dee_schedule_engine.py, which loads this file to run a
# scheduled export: define everything, open nothing, prompt for nothing.
_SCHEDULED = bool(globals().get("__dee_scheduled__"))
if not _SCHEDULED:
    dee_telemetry.check_access("DeePrinter")


output = None if _SCHEDULED else script.get_output()

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "ui.xaml")
_DLGVAL_FILE = os.path.join(_THIS_DIR, "dlgval.json")
_PRJ_DLG_DIR = os.path.join(_THIS_DIR, "Project_Dlg_Data")
# outside the extension folder, so an update never touches the user's presets
_PRESETS_FILE = os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
    "DeePack", "DeePrinter", "presets.json")

DEFAULT_PARANAMES = "Sheet Number,-,Sheet Name,_,date,_,time"
DEFAULT_VIEW_PARANAMES = "View Name,_,date"
_DRAG_THRESHOLD = 4.0

# PDF Engine: which mechanism actually produces the PDF. Native (the
# long-standing default - see _export_pdf's docstring for why it
# replaced a virtual-printer approach) vs whatever printer/driver is
# already INSTALLED on this PC, driven through PrintManager - DeePrinter
# never bundles or installs a PDF printer of its own; "advanced" in the
# old label read as if it had, so the wording was dropped (live
# feedback: "did you generate a PDF printer engine inside the tool?").
_ENGINE_NATIVE = u"Native (Revit's own PDF export) - recommended"
_ENGINE_PRINTER = u"An installed printer on this PC (Windows Print)"

# First entry of the DWG Export Setup picker: no explicit pick, follow the
# setup Revit has active in this project (what DeePrinter always did before
# the picker existed). Stored as-is in dlgval.json under "dwgsetup".
_DWG_SETUP_ACTIVE = u"(Project's active setup)"

_SEPARATOR_TOKENS = [
    ("_ (underscore)", "_"),
    ("- (dash)", "-"),
    (". (dot)", "."),
    ("(space)", " "),
    ("; (semicolon)", ";"),
    ("(blank)", ""),
]
_KEYWORD_TOKENS = [
    ("date", "date"),
    ("time", "time"),
]


def _prj_dlg_file(doc):
    return os.path.join(_PRJ_DLG_DIR, "{0}_dlgval.json".format(doc.Title))


# ── naming (ported from the reference namefromparalist / lookupparaval) ────

def _lookup_param_value(element, paraname):
    try:
        p = element.LookupParameter(paraname)
    except Exception:
        p = None
    if not p:
        # not every view carries these as parameters
        if paraname == "View Name" and not isinstance(element, ViewSheet):
            return element.Name
        if paraname == "View Type" and not isinstance(element, ViewSheet):
            return u"{0}".format(element.ViewType)
        return None
    if p.StorageType == StorageType.ElementId:
        return p.AsValueString()
    if p.StorageType == StorageType.String:
        return p.AsString()
    elif p.StorageType == StorageType.Integer:
        return p.AsInteger()
    elif p.StorageType == StorageType.Double:
        return p.AsDouble()
    return None


def name_from_paralist(view, paralist):
    """paralist items are either: a literal separator (_, ' ', ., -, ;, ''),
    the keyword date/time, a raw %-strftime code, or a parameter name to
    look up on `view`. Matches the reference tool's naming scheme exactly
    (date -> 25-08-19, time -> 10.34)."""
    now = datetime.datetime.now()
    parts = []
    for i in paralist:
        if i in ["_", " ", ".", "-", ";", ""]:
            parts.append(i)
        elif i.lower() in ("date", "time"):
            fmt = "%d-%m-%y" if i.lower() == "date" else "%H.%M"
            parts.append(now.strftime(fmt))
        elif i.startswith("%"):
            try:
                parts.append(now.strftime(i))
            except Exception:
                pass
        else:
            val = _lookup_param_value(view, i)
            parts.append(u"{0}".format(val) if val is not None else "Error")
    return u"".join(parts)


def _sanitize_filename(name):
    invalid = '\\/:*?"<>|'
    for ch in invalid:
        name = name.replace(ch, "_")
    return name.strip()


# ── folder hierarchy (parameter-based export folder structure) ─────────────

def _discover_sheet_parameters(sheets):
    """Union of parameter names found across the given sheets - built-in,
    shared, and project parameters alike - used to populate the "Available
    Parameters" list in the Folder Structure UI. Whatever custom shared/
    project parameters this project actually has (Discipline, Building,
    Zone, Sheet Set, ...) will show up automatically, with no hardcoded
    parameter list to maintain."""
    names = set()
    for s in sheets:
        try:
            for p in s.Parameters:
                try:
                    nm = p.Definition.Name
                    if nm:
                        names.add(nm)
                except Exception:
                    pass
        except Exception:
            pass
    return sorted(names)


def _sanitize_foldername(name):
    invalid = '\\/:*?"<>|'
    for ch in invalid:
        name = name.replace(ch, "_")
    name = name.strip()
    return name if name else "Unspecified"


def folder_path_from_hierarchy(sheet, hierarchy_items):
    """Builds the relative sub-folder path for one sheet out of the
    enabled, ordered hierarchy levels - e.g. Discipline -> Building ->
    Level gives 'Architecture\\Building A\\Level 01'. A missing/blank
    parameter value on a given sheet falls back to 'Unspecified' rather
    than breaking the whole export."""
    parts = []
    for item in hierarchy_items:
        if not item.enabled:
            continue
        val = _lookup_param_value(sheet, item.name)
        folder_name = u"{0}".format(val) if val not in (None, "") else "Unspecified"
        parts.append(_sanitize_foldername(folder_name))
    return os.path.join(*parts) if parts else ""


def _container_at(listbox, position):
    """The ListBox item under `position`, or None."""
    element = listbox.InputHitTest(position)
    while element is not None and not isinstance(element, ListBoxItem):
        try:
            element = VisualTreeHelper.GetParent(element)
        except Exception:
            element = None
    return element


def _drop_target_index(listbox, position, sideways=False):
    """Index to insert a dropped item at - end of list if it lands on empty
    space. `sideways` for a list whose items run left to right."""
    element = _container_at(listbox, position)
    if element is None:
        return listbox.Items.Count
    index = listbox.ItemContainerGenerator.IndexFromContainer(element)
    if index < 0:
        return listbox.Items.Count
    top_left = element.TranslatePoint(Point(0, 0), listbox)
    past_half = (position.X > top_left.X + element.ActualWidth / 2.0 if sideways
                 else position.Y > top_left.Y + element.ActualHeight / 2.0)
    return index + 1 if past_half else index


def _move(items, item, by):
    """Moves `item` one place; False when it is already at that end."""
    index = items.index(item)
    target = index + by
    if not 0 <= target < len(items):
        return False
    items[index], items[target] = items[target], items[index]
    return True


def _item_label(element):
    if isinstance(element, ViewSheet):
        return u"{0} - {1}".format(element.SheetNumber, element.Name)
    return element.Name


def _file_name(element, paranames, prefix, suffix, methods, idx=0):
    """The exported file's name, without extension - the preview and the
    export both use this."""
    name = u"{0}{1}{2}".format(prefix, name_from_paralist(element, paranames), suffix)
    return _sanitize_filename(apply_methods(name, idx, methods))


def _eid(element_id):
    """ElementId.Value (Revit 2024+, 64-bit) with pre-2024 IntegerValue
    as the fallback."""
    try:
        return int(element_id.Value)
    except Exception:
        pass
    try:
        return int(element_id.IntegerValue)
    except Exception:
        return -1


# ── sheet and view rows ─────────────────────────────────────────────────────

class HierarchyLevelItem(object):
    """One level of the export folder hierarchy: a parameter name plus
    whether it's currently enabled. Order within the owning list is the
    folder nesting order (index 0 = outermost)."""

    def __init__(self, name, enabled=True, label=None):
        self.name = name
        self.enabled = enabled
        self.label = label or name
        self.value = u""


class NamingToken(object):
    """One token in the file name sequence - a parameter name, a literal
    separator, or a date/time keyword. `label` is what's shown in the UI
    (e.g. "(space)"), `value` is what's fed into name_from_paralist (e.g.
    " "). For parameter tokens label == value."""

    def __init__(self, label, value):
        self.label = label
        self.value = value


class SheetOption(object):
    """A row of the list: a sheet (or, in ViewOption, a view) and whether
    it is ticked."""

    def __init__(self, element):
        self.item = element
        self.state = False
        self.values = None      # {parameter: shown text}, read on first use

    @property
    def number(self):
        return self.item.SheetNumber


class ViewOption(SheetOption):
    pass


def _exportable_views(doc):
    """Every view Revit can print or export, apart from sheets and
    schedules (a schedule cannot go to DWG)."""
    views = []
    for v in FilteredElementCollector(doc).OfClass(View):
        try:
            if (not isinstance(v, ViewSheet) and not v.IsTemplate and v.CanBePrinted
                    and "Schedule" not in str(v.ViewType)
                    and str(v.ViewType) not in ("ProjectBrowser", "SystemBrowser",
                                                "Internal", "Undefined")):
                views.append(v)
        except Exception:
            pass
    return sorted(views, key=lambda v: v.Name.lower())


def _parameter_kind(parameter):
    """Shared, Project or Built-in. Built-in parameters have negative ids."""
    try:
        if parameter.IsShared:
            return "Shared"
        return "Built-in" if _eid(parameter.Id) < 0 else "Project"
    except Exception:
        return "Built-in"


def _element_values(element, kinds=None):
    """{parameter name: value as Revit shows it} - what the search reads.
    `kinds` is filled with each parameter's kind."""
    values = {}
    for p in element.Parameters:
        try:
            name = p.Definition.Name
            if name and kinds is not None and kinds.get(name) != "Shared":
                kinds[name] = _parameter_kind(p)
            text = p.AsString() if p.StorageType == StorageType.String else p.AsValueString()
            if name and text:
                values[name] = u"{0}".format(text)
            elif name and name not in values:
                values[name] = u""
        except Exception:
            pass
    if isinstance(element, ViewSheet):
        values[u"Sheet Number"] = element.SheetNumber
        values[u"Sheet Name"] = element.Name
    else:
        values[u"View Name"] = element.Name
        values[u"View Type"] = u"{0}".format(element.ViewType)
    return values


class SheetSetOption(object):
    """Wraps a Revit ViewSheetSet - one of the project's own saved sheet
    sets (File > Print > Select Views/Sheets to Print > Save As...)."""
    def __init__(self, vss):
        self.vss = vss
        try:
            self.name = vss.Name or u"(unnamed set)"
        except Exception:
            self.name = u"(unnamed set)"

    def member_ids(self):
        ids = set()
        try:
            for v in self.vss.Views:
                ids.add(_eid(v.Id))
        except Exception:
            pass
        return ids


class _Row(object):
    """A plain object a WPF list can bind to."""

    def __init__(self, **values):
        self.__dict__.update(values)


_DEFAULT_COLUMNS = {
    "Sheets": [u"Sheet Number", u"Sheet Name", u"Current Revision", u"Sheet Issue Date", u"Drawn By"],
    "Views": [u"View Name", u"View Type", u"View Scale", u"View Template", u"Sheet Number"],
}
# per mode: the dicprj key of the file name tokens and of the folder levels
_NAME_KEY = {"Sheets": "paranames", "Views": "view_paranames"}
_FOLDER_KEY = {"Sheets": "folder_hierarchy", "Views": "view_folder_hierarchy"}
_DEFAULT_NAMES = {"Sheets": DEFAULT_PARANAMES, "Views": DEFAULT_VIEW_PARANAMES}

_NAME_PRESET_KEYS = ("paranames", "view_paranames", "prefix", "suffix", "naming_methods")
_FOLDER_PRESET_KEYS = ("folder_hierarchy", "view_folder_hierarchy")
_EXPORT_PRESET_KEYS = ("pdfexport", "combinedpdf", "dwgexport", "superdwg", "dxfexport",
                       "dwgsetup", "dwgpackage", "pdfengine", "printername", "output",
                       "messageboxes", "output_acc", "printfilepath")
_PRESET_TITLE = {"name": "Name", "folder": "Folder", "export": "Export"}


# ── the three-step window ───────────────────────────────────────────────────

class DeePrinterWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, context, doc):
        self._ready = False
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.doc = doc
        self.response = None
        self.want_schedule = False
        self.mode = "Sheets"
        self.step = 1
        self._options = {"Sheets": context, "Views": None}
        self._tables = {}
        self._params = {}
        self._kinds = {}
        self._picker_target = None
        self._picker_kind = "All"
        self._columns = {}
        self._chips = []
        self._naming_tokens = []
        self._hierarchy_items = []
        self._drag_start = None
        self._drag_item = None

        self.dicprj = {}
        self.dicdlg = {}
        self._presets_writable = True
        try:
            self._presets = print_core.load_presets(_PRESETS_FILE)
        except Exception as e:
            self._presets = print_core.empty_presets()
            self._presets_writable = False
            forms.alert(u"The preset file could not be read, so presets cannot be saved "
                        u"until it is fixed or removed:\n{0}\n\n{1}".format(_PRESETS_FILE, e))

        self._load_pdf_engine_ui()
        self._load_dwg_setup_ui()
        self._load_settings()
        self._load_sheet_sets()
        self._refresh_preset_lists()
        self.sheets_rb.IsChecked = True
        self._ready = True
        self._set_mode("Sheets" if context else "Views")
        self._show_step(1)

    # -- setup ---------------------------------------------------------------
    def _load_dwg_setup_ui(self):
        names = _list_dwg_setup_names(self.doc)
        self.dwgsetup_cb.Items.Clear()
        self.dwgsetup_cb.Items.Add(_DWG_SETUP_ACTIVE)
        for n in names:
            self.dwgsetup_cb.Items.Add(n)
        self.dwgsetup_cb.SelectedItem = _DWG_SETUP_ACTIVE
        self.dwgsetup_status_tb.Text = (
            u"" if names else
            u"This project has no saved DWG/DXF export setups - create one in "
            u"Manage > Additional Settings > Export Setups DWG/DXF. "
            u"Without one, DWG export is skipped and DXF uses Revit's "
            u"default options.")

    def _load_pdf_engine_ui(self):
        self.pdfengine_cb.Items.Clear()
        self.pdfengine_cb.Items.Add(_ENGINE_NATIVE)
        self.pdfengine_cb.Items.Add(_ENGINE_PRINTER)
        self._refresh_printer_list()

    def _refresh_printer_list(self):
        self.printer_cb.ItemsSource = None
        self.printer_cb.ItemsSource = list_installed_printers()

    def _sync_printer_row_visibility(self):
        show = (self.pdfengine_cb.SelectedItem == _ENGINE_PRINTER)
        self.printer_row.Visibility = Visibility.Visible if show else Visibility.Collapsed

    def pdfengine_changed(self, sender, args):
        self._sync_printer_row_visibility()
        self._update_status()

    def printer_changed(self, sender, args):
        self._update_status()

    def refresh_printers_click(self, sender, args):
        current = self.printer_cb.SelectedItem
        self._refresh_printer_list()
        if current in list(self.printer_cb.ItemsSource or []):
            self.printer_cb.SelectedItem = current

    def _load_sheet_sets(self):
        try:
            sets = list(FilteredElementCollector(self.doc).OfClass(ViewSheetSet))
        except Exception:
            sets = []
        options = sorted((SheetSetOption(v) for v in sets), key=lambda s: s.name.lower())
        self._sheet_set_rows = [_Row(opt=o, name=o.name, state=False) for o in options]
        self.sheetset_list_ic.ItemsSource = self._sheet_set_rows
        self.checkset_b.IsEnabled = bool(options)
        self.onlyset_b.IsEnabled = bool(options)
        self.sheetset_status_tb.Text = (
            u"" if options else
            u"This document has no saved sheet sets - create one via "
            u"File > Print > Select Views/Sheets to Print > Save As...")

    def _load_settings(self):
        try:
            self.dicprj = print_core.read_json(_prj_dlg_file(self.doc))
        except Exception:
            self.dicprj = {}
        try:
            self.dicdlg = print_core.read_json(_DLGVAL_FILE)
        except Exception:
            self.dicdlg = {}
        self._apply_settings()

    def _apply_settings(self):
        """Puts self.dicprj / self.dicdlg into the controls and lists."""
        self._naming_methods = self.dicprj.get("naming_methods") or DEFAULT_METHODS()
        self.tb_prefix.Text = self.dicprj.get("prefix", "")
        self.tb_suffix.Text = self.dicprj.get("suffix", "")
        self._load_mode_lists()

        get = self.dicdlg.get
        self.lb_printfilepath.Text = get("printfilepath", "") or ""
        if get("output_acc"):
            self.out_acc_rb.IsChecked = True
        else:
            self.out_local_rb.IsChecked = True
        self._sync_output_ui()
        self.chbox_pdfexport.IsChecked = get("pdfexport", True)
        self.chbox_combinedpdf.IsChecked = get("combinedpdf", False)
        self.chbox_dwgexport.IsChecked = get("dwgexport", False)
        # Super DWG drives AutoCAD, so without it the box is greyed out
        if dee_super_dwg.find_autocad():
            self.chbox_superdwg.IsChecked = get("superdwg", False)
        else:
            self.chbox_superdwg.IsChecked = False
            self.chbox_superdwg.IsEnabled = False
            self.chbox_superdwg.ToolTip = (
                u"Super DWG needs full AutoCAD (not AutoCAD LT) installed on "
                u"this PC to embed the images into the drawing - none was found.")
        self.chbox_dxfexport.IsChecked = get("dxfexport", False)
        self.chbox_splitbyext.IsChecked = get("splitbyext", False)
        self.chbox_dwgpackage.IsChecked = get("dwgpackage", False)
        self.chbox_output.IsChecked = get("output", True)
        self.chbox_messageboxes.IsChecked = get("messageboxes", False)

        engine = get("pdfengine", _ENGINE_NATIVE)
        self.pdfengine_cb.SelectedItem = (
            engine if engine in (_ENGINE_NATIVE, _ENGINE_PRINTER) else _ENGINE_NATIVE)
        printer = get("printername", "")
        if printer and printer in list(self.printer_cb.ItemsSource or []):
            self.printer_cb.SelectedItem = printer
        self._sync_printer_row_visibility()
        # dlgval.json is shared across projects, so a saved setup may not exist here
        setup = get("dwgsetup", _DWG_SETUP_ACTIVE)
        self.dwgsetup_cb.SelectedItem = (
            setup if setup in list(self.dwgsetup_cb.Items) else _DWG_SETUP_ACTIVE)

    def _load_mode_lists(self):
        """File name tokens and folder levels of the current mode."""
        raw = self.dicprj.get(_NAME_KEY[self.mode]) or _DEFAULT_NAMES[self.mode]
        values = raw if isinstance(raw, list) else raw.split(",")
        self._naming_tokens = [self._token_for_value(v) for v in values]
        self._hierarchy_items = [
            HierarchyLevelItem(h.get("name"), h.get("enabled", True))
            for h in self.dicprj.get(_FOLDER_KEY[self.mode]) or [] if h.get("name")]

    def _store_mode_lists(self):
        self.dicprj[_NAME_KEY[self.mode]] = [t.value for t in self._naming_tokens]
        self.dicprj[_FOLDER_KEY[self.mode]] = [
            {"name": h.name, "enabled": bool(h.enabled)} for h in self._hierarchy_items]

    def _collect_settings(self):
        self._store_mode_lists()
        self.dicprj["prefix"] = self.tb_prefix.Text or ""
        self.dicprj["suffix"] = self.tb_suffix.Text or ""
        self.dicprj["naming_methods"] = self._naming_methods
        d = self.dicdlg
        d["printfilepath"] = self.lb_printfilepath.Text or ""
        d["output_acc"] = bool(self.out_acc_rb.IsChecked)
        d["pdfexport"] = bool(self.chbox_pdfexport.IsChecked)
        d["combinedpdf"] = bool(self.chbox_combinedpdf.IsChecked)
        d["dwgexport"] = bool(self.chbox_dwgexport.IsChecked)
        d["superdwg"] = bool(self.chbox_superdwg.IsChecked)
        d["dxfexport"] = bool(self.chbox_dxfexport.IsChecked)
        d["splitbyext"] = bool(self.chbox_splitbyext.IsChecked)
        d["dwgpackage"] = bool(self.chbox_dwgpackage.IsChecked)
        d["output"] = bool(self.chbox_output.IsChecked)
        d["messageboxes"] = bool(self.chbox_messageboxes.IsChecked)
        d["pdfengine"] = self.pdfengine_cb.SelectedItem or _ENGINE_NATIVE
        d["printername"] = self.printer_cb.SelectedItem or ""
        d["dwgsetup"] = self.dwgsetup_cb.SelectedItem or _DWG_SETUP_ACTIVE

    def export_settings(self):
        """dicprj as the export reads it: the current mode's file name and
        folder levels under the plain keys."""
        prj = dict(self.dicprj)
        prj["paranames"] = self.dicprj.get(_NAME_KEY[self.mode])
        prj["folder_hierarchy"] = self.dicprj.get(_FOLDER_KEY[self.mode]) or []
        return prj

    @property
    def hierarchy_items(self):
        return self._hierarchy_items

    # -- rows of the current mode -----------------------------------------------
    def _current(self):
        return self._options[self.mode] or []

    def _ticked(self):
        return [o for o in self._current() if o.state]

    def _read_values(self):
        """Reads the parameters of the current mode's items, once."""
        if self._options[self.mode] is None:
            self._options[self.mode] = [ViewOption(v) for v in _exportable_views(self.doc)]
        if self.mode not in self._params:
            names = set()
            kinds = self._kinds.setdefault(self.mode, {})
            for o in self._current():
                o.values = _element_values(o.item, kinds)
                names.update(o.values)
            self._params[self.mode] = sorted(names, key=lambda n: n.lower())
            saved = self.dicprj.get("columns_" + self.mode.lower()) or _DEFAULT_COLUMNS[self.mode]
            self._columns[self.mode] = [c for c in saved if c in names]

    def mode_changed(self, sender, args):
        if self._ready:
            self._set_mode("Views" if self.views_rb.IsChecked else "Sheets")

    def _set_mode(self, mode):
        if self._params:
            self._store_mode_lists()
        self.mode = mode
        self._ready = False
        (self.views_rb if mode == "Views" else self.sheets_rb).IsChecked = True
        self._chips = []
        self.search_tb.Text = u""
        self.picker_panel.Visibility = Visibility.Collapsed
        self._load_mode_lists()
        self._ready = True
        self._read_values()
        self.columns_ic.ItemsSource = [
            _Row(name=n, state=n in self._columns[mode]) for n in self._params[mode]]
        self._build_grid()
        self._refresh_chips()
        self._refresh_names_panel()
        self._refresh_folder_panel()
        self._update_status()

    # -- step 1: the grid ------------------------------------------------------
    def _build_grid(self):
        table = DataTable()
        table.Columns.Add("i", clr.GetClrType(int))
        table.Columns.Add("sel", clr.GetClrType(bool))
        table.Columns.Add("vis", clr.GetClrType(bool))
        columns = self._columns[self.mode]
        for k in range(len(columns)):
            table.Columns.Add("c{0}".format(k), clr.GetClrType(str))
        for i, o in enumerate(self._current()):
            row = table.NewRow()
            row["i"], row["sel"], row["vis"] = i, o.state, True
            for k, name in enumerate(columns):
                row["c{0}".format(k)] = o.values.get(name, u"")
            table.Rows.Add(row)
        self._table = table

        while self.list_lb.Columns.Count > 1:
            self.list_lb.Columns.RemoveAt(1)
        for k, name in enumerate(columns):
            column = DataGridTextColumn()
            column.Header = name
            column.Binding = Binding("c{0}".format(k))
            column.IsReadOnly = True
            self.list_lb.Columns.Add(column)
        self.list_lb.ItemsSource = table.DefaultView
        self._apply_filter()

    def _apply_filter(self):
        query = self.search_tb.Text or u""
        view = self._table.DefaultView
        view.RowFilter = ""
        options = self._current()
        for row in self._table.Rows:
            row["vis"] = print_core.matches(options[row["i"]].values, query, self._chips)
        view.RowFilter = "vis = True"
        self.empty_tb.Visibility = Visibility.Visible if view.Count == 0 else Visibility.Collapsed
        self.checkall_b.Content = u"Tick all {0} shown".format(view.Count)

    def _shown(self):
        return [self._current()[drv["i"]] for drv in self._table.DefaultView]

    def _sync_ticks(self):
        """Ticked items -> the grid's check boxes."""
        options = self._current()
        view = self._table.DefaultView
        view.RowFilter = ""
        for row in self._table.Rows:
            row["sel"] = options[row["i"]].state
        view.RowFilter = "vis = True"
        self._selection_changed()

    def _selection_changed(self):
        self._refresh_names_panel()
        self._refresh_folder_panel()
        self._update_status()

    def row_check_click(self, sender, args):
        drv = sender.DataContext
        self._current()[drv["i"]].state = bool(sender.IsChecked)
        self._selection_changed()

    def grid_key_down(self, sender, args):
        if args.Key != Key.Space:
            return
        picked = [self._current()[drv["i"]] for drv in self.list_lb.SelectedItems]
        if not picked:
            return
        state = not all(o.state for o in picked)
        for o in picked:
            o.state = state
        self._sync_ticks()
        args.Handled = True

    def check_all(self, sender, args):
        for o in self._shown():
            o.state = True
        self._sync_ticks()

    def uncheck_all(self, sender, args):
        for o in self._current():
            o.state = False
        self._sync_ticks()

    def search_txt_changed(self, sender, args):
        self.search_hint_tb.Visibility = (
            Visibility.Collapsed if self.search_tb.Text else Visibility.Visible)
        if not self._ready:
            return
        self._apply_filter()
        found = print_core.suggestions([o.values for o in self._current()], self.search_tb.Text)
        self.suggest_ic.ItemsSource = [
            _Row(label=u"{0} = {1}   ({2})".format(p, v, n), param=p, value=v) for p, v, n in found]
        self.suggest_pop.IsOpen = bool(found) and self.search_tb.IsKeyboardFocusWithin

    def suggestion_click(self, sender, args):
        picked = sender.DataContext
        chip = (picked.param, picked.value)
        if chip not in self._chips:
            self._chips.append(chip)
        self.suggest_pop.IsOpen = False
        self.search_tb.Text = u""
        self._refresh_chips()
        if picked.param not in self._columns[self.mode]:
            # show the column that is being filtered on
            self._columns[self.mode].append(picked.param)
            for row in self.columns_ic.ItemsSource:
                row.state = row.name in self._columns[self.mode]
            self.columns_ic.Items.Refresh()
            self._build_grid()
        else:
            self._apply_filter()

    def chip_click(self, sender, args):
        chip = sender.DataContext.chip
        self._chips = [c for c in self._chips if c != chip]
        self._refresh_chips()
        self._apply_filter()

    def clear_search(self, sender, args):
        self._chips = []
        self.search_tb.Text = u""
        self._refresh_chips()
        self._apply_filter()

    def _refresh_chips(self):
        self.chips_ic.ItemsSource = [
            _Row(label=u"{0}: {1}   ×".format(p, v), chip=(p, v)) for p, v in self._chips]

    def columns_click(self, sender, args):
        self.columns_pop.IsOpen = True

    def column_toggled(self, sender, args):
        row = sender.DataContext
        columns = self._columns[self.mode]
        if sender.IsChecked and row.name not in columns:
            columns.append(row.name)
        elif not sender.IsChecked and row.name in columns:
            columns.remove(row.name)
        self.dicprj["columns_" + self.mode.lower()] = list(columns)
        self._build_grid()

    def sets_click(self, sender, args):
        self.sets_pop.IsOpen = True

    def _apply_sheet_set(self, additive):
        ticked = [r.opt for r in self._sheet_set_rows if r.state]
        if not ticked:
            self.sheetset_status_tb.Text = u"Tick at least one sheet set first."
            return
        member_ids = set()
        for opt in ticked:
            member_ids |= opt.member_ids()
        matched = [o for o in self._current() if _eid(o.item.Id) in member_ids]
        if not matched:
            self.sheetset_status_tb.Text = u"The ticked set(s) hold no {0}.".format(self.mode.lower())
            return
        for o in self._current():
            in_set = _eid(o.item.Id) in member_ids
            o.state = (o.state or in_set) if additive else in_set
        self._sync_ticks()
        self.sheetset_status_tb.Text = u"{0} {1} {2}".format(
            u"Added" if additive else u"Ticked only", len(matched), self.mode.lower())

    def check_set_click(self, sender, args):
        self._apply_sheet_set(additive=True)

    def only_set_click(self, sender, args):
        self._apply_sheet_set(additive=False)

    # -- step 2: name system -----------------------------------------------------
    def _token_for_value(self, value):
        for lbl, val in _SEPARATOR_TOKENS + _KEYWORD_TOKENS:
            if val == value:
                return NamingToken(lbl, val)
        return NamingToken(value, value)

    def _file_names(self, options):
        paranames = [t.value for t in self._naming_tokens]
        prefix, suffix = self.tb_prefix.Text or u"", self.tb_suffix.Text or u""
        return [_file_name(o.item, paranames, prefix, suffix, self._naming_methods, i)
                for i, o in enumerate(options)]

    def _folders(self, options):
        return [folder_path_from_hierarchy(o.item, self._hierarchy_items) for o in options]

    def _sample(self):
        """The item the chips and the picker show values of."""
        options = self._ticked() or self._current()
        return options[0].item if options else None

    def _refresh_names_panel(self):
        # the names are only worked out while they are on screen
        if self.step != 2:
            return
        sample = self._sample()
        _lead, parts, separators, _tail = print_core.split_tokens(
            [t.value for t in self._naming_tokens])
        chips = []
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            gap = u"" if last else separators[i]
            value = name_from_paralist(sample, [part]) if sample is not None else u""
            chips.append(_Row(
                index=i, name=part, value=value or u"(empty)",
                separator=u"space" if gap == u" " else (gap or u"none"),
                gap=Visibility.Collapsed if last else Visibility.Visible))
        self.naming_seq_lb.ItemsSource = chips
        ticked = self._ticked()
        names = self._file_names(ticked)
        extension = (u".pdf" if self.chbox_pdfexport.IsChecked else
                     u".dwg" if (self.chbox_dwgexport.IsChecked or
                                 self.chbox_superdwg.IsChecked) else u"")
        self.example_tb.Text = (names[0] + extension if names
                                else u"Tick something in step 1 to see an example")
        self.names_title_tb.Text = u"All {0} file names".format(len(names))
        self.lb_txtbox_preview.Text = u"\n".join(names)

    def naming_text_changed(self, sender, args):
        if self._ready:
            self._refresh_names_panel()
            self._update_status()

    def _names_changed(self):
        self._refresh_names_panel()
        self._update_status()

    def _edit_name(self, change):
        """change(parts, separators) on the split file name, then redraw."""
        lead, parts, separators, tail = print_core.split_tokens(
            [t.value for t in self._naming_tokens])
        change(parts, separators)
        if not parts:
            lead = tail = u""
        self._naming_tokens = [self._token_for_value(v) for v in
                               print_core.join_tokens(lead, parts, separators, tail)]
        self._names_changed()

    def _add_part(self, value):
        def change(parts, separators):
            if parts:
                separators.append(u"_")
            parts.append(value)
        self._edit_name(change)

    def _remove_part(self, index):
        def change(parts, separators):
            parts.pop(index)
            if separators:
                separators.pop(min(index, len(separators) - 1))
        self._edit_name(change)

    def _move_part(self, index, target):
        """The separators stay in their gaps; only the parts change places."""
        def change(parts, separators):
            parts.insert(max(0, min(target, len(parts) - 1)), parts.pop(index))
        self._edit_name(change)

    def token_remove_click(self, sender, args):
        self._remove_part(sender.DataContext.index)

    def separator_click(self, sender, args):
        index = sender.DataContext.index

        def change(parts, separators):
            separators[index] = print_core.next_separator(separators[index])
        self._edit_name(change)

    def chips_key_down(self, sender, args):
        """Delete removes the selected chip, Ctrl+Left / Right moves it."""
        chip = sender.SelectedItem
        if chip is None:
            return
        by = {Key.Left: -1, Key.Right: 1}.get(args.Key)
        control = Keyboard.Modifiers == ModifierKeys.Control
        name_list = sender.Name == "naming_seq_lb"
        if args.Key == Key.Delete:
            if name_list:
                self._remove_part(chip.index)
            else:
                self._hierarchy_items.remove(chip)
                self._folders_changed()
        elif by is not None and control:
            if name_list:
                self._move_part(chip.index, chip.index + by)
            elif _move(self._hierarchy_items, chip, by):
                self._folders_changed()
        else:
            return
        args.Handled = True

    # -- step 2: the parameter picker ------------------------------------------
    def open_name_picker(self, sender, args):
        self._open_picker("name")

    def open_folder_picker(self, sender, args):
        self._open_picker("folder")

    def _open_picker(self, target):
        self._picker_target = target
        self.picker_title_tb.Text = (u"Add to the file name" if target == "name"
                                     else u"Add a folder level")
        self._ready = False
        self.picker_search_tb.Text = u""
        self._ready = True
        self.picker_panel.Visibility = Visibility.Visible
        self._fill_picker()
        self.picker_search_tb.Focus()

    def _picker_rows(self):
        """Parameters of this mode, filtered: shared first, then project,
        then built-in. A file name can also take the date and time."""
        kinds = self._kinds.get(self.mode, {})
        sample = self._sample()
        rows = []
        for name in self._params.get(self.mode, []):
            if self._picker_target == "folder" and any(
                    h.name == name for h in self._hierarchy_items):
                pass
            else:
                value = u""
                if sample is not None:
                    value = _lookup_param_value(sample, name)
                    value = u"" if value is None else u"{0}".format(value)
                rows.append(_Row(label=name, key=name, kind=kinds.get(name, "Built-in"),
                                 value=value))
        order = {"Shared": 0, "Project": 1, "Built-in": 2, "Date": 3}
        if self._picker_target == "name" and sample is not None:
            for key in (u"date", u"time"):
                rows.append(_Row(label=u"Today's {0}".format(key), key=key, kind="Date",
                                 value=name_from_paralist(sample, [key])))
        return sorted(rows, key=lambda r: (order[r.kind], r.label.lower()))

    def _fill_picker(self):
        rows = self._picker_rows()
        text = (self.picker_search_tb.Text or u"").lower()
        rows = [r for r in rows if text in r.label.lower() or text in r.value.lower()]
        if self.picker_empty_cb.IsChecked:
            rows = [r for r in rows if r.value]
        for kind, button in (("All", self.kind_all_b), ("Shared", self.kind_shared_b),
                             ("Project", self.kind_project_b), ("Built-in", self.kind_builtin_b)):
            count = len(rows) if kind == "All" else sum(1 for r in rows if r.kind == kind)
            button.Content = u"{0} ({1})".format(kind, count)
            chosen = kind == self._picker_kind
            button.FontWeight = FontWeights.Bold if chosen else FontWeights.Normal
            button.Opacity = 1.0 if chosen else 0.6
        if self._picker_kind != "All":
            rows = [r for r in rows if r.kind == self._picker_kind]
        self.picker_ic.ItemsSource = rows
        self.picker_none_tb.Visibility = Visibility.Collapsed if rows else Visibility.Visible

    def picker_changed(self, sender, args):
        if self._ready:
            self._fill_picker()

    def picker_option(self, sender, args):
        self._fill_picker()

    def kind_click(self, sender, args):
        self._picker_kind = sender.Tag
        self._fill_picker()

    def _pick(self, row):
        self.picker_panel.Visibility = Visibility.Collapsed
        if self._picker_target == "name":
            self._add_part(row.key)
        else:
            self._hierarchy_items.append(HierarchyLevelItem(row.key, True))
            self._folders_changed()

    def picker_add(self, sender, args):
        self._pick(sender.DataContext)

    def picker_close(self, sender, args):
        self.picker_panel.Visibility = Visibility.Collapsed

    def picker_key_down(self, sender, args):
        if args.Key == Key.Escape:
            self.picker_close(None, None)
            args.Handled = True
        elif args.Key == Key.Return and self.picker_search_tb.IsKeyboardFocused:
            rows = list(self.picker_ic.ItemsSource or [])
            if rows:
                self._pick(rows[0])
            args.Handled = True

    def advanced_rename_click(self, sender, args):
        options = self._ticked() or self._current()
        sample = (u"{0}{1}{2}".format(
            self.tb_prefix.Text or u"",
            name_from_paralist(options[0].item, [t.value for t in self._naming_tokens]),
            self.tb_suffix.Text or u"") if options else u"Sheet-A101")
        methods = rp_dialog.show(sample_name=sample, initial_methods=self._naming_methods)
        if methods is not None:
            self._naming_methods = methods
            self._names_changed()

    # -- step 2: folder system -----------------------------------------------------
    def _format_roots(self):
        """The top folders the ticked formats write their per-item files to."""
        split = bool(self.chbox_splitbyext.IsChecked)
        roots = []
        if self.chbox_pdfexport.IsChecked:
            if self.chbox_combinedpdf.IsChecked:
                roots.append(os.path.join(u"PDF", u"Separated"))
            else:
                roots.append(u"PDF" if split else u"")
        for box, name in ((self.chbox_dwgexport, u"DWG"), (self.chbox_superdwg, u"Super DWG"),
                          (self.chbox_dxfexport, u"DXF")):
            if box.IsChecked:
                roots.append(name if split else u"")
        unique = []
        for r in roots:
            if r not in unique:
                unique.append(r)
        return unique

    def _refresh_folder_panel(self):
        if self.step != 2:
            return
        known = self._params.get(self.mode, [])
        sample = self._sample()
        for h in self._hierarchy_items:
            h.label = h.name if h.name in known else u"{0} (not in this model)".format(h.name)
            h.value = (folder_path_from_hierarchy(sample, [HierarchyLevelItem(h.name)])
                       if sample is not None else u"")
        self.hierarchy_lb.ItemsSource = None
        self.hierarchy_lb.ItemsSource = list(self._hierarchy_items)
        ticked = self._ticked()
        pairs = list(zip(self._folders(ticked), self._file_names(ticked)))
        self.lb_txtbox_folderpreview.Text = (
            u"\n".join(print_core.folder_tree(pairs, self._format_roots() or [u""]))
            if ticked else u"Nothing ticked in step 1")

    def _folders_changed(self):
        self._refresh_folder_panel()
        self._update_status()

    def level_remove_click(self, sender, args):
        self._hierarchy_items.remove(sender.DataContext)
        self._folders_changed()

    def hierarchy_level_toggled(self, sender, args):
        self._folders_changed()

    def options_changed(self, sender, args):
        if self._ready:
            self._refresh_folder_panel()
            self._refresh_summary()
            self._update_status()

    # -- step 2: drag to reorder -----------------------------------------------
    def drag_mouse_down(self, sender, args):
        self._drag_start = args.GetPosition(None)
        container = _container_at(sender, args.GetPosition(sender))
        self._drag_item = container.DataContext if container is not None else None

    def drag_mouse_move(self, sender, args):
        if (self._drag_item is None or args.LeftButton != MouseButtonState.Pressed):
            return
        pos = args.GetPosition(None)
        if (abs(pos.X - self._drag_start.X) < _DRAG_THRESHOLD and
                abs(pos.Y - self._drag_start.Y) < _DRAG_THRESHOLD):
            return
        data = DataObject()
        data.SetData("deeItem", self._drag_item)
        self._drag_item = None
        try:
            DragDrop.DoDragDrop(sender, data, DragDropEffects.Move)
        except Exception:
            pass

    def _drop(self, listbox, items, args, sideways):
        if not args.Data.GetDataPresent("deeItem"):
            return False
        item = args.Data.GetData("deeItem")
        if item not in items:
            return False
        index = _drop_target_index(listbox, args.GetPosition(listbox), sideways)
        source = items.index(item)
        items.pop(source)
        if index > source:
            index -= 1
        items.insert(max(0, min(index, len(items))), item)
        args.Handled = True
        return True

    def naming_seq_drop(self, sender, args):
        if not args.Data.GetDataPresent("deeItem"):
            return
        source = args.Data.GetData("deeItem").index
        target = _drop_target_index(self.naming_seq_lb, args.GetPosition(self.naming_seq_lb), True)
        if target > source:
            target -= 1
        args.Handled = True
        self._move_part(source, target)

    def hierarchy_drop(self, sender, args):
        if self._drop(self.hierarchy_lb, self._hierarchy_items, args, False):
            self._folders_changed()

    # -- step 3 ------------------------------------------------------------------
    def _refresh_summary(self):
        if self.step != 3:
            return
        ticked = self._ticked()
        self._collect_settings()
        formats = u", ".join(_format_names(self.dicdlg)) or u"none"
        self.summary_lv.ItemsSource = [
            _Row(folder=f or u"(output folder)", name=n, formats=formats)
            for f, n in zip(self._folders(ticked), self._file_names(ticked))]

    def _sync_output_ui(self):
        acc = bool(self.out_acc_rb.IsChecked)
        self.out_local_panel.Visibility = Visibility.Collapsed if acc else Visibility.Visible
        last = self.dicdlg.get("acc_output")
        self.out_acc_tb.Visibility = Visibility.Visible if acc else Visibility.Collapsed
        self.out_acc_tb.Text = (
            u"Last folder: {0}. After Export you can use it, add a new folder in it, "
            u"or pick another.".format(acc_upload.dest_label(last)) if last else
            u"You pick the hub, project and folder after Export, and can add a new "
            u"folder there.")

    def outdest_changed(self, sender, args):
        if self._ready:
            self._sync_output_ui()
            self._update_status()

    def selectprintfilepath_click(self, sender, args):
        dlg = FolderBrowserDialog()
        dlg.Description = "Select output folder for DeePrinter exports"
        if dlg.ShowDialog() == DialogResult.OK:
            self.lb_printfilepath.Text = dlg.SelectedPath
            self._update_status()

    # -- steps and the bottom bar ----------------------------------------------
    def step_click(self, sender, args):
        self._show_step(int(sender.Tag))

    def next_click(self, sender, args):
        self._show_step(min(3, self.step + 1))

    def back_click(self, sender, args):
        self._show_step(max(1, self.step - 1))

    def _show_step(self, step):
        self.step = step
        for n, page, button in ((1, self.page1, self.step1_b), (2, self.page2, self.step2_b),
                                (3, self.page3, self.step3_b)):
            page.Visibility = Visibility.Visible if n == step else Visibility.Collapsed
            button.FontWeight = FontWeights.Bold if n == step else FontWeights.Normal
            button.Opacity = 1.0 if n == step else 0.65
        self.back_b.Visibility = Visibility.Visible if step > 1 else Visibility.Collapsed
        self.next_b.Visibility = Visibility.Visible if step < 3 else Visibility.Collapsed
        self.select_b.Visibility = Visibility.Visible if step == 3 else Visibility.Collapsed
        self.schedule_b.Visibility = Visibility.Visible if step == 3 else Visibility.Collapsed
        self._refresh_names_panel()
        self._refresh_folder_panel()
        self._refresh_summary()
        self._update_status()

    def _problem(self):
        """Why the export cannot start, or an empty string."""
        ticked = self._ticked()
        if not ticked:
            return u"Tick something in step 1."
        self._collect_settings()
        if not _format_names(self.dicdlg):
            return u"Tick at least one format in step 3."
        per_item = any(self.dicdlg.get(k) for k in ("pdfexport", "dwgexport", "superdwg", "dxfexport"))
        if per_item:
            repeated = print_core.repeated_names(
                zip(self._folders(ticked), self._file_names(ticked)))
            if repeated:
                return (u"{0} file name(s) repeat in the same folder and would overwrite each "
                        u"other - add a part that differs in step 2.".format(repeated))
        d = self.dicdlg
        if not d.get("output_acc") and not os.path.isdir(d.get("printfilepath") or u""):
            return u"Pick an output folder in step 3."
        if ((d.get("pdfexport") or d.get("combinedpdf")) and d.get("pdfengine") == _ENGINE_PRINTER
                and not d.get("printername")):
            return u"Pick a printer in step 3, or switch back to the Native engine."
        return u""

    def _update_status(self):
        count, total = len(self._ticked()), len(self._current())
        self.sheetcount_tb.Text = u"{0} of {1} {2} ticked".format(count, total, self.mode.lower())
        problem = self._problem()
        self.status_tb.Text = problem if (self.step > 1 or not count) else u""
        self.next_b.IsEnabled = bool(count)
        self.select_b.IsEnabled = not problem
        self.schedule_b.IsEnabled = bool(count)
        self.select_b.Content = u"Export {0} {1}".format(count, self.mode.lower())

    # -- presets ---------------------------------------------------------------
    def _preset_combo(self, kind):
        return {"name": self.name_preset_cb, "folder": self.folder_preset_cb,
                "export": self.export_preset_cb}[kind]

    def _refresh_preset_lists(self, kind=None, selected=None):
        ready, self._ready = self._ready, False
        for k in ([kind] if kind else print_core.PRESET_KINDS):
            combo = self._preset_combo(k)
            names = sorted(self._presets[k], key=lambda n: n.lower())
            combo.ItemsSource = names
            if selected in names:
                combo.SelectedItem = selected
        self._ready = ready

    def _preset_from_window(self, kind):
        self._collect_settings()
        if kind == "name":
            return dict((k, self.dicprj[k]) for k in _NAME_PRESET_KEYS if k in self.dicprj)
        if kind == "folder":
            settings = dict((k, self.dicprj[k]) for k in _FOLDER_PRESET_KEYS if k in self.dicprj)
            settings["splitbyext"] = self.dicdlg["splitbyext"]
            return settings
        return dict((k, self.dicdlg[k]) for k in _EXPORT_PRESET_KEYS)

    def preset_changed(self, sender, args):
        if not self._ready or sender.SelectedItem is None:
            return
        kind = sender.Tag
        settings = self._presets[kind].get(sender.SelectedItem)
        if settings is None:
            return
        self._collect_settings()
        if kind == "name":
            self.dicprj.update(settings)
        elif kind == "folder":
            for key in _FOLDER_PRESET_KEYS:
                if key in settings:
                    self.dicprj[key] = settings[key]
            self.dicdlg["splitbyext"] = settings.get("splitbyext", False)
        else:
            self.dicdlg.update(settings)
        self._ready = False
        self._apply_settings()
        self._ready = True
        self._show_step(self.step)

    def _write_presets(self):
        if not self._presets_writable:
            forms.alert(u"The preset file could not be read when the window opened, so it is "
                        u"left untouched:\n{0}".format(_PRESETS_FILE))
            return False
        try:
            print_core.save_presets(_PRESETS_FILE, self._presets)
            return True
        except Exception as e:
            forms.alert(u"Could not save the presets:\n{0}".format(e))
            return False

    def preset_save_click(self, sender, args):
        kind = sender.Tag
        name = forms.ask_for_string(
            default=self._preset_combo(kind).SelectedItem or u"",
            prompt=u"Name of this {0} preset:".format(_PRESET_TITLE[kind].lower()),
            title="DeePrinter")
        name = (name or u"").strip()
        if not name:
            return
        if name in self._presets[kind] and not forms.alert(
                u"Replace the preset '{0}'?".format(name), yes=True, no=True):
            return
        self._presets[kind][name] = self._preset_from_window(kind)
        if self._write_presets():
            self._refresh_preset_lists(kind, name)

    def preset_delete_click(self, sender, args):
        kind = sender.Tag
        name = self._preset_combo(kind).SelectedItem
        if not name or not forms.alert(u"Delete the preset '{0}'?".format(name), yes=True, no=True):
            return
        self._presets[kind].pop(name, None)
        if self._write_presets():
            self._refresh_preset_lists(kind)

    def export_presets_click(self, sender, args):
        """Export of one part (or of all): what is on screen now, and every
        saved preset of that part."""
        part = sender.Tag
        kinds = print_core.PRESET_KINDS if part == "all" else (part,)
        self._current_setups = {}
        rows = []
        for k in kinds:
            title = _PRESET_TITLE[k]
            saved = self._presets[k]
            now = self._preset_from_window(k)
            selected = self._preset_combo(k).SelectedItem
            name = u"{0} setup".format(self.doc.Title)
            while name in saved:
                name += u" (current)"
            self._current_setups[k] = (name, now)
            rows.append(_Row(kind=k, name=name, current=True, state=saved.get(selected) != now,
                             label=u"{0}: what is on screen now, as '{1}'".format(title, name)))
            rows += [_Row(kind=k, name=n, current=False, state=True,
                          label=u"{0}: {1}".format(title, n))
                     for n in sorted(saved, key=lambda x: x.lower())]
        self._preset_rows = rows
        self._preset_part = part
        self.preset_rows_ic.ItemsSource = rows
        self.preset_title_tb.Text = (u"Export all presets to a file" if part == "all" else
                                     u"Export {0} presets to a file".format(_PRESET_TITLE[part]))
        self.preset_panel.Visibility = Visibility.Visible

    def write_preset_file(self, path):
        """The ticked rows of the export panel, into `path`."""
        presets = dict((k, dict(v)) for k, v in self._presets.items())
        picked = []
        for r in self._preset_rows:
            if r.state:
                if r.current:
                    presets[r.kind][r.name] = self._current_setups[r.kind][1]
                picked.append((r.kind, r.name))
        print_core.export_presets(path, presets, picked)

    def preset_panel_cancel(self, sender, args):
        self.preset_panel.Visibility = Visibility.Collapsed

    def preset_panel_export(self, sender, args):
        if not any(r.state for r in self._preset_rows):
            forms.alert(u"Tick at least one line.")
            return
        dlg = SaveFileDialog()
        dlg.Filter = "DeePrinter presets (*.json)|*.json"
        dlg.FileName = ("DeePrinter_presets.json" if self._preset_part == "all" else
                        "DeePrinter_{0}_presets.json".format(self._preset_part))
        if dlg.ShowDialog() != DialogResult.OK:
            return
        try:
            self.write_preset_file(dlg.FileName)
        except Exception as e:
            forms.alert(u"Could not write the file:\n{0}".format(e))
            return
        self.preset_panel.Visibility = Visibility.Collapsed

    def import_presets_click(self, sender, args):
        dlg = OpenFileDialog()
        dlg.Filter = "DeePrinter presets (*.json)|*.json"
        if dlg.ShowDialog() != DialogResult.OK:
            return
        self.read_preset_file(dlg.FileName, sender.Tag)

    def read_preset_file(self, path, part):
        """Imports a file into one part (or all). From a part's own button
        the imported preset is applied straight away."""
        kinds = print_core.PRESET_KINDS if part == "all" else (part,)
        try:
            found = print_core.file_kinds(path)
            added = print_core.import_presets(path, self._presets, kinds)
        except Exception as e:
            forms.alert(u"Could not import:\n{0}".format(e))
            return
        if not any(k in found for k in kinds):
            forms.alert(u"That file has no {0} presets. It holds: {1}.".format(
                _PRESET_TITLE.get(part, u""),
                u", ".join(_PRESET_TITLE[k] for k in found) or u"nothing"))
            return
        if added and not self._write_presets():
            return
        self._refresh_preset_lists()
        if part != "all" and added:
            self._preset_combo(part).SelectedItem = added[0][1]
        forms.alert(
            u"Imported:\n" + u"\n".join(u"{0}: {1}".format(_PRESET_TITLE[k], n) for k, n in added)
            if added else u"You already have every preset in that file.")

    # -- persistence, schedule, export ----------------------------------------
    def savesettings_click(self, sender, args):
        self._collect_settings()
        try:
            print_core.write_json(_prj_dlg_file(self.doc), self.dicprj)
            print_core.write_json(_DLGVAL_FILE, self.dicdlg)
        except Exception as e:
            MessageBox.Show(u"Could not save settings: {0}".format(e))
            return
        self.status_tb.Text = u"Settings saved."

    def schedule_click(self, sender, args):
        """Same settings as Export, run later by DeeSchedule. With ACC output
        the window closes first, so the ACC folder is picked with no window
        open (main() calls schedule_now())."""
        self._collect_settings()
        if self.dicdlg.get("output_acc"):
            if not self._schedule_checks():
                return
            self.want_schedule = True
            self.Close()
            return
        self.schedule_now()

    def _schedule_checks(self):
        if not self._ticked():
            forms.alert("Tick what to export first.")
            return False
        if not _format_names(self.dicdlg):
            forms.alert("Nothing to export - tick PDF, Combined PDF, DWG, Super DWG, and/or DXF.")
            return False
        return True

    def schedule_now(self):
        import dee_schedule_ui
        if not self._schedule_checks():
            return
        items = [o.item for o in self._ticked()]
        formats = _format_names(self.dicdlg)
        uses_printer = (self.dicdlg.get("pdfengine") == _ENGINE_PRINTER
                        and ("PDF" in formats or "Combined PDF" in formats))
        if uses_printer and not self.dicdlg.get("printername"):
            forms.alert("Pick a printer in step 3, or switch back to the Native engine.")
            return
        noun = self.mode.lower()[:-1]
        extras = [] if self.mode == "Views" else [
            ("all_sheets", "Export every sheet in the model, including sheets added later",
             False, "Off: only the sheets that are ticked now.")]
        dee_schedule_ui.schedule_doc(
            "DeePrinter", __revit__, self.doc,
            {"sheets": [[s.UniqueId, _item_label(s)] for s in items],
             "dicprj": self.export_settings(), "dicdlg": self.dicdlg},
            name=u"{0} - {1}".format(self.doc.Title, " + ".join(formats)),
            summary=u"{0} {1}(s) to {2}".format(len(items), noun, ", ".join(formats)),
            output=self.dicdlg.get("printfilepath") or "",
            extras=extras,
            note=u" ".join(filter(None, [
                (u"Every run saves the files in the output folder below and uploads them to ACC: "
                 u"{0}. It uses your saved Autodesk sign-in; open any ACC tool now and then to "
                 u"keep it alive. Pick a folder on this PC for the output.".format(
                     acc_upload.dest_label(self.dicdlg["acc_output"]))
                 if self.dicdlg.get("output_acc") else ""),
                (u"This task prints through '{0}'. If that printer asks for a file name, the "
                 u"run waits for someone to answer.".format(self.dicdlg.get("printername"))
                 if uses_printer else "")])))

    def button_select(self, sender, args):
        problem = self._problem()
        if problem:
            self.status_tb.Text = problem
            return
        self.response = [o.item for o in self._ticked()]
        self.Close()


# ── export helpers ──────────────────────────────────────────────────────────

def _force_merged_views(options):
    """MergedViews=True is the API side of UNchecking "Export views on
    sheets and links as external references" in Revit's DWG/DXF export
    setup. With it False, every viewport on a sheet exports as its own
    DWG that the sheet file merely xrefs - a folder full of fragment
    files instead of one drawing. DeePrinter always wants one flat,
    self-contained file per sheet regardless of what the project's
    export setup says, so this is forced, not optional."""
    try:
        options.MergedViews = True
    except Exception:
        pass
    return options


def _list_dwg_setup_names(doc):
    """Names of every DWG/DXF export setup saved in this project (Manage >
    Additional Settings > Export Setups DWG/DXF), sorted for the picker."""
    names = []
    try:
        for s in FilteredElementCollector(doc).OfClass(ExportDWGSettings):
            try:
                if s.Name:
                    names.append(s.Name)
            except Exception:
                pass
    except Exception:
        pass
    return sorted(set(names), key=lambda n: n.lower())


def _find_dwg_setup(doc, name):
    """The saved export setup called `name`, or None when `name` is empty,
    the "project's active setup" choice, or no longer exists."""
    if not name or name == _DWG_SETUP_ACTIVE:
        return None
    try:
        for s in FilteredElementCollector(doc).OfClass(ExportDWGSettings):
            try:
                if s.Name == name:
                    return s
            except Exception:
                pass
    except Exception:
        pass
    return None


def _get_dwg_options(doc, setup_name=None):
    """DWGExportOptions for the export setup picked in the window. With no
    pick (or "project's active setup") it follows the setup Revit itself
    has active, as before; a picked name that is missing from this model
    falls back to that too - the caller can tell via _find_dwg_setup."""
    chosen = _find_dwg_setup(doc, setup_name)
    if chosen is not None:
        return _force_merged_views(chosen.GetDWGExportOptions())
    first_setting = FilteredElementCollector(doc).OfClass(ExportDWGSettings).FirstElement()
    if not first_setting:
        return None
    try:
        active = first_setting.GetActivePredefinedSettings(doc)
    except Exception:
        active = None
    options = active.GetDWGExportOptions() if active else first_setting.GetDWGExportOptions()
    return _force_merged_views(options)


def _export_dwg(doc, sheet, filename, folder, dwg_options, package=False):
    """Returns (images, note) from dee_export_package: with `package` on, a
    sheet that has images is kept together with them in its own folder."""
    ids = List[ElementId]()
    ids.Add(sheet.Id)

    def _do(target):
        if not doc.Export(target, filename, ids, dwg_options):
            raise Exception("Document.Export (DWG) returned False")
    return dee_export_package.export_with_images(_do, folder, filename, package)


def _get_dxf_options(doc, setup_name=None):
    """Revit's UI groups DWG and DXF setups together under one dialog
    (Manage > Additional Settings > Export Setups DWG/DXF), and the same
    ExportDWGSettings element exposes GetDXFExportOptions() alongside
    GetDWGExportOptions() (checked against RevitAPI 2021/2024/2026). So DXF
    follows the same export setup picked for DWG: `setup_name` is that
    pick, and "project's active setup" / a name missing from this model
    falls back to the active setup. Falls back to a bare DXFExportOptions()
    only if the project has no export setups at all.

    DXFExportOptions has no MergedViews property (DWGExportOptions does),
    so _force_merged_views cannot apply here: whether DXF sheets come out
    as one file or as xref'd per-view fragments is the setup's own
    "Export views on sheets and links as external references" checkbox."""
    chosen = _find_dwg_setup(doc, setup_name)
    if chosen is not None:
        try:
            return _force_merged_views(chosen.GetDXFExportOptions())
        except Exception:
            pass
    first_setting = FilteredElementCollector(doc).OfClass(ExportDWGSettings).FirstElement()
    if first_setting is not None:
        try:
            active = first_setting.GetActivePredefinedSettings(doc)
        except Exception:
            active = None
        source = active if active else first_setting
        try:
            return _force_merged_views(source.GetDXFExportOptions())
        except Exception:
            pass
    return _force_merged_views(DXFExportOptions())


def _export_dxf(doc, sheet, filename, folder, dxf_options, package=False):
    """Same as _export_dwg, for DXF."""
    ids = List[ElementId]()
    ids.Add(sheet.Id)

    def _do(target):
        if not doc.Export(target, filename, ids, dxf_options):
            raise Exception("Document.Export (DXF) returned False")
    return dee_export_package.export_with_images(_do, folder, filename, package)


def _export_pdf(doc, sheet, filename, folder):
    options = PDFExportOptions()
    options.FileName = filename
    options.Combine = True
    ids = List[ElementId]()
    ids.Add(sheet.Id)
    if not doc.Export(folder, ids, options):
        raise Exception("Document.Export (PDF) returned False")


def _export_pdf_combined(doc, sheets, filename, folder):
    """One multi-page PDF of all given sheets. Page order follows the
    order of `sheets` (the checked list is already sorted by sheet
    number). The per-sheet naming tokens are parameter-driven and don't
    apply to a multi-sheet file, so the combined file gets its own
    <Project>_<date>_<time> name built by the caller."""
    options = PDFExportOptions()
    options.FileName = filename
    options.Combine = True
    ids = List[ElementId]()
    for sheet in sheets:
        ids.Add(sheet.Id)
    if not doc.Export(folder, ids, options):
        raise Exception("Document.Export (combined PDF) returned False")


def list_installed_printers():
    """Every printer Windows currently knows about - real hardware,
    network printers, and virtual "print to file" drivers alike. Plain
    .NET enumeration, no admin rights needed."""
    try:
        return [str(name) for name in PrinterSettings.InstalledPrinters]
    except Exception:
        return []


def _print_pdf_via_system_printer(doc, sheets, filename, folder, printer_name):
    """One PDF - a single sheet, or several combined into one file -
    produced through a real Windows printer DRIVER via
    PrintManager.SubmitPrint(), instead of the native Export API
    _export_pdf/_export_pdf_combined use. Exists for print setups or
    paper handling that only the classic Print dialog route reproduces
    exactly, or to send straight to a physical plotter.

    Always drives CombinedFile=True with an explicit ViewSet, even for
    ONE sheet - that is what keeps DeePrinter's own file name (tokens,
    prefix/suffix) in full control of the output path; CombinedFile=
    False makes Revit invent its own per-view file names instead,
    which would silently break the naming feature for this engine.

    IMPORTANT (also shown in the dialog itself): many VIRTUAL PDF
    printer drivers (Adobe PDF, Microsoft Print to PDF) pop up their
    own Save-As dialog for every print job, which the Revit API cannot
    see or answer - a batch run through such a driver hangs on the
    very first sheet, waiting on a dialog nothing is watching. Only a
    driver already configured for silent, path-specified output (most
    real plotters are inherently silent; PDFCreator/Bluebeam can be set
    up with an Auto-Save profile) is safe here. This exact failure mode
    is why DeePrinter's DEFAULT engine bypasses printer drivers
    entirely - see _export_pdf's own docstring.

    --------------------------------------------------------------
    NEEDS LIVE-REVIT VERIFICATION (per this codebase's convention)
    --------------------------------------------------------------
    SelectNewPrintDriver's exact reset behaviour on properties set
    before it is called (they are set AFTER here, which the API docs
    say is required); and whether PrintManager.Apply()/SubmitPrint()
    genuinely need no open Transaction (documented as not modifying
    the model, but never exercised live in this codebase). SubmitPrint
    itself returns nothing, so the file-existence check below is the
    only confirmation available from the API side - a misconfigured
    driver can "succeed" here with no file ever written."""
    pm = doc.PrintManager
    pm.SelectNewPrintDriver(printer_name)
    pm.PrintRange = PrintRange.Select
    viewset = ViewSet()
    for s in sheets:
        viewset.Insert(s)
    pm.ViewSheetSetting.CurrentViewSheetSet.Views = viewset
    pm.CombinedFile = True
    pm.PrintToFile = True
    full_path = os.path.join(folder, filename + ".pdf")
    pm.PrintToFileName = full_path
    pm.Apply()
    pm.SubmitPrint()
    if not os.path.isfile(full_path):
        raise Exception(
            "No file appeared after printing - '{0}' may be waiting on its "
            "own Save dialog (turn off 'prompt for filename' in the "
            "printer's own properties, or pick a silent driver)".format(
                printer_name))


from dee_ui import SafeProgress as _SafeProgress


def _format_names(dicdlg):
    return [label for key, label in (
        ("pdfexport", "PDF"), ("combinedpdf", "Combined PDF"),
        ("dwgexport", "DWG"), ("superdwg", "Super DWG"),
        ("dxfexport", "DXF")) if dicdlg.get(key)]


def _snapshot_files(folder):
    """{path: (modified, size)} of every file under a folder."""
    found = {}
    for root, _dirs, names in os.walk(folder):
        for name in names:
            path = os.path.join(root, name)
            try:
                found[path] = (os.path.getmtime(path), os.path.getsize(path))
            except OSError:
                pass
    return found


def _upload_new(uploader, folder, before, all_results, pb=None):
    """Uploads every file under `folder` that is new or changed since the
    `before` snapshot, adding one result row per file. Exports are written
    to disk first because Revit can only export there."""
    after = _snapshot_files(folder)
    paths = sorted(p for p in after if after[p] != before.get(p))
    if not paths:
        return
    uploader.progress_bar = pb
    try:
        for i, path in enumerate(paths):
            if pb is not None:
                try:
                    pb.update_progress(i, len(paths))
                except Exception:
                    pass
            ok, detail = uploader.upload(path)
            all_results.append((os.path.relpath(path, folder), [(detail, ok)]))
    finally:
        uploader.progress_bar = None


def _save_dlg(dicdlg):
    try:
        print_core.write_json(_DLGVAL_FILE, dicdlg)
    except Exception:
        pass


def _retry_uploads(uploader, all_results):
    """Offers to upload again what could not be saved on ACC."""
    import acc_auth
    while uploader.failed:
        if not forms.alert(
                u"{0} file(s) were exported but could not be saved on ACC:\n\n{1}\n\n"
                u"Try again now?".format(len(uploader.failed), uploader.failed[0][1]),
                title="DeePrinter", yes=True, no=True):
            return
        skip = False
        try:
            acc_auth.get_access_token(account=uploader.dest.get("account") or None,
                                      scope=acc_auth.SCOPE_CREATE)
        except Exception as e:
            forms.alert(u"Authentication failed:\n{0}".format(e), title="DeePrinter")
            skip = True
        if skip:
            continue
        for old_detail, ok, detail in uploader.retry():
            for i, (label, steps) in enumerate(all_results):
                all_results[i] = (label, [(detail, ok) if d == old_detail else (d, o)
                                          for d, o in steps])


def _exported_detail(fmt, filename, images):
    """Result line for one exported CAD file; names the images that were
    kept with it when the sheet was packaged."""
    ext = fmt.lower()
    if images:
        return u"{0} exported as '{1}.{2}', packaged with {3} image file(s) in its own folder '{1}'".format(
            fmt, filename, ext, len(images))
    return u"{0} exported as '{1}.{2}'".format(fmt, filename, ext)


def _replace_file(src, dst):
    if os.path.exists(dst):
        os.remove(dst)
    shutil.move(src, dst)


def _unique_dir(folder, name):
    path = os.path.join(folder, name)
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, u"{0} ({1})".format(name, n))
        n += 1
    return path


def _finish_super(entry, res):
    """Settles one Super DWG once AutoCAD has been through it. Fully
    embedded: the single file goes to its final place and the staging
    folder (the plain DWG and Revit's loose image files) is deleted.
    Anything less - AutoCAD failed, or an image could not be embedded -
    keeps the plain DWG together with its images in a folder named after
    the sheet, so the export is never lost and its image links still work."""
    steps, stage, out = entry["steps"], entry["stage"], entry["out"]
    if res.get("ok") and not res.get("left_linked") and os.path.isfile(out):
        try:
            _replace_file(out, entry["final"])
            shutil.rmtree(stage, ignore_errors=True)
            detail = u"Super DWG exported as '{0}.dwg' - {1} image(s) embedded".format(
                entry["name"], res.get("embedded", 0))
            if res.get("xrefs_bound"):
                detail += u", {0} xref(s) bound".format(res["xrefs_bound"])
            steps.append((detail, True))
            return
        except Exception as e:
            res = {"message": u"could not save the final file: {0}".format(e)}
    why = res.get("message") or u"unknown reason"
    try:
        if os.path.isfile(out):
            os.remove(out)
        keep = _unique_dir(entry["folder"], entry["name"])
        os.rename(stage, keep)
        steps.append((u"Super DWG FAILED: {0}. The normal DWG and its images were "
                      u"kept together in folder '{1}'".format(why, os.path.basename(keep)), False))
    except Exception as e:
        steps.append((u"Super DWG FAILED: {0} (files left in '{1}': {2})".format(
            why, stage, e), False))


def _run_export(doc, title, sheets_to_export, dicprj, dicdlg, hierarchy_items,
                base_folder, dwg_options, pb, all_results, note=None):
    """The export itself - the same code behind the EXPORT button and a
    scheduled run. Appends (label, [(detail, ok), ...]) to all_results.
    dwg_options None skips DWG and Super DWG; `title` names the combined
    PDF."""
    do_pdf = bool(dicdlg.get("pdfexport"))
    combined_pdf = bool(dicdlg.get("combinedpdf"))
    do_dwg = bool(dicdlg.get("dwgexport")) and dwg_options is not None
    do_super = bool(dicdlg.get("superdwg")) and dwg_options is not None
    super_jobs = []
    if do_super and not dee_super_dwg.find_autocad():
        all_results.append(("Super DWG", [(
            u"Skipped: full AutoCAD (not AutoCAD LT) is not installed on this PC", False)]))
        do_super = False
    do_dxf = bool(dicdlg.get("dxfexport"))
    split_by_ext = bool(dicdlg.get("splitbyext"))
    package_images = bool(dicdlg.get("dwgpackage"))
    pdf_engine = dicdlg.get("pdfengine", _ENGINE_NATIVE)
    printer_name = dicdlg.get("printername", "")
    raw_paranames = dicprj.get("paranames", DEFAULT_PARANAMES)
    paranames = raw_paranames if isinstance(raw_paranames, list) else raw_paranames.split(",")
    name_prefix = dicprj.get("prefix", "") or ""
    name_suffix = dicprj.get("suffix", "") or ""
    naming_methods = dicprj.get("naming_methods") or DEFAULT_METHODS()

    # _get_dxf_options always returns a usable DXFExportOptions - falling
    # back to bare defaults if this project has no explicit DXF export
    # setup, rather than blocking the export entirely.
    dxf_options = _get_dxf_options(doc, dicdlg.get("dwgsetup")) if do_dxf else None

    total = len(sheets_to_export)

    # Export PDF (one file per sheet) and Combined PDF (one multi-page
    # file) are independent. With BOTH ticked, the two outputs get their
    # own subfolders under one PDF folder - PDF\Separated\... and
    # PDF\Combined\ - so they never mix.
    per_sheet_pdf = do_pdf
    both_pdf = do_pdf and combined_pdf
    pdf_sep_root = os.path.join(base_folder, "PDF", "Separated") if both_pdf else None

    if combined_pdf:
        steps = []
        all_results.append(("Combined PDF ({0} sheets)".format(total), steps))
        pb.title = "Exporting combined PDF ({0} sheets)...".format(total)
        if note is not None:
            note("**Exporting combined PDF ({0} sheets)...**".format(total))
        if both_pdf:
            combined_folder = os.path.join(base_folder, "PDF", "Combined")
        else:
            combined_folder = os.path.join(base_folder, "PDF") if split_by_ext else base_folder
        combined_name = _sanitize_filename(apply_methods(u"{0}{1}_{2}{3}".format(
            name_prefix, title, datetime.datetime.now().strftime("%d-%m-%y_%H.%M"),
            name_suffix), 0, naming_methods))
        try:
            if not os.path.exists(combined_folder):
                os.makedirs(combined_folder)
            if pdf_engine == _ENGINE_PRINTER:
                _print_pdf_via_system_printer(
                    doc, sheets_to_export, combined_name, combined_folder, printer_name)
            else:
                _export_pdf_combined(doc, sheets_to_export, combined_name, combined_folder)
            steps.append(("Combined PDF exported as '{0}.pdf'".format(combined_name), True))
        except Exception as e:
            steps.append(("Combined PDF FAILED: {0}".format(e), False))

    if not (per_sheet_pdf or do_dwg or do_super or do_dxf):
        sheets_to_export = []

    for i, sheet in enumerate(sheets_to_export):
        if pb.cancelled:
            all_results.append(("(cancelled)", [("Cancelled", None)]))
            break
        label = _item_label(sheet)
        pb.update_progress(i, total)
        pb.title = "Exporting {0}/{1}: {2}".format(i + 1, total, label)
        if note is not None:
            note("**Exporting {0}/{1}: {2}**".format(i + 1, total, label))

        steps = []
        all_results.append((label, steps))
        filename = _file_name(sheet, paranames, name_prefix, name_suffix, naming_methods, i)

        folder_part = folder_path_from_hierarchy(sheet, hierarchy_items)

        def _target_folder(fmt, _steps=steps, _part=folder_part, _root=None):
            """Resolves (and creates) the destination folder for one
            format of this sheet. With Split by file type on, the format
            folder (PDF/DWG/DXF) sits directly under the output folder
            and the parameter hierarchy is repeated inside it; otherwise
            all formats share the same hierarchy folder. `_root`
            overrides the base entirely (used for PDF\\Separated when
            both PDF modes run together). Returns None (with the
            failure recorded) if the folder can't be created."""
            if _root is not None:
                parts = [_root]
            else:
                parts = [base_folder]
                if split_by_ext:
                    parts.append(fmt)
            if _part:
                parts.append(_part)
            folder = os.path.join(*parts)
            try:
                if not os.path.exists(folder):
                    os.makedirs(folder)
                return folder
            except Exception as e:
                _steps.append(("FAILED to create folder '{0}': {1}".format(folder, e), False))
                return None

        if per_sheet_pdf:
            pdf_folder = _target_folder("PDF", _root=pdf_sep_root)
            if pdf_folder:
                try:
                    if pdf_engine == _ENGINE_PRINTER:
                        _print_pdf_via_system_printer(
                            doc, [sheet], filename, pdf_folder, printer_name)
                    else:
                        _export_pdf(doc, sheet, filename, pdf_folder)
                    steps.append(("PDF exported as '{0}.pdf'".format(filename), True))
                except Exception as e:
                    steps.append(("PDF FAILED: {0}".format(e), False))

        if do_dwg:
            dwg_folder = _target_folder("DWG")
            if dwg_folder:
                try:
                    images, pkg_note = _export_dwg(
                        doc, sheet, filename, dwg_folder, dwg_options, package_images)
                    steps.append((_exported_detail("DWG", filename, images), True))
                    if pkg_note:
                        steps.append((pkg_note, None))
                except Exception as e:
                    steps.append(("DWG FAILED: {0}".format(e), False))

        if do_super:
            # Exported into a throwaway folder first: Revit drops the
            # sheet's image files beside the DWG, and AutoCAD needs both
            # together to embed them. A sheet with no images is done here;
            # the rest go to AutoCAD in one batch after the loop.
            super_folder = _target_folder("Super DWG")
            if super_folder:
                stage = None
                try:
                    super_name = filename + (u"_Super" if (do_dwg and not split_by_ext) else u"")
                    stage = tempfile.mkdtemp(prefix="_super_", dir=super_folder)
                    _export_dwg(doc, sheet, filename, stage, dwg_options, False)
                    staged = os.path.join(stage, filename + ".dwg")
                    if not os.path.isfile(staged):
                        raise Exception("the export produced no DWG file")
                    final = os.path.join(super_folder, super_name + ".dwg")
                    if any(dee_export_package.is_image(n) for n in os.listdir(stage)):
                        out = os.path.join(stage, filename + ".super.dwg")
                        super_jobs.append({
                            "steps": steps, "stage": stage, "folder": super_folder,
                            "name": super_name, "final": final, "out": out,
                            "job": {"dwg": staged, "out": out}})
                    else:
                        _replace_file(staged, final)
                        shutil.rmtree(stage, ignore_errors=True)
                        steps.append((u"Super DWG exported as '{0}.dwg' (no images to embed)".format(
                            super_name), True))
                except Exception as e:
                    steps.append((u"Super DWG FAILED: {0}".format(e), False))
                    if stage:
                        shutil.rmtree(stage, ignore_errors=True)

        if do_dxf:
            dxf_folder = _target_folder("DXF")
            if dxf_folder:
                try:
                    images, pkg_note = _export_dxf(
                        doc, sheet, filename, dxf_folder, dxf_options, package_images)
                    steps.append((_exported_detail("DXF", filename, images), True))
                    if pkg_note:
                        steps.append((pkg_note, None))
                except Exception as e:
                    steps.append(("DXF FAILED: {0}".format(e), False))

    if super_jobs:
        pb.title = "Super DWG: embedding images with AutoCAD ({0} drawing(s))...".format(
            len(super_jobs))
        if note is not None:
            note("**Super DWG: embedding images with AutoCAD ({0} drawing(s))...**".format(
                len(super_jobs)))
        results = dee_super_dwg.run_batch([e["job"] for e in super_jobs])
        for entry, res in zip(super_jobs, results):
            _finish_super(entry, res)


class _ScheduledProgress(object):
    """The bit of a progress bar _run_export uses, on a scheduled run."""
    title = ""

    def __init__(self, ctx):
        self._ctx = ctx

    @property
    def cancelled(self):
        return self._ctx.cancelled

    def update_progress(self, i, total):
        self._ctx.progress(i, total, "sheet {0} of {1}".format(i + 1, total))


def scheduled_run(ctx, task):
    """DeeSchedule's entry point (lib/dee_schedule_engine.py)."""
    payload = task["payload"]
    src = task["sources"][0]
    doc = ctx.open_model(src)
    if payload.get("all_sheets"):
        sheets = [s for s in FilteredElementCollector(doc).OfClass(ViewSheet) if not s.IsTemplate]
        sheets.sort(key=lambda s: s.SheetNumber)
    else:
        sheets = []
        for uid, label in payload["sheets"]:
            sheet = doc.GetElement(uid)
            if isinstance(sheet, View):
                sheets.append(sheet)
            else:
                ctx.add(None, label, "this sheet or view is no longer in the model")
    if not sheets:
        return
    dicprj, dicdlg = payload["dicprj"], payload["dicdlg"]
    dwg_options = None
    setup_name = dicdlg.get("dwgsetup")
    if ((dicdlg.get("dwgexport") or dicdlg.get("superdwg") or dicdlg.get("dxfexport"))
            and setup_name and setup_name != _DWG_SETUP_ACTIVE
            and _find_dwg_setup(doc, setup_name) is None):
        ctx.add(None, "DWG/DXF", "export setup '{0}' is not in this model - "
                "used the project's active setup instead".format(setup_name))
    if dicdlg.get("dwgexport") or dicdlg.get("superdwg"):
        dwg_options = _get_dwg_options(doc, setup_name)
        if dwg_options is None:
            ctx.add(False, "DWG", "no DWG Export Setting in this project")
    hierarchy = [HierarchyLevelItem(h.get("name"), h.get("enabled", True))
                 for h in dicprj.get("folder_hierarchy") or []]
    results = []
    folder = ctx.folder()
    uploader = None
    if dicdlg.get("output_acc") and dicdlg.get("acc_output"):
        uploader = acc_upload.Uploader(dicdlg["acc_output"], folder)
    before = _snapshot_files(folder)
    _run_export(doc, src.get("label") or doc.Title, sheets, dicprj, dicdlg, hierarchy,
                folder, dwg_options, _ScheduledProgress(ctx), results)
    if uploader is not None:
        _upload_new(uploader, folder, before, results)
    for label, steps in results:
        for detail, ok in steps:
            ctx.add(ok, label, detail)


def main():
    doc = __revit__.ActiveUIDocument.Document

    sheets = [s for s in FilteredElementCollector(doc).OfClass(ViewSheet) if not s.IsTemplate]
    if not sheets and not _exportable_views(doc):
        forms.alert("No sheets or views to export in this document.")
        return
    sortlist = sorted([SheetOption(s) for s in sheets], key=lambda x: x.number)

    window = DeePrinterWindow(_XAML_FILE, sortlist, doc)
    window.ShowDialog()

    if window.want_schedule:
        # ACC output: the folder is picked now that no window is open.
        dest = afb.pick_save_destination(window.dicdlg.get("acc_output"))
        if dest is not None:
            window.dicdlg["acc_output"] = dest
            _save_dlg(window.dicdlg)
            window.schedule_now()
        return

    if not window.response:
        return
    sheets_to_export = window.response
    dicprj = window.export_settings()
    dicdlg = window.dicdlg
    hierarchy_items = window.hierarchy_items

    do_pdf = bool(dicdlg.get("pdfexport"))
    combined_pdf = bool(dicdlg.get("combinedpdf"))
    do_dwg = bool(dicdlg.get("dwgexport"))
    do_super = bool(dicdlg.get("superdwg"))
    do_dxf = bool(dicdlg.get("dxfexport"))
    pdf_engine = dicdlg.get("pdfengine", _ENGINE_NATIVE)
    printer_name = dicdlg.get("printername", "")
    show_output = bool(dicdlg.get("output"))
    show_messageboxes = bool(dicdlg.get("messageboxes"))
    base_folder = dicdlg.get("printfilepath")
    to_acc = bool(dicdlg.get("output_acc"))

    if not do_pdf and not combined_pdf and not do_dwg and not do_super and not do_dxf:
        forms.alert("Nothing to export - check Export PDF, Combined PDF, DWG, Super DWG, and/or DXF.")
        return
    if not sheets_to_export:
        forms.alert("Nothing was ticked.")
        return
    if not to_acc and (not base_folder or not os.path.isdir(base_folder)):
        forms.alert("Pick a valid output folder first.")
        return
    if (do_pdf or combined_pdf) and pdf_engine == _ENGINE_PRINTER and not printer_name:
        forms.alert("Pick a printer in the PDF Engine section first, or "
                    "switch back to the Native engine.")
        return

    dwg_options = None
    if do_dwg or do_super:
        dwg_options = _get_dwg_options(doc, dicdlg.get("dwgsetup"))
        if dwg_options is None:
            forms.alert(
                "No DWG Export Setting found in this project - DWG "
                "and Super DWG export will be skipped for everything.")

    uploader = None
    if to_acc:
        dest = afb.pick_save_destination(dicdlg.get("acc_output"))
        if dest is None:
            return
        dicdlg["acc_output"] = dest
        _save_dlg(dicdlg)
        # Revit can only export to disk: export here, then upload.
        local_folder = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DeePack", "DeePrinter")
        if not os.path.isdir(local_folder):
            os.makedirs(local_folder)
        base_folder = tempfile.mkdtemp(prefix="acc_", dir=local_folder)
        uploader = acc_upload.Uploader(dest, base_folder, delete_after=True)

    with _SafeProgress(title="DeePrinter — exporting...", cancellable=True) as pb:
        all_results = []
        _run_export(doc, doc.Title, sheets_to_export, dicprj, dicdlg, hierarchy_items,
                    base_folder, dwg_options, pb, all_results,
                    output.print_md if show_output else None)
        if uploader is not None:
            pb.title = "DeePrinter — saving on ACC..."
            _upload_new(uploader, base_folder, {}, all_results, pb)
    if uploader is not None:
        _retry_uploads(uploader, all_results)
        # Files that never reached ACC are kept: the results name them.
        if not uploader.failed:
            shutil.rmtree(base_folder, ignore_errors=True)

    if show_messageboxes:
        ok_count = sum(1 for _label, steps in all_results for _d, ok in steps if ok)
        MessageBox.Show("{0} file(s) exported.".format(ok_count), "DeePrinter")

    if show_output:
        html = '<h2 style="font-family:sans-serif;color:#ddd;">DeePrinter Results</h2>'
        for label, steps in all_results:
            oks = [s[1] for s in steps]
            if any(o is False for o in oks):
                file_bg = "#b71c1c"
            elif any(o is None for o in oks):
                file_bg = "#37474f"
            else:
                file_bg = "#1b5e20"

            html += ('<div style="margin:10px 0 2px 0;padding:6px 12px;background:{0};'
                     'color:#fff;border-radius:4px;font-family:sans-serif;'
                     'font-weight:bold;">{1}</div>').format(file_bg, label)
            for detail, ok in steps:
                bg = "#2e7d32" if ok else ("#455a64" if ok is None else "#c62828")
                icon = "&#10003;" if ok else ("&#9888;" if ok is None else "&#10007;")
                html += (
                    '<div style="padding:5px 14px 5px 24px;margin:2px 0;background:{0};'
                    'color:#fff;border-radius:3px;font-family:monospace;font-size:12px;">'
                    '{1}&nbsp; {2}'
                    '</div>'.format(bg, icon, detail)
                )
        output.print_html(html)


if not _SCHEDULED:
    main()
