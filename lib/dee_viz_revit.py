# -*- coding: utf-8 -*-
"""
dee_viz_revit
DeeViz issues and comments, written into the Revit model.

Each one becomes a 3D view - issues of the type "3Dee Issue View", comments
of the type "3Dee Comment View": turned the way it was seen, section-boxed
around what it is about, those elements coloured, the orientation locked and
the text written in the view. The item itself is kept on the view in
extensible storage, so the next DeeViz reads it back - from this PC or any
other that has the model.

Revit cannot put a picture inside a 3D view, so an item that has been drawn
on also gets a drafting view ("3Dee Issue Picture" / "3Dee Comment Picture")
holding its picture and text.

Views are written when somebody pushes (or imports a file). An item deleted
in DeeViz has its view deleted, and a small record of that is kept in the
model so that another window does not keep, or bring back, its own copy.

Items arrive in metres in the model's own coordinates:
    {id, kind: "issue"|"comment", n, title, desc, status, priority, who,
     due, by, at, mod, on, replies: [{by, at, text}], p, cam, box, els,
     sec, img, ink, picture, done, deleted}
picture: the drawn picture, full size - "" when everything drawn was removed,
left out when the window that pushes does not know the drawing.
"""
import json
import math

FOOT = 0.3048
VIEW_TYPES = {"issue": u"3Dee Issue View", "comment": u"3Dee Comment View"}
PICTURE_TYPES = {"issue": u"3Dee Issue Picture", "comment": u"3Dee Comment Picture"}
PICTURE_WIDTH = 0.3             # metres in a 1:1 drafting view: an A3 sheet's worth
OLD_VIEW_TYPE = u"3Dee View"    # one type for both, as first written
SEND_VIEW = u"3Dee DeeViz View"  # for "Send to Revit" when yours is the other kind
SCHEMA_GUID = "4b1f6a0e-93c2-4d7a-9a1e-5c3b7e0f2a61"
SCHEMA_NAME = "DeeVizItem"
SCHEMA_FIELD = "json"
HOST = u"Host model"
NOTE_KEY = "_note"             # which text note in the view is DeeViz's own
IMAGE_KEY = "_image"           # the picture type DeeViz loaded into a picture view
PLACED_KEY = "_placed"         # and where it put it
VIEW_KEY = "_view"             # which view was written: a duplicate is not it

_BAD_IN_NAMES = u"\\:{}[]|;<>?`~\r\n\t"
_MAX_IMAGE = 90000             # characters of a thumbnail kept in the model
_IFC64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
_COLOURS = {"Low": (107, 114, 128), "Normal": (47, 127, 240),
            "High": (240, 140, 47), "Critical": (229, 52, 43)}
_DONE_COLOUR = (46, 158, 91)
_COMMENT_COLOUR = (124, 92, 224)


# ==========================================================================
# pure helpers - no Revit API, directly unit-testable
# ==========================================================================
def ifc_guid(guid_text):
    """The 22 characters IFC (and BCF) use for a GUID."""
    value = int(str(guid_text).replace("-", "").strip("{}"), 16)
    out = []
    for _ in range(22):
        out.append(_IFC64[value % 64])
        value //= 64
    return "".join(reversed(out))


def clean_name(text, limit=100):
    """A string Revit accepts as a view name."""
    out = u"".join(u" " if c in _BAD_IN_NAMES else c for c in (text or u""))
    return u" ".join(out.split())[:limit].rstrip()


def is_comment(item):
    return item.get("kind") == "comment"


def is_done(item):
    if is_comment(item):
        return bool(item.get("done"))
    return item.get("status") in ("Resolved", "Closed")


def state_of(item):
    if item.get("deleted"):
        return u"Deleted"
    if is_comment(item):
        return u"Resolved" if item.get("done") else u"Open"
    return item.get("status") or u"Open"


def view_name(item):
    """'Issue 001 - Duct through beam - Open'. The number and the state
    are never cut off."""
    label = u"Comment" if is_comment(item) else u"Issue"
    head = u"{0} {1:03d}".format(label, int(item.get("n") or 0))
    title = item.get("title") or u""
    if is_comment(item):
        title = (item.get("desc") or u"").split(u"\n")[0]
    tail = state_of(item)
    room = 100 - len(head) - len(tail) - 6
    title = clean_name(title, max(0, room))
    return u" - ".join([part for part in (head, title, tail) if part])


