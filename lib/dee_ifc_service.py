# -*- coding: utf-8 -*-
"""
dee_ifc_service
Pure-Python helpers behind DeeIFC (Export panel). No Revit imports, so
tools/checks/test_ifc_service.py runs them anywhere, and Python 2.7 / 3 both
read it.

Why DeeIFC needs its own link handling
    Revit's IFC exporter writes the HOST model only when it is called from the
    API. The "Export linked files" loop lives in the exporter's UI add-in
    (IFCCommandOverrideApplication.OnIFCExport in Autodesk's open-source
    revit-ifc), so DeeIFC repeats that loop. What it repeats (all of it read
    from the exporter's own source and checked against the DLLs installed here):

      * federated modes (same project / same site): the host export gets
        ExportingLinks = <mode name> and FederatedLinkInfo = "<linkId>,<ifc guid>;"
        for every link instance.
      * separate mode: after the host export, every link DOCUMENT is exported
        with ExportingLinks = ExportAsSeparate, NumberOfExportedLinkInstances = N,
        ExportLinkId / ExportLinkInstanceTransform for the first instance and
        ExportLinkId<i+1> / ExportLinkInstanceTransform<i+1> /
        ExportLinkInstanceFileName<i+1> for the others. The transform is the
        instance's total transform written as "origin;basisX;basisY;basisZ;"
        with the origin in the LINK document's length unit. ONE call writes
        ONE IFC FILE PER INSTANCE: the first goes to the folder/name given to
        Export, instance i+1 to the full path in ExportLinkInstanceFileName<i+1>
        (Revit 2024's exporter, read from its IL and confirmed live: with the
        same path for all of them only the last instance is left on disk).

    Mirrored link instances
    The exporter installed with Revit 2024 (24.3.x) and 2026 (26.4.x) refuses
    every link instance whose transform has a reflection: its message is
    "The linked instance(s) were mirrored for ids: {0}. To export a mirrored
    linked instance, mirror the linked geometry and link in the new document."
    DeeIFC does exactly that: a mirrored COPY of the linked model is made
    (every element reflected across the YZ plane through the link's own
    origin, the reflection F below), and the copy is placed with
        N = M * F          (M = the instance's transform, N has no reflection)
    because  N * (F * p) = M * (F * F * p) = M * p.  The copy then goes through
    the same loop as any other link.
"""
import io
import math
import os
import re
import zipfile

EPS = 1e-9


# ==========================================================================
# transforms as plain tuples: (origin, basisX, basisY, basisZ), each (x, y, z)
# ==========================================================================
IDENTITY = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
# Reflection across the YZ plane through the origin: x -> -x.
MIRROR_X = ((0.0, 0.0, 0.0), (-1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))


def make_transform(origin, bx, by, bz):
    return (tuple(float(v) for v in origin), tuple(float(v) for v in bx),
            tuple(float(v) for v in by), tuple(float(v) for v in bz))


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _len(a):
    return math.sqrt(_dot(a, a))


def apply_vector(t, v):
    _o, bx, by, bz = t
    return (bx[0] * v[0] + by[0] * v[1] + bz[0] * v[2],
            bx[1] * v[0] + by[1] * v[1] + bz[1] * v[2],
            bx[2] * v[0] + by[2] * v[1] + bz[2] * v[2])


def apply_point(t, p):
    v = apply_vector(t, p)
    o = t[0]
    return (o[0] + v[0], o[1] + v[1], o[2] + v[2])


def multiply(a, b):
    """The transform that applies b first, then a (Revit's a.Multiply(b))."""
    return (apply_point(a, b[0]), apply_vector(a, b[1]),
            apply_vector(a, b[2]), apply_vector(a, b[3]))


def determinant(t):
    return _dot(t[1], _cross(t[2], t[3]))


