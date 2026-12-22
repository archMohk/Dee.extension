# -*- coding: utf-8 -*-
"""
Checks lib/dee_viz_revit.py (issues and comments written as 3D views) and
lib/dee_viz_link.py (the line between the DeeViz window and Revit) without
Revit: the Revit classes are stood in for, the server is real.

    python tools/checks/test_deeviz_link.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_deeviz_link.py
"""
import base64
import io
import json
import math
import os
import shutil
import socket
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "lib"))


# ---- a small stand-in for the Revit classes used --------------------------
class Id(object):
    def __init__(self, value):
        self.Value = int(value)

    def __eq__(self, other):
        return isinstance(other, Id) and other.Value == self.Value

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.Value)


class Doc(object):
    IsReadOnly = False
    PathName = u"C:\\models\\Tower.rvt"
    Title = u"Tower"

    def __init__(self):
        self.next = 1000
        self.elements = {11: object(), 12: object()}
        self.views, self.notes, self.types, self.log = [], {}, [], []
        self.stores = []
        self.drafts, self.images, self.placed, self.refuses = [], {}, [], False
        self.types.append(ViewFamilyType(self, u"3D View"))
        self.draft_types = [ViewFamilyType(self, u"Detail", "draft")]

    def new_id(self):
        self.next += 1
        return Id(self.next)

    def GetElement(self, element_id):
        for thing in self.views + self.types + self.drafts + self.draft_types + self.placed:
            if thing.Id == element_id:
                return thing
        if element_id.Value in self.images:
            return self.images[element_id.Value]
        return self.notes.get(element_id.Value) or self.elements.get(element_id.Value)

    def Delete(self, element_id):
        if element_id.Value in self.notes:
            del self.notes[element_id.Value]
            return
        if element_id.Value in self.images:        # a type takes its pictures along
            del self.images[element_id.Value]
            self.placed = [p for p in self.placed if p.type != element_id]
            return
        if any(p.Id == element_id for p in self.placed):
            self.placed = [p for p in self.placed if p.Id != element_id]
            return
        view = [v for v in self.views + self.drafts if v.Id == element_id][0]
        if view is getattr(self, "on_screen", None):
            raise ValueError("the active view cannot be deleted")
        (self.views if view in self.views else self.drafts).remove(view)
        self.placed = [p for p in self.placed if p.view != view.Id]
        for note in [n for n in self.notes.values() if n.view == view.Id]:
            del self.notes[note.Id.Value]

    def GetDefaultElementTypeId(self, _group):
        return Id(5)


class ViewFamilyType(object):
    ViewFamily = "3d"

    def __init__(self, doc, name, family="3d"):
        self.doc, self.Name, self.Id = doc, name, doc.new_id() if doc.types else Id(1)
        self.ViewFamily = family

    def Duplicate(self, name):
        made = ViewFamilyType(self.doc, name, self.ViewFamily)
        (self.doc.types if self.ViewFamily == "3d" else self.doc.draft_types).append(made)
        return made


class Parameter(object):
    IsReadOnly = False
    value = None

    def Set(self, value):
        self.value = value


class View3D(object):
    def __init__(self, doc, type_id):
        self.doc, self.Id, self.type_id, self.Name = doc, doc.new_id(), type_id, u"{3D}"
        self.entity, self.locked, self.box, self.orientation = None, False, None, None
        self.overrides, self.title = {}, Parameter()
        self.UniqueId = u"view-{0}".format(self.Id.Value)

    IsTemplate, CanBePrinted = False, True

    def GetTypeId(self):
        return self.type_id

    def ChangeTypeId(self, type_id):
        self.type_id = type_id

    def DeleteEntity(self, _schema):
        self.entity = None

    @staticmethod
    def CreateIsometric(doc, type_id):
        view = View3D(doc, type_id)
        doc.views.append(view)
        return view

    def SetOrientation(self, orientation):
        if self.locked:
            raise ValueError("locked")
        self.orientation = orientation

    def SetSectionBox(self, box):
        self.box = box

    def SaveOrientationAndLock(self):
        self.locked = True

    def Unlock(self):
        self.locked = False

    def SetElementOverrides(self, element_id, settings):
        self.overrides[element_id.Value] = settings.colour

    def SetEntity(self, entity):
        self.entity = entity

    def GetEntity(self, _schema):
        return self.entity or Entity(None)

    def get_Parameter(self, _which):
        return self.title


