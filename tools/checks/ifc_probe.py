# -*- coding: utf-8 -*-
"""DeeIFC live probe - exports for real, inside Revit, from models it builds
itself: a host with one wall and three instances of a linked model (one at the
origin, one moved and turned, one MIRRORED), then reads the IFC files back and
checks where every wall landed.

Run it from a normal shell (it starts the Revit, with the IFC exporter's
manifest handed over, and prints the log):

    python tools/checks/ifc_probe.py --revit=2024
    python tools/checks/ifc_probe.py --revit=2026

Needs `pyrevit` on the PATH and the IFC exporter installed for that Revit year.
Result: tools/checks/themes/ifc_probe_<year>.log ; the last line is PASS / FAIL.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
EXT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(HERE, "themes")


# ==========================================================================
# 1. outside Revit: start one with the IFC add-in and wait for the log
# ==========================================================================
def launcher():
    year = "2024"
    for a in sys.argv[1:]:
        if a.startswith("--revit="):
            year = a.split("=", 1)[1]
    sys.path.insert(0, os.path.join(EXT, "lib"))
    import dee_background as bg
    if not os.path.isdir(OUT):
        os.makedirs(OUT)
    log = os.path.join(OUT, "ifc_probe_{0}.log".format(year))
    if os.path.exists(log):
        os.remove(log)
    folder = tempfile.mkdtemp(prefix="dee_ifc_addins_")
    copied, missing = bg.prepare_addins(["Revit.IFC"], year, folder)
    print("add-ins handed over: {0}, missing: {1}".format(copied, missing))
    cmd = ["pyrevit", "run", os.path.abspath(__file__), "--revit=" + year, "--allowdialogs"]
    if copied:
        cmd += ["--import", folder]
    proc = subprocess.Popen(cmd)
    start = time.time()
    seen = 0
    while time.time() - start < 1500:
        time.sleep(5)
        if os.path.exists(log):
            with io.open(log, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()
            for line in lines[seen:]:
                print(line)
            seen = len(lines)
            if lines and lines[-1].strip() in ("PASS", "FAIL"):
                break
        if proc.poll() is not None and not os.path.exists(log):
            break
    shutil.rmtree(folder, ignore_errors=True)
    print("done in {0:.0f} s".format(time.time() - start))
    return 0


# pyRevit hands the Revit session over as a BUILTIN, not as a global of the script.
try:
    _SESSION = __revit__  # noqa: F821
except NameError:
    _SESSION = None
if _SESSION is None:
    if __name__ == "__main__":
        sys.exit(launcher())
    raise SystemExit

# ==========================================================================
# 2. inside Revit
# ==========================================================================
sys.path.insert(0, os.path.join(EXT, "lib"))
WORK = tempfile.mkdtemp(prefix="dee_ifc_probe_")
os.environ["DEE_SCHEDULE_DIR"] = os.path.join(WORK, "store")
uiapp = _SESSION
app = uiapp.Application
if not os.path.isdir(OUT):
    os.makedirs(OUT)
LOG = os.path.join(OUT, "ifc_probe_{0}.log".format(app.VersionNumber))
lines, failed = [], []


def log(text):
    lines.append(u"{0}".format(text))
    with io.open(LOG, "w", encoding="utf-8") as f:
        f.write(u"\n".join(lines))


def check(what, ok, detail=""):
    log(u"{0}  {1}  {2}".format("ok  " if ok else "FAIL", what, detail))
    if not ok:
        failed.append(what)


# ---- a small IFC reader: wall placements in the file's own world ----------
def split_top(text):
    out, depth, cur, quote = [], 0, [], False
    for ch in text:
        if ch == "'":
            quote = not quote
        if not quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                out.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    out.append("".join(cur).strip())
    return out


def read_ifc(path):
    with io.open(path, "r", encoding="latin-1") as f:
        text = f.read()
    ents = {}
    for stmt in re.split(r";\s*\n", text):
        stmt = " ".join(stmt.split())
        m = re.match(r"#(\d+)\s*=\s*([A-Za-z0-9_]+)\s*\((.*)\)\s*$", stmt)
        if m:
            ents[int(m.group(1))] = (m.group(2).upper(), split_top(m.group(3)))
    return ents


def _ref(a):
    return int(a[1:]) if a and a.startswith("#") else None


def _vec(ents, eid, n=3):
    name, args = ents[eid]
    nums = [float(v) for v in args[0].strip("()").split(",") if v.strip()]
    return tuple((nums + [0.0] * 3)[:3])


def _norm(v):
    l = sum(x * x for x in v) ** 0.5
    return tuple(x / l for x in v)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def axis_transform(ents, eid, S):
    name, args = ents[eid]
    loc = _vec(ents, _ref(args[0]))
    z = _vec(ents, _ref(args[1])) if len(args) > 1 and _ref(args[1]) else (0.0, 0.0, 1.0)
    x = _vec(ents, _ref(args[2])) if len(args) > 2 and _ref(args[2]) else (1.0, 0.0, 0.0)
    z = _norm(z)
    d = sum(a * b for a, b in zip(x, z))
    x = _norm(tuple(a - d * b for a, b in zip(x, z)))
    y = _cross(z, x)
    return S.make_transform(loc, x, y, z)


def placement_world(ents, eid, S, cache):
    if eid in cache:
        return cache[eid]
    name, args = ents[eid]
    local = axis_transform(ents, _ref(args[1]), S)
    parent = _ref(args[0])
    world = S.multiply(placement_world(ents, parent, S, cache), local) if parent else local
    cache[eid] = world
    return world


def walls(path, S):
    """({wall name: (origin, x axis)}, all entities) in the file's world, in the
    file's units. A name is only unique inside ONE link; wall_count() counts
    every wall entity, whatever its name."""
    ents = read_ifc(path)
    cache, found = {}, {}
    for eid, (name, args) in ents.items():
        if name.startswith("IFCWALL") and not name.endswith("TYPE") and len(args) > 5 and _ref(args[5]):
            w = placement_world(ents, _ref(args[5]), S, cache)
            found[args[2].strip("'")] = (w[0], w[1])
    return found, ents


def wall_count(ents):
    return sum(1 for n, a in ents.values() if n.startswith("IFCWALL") and not n.endswith("TYPE"))


def count(ents, prefix):
    return sum(1 for n, _a in ents.values() if n == prefix)


def near(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def lands(path, ref, mt, what):
    """Every wall of the link file at `path` must sit where transform `mt` puts the
    reference (identity-placed) link's wall. The file is in millimetres."""
    got, _e = walls(path, S_MOD)
    good, detail = True, []
    for wname, (o0, x0) in ref.items():
        exp_o = S_MOD.apply_point(S_MOD.make_transform(
            (mt[0][0] * 304.8, mt[0][1] * 304.8, mt[0][2] * 304.8), mt[1], mt[2], mt[3]), o0)
        exp_x = S_MOD.apply_vector(mt, x0)
        if wname not in got:
            good = False
            detail.append("missing " + wname)
            continue
        go, gx = got[wname]
        if not (near(go, exp_o, 1.5) and near(gx, exp_x, 1e-4)):
            good = False
        detail.append("{0}: got {1} {2} expected {3} {4}".format(
            wname[-8:], [round(v, 1) for v in go], [round(v, 3) for v in gx],
            [round(v, 1) for v in exp_o], [round(v, 3) for v in exp_x]))
    check(what, good, "; ".join(detail))