def summary(item):
    """One line for the view's Title on Sheet."""
    parts = [state_of(item)]
    if not is_comment(item):
        parts.append(u"{0} priority".format(item.get("priority") or u"Normal"))
        if item.get("who"):
            parts.append(u"For {0}".format(item["who"]))
        if item.get("due"):
            parts.append(u"Due {0}".format(item["due"]))
    elif item.get("by"):
        parts.append(u"By {0}".format(item["by"]))
    return u" | ".join(parts)


def note_text(item):
    """Everything about the item, for the text written in the view."""
    lines = [view_name(item), summary(item)]
    if item.get("desc"):
        lines += [u"", item["desc"]]
    if item.get("on"):
        lines += [u"", u"About: {0}".format(item["on"])]
    if item.get("acc"):
        lines.append(u"ACC issue #{0}".format(item["acc"].get("no")))
    if item.get("by") and not is_comment(item):
        lines.append(u"Raised by {0} {1}".format(item["by"], (item.get("at") or u"")[:10]).strip())
    replies = item.get("replies") or []
    if replies:
        lines.append(u"")
        for reply in replies:
            lines.append(u"- {0}: {1}".format(reply.get("by") or u"Reply", reply.get("text") or u""))
    return u"\n".join(lines)[:4000]


def colour_of(item):
    if is_done(item):
        return _DONE_COLOUR
    if is_comment(item):
        return _COMMENT_COLOUR
    return _COLOURS.get(item.get("priority"), _COLOURS["Normal"])


def camera_vectors(cam):
    """(eye in model metres, forward, up) from the window's camera."""
    yaw, pitch = float(cam.get("yaw") or 0.0), float(cam.get("pitch") or 0.0)
    forward = (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))
    right = (math.sin(yaw), -math.cos(yaw), 0.0)
    up = (right[1] * forward[2] - right[2] * forward[1],
          right[2] * forward[0] - right[0] * forward[2],
          right[0] * forward[1] - right[1] * forward[0])
    return tuple(float(v) for v in cam["eye"]), forward, up


def box_feet(box, pad=0.0):
    """[x0,y0,z0,x1,y1,z1] in metres -> ((min), (max)) in feet, at least
    half a metre thick every way."""
    lo, hi = [], []
    for a in range(3):
        low, high = sorted((float(box[a]), float(box[a + 3])))
        low, high = low - pad, high + pad
        if high - low < 0.5:
            middle = (low + high) / 2.0
            low, high = middle - 0.25, middle + 0.25
        lo.append(low / FOOT)
        hi.append(high / FOOT)
    return tuple(lo), tuple(hi)


def host_ids(item):
    """Element ids of this model named by the item ('Host model/123')."""
    out = []
    for key in item.get("els") or []:
        source, _slash, number = (u"" + key).rpartition(u"/")
        if source == HOST:
            try:
                out.append(int(number))
            except ValueError:
                pass
    return out


def picture_name(item):
    """The drafting view's name: the 3D view's, marked as the picture."""
    tail = u" - Picture"
    return view_name(item)[:100 - len(tail)].rstrip() + tail


def picture_file(item):
    """A file name for the picture, which Revit uses to name its type."""
    ident = u"".join(c for c in u"" + item["id"] if c.isalnum() or c in u"-_")[:40]
    return u"DeeViz_{0}_{1:03d}_{2}".format(item["kind"], int(item.get("n") or 0), ident)


def picture_record(item):
    """What a picture view remembers about its item."""
    return {"id": item["id"], "kind": item["kind"], "picture": item.get("ink") or u""}


def kept(item):
    """What is stored on the view: the item, without the large picture or an
    oversized thumbnail."""
    out = dict(item)
    out.pop("picture", None)
    if len(out.get("img") or u"") > _MAX_IMAGE:
        out.pop("img")
    return out


def bare(item):
    """A stored item without what only the Revit side keeps with it."""
    return dict((k, v) for k, v in item.items() if k not in (NOTE_KEY, VIEW_KEY))


def valid_item(item):
    return (isinstance(item, dict) and bool(item.get("id"))
            and item.get("kind") in ("issue", "comment"))


# ==========================================================================
# Revit
# ==========================================================================
def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _schema(make=True):
    """The storage the items live in. Reading passes make=False: a model
    DeeViz never wrote to has none, and looking must not define one."""
    from System import Guid, String
    from Autodesk.Revit.DB.ExtensibleStorage import AccessLevel, Schema, SchemaBuilder
    guid = Guid(SCHEMA_GUID)
    schema = Schema.Lookup(guid)
    if schema is None and make:
        builder = SchemaBuilder(guid)
        builder.SetReadAccessLevel(AccessLevel.Public)
        builder.SetWriteAccessLevel(AccessLevel.Public)
        builder.SetSchemaName(SCHEMA_NAME)
        builder.AddSimpleField(SCHEMA_FIELD, String)
        schema = builder.Finish()
    return schema