def inverse(t):
    o, bx, by, bz = t
    det = determinant(t)
    if abs(det) < EPS:
        raise ValueError("transform cannot be inverted")
    # columns of the inverse rotation = rows of the adjugate / det
    c1 = _cross(by, bz)
    c2 = _cross(bz, bx)
    c3 = _cross(bx, by)
    ix = (c1[0] / det, c2[0] / det, c3[0] / det)
    iy = (c1[1] / det, c2[1] / det, c3[1] / det)
    iz = (c1[2] / det, c2[2] / det, c3[2] / det)
    inv = ((0.0, 0.0, 0.0), ix, iy, iz)
    mo = apply_vector(inv, o)
    return ((-mo[0], -mo[1], -mo[2]), ix, iy, iz)


def has_reflection(t):
    """True for a mirrored transform (Revit's Transform.HasReflection)."""
    return determinant(t) < 0.0


def is_conformal(t, tol=1e-6):
    """Basis vectors at right angles and all the same length (Revit's
    Transform.IsConformal): rotation + mirror + uniform scale, no shear."""
    _o, bx, by, bz = t
    lx, ly, lz = _len(bx), _len(by), _len(bz)
    if lx < EPS or ly < EPS or lz < EPS:
        return False
    scale = max(lx, ly, lz)
    for a, b in ((bx, by), (by, bz), (bz, bx)):
        if abs(_dot(a, b)) > tol * scale * scale:
            return False
    return abs(lx - ly) <= tol * scale and abs(ly - lz) <= tol * scale


def is_scaled(t, tol=1e-6):
    """The exporter's own test: |determinant| is not 1."""
    return abs(abs(determinant(t)) - 1.0) > tol


def unmirrored(t):
    """N = t * F. For a mirrored link instance this has no reflection, and
    N applied to the link mirrored across its own YZ plane equals t applied
    to the link itself."""
    return multiply(t, MIRROR_X)


def rotation_axis_angle(t):
    """(axis, angle) of the rotation part of a proper rotation (determinant
    +1, no scale). Angle in radians, 0..pi; axis a unit vector (Z when the
    angle is 0)."""
    _o, bx, by, bz = t
    # R = [bx by bz] as columns: R[row][col]
    r00, r10, r20 = bx
    r01, r11, r21 = by
    r02, r12, r22 = bz
    cos = max(-1.0, min(1.0, (r00 + r11 + r22 - 1.0) / 2.0))
    angle = math.acos(cos)
    if angle < 1e-9:
        return (0.0, 0.0, 1.0), 0.0
    if abs(angle - math.pi) < 1e-6:
        # symmetric part: axis from the largest diagonal term
        xx = max(0.0, (r00 + 1.0) / 2.0)
        yy = max(0.0, (r11 + 1.0) / 2.0)
        zz = max(0.0, (r22 + 1.0) / 2.0)
        if xx >= yy and xx >= zz:
            x = math.sqrt(xx)
            y = (r01 + r10) / (4.0 * x)
            z = (r02 + r20) / (4.0 * x)
        elif yy >= zz:
            y = math.sqrt(yy)
            x = (r01 + r10) / (4.0 * y)
            z = (r12 + r21) / (4.0 * y)
        else:
            z = math.sqrt(zz)
            x = (r02 + r20) / (4.0 * z)
            y = (r12 + r21) / (4.0 * z)
        n = _len((x, y, z))
        return (x / n, y / n, z / n), angle
    s = 2.0 * math.sin(angle)
    axis = ((r21 - r12) / s, (r02 - r20) / s, (r10 - r01) / s)
    n = _len(axis)
    return (axis[0] / n, axis[1] / n, axis[2] / n), angle


def same_transform(a, b, tol=1e-6):
    for va, vb in zip(a, b):
        for x, y in zip(va, vb):
            if abs(x - y) > tol:
                return False
    return True


def serialize_transform(t, length_factor=1.0):
    """The exporter's ExportLinkInstanceTransform text: origin;basisX;basisY;
    basisZ; - each as (x, y, z), invariant culture. The origin is multiplied
    by length_factor (feet -> the link document's length unit); the basis
    vectors are left alone."""
    o = (t[0][0] * length_factor, t[0][1] * length_factor, t[0][2] * length_factor)
    return u"".join(u"({0:.9f}, {1:.9f}, {2:.9f});".format(v[0], v[1], v[2])
                    for v in (o, t[1], t[2], t[3]))