class DataStorage(object):
    entity = None

    @staticmethod
    def Create(doc):
        holder = DataStorage()
        doc.stores.append(holder)
        return holder

    def SetEntity(self, entity):
        self.entity = entity

    def GetEntity(self, _schema):
        return self.entity or Entity(None)


class UIView(object):
    def __init__(self, view):
        self.ViewId = view.Id


class UIDoc(object):
    """the model's window: shows one view, has some open"""
    def __init__(self, doc, on_screen, open_=()):
        self.Document, self.open_ = doc, [on_screen] + list(open_)
        self.ActiveView = on_screen

    def RequestViewChange(self, view):
        self.Document.on_screen = view

    @property
    def ActiveView(self):
        return self.Document.on_screen

    @ActiveView.setter
    def ActiveView(self, view):
        self.Document.on_screen = view

    def GetOpenUIViews(self):
        return [UIView(v) for v in self.open_]


class Collector(object):
    def __init__(self, doc, view_id=None):
        self.doc, self.view_id, self.found = doc, view_id, []

    def OfClass(self, cls):
        if cls is View:
            self.found = self.doc.views + self.doc.drafts
        elif cls is View3D:
            self.found = list(self.doc.views)
        elif cls is ViewDrafting:
            self.found = list(self.doc.drafts)
        elif cls is ImageInstance:
            self.found = list(self.doc.placed)
        elif cls is DataStorage:
            self.found = list(self.doc.stores)
        elif cls is ViewFamilyType:
            self.found = self.doc.types + self.doc.draft_types
        elif cls is FillPatternElement:
            self.found = [FillPatternElement()]
        elif cls is TextNote:
            self.found = [n for n in self.doc.notes.values() if n.view == self.view_id]
        return self

    def __iter__(self):
        return iter(self.found)


class FillPatternElement(object):
    Id = Id(7)

    def GetFillPattern(self):
        return types.SimpleNamespace(IsSolidFill=True) if hasattr(types, "SimpleNamespace") else _Solid()


class _Solid(object):
    IsSolidFill = True


class OverrideGraphicSettings(object):
    colour = None

    def SetProjectionLineColor(self, c):
        self.colour = c

    def SetCutLineColor(self, c):
        pass

    def SetSurfaceForegroundPatternId(self, i):
        pass

    def SetSurfaceForegroundPatternColor(self, c):
        pass

    def SetCutForegroundPatternId(self, i):
        pass

    def SetCutForegroundPatternColor(self, c):
        pass


class TextNote(object):
    def __init__(self, doc, view, at, text):
        self.Id, self.view, self.at, self.Text = doc.new_id(), view, at, text

    @staticmethod
    def Create(doc, view_id, at, *rest):          # (text, type) or (width, text, type)
        note = TextNote(doc, view_id, at, rest[-2])
        doc.notes[note.Id.Value] = note
        return note


class ViewDrafting(View3D):
    Scale = 100

    @staticmethod
    def Create(doc, type_id):
        view = ViewDrafting(doc, type_id)
        doc.drafts.append(view)
        return view


class ImageTypeOptions(object):
    def __init__(self, path, relative, source):
        self.path, self.relative, self.source = path, relative, source


class ImageType(object):
    @staticmethod
    def Create(doc, options):
        if doc.refuses:
            raise ValueError("no pictures today")
        made = ImageType()
        made.Id, made.path = doc.new_id(), options.path
        with io.open(options.path, "rb") as source:
            made.raw = source.read()
        doc.images[made.Id.Value] = made
        return made


