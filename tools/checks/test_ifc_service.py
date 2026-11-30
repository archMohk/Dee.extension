# -*- coding: utf-8 -*-
"""Tests for DeeIFC's pure helpers (lib/dee_ifc_service.py). No Revit needed:

    python tools/checks/test_ifc_service.py

The one that matters most is test_unmirror_identity: a mirrored link instance
M is exported as a mirrored COPY of the link placed with N = M * F, and the
copy must land every point exactly where the original instance puts it.
"""
import itertools
import math
import os
import shutil
import sys
import tempfile
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import dee_ifc_service as S  # noqa: E402


def rot_z(angle, origin=(0.0, 0.0, 0.0)):
    c, s = math.cos(angle), math.sin(angle)
    return S.make_transform(origin, (c, s, 0), (-s, c, 0), (0, 0, 1))


def rotation(axis, angle, origin=(0.0, 0.0, 0.0)):
    """Rodrigues, written independently of S.rotation_axis_angle."""
    n = math.sqrt(sum(a * a for a in axis))
    x, y, z = [a / n for a in axis]
    c, s = math.cos(angle), math.sin(angle)
    t = 1 - c
    bx = (t * x * x + c, t * x * y + s * z, t * x * z - s * y)
    by = (t * x * y - s * z, t * y * y + c, t * y * z + s * x)
    bz = (t * x * z + s * y, t * y * z - s * x, t * z * z + c)
    return S.make_transform(origin, bx, by, bz)


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


POINTS = [(0, 0, 0), (1, 2, 3), (-4.5, 7, 0.25), (100, -50, 12)]


class Transforms(unittest.TestCase):
    def test_identity_and_multiply(self):
        t = rot_z(0.7, (3, 4, 5))
        for p in POINTS:
            self.assertTrue(close(S.apply_point(S.multiply(t, S.IDENTITY), p), S.apply_point(t, p)))
            self.assertTrue(close(S.apply_point(S.multiply(S.IDENTITY, t), p), S.apply_point(t, p)))

    def test_multiply_order(self):
        a, b = rot_z(0.3, (1, 0, 0)), rot_z(1.1, (0, 2, 0))
        ab = S.multiply(a, b)           # b first, then a
        for p in POINTS:
            self.assertTrue(close(S.apply_point(ab, p), S.apply_point(a, S.apply_point(b, p))))

    def test_inverse(self):
        t = S.multiply(rot_z(0.9, (10, -3, 2)), S.MIRROR_X)
        inv = S.inverse(t)
        for p in POINTS:
            self.assertTrue(close(S.apply_point(inv, S.apply_point(t, p)), p, 1e-9))
        self.assertTrue(S.same_transform(S.multiply(t, inv), S.IDENTITY))

    def test_reflection_and_conformal(self):
        self.assertFalse(S.has_reflection(S.IDENTITY))
        self.assertTrue(S.has_reflection(S.MIRROR_X))
        self.assertTrue(S.is_conformal(S.MIRROR_X))
        m = S.multiply(rot_z(0.4, (5, 5, 0)), S.MIRROR_X)
        self.assertTrue(S.has_reflection(m))
        self.assertTrue(S.is_conformal(m))
        self.assertFalse(S.is_scaled(m))
        sheared = S.make_transform((0, 0, 0), (1, 0, 0), (0.5, 1, 0), (0, 0, 1))
        self.assertFalse(S.is_conformal(sheared))
        scaled = S.make_transform((0, 0, 0), (2, 0, 0), (0, 2, 0), (0, 0, 2))
        self.assertTrue(S.is_conformal(scaled))
        self.assertTrue(S.is_scaled(scaled))

    def test_unmirror_identity(self):
        """N * F * p == M * p for mirrored M, and N has no reflection."""
        for angle, origin in itertools.product((0.0, 0.6, math.pi / 2, 2.5, -1.2),
                                               ((0, 0, 0), (120.5, -33.25, 9.0))):
            m = S.multiply(rot_z(angle, origin), S.MIRROR_X)
            n = S.unmirrored(m)
            self.assertFalse(S.has_reflection(n))
            self.assertAlmostEqual(S.determinant(n), 1.0)
            for p in POINTS:
                via_copy = S.apply_point(n, S.apply_point(S.MIRROR_X, p))
                self.assertTrue(close(via_copy, S.apply_point(m, p), 1e-9), (angle, origin, p))

    def test_unmirror_for_a_mirror_about_any_vertical_plane(self):
        # a link placed, rotated, then mirrored in the host across a plane at 30 degrees
        base = rot_z(0.25, (10, 20, 0))
        a = math.radians(30)
        nx, ny = -math.sin(a), math.cos(a)          # plane normal
        d = 40.0                                    # plane distance from origin
        # reflection across the plane through (d*nx, d*ny) with normal (nx, ny)
        r = S.make_transform(
            (2 * d * nx, 2 * d * ny, 0),
            (1 - 2 * nx * nx, -2 * nx * ny, 0), (-2 * nx * ny, 1 - 2 * ny * ny, 0), (0, 0, 1))
        m = S.multiply(r, base)
        self.assertTrue(S.has_reflection(m))
        n = S.unmirrored(m)
        self.assertFalse(S.has_reflection(n))
        for p in POINTS:
            self.assertTrue(close(S.apply_point(n, S.apply_point(S.MIRROR_X, p)), S.apply_point(m, p)))

    def test_axis_angle_round_trip(self):
        for axis, angle in itertools.product(
                ((0, 0, 1), (1, 0, 0), (1, 1, 0), (0.3, -0.5, 0.8), (1, 2, 3)),
                (0.0, 0.2, 1.0, 2.0, 3.0, math.pi)):
            t = rotation(axis, angle, (4, 5, 6))
            ax, ang = S.rotation_axis_angle(t)
            back = rotation(ax, ang, (4, 5, 6))
            self.assertTrue(S.same_transform(t, back, 1e-7), (axis, angle, ax, ang))

    def test_serialize_round_trip(self):
        t = S.multiply(rot_z(0.5, (1.5, -2.25, 30.0)), S.MIRROR_X)
        text = S.serialize_transform(t, 304.8)
        self.assertEqual(text.count(";"), 4)
        back = S.parse_transform(text)
        self.assertTrue(close(back[0], (1.5 * 304.8, -2.25 * 304.8, 30.0 * 304.8), 1e-6))
        self.assertTrue(close(back[1], t[1], 1e-8))
        self.assertTrue(close(back[3], t[3], 1e-8))
        self.assertTrue(text.startswith(u"("))