def _read_entity(element, schema):
    """The item kept on an element, or None."""
    from System import String
    try:
        entity = element.GetEntity(schema)
        if entity is None or not entity.IsValid():
            return None
        item = json.loads(entity.Get[String](schema.GetField(SCHEMA_FIELD)))
    except Exception:
        return None
    return item if valid_item(item) else None


def _stored(doc, cls):
    """[(element, item)] for every element of a class DeeViz has written on."""
    from Autodesk.Revit.DB import FilteredElementCollector
    schema = _schema(make=False)
    if schema is None:
        return []
    pairs = [(e, _read_entity(e, schema)) for e in FilteredElementCollector(doc).OfClass(cls)]
    return [(e, item) for e, item in pairs if item is not None]


def _stored_views(doc):
    """[(view, item)]; where a view was duplicated, the original first."""
    from Autodesk.Revit.DB import View3D
    return sorted(_stored(doc, View3D), key=lambda pair: _is_copy(*pair))


def _is_copy(view, item):
    """Duplicating a view in Revit copies what is stored on it."""
    return item.get(VIEW_KEY) not in (None, view.UniqueId)


def _tombstones(doc):
    """The records of deleted items whose views are gone."""
    from Autodesk.Revit.DB.ExtensibleStorage import DataStorage
    return [item for _holder, item in _stored(doc, DataStorage) if item.get("deleted")]


def _type_name(doc, view):
    from Autodesk.Revit.DB import Element
    kind = doc.GetElement(view.GetTypeId())
    return None if kind is None else Element.Name.GetValue(kind)


def read_items(doc):
    """The issues and comments kept in the model, newest copy of each. One
    marked "stale" has a view the next push has to tidy: it is still under
    the old shared view type, or it was only renamed when it was deleted."""
    newest = {}

    def keep(item):
        have = newest.get(item["id"])
        if have is None or (item.get("mod") or u"") > (have.get("mod") or u""):
            newest[item["id"]] = item

    try:
        for view, item in _stored_views(doc):
            if item.get("deleted") or _type_name(doc, view) == OLD_VIEW_TYPE:
                item = dict(item, stale=True)
            keep(item)
        for item in _tombstones(doc):
            keep(item)
    except Exception:
        return []
    return sorted([bare(i) for i in newest.values()], key=lambda i: (i.get("kind"), i.get("n") or 0))


def _element_id(number):
    from System import Int64
    from Autodesk.Revit.DB import ElementId
    try:
        return ElementId(Int64(number))       # Revit 2024+
    except Exception:
        return ElementId(number)


def _type_of_family(doc, family, name, what):
    """A view type of a family by name, copied from the first on first use."""
    from Autodesk.Revit.DB import Element, FilteredElementCollector, ViewFamilyType
    first = None
    for vft in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if vft.ViewFamily != family:
            continue
        if Element.Name.GetValue(vft) == name:
            return vft
        first = first or vft
    if first is None:
        raise ValueError("This model has no {0} view type to copy.".format(what))
    return first.Duplicate(name)


def _view_type(doc, kind):
    """The 3D view type of issues or of comments."""
    from Autodesk.Revit.DB import ViewFamily
    return _type_of_family(doc, ViewFamily.ThreeDimensional, VIEW_TYPES[kind], "3D")


def _free_name(doc, wanted, own=None):
    from Autodesk.Revit.DB import Element, FilteredElementCollector, View
    taken = set()
    for view in FilteredElementCollector(doc).OfClass(View):
        if own is None or view.Id != own.Id:
            taken.add(Element.Name.GetValue(view).lower())
    name, n = wanted, 2
    while name.lower() in taken:
        name = u"{0} ({1})".format(wanted[:94], n)
        n += 1
    return name


def _xyz(metres):
    from Autodesk.Revit.DB import XYZ
    return XYZ(metres[0] / FOOT, metres[1] / FOOT, metres[2] / FOOT)


def _orient(view, item):
    from Autodesk.Revit.DB import BoundingBoxXYZ, ViewOrientation3D, XYZ
    cam = item.get("cam")
    if cam and cam.get("eye"):
        eye, forward, up = camera_vectors(cam)
        view.SetOrientation(ViewOrientation3D(_xyz(eye), XYZ(*up), XYZ(*forward)))
    if item.get("box"):
        lo, hi = box_feet(item["box"])
        box = BoundingBoxXYZ()
        box.Min = XYZ(*lo)
        box.Max = XYZ(*hi)
        view.SetSectionBox(box)


