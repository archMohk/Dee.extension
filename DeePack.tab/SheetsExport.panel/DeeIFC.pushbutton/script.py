# -*- coding: utf-8 -*-
"""
DeeIFC
Batch-exports models to IFC - from the open documents or from an ACC/BIM360
project, into a local folder or onto ACC, in this Revit or in several
background Revits - with the linked models and the MIRRORED linked models
taken along. Same window layout as DeeNWCs (DeeIFCOptions.xaml), same shared
plumbing (lib/acc_file_browser, acc_upload, dee_background, DeeSchedule).

--------------------------------------------------------------------
Why links need work here
--------------------------------------------------------------------
Revit's IFC exporter, called from the API, writes the HOST model only. The
"Export linked files" loop is in the exporter's own UI add-in (open-source
revit-ifc, IFCCommandOverrideApplication.OnIFCExport); DeeIFC repeats it:

  * "inside the host file" (same project / same site): the host export gets
    ExportingLinks = <mode> and FederatedLinkInfo = "<linkId>,<guid>;".
  * "own file per link": after the host export every link DOCUMENT
    (RevitLinkInstance.GetLinkDocument()) is exported, inside the exporter's
    IFCLinkDocumentExportScope, with ExportingLinks = ExportAsSeparate and
    the instances' transforms (lib/dee_ifc_service.link_option_pairs).
    Instances of one link with the same mirror state go through ONE call,
    which writes one file per instance.

The installed exporters (Revit 2024 24.3, Revit 2026 26.4) leave out every
link instance whose transform has a reflection and tell the user to "mirror
the linked geometry and link in the new document". DeeIFC does that:
_make_mirrored_copy() opens a COPY of the linked file detached, reflects all
its model elements across the YZ plane of its own origin (F), saves it in a
work folder; _LinkSession links that copy into the host inside a
TransactionGroup that is ROLLED BACK at the end, and exports it with the
transform N = M * F (lib/dee_ifc_service.unmirrored), so N * F * p = M * p.
The user's model and the linked file are never saved or changed; the copy is
deleted. A mirrored link's file is named Host--Link (see {Mirror}).

--------------------------------------------------------------------
Verified here, and what still needs a live Revit
--------------------------------------------------------------------
Verified against the exporter DLLs installed with Revit 2024 and 2026
(strings + IL): the option keys DeeIFC sets, LinkedFileExportAs names,
IFCLinkDocumentExportScope(Document) in RevitAPIIFC.dll, that GetLinkedInstanceInfo
rejects HasReflection transforms. The live behaviour (host and link files
written, mirrored placement) is exercised by tools/checks/ifc_probe.py.
"""
import os
import json
import shutil
import tempfile
import time

from pyrevit import forms, script
import clr
from System.Collections.Generic import List
from Autodesk.Revit.DB import (
    Element, FilteredElementCollector, View, ViewType, BuiltInCategory, BuiltInParameter, Phase, Level,
    Transaction, TransactionGroup, IFCExportOptions, IFCVersion, ElementId, CategoryType,
    RevitLinkInstance, RevitLinkType, RevitLinkOptions, ImportPlacement,
    ElementTransformUtils, Plane, XYZ, Line, OptionalFunctionalityUtils,
    OpenOptions, DetachFromCentralOption, SaveAsOptions, ModelPathUtils,
    WorksetConfiguration, WorksetConfigurationOption,
)

# The exporter's helper types live in RevitAPIIFC.dll; neither is in Revit 2021.
IFCLinkDocumentExportScope = None
ExporterIFCUtils = None
try:
    clr.AddReference("RevitAPIIFC")
except Exception:
    pass
try:
    from Autodesk.Revit.DB.IFC import IFCLinkDocumentExportScope
except Exception:
    IFCLinkDocumentExportScope = None
try:
    from Autodesk.Revit.DB.IFC import ExporterIFCUtils
except Exception:
    ExporterIFCUtils = None

import acc_auth
import acc_file_browser as afb
import acc_upload
import dee_background as bg
import dee_branding
import dee_ifc_service as S

clr.AddReference("System.Windows.Forms")
from System.Windows.Forms import FolderBrowserDialog, DialogResult
import dee_telemetry
import dee_known_dialogs
from dee_ui import SafeProgress as _SafeProgress, eid_int

# Set by lib/dee_schedule_engine.py, which loads this file to run a
# scheduled export: define everything, open nothing, prompt for nothing.
_SCHEDULED = bool(globals().get("__dee_scheduled__"))
if not _SCHEDULED:
    dee_telemetry.check_access("DeeIFC")

output = None if _SCHEDULED else script.get_output()

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "DeeIFCOptions.xaml")
_CACHE_FILE = os.path.join(_THIS_DIR, ".acc_file_cache.json")
_SETTINGS_FILE = os.path.join(_THIS_DIR, ".dee_ifc_settings.json")

# Status of a result row that is only a note. The others: True (exported),
# False (failed), None (skipped).
_INFO = "info"

_IFC_EXTENSIONS = (".ifc", ".ifczip", ".ifcxml")
_NON_GRAPHICAL_VIEW_TYPE_NAMES = (
    "Schedule", "Legend", "DrawingSheet", "ProjectBrowser", "SystemBrowser",
    "Internal", "Undefined", "ColumnSchedule", "PanelSchedule",
)

_DEFAULT_SETTINGS = {
    "source": "local",
    "output": "local",
    "acc_output": None,
    "run_by": "session",
    "instances": 2,
    "scope": "model",               # "model" or "views"
    "view_contains": "NAVIS",
    "view_all": True,
    "preset": 0,
    "open_folder": True,
    "ifc": dict(S.DEFAULT_IFC),
    "links": {
        "mode": S.MODE_SEPARATE,
        "mirror": S.MIRROR_COPY,
        "include": "",
        "exclude": "",
        "group": True,
    },
    "naming": {
        "delimiter": "-",
        "template": "",
        "folder_structure": "",
        "output_template": S.DEFAULT_FILE_TEMPLATE,
        "link_template": S.DEFAULT_LINK_TEMPLATE,
    },
}
_NESTED = ("ifc", "links", "naming")


def _load_settings():
    """Merged onto the defaults key by key, so a file saved by an older
    version of this tool never KeyErrors."""
    try:
        with open(_SETTINGS_FILE, "r") as f:
            data = json.load(f)
    except Exception:
        data = {}
    merged = dict(_DEFAULT_SETTINGS)
    for key in _NESTED:
        merged[key] = dict(_DEFAULT_SETTINGS[key])
    for key, value in data.items():
        if key not in _NESTED:
            merged[key] = value
    for key in _NESTED:
        merged[key].update(data.get(key, {}) or {})
    return merged


def _save_settings(settings):
    try:
        with open(_SETTINGS_FILE, "w") as f:
            json.dump(settings, f, indent=2)
    except Exception:
        pass


# ==========================================================================
# small Revit helpers
# ==========================================================================
def _has_exporter():
    """If the check itself can't run, the export goes ahead and reports its
    own error."""
    try:
        return bool(OptionalFunctionalityUtils.IsIFCAvailable())
    except Exception:
        return True


def _name_of(element):
    """An element's name. On element TYPES (a link type among them) plain
    `.Name` raises in IronPython - ElementType.Name hides Element.Name - so
    it goes through the base class's property."""
    try:
        return Element.Name.GetValue(element)
    except Exception:
        try:
            return element.Name
        except Exception:
            return u""


def _to_t(tr):
    return S.make_transform((tr.Origin.X, tr.Origin.Y, tr.Origin.Z),
                            (tr.BasisX.X, tr.BasisX.Y, tr.BasisX.Z),
                            (tr.BasisY.X, tr.BasisY.Y, tr.BasisY.Z),
                            (tr.BasisZ.X, tr.BasisZ.Y, tr.BasisZ.Z))