class ImageInstance(object):
    LockProportions, Width = False, 1.0

    @property
    def Height(self):
        return self.Width * 9 / 16

    def GetTypeId(self):
        return self.type

    @staticmethod
    def Create(doc, view, type_id, _placement):
        made = ImageInstance()
        made.Id, made.view, made.type = doc.new_id(), view.Id, type_id
        doc.placed.append(made)
        return made


class SubTransaction(object):
    def __init__(self, doc):
        self.doc = doc

    def Start(self):
        d = self.doc
        self.was = (list(d.drafts), dict(d.images), list(d.placed), dict(d.notes), list(d.draft_types))

    def Commit(self):
        pass

    def RollBack(self):
        d = self.doc
        d.drafts, d.images, d.placed, d.notes, d.draft_types = self.was


class Transaction(object):
    def __init__(self, doc, name):
        self.doc, self.name = doc, name

    def Start(self):
        self.doc.log.append("start")

    def Commit(self):
        self.doc.log.append("commit")

    def RollBack(self):
        self.doc.log.append("rollback")


class Field(object):
    pass


class Schema(object):
    made = {}

    @staticmethod
    def Lookup(guid):
        return Schema.made.get(guid)

    def GetField(self, _name):
        return Field()


class SchemaBuilder(object):
    def __init__(self, guid):
        self.guid = guid

    def SetReadAccessLevel(self, _level):
        pass

    def SetWriteAccessLevel(self, _level):
        pass

    def SetSchemaName(self, _name):
        pass

    def AddSimpleField(self, _name, _type):
        pass

    def Finish(self):
        Schema.made[self.guid] = Schema()
        return Schema.made[self.guid]


class Generic(object):
    """method[Type](...), as IronPython writes a .NET generic."""

    def __init__(self, call):
        self.call = call

    def __getitem__(self, _type):
        return self.call


class Entity(object):
    def __init__(self, schema):
        self.schema, self.text = schema, None

    def IsValid(self):
        return self.schema is not None

    @property
    def Set(self):
        return Generic(lambda _field, value: setattr(self, "text", value))

    @property
    def Get(self):
        return Generic(lambda _field: self.text)


class View(object):
    pass


class XYZ(object):
    def __init__(self, x, y, z):
        self.X, self.Y, self.Z = x, y, z


class Plain(object):
    def __init__(self, *args):
        self.args = args


class Element(object):
    class Name(object):
        @staticmethod
        def GetValue(thing):
            return thing.Name


def module(name, **contents):
    made = types.ModuleType(name)
    made.__dict__.update(contents)
    sys.modules[name] = made
    return made


real = dict((n, sys.modules.get(n)) for n in
            ("System", "Autodesk", "Autodesk.Revit", "Autodesk.Revit.DB",
             "Autodesk.Revit.DB.ExtensibleStorage"))
module("System", Guid=lambda s: s, String=str, Int64=int)
module("Autodesk")
module("Autodesk.Revit")
module("Autodesk.Revit.DB", BoundingBoxXYZ=Plain, BuiltInParameter=Plain(), Color=lambda r, g, b: (r, g, b),
       Element=Element, ElementId=Id, ElementTypeGroup=Plain(), FillPatternElement=FillPatternElement,
       FilteredElementCollector=Collector, OverrideGraphicSettings=OverrideGraphicSettings,
       TextNote=TextNote, Transaction=Transaction, View=View, View3D=View3D,
       ViewFamily=types.ModuleType("vf"), ViewFamilyType=ViewFamilyType,
       ViewOrientation3D=Plain, XYZ=XYZ, ViewDrafting=ViewDrafting, ImageType=ImageType,
       ImageTypeOptions=ImageTypeOptions, ImageTypeSource=types.ModuleType("its"), ImageInstance=ImageInstance,
       ImagePlacementOptions=Plain, BoxPlacement=types.ModuleType("bp"), SubTransaction=SubTransaction)
