# -*- coding: utf-8 -*-
"""
A two-storey stand-in Revit model for the Parameter panel's checks: walls,
doors, floors, columns, rooms and project information, with parameters that
are filled, empty or absent. No Revit and no project data.

Importing it puts a fake Autodesk.Revit.DB into sys.modules.
"""
import sys
import types

FOOT = 0.3048


class Id(object):
    def __init__(self, value):
        self.Value = int(value)

    def __eq__(self, other):
        return isinstance(other, Id) and other.Value == self.Value

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(self.Value)


class Iterator(object):
    def __init__(self, items):
        self.items, self.at = list(items), -1

    def Reset(self):
        self.at = -1

    def MoveNext(self):
        self.at += 1
        return self.at < len(self.items)

    @property
    def Current(self):
        return self.items[self.at]


class Coll(list):
    """A .NET collection: iterates, has Count, and a ForwardIterator."""
    @property
    def Count(self):
        return len(self)

    def ForwardIterator(self):
        return Iterator(self)


class Definition(object):
    VariesAcrossGroups = False

    def __init__(self, name, data_type="text"):
        self.Name, self.data_type = name, data_type

    def GetDataType(self):
        return self.data_type


class Parameter(object):
    def __init__(self, name, storage="String", value=None, read_only=False, unit=None):
        self.Definition = Definition(name, "number" if storage == "Double" and not unit else "length")
        self.StorageType, self.value, self.IsReadOnly, self.unit = storage, value, read_only, unit

    @property
    def HasValue(self):
        return self.value is not None

    def AsString(self):
        return self.value if self.StorageType == "String" else None

    def AsInteger(self):
        return self.value

    def AsDouble(self):
        return self.value

    def AsElementId(self):
        return Id(-1 if self.value is None else self.value)

    def AsValueString(self):
        if self.value is None or self.StorageType == "String":
            return None
        if self.StorageType == "Integer" and self.value in (0, 1):
            return "Yes" if self.value else "No"
        if self.StorageType == "Double":
            return "%g%s" % (self.value, " " + self.unit if self.unit else "")
        return None

    def Set(self, value):
        self.value = value.Value if isinstance(value, Id) else value
        return True

    def SetValueString(self, text):
        try:
            number = float(text.split()[0])
        except (ValueError, IndexError):
            return False
        if not self.unit:
            return False
        self.value = number
        return True


class Category(object):
    AllowsBoundParameters = True

    def __init__(self, number, name, parent=None):
        self.Id, self.Name, self.Parent = Id(number), name, parent
        self.SubCategories = Coll()


class Element(object):
    Location = True
    GroupId = Id(-1)

    def __init__(self, number, name, category=None, type_id=-1, level=None, params=(), builtins=None):
        self.Id, self.Name, self.Category = Id(number), name, category
        self.type_id, self.level = type_id, level
        self.params = dict((p.Definition.Name, p) for p in params)
        self.builtins = builtins or {}

    def GetTypeId(self):
        return Id(self.type_id)

    @property
    def LevelId(self):
        return Id(-1) if self.level is None else self.level.Id

    def GetParameters(self, name):
        return Coll([self.params[name]] if name in self.params else [])

    def get_Parameter(self, name):
        value = self.builtins.get(name)
        if value is None:
            return None
        if isinstance(value, Parameter):
            return value
        return Parameter(name, "String", value)

    def GetMaterialIds(self, _paint):
        return Coll(self.builtins.get("materials", []))

    def GetMaterialVolume(self, material_id):
        return float(material_id.Value)


