# -*- coding: utf-8 -*-
"""
dee_viz_revit
DeeViz issues and comments, written into the Revit model.

Each one becomes a 3D view of the type "3Dee View": turned the way the
issue was seen, section-boxed around what it is about, those elements
coloured, the orientation locked and the text written in the view. The
item itself is kept on the view in extensible storage, so the next DeeViz
reads it back - from this PC or any other that has the model.

Nothing is written unless somebody presses Update Revit (or imports a
file). Views are never deleted: an item deleted in DeeViz has its view
renamed "... - Deleted".

Items arrive in metres in the model's own coordinates:
    {id, kind: "issue"|"comment", n, title, desc, status, priority, who,
     due, by, at, mod, on, replies: [{by, at, text}], p, cam, box, els,
     sec, img, done, deleted}
"""
import json
import math

FOOT = 0.3048
VIEW_TYPE = u"3Dee View"
SCHEMA_GUID = "4b1f6a0e-93c2-4d7a-9a1e-5c3b7e0f2a61"
SCHEMA_NAME = "DeeVizItem"
SCHEMA_FIELD = "json"
HOST = u"Host model"
NOTE_KEY = "_note"             # which text note in the view is DeeViz's own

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


def kept(item):
    """What is stored on the view: the item, without an oversized picture."""
    out = dict(item)
    if len(out.get("img") or u"") > _MAX_IMAGE:
        out.pop("img")
    return out


def bare(item):
    """A stored item without what only the Revit side keeps with it."""
    return dict((k, v) for k, v in item.items() if k != NOTE_KEY)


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


def _stored_views(doc):
    """[(view, item)] for every view DeeViz has written."""
    from System import String
    from Autodesk.Revit.DB import FilteredElementCollector, View3D
    schema = _schema(make=False)
    if schema is None:
        return []
    field = schema.GetField(SCHEMA_FIELD)
    out = []
    for view in FilteredElementCollector(doc).OfClass(View3D):
        try:
            entity = view.GetEntity(schema)
            if entity is None or not entity.IsValid():
                continue
            item = json.loads(entity.Get[String](field))
        except Exception:
            item = None
        if item is not None and valid_item(item):
            out.append((view, item))
    return out


def read_items(doc):
    """The issues and comments kept in the model, newest copy of each."""
    newest = {}
    try:
        for _view, item in _stored_views(doc):
            have = newest.get(item["id"])
            if have is None or (item.get("mod") or u"") > (have.get("mod") or u""):
                newest[item["id"]] = item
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


def _view_type(doc):
    """The "3Dee View" 3D view type, made on first use."""
    from Autodesk.Revit.DB import Element, FilteredElementCollector, ViewFamily, ViewFamilyType
    first = None
    for vft in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if vft.ViewFamily != ViewFamily.ThreeDimensional:
            continue
        if Element.Name.GetValue(vft) == VIEW_TYPE:
            return vft
        first = first or vft
    if first is None:
        raise ValueError("This model has no 3D view type to copy.")
    return first.Duplicate(VIEW_TYPE)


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


def _set_data(view, item, note=None):
    from System import String
    from Autodesk.Revit.DB import BuiltInParameter
    from Autodesk.Revit.DB.ExtensibleStorage import Entity
    schema = _schema()
    entity = Entity(schema)
    stored = kept(item)
    if note:
        stored[NOTE_KEY] = note
    entity.Set[String](schema.GetField(SCHEMA_FIELD), _dumps(stored))
    view.SetEntity(entity)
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

    created = view is None
    if created:
        view = View3D.CreateIsometric(doc, view_type.Id)
    else:
        attempt(u"unlock", view.Unlock)
    view.Name = _free_name(doc, view_name(item), view)
    note = [(old or {}).get(NOTE_KEY)]
    if not item.get("deleted"):
        attempt(u"view direction and section box", lambda: _orient(view, item))
        attempt(u"colour", lambda: _colour_elements(doc, view, item, old))
        attempt(u"lock", view.SaveOrientationAndLock)

        def write_text():
            note[0] = _write_note(doc, view, item, old)

        attempt(u"text", write_text)
    _set_data(view, item, note[0])
    return view, warnings


def apply_items(doc, items):
    """Writes the items into the model in one undoable step. Returns
    {created, updated, removed, failed: [text], warnings: [text],
     views: {item id: view id}}."""
    from Autodesk.Revit.DB import Transaction
    result = {"created": 0, "updated": 0, "removed": 0, "failed": [], "warnings": [], "views": {}}
    items = [i for i in items or [] if valid_item(i)]
    if not items:
        return result
    if doc.IsReadOnly:
        raise ValueError("The model is read-only at the moment.")
    have = {}
    for view, item in _stored_views(doc):
        have.setdefault(item["id"], (view, item))
    transaction = Transaction(doc, "DeeViz: issues and comments")
    transaction.Start()
    try:
        view_type = None
        for item in items:
            view, old = have.get(item["id"], (None, None))
            if item.get("deleted"):
                if view is None:
                    continue
                item = dict(old, deleted=True, mod=item.get("mod") or old.get("mod"))
            elif view is not None and kept(item) == bare(old):
                result["views"][item["id"]] = _number(view.Id)
                continue
            try:
                if view is None and view_type is None:
                    view_type = _view_type(doc)
                new_view, warnings = _write_one(doc, item, view, view_type, old)
            except Exception as err:
                result["failed"].append(u"{0}: {1}".format(view_name(item), err))
                new_view = None
            if new_view is None:
                continue
            result["warnings"] += [u"{0} - {1}".format(view_name(item), w) for w in warnings]
            result["views"][item["id"]] = _number(new_view.Id)
            key = "removed" if item.get("deleted") else "created" if view is None else "updated"
            result[key] += 1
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


def open_view(uidoc, item_id):
    """Shows the item's view in Revit. Returns its name."""
    for view, item in _stored_views(uidoc.Document):
        if item["id"] == item_id:
            from Autodesk.Revit.DB import Element
            uidoc.RequestViewChange(view)
            return Element.Name.GetValue(view)
    raise ValueError("That item is not in the model yet - press Update Revit first.")


def describe_result(result):
    """What happened, in a sentence."""
    parts = [u"{0} {1}".format(result[key], word) for key, word in
             (("created", "view(s) created"), ("updated", "updated"), ("removed", "marked deleted"))
             if result[key]]
    text = u", ".join(parts) or u"Revit already had everything"
    if result["failed"]:
        text += u". {0} could not be written: {1}".format(len(result["failed"]), result["failed"][0])
    return text