sys.modules["Autodesk.Revit.DB"].ViewFamily.Drafting = "draft"
sys.modules["Autodesk.Revit.DB"].ImageTypeSource.Import = "import"
sys.modules["Autodesk.Revit.DB"].BoxPlacement.Center = "center"
sys.modules["Autodesk.Revit.DB"].ViewFamily.ThreeDimensional = "3d"
sys.modules["Autodesk.Revit.DB"].BuiltInParameter.VIEW_DESCRIPTION = 1
sys.modules["Autodesk.Revit.DB"].ElementTypeGroup.TextNoteType = 1
module("Autodesk.Revit.DB.ExtensibleStorage", AccessLevel=types.ModuleType("al"), Entity=Entity,
       Schema=Schema, SchemaBuilder=SchemaBuilder, DataStorage=DataStorage)
sys.modules["Autodesk.Revit.DB.ExtensibleStorage"].AccessLevel.Public = 1

import dee_viz_link as link
import dee_viz_revit as sync

FAILED = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        FAILED.append(name)


def close(a, b, tolerance=1e-6):
    return len(a) == len(b) and all(abs(p - q) <= tolerance for p, q in zip(a, b))


# ---- pure helpers ----------------------------------------------------------
check("ifc guid: zero and all ones",
      sync.ifc_guid("00000000-0000-0000-0000-000000000000") == "0" * 22
      and sync.ifc_guid("ffffffff-ffff-ffff-ffff-ffffffffffff") == "3" + "$" * 21)
check("ifc guid: one more than zero", sync.ifc_guid("00000000-0000-0000-0000-000000000041") == "0" * 20 + "11")

item = {"id": "a1", "kind": "issue", "n": 3, "title": u"Duct: [clash] with {beam}\nlevel 2 \u0639",
        "status": u"In progress", "priority": u"High", "who": u"Sara", "due": u"2026-01-10",
        "desc": u"Move the duct", "by": u"Omar", "at": u"2026-12-20T10:00:00Z", "mod": u"1",
        "on": u"Walls", "replies": [{"by": u"Sara", "text": u"On it"}],
        "els": [u"Host model/11", u"STR.rvt/99", u"Host model/12", u"Host model/x"],
        "cam": {"eye": [1.0, 2.0, 3.0], "yaw": 0.0, "pitch": 0.0}, "box": [0, 0, 0, 2, 0.1, 3],
        "p": [1.0, 0.0, 1.0]}
name = sync.view_name(item)
check("view name: allowed characters, number and state kept",
      name == u"Issue 003 - Duct clash with beam level 2 \u0639 - In progress")
long_name = sync.view_name(dict(item, title=u"x" * 300))
check("view name: never over 100", len(long_name) <= 100 and long_name.endswith(" - In progress"))
check("view name: comment uses its first line",
      sync.view_name({"kind": "comment", "n": 1, "desc": u"Check door\nmore", "done": True})
      == u"Comment 001 - Check door - Resolved")
check("summary line", sync.summary(item) == u"In progress | High priority | For Sara | Due 2026-01-10")
check("note carries the description and replies",
      u"Move the duct" in sync.note_text(item) and u"- Sara: On it" in sync.note_text(item))
check("only this model's elements are coloured", sync.host_ids(item) == [11, 12])
eye, forward, up = sync.camera_vectors(item["cam"])
check("camera: level look along X", close(forward, (1, 0, 0)) and close(up, (0, 0, 1)) and close(eye, (1, 2, 3)))
_eye, forward, up = sync.camera_vectors({"eye": [0, 0, 0], "yaw": math.pi / 2, "pitch": -math.pi / 4})
check("camera: up stays square to forward",
      abs(sum(a * b for a, b in zip(forward, up))) < 1e-9 and up[2] > 0)
lo, hi = sync.box_feet(item["box"])
check("section box: feet, with a floor on thickness",
      close(lo, (0, -0.2 / 0.3048, 0), 1e-6) and close(hi, (2 / 0.3048, 0.3 / 0.3048, 3 / 0.3048), 1e-6))
