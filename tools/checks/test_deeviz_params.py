# -*- coding: utf-8 -*-
"""
Checks DeeViz's Parameter panel without Revit: lib/dee_viz_params.py on a
stand-in model, the local server's parameter routes, and (with python and
node) the window's own counting, proposals and Excel file.

    python tools/checks/test_deeviz_params.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_deeviz_params.py
"""
import io
import json
import os
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "lib"))
sys.path.insert(0, HERE)

import fake_param_model as fake
import dee_viz_params as params
import dee_viz_link as link

IRONPYTHON = sys.version_info[0] == 2
FAILED = []


def check(name, ok):
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        FAILED.append(name)


def pair_of(result, name, category):
    for pair in result["pairs"]:
        if result["params"][pair["p"]][0] == name and result["cats"][pair["c"]]["n"] == category:
            return pair
    return None


def guess(result, pair, position):
    found = (pair.get("g") or {}).get(str(position))
    return None if not found else (result["values"][found[0]], result["how"][found[1]], found[2])


# ---- lists ----------------------------------------------------------------
def lists():
    rows = [["Dubai list"], ["Parameter Name", "Type of Parameter", "Instance/Type", "Categories",
                             "Municipality (Required or Conditional)"],
            ["AcousticRating", "Text", "Type", "Walls, , Doors, Walls", "required"],
            ["", "Text", "Type", "Walls", ""],
            ["Recyclable", "Yes/No", "Instance", "None", "Conditional"]]
    found = params.rows_to_params(rows)
    check("a list is read under its header", [p["name"] for p in found] == ["AcousticRating", "Recyclable"])
    check("categories are split once each", found[0]["cats"] == ["Walls", "Doors"] and found[1]["cats"] == [])
    check("kind and municipality", (found[0]["kind"], found[0]["muni"], found[1]["muni"])
          == ("Type", "Required", "Conditional"))
    try:
        params.rows_to_params([["Name"], ["x"]])
        check("a sheet without the header is refused", False)
    except ValueError:
        check("a sheet without the header is refused", True)

    presets = params.presets()
    check("Dubai BIM is preset 1, then the model's own",
          [p["key"] for p in presets] == ["dubai_bim", "model"] and presets[0]["count"] == 267)
    dubai = params.load_preset("dubai_bim")["params"]
    check("the Dubai list keeps its municipality marks",
          sum(p["muni"] == "Required" for p in dubai) == 251
          and sum(p["muni"] == "Conditional" for p in dubai) == 16)
    try:
        params.load_preset("..\\secret")
        check("a preset key cannot leave the folder", False)
    except ValueError:
        check("a preset key cannot leave the folder", True)
    check("a list sent by the window is cleaned",
          params.clean_list({"name": "Mine", "params": [{"name": " A ", "cats": ["Walls", ""]}, {"name": ""}]})
          ["params"] == [params.entry(u"A", u"", u"Instance", [u"Walls"], u"")])