def _length_factor(doc):
    """Feet -> the document's length unit: the unit the exporter writes the
    IFC file in, and the one the link transform's origin must be given in."""
    try:
        from Autodesk.Revit.DB import SpecTypeId, UnitUtils
        fmt = doc.GetUnits().GetFormatOptions(SpecTypeId.Length)
        return float(UnitUtils.ConvertFromInternalUnits(1.0, fmt.GetUnitTypeId()))
    except Exception:
        pass
    try:
        from Autodesk.Revit.DB import UnitType, UnitUtils
        fmt = doc.GetUnits().GetFormatOptions(UnitType.UT_Length)
        return float(UnitUtils.ConvertFromInternalUnits(1.0, fmt.DisplayUnits))
    except Exception:
        return 1.0


def _last_phase(doc):
    last, last_seq = None, -1
    try:
        for p in FilteredElementCollector(doc).OfClass(Phase):
            seq = p.get_Parameter(BuiltInParameter.PHASE_SEQUENCE_NUMBER).AsInteger()
            if seq > last_seq:
                last, last_seq = p, seq
    except Exception:
        pass
    return last


def _phase_id(doc, ifc):
    if ifc.get("phase") != S.PHASE_LAST:
        return None
    phase = _last_phase(doc)
    return eid_int(phase.Id) if phase is not None else None


def _ifc_version(name):
    try:
        return getattr(IFCVersion, name)
    except Exception:
        return None


def _available_versions():
    return [(label, name) for label, name in S.VERSION_CHOICES if _ifc_version(name) is not None]


def _ifc_guid(element):
    """An IFC GUID for a link instance (FederatedLinkInfo wants one)."""
    try:
        return ExporterIFCUtils.CreateAlternateGUID(element)
    except Exception:
        pass
    try:
        return ExporterIFCUtils.CreateGUID()
    except Exception:
        return u"0000000000000000000000"


def _build_ifc_options(config, view, phase_id, extra=()):
    """One IFCExportOptions for one Export call."""
    ifc = config["ifc"]
    options = IFCExportOptions()
    version = _ifc_version(ifc.get("version"))
    if version is not None:
        options.FileVersion = version
    options.SpaceBoundaryLevel = int(ifc.get("space_boundaries", 1))
    options.WallAndColumnSplitting = bool(ifc.get("split_walls"))
    options.ExportBaseQuantities = bool(ifc.get("base_quantities"))
    view_id = None
    if view is not None:
        options.FilterViewId = view.Id
        view_id = eid_int(view.Id)
    for key, value in S.build_option_pairs(ifc, phase_id=phase_id, view_id=view_id):
        options.AddOption(key, value)
    for key, value in extra:
        options.AddOption(key, value)
    return options


def _non_graphical_view_types():
    excluded = set()
    for name in _NON_GRAPHICAL_VIEW_TYPE_NAMES:
        try:
            excluded.add(getattr(ViewType, name))
        except Exception:
            pass
    return excluded


def _find_matching_views(doc, contains_text):
    needles = [t.lower() for t in S.terms(contains_text)]
    if not needles:
        return []
    excluded = _non_graphical_view_types()
    found = []
    try:
        collector = FilteredElementCollector(doc).OfClass(View)
    except Exception:
        return []
    for v in collector:
        try:
            if v.IsTemplate or v.ViewType in excluded:
                continue
            low = (v.Name or u"").lower()
            hits = [i for i, n in enumerate(needles) if n in low]
            if hits:
                found.append((hits[0], low, v))
        except Exception:
            pass
    found.sort(key=lambda f: (f[0], f[1]))
    return [f[2] for f in found]


def _view_names_hint(doc, limit=6):
    names = []
    try:
        for v in FilteredElementCollector(doc).OfClass(View):
            try:
                if v.IsTemplate or v.ViewType != ViewType.ThreeD or v.Name.startswith("{3D"):
                    continue
                names.append(v.Name)
            except Exception:
                pass
    except Exception:
        return u""
    if not names:
        return u""
    names.sort(key=lambda n: n.lower())
    shown = u"; ".join(names[:limit])
    more = u" (+{0} more)".format(len(names) - limit) if len(names) > limit else u""
    return u" - 3D views in this model: {0}{1}".format(shown, more)


# ==========================================================================
# one Export call, and what it wrote
# ==========================================================================
def _snapshot(folder):
    found = {}
    for name in os.listdir(folder):
        if name.lower().endswith(_IFC_EXTENSIONS):
            path = os.path.join(folder, name)
            found[path] = (os.path.getmtime(path), os.path.getsize(path))
    return found


def _changed(folder, before):
    after = _snapshot(folder)
    return sorted(p for p in after if after[p] != before.get(p))


def _run_export(do_export, folder, stem, config, uploader):
    """Runs do_export() and checks what appeared in `folder`. Returns
    (ok, detail, files) - ok is True / False, or None when nothing was
    written and nothing went wrong."""
    try:
        if not os.path.isdir(folder):
            os.makedirs(folder)
        before = _snapshot(folder)
        result = do_export()
        files = _changed(folder, before)
        if not files:
            if result is False:
                return False, u"FAILED: the IFC exporter returned False and wrote no file", []
            return False, u"FAILED: Revit did not write an IFC file", []
        main = os.path.join(folder, stem + ".ifc")
        files = [main] + [p for p in files if p != main] if main in files else files
        head = u""
        try:
            info = S.read_ifc_header(files[0])
            head = u"{0} - {1}".format(info.get("schema") or u"IFC", S.human_size(info["size"]))
        except Exception:
            pass
        if config["ifc"].get("zip"):
            files = [S.zip_ifc(p) if p.lower().endswith(".ifc") else p for p in files]
        if uploader is None:
            detail = u"Exported '{0}' ({1}) to {2}".format(os.path.basename(files[0]), head, folder)
            ok = True
        else:
            outcomes = [uploader.upload(p) for p in files]
            failed = [d for o, d in outcomes if not o]
            ok = not failed
            detail = failed[0] if failed else u"{0} ({1})".format(outcomes[0][1], head)
            if ok and len(files) > 1:
                detail += u" (+{0} more file(s))".format(len(files) - 1)
        return ok, detail, files
    except Exception as e:
        return False, u"FAILED: {0}".format(e), []


# ==========================================================================
# links
# ==========================================================================
def _link_hidden_in_view(inst, view):
    try:
        if view.GetCategoryHidden(ElementId(BuiltInCategory.OST_RvtLinks)):
            return True
    except Exception:
        pass
    try:
        return bool(inst.IsHidden(view))
    except Exception:
        return False


def _collect_links(doc, links_cfg):
    """One entry per RevitLinkInstance of the host: what it is and what will
    happen to it (lib/dee_ifc_service.classify_link)."""
    policy = S.MIRROR_SKIP if links_cfg.get("mirror") == S.MIRROR_SKIP else S.MIRROR_COPY
    entries = []
    for inst in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
        try:
            ltype = doc.GetElement(inst.GetTypeId())
            name = S.strip_rvt(_name_of(ltype)) or u"link {0}".format(eid_int(inst.Id))
        except Exception:
            ltype, name = None, u"link {0}".format(eid_int(inst.Id))
        link_doc = None
        try:
            link_doc = inst.GetLinkDocument()
        except Exception:
            pass
        try:
            transform = _to_t(inst.GetTotalTransform())
        except Exception:
            transform = S.IDENTITY
        kind, why = S.classify_link(
            {"name": name, "loaded": link_doc is not None, "transform": transform},
            links_cfg.get("include", ""), links_cfg.get("exclude", ""), policy)
        entries.append({
            "name": name, "id": eid_int(inst.Id), "type_id": eid_int(inst.GetTypeId()),
            "type": ltype, "orig_inst": inst, "inst": inst, "doc": link_doc,
            "kind": kind, "reason": why, "mirrored": kind == S.MIRRORED,
            "transform": transform, "export_transform": transform,
            "length_factor": _length_factor(link_doc) if link_doc is not None else 1.0,
        })
    entries.sort(key=lambda e: (e["name"].lower(), e["id"]))
    return entries