check("oversized picture is not stored", "img" not in sync.kept(dict(item, img="x" * 200000))
      and sync.kept(dict(item, img="data:image/png;base64,AA"))["img"])
check("describe", sync.describe_result({"created": 2, "updated": 0, "removed": 1, "failed": []})
      == u"2 view(s) created, 1 view(s) removed")


# ---- writing into the model ------------------------------------------------
doc = Doc()
check("nothing kept in a new model, and looking defines nothing",
      sync.read_items(doc) == [] and not Schema.made)
comment = {"id": "c1", "kind": "comment", "n": 1, "desc": u"Check this", "by": u"Omar", "done": False,
           "p": [0, 0, 0], "els": [], "mod": u"1"}
result = sync.apply_items(doc, [item, comment, {"kind": "issue"}])
view, note_view = doc.views[0], doc.views[1]
type_of = lambda v: doc.GetElement(v.type_id).Name
check("write: a view each, issues and comments under their own types",
      result["created"] == 2 and len(doc.views) == 2 and doc.log == ["start", "commit"]
      and [t.Name for t in doc.types] == [u"3D View", u"3Dee Issue View", u"3Dee Comment View"]
      and type_of(view) == u"3Dee Issue View" and type_of(note_view) == u"3Dee Comment View"
      and not result["failed"] and not result["warnings"])
check("write: named, described, turned, boxed, locked",
      view.Name == name and view.title.value == sync.summary(item) and view.locked
      and view.orientation is not None and view.box is not None)
check("write: elements coloured by priority", sorted(view.overrides) == [11, 12]
      and view.overrides[11] == (240, 140, 47))
check("write: the text is in the view", len([n for n in doc.notes.values() if n.view == view.Id]) == 1)
back = sync.read_items(doc)
check("read back: both, as they were written",
      [i["id"] for i in back] == ["c1", "a1"] and back[1] == item)

theirs = TextNote.Create(doc, view.Id, None, u"a note of their own", None)
result = sync.apply_items(doc, [item, comment])
check("write again unchanged: nothing is touched", result["created"] == 0 and result["updated"] == 0
      and len(doc.views) == 2 and len(doc.notes) == 3)
changed = dict(item, status=u"Resolved", mod=u"2", els=[u"Host model/11"])
result = sync.apply_items(doc, [changed])
check("update: same view renamed, recoloured, one DeeViz note, their note kept",
      result["updated"] == 1 and len(doc.views) == 2 and view.Name.endswith(u" - Resolved")
      and view.overrides[11] == (46, 158, 91) and view.overrides[12] is None and view.locked
      and theirs.Id.Value in doc.notes
      and len([n for n in doc.notes.values() if n.view == view.Id]) == 2)

# delete: the view on screen, so another has to be shown first
plan = View3D.CreateIsometric(doc, doc.types[0].Id)
copy = View3D.CreateIsometric(doc, view.type_id)
copy.entity, copy.Name = view.entity, view.Name + u" Copy 1"
uidoc = UIDoc(doc, view, [plan])
gone = {"id": "a1", "kind": "issue", "deleted": True, "mod": u"3"}
result = sync.apply_items(doc, [gone, {"id": "zz", "kind": "issue", "deleted": True}], uidoc)
check("delete: the view is removed, even from the screen",
      result["removed"] == 1 and result["gone"] == ["a1", "zz"] and not result["failed"]
      and view not in doc.views and doc.on_screen is plan)
check("delete: a duplicate somebody made stays, and no longer counts",
      copy in doc.views and copy.entity is None and note_view in doc.views)
held = dict((i["id"], i) for i in sync.read_items(doc))
check("delete: the model remembers, for the other windows",
      len(doc.stores) == 1 and held["a1"] == {"id": "a1", "kind": "issue", "deleted": True, "mod": u"3"})