# ---- the check ------------------------------------------------------------
def the_check():
    doc = fake.Doc()
    result = params.check(doc, fake.the_list())
    walls = pair_of(result, "AcousticRating", "Walls")
    types = result["cats"][walls["c"]]["types"]
    check("type parameters: only types with something placed",
          [t[1] for t in types] == [u"Basic Wall : EXT 200", u"Basic Wall : INT 100"] and walls["s"] == "10")
    external = pair_of(result, "IsExternal", "Walls")
    check("instance parameters: every placed element", external["s"] == "10000000")
    check("filled values are kept", result["values"][external["v"][0]] == u"Yes")
    rooms = pair_of(result, "SpaceUsageCode", "Rooms")
    ids = [row[0] for row in result["cats"][rooms["c"]]["els"]]
    check("unplaced rooms are left out", ids == [501, 502, 503, 504, 505, 506])
    check("rooms are labelled by number and name",
          result["cats"][rooms["c"]]["els"][0][1:3] == [u"101 - Bedroom", u"Level 01"])
    check("a parameter the elements do not have is missing",
          pair_of(result, "Recyclable", "Walls")["s"] == "m" * 8)
    why = dict((result["params"][s[0]][0], s[2]) for s in result["skipped"])
    check("skipped, and why", why == {u"AcousticRating": u"Nothing placed in the model",
                                      u"LineOwnerId": u"No category in the list",
                                      u"Gradient": u"Category not in this Revit version"})
    check("binding status", external["b"] == u"Bound as Instance to this category"
          and pair_of(result, "Recyclable", "Walls")["b"].startswith(u"Not a project"))
    check("room outlines in metres", len(result["rooms"]) == 6 and result["rooms"][0][3][0][:2] == [0.3, 0.3]
          and result["rooms"][3][2] == 3.5)
    check("it crosses to the window as JSON", json.loads(json.dumps(result))["model"] == u"Test Tower")

    # ---- what the missing values probably are
    g = guess(result, external, 1)
    check("IsExternal from the wall type", g[0] == u"Yes" and g[2] == 3)
    check("an interior wall is not external", guess(result, external, 2)[0] == u"No")
    door = pair_of(result, "IsExternal", "Doors")
    check("a door takes its host wall's side, less surely", guess(result, door, 0) is not None
          and guess(result, door, 0)[2] == 2)
    fire = pair_of(result, "FireRating", "Walls")
    check("a number is taken out of the type's fire rating", guess(result, fire, 1)[0] == u"60")
    height = pair_of(result, "HardwareHeight", "Doors")
    g = guess(result, height, 2)
    check("the same type gives the value, one like it", g == (u"1.05 m", params.HOW_TYPE, 2))
    status = pair_of(result, "Status", "Walls")
    check("two like it make it sure", guess(result, status, 1) == (u"New", params.HOW_TYPE, 3))
    access = pair_of(result, "HandicapAccessible", "Doors")
    check("accessibility is assumed from the door width",
          guess(result, access, 0)[0] == u"Yes" and guess(result, access, 1)[0] == u"No"
          and guess(result, access, 0)[2] == 1)
    code = pair_of(result, "SpaceUsageCode", "Rooms")
    check("rooms of the same name share a value",
          guess(result, code, 1) == (u"BED", params.HOW_ROOM, 2) and guess(result, code, 2) is None)
    check("numbers of their own are never copied", not (pair_of(result, "Flat Number", "Rooms").get("g")))
    check("the project's address", guess(result, pair_of(result, "BuildingAddress",
                                                        "Project Information"), 0)[0] == u"Plot 12, Dubai")
    check("identifiers",
          all(params.is_identifier(n) for n in ("Flat Number", "UnitNo", "LandID", "ParcelId", "BuildingNum"))
          and not any(params.is_identifier(n) for n in ("Classification.Uniclass.Pr.Number",
                                                        "NumberOfPoles", "Status")))

    everything = params.check(doc, {"key": params.MODEL_KEY, "name": u"All added parameters", "params": []})
    check("all added parameters come from the model's bindings",
          len(everything["params"]) == 11 and pair_of(everything, "LoadBearing", "Floors")["s"] == "00")
    return result