def _colour_elements(doc, view, item, old=None):
    from Autodesk.Revit.DB import (
        Color, FillPatternElement, FilteredElementCollector, OverrideGraphicSettings,
    )
    r, g, b = colour_of(item)
    colour = Color(r, g, b)
    settings = OverrideGraphicSettings()
    settings.SetProjectionLineColor(colour)
    settings.SetCutLineColor(colour)
    for pattern in FilteredElementCollector(doc).OfClass(FillPatternElement):
        if pattern.GetFillPattern().IsSolidFill:
            settings.SetSurfaceForegroundPatternId(pattern.Id)
            settings.SetSurfaceForegroundPatternColor(colour)
            settings.SetCutForegroundPatternId(pattern.Id)
            settings.SetCutForegroundPatternColor(colour)
            break
    wanted = host_ids(item)
    changes = [(n, settings) for n in wanted]
    changes += [(n, OverrideGraphicSettings()) for n in host_ids(old or {}) if n not in wanted]
    for number, look in changes:
        element_id = _element_id(number)
        if doc.GetElement(element_id) is not None:
            view.SetElementOverrides(element_id, look)


def _write_note(doc, view, item, old=None):
    """The text, in the view itself (a locked view can carry text). Only
    the note DeeViz wrote is replaced: others in the view are left alone.
    Returns the new note's id."""
    from Autodesk.Revit.DB import ElementTypeGroup, TextNote
    number = (old or {}).get(NOTE_KEY)
    if number and doc.GetElement(_element_id(number)) is not None:
        doc.Delete(_element_id(number))
    if item.get("box"):
        lo, hi = box_feet(item["box"])
        at = _xyz([(lo[0] + hi[0]) * FOOT / 2, (lo[1] + hi[1]) * FOOT / 2, hi[2] * FOOT + 0.5])
    else:
        at = _xyz(item.get("p") or (0.0, 0.0, 0.0))
    kind = doc.GetDefaultElementTypeId(ElementTypeGroup.TextNoteType)
    return _number(TextNote.Create(doc, view.Id, at, note_text(item), kind).Id)


def _set_entity(element, value):
    from System import String
    from Autodesk.Revit.DB.ExtensibleStorage import Entity
    schema = _schema()
    entity = Entity(schema)
    entity.Set[String](schema.GetField(SCHEMA_FIELD), _dumps(value))
    element.SetEntity(entity)


def _set_data(view, item, note=None):
    from Autodesk.Revit.DB import BuiltInParameter
    stored = kept(item)
    stored[VIEW_KEY] = view.UniqueId
    if note:
        stored[NOTE_KEY] = note
    _set_entity(view, stored)
    title = view.get_Parameter(BuiltInParameter.VIEW_DESCRIPTION)
    if title is not None and not title.IsReadOnly:
        title.Set(summary(item))


def _write_one(doc, item, view, view_type, old=None):
    """Makes or refreshes one item's view. Returns (view, warnings)."""
    from Autodesk.Revit.DB import View3D
    warnings = []

    def attempt(what, action):
        try:
            action()
        except Exception as err:
            warnings.append(u"{0}: {1}".format(what, err))

    if view is None:
        view = View3D.CreateIsometric(doc, view_type.Id)
    else:
        attempt(u"unlock", view.Unlock)
        if _type_name(doc, view) == OLD_VIEW_TYPE:   # a type of the user's own choosing stays
            attempt(u"view type", lambda: view.ChangeTypeId(view_type.Id))
    view.Name = _free_name(doc, view_name(item), view)
    note = [(old or {}).get(NOTE_KEY)]
    attempt(u"view direction and section box", lambda: _orient(view, item))
    attempt(u"colour", lambda: _colour_elements(doc, view, item, old))
    attempt(u"lock", view.SaveOrientationAndLock)

    def write_text():
        note[0] = _write_note(doc, view, item, old)

    attempt(u"text", write_text)
    _set_data(view, item, note[0])
    return view, warnings


def _stored_pictures(doc):
    """[(drafting view, record)]; where one was duplicated, the original first."""
    from Autodesk.Revit.DB import ViewDrafting
    return sorted(_stored(doc, ViewDrafting), key=lambda pair: _is_copy(*pair))


def _drop_image(doc, record):
    """Takes DeeViz's own picture off its view: the instance, and the type
    too unless somebody placed it elsewhere."""
    from Autodesk.Revit.DB import FilteredElementCollector, ImageInstance
    placed, kind = record.get(PLACED_KEY), record.get(IMAGE_KEY)
    if placed and doc.GetElement(_element_id(placed)) is not None:
        doc.Delete(_element_id(placed))
    if not kind or doc.GetElement(_element_id(kind)) is None:
        return
    used = [i for i in FilteredElementCollector(doc).OfClass(ImageInstance)
            if _number(i.GetTypeId()) == kind]
    if not used:
        doc.Delete(_element_id(kind))