def eid(element_id):
    try:
        return int(element_id.Value)
    except Exception:
        return int(element_id.IntegerValue)


def main():
    import dee_schedule_engine as engine
    from System.Collections.Generic import List
    from Autodesk.Revit.DB import (UnitSystem, SaveAsOptions, Transaction, FilteredElementCollector, Level,
                                   Wall, Line, XYZ, ElementId, ElementTransformUtils, Plane, RevitLinkType,
                                   RevitLinkInstance, RevitLinkOptions, ImportPlacement, ModelPathUtils,
                                   ViewFamilyType, ViewFamily, View3D)
    sp = engine.load_runner(uiapp, "DeeIFC")
    global S_MOD
    S = sp["S"]
    S_MOD = S
    sp["_save_settings"] = lambda s: None
    sp["_load_settings"] = lambda: json.loads(json.dumps(sp["_DEFAULT_SETTINGS"]))
    check("IFC exporter available in this Revit", sp["_has_exporter"](), app.VersionNumber)
    check("link export scope class found", sp["IFCLinkDocumentExportScope"] is not None
          or int(app.VersionNumber) < 2022, str(sp["IFCLinkDocumentExportScope"]))
    check("IFC GUID helper found", sp["ExporterIFCUtils"] is not None)
    log(u"versions offered: {0}".format([n for _l, n in sp["_available_versions"]()]))

    ft = lambda m: m / 0.3048

    # ---- the options window (no export yet) -------------------------------
    win = sp["DeeIFCOptionsWindow"](sp["_XAML_FILE"])
    check("window opens with IFC versions listed", win.version_cb.Items.Count >= 3, win.version_cb.Items.Count)
    win.preset_cb.SelectedIndex = 2           # Reference (IFC4 RV)
    check("a preset fills the controls", win._read_ifc()["version"] == "IFC4RV" and win.opt_base_quantities.IsChecked is False,
          win._read_ifc()["version"])
    win.links_none_rb.IsChecked = True
    check("'don't export links' greys the link choices", win.links_panel.IsEnabled is False)
    win.links_same_site_rb.IsChecked = True
    check("any other link mode brings them back", win.links_panel.IsEnabled is True)
    win.scope_views_rb.IsChecked = True
    win.view_contains_tb.Text = u" ; "
    win._finish("run")
    check("views scope without a text is refused", win.config is None and "at least one text" in win.status_tb.Text,
          win.status_tb.Text)
    win.view_contains_tb.Text = u"NAVIS"
    win.mirror_skip_rb.IsChecked = True
    win._finish("run")
    c = win.config or {}
    check("window hands over links + mirror + scope settings",
          c.get("links", {}).get("mode") == "same_site" and c["links"]["mirror"] == "skip" and c.get("scope") == "views",
          c.get("links"))

    # ---- the models --------------------------------------------------------
    link_path = os.path.join(WORK, "Link Model.rvt")
    link = app.NewProjectDocument(UnitSystem.Metric)
    t = Transaction(link, "walls")
    t.Start()
    level = FilteredElementCollector(link).OfClass(Level).FirstElement()
    Wall.Create(link, Line.CreateBound(XYZ(ft(5), 0, 0), XYZ(ft(25), 0, 0)), level.Id, False)
    Wall.Create(link, Line.CreateBound(XYZ(ft(25), 0, 0), XYZ(ft(25), ft(8), 0)), level.Id, False)
    t.Commit()
    link.SaveAs(link_path, SaveAsOptions())
    link.Close(False)

    host_path = os.path.join(WORK, "Host Model.rvt")
    host = app.NewProjectDocument(UnitSystem.Metric)
    t = Transaction(host, "host")
    t.Start()
    level = FilteredElementCollector(host).OfClass(Level).FirstElement()
    Wall.Create(host, Line.CreateBound(XYZ(ft(-30), ft(-20), 0), XYZ(ft(-10), ft(-20), 0)), level.Id, False)
    res = RevitLinkType.Create(host, ModelPathUtils.ConvertUserVisiblePathToModelPath(link_path), RevitLinkOptions(False))
    type_id = res.ElementId
    i1 = RevitLinkInstance.Create(host, type_id, ImportPlacement.Origin)
    i2 = RevitLinkInstance.Create(host, type_id, ImportPlacement.Origin)
    i3 = RevitLinkInstance.Create(host, type_id, ImportPlacement.Origin)
    ElementTransformUtils.RotateElement(host, i2.Id, Line.CreateBound(XYZ(0, 0, 0), XYZ(0, 0, 1)), 0.5236)
    ElementTransformUtils.MoveElement(host, i2.Id, XYZ(ft(60), ft(30), 0))
    ElementTransformUtils.MirrorElements(
        host, List[ElementId]([i3.Id]), Plane.CreateByNormalAndOrigin(XYZ.BasisX, XYZ(ft(150), 0, 0)), False)
    vft = [x for x in FilteredElementCollector(host).OfClass(ViewFamilyType)
           if x.ViewFamily == ViewFamily.ThreeDimensional][0]
    View3D.CreateIsometric(host, vft.Id).Name = u"IFC Test"
    t.Commit()
    host.SaveAs(host_path, SaveAsOptions())
    ids = [i1.Id, i2.Id, i3.Id]
    m = [sp["_to_t"](host.GetElement(i).GetTotalTransform()) for i in ids]
    check("model: one link instance is mirrored, the others are not",
          [S.has_reflection(x) for x in m] == [False, False, True], [round(S.determinant(x), 3) for x in m])
    types_before = FilteredElementCollector(host).OfClass(RevitLinkType).GetElementCount()
    insts_before = FilteredElementCollector(host).OfClass(RevitLinkInstance).GetElementCount()
    work_root = sp["_work_root"]()
    leftovers_before = set(os.listdir(work_root))

    def config(**links):
        cfg = json.loads(json.dumps(sp["_DEFAULT_SETTINGS"]))
        cfg["ifc"]["placement"] = "Internal"
        cfg["links"].update(links)
        return cfg

    def run(name, cfg):
        folder = os.path.join(WORK, name)
        rows = sp["_export_for_document"](host, u"Host Model", cfg, folder, set(), None)
        for r in rows:
            log(u"    [{0}] {1} | {2} | {3}".format(r[0], r[1], r[2], r[3]))
        files = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
        log(u"    files: {0}".format(files))
        types = FilteredElementCollector(host).OfClass(RevitLinkType).GetElementCount()
        insts = FilteredElementCollector(host).OfClass(RevitLinkInstance).GetElementCount()
        check(name + ": host is left as it was (link types / instances)",
              (types, insts) == (types_before, insts_before), (types, insts))
        check(name + ": no mirrored copies left on disk", set(os.listdir(work_root)) == leftovers_before,
              sorted(set(os.listdir(work_root)) - leftovers_before))
        return rows, folder, files

    # ---- A: own file per link instance, mirrored one from a mirrored copy --
    log(u"== A: separate files, one per instance")
    rows, folder, files = run("A", config(mode="separate", group=False))
    expect = [u"Host Model-Link Model (link).ifc", u"Host Model-Link Model.ifc", u"Host Model.ifc",
              u"Host Model--Link Model.ifc"]
    check("A: host + three link files (the mirrored one marked with --)", sorted(files) == sorted(expect), files)
    if sorted(files) == sorted(expect):
        host_walls, host_ents = walls(os.path.join(folder, u"Host Model.ifc"), S)
        check("A: host file holds only the host wall", len(host_walls) == 1, list(host_walls))
        ref, ents = walls(os.path.join(folder, u"Host Model-Link Model.ifc"), S)
        check("A: link file holds the link's two walls", len(ref) == 2, list(ref))
        for fname, mt, label in ((u"Host Model-Link Model (link).ifc", m[1], "moved + turned"),
                                 (u"Host Model--Link Model.ifc", m[2], "MIRRORED")):
            lands(os.path.join(folder, fname), ref, mt, "A: " + label + " link lands where the instance is")

    # ---- B: instances of one link share a file -----------------------------
    log(u"== B: instances of one link, one file each from one Export call")
    rows, folder, files = run("B", config(mode="separate", group=True))
    id1, id2 = eid(i1.Id), eid(i2.Id)
    f1 = u"Host Model-Link Model-{0}.ifc".format(id1)
    f2 = u"Host Model-Link Model-{0}.ifc".format(id2)
    check("B: a file per instance, named with the instance id, and the mirrored one",
          sorted(files) == sorted([u"Host Model.ifc", f1, f2, u"Host Model--Link Model.ifc"]), files)
    if f1 in files and f2 in files:
        ref1, ents1 = walls(os.path.join(folder, f1), S)
        lands(os.path.join(folder, f2), ref1, m[1], "B: the second instance's file lands where that instance is")
        log(u"    instance file: {0} wall entities, {1} IfcBuilding, {2} IfcSite".format(
            wall_count(ents1), count(ents1, "IFCBUILDING"), count(ents1, "IFCSITE")))
        check("B: each instance file holds the link's 2 walls", wall_count(ents1) == 2, wall_count(ents1))

    # ---- C: links inside the host file -------------------------------------
    log(u"== C: inside the host file (same project)")
    rows, folder, files = run("C", config(mode="same_project"))
    check("C: one file only", files == [u"Host Model.ifc"], files)
    if files:
        w, ents = walls(os.path.join(folder, files[0]), S)
        log(u"    {0} wall entities in the host file, {1} IfcBuilding".format(wall_count(ents), count(ents, "IFCBUILDING")))
        check("C: host wall + 3 x 2 link walls", wall_count(ents) == 7, wall_count(ents))
    rows, folder, files = run("C2", config(mode="same_site"))
    if files:
        w, ents = walls(os.path.join(folder, files[0]), S)
        log(u"    same site: {0} wall entities, {1} IfcSite".format(wall_count(ents), count(ents, "IFCSITE")))
        check("C2: same site: all walls in one file", files == [u"Host Model.ifc"] and wall_count(ents) == 7,
              (files, wall_count(ents)))

    # ---- D: mirrored links left out, links off ----------------------------
    log(u"== D: mirrored links left out / links off")
    rows, folder, files = run("D", config(mode="separate", mirror="skip", group=True))
    check("D: no file for the mirrored link", sorted(files) == sorted([u"Host Model.ifc", f1, f2]), files)
    check("D: the mirrored link is listed in the results", any(u"mirrored" in (r[3] or u"") and r[0] is None for r in rows),
          [r[3] for r in rows])
    rows, folder, files = run("D2", config(mode="none"))
    check("D2: links off: the host file only", files == [u"Host Model.ifc"], files)
    rows, folder, files = run("D3", config(mode="separate", exclude=u"link model"))
    check("D3: name filter leaves every link out", files == [u"Host Model.ifc"], files)

    # ---- E: one file per view ----------------------------------------------
    log(u"== E: per view")
    cfg = config(mode="separate", group=True)
    cfg["scope"], cfg["view_contains"] = "views", u"IFC Test"
    rows, folder, files = run("E", cfg)
    check("E: host + link files carry the view name",
          sorted(files) == sorted([u"Host Model_IFC Test.ifc", u"Host Model-Link Model_IFC Test-{0}.ifc".format(id1),
                                   u"Host Model-Link Model_IFC Test-{0}.ifc".format(id2),
                                   u"Host Model--Link Model_IFC Test.ifc"]), files)

    # ---- F: IFC4 + zip ------------------------------------------------------
    log(u"== F: IFC4 reference view, packed")
    cfg = config(mode="none")
    cfg["ifc"].update({"version": "IFC4RV", "zip": True})
    rows, folder, files = run("F", cfg)
    check("F: an .ifczip is written", files == [u"Host Model.ifczip"], files)

    # ---- G: the same export in a background Revit --------------------------
    log(u"== G: a background Revit does the export (the IFC add-in is handed over)")
    printed = []

    class Out(object):
        def print_md(self, text):
            printed.append(text)

        def print_html(self, text):
            pass
    sp["output"] = Out()
    cfg = config(mode="separate", group=True)
    cfg["run_by"], cfg["instances"] = "background", 1
    folder = os.path.join(WORK, "G")
    rows = sp["_run_background"](uiapp, cfg, folder, None, None, [host], None)
    for r in rows:
        log(u"    [{0}] {1} | {2} | {3}".format(r[0], r[1], r[2], r[3]))
    files = sorted(os.listdir(folder)) if os.path.isdir(folder) else []
    log(u"    files: {0}".format(files))
    check("G: the background Revit wrote the same four files",
          sorted(files) == sorted([u"Host Model.ifc", f1, f2, u"Host Model--Link Model.ifc"]), files)
    check("G: no row failed", bool(rows) and all(r[0] is not False for r in rows), [r[3] for r in rows if r[0] is False])
    if u"Host Model--Link Model.ifc" in files and f2 in files:
        ref1, _e1 = walls(os.path.join(folder, f1), S)
        lands(os.path.join(folder, f2), ref1, m[1], "G: moved + turned link lands right in the background Revit's file")
        lands(os.path.join(folder, u"Host Model--Link Model.ifc"), ref1, m[2],
              "G: MIRRORED link lands right in the background Revit's file")

    host.Close(False)
    check("probe finished without leaving the host open", True)


try:
    main()
except Exception:
    check("probe ran to the end", False, traceback.format_exc().replace("\n", " | "))
log("")
log("PASS" if not failed else "FAIL")