# ---- writing --------------------------------------------------------------
def writing():
    text, flag = fake.Parameter("t"), fake.Parameter("f", "Integer")
    length, plain = fake.Parameter("l", "Double", unit="m"), fake.Parameter("n", "Double")
    check("text", params.set_value(text, u" Rw 40 ") and text.value == u"Rw 40")
    check("yes and no", params.set_value(flag, u"Yes") and flag.value == 1
          and params.set_value(flag, u"no") and flag.value == 0)
    check("a word is not an integer", not params.set_value(flag, u"maybe")
          and not params.set_value(flag, u"2.5"))
    check("a length goes through Revit's units", params.set_value(length, u"1.2 m") and length.value == 1.2)
    number = lambda p: p is plain
    check("a plain number is written raw, a length never",
          params.set_value(plain, u"60", is_plain_number=number) and plain.value == 60.0
          and not params.set_value(length, u"abc", is_plain_number=number))

    doc = fake.Doc()
    grouped = doc.elements[102]
    grouped.GroupId = fake.Id(5000)
    doc.elements[103].params["IsExternal"].IsReadOnly = True
    done, failed = params.write_values(doc, [
        [101, "LoadBearing", "Yes"], [102, "IsExternal", "Yes"], [103, "IsExternal", "No"],
        [104, "Nothing", "x"], [9999, "IsExternal", "No"], [901, "AcousticRating", "Rw 50"],
        [105, "FireRating", "soon"]], lambda n: doc.elements.get(n))
    check("what can be written is", done == [[101, "LoadBearing"], [901, "AcousticRating"]]
          and doc.elements[101].params["LoadBearing"].value == 1)
    why = dict((f[0], f[2]) for f in failed)
    check("and the rest says why", "group" in why[102] and "read only" in why[103]
          and "does not have" in why[104] and "not in the model" in why[9999] and "soon" in why[105])

    request = {"mode": "status", "title": u"Walls: all", "groups": {"filled": [1, 2], "missing": [2]}}
    check("the worst state wins", params.wanted_ids(request) == {1: "filled", 2: "missing"})
    check("not filled only", params.wanted_ids(dict(request, mode="notfilled")) == {2: "missing"})
    check("a view name Revit accepts",
          params.view_title(request) == u"3Dee Params - Walls all - Status"
          and params.view_title(dict(request, mode="filled"), u"L1") == u"3Dee Rooms - L1 - Walls all - Filled")
    check("data types", params.spec_path("Yes/No") == "Boolean.YesNo" and params.spec_path("Text") == "String.Text")


