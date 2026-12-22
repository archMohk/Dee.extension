# -*- coding: utf-8 -*-
"""
dee_viz_params
DeeViz's Parameter panel, the Revit side: which parameters a list asks for,
which of them the placed elements have and have filled, what the missing
values probably are, writing values back, and the views that show it.

The counting follows the "DM BIM Parameter Check" Dynamo graph, so that the
two agree: instance parameters are checked on every placed element of a
category (unplaced rooms and view templates are left out), type parameters
only on types that have something placed.

A check comes back as one compact dict (it crosses to the window as JSON):

    params  [[name, "I"|"T", municipality, data type]]
    cats    [{n, els: [[id, label, level, type index]], types: [[id, label, family]]}]
    pairs   [{p, c, s, v, b, g}]   p, c: index into params and cats
              s  one character per target (elements for "I", types for "T"):
                 "1" filled, "0" empty, "m" the parameter is not there
              v  per target the index into values, -1 if not filled
              g  {position: [value index, how index, confidence 1-3]}
    values, how   the shared strings
    skipped [[param index, category, why]]
    rooms   [[id, level, z, [[x, y, x, y, ...]]]]   metres, model coordinates

Only the Revit functions import the API, so the rest is tested without it.
"""
import datetime
import io
import json
import os
import re

FOOT = 0.3048
PRESET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deeviz_presets")
MODEL_KEY = "model"            # "every parameter added to this model"
FILLED, EMPTY, MISSING = "1", "0", "m"
STATES = ("filled", "empty", "missing")
COLOURS = {"filled": (10, 172, 35), "empty": (251, 179, 21), "missing": (220, 60, 61)}
VIEW_TYPE_3D = u"3Dee Parameter View"
VIEW_TYPE_PLAN = u"3Dee Parameter Plan"
MODES = {"status": STATES, "notfilled": ("empty", "missing"), "filled": ("filled",)}
MODE_NAMES = {"status": u"Status", "notfilled": u"Not filled", "filled": u"Filled"}
MAX_ROOMS = 6000

HOW_TYPE = u"Other instances of the same type have it"
HOW_ROOM = u"Rooms with the same name have it"
HOW_FAMILY = u"Other types of the same family have it"


def to_text(value):
    if value is None:
        return u""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return (u"%s" % value).strip()


def norm(text):
    """'Stairs | Landings' -> 'stairs|landings'."""
    text = re.sub(r"\s+", " ", to_text(text)).lower()
    return re.sub(r"\s*\|\s*", "|", text)


# ==========================================================================
# the lists of parameters
# ==========================================================================
def entry(name, dtype, kind, cats, muni):
    return {"name": name, "dtype": dtype, "kind": kind, "cats": cats, "muni": muni}


def rows_to_params(rows):
    """Excel rows (lists of cell texts) -> entries. The header row names the
    columns: Parameter Name, Type of Parameter, Instance/Type, Categories,
    Municipality."""
    header, name_col, kind_col, cat_col, muni_col, type_col = None, 0, 2, 3, None, None
    for i, row in enumerate(rows[:20]):
        lowered = [norm(cell) for cell in row]
        if "parameter name" in lowered:
            header, name_col = i, lowered.index("parameter name")
            for j, head in enumerate(lowered):
                if "instance" in head:
                    kind_col = j
                elif "categor" in head:
                    cat_col = j
                elif "municipal" in head:
                    muni_col = j
                elif "type of parameter" in head or head in ("data type", "parameter type"):
                    type_col = j
            break
    if header is None:
        raise ValueError("No 'Parameter Name' column was found in the first 20 rows.")

    out = []
    for row in rows[header + 1:]:
        def cell(k):
            return to_text(row[k]) if k is not None and k < len(row) else u""

        name = cell(name_col)
        if not name:
            continue
        cats = []
        for part in cell(cat_col).split(","):
            part = part.strip()
            if part and part.lower() != "none" and part not in cats:
                cats.append(part)
        muni = cell(muni_col).lower()
        muni = (u"Required" if muni.startswith("req")
                else u"Conditional" if muni.startswith("cond") else u"")
        kind = u"Type" if cell(kind_col).lower().startswith("type") else u"Instance"
        out.append(entry(name, cell(type_col), kind, cats, muni))
    if not out:
        raise ValueError("The list has a header but no parameters under it.")
    return out


def parse_xlsx(path):
    """A parameter list from an Excel file: the sheet 'Parameter List', or
    else the first one that has the header."""
    from xlsx_reader import read_xlsx_sheets
    sheets = read_xlsx_sheets(path)
    names = sorted(sheets, key=lambda n: norm(n) != "parameter list")
    problem = "The file has no sheets."
    for name in names:
        try:
            return rows_to_params(sheets[name])
        except ValueError as err:
            problem = str(err)
    raise ValueError(problem)


def rows_to_values(rows):
    """The filled-in sheet -> [[element id, parameter, value, element name,
    category]], only the rows with something under New Value."""
    for header, row in enumerate(rows[:20]):
        heads = [norm(cell) for cell in row]
        if "element id" in heads and "parameter name" in heads and "new value" in heads:
            break
    else:
        raise ValueError("Not a sheet to fill in: it needs the columns Element ID, "
                         "Parameter Name and New Value.")
    column = dict((head, j) for j, head in enumerate(heads))
    out = []
    for row in rows[header + 1:]:
        def cell(head):
            j = column.get(head)
            return to_text(row[j]) if j is not None and j < len(row) else u""

        value, number = cell("new value"), whole_number(cell("element id"))
        if value and number is not None:
            out.append([number, cell("parameter name"), typed_value(value, cell("data type")),
                        cell("element / type name"), cell("revit category")])
    return out