result = sync.apply_items(doc, [gone])
check("delete again: nothing left to do", result["removed"] == 0 and result["gone"] == ["a1"]
      and len(doc.stores) == 1)
result = sync.apply_items(doc, [dict(item, mod=u"4")])
check("changed elsewhere since: written again, and that is newer than the deletion",
      result["created"] == 1 and not sync.read_items(doc)[1].get("deleted"))

# a view that will not go stays in the list to try again
doc.on_screen = note_view
result = sync.apply_items(doc, [{"id": "c1", "kind": "comment", "deleted": True, "mod": u"5"}])
check("delete refused by Revit: reported, not counted as gone",
      result["failed"] and result["gone"] == [] and note_view in doc.views and len(doc.stores) == 1)
doc.on_screen = None

# views written before there were two types
shared = doc.types[0].Duplicate(sync.OLD_VIEW_TYPE)
note_view.type_id = shared.Id
check("old shared type: flagged for tidying",
      [i for i in sync.read_items(doc) if i["id"] == "c1"][0]["stale"] is True)
result = sync.apply_items(doc, [comment])
check("old shared type: moved to the comments type, though nothing else changed",
      result["updated"] == 1 and type_of(note_view) == u"3Dee Comment View"
      and "stale" not in sync.read_items(doc)[0])
sync._set_data(note_view, dict(comment, deleted=True, mod=u"6"))
check("a view that was only renamed Deleted: flagged, and removed by the next push",
      sync.read_items(doc)[0]["stale"] is True
      and sync.apply_items(doc, [{"id": "c1", "kind": "comment", "deleted": True, "mod": u"7"}])["removed"] == 1
      and note_view not in doc.views)
doc.IsReadOnly = True
try:
    sync.apply_items(doc, [comment])
    refused = False
except ValueError:
    refused = True
check("read-only model is left alone", refused)


# ---- the drawn picture, in a drafting view ---------------------------------
def shot(content):
    return u"data:image/jpeg;base64," + base64.b64encode(content).decode("ascii")


doc = Doc()
drawn = dict(item, ink=u"t1", picture=shot(b"one"))
result = sync.apply_items(doc, [drawn, comment])
draft = doc.drafts[0] if doc.drafts else None
check("picture: a drafting view of its own, only for the item drawn on",
      result["pictures"] == 1 and len(doc.drafts) == 1 and len(doc.views) == 2 and not result["warnings"]
      and draft.Name == sync.picture_name(drawn) and draft.Name.endswith(u" - Picture")
      and doc.GetElement(draft.type_id).Name == u"3Dee Issue Picture" and draft.Scale == 1)
placed = doc.placed[0]
caption = [n for n in doc.notes.values() if n.view == draft.Id]
check("picture: imported, set to its width, with the text under it",
      placed.view == draft.Id and placed.LockProportions and abs(placed.Width - 0.3 / 0.3048) < 1e-9
      and doc.images[placed.type.Value].raw == b"one" and len(caption) == 1
      and u"Move the duct" in caption[0].Text and caption[0].at.Y < -placed.Height / 2)
check("picture: the large file is not kept in the view, and no file is left behind",
      "picture" not in sync.read_items(doc)[1] and not os.path.exists(doc.images[placed.type.Value].path))
result = sync.apply_items(doc, [drawn])
check("picture: pushed again unchanged, nothing is touched",
      result["pictures"] == 0 and doc.placed == [placed] and len(doc.drafts) == 1)
sync.apply_items(doc, [dict(drawn, status=u"Resolved", mod=u"2")])
check("picture: a new state renames the view and its text, without loading the picture again",
      draft.Name == sync.picture_name(dict(drawn, status=u"Resolved")) and doc.placed == [placed]
      and len([n for n in doc.notes.values() if n.view == draft.Id]) == 1)
sync.apply_items(doc, [dict(drawn, ink=u"t2", picture=shot(b"two"), mod=u"3")])
check("picture: drawn again, the old picture goes and the new one is in the same view",
      len(doc.drafts) == 1 and len(doc.images) == 1 and len(doc.placed) == 1 and doc.placed[0] is not placed
      and doc.images[doc.placed[0].type.Value].raw == b"two")