def _load_image(doc, view, item):
    """The picture, imported into the model and put in the middle of the view.
    Returns (image type id, instance id, height in feet)."""
    import io
    import os
    import shutil
    import tempfile
    from Autodesk.Revit.DB import (
        BoxPlacement, ImageInstance, ImagePlacementOptions, ImageType, ImageTypeOptions,
        ImageTypeSource, XYZ,
    )
    from dee_viz_cloud import picture
    found = picture(item.get("picture"))
    if found is None:
        raise ValueError("the picture could not be read")
    ext, raw = found
    folder = tempfile.mkdtemp(prefix="deeviz_")
    try:
        path = os.path.join(folder, picture_file(item) + ext)
        with io.open(path, "wb") as target:
            target.write(raw)
        kind = ImageType.Create(doc, ImageTypeOptions(path, False, ImageTypeSource.Import))
        placed = ImageInstance.Create(doc, view, kind.Id,
                                      ImagePlacementOptions(XYZ(0.0, 0.0, 0.0), BoxPlacement.Center))
    finally:
        shutil.rmtree(folder, True)
    width = PICTURE_WIDTH / FOOT
    placed.LockProportions = True
    placed.Width = width
    return _number(kind.Id), _number(placed.Id), placed.Height


def _caption(doc, view, item, below):
    """The item's text under the picture, as wide as the picture."""
    from Autodesk.Revit.DB import ElementTypeGroup, TextNote, XYZ
    width = PICTURE_WIDTH / FOOT
    at = XYZ(-width / 2.0, below, 0.0)
    kind = doc.GetDefaultElementTypeId(ElementTypeGroup.TextNoteType)
    try:
        note = TextNote.Create(doc, view.Id, at, width, note_text(item), kind)
    except Exception:           # a text type that will not take that width
        note = TextNote.Create(doc, view.Id, at, note_text(item), kind)
    return _number(note.Id)


def _write_picture(doc, item, found, types):
    """The drafting view of one item: made, refreshed, or removed when the
    drawing is gone. Returns True when the model changed."""
    from Autodesk.Revit.DB import BuiltInParameter, ViewDrafting, ViewFamily
    wanted = item.get("picture")
    if wanted is None and not found:
        return False
    if wanted == u"":
        _remove_views(doc, found)
        return bool(found)
    view, record = found[0] if found else (None, {})
    fresh = wanted is not None and (view is None or record.get("picture") != picture_record(item)["picture"])
    text = note_text(item)
    if view is not None and not fresh and record.get("text") == text:
        return False
    if view is None:
        kind = item["kind"]
        if kind not in types:
            types[kind] = _type_of_family(doc, ViewFamily.Drafting, PICTURE_TYPES[kind], "drafting")
        view = ViewDrafting.Create(doc, types[kind].Id)
        view.Scale = 1
    view.Name = _free_name(doc, picture_name(item), view)
    stored = dict(record)
    stored.update({"id": item["id"], "kind": item["kind"], "text": text, VIEW_KEY: view.UniqueId})
    if fresh:
        _drop_image(doc, record)
        image, placed, height = _load_image(doc, view, item)
        stored.update({"picture": picture_record(item)["picture"], IMAGE_KEY: image,
                       PLACED_KEY: placed, "height": height})
    note = record.get(NOTE_KEY)
    if note and doc.GetElement(_element_id(note)) is not None:
        doc.Delete(_element_id(note))
    below = -(stored.get("height") or 0.0) / 2.0 - 0.01 / FOOT
    stored[NOTE_KEY] = _caption(doc, view, item, below)
    _set_entity(view, stored)
    title = view.get_Parameter(BuiltInParameter.VIEW_DESCRIPTION)
    if title is not None and not title.IsReadOnly:
        title.Set(summary(item))
    return True


def _remove_views(doc, found):
    """Deletes an item's view. A duplicate somebody made of it is theirs:
    it stays, and only stops counting as the item."""
    for view, old in found:
        if _is_copy(view, old):
            view.DeleteEntity(_schema())
        else:
            doc.Delete(view.Id)


def _remember_deleted(doc, item):
    from Autodesk.Revit.DB.ExtensibleStorage import DataStorage
    _set_entity(DataStorage.Create(doc), {"id": item["id"], "kind": item["kind"], "deleted": True,
                                          "mod": item.get("mod") or u""})