def whole_number(text):
    """An element id from its cell ('101' or '101.0'), or None."""
    try:
        return int(float(text))
    except (ValueError, OverflowError):
        return None


def typed_value(text, dtype):
    """What was typed, from how Excel saved it: TRUE becomes 1, and a decimal
    can come back with seventeen digits."""
    if text in (u"1", u"0") and re.match(r"(?i)^yes\s*/\s*no$", dtype):
        return u"Yes" if text == u"1" else u"No"
    if re.match(r"^-?\d+\.\d{10,}([Ee]-?\d+)?$", text):
        return u"%.12g" % float(text)
    return text


def parse_values(path):
    from xlsx_reader import read_xlsx_sheets
    problem = "The file has no sheets."
    for rows in read_xlsx_sheets(path).values():
        try:
            return rows_to_values(rows)
        except ValueError as err:
            problem = str(err)
    raise ValueError(problem)


def presets(folder=PRESET_DIR):
    """[{key, name, count}]: the built-in lists in their order, then the
    model's own parameters."""
    out = []
    if os.path.isdir(folder):
        for file_name in sorted(os.listdir(folder)):
            if file_name.lower().endswith(".json"):
                data = load_preset(file_name[:-5], folder)
                out.append({"key": file_name[:-5], "name": data["name"],
                            "count": len(data["params"])})
    out.append({"key": MODEL_KEY, "name": u"All added parameters", "count": 0})
    return out


def load_preset(key, folder=PRESET_DIR):
    if not re.match(r"^[A-Za-z0-9_\-]+$", key or ""):
        raise ValueError("Unknown parameter list.")
    with io.open(os.path.join(folder, key + ".json"), "r", encoding="utf-8") as source:
        data = json.loads(source.read())
    return {"key": key, "name": data["name"],
            "params": [entry(row[0], row[1], row[2], row[3], row[4]) for row in data["params"]]}


def clean_list(data):
    """A list sent by the window (one the user loaded from Excel)."""
    params = []
    for item in (data or {}).get("params") or []:
        name = to_text(item.get("name"))
        if name:
            params.append(entry(name, to_text(item.get("dtype")),
                                u"Type" if item.get("kind") == "Type" else u"Instance",
                                [to_text(c) for c in item.get("cats") or [] if to_text(c)],
                                to_text(item.get("muni"))))
    if not params:
        raise ValueError("The parameter list is empty.")
    return {"key": "custom", "name": to_text(data.get("name")) or u"My list", "params": params}


# ==========================================================================
# reading the model
# ==========================================================================
def _number(element_id):
    value = getattr(element_id, "Value", None)
    return int(element_id.IntegerValue if value is None else value)


def _element_id(number):
    from System import Int64
    from Autodesk.Revit.DB import ElementId
    try:
        return ElementId(Int64(number))       # Revit 2024+
    except Exception:
        return ElementId(number)


def _items(collection):
    """A Revit collection as a list, through its own iterator."""
    out = []
    if collection is None:
        return out
    it = collection.ForwardIterator()
    it.Reset()
    while it.MoveNext():
        out.append(it.Current)
    return out


def category_lookup(doc):
    """'walls' -> Category, 'stairs|landings' -> the sub-category."""
    lookup = {}
    for category in _items(doc.Settings.Categories):
        name = category.Name
        lookup.setdefault(norm(name), category)
        for sub in _items(category.SubCategories):
            lookup.setdefault(norm(name + u"|" + sub.Name), sub)
    return lookup


def read_bindings(doc):
    """{name: [(kind, set of category ids, category names, definition)]}."""
    result = {}
    it = doc.ParameterBindings.ForwardIterator()
    it.Reset()
    while it.MoveNext():
        definition, binding = it.Key, it.Current
        if definition is None or binding is None:
            continue
        kind = u"Type" if "Type" in binding.GetType().Name else u"Instance"
        cats = _items(binding.Categories)
        result.setdefault(definition.Name, []).append(
            (kind, set(_number(c.Id) for c in cats),
             [c.Name if c.Parent is None else u"%s|%s" % (c.Parent.Name, c.Name) for c in cats],
             definition))
    return result


def _spec_label(definition):
    try:
        from Autodesk.Revit.DB import LabelUtils
        return to_text(LabelUtils.GetLabelForSpec(definition.GetDataType()))
    except Exception:
        return u""


def model_params(bindings, spec_label=_spec_label):
    """Every project and shared parameter of the model as a list entry."""
    out = []
    for name in sorted(bindings, key=lambda n: n.lower()):
        for kind, _ids, names, definition in bindings[name]:
            out.append(entry(name, spec_label(definition), kind, sorted(names), u""))
    return out


def binding_status(bindings, name, kind, category_number):
    found = bindings.get(name)
    if not found:
        return u"Not a project or shared parameter (may be in the families)"
    for bound_kind, ids, _names, _definition in found:
        if bound_kind == kind and category_number in ids:
            return u"Bound as %s to this category" % bound_kind
    for bound_kind, ids, _names, _definition in found:
        if category_number in ids:
            return u"Bound as %s (expected %s)" % (bound_kind, kind)
    return u"Bound as %s, but not to this category" % found[0][0]


def placed_elements(doc, category):
    from Autodesk.Revit.DB import (ElementCategoryFilter, FilteredElementCollector,
                                   SpatialElement, View)
    out = []
    found = (FilteredElementCollector(doc).WherePasses(ElementCategoryFilter(category.Id))
             .WhereElementIsNotElementType().ToElements())
    for element in found:
        if isinstance(element, SpatialElement) and element.Location is None:
            continue                          # unplaced room, space or area
        if isinstance(element, View) and element.IsTemplate:
            continue
        out.append(element)
    return out