def _open_detached(app, model_path):
    """(document, "") or (None, why). Worksets all open, detached from the
    central, never audited."""
    errors = []
    for detach in (DetachFromCentralOption.DetachAndPreserveWorksets,
                   DetachFromCentralOption.DetachAndDiscardWorksets,
                   DetachFromCentralOption.DoNotDetach):
        try:
            oo = OpenOptions()
            oo.DetachFromCentralOption = detach
            oo.Audit = False
            try:
                oo.SetOpenWorksetsConfiguration(WorksetConfiguration(WorksetConfigurationOption.OpenAllWorksets))
            except Exception:
                pass
            return app.OpenDocumentFile(model_path, oo), u""
        except Exception as e:
            errors.append(u"{0}: {1}".format(str(detach).split(".")[-1], str(e).split("\n")[0]))
    return None, u" | ".join(errors)


def _extent_x(doc, ids):
    """(min x, max x, count) of the bounding boxes of these elements."""
    lo, hi, n = None, None, 0
    for i in ids:
        try:
            bb = doc.GetElement(i).get_BoundingBox(None)
            if bb is None:
                continue
            lo = bb.Min.X if lo is None else min(lo, bb.Min.X)
            hi = bb.Max.X if hi is None else max(hi, bb.Max.X)
            n += 1
        except Exception:
            pass
    return lo, hi, n


def _mirror_everything(doc):
    """Reflects every model element of `doc` across the YZ plane through its
    origin (lib/dee_ifc_service.MIRROR_X). Returns a note; raises when the
    result cannot be trusted."""
    ids = []
    for e in FilteredElementCollector(doc).WhereElementIsNotElementType():
        try:
            cat = e.Category
            if cat is None or cat.CategoryType != CategoryType.Model or isinstance(e, Level):
                continue
            if e.OwnerViewId != ElementId.InvalidElementId or e.GroupId != ElementId.InvalidElementId:
                continue       # view-only items; group members move with their group
            ids.append(e.Id)
        except Exception:
            pass
    if not ids:
        raise Exception(u"the linked model has no model elements to mirror")
    lo, hi, count = _extent_x(doc, ids)
    if count == 0:
        raise Exception(u"the linked model has no geometry to mirror")

    refused = {}
    can = ids
    try:
        everything_ok = ElementTransformUtils.CanMirrorElements(doc, List[ElementId](ids))
    except Exception:
        everything_ok = False
    if not everything_ok:
        can = []
        for i in ids:
            try:
                if ElementTransformUtils.CanMirrorElement(doc, i):
                    can.append(i)
                    continue
                cat = doc.GetElement(i).Category
                cat_name = cat.Name if cat is not None else u"?"
                refused[cat_name] = refused.get(cat_name, 0) + 1
            except Exception:
                pass
    if not can:
        raise Exception(u"Revit would not mirror any element of the linked model")

    t = Transaction(doc, "DeeIFC - mirror the linked copy")
    t.Start()
    try:
        for i in can:
            try:
                e = doc.GetElement(i)
                if e.Pinned:
                    e.Pinned = False
            except Exception:
                pass
        plane = Plane.CreateByNormalAndOrigin(XYZ.BasisX, XYZ.Zero)
        ElementTransformUtils.MirrorElements(doc, List[ElementId](can), plane, False)
        t.Commit()
    except Exception:
        t.RollBack()
        raise

    lo2, hi2, count2 = _extent_x(doc, can)
    tol = max(0.05, 1e-4 * abs(hi - lo))
    if lo2 is None or abs(lo2 + hi) > tol or abs(hi2 + lo) > tol:
        raise Exception(u"the mirrored copy does not mirror the original (extent x {0:.2f}..{1:.2f} ft, "
                        u"expected {2:.2f}..{3:.2f})".format(lo2 or 0.0, hi2 or 0.0, -hi, -lo))
    note = u"{0} element(s) mirrored".format(len(can))
    if refused:
        note += u"; Revit would not mirror {0}".format(
            u", ".join(u"{0} x {1}".format(n, c) for c, n in sorted(refused.items())[:6]))
    return note


def _make_mirrored_copy(app, link_type, work, name):
    """(path of the mirrored .rvt, note). Works on a COPY of the link's file
    (or, for a cloud link, on the document it opens detached) - the original
    is never opened for editing, changed or saved."""
    if link_type is None:
        raise Exception(u"the link type could not be read")
    model_path = link_type.GetExternalFileReference().GetAbsolutePath()
    try:
        user_path = ModelPathUtils.ConvertModelPathToUserVisiblePath(model_path)
    except Exception:
        user_path = u""
    source_copy = None
    open_path = model_path
    if user_path and os.path.isfile(user_path):
        source_copy = os.path.join(work, u"source_{0}.rvt".format(len(os.listdir(work))))
        shutil.copy2(user_path, source_copy)
        open_path = ModelPathUtils.ConvertUserVisiblePathToModelPath(source_copy)
    doc, why = _open_detached(app, open_path)
    if doc is None:
        raise Exception(u"could not open the linked file: {0}".format(why))
    out = os.path.join(work, u"{0}_mirrored.rvt".format(S.sanitize_filename(name)))
    try:
        note = _mirror_everything(doc)
        so = SaveAsOptions()
        so.OverwriteExistingFile = True
        if doc.IsWorkshared:
            from Autodesk.Revit.DB import WorksharingSaveAsOptions
            wso = WorksharingSaveAsOptions()
            wso.SaveAsCentral = True
            so.SetWorksharingOptions(wso)
        doc.SaveAs(out, so)
    finally:
        try:
            doc.Close(False)
        except Exception:
            pass
        if source_copy:
            try:
                os.remove(source_copy)
            except Exception:
                pass
    return out, note


def _place_instance(doc, inst, target):
    """Moves/rotates a link instance until its total transform is `target`
    (a tuple transform). Returns True when it got there."""
    for _ in range(2):
        current = _to_t(inst.GetTotalTransform())
        delta = S.multiply(target, S.inverse(current))
        if S.same_transform(delta, S.IDENTITY, 1e-7):
            return True
        axis, angle = S.rotation_axis_angle(delta)
        if angle > 1e-9:
            ElementTransformUtils.RotateElement(
                doc, inst.Id, Line.CreateBound(XYZ(0, 0, 0), XYZ(axis[0], axis[1], axis[2])), angle)
        o = delta[0]
        if abs(o[0]) + abs(o[1]) + abs(o[2]) > 1e-12:
            ElementTransformUtils.MoveElement(doc, inst.Id, XYZ(o[0], o[1], o[2]))
    return S.same_transform(_to_t(inst.GetTotalTransform()), target, 1e-5)


def _work_root():
    base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DeePack", "DeeIFC")
    if not os.path.isdir(base):
        os.makedirs(base)
    return base