def _leave(uidoc, doomed):
    """Revit cannot delete the view on screen: shows another one first."""
    from Autodesk.Revit.DB import FilteredElementCollector, View
    doc = uidoc.Document
    active = uidoc.ActiveView
    if active is None or _number(active.Id) not in doomed:
        return
    others = [doc.GetElement(window.ViewId) for window in uidoc.GetOpenUIViews()]
    others += [v for v in FilteredElementCollector(doc).OfClass(View)
               if not v.IsTemplate and v.CanBePrinted]
    for view in others:
        if view is not None and _number(view.Id) not in doomed:
            uidoc.ActiveView = view
            return


def _picture_step(doc, item, found, types, result):
    """One item's picture, on its own: if it fails, the 3D view still stands."""
    from Autodesk.Revit.DB import SubTransaction
    step = SubTransaction(doc)
    step.Start()
    try:
        if _write_picture(doc, item, found, types):
            result["pictures"] += 1
        step.Commit()
    except Exception as err:
        step.RollBack()
        result["unpictured"].append(item["id"])
        result["warnings"].append(u"{0} - picture: {1}".format(view_name(item), err))


def apply_items(doc, items, uidoc=None):
    """Writes the items into the model in one undoable step. Returns
    {created, updated, removed, pictures, gone: [ids of deleted items dealt
     with], failed: [text], warnings: [text], views: {item id: view id},
     unpictured: [ids whose picture could not be placed]}.
    uidoc: the model's, when it is the active one."""
    from Autodesk.Revit.DB import Transaction
    result = {"created": 0, "updated": 0, "removed": 0, "pictures": 0, "gone": [], "failed": [],
              "warnings": [], "views": {}, "unpictured": []}
    items = [i for i in items or [] if valid_item(i)]
    if not items:
        return result
    if doc.IsReadOnly:
        raise ValueError("The model is read-only at the moment.")
    have = {}
    for view, item in _stored_views(doc):
        have.setdefault(item["id"], []).append((view, item))
    shots = {}
    for view, record in _stored_pictures(doc):
        shots.setdefault(record["id"], []).append((view, record))
    doomed = [_number(view.Id) for i in items if i.get("deleted") or i.get("picture") == u""
              for view, old in (have.get(i["id"], []) if i.get("deleted") else []) + shots.get(i["id"], [])
              if not _is_copy(view, old)]
    if doomed and uidoc is not None:
        try:
            _leave(uidoc, doomed)
        except Exception as err:       # the deletion then says why it failed
            result["warnings"].append(u"Changing the view: {0}".format(err))
    transaction = Transaction(doc, "DeeViz: issues and comments")
    transaction.Start()
    try:
        types, picture_types = {}, {}
        for item in items:
            found = have.get(item["id"], [])
            view, old = found[0] if found else (None, None)
            label = view_name(old or item)
            written = False     # its 3D view stands, so its picture may follow
            try:
                if item.get("deleted"):
                    both = found + shots.get(item["id"], [])
                    if both:
                        _remove_views(doc, both)
                        _remember_deleted(doc, item)
                        result["removed"] += 1
                    result["gone"].append(item["id"])
                elif (view is not None and kept(item) == bare(old)
                      and _type_name(doc, view) != OLD_VIEW_TYPE):
                    result["views"][item["id"]] = _number(view.Id)
                    written = True
                else:
                    kind = item["kind"]
                    if kind not in types:
                        types[kind] = _view_type(doc, kind)
                    new_view, warnings = _write_one(doc, item, view, types[kind], old)
                    result["warnings"] += [u"{0} - {1}".format(view_name(item), w) for w in warnings]
                    result["views"][item["id"]] = _number(new_view.Id)
                    result["created" if view is None else "updated"] += 1
                    written = True
            except Exception as err:
                result["failed"].append(u"{0}: {1}".format(label, err))
            if written:
                _picture_step(doc, item, shots.get(item["id"], []), picture_types, result)
        transaction.Commit()
    except Exception:
        transaction.RollBack()
        raise
    return result


def _number(element_id):
    try:
        return int(element_id.Value)
    except Exception:
        return int(element_id.IntegerValue)


def open_view(uidoc, item_id, picture=False):
    """Shows the item's view in Revit - or its picture's. Returns its name."""
    for view, item in (_stored_pictures if picture else _stored_views)(uidoc.Document):
        if item["id"] == item_id:
            from Autodesk.Revit.DB import Element
            uidoc.RequestViewChange(view)
            return Element.Name.GetValue(view)
    raise ValueError("That item is not in the model yet - push it to Revit first.")