def _has_value(parameter):
    if not parameter.HasValue:
        return False
    storage = str(parameter.StorageType)
    if storage == "String":
        text = parameter.AsString()
        return text is not None and text.strip() != u""
    if storage == "ElementId":
        return _number(parameter.AsElementId()) != -1
    return True


def _value_text(parameter):
    text = None
    if str(parameter.StorageType) == "String":
        text = parameter.AsString()
    else:
        text = parameter.AsValueString()
        if not text:
            storage = str(parameter.StorageType)
            if storage == "Integer":
                text = parameter.AsInteger()
            elif storage == "Double":
                text = parameter.AsDouble()
            else:
                text = _number(parameter.AsElementId())
    return to_text(text)


def read_value(element, name):
    """(the parameter is there, its value as text or None)."""
    found = element.GetParameters(name)
    if found is None or found.Count == 0:
        return False, None
    for parameter in found:
        if _has_value(parameter):
            return True, _value_text(parameter)
    return True, None


class _Strings(object):
    def __init__(self):
        self.items, self._index = [], {}

    def add(self, text):
        number = self._index.get(text)
        if number is None:
            number = self._index[text] = len(self.items)
            self.items.append(text)
        return number


def _bip_text(element, name):
    """The value of a built-in parameter, by the name of its enum member."""
    try:
        from Autodesk.Revit.DB import BuiltInParameter
        parameter = element.get_Parameter(getattr(BuiltInParameter, name))
        if parameter is None or not parameter.HasValue:
            return u""
        return _value_text(parameter)
    except Exception:
        return u""


def element_name(element):
    if element is None:
        return u""
    try:
        return to_text(element.Name)
    except Exception:
        pass
    try:
        from Autodesk.Revit.DB import Element
        return to_text(Element.Name.GetValue(element))
    except Exception:
        return u""


class _Category(object):
    """The placed elements of one category and their types, read once."""

    def __init__(self, doc, category, label):
        self.label = label
        self.objects = placed_elements(doc, category)
        self.spatial = norm(label) in ("rooms", "spaces", "areas")
        self.types, self.type_objects, self.samples, self.rows = [], [], [], []
        seen, levels = {}, {}
        for element in self.objects:
            index, type_name = -1, u""
            type_id = element.GetTypeId()
            number = _number(type_id)
            if number != -1:
                index = seen.get(number)
                if index is None:
                    element_type = doc.GetElement(type_id)
                    if element_type is None:
                        index = -1
                    else:
                        index = seen[number] = len(self.types)
                        family = _bip_text(element_type, "ALL_MODEL_FAMILY_NAME")
                        name = (_bip_text(element_type, "ALL_MODEL_TYPE_NAME")
                                or element_name(element_type))
                        self.types.append([number, u"%s : %s" % (family, name) if family else name,
                                           family])
                        self.type_objects.append(element_type)
                        self.samples.append(element)
                if index >= 0:
                    type_name = self.types[index][1]
            self.rows.append([_number(element.Id), self._label(element, type_name),
                              self._level(doc, element, levels), index])

    def _label(self, element, type_name):
        if self.spatial:
            number = _bip_text(element, "ROOM_NUMBER")
            name = _bip_text(element, "ROOM_NAME")
            if number or name:
                return u"%s - %s" % (number, name) if number and name else (number or name)
        return type_name or element_name(element)

    def _level(self, doc, element, levels):
        try:
            number = _number(element.LevelId)
        except Exception:
            number = -1
        if number == -1:
            return u""
        if number not in levels:
            levels[number] = element_name(doc.GetElement(element.LevelId))
        return levels[number]

    def data(self):
        return {"n": self.label, "els": self.rows, "types": self.types}


def check(doc, preset, progress=None):
    """Runs one list over the model. preset: {key, name, params}; for the
    model's own parameters, key is MODEL_KEY and params may be empty."""
    bindings = read_bindings(doc)
    params = preset.get("params") or []
    if preset.get("key") == MODEL_KEY:
        params = model_params(bindings)
    if not params:
        raise ValueError("This model has no project or shared parameters to check.")
    lookup = category_lookup(doc)
    values, how = _Strings(), _Strings()
    out_params, cats, found, pairs, skipped = [], [], {}, [], []
    for done, item in enumerate(params):
        if progress:
            progress(done, len(params))
        name, kind = item["name"], item["kind"]
        number = len(out_params)
        out_params.append([name, "T" if kind == "Type" else "I", item.get("muni") or u"",
                           item.get("dtype") or u""])
        if not item["cats"]:
            skipped.append([number, u"", u"No category in the list"])
        for label in item["cats"]:
            key = norm(label)
            category = lookup.get(key)
            if category is None:
                skipped.append([number, label, u"Category not in this Revit version"])
                continue
            if key not in found:
                read = _Category(doc, category, label)
                found[key] = [read, None]
                if read.rows:
                    found[key][1] = len(cats)
                    cats.append(read)
            read, index = found[key]
            if index is None:
                skipped.append([number, label, u"Nothing placed in the model"])
                continue
            targets = read.type_objects if kind == "Type" else read.objects
            if not targets:
                skipped.append([number, label, u"This category has no types"])
                continue
            pairs.append(_check_pair(doc, number, index, name, kind, item.get("dtype"),
                                     targets, read, values, how,
                                     binding_status(bindings, name, kind, _number(category.Id))))
    result = {"key": preset.get("key"), "name": preset.get("name"),
              "model": to_text(doc.Title),
              "at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
              "params": out_params, "cats": [c.data() for c in cats], "pairs": pairs,
              "values": values.items, "how": how.items, "skipped": skipped,
              "rooms": read_rooms(doc, cats)}
    predict(result)
    return result