placed = doc.placed[0]
sync.apply_items(doc, [dict(item, ink=u"t9", mod=u"4")])
check("picture: a window that does not know the drawing leaves the picture alone", doc.placed == [placed])
uidoc = UIDoc(doc, doc.views[0])
check("picture: it can be opened from DeeViz",
      sync.open_view(uidoc, "a1", True) == draft.Name and doc.on_screen is draft
      and sync.open_view(uidoc, "a1") == doc.views[0].Name)
doc.on_screen = None
theirs = ImageInstance.Create(doc, doc.views[1], placed.type, None)
result = sync.apply_items(doc, [dict(item, ink=u"t3", picture=u"", mod=u"5")])
check("picture: everything drawn removed, the view goes; a picture type placed elsewhere stays",
      not doc.drafts and doc.placed == [theirs] and len(doc.images) == 1 and len(doc.views) == 2)
sync.apply_items(doc, [dict(drawn, ink=u"t4", mod=u"6")])
result = sync.apply_items(doc, [{"id": "a1", "kind": "issue", "deleted": True, "mod": u"7"}])
check("picture: deleting the item removes both its views",
      result["removed"] == 1 and not doc.drafts and len(doc.views) == 1)
doc.refuses = True
result = sync.apply_items(doc, [dict(drawn, ink=u"t5", mod=u"8")])
check("picture: refused by Revit, the 3D view still stands and the picture is pushed again later",
      result["created"] == 1 and result["unpictured"] == ["a1"] and not result["failed"] and not doc.drafts
      and len(doc.views) == 2
      and u"1 picture(s) could not be placed: no pictures today" in sync.describe_result(result))