class SpatialElement(Element):
    loop = None
    Level = None

    def GetBoundarySegments(self, _options):
        points = [Point(x / FOOT, y / FOOT) for x, y in self.loop]

        class Segment(object):
            def __init__(self, a, b):
                self.ends = Coll([a, b])

            def GetCurve(self):
                ends = self.ends

                class Curve(object):
                    def Tessellate(self):
                        return ends

                return Curve()

        return [[Segment(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]]


class Point(object):
    def __init__(self, x, y):
        self.X, self.Y = x, y


class View(Element):
    IsTemplate = False


class Level(Element):
    def __init__(self, number, name, metres):
        Element.__init__(self, number, name, builtins={"LEVEL_IS_BUILDING_STORY": "Yes"})
        self.ProjectElevation = metres / FOOT


class Material(Element):
    pass


class Wall(Element):
    WallType = None


class WallType(Element):
    def __init__(self, number, name, function, category, params=()):
        Element.__init__(self, number, name, category, params=params, builtins={
            "ALL_MODEL_FAMILY_NAME": "Basic Wall", "ALL_MODEL_TYPE_NAME": name,
            "FIRE_RATING": "60 min" if function == "Exterior" else None})
        self.Function = function


class Binding(object):
    def __init__(self, kind, categories):
        self.kind, self.Categories = kind, Coll(categories)

    def GetType(self):
        kind = self.kind

        class Type(object):
            Name = kind + "Binding"

        return Type()


class BindingIterator(Iterator):
    @property
    def Key(self):
        return self.items[self.at][0]

    @property
    def Current(self):
        return self.items[self.at][1]


class Bindings(object):
    def __init__(self):
        self.items = []

    def ForwardIterator(self):
        return BindingIterator(self.items)


class Collector(object):
    def __init__(self, doc):
        self.doc, self.found = doc, list(doc.elements.values())

    def WherePasses(self, wanted):
        self.found = [e for e in self.found if e.Category is not None and e.Category.Id == wanted.Id
                      and not isinstance(e, WallType) and not getattr(e, "is_type", False)]
        return self

    def WhereElementIsNotElementType(self):
        return self

    def ToElements(self):
        return Coll(sorted(self.found, key=lambda e: e.Id.Value))

    def OfClass(self, cls):
        return sorted([e for e in self.doc.elements.values() if isinstance(e, cls)],
                      key=lambda e: e.Id.Value)


class _Names(object):
    """An enum whose members are their own names."""
    def __getattr__(self, name):
        return name


class ElementCategoryFilter(object):
    def __init__(self, category_id):
        self.Id = category_id


db = types.ModuleType("Autodesk.Revit.DB")
db.FilteredElementCollector = Collector
db.ElementCategoryFilter = ElementCategoryFilter
db.SpatialElement = SpatialElement
db.View = View
db.Level = Level
db.Material = Material
db.BuiltInParameter = _Names()
db.SpatialElementBoundaryOptions = type("SpatialElementBoundaryOptions", (object,), {})
db.LabelUtils = type("LabelUtils", (object,), {"GetLabelForSpec": staticmethod(lambda spec: u"Text")})
for _name in ("ElementId", "Element", "StorageType", "Transaction", "SpecTypeId", "GroupTypeId"):
    setattr(db, _name, type(_name, (object,), {}))
sys.modules.update({"Autodesk": types.ModuleType("Autodesk"),
                    "Autodesk.Revit": types.ModuleType("Autodesk.Revit"), "Autodesk.Revit.DB": db})


class Doc(object):
    Title = u"Test Tower"

    def __init__(self):
        self.elements = {}
        walls, doors = Category(-1, u"Walls"), Category(-2, u"Doors")
        floors, columns = Category(-3, u"Floors"), Category(-4, u"Structural Columns")
        rooms, info = Category(-5, u"Rooms"), Category(-6, u"Project Information")
        roofs = Category(-7, u"Roofs")
        self.categories = [walls, doors, floors, columns, rooms, info, roofs]

        class Settings(object):
            Categories = Coll(self.categories)

        self.Settings = Settings()
        self.ParameterBindings = Bindings()

        first, second = Level(11, u"Level 01", 0.0), Level(12, u"Level 02", 3.5)
        self.levels = [first, second]
        self._add(first, second, Material(801, u"Plaster"), Material(802, u"Concrete"))

        def text(name, value=None):
            return Parameter(name, "String", value)

        def yes(name, value=None):
            return Parameter(name, "Integer", value)

        def number(name, value=None, unit=None):
            return Parameter(name, "Double", value, unit=unit)

        outer = WallType(901, u"EXT 200", "Exterior", walls, [text("AcousticRating", u"Rw 45")])
        inner = WallType(902, u"INT 100", "Interior", walls, [text("AcousticRating")])
        spare = WallType(903, u"NOT PLACED", "Interior", walls, [text("AcousticRating")])
        self._add(outer, inner, spare)

        def type_of(n, name, category, family, params=(), **builtins):
            builtins.update({"ALL_MODEL_FAMILY_NAME": family, "ALL_MODEL_TYPE_NAME": name})
            element = Element(n, name, category, params=params, builtins=builtins)
            element.is_type = True
            return element

        width = Parameter("DOOR_WIDTH", "Double", 1.0 / FOOT, unit="ft")
        self._add(type_of(911, u"D 1000x2100", doors, u"Single Door", [text("AcousticRating", u"Rw 30")],
                          DOOR_WIDTH=width),
                  type_of(912, u"D 700x2100", doors, u"Single Door", [text("AcousticRating")],
                          DOOR_WIDTH=Parameter("DOOR_WIDTH", "Double", 0.7 / FOOT, unit="ft")),
                  type_of(921, u"Slab 300", floors, u"Floor", [text("AcousticRating")]),
                  type_of(931, u"C 400x400", columns, u"Concrete Column"))

        walls_at, doors_at = 101, 201
        for level in self.levels:
            for n, kind in enumerate((outer, outer, inner, inner)):
                wall = Wall(walls_at, kind.Name, walls, kind.Id.Value, level, [
                    yes("IsExternal", 1 if walls_at == 101 else None), yes("LoadBearing"),
                    number("FireRating", 60.0 if walls_at == 101 else None),
                    text("Status", u"New" if n == 0 else None)],
                    {"WALL_STRUCTURAL_SIGNIFICANT": "Yes" if kind is outer else "No",
                     "materials": [Id(801), Id(802)]})
                wall.WallType = kind
                self._add(wall)
                walls_at += 1
            for n, kind in enumerate((911, 912)):
                door = Element(doors_at, u"Door", doors, kind, level, [
                    number("HardwareHeight", 1.05 if doors_at == 201 else None, "m"),
                    yes("HandicapAccessible"), yes("IsExternal")])
                door.Host = self.elements[walls_at - 4]
                self._add(door)
                doors_at += 1
        for n, level in enumerate(self.levels):
            self._add(Element(301 + n, u"Slab", floors, 921, level, [yes("LoadBearing")],
                              {"FLOOR_PARAM_IS_STRUCTURAL": "Yes"}))
            for c in range(2):
                self._add(Element(401 + n * 2 + c, u"Column", columns, 931, level,
                                  [yes("LoadBearing", 1 if c == 0 else None)]))

        def room(n, number_text, name, level, loop, code=None, flat=None):
            space = SpatialElement(n, name, rooms, -1, level, [
                text("SpaceUsageCode", code), text("Flat Number", flat),
                number("GrossAreaPlanned", None, "m2")],
                {"ROOM_NUMBER": number_text, "ROOM_NAME": name,
                 "ROOM_AREA": Parameter("ROOM_AREA", "Double", 12.0, unit="m2")})
            space.Level, space.loop = level, loop
            return space

        for n, level in enumerate(self.levels):
            base = 501 + n * 3
            self._add(room(base, u"%d01" % (n + 1), u"Bedroom", level,
                           [(0.3, 0.3), (4.8, 0.3), (4.8, 7.7), (0.3, 7.7)],
                           code=u"BED" if n == 0 else None, flat=u"%d01" % (n + 1)),
                      room(base + 1, u"%d02" % (n + 1), u"Bedroom", level,
                           [(5.0, 0.3), (9.8, 0.3), (9.8, 4.0), (5.0, 4.0)]),
                      room(base + 2, u"%d03" % (n + 1), u"Kitchen", level,
                           [(5.0, 4.2), (9.8, 4.2), (9.8, 7.7), (5.0, 7.7)]))
        unplaced = room(599, u"999", u"Unplaced", self.levels[0], [])
        unplaced.Location = None
        self._add(unplaced)
        self._add(Element(1001, u"Project Information", info, -1, None, [text("BuildingAddress")]))

        def bind(name, kind, categories, data_type="text"):
            self.ParameterBindings.items.append((Definition(name, data_type), Binding(kind, categories)))

        bind("AcousticRating", "Type", [walls, doors, floors])
        bind("IsExternal", "Instance", [walls, doors])
        bind("LoadBearing", "Instance", [walls, floors, columns])
        bind("FireRating", "Instance", [walls])
        bind("Status", "Instance", [walls])
        bind("HardwareHeight", "Instance", [doors])
        bind("HandicapAccessible", "Instance", [doors])
        bind("SpaceUsageCode", "Instance", [rooms])
        bind("Flat Number", "Instance", [rooms])
        bind("GrossAreaPlanned", "Instance", [rooms])
        bind("BuildingAddress", "Instance", [info])

        class ProjectInformation(object):
            Address = u"Plot 12, Dubai"

        self.ProjectInformation = ProjectInformation()

    def _add(self, *elements):
        for element in elements:
            self.elements[element.Id.Value] = element

    def GetElement(self, element_id):
        return self.elements.get(element_id.Value)


def the_list():
    """A short parameter list in the shape of the Dubai one."""
    def p(name, dtype, kind, cats, muni="Required"):
        return {"name": name, "dtype": dtype, "kind": kind, "cats": cats, "muni": muni}

    return {"key": "custom", "name": u"Test list", "params": [
        p("AcousticRating", "Text", "Type", ["Walls", "Doors", "Floors", "Roofs"]),
        p("IsExternal", "Yes/No", "Instance", ["Walls", "Doors"]),
        p("LoadBearing", "Yes/No", "Instance", ["Walls", "Floors", "Structural Columns"]),
        p("FireRating", "Number", "Instance", ["Walls"]),
        p("Status", "Text", "Instance", ["Walls"], "Conditional"),
        p("HardwareHeight", "Length", "Instance", ["Doors"]),
        p("HandicapAccessible", "Yes/No", "Instance", ["Doors"]),
        p("SpaceUsageCode", "Text", "Instance", ["Rooms"]),
        p("Flat Number", "Text", "Instance", ["Rooms"]),
        p("GrossAreaPlanned", "Area", "Instance", ["Rooms"]),
        p("BuildingAddress", "Text", "Instance", ["Project Information"]),
        p("Recyclable", "Yes/No", "Instance", ["Walls"], "Conditional"),
        p("LineOwnerId", "Integer", "Instance", []),
        p("Gradient", "Number", "Instance", ["Pipes"]),
    ]}