def _check_pair(doc, number, index, name, kind, dtype, targets, read, values, how, bound):
    states, at = [], []
    rule = RULES.get(name.lower().replace(u" ", u""))
    guesses = {}
    for position, target in enumerate(targets):
        there, text = read_value(target, name)
        if not there:
            states.append(MISSING)
        elif text is None:
            states.append(EMPTY)
        else:
            states.append(FILLED)
        at.append(-1 if text is None else values.add(text))
        if text is None and rule is not None:
            sample = read.samples[position] if kind == "Type" else target
            guess = _derive(rule, doc, sample, target, dtype)
            if guess:
                guesses[str(position)] = [values.add(guess[0]), how.add(guess[1]), guess[2]]
    text = "".join(states)
    pair = {"p": number, "c": index, "s": text, "b": bound,
            "v": at if FILLED in text else None}
    if guesses:
        pair["g"] = guesses
    return pair


def read_rooms(doc, cats):
    """The outlines of the checked rooms, so that the window can colour them:
    they have no solid to show in 3D."""
    out = []
    for read in cats:
        if norm(read.label) != "rooms":
            continue
        try:
            from Autodesk.Revit.DB import SpatialElementBoundaryOptions
            options = SpatialElementBoundaryOptions()
        except Exception:
            return out
        for room, row in zip(read.objects, read.rows):
            if len(out) >= MAX_ROOMS:
                break
            loops = []
            try:
                z = room.Level.ProjectElevation * FOOT
                for loop in room.GetBoundarySegments(options):
                    flat = []
                    for segment in loop:
                        points = segment.GetCurve().Tessellate()
                        for i in range(points.Count - 1):
                            flat.extend([round(points[i].X * FOOT, 2), round(points[i].Y * FOOT, 2)])
                    if len(flat) >= 6:
                        loops.append(flat)
            except Exception:
                loops = []
            if loops:
                out.append([row[0], row[2], round(z, 2), loops])
    return out


# ==========================================================================
# what a missing value probably is
# ==========================================================================
def _derive(rule, doc, element, target, dtype):
    """A rule's (value, why, confidence), or None. A rule that cannot read an
    element simply has no answer for it."""
    try:
        guess = rule(doc, element, target)
    except Exception:
        guess = None
    if not guess or not to_text(guess[0]):
        return None
    value = to_text(guess[0])
    if (dtype or u"").lower() in ("number", "integer"):
        found = re.match(r"^\s*(-?\d+(?:\.\d+)?)", value.replace(u",", u""))
        if not found:
            return None
        value = found.group(1)
    return value, guess[1], guess[2]


def _yes(flag):
    return u"Yes" if flag else u"No"


def _type_of(doc, element):
    type_id = element.GetTypeId()
    return None if _number(type_id) == -1 else doc.GetElement(type_id)


def _category_key(element):
    return norm(element.Category.Name) if element.Category is not None else u""


def rule_external(doc, element, _target):
    host = getattr(element, "Host", None)
    wall = host if _category_key(element) in ("doors", "windows") else element
    if wall is None:
        return None
    wall_type = getattr(wall, "WallType", None)
    if wall_type is None:
        return None
    outside = str(wall_type.Function) == "Exterior"
    if wall is element:
        return _yes(outside), u"Wall type function is %s" % wall_type.Function, 3
    return _yes(outside), u"Its host wall's function is %s" % wall_type.Function, 2


def rule_load_bearing(_doc, element, _target):
    key = _category_key(element)
    if key in ("structural columns", "structural framing"):
        return u"Yes", u"It is a structural member", 2
    name = {"walls": "WALL_STRUCTURAL_SIGNIFICANT", "floors": "FLOOR_PARAM_IS_STRUCTURAL"}.get(key)
    text = _bip_text(element, name) if name else u""
    if not text:
        return None
    return _yes(text.lower() in ("yes", "1")), u"The element's Structural setting", 3


def rule_fire_rating(doc, element, target):
    for source in (_type_of(doc, element), target):
        if source is None:
            continue
        for name in ("FIRE_RATING", "DOOR_FIRE_RATING"):
            text = _bip_text(source, name)
            if text:
                return text, u"The type's Fire Rating is '%s'" % text, 2
    return None


def rule_material(doc, element, _target):
    ids = element.GetMaterialIds(False)
    best, volume = None, 0.0
    for material_id in ids:
        size = element.GetMaterialVolume(material_id)
        if best is None or size > volume:
            best, volume = material_id, size
    if best is None:
        return None
    return element_name(doc.GetElement(best)), u"Its largest material", 2


def _type_label(doc, element):
    element_type = _type_of(doc, element)
    return None if element_type is None else element_name(element_type)


def rule_object_type(doc, element, _target):
    name = _type_label(doc, element)
    return (name, u"Taken from the type name", 2) if name else None


def rule_object_override(doc, element, _target):
    name = _type_label(doc, element)
    return (name, u"Assumed to be the type name", 1) if name else None


def rule_u_value(doc, element, _target):
    element_type = _type_of(doc, element)
    text = _bip_text(element_type, "ANALYTICAL_HEAT_TRANSFER_COEFFICIENT") if element_type else u""
    return (text, u"The type's analytical U value", 2) if text else None


def rule_span(_doc, element, _target):
    text = _bip_text(element, "CURVE_ELEM_LENGTH")
    return (text, u"The element's length", 2) if text else None