# ---- adding parameters ----------------------------------------------------
def adding():
    """add_parameters on the stand-in: what gets bound, extended and refused."""
    db = sys.modules["Autodesk.Revit.DB"]
    log = []

    class Transaction(object):
        def __init__(self, _doc, name):
            self.name, self.state = name, "new"

        def Start(self):
            self.state = "open"

        def Commit(self):
            self.state = "ended"
            log.append("commit")
            return "Committed"

        def RollBack(self):
            self.state = "ended"
            log.append("rollback")

        def HasStarted(self):
            return self.state != "new"

        def HasEnded(self):
            return self.state == "ended"

    class TransactionGroup(Transaction):
        def Assimilate(self):
            self.state = "ended"
            log.append("one undo step")

    class Options(object):
        def __init__(self, name, spec):
            self.Name, self.spec = name, spec

    class Definitions(list):
        def Create(self, options):
            made = fake.Definition(options.Name, options.spec)
            self.append(made)
            return made

    class Group(object):
        def __init__(self, name):
            self.Name, self.Definitions = name, Definitions()

    class Groups(list):
        def Create(self, name):
            self.append(Group(name))
            return self[-1]

    class Set(fake.Coll):
        def Insert(self, category):
            self.append(category)

    class Factory(object):
        def NewCategorySet(self):
            return Set()

        def NewTypeBinding(self, categories):
            return fake.Binding("Type", categories)

        def NewInstanceBinding(self, categories):
            return fake.Binding("Instance", categories)

    definition_file = type("DefinitionFile", (object,), {"Groups": Groups()})

    class App(object):
        SharedParametersFilename = ""
        Create = Factory()
        file = definition_file

    db.Transaction, db.TransactionGroup = Transaction, TransactionGroup
    db.ExternalDefinitionCreationOptions = Options
    db.SpecTypeId = type("Spec", (object,), {"Number": "number", "Boolean": type("B", (object,), {"YesNo": "yesno"}),
                                             "String": type("S", (object,), {"Text": "text"})})
    db.GroupTypeId = type("GroupTypeId", (object,), {"Ifc": "ifc", "Data": "data"})

    def find_binding(doc, name):
        for definition, binding in doc.ParameterBindings.items:
            if definition.Name == name:
                return definition, binding
        return None, None

    def extend(_doc, _definition, binding, categories, _group=None):
        binding.Categories.extend(c for c in categories if c not in binding.Categories)
        return True, "extended"

    stubs = {"dee_param_service": {"_find_binding": find_binding},
             "dee_shared_param_service": {"_ensure_shared_param_file": lambda app, _doc: (app.file, "ok"),
                                          "extend_binding_categories": extend}}
    before = dict((name, sys.modules.get(name)) for name in stubs)
    for name, members in stubs.items():
        module = type(sys)(name)
        for key, value in members.items():
            setattr(module, key, value)
        sys.modules[name] = module
    home = tempfile.mkdtemp()
    os.mkdir(os.path.join(home, "Documents"))
    real_documents = params.documents_folder
    params.documents_folder = lambda: os.path.join(home, "Documents")   # never the real one
    try:
        doc = fake.Doc()
        doc.Application = App()

        def insert(definition, binding, _where):
            doc.ParameterBindings.items.append((definition, binding))
            return True

        doc.ParameterBindings.Insert = insert
        result = params.add_parameters(doc, [
            {"name": "Recyclable", "dtype": "Yes/No", "binding": "Instance",
             "categories": ["Walls", "Doors", "Nope"]},
            {"name": "FireRating", "dtype": "Number", "binding": "Instance", "categories": ["Doors"]},
            {"name": "AcousticRating", "dtype": "Text", "binding": "Instance", "categories": ["Walls"]},
            {"name": "Gradient", "dtype": "Number", "binding": "Instance", "categories": ["Pipes"]}])
        done = [(d["name"], d["categories"]) for d in result["done"]]
        check("new parameters are bound, existing ones extended",
              done == [("Recyclable", ["Walls", "Doors"]), ("FireRating", ["Doors"])])
        why = dict((name, detail) for name, detail in result["failed"])
        check("a type parameter is not turned into an instance one",
              "already in the model as a Type" in why["AcousticRating"])
        check("a category Revit cannot take is said", "Pipes" in why["Gradient"])
        made = find_binding(doc, "Recyclable")
        check("the new one has its type and categories",
              made[0].data_type == "yesno" and [c.Name for c in made[1].Categories] == ["Walls", "Doors"])
        check("all of it is one step to undo", log[-1] == "one undo step")
        path = os.path.join(home, "Documents", "DeeViz_SharedParameters.txt")
        check("with no shared parameter file, one is kept in Documents",
              os.path.isfile(path) and doc.Application.SharedParametersFilename == path)
        doc.Application.SharedParametersFilename = os.path.join(home, "gone.txt")
        result = params.add_parameters(doc, [{"name": "Other", "dtype": "Text", "binding": "Instance",
                                              "categories": ["Walls"]}])
        check("a shared parameter file that is gone is not replaced",
              not result["done"] and "cannot be found" in result["failed"][0][1] and log[-1] == "rollback")
    finally:
        params.documents_folder = real_documents
        for name, module in before.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        shutil.rmtree(home, True)


# ---- the sheet filled in with Excel ----------------------------------------
FILL_HEAD = ["Parameter Name", "Revit Category", "Instance or Type ?", "Data Type", "Element ID",
             "Element / Type Name", "Level", "Suggested Value", "Why Suggested", "New Value"]


def fill_sheet():
    def row(name, dtype, element_id, value):
        return [name, "Walls", "Instance", dtype, element_id, "Wall A", "Level 01", "", "", value]

    got = params.rows_to_values([FILL_HEAD, row("IsExternal", "Yes/No", "101", "1"),
                                 row("Span", "Length", "102.0", "4.0500000000000003"),
                                 row("Status", "Text", "103", ""), row("Status", "Text", "abc", "New"),
                                 row("Mark", "Text", "104", "1")])
    check("only rows with a value and an id come back",
          [(r[0], r[1], r[2]) for r in got] == [(101, u"IsExternal", u"Yes"), (102, u"Span", u"4.05"),
                                                 (104, u"Mark", u"1")])
    check("with the name and category to check against", got[0][3:] == [u"Wall A", u"Walls"])
    try:
        params.rows_to_values([["Parameter Name", "Element ID"]])
        check("a sheet without New Value is refused", False)
    except ValueError:
        check("a sheet without New Value is refused", True)