def parse_transform(text):
    parts = [p for p in re.split(r";", text or "") if p.strip()]
    vecs = []
    for p in parts[:4]:
        nums = [float(n) for n in re.split(r"[,() ]+", p.strip()) if n]
        vecs.append(tuple(nums[:3]))
    if len(vecs) != 4:
        raise ValueError("not a transform: {0!r}".format(text))
    return tuple(vecs)


# ==========================================================================
# text helpers (same rules as DeeNWCs, so both tools read the boxes alike)
# ==========================================================================
_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|]')
_RVT_EXTENSION = re.compile(r"\.rvt$", re.IGNORECASE)


def sanitize_filename(name):
    cleaned = _INVALID_FILENAME_CHARS.sub("_", name or "").strip().rstrip(".")
    return cleaned or "Unnamed"


def strip_rvt(name):
    return _RVT_EXTENSION.sub("", name or "")


def terms(text):
    """The texts in a 'contains' box: one or several, separated by ; , | or a
    new line. Empty ones and repeats are dropped."""
    found = []
    for part in re.split(r"[;,|\r\n]+", text or ""):
        part = part.strip()
        if part and part.lower() not in [t.lower() for t in found]:
            found.append(part)
    return found


def terms_label(text):
    return u" or ".join(u"'{0}'".format(t) for t in terms(text))


def matches_any(name, text):
    """Case-insensitive: does `name` contain any of the texts in `text`?"""
    low = (name or u"").lower()
    return any(t.lower() in low for t in terms(text))


def split_template(template, delimiter):
    if not template or not delimiter:
        return []
    return [seg.strip() for seg in template.split(delimiter) if seg.strip()]


def parse_segments(file_label, delimiter, labels):
    if not delimiter or not labels:
        return {}
    parts = file_label.split(delimiter)
    return dict((label, parts[i].strip() if i < len(parts) else "")
                for i, label in enumerate(labels))


def resolve_tokens(template, tokens):
    """{Key} -> tokens[Key]; an unknown {Key} stays literally in the result
    so a typo is visible instead of vanishing."""
    def repl(match):
        key = match.group(1)
        return tokens[key] if key in tokens else match.group(0)
    return re.sub(r"\{(\w+)\}", repl, template or "")


def build_export_folder(base_folder, folder_structure, segments):
    if not folder_structure:
        return base_folder
    sub = base_folder
    for label in (p.strip() for p in folder_structure.split("/") if p.strip()):
        sub = os.path.join(sub, sanitize_filename(segments.get(label) or "Unspecified"))
    return sub


DEFAULT_FILE_TEMPLATE = u"{RevitFileName}"
DEFAULT_LINK_TEMPLATE = u"{RevitFileName}-{Mirror}{LinkName}"


def resolve_output(doc_label, view_name, naming, export_folder, link_name=None, mirrored=False,
                   scope_is_view=False):
    """(output_folder, file name without extension) for the HOST file of one
    model - or, with link_name, for one of its link files.

    Tokens: {RevitFileName} {ViewName} {LinkName} {Mirror} plus every label of
    the Folder & File Naming template. {Mirror} is '-' for a mirrored link and
    nothing otherwise, so the default link name gives  Host-Link  and
    Host--Link (the double dash is the mark for a mirrored copy). A host name
    template without {ViewName} gets _{ViewName} added when the export is per
    view, so two views never write the same file."""
    delimiter = naming.get("delimiter", "-")
    label = strip_rvt(doc_label)
    labels = split_template(naming.get("template", ""), delimiter)
    segments = parse_segments(label, delimiter, labels)
    tokens = dict(segments)
    tokens["RevitFileName"] = sanitize_filename(label)
    tokens["ViewName"] = sanitize_filename(view_name or "")
    out_folder = build_export_folder(export_folder, naming.get("folder_structure", ""), segments)
    if link_name is None:
        template = naming.get("output_template") or DEFAULT_FILE_TEMPLATE
        if scope_is_view and "{ViewName}" not in template:
            template += u"_{ViewName}"
    else:
        tokens["LinkName"] = sanitize_filename(strip_rvt(link_name))
        tokens["Mirror"] = u"-" if mirrored else u""
        template = naming.get("link_template") or DEFAULT_LINK_TEMPLATE
        if scope_is_view and "{ViewName}" not in template:
            template += u"_{ViewName}"
    return out_folder, sanitize_filename(resolve_tokens(template, tokens))