def _door_width(doc, element):
    for source in (element, _type_of(doc, element)):
        if source is not None:
            for name in ("DOOR_WIDTH", "FAMILY_WIDTH_PARAM"):
                parameter = source.get_Parameter(_bip(name))
                if parameter is not None and parameter.HasValue and parameter.AsDouble() > 0:
                    return parameter.AsDouble(), _value_text(parameter)
    return None


def _bip(name):
    from Autodesk.Revit.DB import BuiltInParameter
    return getattr(BuiltInParameter, name)


def rule_clear_width(doc, element, _target):
    if _category_key(element) != "doors":
        return None
    width = _door_width(doc, element)
    return (width[1], u"Door width; the clear width is a little less", 1) if width else None


def rule_accessible(doc, element, _target):
    if _category_key(element) != "doors":
        return None
    width = _door_width(doc, element)
    if not width:
        return None
    return _yes(width[0] * FOOT >= 0.9), u"Assumed from a door width of 900 mm or more", 1


def rule_status(_doc, element, _target):
    phase = _bip_text(element, "PHASE_CREATED").lower()
    if "exist" in phase:
        return u"Existing", u"Its phase created", 2
    if "new" in phase:
        return u"New", u"Its phase created", 2
    return None


def rule_room_area(_doc, element, _target):
    text = _bip_text(element, "ROOM_AREA")
    return (text, u"Assumed to be the room's area", 1) if text else None


def rule_room_name(_doc, element, _target):
    text = _bip_text(element, "ROOM_NAME")
    return (text, u"Assumed from the room's name", 1) if text else None


def rule_address(doc, _element, _target):
    text = to_text(doc.ProjectInformation.Address)
    return (text, u"The project's address", 3) if text else None


def rule_storeys(doc, _element, _target):
    from Autodesk.Revit.DB import FilteredElementCollector, Level
    count = 0
    for level in FilteredElementCollector(doc).OfClass(Level):
        if level.ProjectElevation >= -0.01 and _bip_text(level, "LEVEL_IS_BUILDING_STORY") in (u"Yes", u"1"):
            count += 1
    return (count, u"Building storey levels at or above zero", 1) if count else None


RULES = {
    u"isexternal": rule_external, u"loadbearing": rule_load_bearing,
    u"firerating": rule_fire_rating, u"ifcmaterial": rule_material,
    u"ifcobjecttype": rule_object_type, u"objecttypeoverride": rule_object_override,
    u"thermaltransmittance": rule_u_value, u"span": rule_span,
    u"clearwidth": rule_clear_width, u"doorclearwidth": rule_clear_width,
    u"handicapaccessible": rule_accessible, u"status": rule_status,
    u"generalarea": rule_room_area, u"grossareaplanned": rule_room_area,
    u"spaceusagedescription": rule_room_name, u"roomtype": rule_room_name,
    u"buildingaddress": rule_address, u"numberofstoreys": rule_storeys,
}


def is_identifier(name):
    """Numbers and marks that are each element's own: never copied."""
    low = name.lower().strip()
    if low.startswith("classification"):
        return False
    return bool(re.search(r"(number|num|\bno|id|index|address|date)$", low)
                or re.search(r"(Id|ID|No)$", name))


def predict(result):
    """Adds to each pair what its unfilled targets have in common with filled
    ones: the same type, a room of the same name, or a type of the same
    family. A surer guess already there (read from the element) is kept."""
    hows = result["how"]

    def how_index(text):
        if text not in hows:
            hows.append(text)
        return hows.index(text)

    for pair in result["pairs"]:
        name, kind, _muni, dtype = result["params"][pair["p"]]
        states, at = pair["s"], pair["v"]
        measure = (dtype or u"").lower()
        if at is None or is_identifier(name) or measure in ("area", "volume"):
            continue
        category = result["cats"][pair["c"]]
        room = norm(category["n"]) == "rooms"
        if kind == "T":
            keys = [t[2] or None for t in category["types"]]
            text = HOW_FAMILY
        else:
            keys = []
            for row in category["els"]:
                if row[3] >= 0:
                    keys.append(row[3])
                elif room:
                    keys.append(row[1].split(u" - ", 1)[-1].strip().lower() or None)
                else:
                    keys.append(None)
            text = HOW_ROOM if room else HOW_TYPE
        if text != HOW_TYPE and measure in ("length", "angle"):
            continue                       # sizes differ between types and rooms
        counts = {}
        for position, state in enumerate(states):
            if state == FILLED and keys[position] is not None:
                group = counts.setdefault(keys[position], {})
                group[at[position]] = group.get(at[position], 0) + 1
        if not counts:
            continue
        guesses = pair.get("g") or {}
        for position, state in enumerate(states):
            group = counts.get(keys[position]) if state != FILLED else None
            if not group:
                continue
            value, number = max(group.items(), key=lambda kv: kv[1])
            total = sum(group.values())
            share = float(number) / total
            if share == 1:
                sure = (3 if total >= 2 else 2) if text == HOW_TYPE else 2
            elif share >= 0.7:
                sure = 2 if text == HOW_TYPE else 1
            else:
                continue
            have = guesses.get(str(position))
            if have is None or have[2] < sure:
                guesses[str(position)] = [value, how_index(text), sure]
        if guesses:
            pair["g"] = guesses


# ==========================================================================
# writing back
# ==========================================================================
_YES = ("yes", "true", "1", "y")
_NO = ("no", "false", "0", "n")