# ---- the local server -----------------------------------------------------
def workbook(path, rows):
    def cell(value, r, c):
        return u'<c r="%s%d" t="inlineStr"><is><t>%s</t></is></c>' % ("ABCDEFGHIJ"[c], r + 1, value)

    sheet = u'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>' % u"".join(
        u'<row r="%d">%s</row>' % (r + 1, u"".join(cell(v, r, c) for c, v in enumerate(row)))
        for r, row in enumerate(rows))
    archive = zipfile.ZipFile(path, "w")
    archive.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                     '<sheets><sheet name="Parameter List" sheetId="1" r:id="rId1"/></sheets></workbook>')
    archive.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                     '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
    archive.writestr("xl/worksheets/sheet1.xml", sheet.encode("utf-8"))
    archive.close()


def server():
    server_link = link.Link(12345, "tok")
    headers = {"host": "127.0.0.1:12345"}
    status, reply = server_link.handle("GET", "/params/presets", {"t": "tok"}, headers, b"")
    check("the window can list the presets", status == 200 and reply["presets"][0]["count"] == 267)
    check("not without the token",
          server_link.handle("GET", "/params/presets", {"t": "no"}, headers, b"")[0] == 403)
    folder = tempfile.mkdtemp()
    try:
        path = os.path.join(folder, "list.xlsx")
        workbook(path, [["Parameter Name", "Type of Parameter", "Instance/Type", "Categories"],
                        ["Color", "Text", "Type", "Walls"]])
        with io.open(path, "rb") as source:
            body = source.read()
        status, reply = server_link.handle("POST", "/params/list", {"t": "tok", "name": u"Mine.xlsx"},
                                           headers, body)
        check("an Excel list is read from the window", status == 200 and reply["name"] == u"Mine"
              and reply["params"][0]["cats"] == [u"Walls"])
        status, reply = server_link.handle("POST", "/params/list", {"t": "tok"}, headers, b"not a workbook")
        check("a file that is not a workbook is refused", status == 400)
        workbook(path, [FILL_HEAD, ["Status", "Walls", "Instance", "Text", "101", "W", "L1", "", "", "New"]])
        with io.open(path, "rb") as source:
            body = source.read()
        status, reply = server_link.handle("POST", "/params/values", {"t": "tok"}, headers, body)
        check("a filled sheet is read from the window",
              status == 200 and reply["rows"] == [[101, u"Status", u"New", u"W", u"Walls"]])
        check("not without the token",
              server_link.handle("POST", "/params/values", {"t": "no"}, headers, body)[0] == 403)
    finally:
        shutil.rmtree(folder, True)
    check("the jobs the window can ask for",
          sorted(link.PARAM_JOBS) == ["params_add", "params_check", "params_fill", "params_select",
                                      "params_view"])

    # what the window posts carries "kind" as the request's name, so instance or type is "binding"
    seen = []

    class Stub(object):
        def add_parameters(self, _doc, items):
            seen.extend(items)
            return {"done": [], "failed": [], "text": u""}

    link._add_parameter(Stub(), None, None, {"kind": "params_add", "items": [{"name": "A", "binding": "Type"}]})
    check("Add sends what to add as items", seen == [{"name": "A", "binding": "Type"}])
    with io.open(os.path.join(HERE, "..", "..", "lib", "deeviz_viewer.html"), "r", encoding="utf-8") as fh:
        page = fh.read()
    sent = page[page.index("function paramMissingItems("):][:600]
    check("with instance or type as binding, never as kind", "binding:p[1]" in sent and " kind:" not in sent)


# ---- the window's counting, run by node ----------------------------------
def function_source(name, page):
    start = page.index("\nfunction %s(" % name) + 1
    end = page.index("\n}\n", start) + 3
    first_line = page[start:page.index("\n", start)]
    return first_line + "\n" if first_line.rstrip().endswith("}") else page[start:end]