class Links(unittest.TestCase):
    def info(self, name=u"Villa A", transform=S.IDENTITY, **extra):
        d = {"name": name, "loaded": True, "transform": transform}
        d.update(extra)
        return d

    def test_classify(self):
        self.assertEqual(S.classify_link(self.info())[0], S.NORMAL)
        self.assertEqual(S.classify_link(self.info(transform=S.MIRROR_X))[0], S.MIRRORED)
        kind, why = S.classify_link(self.info(transform=S.MIRROR_X), mirror_policy=S.MIRROR_SKIP)
        self.assertEqual(kind, S.SKIPPED)
        self.assertIn(u"mirrored", why)
        self.assertEqual(S.classify_link(self.info(loaded=False))[0], S.SKIPPED)
        self.assertEqual(S.classify_link(self.info(hidden_in_view=True))[0], S.SKIPPED)
        sheared = S.make_transform((0, 0, 0), (1, 0, 0), (0.5, 1, 0), (0, 0, 1))
        self.assertIn(u"non-conformal", S.classify_link(self.info(transform=sheared))[1])
        scaled = S.make_transform((0, 0, 0), (2, 0, 0), (0, 2, 0), (0, 0, 2))
        self.assertIn(u"scaled", S.classify_link(self.info(transform=scaled))[1])

    def test_name_filters(self):
        self.assertEqual(S.classify_link(self.info(), include_text=u"villa")[0], S.NORMAL)
        self.assertEqual(S.classify_link(self.info(), include_text=u"tower; hotel")[0], S.SKIPPED)
        self.assertEqual(S.classify_link(self.info(), exclude_text=u"villa")[0], S.SKIPPED)
        self.assertEqual(S.classify_link(self.info(), exclude_text=u"topo, site")[0], S.NORMAL)
        # a mirrored link that the name filter drops is skipped, not mirrored
        self.assertEqual(S.classify_link(self.info(transform=S.MIRROR_X), exclude_text=u"villa")[0], S.SKIPPED)

    def test_grouping(self):
        items = [{"id": 1, "type_id": 10, "mirrored": False}, {"id": 2, "type_id": 10, "mirrored": True},
                 {"id": 3, "type_id": 10, "mirrored": False}, {"id": 4, "type_id": 11, "mirrored": False}]
        groups = S.group_instances(items)
        self.assertEqual([[i["id"] for i in g] for g in groups], [[1, 3], [2], [4]])

    def test_link_option_pairs(self):
        ts = [S.IDENTITY, rot_z(0.5, (1, 2, 3)), rot_z(1.0)]
        pairs = S.link_option_pairs(ts, [11, 12, 13], [u"a.ifc", u"b.ifc", u"c.ifc"], 1.0)
        keys = [k for k, _v in pairs]
        self.assertEqual(keys, ["NumberOfExportedLinkInstances", "ExportLinkId", "ExportLinkInstanceTransform",
                                "ExportLinkId2", "ExportLinkInstanceTransform2", "ExportLinkInstanceFileName2",
                                "ExportLinkId3", "ExportLinkInstanceTransform3", "ExportLinkInstanceFileName3"])
        self.assertEqual(dict(pairs)["NumberOfExportedLinkInstances"], "3")
        self.assertEqual(dict(pairs)["ExportLinkId2"], "12")
        one = S.link_option_pairs([S.IDENTITY], [7], [u"x"], 1.0)
        self.assertEqual([k for k, _v in one], ["NumberOfExportedLinkInstances", "ExportLinkId",
                                                "ExportLinkInstanceTransform"])

    def test_federated_info(self):
        self.assertEqual(S.federated_info([(5, u"abc"), (6, u"def")]), u"5,abc;6,def;")
        self.assertEqual(S.federated_info([]), u"")