# ---- the line to the window ------------------------------------------------
home = tempfile.mkdtemp(prefix="deeviz_link_")
files = os.path.join(home, "DC", "ACCDocs", "Hub", "Tower", "Project Files")
os.makedirs(os.path.join(files, u"Coordination \u0639"))
os.makedirs(os.path.join(home, "secret"))
try:
    check("ACC: Desktop Connector folder found", link.acc_root({"USERPROFILE": home})
          == os.path.join(home, "DC", "ACCDocs") and link.acc_root({"USERPROFILE": home + "x"}) is None)
    root = link.acc_root({"USERPROFILE": home})
    top = link.list_folder(root, "")
    inside = link.list_folder(root, "Hub/Tower/Project Files")
    check("ACC: browse, and save only inside Project Files",
          top["folders"] == ["Hub"] and not top["canSave"]
          and inside["canSave"] and inside["folders"] == [u"Coordination \u0639"])

    def refused_by(action):
        try:
            action()
            return False
        except ValueError:
            return True

    check("ACC: cannot step outside", refused_by(lambda: link.segments("Hub/../../secret"))
          and refused_by(lambda: link.segments("C:/Windows")))
    check("ACC: only report files", refused_by(lambda: link.file_name("run.bat"))
          and refused_by(lambda: link.file_name(".html"))
          and link.file_name(u"a/b:c.html") == u"a_b_c.html")
    check("ACC: not into a hub or project root",
          refused_by(lambda: link.save_file(root, "Hub/Tower", "a.csv", b"1")))

    check("escapes hold UTF-8", link.unquote("Coordination%20%D8%B9") == u"Coordination \u0639"
          and link.unquote("100%") == u"100%")

    server = link.Link(environ={"USERPROFILE": home}).start()
    seen = []
    server.handlers = {"apply": lambda context, data: seen.append((context, data)) or {"done": 1}}
    woken = []
    server.wake = lambda: woken.append(1)

    def send(method, path, body=b"", token=None, host=None, origin="null"):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(10)
        sock.connect(("127.0.0.1", server.port))
        joined = path + ("&" if "?" in path else "?") + "t=" + (server.token if token is None else token)
        head = ("{0} {1} HTTP/1.1\r\nHost: {2}\r\nOrigin: {3}\r\nContent-Type: text/plain\r\n"
                "Content-Length: {4}\r\n\r\n").format(
                    method, joined, host or "127.0.0.1:{0}".format(server.port), origin, len(body))
        sock.sendall(head.encode("ascii") + body)
        pieces = []
        while True:
            piece = sock.recv(65536)
            if not piece:
                break
            pieces.append(piece)
        sock.close()
        reply = b"".join(pieces)
        status = int(reply.split(b" ")[1])
        text = reply.partition(b"\r\n\r\n")[2].decode("utf-8")
        return status, json.loads(text) if text else None, reply

    status, reply, raw = send("GET", "/ping")
    check("server: answers this window", status == 200 and reply["ok"] and reply["acc"]
          and b"Access-Control-Allow-Origin: *" in raw)
    check("server: refuses another token, host or web page",
          send("GET", "/ping", token="nope")[0] == 403
          and send("GET", "/ping", host="evil.example")[0] == 403
          and send("GET", "/ping", origin="https://evil.example")[0] == 403
          and send("OPTIONS", "/revit", token="")[0] == 204)

    body = json.dumps({"kind": "apply", "doc": u"Tower \u0639", "items": [{"t": u"\u0639\u0631\u0628\u064a"}]},
                      ensure_ascii=False).encode("utf-8")
    job = send("POST", "/revit", body)[1]["job"]
    waiting = send("GET", "/job?id=" + job)[1]
    check("server: work waits for Revit, which is asked again",
          waiting["state"] == "waiting" and len(woken) == 2 and not seen)
    server.run_pending("uiapp")
    done = send("GET", "/job?id=" + job)[1]
    check("server: run on Revit's thread, text intact",
          done["state"] == "done" and done["result"] == {"done": 1} and seen[0][0] == "uiapp"
          and seen[0][1]["items"][0]["t"] == u"\u0639\u0631\u0628\u064a")

    def fail(context, data):
        raise ValueError("no such model")

    server.handlers["apply"] = fail
    job = send("POST", "/revit", body)[1]["job"]
    server.run_pending("uiapp")
    check("server: a failure is told, not raised",
          send("GET", "/job?id=" + job)[1] == {"state": "error", "result": None, "error": u"no such model"})

    payload = bytes(bytearray(range(256))) * 4000
    status, reply, _raw = send(
        "POST", "/acc/save?path=Hub/Tower/Project%20Files/Coordination%20%D8%B9&name=view.html", payload)
    with open(os.path.join(files, u"Coordination \u0639", "view.html"), "rb") as saved:
        written = saved.read()
    check("server: a megabyte saved to ACC byte for byte", status == 200 and written == payload)
    listing = send("GET", "/acc/list?path=Hub/Tower/Project%20Files")[1]
    check("server: folder names in any language", listing["folders"] == [u"Coordination \u0639"])
    status, reply, _raw = send("GET", "/acc/list?path=Hub/../..")
    check("server: stepping outside is refused", status == 400 and "ACC Docs" in reply["error"])
    server.stop()
    check("server: stops", not server.alive())
    # running DeeViz again keeps the port, so windows already open stay connected
    again = link.Link(server.port, server.token).start()
    try:
        client = socket.create_connection(("127.0.0.1", server.port), 10)
        client.sendall(("GET /ping?t={0} HTTP/1.1\r\nHost: 127.0.0.1:{1}\r\n\r\n")
                       .format(server.token, server.port).encode("ascii"))
        answer = client.recv(4096)
        client.close()
        check("server: a restart gets the same port, and it is the new one that answers",
              again.port == server.port and b"200 OK" in answer)
    finally:
        again.stop()
finally:
    shutil.rmtree(home, ignore_errors=True)

print("")
print("{0} failed".format(len(FAILED)) if FAILED else "all passed")
if FAILED:
    raise SystemExit(1)