def window(result):
    import base64
    import subprocess
    with io.open(os.path.join(HERE, "..", "..", "lib", "deeviz_viewer.html"), "r", encoding="utf-8") as fh:
        page = fh.read()
    names = ["paramMembers", "paramPositions", "paramGroupKeys", "paramEach", "paramSummary", "paramStates",
             "paramDefault", "paramProposals", "paramChanges", "paramMissingItems", "paramAdded",
             "paramApply", "paramPct", "paramNum",
             "crc32", "zipStore", "squeezed", "zipBlob", "xmlText", "paramColumn", "paramSheetXml",
             "paramRows", "paramWorkbook", "paramBook", "paramReport", "paramFileName",
             "paramTasks", "paramReady", "paramSet", "paramDrafted", "paramDraftChanges", "paramSuggest",
             "paramWalk", "paramAlike", "paramAddPlan", "paramFillRows", "paramFillWorkbook", "paramMatch",
             "escapeHtml"]
    start = page.index("\nvar PSTATE")
    script = page[start:page.index("];", page.index("\nvar PSHEET")) + 2] + "\n"
    table = page.index("\nvar CRC_TABLE")
    script += page[table:page.index("})();", table) + 5] + "\n"
    script += "".join(function_source(n, page) for n in names)
    script += """
var R = %s, F = { q:"", cat:"", state:"", muni:"", kind:"", level:"", group:"param" };
var one = function(o){ return Object.assign({}, F, o); };
var out = { all:paramSummary(R, F), byCat:paramSummary(R, one({ group:"category" })).groups,
  byLevel:paramSummary(R, one({ group:"level" })).groups.map(function(g){ return g.label; }),
  elements:paramSummary(R, one({ group:"element" })).groups.length,
  walls:paramSummary(R, one({ cat:"Walls" })).total, open:paramSummary(R, one({ state:"open" })).total,
  level2:Array.from(paramStates(R, one({ level:"Level 02", cat:"Rooms" })).keys()),
  wall101:paramStates(R, one({})).get(101),
  focus:paramSummary(R, one({ focus:{ group:"param", key:"IsExternal" } })).total };
var found = paramProposals(R, F, false), withDefaults = paramProposals(R, F, true);
out.sure = found.proposals.map(function(p){ return p.sure; });
out.missing = found.missing.length;
out.items = paramMissingItems(R, found.missing, true);
out.narrow = paramMissingItems(R, paramProposals(R, one({ cat:"Walls" }), false).missing, false);
out.openRows = [found.open.length, withDefaults.open.length];
out.report = paramReport(R, F).indexOf("Still open") > 0;
out.file = paramFileName({ key:"dubai_bim", name:"Dubai BIM Parameters", model:"24-038 AR/01", at:"2026-12-18 11:33" }, "xlsx");
var changes = paramChanges(R, found.proposals.filter(function(p){ return p.sure === 3; }));
out.changes = changes.length;
function called(t){ return R.params[R.pairs[t.pi].p][0] + "/" + R.cats[R.pairs[t.pi].c].n; }
var tasks = paramTasks(R, F, false), byName = {};
tasks.forEach(function(t){ byName[called(t)] = t; });
var ext = byName["IsExternal/Walls"], status = byName["Status/Walls"];
var ranks = tasks.map(function(t){ return t.empty ? 0 : t.missing ? 1 : 2; });
out.onePaint = paramStates(R, one({ pi:status.pi })).size;
out.ordered = ranks.join("") === ranks.slice().sort().join("") && ranks[0] === 0;
out.tasks = tasks.length;
out.external = [ext.filled, ext.empty, ext.missing, paramReady(ext.rows).reduce(function(n, r){ return n + r.at.length; }, 0)];
var draft = {};
paramReady(ext.rows).forEach(function(r){ paramSet(draft, ext.pi, r.at, r.value); });
out.drafted = paramDrafted(draft, ext.pi, [0,1,2,3,4,5,6,7]);
out.written = paramDraftChanges(R, draft);
paramSet(draft, ext.pi, [1], "  ");
out.takenBack = Object.keys(draft).length;
out.suggest = paramSuggest(R, "IsExternal", "Yes/No");
out.walk = paramWalk(R, one({ cat:"Walls" })).length;
var among = paramWalk(R, F).filter(function(w){ return w.pi === status.pi; }).map(function(w){ return w.at; });
var alike = paramAlike(R, status.pi, among[0], among), walls = R.cats[R.pairs[status.pi].c].els;
out.alike = [alike.length, alike.every(function(a){ return walls[a][3] === walls[among[0]][3] && a !== among[0]; })];
var missing = paramProposals(R, F, false).missing;
var plan = paramAddPlan(R, missing, true, {});
out.plan = [plan.total, plan.cats, plan.items[0].categories];
out.planOff = paramAddPlan(R, missing, true, { Walls:true }).items.length;
var rows = paramFillRows(R, F);
out.fillRows = rows.length;
rows[0][9] = "typed here";
rows[1][9] = "and here";
var back = rows.slice(0, 2).map(function(r){ return [r[4], r[0], r[9], r[5], r[1]]; });
var external = paramFillRows(R, one({ cat:"Walls", q:"IsExternal" }))[0];
var match = paramMatch(R, back.concat([[999999, "IsExternal", "x", "", ""],
  [external[4], "IsExternal", "No", "Somebody else's wall", "Walls"],
  [101, "IsExternal", "No", "", ""], [101, "Recyclable", "No", "", ""]]));
out.match = [match.taken, Object.keys(match.draft).length, match.skipped];
out.back = back;
paramFillWorkbook(rows).then(function(blob){ return blob.arrayBuffer(); }).then(function(buffer){
  out.fill = Buffer.from(buffer).toString("base64");
  return paramWorkbook(R, F);
}).then(function(blob){ return blob.arrayBuffer(); }).then(function(buffer){
  out.xlsx = Buffer.from(buffer).toString("base64");
  paramApply(R, changes, changes.map(function(c){ return [c[0], c[1]]; }));
  out.after = paramSummary(R, F).total;
  paramAdded(R, [{ name:"Recyclable", categories:["Walls"] }]);
  out.added = paramSummary(R, F).total;
  console.log(JSON.stringify(out));
});
""" % json.dumps(result)
    folder = tempfile.mkdtemp()
    try:
        path = os.path.join(folder, "window.js")
        with io.open(path, "w", encoding="utf-8") as fh:
            fh.write(script)
        out = json.loads(subprocess.check_output(["node", path]).decode("utf-8"))

        total = {"filled": 0, "empty": 0, "missing": 0}
        for pair in result["pairs"]:
            for state, letter in (("filled", "1"), ("empty", "0"), ("missing", "m")):
                total[state] += pair["s"].count(letter)
        check("the window counts what Revit sent", out["all"]["total"] == total)
        check("parameters added, with a value and complete",
              (out["all"]["asked"], out["all"]["added"], out["all"]["used"], out["all"]["complete"])
              == (12, 11, 8, 0))
        check("by category, level and element",
              sorted(g["label"] for g in out["byCat"]) == ["Doors", "Floors", "Project Information", "Rooms",
                                                           "Structural Columns", "Walls"]
              and set(out["byLevel"]) >= {"Level 01", "Level 02"} and out["elements"] > 20)
        check("filters narrow the counts",
              out["open"] == {"filled": 0, "empty": total["empty"], "missing": total["missing"]}
              and sum(out["walls"].values()) < sum(total.values()) and sum(out["focus"].values()) == 12)
        check("states by element, one level", sorted(out["level2"]) == [504, 505, 506])
        check("an element shows its worst state", out["wall101"] == "missing")
        check("proposals, the surest first", out["sure"] == sorted(out["sure"], reverse=True) and out["sure"])
        check("what is not there is listed apart", out["missing"] == 1)
        check("defaults only when asked", out["openRows"][1] < out["openRows"][0])
        check("filled values are marked filled",
              out["changes"] > 0 and out["after"]["filled"] == total["filled"] + out["changes"])
        check("the report page", out["report"])
        check("the Excel file is named as the dashboard reads it",
              out["file"] == u"DM BIM Parameter Check - 24-038 AR_01 - 20261218_1133.xlsx")
        check("one entry per parameter to add", [(i["name"], i["binding"], i["categories"]) for i in out["items"]]
              == [(u"Recyclable", u"Instance", [u"Walls"])] and out["narrow"][0]["count"] == 8)
        check("an added parameter is empty, no longer missing",
              out["added"]["missing"] == 0 and out["added"]["empty"] == out["after"]["empty"] + 8)

        check("one task per parameter and category", out["tasks"] == len(result["pairs"]))
        check("what can be filled comes first", out["ordered"])
        check("one parameter open shows its own elements only", out["onePaint"] == 8)
        check("a task knows what is filled, empty and ready", out["external"] == [1, 7, 0, 7])
        check("accepted values wait, nothing is written yet",
              out["drafted"] == 7 and len(out["written"]) == 7 and out["written"][0][1] == u"IsExternal"
              and out["takenBack"] == 6)
        check("the values offered are those in the model, and Yes and No",
              out["suggest"][0] == u"Yes" and sorted(out["suggest"]) == [u"No", u"Yes"])
        check("next missing walks the empty values", out["walk"] == sum(
            pair["s"].count("0") for pair in result["pairs"] if result["cats"][pair["c"]]["n"] == "Walls"))
        check("the others like one share its type", out["alike"][0] > 0 and out["alike"][1])
        check("adding can be narrowed by category",
              out["plan"] == [1, {u"Walls": 1}, [u"Walls"]] and out["planOff"] == 0)
        check("one row to fill for every empty value", out["fillRows"] == total["empty"])
        check("a filled sheet matches back, and what does not fit is said",
              out["match"][:2] == [2, 2] and out["match"][2] == [
                  u"Not part of this check", u"Name or category differs: a sheet from another model?",
                  u"Already filled", u"The parameter is not added yet"])

        filled = os.path.join(folder, "fill.xlsx")
        with io.open(filled, "wb") as fh:
            fh.write(base64.b64decode(out["fill"]))
        check("the sheet to fill in comes back through the reader",
              [r[:3] for r in params.parse_values(filled)] == [r[:3] for r in out["back"]])

        xlsx = os.path.join(folder, "report.xlsx")
        with io.open(xlsx, "wb") as fh:
            fh.write(base64.b64decode(out["xlsx"]))
        check("the Excel file is a sound zip", zipfile.ZipFile(xlsx).testzip() is None)
        import xlsx_reader
        sheets = xlsx_reader.read_xlsx_sheets(xlsx)
        check("with the Dynamo report's two sheets", sorted(sheets) == ["Parameter Check", "Summary"])
        check("one detail row per check",
              len(sheets["Parameter Check"]) == 1 + sum(total.values())
              and sheets["Parameter Check"][0][:3] == ["Parameter Name", "Revit Category", "Instance or Type ?"])
        summary = dict(((row[0], row[1]), row) for row in sheets["Summary"][1:])
        check("summary rows read as the dashboard expects",
              summary[("IsExternal", "Walls")][10] == "Empty on 7 of 8"
              and summary[("Recyclable", "Walls")][10] == "Missing on 8 of 8"
              and summary[("Gradient", "Pipes")][10].startswith("Skipped - "))
    finally:
        shutil.rmtree(folder, True)


lists()
found = the_check()
writing()
adding()
fill_sheet()
server()
if not IRONPYTHON and shutil.which("node"):
    window(found)
else:
    print("skip  window counting (run this file with python, with node on PATH)")

print("")
if FAILED:
    print("%d failed" % len(FAILED))
    sys.exit(1)
print("all passed")