class Naming(unittest.TestCase):
    NAMING = {"delimiter": "-", "template": "", "folder_structure": "",
              "output_template": u"{RevitFileName}", "link_template": u"{RevitFileName}-{Mirror}{LinkName}"}

    def test_host_name(self):
        folder, name = S.resolve_output(u"Tower.rvt", u"", self.NAMING, u"C:\\out")
        self.assertEqual((folder, name), (u"C:\\out", u"Tower"))

    def test_per_view_gets_the_view_added(self):
        _f, name = S.resolve_output(u"Tower", u"3D / Navis", self.NAMING, u"C:\\out", scope_is_view=True)
        self.assertEqual(name, u"Tower_3D _ Navis")
        naming = dict(self.NAMING, output_template=u"{ViewName}_{RevitFileName}")
        _f, name = S.resolve_output(u"Tower", u"V1", naming, u"C:\\out", scope_is_view=True)
        self.assertEqual(name, u"V1_Tower")

    def test_link_names_mark_mirrored(self):
        _f, plain = S.resolve_output(u"Host", u"", self.NAMING, u"o", link_name=u"Villa.rvt", mirrored=False)
        _f, mirror = S.resolve_output(u"Host", u"", self.NAMING, u"o", link_name=u"Villa.rvt", mirrored=True)
        self.assertEqual(plain, u"Host-Villa")
        self.assertEqual(mirror, u"Host--Villa")

    def test_folder_structure_and_labels(self):
        naming = dict(self.NAMING, template=u"Project-Discipline-Level", folder_structure=u"Discipline/Level")
        folder, name = S.resolve_output(u"ABC-AR-L02", u"", naming, u"out")
        self.assertEqual(folder, os.path.join(u"out", u"AR", u"L02"))
        self.assertEqual(name, u"ABC-AR-L02")
        folder, _n = S.resolve_output(u"ABC-AR", u"", naming, u"out")
        self.assertEqual(folder, os.path.join(u"out", u"AR", u"Unspecified"))

    def test_unknown_token_stays(self):
        naming = dict(self.NAMING, output_template=u"{RevitFileName}_{Typo}")
        _f, name = S.resolve_output(u"A", u"", naming, u"o")
        self.assertEqual(name, u"A_{Typo}")

    def test_free_name(self):
        used = set()
        self.assertEqual(S.free_name(u"f", u"A", used), u"A")
        self.assertEqual(S.free_name(u"f", u"a", used, u"link"), u"a (link)")
        self.assertEqual(S.free_name(u"f", u"A", used, u"link"), u"A (link) 2")
        self.assertEqual(S.free_name(u"g", u"A", used), u"A")
        self.assertEqual(S.free_name(u"h", u"B", used), u"B")
        self.assertEqual(S.free_name(u"h", u"B", used), u"B 2")

    def test_terms(self):
        self.assertEqual(S.terms(u"Navis; coord,NWC|x\r\ny;; navis "), [u"Navis", u"coord", u"NWC", u"x", u"y"])
        self.assertTrue(S.matches_any(u"My NAVIS view", u"navis"))
        self.assertFalse(S.matches_any(u"My view", u" ; "))

    def test_sanitize(self):
        self.assertEqual(S.sanitize_filename(u'a/b:c*d?"e<f>g|h'), u"a_b_c_d__e_f_g_h")
        self.assertEqual(S.sanitize_filename(u" . "), u"Unnamed")