def number_of(text):
    """The number at the start of a text, or None."""
    found = re.match(r"^\s*(-?\d+(?:\.\d+)?)", to_text(text).replace(u",", u""))
    return None if not found else float(found.group(1))


def set_value(parameter, value, find_material=None, is_plain_number=None):
    """Writes a typed value as the parameter stores it. True if Revit took it."""
    text = to_text(value)
    storage = str(parameter.StorageType)
    if storage == "String":
        return bool(parameter.Set(text))
    if storage == "Integer":
        low = text.lower()
        if low in _YES:
            return bool(parameter.Set(1))
        if low in _NO:
            return bool(parameter.Set(0))
        number = number_of(text)
        if number is None or number != int(number):
            return False
        return bool(parameter.Set(int(number)))
    if storage == "Double":
        if parameter.SetValueString(text):
            return True
        number = number_of(text)
        plain = is_plain_number or _is_plain_number
        return number is not None and plain(parameter) and bool(parameter.Set(number))
    material = find_material(text) if find_material else None
    return material is not None and bool(parameter.Set(material))


def _is_plain_number(parameter):
    """Only a unitless number may be written raw: Set() takes feet for a
    length and square feet for an area."""
    try:
        from Autodesk.Revit.DB import SpecTypeId
        return parameter.Definition.GetDataType() == SpecTypeId.Number
    except Exception:
        return False


def _locked_in_group(element, parameter):
    try:
        if _number(element.GroupId) == -1:
            return False
        return not parameter.Definition.VariesAcrossGroups
    except Exception:
        return False


def _material_finder(doc):
    names = {}

    def find(text):
        if not names:
            from Autodesk.Revit.DB import FilteredElementCollector, Material
            for material in FilteredElementCollector(doc).OfClass(Material):
                names[element_name(material).lower()] = material.Id
        return names.get(text.lower())

    return find


def write_values(doc, changes, find_element, find_material=None):
    """changes: [[element id, parameter name, value]]. Inside a transaction
    that is already open. Returns (done, failed)."""
    done, failed = [], []
    for number, name, value in changes:
        why = None
        try:
            element = find_element(number)
            if element is None:
                why = u"the element is not in the model any more"
            else:
                found = element.GetParameters(name)
                writable = [p for p in (found or []) if not p.IsReadOnly]
                if not writable:
                    why = (u"the element does not have this parameter" if not found
                           or found.Count == 0 else u"it is read only")
                elif _locked_in_group(element, writable[0]):
                    why = u"the element is in a group: edit the group, or let the value vary"
                elif not set_value(writable[0], value, find_material):
                    why = u"Revit could not read '%s' as a value of this parameter" % to_text(value)
        except Exception as err:
            why = to_text(err)
        if why is None:
            done.append([number, name])
        else:
            failed.append([number, name, why])
    return done, failed


def fill(doc, changes):
    from Autodesk.Revit.DB import Transaction
    if not changes:
        raise ValueError("There is nothing to fill.")
    transaction = Transaction(doc, "DeeViz - fill parameters")
    transaction.Start()
    try:
        done, failed = write_values(doc, changes,
                                    lambda n: doc.GetElement(_element_id(n)), _material_finder(doc))
        if done:
            if str(transaction.Commit()) != "Committed":
                raise ValueError("Revit did not keep the changes.")
        else:
            transaction.RollBack()
    except Exception:
        if transaction.HasStarted() and not transaction.HasEnded():
            transaction.RollBack()
        raise
    text = u"%d value(s) filled" % len(done)
    if failed:
        text += u", %d could not be: %s" % (len(failed), failed[0][2])
    return {"done": done, "failed": failed[:200], "failures": len(failed), "text": text}


# ==========================================================================
# adding a parameter the model does not have
# ==========================================================================
def spec_path(dtype):
    """The SpecTypeId member for a list's data type, as a dotted path."""
    return {u"yes/no": "Boolean.YesNo", u"number": "Number", u"integer": "Int.Integer",
            u"length": "Length", u"area": "Area", u"volume": "Volume", u"angle": "Angle",
            u"multiline text": "String.MultilineText", u"url": "String.Url",
            u"mass density": "MassDensity"}.get(norm(dtype), "String.Text")


def documents_folder():
    """The user's Documents, wherever Windows has put it (OneDrive included)."""
    try:
        from System import Environment
        return Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments)
    except ImportError:
        return os.path.join(os.path.expanduser("~"), "Documents")


def shared_parameter_file(app, doc):
    """(DefinitionFile or None, what happened). Revit's own shared parameter
    file when one is set; with none set, one kept in Documents (next to a
    cloud model there is only the Temp folder, which Windows empties)."""
    import dee_shared_param_service
    current = app.SharedParametersFilename
    if current and not os.path.isfile(current):
        return None, u"Revit's shared parameter file cannot be found: %s" % current
    if not current:
        folder = documents_folder()
        if folder and os.path.isdir(folder):
            path = os.path.join(folder, "DeeViz_SharedParameters.txt")
            if not os.path.exists(path):
                with open(path, "w") as target:
                    target.write("")
            app.SharedParametersFilename = path
    return dee_shared_param_service._ensure_shared_param_file(app, doc)