# ---- "Send to Revit": turn a 3D view to what the window shows --------------

def section_of(box, origin):
    """The window's section box as Revit's: (axes, zero, low, high), in feet.
    box is either Revit's own box as the window got it ({r, t, min, max}) or
    the window's cuts as one box along the model's axes ({lo, hi})."""
    if "r" in box:
        r, t = box["r"], box["t"]
        axes = [tuple(r[0:3]), tuple(r[3:6]), tuple(r[6:9])]
        # a point of the box is q = R p + t, so its zero is at -(R turned) t
        zero = [-sum(r[row * 3 + i] * t[row] for row in range(3)) for i in range(3)]
        low, high = box["min"], box["max"]
    else:
        axes = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
        zero = [0.0, 0.0, 0.0]
        low, high = box["lo"], box["hi"]
    zero = [(zero[i] + origin[i]) / FOOT for i in range(3)]
    low = [v / FOOT for v in low]
    high = [max(v / FOOT, low[i] + 0.1) for i, v in enumerate(high)]
    return axes, zero, low, high


def crop_of(lens, distance):
    """The crop box's lower and upper (x, y) at the distance Revit measures
    its lens at. dy moves the picture without tilting the camera."""
    dy = lens.get("dy") or 0.0
    return ((-lens["x"] * distance, (dy - lens["y"]) * distance),
            (lens["x"] * distance, (dy + lens["y"]) * distance))


def zoom_corners(frame, forward, up, origin):
    """Two opposite corners, in feet, of what the window shows in parallel."""
    right = (forward[1] * up[2] - forward[2] * up[1],
             forward[2] * up[0] - forward[0] * up[2],
             forward[0] * up[1] - forward[1] * up[0])
    middle = [frame["c"][i] + origin[i] for i in range(3)]
    step = [right[i] * frame["x"] + up[i] * frame["y"] for i in range(3)]
    return ([(middle[i] - step[i]) / FOOT for i in range(3)],
            [(middle[i] + step[i]) / FOOT for i in range(3)])


def hidden_elements(doc, view, data):
    """(the ids to hide in the view, True when something cannot be hidden).
    The window's elements, the panels and mullions of the curtain walls among
    them, and the links it hides whole - only what the view shows now."""
    from Autodesk.Revit.DB import FilteredElementCollector, RevitLinkInstance
    import dee_3d_export_service as core
    found = []
    for number in data.get("hide") or []:
        element = doc.GetElement(_element_id(number))
        if element is not None:
            found.append(element)
    for number in core._curtain_owner_map(found):
        part = doc.GetElement(_element_id(number))
        if part is not None:
            found.append(part)
    wanted, met = set(data.get("links") or []), set()
    if wanted:
        for instance in FilteredElementCollector(doc).OfClass(RevitLinkInstance):
            name = core.to_text(core.element_name(instance))
            if name in wanted:
                found.append(instance)
                met.add(name)
    if not found:
        return [], wanted != met
    shown = set(_number(i) for i in
                FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType().ToElementIds())
    ids = [e.Id for e in found if _number(e.Id) in shown and e.CanBeHidden(view)]
    return ids, wanted != met


def _send_type(doc):
    """A plain 3D view type: not one of DeeViz's own for issues and comments."""
    from Autodesk.Revit.DB import Element, FilteredElementCollector, ViewFamily, ViewFamilyType
    first = None
    for vft in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if vft.ViewFamily == ViewFamily.ThreeDimensional:
            first = first or vft
            if not Element.Name.GetValue(vft).startswith(u"3Dee "):
                return vft
    if first is None:
        raise ValueError("This model has no 3D view type.")
    return first