class _LinkSession(object):
    """The links of ONE host document for a whole run: the plan, the mirrored
    copies and the temporary links to them. close() puts the host back
    exactly as it was (TransactionGroup.RollBack) and deletes the copies."""

    def __init__(self, doc, doc_label, config):
        self.doc = doc
        self.label = doc_label
        self.config = config
        self.cfg = config["links"]
        self.mode = self.cfg.get("mode", S.MODE_SEPARATE)
        self.entries = []
        self.notes = []          # (status, text) rows for the results
        self._group = None
        self._work = None

    def build(self):
        if self.mode == S.MODE_NONE:
            count = FilteredElementCollector(self.doc).OfClass(RevitLinkInstance).GetElementCount()
            if count:
                self.notes.append((None, u"{0} link instance(s) in this model not exported - "
                                         u"'Don't export' is chosen".format(count)))
            return
        self.entries = _collect_links(self.doc, self.cfg)
        for e in self.entries:
            if e["kind"] == S.SKIPPED:
                self.notes.append((None, u"link '{0}' not exported: {1}".format(e["name"], e["reason"])))
        todo = [e for e in self.entries if e["kind"] == S.MIRRORED]
        if todo:
            self._mirror(todo)

    def _fail(self, entries, text):
        for e in entries:
            e["kind"] = S.SKIPPED
            e["reason"] = text
        self.notes.append((False, text))

    def _mirror(self, todo):
        federated = self.mode in (S.MODE_SAME_PROJECT, S.MODE_SAME_SITE)
        self._work = tempfile.mkdtemp(prefix="mirror_", dir=_work_root())
        by_type = {}
        for e in todo:
            by_type.setdefault(e["type_id"], []).append(e)
        self._group = TransactionGroup(self.doc, "DeeIFC - temporary links")
        self._group.Start()
        for type_id in sorted(by_type):
            group = by_type[type_id]
            first = group[0]
            where = u"mirrored link '{0}' ({1} instance(s))".format(first["name"], len(group))
            skip = False
            try:
                path, note = _make_mirrored_copy(self.doc.Application, first["type"], self._work, first["name"])
            except Exception as ex:
                self._fail(group, u"{0} not exported - the mirrored copy failed: {1}".format(where, ex))
                skip = True
            if skip:
                continue
            t = Transaction(self.doc, "DeeIFC - link the mirrored copy")
            t.Start()
            skip = False
            try:
                res = RevitLinkType.Create(self.doc, ModelPathUtils.ConvertUserVisiblePathToModelPath(path),
                                           RevitLinkOptions(False))
                if res is None or res.ElementId == ElementId.InvalidElementId:
                    raise Exception(u"Revit could not link the mirrored copy ({0})".format(
                        getattr(res, "LoadResult", "no result")))
                made = []
                for e in group:
                    inst = RevitLinkInstance.Create(self.doc, res.ElementId, ImportPlacement.Origin)
                    made.append((e, inst.Id))
                t.Commit()
            except Exception as ex:
                t.RollBack()
                self._fail(group, u"{0} not exported - {1}".format(where, ex))
                skip = True
            if skip:
                continue
            for e, inst_id in made:
                inst = self.doc.GetElement(inst_id)
                link_doc = inst.GetLinkDocument()
                if link_doc is None:
                    self._fail([e], u"{0} not exported - the mirrored copy did not load".format(where))
                    continue
                n = S.unmirrored(e["transform"])
                e["export_transform"] = n
                e["doc"] = link_doc
                e["length_factor"] = _length_factor(link_doc)
                if federated:
                    # inside the host file the exporter reads the instance's own
                    # transform, so the temporary instance has to sit at N.
                    p = Transaction(self.doc, "DeeIFC - place the mirrored copy")
                    p.Start()
                    try:
                        ok = _place_instance(self.doc, inst, n)
                        p.Commit()
                    except Exception:
                        p.RollBack()
                        ok = False
                    if not ok:
                        self._fail([e], u"{0} not exported - the temporary link could not be placed".format(where))
                        continue
                    e["inst"] = inst
            self.notes.append((_INFO, u"{0}: a mirrored copy was made ({1}) and is exported as {2}".format(
                where, note, u"part of the host file" if federated else u"Host--Link")))

    def entries_for(self, view):
        out = []
        for e in self.entries:
            if e["kind"] == S.SKIPPED:
                continue
            if view is not None and _link_hidden_in_view(e["orig_inst"], view):
                continue
            out.append(e)
        return out

    def close(self):
        """Rows for anything that went wrong while cleaning up."""
        rows = []
        if self._group is not None:
            try:
                self._group.RollBack()
            except Exception as e:
                rows.append((None, self.label, u"links", u"the temporary links could not be rolled back "
                                                         u"(nothing was saved): {0}".format(e)))
            self._group = None
        if self._work:
            shutil.rmtree(self._work, ignore_errors=True)
            if os.path.isdir(self._work):
                rows.append((None, self.label, u"links", u"mirrored copies left in {0}".format(self._work)))
            self._work = None
        return rows


# ==========================================================================
# one document
# ==========================================================================
def _export_scope(doc, doc_label, view, config, export_folder, session, used, uploader):
    """The IFC file(s) for one scope - the whole model or one view: the host
    file, then (own-file mode) one file per link group."""
    rows = []
    scope_name = view.Name if view is not None else u"model"
    ifc = config["ifc"]
    naming = config["naming"]
    scope_is_view = view is not None
    phase_id = _phase_id(doc, ifc)
    entries = session.entries_for(view)
    mode = session.mode

    extra = []
    if entries and mode in (S.MODE_SAME_PROJECT, S.MODE_SAME_SITE):
        extra = [("ExportingLinks", S.EXPORTER_MODE_NAME[mode]),
                 ("FederatedLinkInfo", S.federated_info(
                     [(eid_int(e["inst"].Id), _ifc_guid(e["inst"])) for e in entries]))]

    folder, stem = S.resolve_output(doc_label, scope_name, naming, export_folder,
                                    scope_is_view=scope_is_view)
    stem = S.free_name(folder, stem, used, u"view" if scope_is_view else u"model")

    def do_host():
        options = _build_ifc_options(config, view, phase_id, extra)
        t = Transaction(doc, "DeeIFC - export")
        t.Start()
        try:
            return doc.Export(folder, stem, options)
        finally:
            try:
                t.RollBack()
            except Exception:
                pass

    ok, detail, _files = _run_export(do_host, folder, stem, config, uploader)
    if extra:
        detail += u" - {0} link(s) inside the file".format(len(entries))
    rows.append((ok, doc_label, scope_name, detail))
    if ok is False:
        return rows          # no point exporting link files for a failed host

    if mode != S.MODE_SEPARATE or not entries:
        return rows

    items = [{"type_id": e["type_id"], "mirrored": e["mirrored"], "entry": e} for e in entries]
    if config["links"].get("group", True):
        groups = S.group_instances(items)
    else:
        groups = [[i] for i in items]
    view_id = eid_int(view.Id) if view is not None else None
    for group in groups:
        first = group[0]["entry"]
        link_doc = first["doc"]
        mirrored = first["mirrored"]
        l_folder, base = S.resolve_output(doc_label, scope_name, naming, export_folder,
                                          link_name=first["name"], mirrored=mirrored,
                                          scope_is_view=scope_is_view)
        # One Export call writes ONE FILE PER INSTANCE (the exporter's own optimisation: the
        # link's geometry is read once). A lone instance gets the plain name; several get the
        # id of their link instance in Revit added, so each file can be traced to its instance.
        if len(group) == 1:
            stems = [S.free_name(l_folder, base, used, u"link")]
        else:
            stems = [S.free_name(l_folder, u"{0}-{1}".format(base, g["entry"]["id"]), used, u"link")
                     for g in group]
        l_stem = stems[0]
        fulls = [os.path.join(l_folder, st + u".ifc") for st in stems]
        transforms = [g["entry"]["export_transform"] for g in group]
        ids = [g["entry"]["id"] for g in group]
        pairs = S.link_option_pairs(transforms, ids, fulls, first["length_factor"])
        link_extra = [("ExportingLinks", S.EXPORTER_MODE_NAME[S.MODE_SEPARATE])] + pairs
        if view_id is not None:
            link_extra.append(("HostViewId", str(view_id)))

        def do_link(link_doc=link_doc, l_folder=l_folder, l_stem=l_stem, link_extra=link_extra):
            options = _build_ifc_options(config, None, _phase_id(link_doc, ifc), link_extra)
            scope = IFCLinkDocumentExportScope(link_doc) if IFCLinkDocumentExportScope is not None else None
            try:
                return link_doc.Export(l_folder, l_stem, options)
            finally:
                if scope is not None:
                    try:
                        scope.Dispose()
                    except Exception:
                        pass

        l_ok, l_detail, _lf = _run_export(do_link, l_folder, l_stem, config, uploader)
        label = u"link: {0}{1}".format(first["name"], u" (mirrored)" if mirrored else u"")
        if len(group) > 1:
            l_detail += u" - {0} instances, one file each".format(len(group))
        rows.append((l_ok, doc_label, label, l_detail))
    return rows