def add_parameter(doc, name, dtype, kind, category_names):
    """Binds the parameter to the categories: an existing one is extended, a
    new one is taken from the shared parameter file, or made in it first.
    Returns (ok, detail, the category names that now have it)."""
    from Autodesk.Revit.DB import (ExternalDefinitionCreationOptions, GroupTypeId,
                                   SpecTypeId, Transaction)
    if not isinstance(category_names, (list, tuple)) and not hasattr(category_names, "Count"):
        category_names = [category_names]
    lookup = category_lookup(doc)
    wanted, categories, refused = [], [], []
    for category_name in category_names:
        category = lookup.get(norm(category_name))
        if category is None or not category.AllowsBoundParameters:
            refused.append(to_text(category_name))
        else:
            wanted.append(category_name)
            categories.append(category)
    if not categories:
        return False, u"Revit does not allow a parameter on %s" % u", ".join(refused), []
    app = doc.Application
    label = u", ".join(category.Name for category in categories)

    bindings = read_bindings(doc)
    if name in bindings:
        import dee_param_service
        import dee_shared_param_service
        bound_kind = bindings[name][0][0]
        if bound_kind != kind:
            return False, u"'%s' is already in the model as a %s parameter; the list asks for %s" % (
                name, bound_kind, kind), []
        definition, binding = dee_param_service._find_binding(doc, name)
        try:                                   # leave it in the group it is in
            where = definition.GetGroupTypeId()
        except Exception:
            where = None
        transaction = Transaction(doc, "DeeViz - add parameter")
        transaction.Start()
        ok, detail = dee_shared_param_service.extend_binding_categories(
            doc, definition, binding, categories, where)
        if ok:
            transaction.Commit()
        else:
            transaction.RollBack()
        return ok, u"'%s': %s" % (name, to_text(detail)), wanted if ok else []

    definition_file, detail = shared_parameter_file(app, doc)
    if definition_file is None:
        return False, detail, []
    definition = None
    for group in definition_file.Groups:            # the company's own, if it has one
        for candidate in group.Definitions:
            if definition is None and candidate.Name == name:
                definition = candidate
    if definition is None:
        group = None
        for existing in definition_file.Groups:
            if existing.Name == u"DeeViz DM BIM":
                group = existing
        if group is None:
            group = definition_file.Groups.Create(u"DeeViz DM BIM")
        spec = SpecTypeId
        for part in spec_path(dtype).split("."):
            spec = getattr(spec, part)
        definition = group.Definitions.Create(ExternalDefinitionCreationOptions(name, spec))

    transaction = Transaction(doc, "DeeViz - add parameter")
    transaction.Start()
    try:
        category_set = app.Create.NewCategorySet()
        for category in categories:
            category_set.Insert(category)
        binding = (app.Create.NewTypeBinding(category_set) if kind == u"Type"
                   else app.Create.NewInstanceBinding(category_set))
        where = getattr(GroupTypeId, "Ifc", GroupTypeId.Data)
        if not doc.ParameterBindings.Insert(definition, binding, where):
            transaction.RollBack()
            return False, u"Revit refused to add '%s'" % name, []
        transaction.Commit()
    except Exception as err:
        if transaction.HasStarted() and not transaction.HasEnded():
            transaction.RollBack()
        return False, to_text(err), []
    return True, u"'%s' added to %s as a %s parameter" % (name, label, kind), wanted


def add_parameters(doc, items):
    """[{name, dtype, binding, categories}] as one step to undo. Returns
    {done: [{name, categories}], failed: [[name, why]], text}."""
    from Autodesk.Revit.DB import TransactionGroup
    if not items:
        raise ValueError("There is nothing to add.")
    group = TransactionGroup(doc, "DeeViz - add parameters")
    group.Start()
    done, failed = [], []
    try:
        for item in items:
            name = item.get("name")
            try:
                ok, detail, added = add_parameter(doc, name, item.get("dtype"),
                                                  item.get("binding"), item.get("categories"))
            except Exception as err:
                ok, detail, added = False, to_text(err), []
            if ok:
                done.append({"name": name, "categories": list(added)})
            else:
                failed.append([name, detail])
        if done:
            group.Assimilate()
        else:
            group.RollBack()
    except Exception:
        if group.HasStarted() and not group.HasEnded():
            group.RollBack()
        raise
    text = u"%d parameter(s) added" % len(done)
    if failed:
        text += u", %d could not be: %s" % (len(failed), failed[0][1])
    return {"done": done, "failed": failed, "text": text}


# ==========================================================================
# Revit views and selection
# ==========================================================================
def view_title(request, plan_level=None):
    from dee_viz_revit import clean_name
    mode = MODE_NAMES.get(request.get("mode"), u"Status")
    head = u"3Dee Rooms - %s" % plan_level if plan_level else u"3Dee Params"
    return clean_name(u"%s - %s - %s" % (head, request.get("title") or u"All", mode))


def wanted_ids(request, key="groups"):
    """{element id: state} of what the mode shows, worst state winning."""
    shown = MODES.get(request.get("mode"), STATES)
    groups = request.get(key) or {}
    out = {}
    for state in STATES:                       # filled, then empty, then missing
        if state in shown:
            for number in groups.get(state) or []:
                out[int(number)] = state
    return out


def _view_type(doc, family, name):
    from Autodesk.Revit.DB import Element, FilteredElementCollector, ViewFamilyType
    first = None
    for kind in FilteredElementCollector(doc).OfClass(ViewFamilyType):
        if str(kind.ViewFamily) != family:
            continue
        if Element.Name.GetValue(kind) == name:
            return kind
        first = first or kind
    if first is None:
        raise ValueError("This model has no %s view type to copy." % family)
    return first.Duplicate(name)


def _existing_view(doc, cls, name, type_name):
    from Autodesk.Revit.DB import Element, FilteredElementCollector
    for view in FilteredElementCollector(doc).OfClass(cls):
        if not view.IsTemplate and Element.Name.GetValue(view) == name:
            kind = doc.GetElement(view.GetTypeId())
            if kind is not None and Element.Name.GetValue(kind) == type_name:
                return view
    return None