def free_name(folder, name, used, hint=u""):
    """`name`, or 'name (hint)', 'name (hint) 2', ... when `used` (lower-case
    (folder, name) pairs, filled in here) already has it."""
    def key(n):
        return (folder.lower(), n.lower())
    out = name
    if key(out) in used:
        out = u"{0} ({1})".format(name, hint) if hint else name
        count = 1
        while key(out) in used:
            count += 1
            out = u"{0} ({1}) {2}".format(name, hint, count) if hint else u"{0} {1}".format(name, count)
    used.add(key(out))
    return out


# ==========================================================================
# link planning
# ==========================================================================
MODE_NONE = "none"
MODE_SEPARATE = "separate"
MODE_SAME_PROJECT = "same_project"
MODE_SAME_SITE = "same_site"
LINK_MODES = (MODE_NONE, MODE_SEPARATE, MODE_SAME_PROJECT, MODE_SAME_SITE)
# the exporter's LinkedFileExportAs member names
EXPORTER_MODE_NAME = {MODE_SEPARATE: "ExportAsSeparate", MODE_SAME_PROJECT: "ExportSameProject",
                      MODE_SAME_SITE: "ExportSameSite"}

MIRROR_COPY = "copy"
MIRROR_SKIP = "skip"

# link instance outcomes
NORMAL, MIRRORED, SKIPPED = "normal", "mirrored", "skipped"


def classify_link(info, include_text="", exclude_text="", mirror_policy=MIRROR_COPY):
    """(kind, reason) for one link instance.

    info: {"name", "loaded", "transform", "hidden_in_view"} - transform is a
    tuple transform of the instance's TOTAL transform (feet).
    kind is NORMAL (export as it is), MIRRORED (needs the mirrored copy) or
    SKIPPED (with the reason, for the results)."""
    name = info.get("name") or u""
    if not info.get("loaded", True):
        return SKIPPED, u"link is not loaded"
    if terms(include_text) and not matches_any(name, include_text):
        return SKIPPED, u"name does not contain {0}".format(terms_label(include_text))
    if terms(exclude_text) and matches_any(name, exclude_text):
        return SKIPPED, u"name contains {0} (excluded)".format(terms_label(exclude_text))
    if info.get("hidden_in_view"):
        return SKIPPED, u"hidden in the exported view"
    t = info["transform"]
    if not is_conformal(t):
        return SKIPPED, u"non-conformal transform (sheared) - the IFC exporter cannot place it"
    if is_scaled(t):
        return SKIPPED, u"scaled transform - the IFC exporter cannot place it"
    if has_reflection(t):
        if mirror_policy == MIRROR_SKIP:
            return SKIPPED, u"mirrored (the 'skip mirrored links' choice is on)"
        return MIRRORED, u"mirrored"
    return NORMAL, u""


def group_instances(items):
    """Instances of the same link type with the same mirrored flag share one
    IFC file, like the exporter's own separate-link export does. items:
    dicts with "type_id" and "mirrored". Returns lists in a steady order."""
    groups = {}
    order = []
    for item in items:
        key = (item["type_id"], bool(item["mirrored"]))
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(item)
    return [groups[k] for k in order]


def link_option_pairs(transforms, link_ids, file_names, length_factor):
    """The separate-link options for one link document exported with several
    instances: [(key, value)]. Index 0 uses the plain keys, index i > 0 uses
    <key><i+1>, and only those carry a file name: file_names[i] is the FULL
    PATH of instance i's own IFC file (file_names[0] is not used - the first
    file is named by the Export call itself)."""
    pairs = [("NumberOfExportedLinkInstances", str(len(transforms)))]
    for i, t in enumerate(transforms):
        suffix = "" if i == 0 else str(i + 1)
        pairs.append(("ExportLinkId" + suffix, str(link_ids[i])))
        pairs.append(("ExportLinkInstanceTransform" + suffix, serialize_transform(t, length_factor)))
        if i > 0:
            pairs.append(("ExportLinkInstanceFileName" + suffix, file_names[i]))
    return pairs