def _export_for_document(doc, doc_label, config, export_folder, skipped, uploader=None):
    """One document's result rows (ok, doc_label, what, detail) - shared by
    the local, ACC, background and scheduled runs. `skipped` is unused here
    (DeeNWCs' set of unsupported settings); the signature is the same so the
    shared plumbing treats both tools alike."""
    rows = []
    if config.get("scope") == "views":
        views = _find_matching_views(doc, config.get("view_contains", ""))
        if not views:
            return [(None, doc_label, "-", u"No view containing {0} - skipped{1}".format(
                S.terms_label(config.get("view_contains", "")), _view_names_hint(doc)))]
        chosen = views if config.get("view_all", True) else views[:1]
        scopes = list(chosen)
        left_out = views[len(chosen):]
    else:
        scopes, left_out = [None], []

    session = _LinkSession(doc, doc_label, config)
    used = set()
    try:
        session.build()
        for status, text in session.notes:
            rows.append((status, doc_label, u"links", text))
        for view in scopes:
            rows.extend(_export_scope(doc, doc_label, view, config, export_folder, session, used, uploader))
    except Exception as e:
        rows.append((False, doc_label, "-", u"FAILED: {0}".format(e)))
    finally:
        rows.extend(session.close())
    if left_out and rows:
        shown = u"; ".join(v.Name for v in left_out[:6])
        rows.append((None, doc_label, "-", u"{0} other matching view(s) not exported, because 'If several "
                                           u"views match, export all of them' is off: {1}".format(len(left_out), shown)))
    return rows


# ==========================================================================
# options window
# ==========================================================================
class DeeIFCOptionsWindow(dee_branding.DeeBrandedWindow):
    _ready = False

    def __init__(self, xaml_file):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        dee_known_dialogs.add_error_checkbox(self, anchor="continue_b", at_start=True)
        # Set by continue_click(), read by main() AFTER ShowDialog() returns -
        # never acted on from inside this still-open window (this codebase's
        # hard rule: no PickObject / dialogs from an open WPF window).
        self.result = None
        self.config = None
        self._versions = _available_versions()
        for label, _n in self._versions:
            self.version_cb.Items.Add(label)
        for label, _v in S.TESSELLATION_CHOICES:
            self.tess_cb.Items.Add(label)
        for label, _v in S.PLACEMENT_CHOICES:
            self.placement_cb.Items.Add(label)
        self.preset_cb.Items.Add(u"My settings (as they were)")
        for label, _v in S.PRESETS:
            self.preset_cb.Items.Add(label)
        self.preset_cb.SelectionChanged += self.preset_changed
        self.scope_model_rb.Checked += self.scope_changed
        self.scope_views_rb.Checked += self.scope_changed
        self._apply_settings(_load_settings())
        self._ready = True
        self._sync_enabled()

    # -- fill the controls
    @staticmethod
    def _index(choices, value, default=0):
        for i, c in enumerate(choices):
            if c == value:
                return i
        return default

    def _apply_ifc(self, ifc):
        names = [n for _l, n in self._versions]
        self.version_cb.SelectedIndex = self._index(names, ifc.get("version"))
        self.space_cb.SelectedIndex = max(0, min(2, int(ifc.get("space_boundaries", 1))))
        self.tess_cb.SelectedIndex = self._index([v for _l, v in S.TESSELLATION_CHOICES],
                                                 float(ifc.get("tessellation", 0.5)), 1)
        self.placement_cb.SelectedIndex = self._index([v for _l, v in S.PLACEMENT_CHOICES],
                                                      ifc.get("placement"), 0)
        self.phase_cb.SelectedIndex = 1 if ifc.get("phase") == S.PHASE_LAST else 0
        self.opt_base_quantities.IsChecked = bool(ifc.get("base_quantities"))
        self.opt_split_walls.IsChecked = bool(ifc.get("split_walls"))
        self.opt_common_psets.IsChecked = bool(ifc.get("common_psets"))
        self.opt_revit_psets.IsChecked = bool(ifc.get("revit_psets"))
        self.opt_schedule_psets.IsChecked = bool(ifc.get("schedule_psets"))
        self.opt_material_psets.IsChecked = bool(ifc.get("material_psets"))
        self.opt_2d.IsChecked = bool(ifc.get("export_2d"))
        self.opt_parts.IsChecked = bool(ifc.get("parts"))
        self.opt_solid.IsChecked = bool(ifc.get("solid_model"))
        self.opt_bbox.IsChecked = bool(ifc.get("bounding_box"))
        self.opt_rooms.IsChecked = bool(ifc.get("rooms_in_view"))
        self.opt_steel.IsChecked = bool(ifc.get("steel"))
        self.opt_site_elev.IsChecked = bool(ifc.get("site_elevation"))
        self.opt_type_name.IsChecked = bool(ifc.get("type_name_only"))
        self.opt_triangulation.IsChecked = bool(ifc.get("triangulation_only"))
        self.opt_zip.IsChecked = bool(ifc.get("zip"))
        self.opt_user_psets.IsChecked = bool(ifc.get("user_psets"))
        self.user_psets_tb.Text = ifc.get("user_psets_file", u"") or u""
        self.mapping_tb.Text = ifc.get("mapping_file", u"") or u""

    def _apply_settings(self, s):
        (self.source_acc_rb if s.get("source") == "acc" else self.source_local_rb).IsChecked = True
        (self.output_acc_rb if s.get("output") == "acc" else self.output_local_rb).IsChecked = True
        (self.run_bg_rb if s.get("run_by") == "background" else self.run_session_rb).IsChecked = True
        counts = [2, 3, 4, 6, 8]
        self.run_instances_cb.SelectedIndex = counts.index(s.get("instances")) if s.get("instances") in counts else 0
        self._acc_output = s.get("acc_output")
        if self._acc_output:
            self.output_acc_tb.Text = u"Last folder: {0}. After CONTINUE you can use it, add a " \
                u"new folder in it, or pick another.".format(acc_upload.dest_label(self._acc_output))
        self.open_folder_cb.IsChecked = bool(s.get("open_folder", True))
        (self.scope_views_rb if s.get("scope") == "views" else self.scope_model_rb).IsChecked = True
        self.view_contains_tb.Text = s.get("view_contains", "NAVIS")
        self.view_all_cb.IsChecked = bool(s.get("view_all", True))
        self._apply_ifc(s.get("ifc", {}))
        self.preset_cb.SelectedIndex = max(0, min(len(S.PRESETS), int(s.get("preset", 0) or 0)))
        lk = s.get("links", {})
        {S.MODE_NONE: self.links_none_rb, S.MODE_SAME_PROJECT: self.links_same_project_rb,
         S.MODE_SAME_SITE: self.links_same_site_rb}.get(lk.get("mode"), self.links_separate_rb).IsChecked = True
        (self.mirror_skip_rb if lk.get("mirror") == S.MIRROR_SKIP else self.mirror_copy_rb).IsChecked = True
        self.link_group_cb.IsChecked = bool(lk.get("group", True))
        self.link_include_tb.Text = lk.get("include", u"") or u""
        self.link_exclude_tb.Text = lk.get("exclude", u"") or u""
        nm = s.get("naming", {})
        self.name_delimiter_tb.Text = nm.get("delimiter", "-")
        self.name_template_tb.Text = nm.get("template", "")
        self.name_folder_structure_tb.Text = nm.get("folder_structure", "")
        self.name_output_template_tb.Text = nm.get("output_template", S.DEFAULT_FILE_TEMPLATE)
        self.name_link_template_tb.Text = nm.get("link_template", S.DEFAULT_LINK_TEMPLATE)

    # -- events
    def preset_changed(self, sender, args):
        if not self._ready or self.preset_cb.SelectedIndex < 1:
            return
        ifc = self._read_ifc()
        ifc.update(S.PRESETS[self.preset_cb.SelectedIndex - 1][1])
        self._apply_ifc(ifc)

    def scope_changed(self, sender, args):
        if self._ready:
            self._sync_enabled()

    def links_changed(self, sender, args):
        if self._ready:
            self._sync_enabled()

    def _sync_enabled(self):
        views = self.scope_views_rb.IsChecked is True
        self.view_contains_tb.IsEnabled = views
        self.view_all_cb.IsEnabled = views
        self.opt_rooms.IsEnabled = views
        self.links_panel.IsEnabled = self.links_none_rb.IsChecked is not True

    # -- read the controls
    def _read_ifc(self):
        names = [n for _l, n in self._versions]
        ifc = dict(S.DEFAULT_IFC)
        if names:
            ifc["version"] = names[max(0, self.version_cb.SelectedIndex)]
        ifc.update({
            "space_boundaries": max(0, self.space_cb.SelectedIndex),
            "tessellation": S.TESSELLATION_CHOICES[max(0, self.tess_cb.SelectedIndex)][1],
            "placement": S.PLACEMENT_CHOICES[max(0, self.placement_cb.SelectedIndex)][1],
            "phase": S.PHASE_LAST if self.phase_cb.SelectedIndex == 1 else S.PHASE_DEFAULT,
            "base_quantities": self.opt_base_quantities.IsChecked is True,
            "split_walls": self.opt_split_walls.IsChecked is True,
            "common_psets": self.opt_common_psets.IsChecked is True,
            "revit_psets": self.opt_revit_psets.IsChecked is True,
            "schedule_psets": self.opt_schedule_psets.IsChecked is True,
            "material_psets": self.opt_material_psets.IsChecked is True,
            "export_2d": self.opt_2d.IsChecked is True,
            "parts": self.opt_parts.IsChecked is True,
            "solid_model": self.opt_solid.IsChecked is True,
            "bounding_box": self.opt_bbox.IsChecked is True,
            "rooms_in_view": self.opt_rooms.IsChecked is True,
            "steel": self.opt_steel.IsChecked is True,
            "site_elevation": self.opt_site_elev.IsChecked is True,
            "type_name_only": self.opt_type_name.IsChecked is True,
            "triangulation_only": self.opt_triangulation.IsChecked is True,
            "zip": self.opt_zip.IsChecked is True,
            "user_psets": self.opt_user_psets.IsChecked is True,
            "user_psets_file": (self.user_psets_tb.Text or u"").strip(),
            "mapping_file": (self.mapping_tb.Text or u"").strip(),
        })
        return ifc

    def _gather_config(self):
        if self.links_none_rb.IsChecked is True:
            mode = S.MODE_NONE
        elif self.links_same_project_rb.IsChecked is True:
            mode = S.MODE_SAME_PROJECT
        elif self.links_same_site_rb.IsChecked is True:
            mode = S.MODE_SAME_SITE
        else:
            mode = S.MODE_SEPARATE
        return {
            "source": "acc" if self.source_acc_rb.IsChecked is True else "local",
            "output": "acc" if self.output_acc_rb.IsChecked is True else "local",
            "acc_output": self._acc_output,
            "run_by": "background" if self.run_bg_rb.IsChecked is True else "session",
            "instances": [2, 3, 4, 6, 8][max(0, self.run_instances_cb.SelectedIndex)],
            "open_folder": self.open_folder_cb.IsChecked is True,
            "scope": "views" if self.scope_views_rb.IsChecked is True else "model",
            "view_contains": (self.view_contains_tb.Text or u"").strip(),
            "view_all": self.view_all_cb.IsChecked is True,
            "preset": max(0, self.preset_cb.SelectedIndex),
            "ifc": self._read_ifc(),
            "links": {
                "mode": mode,
                "mirror": S.MIRROR_SKIP if self.mirror_skip_rb.IsChecked is True else S.MIRROR_COPY,
                "group": self.link_group_cb.IsChecked is True,
                "include": (self.link_include_tb.Text or u"").strip(),
                "exclude": (self.link_exclude_tb.Text or u"").strip(),
            },
            "naming": {
                "delimiter": self.name_delimiter_tb.Text or u"-",
                "template": (self.name_template_tb.Text or u"").strip(),
                "folder_structure": (self.name_folder_structure_tb.Text or u"").strip(),
                "output_template": (self.name_output_template_tb.Text or u"").strip() or S.DEFAULT_FILE_TEMPLATE,
                "link_template": (self.name_link_template_tb.Text or u"").strip() or S.DEFAULT_LINK_TEMPLATE,
            },
        }

    def continue_click(self, sender, args):
        self._finish("run")

    def schedule_click(self, sender, args):
        self._finish("schedule")

    def _finish(self, result):
        config = self._gather_config()
        if config["scope"] == "views" and not S.terms(config["view_contains"]):
            self.status_tb.Text = "Enter at least one text the view name should contain."
            return
        ifc = config["ifc"]
        if ifc["user_psets"] and not ifc["user_psets_file"]:
            self.status_tb.Text = "Enter the file for the user-defined property sets, or untick that box."
            return
        for key in ("user_psets_file", "mapping_file"):
            if ifc[key] and not os.path.isfile(ifc[key]):
                self.status_tb.Text = u"File not found: {0}".format(ifc[key])
                return
        _save_settings(config)
        self.config = config
        self.result = result
        self.Close()

    def close_click(self, sender, args):
        self.Close()