def _look(doc, colour):
    from Autodesk.Revit.DB import (Color, FillPatternElement, FilteredElementCollector,
                                   OverrideGraphicSettings)
    paint = Color(*colour)
    settings = OverrideGraphicSettings()
    settings.SetProjectionLineColor(paint)
    settings.SetCutLineColor(paint)
    for pattern in FilteredElementCollector(doc).OfClass(FillPatternElement):
        if pattern.GetFillPattern().IsSolidFill:
            settings.SetSurfaceForegroundPatternId(pattern.Id)
            settings.SetSurfaceForegroundPatternColor(paint)
            settings.SetCutForegroundPatternId(pattern.Id)
            settings.SetCutForegroundPatternColor(paint)
            break
    return settings


def _paint(doc, view, states):
    looks = dict((state, _look(doc, COLOURS[state])) for state in STATES)
    painted = 0
    for number, state in states.items():
        element_id = _element_id(number)
        if doc.GetElement(element_id) is not None:
            view.SetElementOverrides(element_id, looks[state])
            painted += 1
    return painted


def _make_3d(doc, request, states):
    """One 3D view: what the mode shows stays and is coloured, the rest of
    the model is hidden in it."""
    from System.Collections.Generic import List
    from Autodesk.Revit.DB import (CategoryType, DisplayStyle, ElementId, FilteredElementCollector,
                                   OverrideGraphicSettings, View3D)
    name = view_title(request)
    view = _existing_view(doc, View3D, name, VIEW_TYPE_3D)
    if view is None:
        kind = _view_type(doc, "ThreeDimensional", VIEW_TYPE_3D)
        view = View3D.CreateIsometric(doc, kind.Id)
        view.ViewTemplateId = ElementId.InvalidElementId
        view.Name = name
        view.DisplayStyle = DisplayStyle.ShadingWithEdges
    else:
        hidden = List[ElementId]()
        for element in FilteredElementCollector(doc).WhereElementIsNotElementType():
            if element.IsHidden(view):
                hidden.Add(element.Id)
        if hidden.Count:
            view.UnhideElements(hidden)
    doc.Regenerate()
    hide = List[ElementId]()
    for element in FilteredElementCollector(doc, view.Id).WhereElementIsNotElementType():
        category = element.Category
        if category is None or category.CategoryType != CategoryType.Model:
            continue
        view.SetElementOverrides(element.Id, OverrideGraphicSettings())
        if _number(element.Id) not in states and element.CanBeHidden(view):
            hide.Add(element.Id)
    if hide.Count:
        view.HideElements(hide)
    _paint(doc, view, states)
    return view


def _make_plans(doc, request, states):
    """A plan per level for rooms, which have nothing to show in 3D."""
    from Autodesk.Revit.DB import (BuiltInCategory, Category, ElementId, FilteredElementCollector,
                                   ViewPlan)
    by_level = {}
    for number, state in states.items():
        room = doc.GetElement(_element_id(number))
        if room is not None and _number(room.LevelId) != -1:
            by_level.setdefault(_number(room.LevelId), {})[number] = state
    plans = []
    for level_number, rooms in by_level.items():
        level = doc.GetElement(_element_id(level_number))
        name = view_title(request, element_name(level))
        view = _existing_view(doc, ViewPlan, name, VIEW_TYPE_PLAN)
        if view is None:
            kind = _view_type(doc, "FloorPlan", VIEW_TYPE_PLAN)
            view = ViewPlan.Create(doc, kind.Id, level.Id)
            view.ViewTemplateId = ElementId.InvalidElementId
            view.Name = name
        for member in (BuiltInCategory.OST_Rooms, BuiltInCategory.OST_RoomInteriorFill):
            category = Category.GetCategory(doc, member)
            if category is not None and view.CanCategoryBeHidden(category.Id):
                view.SetCategoryHidden(category.Id, False)
        _paint(doc, view, rooms)
        plans.append((level.ProjectElevation, view))
    return [view for _z, view in sorted(plans, key=lambda pair: pair[0])]


def make_views(doc, uidoc, request):
    """request: {title, mode, groups: {filled, empty, missing}, rooms: {...}}."""
    from Autodesk.Revit.DB import Transaction
    states, rooms = wanted_ids(request), wanted_ids(request, "rooms")
    if not states and not rooms:
        raise ValueError("There is nothing to show in a view.")
    transaction = Transaction(doc, "DeeViz - parameter views")
    transaction.Start()
    try:
        view = _make_3d(doc, request, states) if states else None
        plans = _make_plans(doc, request, rooms) if rooms else []
        if str(transaction.Commit()) != "Committed":
            raise ValueError("Revit did not keep the views.")
    except Exception:
        if transaction.HasStarted() and not transaction.HasEnded():
            transaction.RollBack()
        raise
    first = view or plans[0]
    if uidoc is not None:
        uidoc.RequestViewChange(first)
    made = ([u"3D view '%s'" % view_title(request)] if view else []) + (
        [u"%d room plan(s)" % len(plans)] if plans else [])
    return {"view": element_name(first), "text": u"Made " + u" and ".join(made)}


def select(uidoc, numbers):
    from System.Collections.Generic import List
    from Autodesk.Revit.DB import ElementId
    if uidoc is None:
        raise ValueError("Make this model the active one in Revit, then try again.")
    ids = List[ElementId]()
    for number in numbers or []:
        element_id = _element_id(int(number))
        if uidoc.Document.GetElement(element_id) is not None:
            ids.Add(element_id)
    uidoc.Selection.SetElementIds(ids)
    return {"text": u"%d element(s) selected in Revit" % ids.Count}