def federated_info(entries):
    """FederatedLinkInfo text: '<linkId>,<ifc guid>;' for every instance."""
    return u"".join(u"{0},{1};".format(i, g) for i, g in entries)


# ==========================================================================
# IFC export settings
# ==========================================================================
# (label, IFCVersion member name). A member this Revit does not have is left out
# of the list at run time.
VERSION_CHOICES = [
    (u"IFC2x3 Coordination View 2.0", "IFC2x3CV2"),
    (u"IFC4 Reference View", "IFC4RV"),
    (u"IFC4 Design Transfer View", "IFC4DTV"),
    (u"IFC4x3", "IFC4x3"),
    (u"IFC4", "IFC4"),
    (u"IFC2x3 (Coordination View)", "IFC2x3"),
    (u"IFC2x3 Basic FM Handover", "IFC2x3BFM"),
    (u"IFC2x3 FM Handover", "IFC2x3FM"),
    (u"IFC2x3 COBie 2.4 Design Deliverable", "IFCCOBIE"),
]
# TessellationLevelOfDetail: the exporter's four levels
TESSELLATION_CHOICES = [(u"Extra low", 0.25), (u"Low", 0.5), (u"Medium", 0.75), (u"High", 1.0)]
# SitePlacement: SiteTransformBasis member names
PLACEMENT_CHOICES = [(u"Shared coordinates", "Shared"), (u"Project base point", "Project"),
                     (u"Site (survey point)", "Site"), (u"Internal origin", "Internal")]
PHASE_DEFAULT, PHASE_LAST = "default", "last"

DEFAULT_IFC = {
    "version": "IFC2x3CV2",
    "space_boundaries": 1,          # 0 none, 1 first level, 2 second level
    "split_walls": False,
    "base_quantities": True,
    "common_psets": True,           # Revit 2024 and older (2026 reads mapping templates)
    "revit_psets": False,           # Revit 2024 and older
    "schedule_psets": False,        # Revit 2024 and older
    "material_psets": False,        # Revit 2024 and older
    "user_psets": False,
    "user_psets_file": u"",
    "mapping_file": u"",            # ExportUserDefinedParameterMappingFileName
    "export_2d": False,
    "parts": False,
    "solid_model": False,
    "bounding_box": False,
    "rooms_in_view": False,
    "steel": False,
    "site_elevation": True,
    "type_name_only": False,
    "triangulation_only": False,
    "tessellation": 0.5,
    "placement": "Shared",
    "phase": PHASE_DEFAULT,
    "zip": False,                   # also pack each IFC as .ifczip
}

# Named starting points; picking one fills the controls. Not claimed to be
# Autodesk's own setups - they are DeeIFC's.
PRESETS = [
    (u"Coordination (IFC2x3 CV 2.0)", {
        "version": "IFC2x3CV2", "space_boundaries": 1, "split_walls": False,
        "base_quantities": True, "common_psets": True, "revit_psets": False,
        "export_2d": False, "parts": False, "solid_model": False, "bounding_box": False}),
    (u"Reference (IFC4 RV)", {
        "version": "IFC4RV", "space_boundaries": 0, "split_walls": False,
        "base_quantities": False, "common_psets": True, "revit_psets": False,
        "export_2d": False, "parts": False, "solid_model": False, "bounding_box": False}),
    (u"Design transfer (IFC4 DTV)", {
        "version": "IFC4DTV", "space_boundaries": 1, "split_walls": False,
        "base_quantities": True, "common_psets": True, "revit_psets": True,
        "export_2d": False, "parts": False, "solid_model": False, "bounding_box": False}),
    (u"Everything (IFC2x3, all data)", {
        "version": "IFC2x3", "space_boundaries": 2, "split_walls": False,
        "base_quantities": True, "common_psets": True, "revit_psets": True,
        "schedule_psets": True, "material_psets": True, "export_2d": True,
        "parts": False, "solid_model": True, "bounding_box": True}),
    (u"Lightweight (quick look, IFC4 RV)", {
        "version": "IFC4RV", "space_boundaries": 0, "split_walls": False,
        "base_quantities": False, "common_psets": False, "revit_psets": False,
        "export_2d": False, "parts": False, "solid_model": False, "bounding_box": False,
        "triangulation_only": True, "tessellation": 0.25}),
]