# ==========================================================================
# sources, preview, runs (same shape as DeeNWCs)
# ==========================================================================
def _pick_local_documents(uiapp):
    docs = []
    try:
        for d in uiapp.Application.Documents:
            try:
                if d.IsLinked or d.IsFamilyDocument:
                    continue
            except Exception:
                pass
            docs.append(d)
    except Exception:
        pass
    if not docs:
        forms.alert("No open documents found.", title="DeeIFC")
        return []
    if len(docs) == 1:
        return docs
    by_title = {}
    for d in docs:
        try:
            by_title[d.Title] = d
        except Exception:
            pass
    selected = forms.SelectFromList.show(
        sorted(by_title.keys()), title="DeeIFC - Select open document(s) to export",
        multiselect=True, button_name="Export Selected")
    return [by_title[n] for n in selected] if selected else []


def _run_local(uiapp, docs, config, export_folder, uploader=None):
    results = []
    dismissed_log = []
    dialog_handler = afb.make_dialog_handler(dismissed_log)
    uiapp.DialogBoxShowing += dialog_handler
    dee_known_dialogs.attach_failures(uiapp)
    try:
        total = len(docs)
        with _SafeProgress(title=u"DeeIFC — exporting IFC...", cancellable=True) as pb:
            if uploader is not None:
                uploader.progress_bar = pb
            for i, doc in enumerate(docs):
                if pb.cancelled:
                    results.append((None, doc.Title, "-", "Cancelled"))
                    break
                pb.update_progress(i, total)
                before = len(dismissed_log)
                doc_results = _export_for_document(doc, doc.Title, config, export_folder, set(), uploader)
                for msg, _sev in dismissed_log[before:]:
                    results.append((_INFO, doc.Title, "-", msg))
                results.extend(doc_results)
    finally:
        dee_known_dialogs.detach_failures(uiapp)
        uiapp.DialogBoxShowing -= dialog_handler
    return results


def _pick_acc_files(uiapp, ask_close=True):
    try:
        token = acc_auth.get_access_token()
    except Exception as e:
        forms.alert("Authentication failed:\n{0}".format(e))
        return None
    hub_result = afb.pick_hub(token)
    if hub_result is None:
        return None
    hub_id, region, _hub_name = hub_result
    project_result = afb.pick_project(hub_id, token)
    if project_result is None:
        return None
    project_id, _project_name = project_result
    all_items = afb.list_project_files(hub_id, project_id, token, _CACHE_FILE)
    if not all_items:
        return None
    selected_names = afb.pick_files_to_open(
        all_items, title="Select Files to Batch-Export IFC", button_name="Export Selected")
    if not selected_names:
        return None
    close_after = ask_close and forms.alert(
        "Close each document after exporting it? Recommended for large batches, to avoid "
        "running out of memory with many documents left open.",
        title="DeeIFC", yes=True, no=True)
    return {"token": token, "region": region, "project_id": project_id, "all_items": all_items,
            "selected_names": selected_names, "close_after": close_after}