def send_view(uiapp, doc, data):
    """Turns a 3D view of the model to what the window shows: angle, zoom or
    lens, section box and, for this Revit session only, what is hidden. One
    undoable step. A view is never switched between parallel and perspective
    unless it is DeeViz's own."""
    from Autodesk.Revit.DB import (
        BoundingBoxXYZ, ElementId, TemporaryViewMode, Transaction, Transform, View3D,
        ViewOrientation3D, XYZ,
    )
    from System.Collections.Generic import List
    import dee_3d_export_service as core
    import dee_viz_link
    import dee_viz_service as reader
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None or dee_viz_link.doc_key(uidoc.Document) != dee_viz_link.doc_key(doc):
        raise ValueError("Make this model the active one in Revit, then press Send to Revit again.")
    if doc.IsReadOnly:
        raise ValueError("The model is read-only at the moment.")
    origin = [float(v) for v in data.get("origin") or (0.0, 0.0, 0.0)]
    perspective = bool(data.get("persp"))
    name = data.get("name")

    def open_to_change(view):
        return isinstance(view, View3D) and not view.IsTemplate and not view.IsLocked

    def named(wanted):
        return [v for v in core.list_3d_views(doc)
                if core.to_text(core.element_name(v)) == wanted and not v.IsLocked]

    active = uidoc.ActiveGraphicalView
    view = reader.pick_open_view(active if open_to_change(active) else None,
                            [v for v, _tab in reader.three_d_tabs(doc, uidoc) if open_to_change(v)],
                            name, lambda v: reader.made_by_deeviz(doc, v))
    view = view or (named(name) or [None])[0]
    if view is None or view.IsPerspective != perspective:
        view = (named(SEND_VIEW) or [None])[0]

    # the distance the view's lens is measured at, read before anything changes
    distance = 0.1
    if perspective and view is not None and view.IsPerspective:
        lens_now = reader.read_lens(doc, view)
        if lens_now:
            crop = view.CropBox
            distance = (crop.Max.X - crop.Min.X) / 2.0 / lens_now["x"]

    eye, forward, up = camera_vectors(data["cam"])
    transaction = Transaction(doc, "DeeViz: send view")
    transaction.Start()
    try:
        if view is None:
            make = View3D.CreatePerspective if perspective else View3D.CreateIsometric
            view = make(doc, _send_type(doc).Id)
            view.Name = _free_name(doc, SEND_VIEW)
        elif view.IsPerspective != perspective:
            if perspective:
                view.ToggleToPerspective()
            else:
                view.ToggleToIsometric()
        view.SetOrientation(ViewOrientation3D(_xyz([eye[i] + origin[i] for i in range(3)]),
                                              XYZ(*up), XYZ(*forward)))
        if view.IsSectionBoxActive:
            view.IsSectionBoxActive = False
        if view.IsTemporaryHideIsolateActive():
            view.DisableTemporaryViewMode(TemporaryViewMode.TemporaryHideIsolate)
        doc.Regenerate()
        hidden, partial = hidden_elements(doc, view, data)
        if data.get("box"):
            axes, zero, low, high = section_of(data["box"], origin)
            turn = Transform.Identity
            turn.Origin = XYZ(*zero)
            turn.BasisX, turn.BasisY, turn.BasisZ = [XYZ(*a) for a in axes]
            box = BoundingBoxXYZ()
            box.Transform = turn
            box.Min, box.Max = XYZ(*low), XYZ(*high)
            view.SetSectionBox(box)
        if perspective and data.get("lens"):
            crop = view.CropBox
            (x0, y0), (x1, y1) = crop_of(data["lens"], distance)
            new = BoundingBoxXYZ()
            new.Transform = crop.Transform
            new.Min, new.Max = XYZ(x0, y0, crop.Min.Z), XYZ(x1, y1, crop.Max.Z)
            view.CropBox = new
        if hidden:
            # temporary: nothing of it is saved with the model
            view.HideElementsTemporary(List[ElementId](hidden))
        if str(transaction.Commit()) != "Committed":
            raise ValueError("Revit did not accept the change.")
    except Exception:
        if transaction.HasStarted() and not transaction.HasEnded():
            transaction.RollBack()
        raise

    uidoc.ActiveView = view
    uidoc.RefreshActiveView()
    for tab in uidoc.GetOpenUIViews():
        if tab.ViewId == view.Id:
            if perspective:
                tab.ZoomToFit()
            elif data.get("frame"):
                low, high = zoom_corners(data["frame"], forward, up, origin)
                tab.ZoomAndCenterRectangle(XYZ(*low), XYZ(*high))
    shown = core.to_text(core.element_name(view))
    return {"view": shown, "own": shown.startswith(SEND_VIEW), "partial": partial}


def describe_result(result):
    """What happened, in a sentence."""
    parts = [u"{0} {1}".format(result[key], word) for key, word in
             (("created", "view(s) created"), ("updated", "updated"), ("removed", "view(s) removed"),
              ("pictures", "picture view(s) written"))
             if result.get(key)]
    text = u", ".join(parts) or u"Revit already had everything"
    if result["failed"]:
        text += u". {0} could not be written: {1}".format(len(result["failed"]), result["failed"][0])
    if result.get("unpictured"):
        why = [w for w in result.get("warnings") or [] if u" - picture: " in w]
        text += u". {0} picture(s) could not be placed{1}".format(
            len(result["unpictured"]), u": " + why[0].split(u" - picture: ", 1)[1] if why else u"")
    return text