def b(value):
    """The exporter's boolean text."""
    return "True" if value else "False"


def build_option_pairs(ifc, phase_id=None, view_id=None):
    """Everything DeeIFC puts into IFCExportOptions.AddOption for one export,
    as [(key, value)]. The properties FileVersion, SpaceBoundaryLevel,
    WallAndColumnSplitting, ExportBaseQuantities and FilterViewId are set on
    the options object itself by the caller, not here.

    Keys were checked against the strings of the exporter DLLs installed with
    Revit 2024 and 2026 (a key an exporter does not know is simply ignored)."""
    pairs = [
        ("ExportIFCCommonPropertySets", b(ifc.get("common_psets"))),
        ("ExportInternalRevitPropertySets", b(ifc.get("revit_psets"))),
        ("ExportSchedulesAsPsets", b(ifc.get("schedule_psets"))),
        ("ExportMaterialPsets", b(ifc.get("material_psets"))),
        ("Export2DElements", b(ifc.get("export_2d"))),
        ("ExportPartsAsBuildingElements", b(ifc.get("parts"))),
        ("ExportSolidModelRep", b(ifc.get("solid_model"))),
        ("ExportBoundingBox", b(ifc.get("bounding_box"))),
        ("ExportRoomsInView", b(ifc.get("rooms_in_view") and view_id is not None)),
        ("IncludeSteelElements", b(ifc.get("steel"))),
        ("IncludeSiteElevation", b(ifc.get("site_elevation"))),
        ("UseTypeNameOnlyForIfcType", b(ifc.get("type_name_only"))),
        ("UseOnlyTriangulation", b(ifc.get("triangulation_only"))),
        ("TessellationLevelOfDetail", u"{0:.2f}".format(float(ifc.get("tessellation", 0.5)))),
        ("SitePlacement", ifc.get("placement") or "Shared"),
        ("StoreIFCGUID", "False"),
    ]
    if ifc.get("user_psets") and ifc.get("user_psets_file"):
        pairs.append(("ExportUserDefinedPsets", "True"))
        pairs.append(("ExportUserDefinedPsetsFileName", ifc["user_psets_file"]))
    if ifc.get("mapping_file"):
        pairs.append(("ExportUserDefinedParameterMapping", "True"))
        pairs.append(("ExportUserDefinedParameterMappingFileName", ifc["mapping_file"]))
    if phase_id is not None:
        pairs.append(("ActivePhaseId", str(phase_id)))
    if view_id is not None:
        pairs.append(("VisibleElementsOfCurrentView", "True"))
        pairs.append(("ActiveViewId", str(view_id)))
    return pairs


# ==========================================================================
# the files themselves
# ==========================================================================
_SCHEMA = re.compile(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", re.IGNORECASE)


def read_ifc_header(path):
    """{"size": bytes, "schema": 'IFC2X3' or None} - reads only the first 16 KB,
    so a 600 MB file costs nothing."""
    info = {"size": os.path.getsize(path), "schema": None}
    try:
        with io.open(path, "rb") as f:
            head = f.read(16384).decode("latin-1")
        m = _SCHEMA.search(head)
        if m:
            info["schema"] = m.group(1)
    except Exception:
        pass
    return info


def human_size(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024.0 or unit == "GB":
            return u"{0:.0f} {1}".format(n, unit) if unit == "B" else u"{0:.1f} {1}".format(n, unit)
        n /= 1024.0


def zip_ifc(path):
    """Packs `path` into <same name>.ifczip (the .ifc inside keeps its name)
    and removes the .ifc. Returns the new path."""
    target = os.path.splitext(path)[0] + ".ifczip"
    z = zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED)
    try:
        z.write(path, os.path.basename(path))
    finally:
        z.close()
    os.remove(path)
    return target