class Settings(unittest.TestCase):
    def pairs(self, **kw):
        ifc = dict(S.DEFAULT_IFC)
        ifc.update(kw)
        return dict(S.build_option_pairs(ifc, phase_id=kw.pop("phase_id", None), view_id=None))

    def test_defaults(self):
        p = self.pairs()
        self.assertEqual(p["ExportIFCCommonPropertySets"], "True")
        self.assertEqual(p["ExportInternalRevitPropertySets"], "False")
        self.assertEqual(p["TessellationLevelOfDetail"], "0.50")
        self.assertEqual(p["SitePlacement"], "Shared")
        self.assertEqual(p["ExportRoomsInView"], "False")
        self.assertNotIn("ActivePhaseId", p)
        self.assertNotIn("VisibleElementsOfCurrentView", p)
        self.assertNotIn("ExportUserDefinedPsets", p)

    def test_view_and_phase(self):
        ifc = dict(S.DEFAULT_IFC, rooms_in_view=True)
        p = dict(S.build_option_pairs(ifc, phase_id=4711, view_id=99))
        self.assertEqual(p["ActivePhaseId"], "4711")
        self.assertEqual(p["VisibleElementsOfCurrentView"], "True")
        self.assertEqual(p["ActiveViewId"], "99")
        self.assertEqual(p["ExportRoomsInView"], "True")
        # rooms-in-view means nothing without a view
        p = dict(S.build_option_pairs(ifc, view_id=None))
        self.assertEqual(p["ExportRoomsInView"], "False")

    def test_user_files(self):
        p = self.pairs(user_psets=True, user_psets_file=u"C:\\x\\psets.txt", mapping_file=u"C:\\x\\map.json")
        self.assertEqual(p["ExportUserDefinedPsets"], "True")
        self.assertEqual(p["ExportUserDefinedPsetsFileName"], u"C:\\x\\psets.txt")
        self.assertEqual(p["ExportUserDefinedParameterMappingFileName"], u"C:\\x\\map.json")
        # a tick without a file adds nothing
        self.assertNotIn("ExportUserDefinedPsets", self.pairs(user_psets=True))

    def test_presets_use_known_keys(self):
        known = set(S.DEFAULT_IFC)
        versions = set(v for _l, v in S.VERSION_CHOICES)
        for label, values in S.PRESETS:
            self.assertTrue(set(values) <= known, label)
            self.assertIn(values["version"], versions, label)
            self.assertIn(values["space_boundaries"], (0, 1, 2), label)
        self.assertIn(S.DEFAULT_IFC["version"], versions)
        self.assertIn(S.DEFAULT_IFC["tessellation"], [v for _l, v in S.TESSELLATION_CHOICES])
        self.assertIn(S.DEFAULT_IFC["placement"], [v for _l, v in S.PLACEMENT_CHOICES])


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="dee_ifc_test_")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_header_and_zip(self):
        path = os.path.join(self.dir, "A.ifc")
        with open(path, "wb") as f:
            f.write(b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('ViewDefinition'),'2;1');\n"
                    b"FILE_SCHEMA(('IFC4'));\nENDSEC;\nDATA;\n" + b"#1=IFCPROJECT();\n" * 1000 + b"ENDSEC;\n")
        info = S.read_ifc_header(path)
        self.assertEqual(info["schema"], "IFC4")
        self.assertEqual(info["size"], os.path.getsize(path))
        target = S.zip_ifc(path)
        self.assertTrue(target.endswith(".ifczip"))
        self.assertFalse(os.path.exists(path))
        z = zipfile.ZipFile(target)
        self.assertEqual(z.namelist(), ["A.ifc"])
        z.close()

    def test_header_of_a_broken_file(self):
        path = os.path.join(self.dir, "B.ifc")
        with open(path, "wb") as f:
            f.write(b"nothing useful")
        self.assertIsNone(S.read_ifc_header(path)["schema"])

    def test_human_size(self):
        self.assertEqual(S.human_size(512), u"512 B")
        self.assertEqual(S.human_size(1536), u"1.5 KB")
        self.assertEqual(S.human_size(5 * 1024 * 1024), u"5.0 MB")


if __name__ == "__main__":
    unittest.main()