def _run_acc(uiapp, acc_ctx, config, export_folder, uploader=None):
    region, project_id = acc_ctx["region"], acc_ctx["project_id"]
    all_items, selected_names = acc_ctx["all_items"], acc_ctx["selected_names"]
    token, close_after = acc_ctx["token"], acc_ctx["close_after"]
    results = []
    dismissed_log = []
    dialog_handler = afb.make_dialog_handler(dismissed_log)
    uiapp.DialogBoxShowing += dialog_handler
    dee_known_dialogs.attach_failures(uiapp)
    try:
        total = len(selected_names)
        with _SafeProgress(title=u"DeeIFC — batch exporting IFC...", cancellable=True) as pb:
            if uploader is not None:
                uploader.progress_bar = pb
            for i, name in enumerate(selected_names):
                if pb.cancelled:
                    results.append((None, name, "-", "Cancelled"))
                    break
                pb.update_progress(i, total)
                try:
                    token = acc_auth.get_access_token(interactive=False)
                except Exception:
                    pass
                before = len(dismissed_log)
                ui_doc, detail = afb.open_cloud_file(
                    uiapp, region, project_id, all_items[name], token, close_worksets=False, tries=3)
                for msg, _sev in dismissed_log[before:]:
                    results.append((_INFO, name, "-", msg))
                if ui_doc is None:
                    results.append((False, name, "-", "Could not open: {0}".format(detail)))
                    continue
                doc = ui_doc.Document
                results.extend(_export_for_document(doc, name, config, export_folder, set(), uploader))
                if close_after:
                    try:
                        doc.Close(False)
                    except Exception:
                        pass
    finally:
        dee_known_dialogs.detach_failures(uiapp)
        uiapp.DialogBoxShowing -= dialog_handler
    return results


def _show_preview_and_confirm(file_labels, config, export_folder, acc_dest=None):
    """Prints the folder + file-name pattern each model will get, then asks
    to proceed. The link and view names are only known once a model is open,
    so they show as {LinkName} / {ViewName}."""
    nm = config["naming"]
    labels = S.split_template(nm.get("template", ""), nm.get("delimiter", "-"))
    scope_is_view = config.get("scope") == "views"
    links = config["links"]["mode"]

    def shown(folder):
        if acc_dest is None:
            return folder
        sub = os.path.relpath(folder, export_folder)
        parts = [] if sub == "." else sub.split(os.sep)
        return u" / ".join([u"ACC: " + acc_upload.dest_label(acc_dest)] + parts)

    lines = [u"**DeeIFC — Preview**", u"", u"- Destination base folder: `{0}`".format(shown(export_folder)),
             u"- IFC version: `{0}`, whole model: {1}".format(config["ifc"]["version"], u"no, per view" if scope_is_view else u"yes"),
             u"- Links: {0}".format({S.MODE_NONE: u"not exported", S.MODE_SEPARATE: u"own file each",
                                     S.MODE_SAME_PROJECT: u"inside the host file (same project)",
                                     S.MODE_SAME_SITE: u"inside the host file (same site)"}[links])]
    if links != S.MODE_NONE:
        lines.append(u"- Mirrored links: {0}".format(
            u"left out" if config["links"]["mirror"] == S.MIRROR_SKIP else u"exported from a mirrored copy"))
    if labels:
        lines.append(u"- Naming template labels: {0}".format(", ".join(labels)))
    lines.append(u"")
    for name in file_labels:
        segments = S.parse_segments(S.strip_rvt(name), nm.get("delimiter", "-"), labels)
        folder, host = S.resolve_output(name, u"{ViewName}", nm, export_folder, scope_is_view=scope_is_view)
        _f, link = S.resolve_output(name, u"{ViewName}", nm, export_folder, link_name=u"{LinkName}",
                                    mirrored=False, scope_is_view=scope_is_view)
        seg = (u", ".join(u"{0}={1}".format(k, v or "(missing)") for k, v in segments.items())
               if segments else u"(none)")
        lines.append(u"- **{0}**".format(name))
        lines.append(u"  - folder: `{0}`".format(shown(folder)))
        lines.append(u"  - host file: `{0}.ifc`".format(host))
        if links == S.MODE_SEPARATE:
            lines.append(u"  - link files: `{0}.ifc` (mirrored: a second dash before the link name)".format(link))
        lines.append(u"  - segments: {0}".format(seg))
    output.print_md(u"\n".join(lines))
    return forms.alert(u"Preview printed to the output window above ({0:,} model(s)). Proceed with export?"
                       .format(len(file_labels)), title="DeeIFC - Preview", yes=True, no=True)


def _exporter_available(uiapp):
    if _has_exporter():
        return True
    version = uiapp.Application.VersionNumber
    forms.alert(
        u"Revit {0} has no IFC exporter available, so it can't create IFC files.".format(version),
        sub_msg=u"Install Autodesk's IFC add-in for Revit {0} (the open-source IFC exporter), restart "
                u"Revit and run DeeIFC again.".format(version),
        title="DeeIFC")
    return False


def _pick_acc_output(config):
    dest = afb.pick_save_destination(config.get("acc_output"))
    if dest is not None:
        config["acc_output"] = dest
        _save_settings(config)
    return dest


def _staging_folder():
    base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DeePack", "DeeIFC")
    if not os.path.isdir(base):
        os.makedirs(base)
    return tempfile.mkdtemp(prefix="acc_", dir=base)


def _run_background(uiapp, config, export_folder, acc_dest, uploader, docs, acc_ctx):
    """The same export over several background Revits (lib/dee_background +
    ifc_worker.py) while this one waits and shows their progress."""
    import dee_schedule_core
    import dee_schedule_engine
    results, items = [], []
    if docs is not None:
        for doc in docs:
            skip = False
            try:
                src = dee_schedule_engine.source_from_doc(doc)
            except dee_schedule_core.ScheduleError as e:
                results.append((False, doc.Title, "-", u"{0}".format(e)))
                skip = True
            if skip:
                continue
            items.append({"key": u"{0}:{1}".format(len(items), doc.Title), "name": doc.Title, "source": src})
    else:
        for name in acc_ctx["selected_names"]:
            skip = False
            try:
                src = dee_schedule_engine.source_from_acc(
                    acc_ctx["region"], acc_ctx["project_id"], acc_ctx["all_items"][name], acc_ctx["token"], name)
            except Exception as e:
                results.append((False, name, "-", u"Could not read it from ACC: {0}".format(e)))
                skip = True
            if skip:
                continue
            items.append({"key": u"{0}:{1}".format(len(items), name), "name": name, "source": src})
    if not items:
        return results

    options = {"config": config, "export_folder": export_folder, "acc_dest": acc_dest,
               "delete_errors": dee_known_dialogs.delete_errors_enabled()}
    count = max(1, min(int(config.get("instances") or 2), len(items)))
    try:
        job = bg.BackgroundJob.start(
            "DeeIFC", "ifc_worker", "process_model", items, options,
            str(uiapp.Application.VersionNumber), instances=count,
            extra_paths=[_THIS_DIR], addins=["Revit.IFC"],
            log=lambda text: output.print_md(u"{0}".format(text)))
    except Exception as e:
        results.append((False, "-", "-", u"Could not start the background Revits: {0}".format(e)))
        return results

    output.print_md(u"**DeeIFC** - {0} model(s) in {1} background Revit(s). Each one opens its "
                    u"first model in about a minute. Logs: `{2}`".format(len(items), count, job.root))
    stopped = False
    with _SafeProgress(title="DeeIFC - background Revits exporting...", cancellable=True,
                       auto_stop=False) as pb:
        while True:
            if pb.cancelled and not stopped:
                job.stop()
                stopped = True
                output.print_md(u"Stop requested - each Revit finishes its current model.")
            done, _how = job.poll(lambda tag, line: output.print_md(u"`{0}` {1}".format(tag, line)))
            pb.update_progress(len(job.results()), len(items))
            if done:
                break
            time.sleep(2)

    got = job.results()
    for item in items:
        res = got.get(item["key"])
        if res is None:
            results.append((None if stopped else False, item["name"], "-",
                            u"Stopped before this model" if stopped else
                            u"Not exported: the background Revit ended before reaching it"))
            continue
        rows = res.get("rows") or [[False, item["name"], "-", res.get("detail") or
                                    u"Not exported: the background Revit gave no result for this model"]]
        for row in rows:
            results.append(tuple(row))
        if uploader is not None:
            for path, detail in res.get("failed_uploads") or []:
                uploader.failed.append((path, detail))
    return results


