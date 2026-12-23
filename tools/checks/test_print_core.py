# -*- coding: utf-8 -*-
"""Tests for lib/dee_print_core.py (DeePrinter's search, previews, presets).

    python tools/checks/test_print_core.py
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "lib"))
import dee_print_core as core  # noqa: E402

ROWS = [
    {u"Sheet Number": u"A-101", u"Discipline": u"Architecture", u"Level": u"Level 00"},
    {u"Sheet Number": u"A-102", u"Discipline": u"Architecture", u"Level": u"Level 01"},
    {u"Sheet Number": u"S-101", u"Discipline": u"Structure", u"Level": u"Level 00"},
]


def numbers(query, chips=()):
    return [r[u"Sheet Number"] for r in ROWS if core.matches(r, query, chips)]


class SearchTests(unittest.TestCase):
    def test_any_parameter_value_is_searched(self):
        self.assertEqual(numbers(u"struct"), [u"S-101"])
        self.assertEqual(numbers(u"ARCH level 00"), [u"A-101"])
        self.assertEqual(numbers(u""), [u"A-101", u"A-102", u"S-101"])

    def test_chips_are_either_within_a_parameter_and_both_across(self):
        both = [(u"Level", u"Level 00"), (u"Level", u"Level 01")]
        self.assertEqual(len(numbers(u"", both)), 3)
        self.assertEqual(numbers(u"", both + [(u"Discipline", u"Structure")]), [u"S-101"])

    def test_suggestions_name_the_parameter_and_count(self):
        self.assertEqual(core.suggestions(ROWS, u"arch"), [(u"Discipline", u"Architecture", 2)])
        self.assertEqual(core.suggestions(ROWS, u"  "), [])


class PreviewTests(unittest.TestCase):
    def test_repeated_names_ignore_case_and_respect_folders(self):
        self.assertEqual(core.repeated_names([(u"a", u"X"), (u"A", u"x")]), 1)
        self.assertEqual(core.repeated_names([(u"a", u"X"), (u"b", u"X")]), 0)

    def test_folder_tree_lists_the_files(self):
        pairs = [(u"Arch", u"1"), (u"Arch", u"2"), (u"", u"3")]
        self.assertEqual(core.folder_tree(pairs, [u""], u".pdf"),
                         [u"(output folder)  (1)", u"    3.pdf", u"Arch  (2)", u"    1.pdf", u"    2.pdf"])
        split = core.folder_tree(pairs, [u"PDF", u"DWG"])
        self.assertEqual(split[0], u"PDF" + os.sep)
        self.assertEqual(core.folder_tree(pairs, [u""], limit=1)[-1], u"... and 2 more file(s)")


class TokenTests(unittest.TestCase):
    def test_split_and_join_keep_the_saved_tokens(self):
        for tokens in ([u"Sheet Number", u"-", u"Sheet Name", u"_", u"date"],
                       [u"_", u"A", u" ", u"-", u" ", u"B", u"-"],
                       [u"time", u"", u"AK-WORKS"]):
            self.assertEqual(core.join_tokens(*core.split_tokens(tokens)), tokens)

    def test_two_parts_with_nothing_between_get_an_empty_gap(self):
        self.assertEqual(core.split_tokens([u"A", u"B"]), (u"", [u"A", u"B"], [u""], u""))

    def test_separator_cycles(self):
        self.assertEqual(core.next_separator(u"_"), u"-")
        self.assertEqual(core.next_separator(u""), u"_")
        self.assertEqual(core.next_separator(u";"), u"_")


class PresetTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def path(self, name):
        return os.path.join(self.dir, name)

    def sample(self):
        presets = core.empty_presets()
        presets["name"][u"Issue é"] = {"paranames": [u"Sheet Number"]}
        presets["export"][u"PDF"] = {"pdfexport": True}
        return presets

    def test_missing_file_is_empty_and_save_round_trips(self):
        self.assertEqual(core.load_presets(self.path("none.json")), core.empty_presets())
        core.save_presets(self.path("sub/p.json"), self.sample())
        self.assertEqual(core.load_presets(self.path("sub/p.json")), self.sample())

    def test_broken_file_raises(self):
        with open(self.path("bad.json"), "w") as f:
            f.write("{oops")
        self.assertRaises(ValueError, core.load_presets, self.path("bad.json"))

    def test_export_only_the_ticked_then_import_without_replacing(self):
        out = self.path("share.json")
        core.export_presets(out, self.sample(), [("export", u"PDF")])
        mine = core.empty_presets()
        self.assertEqual(core.import_presets(out, mine), [("export", u"PDF")])
        self.assertEqual(mine["name"], {})
        self.assertEqual(core.import_presets(out, mine), [])      # identical: nothing new
        mine["export"][u"PDF"] = {"pdfexport": False}
        self.assertEqual(core.import_presets(out, mine), [("export", u"PDF (2)")])
        self.assertEqual(mine["export"][u"PDF"], {"pdfexport": False})

    def test_import_one_part_only(self):
        out = self.path("all.json")
        core.save_presets(out, self.sample())
        self.assertEqual(core.file_kinds(out), ["name", "export"])
        mine = core.empty_presets()
        self.assertEqual(core.import_presets(out, mine, ("export",)), [("export", u"PDF")])
        self.assertEqual(mine["name"], {})

    def test_import_refuses_another_json_file(self):
        with open(self.path("other.json"), "w") as f:
            f.write('{"name": {}}')
        self.assertRaises(ValueError, core.import_presets, self.path("other.json"), core.empty_presets())


if __name__ in ("__main__", "<module>"):
    suite = unittest.TestSuite()
    for case in (SearchTests, PreviewTests, TokenTests, PresetTests):
        suite.addTests(unittest.TestLoader().loadTestsFromTestCase(case))
    unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