def _retry_uploads(uploader, results):
    while uploader.failed:
        if not forms.alert(
                u"{0} IFC file(s) were exported but could not be saved on ACC:\n\n{1}\n\nTry again now?".format(
                    len(uploader.failed), uploader.failed[0][1]), title="DeeIFC", yes=True, no=True):
            return results
        skip = False
        try:
            acc_auth.get_access_token(account=uploader.dest.get("account") or None, scope=acc_auth.SCOPE_CREATE)
        except Exception as e:
            forms.alert(u"Authentication failed:\n{0}".format(e), title="DeeIFC")
            skip = True
        if skip:
            continue
        with _SafeProgress(title="DeeIFC - saving on ACC...", cancellable=True) as pb:
            uploader.progress_bar = pb
            for old_detail, ok, detail in uploader.retry():
                results = [(ok, r[1], r[2], detail) if r[3] == old_detail else r for r in results]
        uploader.progress_bar = None
    return results


def _schedule(uiapp, config):
    """Picks the models exactly as a normal run would, then hands them to
    the Schedule dialog instead of exporting."""
    import dee_schedule_core
    import dee_schedule_engine
    import dee_schedule_ui

    note = ""
    if config["output"] == "acc":
        dest = _pick_acc_output(config)
        if dest is None:
            return
        note = (u"Every run saves the files in the output folder below and uploads them to ACC: {0}. "
                u"It uses your saved Autodesk sign-in; open any ACC tool now and then to keep it alive."
                .format(acc_upload.dest_label(dest)))
    sources = []
    if config["source"] == "local":
        docs = _pick_local_documents(uiapp)
        if not docs:
            return
        for doc in docs:
            try:
                sources.append(dee_schedule_engine.source_from_doc(doc))
            except dee_schedule_core.ScheduleError as e:
                forms.alert(u"{0}".format(e), title="DeeIFC")
                return
    else:
        acc = _pick_acc_files(uiapp, ask_close=False)
        if acc is None:
            return
        with _SafeProgress(title="DeeIFC - reading the selected cloud models...", cancellable=True) as pb:
            for i, name in enumerate(acc["selected_names"]):
                if pb.cancelled:
                    return
                pb.update_progress(i, len(acc["selected_names"]))
                try:
                    sources.append(dee_schedule_engine.source_from_acc(
                        acc["region"], acc["project_id"], acc["all_items"][name], acc["token"], name))
                except Exception as e:
                    forms.alert(u"{0} could not be read from ACC and is left out:\n{1}".format(name, e),
                                title="DeeIFC")
        if not sources:
            return
    what = (u"views containing {0}".format(S.terms_label(config["view_contains"]))
            if config["scope"] == "views" else u"the whole model")
    dee_schedule_ui.schedule(
        "DeeIFC", uiapp, sources,
        {"config": config, "delete_errors": dee_known_dialogs.delete_errors_enabled()},
        name=u"IFC - {0}".format(sources[0]["label"] if len(sources) == 1 else "{0} models".format(len(sources))),
        summary=u"IFC of {0}, {1} model(s), links: {2}{3}".format(
            what, len(sources), config["links"]["mode"],
            u", saved on ACC: {0}".format(acc_upload.dest_label(config["acc_output"]))
            if config["output"] == "acc" else u""),
        note=note)


def scheduled_run(ctx, task):
    """DeeSchedule's entry point (lib/dee_schedule_engine.py)."""
    if not _has_exporter():
        raise Exception("this Revit has no IFC exporter available")
    config = task["payload"]["config"]
    folder = ctx.folder()
    sources = task["sources"]
    uploader = acc_upload.Uploader(config["acc_output"], folder) if config.get("output") == "acc" else None
    for i, src in enumerate(sources):
        if not ctx.progress(i, len(sources), src["label"]):
            return
        skip = False
        try:
            doc = ctx.open_model(src)
        except Exception as e:
            ctx.add(False, src["label"], u"could not open: {0}".format(e))
            skip = True
        if skip:
            continue
        for ok, label, what, detail in _export_for_document(doc, src["label"], config, folder, set(), uploader):
            ctx.add(ok, u"{0} [{1}]".format(label, what), detail)
        ctx.close_model(doc)


def main():
    uiapp = __revit__
    if not _exporter_available(uiapp):
        return

    window = DeeIFCOptionsWindow(_XAML_FILE)
    window.ShowDialog()
    if window.result not in ("run", "schedule") or window.config is None:
        return
    config = window.config
    if window.result == "schedule":
        _schedule(uiapp, config)
        return

    acc_dest = None
    uploader = None
    if config["output"] == "acc":
        acc_dest = _pick_acc_output(config)
        if acc_dest is None:
            return
        export_folder = _staging_folder()
        uploader = acc_upload.Uploader(acc_dest, export_folder, delete_after=True)
    else:
        folder_dlg = FolderBrowserDialog()
        folder_dlg.Description = "Choose a folder to save the exported IFC files"
        if folder_dlg.ShowDialog() != DialogResult.OK:
            return
        export_folder = folder_dlg.SelectedPath
    try:
        _run(uiapp, config, export_folder, acc_dest, uploader)
    finally:
        if uploader is not None and not uploader.failed:
            shutil.rmtree(export_folder, ignore_errors=True)


def _run(uiapp, config, export_folder, acc_dest, uploader):
    docs = None
    acc_ctx = None
    if config["source"] == "local":
        docs = _pick_local_documents(uiapp)
        if not docs:
            return
        file_labels = [d.Title for d in docs]
    else:
        acc_ctx = _pick_acc_files(uiapp, ask_close=config.get("run_by") != "background")
        if acc_ctx is None:
            return
        file_labels = acc_ctx["selected_names"]
    if not _show_preview_and_confirm(file_labels, config, export_folder, acc_dest):
        return

    if config.get("run_by") == "background":
        results = _run_background(uiapp, config, export_folder, acc_dest, uploader, docs, acc_ctx)
    elif config["source"] == "local":
        results = _run_local(uiapp, docs, config, export_folder, uploader)
    else:
        results = _run_acc(uiapp, acc_ctx, config, export_folder, uploader)
    if uploader is not None:
        uploader.progress_bar = None
        results = _retry_uploads(uploader, results)
    if not results:
        return

    html = '<h2 style="font-family:sans-serif;color:#ddd;">DeeIFC Results</h2>'
    for ok, name, what, detail in results:
        if ok == _INFO:
            colour, icon = "#37474f", "&#8505;"
        elif ok is None:
            colour, icon = "#455a64", "&#9888;"
        elif ok:
            colour, icon = "#2e7d32", "&#10003;"
        else:
            colour, icon = "#c62828", "&#10007;"
        html += (u'<div style="padding:6px 12px;margin:2px 0;background:{0};color:#fff;border-radius:4px;'
                 u'font-family:monospace;font-size:12px;"><b>{1}</b> [{2}] &nbsp;{3}&nbsp; {4}</div>'
                 .format(colour, name, what, icon, detail))
    ok_count = sum(1 for r in results if r[0] is True)
    fail_count = sum(1 for r in results if r[0] is False)
    skip_count = sum(1 for r in results if r[0] is None)
    html += ('<hr><b style="font-family:sans-serif;">{0} IFC export(s) done, {1} failed, {2} '
             'skipped/cancelled.</b>'.format(ok_count, fail_count, skip_count))
    output.print_html(html)
    if config.get("open_folder") and acc_dest is None and ok_count:
        try:
            os.startfile(export_folder)
        except Exception:
            pass


if not _SCHEDULED:
    main()
