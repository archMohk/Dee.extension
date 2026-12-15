# -*- coding: utf-8 -*-
"""Tests for DeeFilter's logic (Additions.panel/DeeFilter.pushbutton/
filter_core.py). No Revit needed, and it runs in both interpreters:

    python tools/checks/test_filter_core.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_filter_core.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "DeePack.tab", "Additions.panel", "DeeFilter.pushbutton"))
import filter_core as FC  # noqa: E402


def rec(eid, category, family, type_name, level=u"Level 1", workset=u"Shell", phase=u"New Construction",
        design_option=u"Main Model"):
    return FC.Rec(eid, category, family, type_name, level, workset, phase, design_option)


RECS = [
    rec(1, u"Walls", u"Basic Wall", u"Generic - 200mm", u"Level 1"),
    rec(2, u"Walls", u"Basic Wall", u"Generic - 200mm", u"Level 2"),
    rec(3, u"Walls", u"Basic Wall", u"Exterior - Brick", u"Level 1", u"Facade"),
    rec(4, u"Doors", u"Single-Flush", u"0915 x 2134mm", u"Level 1"),
    rec(5, u"Doors", u"Single-Flush", u"0915 x 2134mm", u"Level 10"),
    rec(6, u"Doors", u"Double-Glass", u"1830 x 2134mm", u"Level 2", u"Facade", u"Existing"),
    rec(7, u"Levels", u"Level", u"Level", FC.NONE_LABEL, FC.NONE_LABEL, FC.NONE_LABEL, FC.NONE_LABEL),
]

# parameter values by (eid, parameter name), as the window would read them
PARAMS = {
    (1, u"Mark"): u"W1", (2, u"Mark"): u"W2", (3, u"Mark"): u"",
    (4, u"Mark"): u"D1", (5, u"Mark"): u"D2",
    (1, u"Length"): u"3 250 mm", (2, u"Length"): u"1,200.5 mm", (3, u"Length"): u"900 mm",
    (4, u"Fire Rating"): u"60 min", (6, u"Fire Rating"): u"",
}


def value_of(eid, name):
    return PARAMS.get((eid, name), u"")


class TypeLabel(unittest.TestCase):
    def test_family_and_type(self):
        self.assertEqual(FC.type_label(u"Basic Wall", u"Generic - 200mm"), u"Basic Wall : Generic - 200mm")

    def test_same_name_not_repeated(self):
        self.assertEqual(FC.type_label(u"Level", u"Level"), u"Level")

    def test_missing_parts(self):
        self.assertEqual(FC.type_label(u"", u"Only Type"), u"Only Type")
        self.assertEqual(FC.type_label(u"Only Family", u""), u"Only Family")
        self.assertEqual(FC.type_label(u"", u""), u"(no type)")
        self.assertEqual(FC.type_label(None, None), u"(no type)")


class Sorting(unittest.TestCase):
    def test_natural(self):
        names = [u"Level 10", u"Level 2", u"level 1", u"Level 1B"]
        self.assertEqual(sorted(names, key=FC.natural_key), [u"level 1", u"Level 1B", u"Level 2", u"Level 10"])

    def test_mixed_digits_and_text_compare(self):
        sorted([u"10", u"a", u"", u"A2", u"2A"], key=FC.natural_key)


class Tree(unittest.TestCase):
    def test_categories_and_counts(self):
        tree = FC.build_tree(RECS)
        self.assertEqual([c[0] for c in tree], [u"Doors", u"Levels", u"Walls"])
        by_cat = dict((c[0], c) for c in tree)
        self.assertEqual(by_cat[u"Walls"][1], 3)
        self.assertEqual(by_cat[u"Doors"][1], 3)

    def test_leaves_per_type(self):
        walls = [c for c in FC.build_tree(RECS) if c[0] == u"Walls"][0]
        leaves = dict((label, n) for label, _, n in walls[2])
        self.assertEqual(leaves, {u"Basic Wall : Generic - 200mm": 2, u"Basic Wall : Exterior - Brick": 1})
        self.assertEqual([label for label, _, _ in walls[2]],
                         [u"Basic Wall : Exterior - Brick", u"Basic Wall : Generic - 200mm"])

    def test_same_type_name_in_two_categories_stays_apart(self):
        recs = [rec(1, u"Walls", u"A", u"T"), rec(2, u"Floors", u"A", u"T")]
        self.assertEqual(len(set(FC.type_key(r) for r in recs)), 2)

    def test_empty(self):
        self.assertEqual(FC.build_tree([]), [])


class Facets(unittest.TestCase):
    def test_levels_natural_with_none_last(self):
        values = FC.facet_values(RECS, "level")
        self.assertEqual([v for v, _ in values], [u"Level 1", u"Level 2", u"Level 10", FC.NONE_LABEL])
        self.assertEqual(dict(values)[u"Level 1"], 3)

    def test_blank_becomes_none_label(self):
        r = FC.Rec(9, u"Walls", level=u"", workset=None)
        self.assertEqual(r.level, FC.NONE_LABEL)
        self.assertEqual(r.workset, FC.NONE_LABEL)


class Numbers(unittest.TestCase):
    def test_plain_and_units(self):
        self.assertEqual(FC.parse_number(u"900 mm"), 900.0)
        self.assertEqual(FC.parse_number(u"12.5 m"), 12.5)
        self.assertEqual(FC.parse_number(u"-3.5"), -3.5)

    def test_space_grouped_thousands(self):
        self.assertEqual(FC.parse_number(u"3 250 mm"), 3250.0)
        self.assertEqual(FC.parse_number(u"3\u00a0250 mm"), 3250.0)
        self.assertEqual(FC.parse_number(u"1 200 x 2 134"), 1200.0)
        self.assertEqual(FC.parse_number(u"Level 2"), 2.0)

    def test_thousands_separators(self):
        self.assertEqual(FC.parse_number(u"1,200.5 mm"), 1200.5)
        self.assertEqual(FC.parse_number(u"1.200,5 mm", u","), 1200.5)
        self.assertEqual(FC.parse_number(u"1,5 m", u","), 1.5)

    def test_no_number(self):
        self.assertIsNone(FC.parse_number(u"abc"))
        self.assertIsNone(FC.parse_number(u""))
        self.assertIsNone(FC.parse_number(None))


class Rules(unittest.TestCase):
    def passes(self, op, value, actual, decimal=u"."):
        return FC.rule_passes(FC.Rule(u"P", op, value), actual, decimal)

    def test_text_operators_ignore_case(self):
        self.assertTrue(self.passes("equals", u"w1", u"W1"))
        self.assertFalse(self.passes("equals", u"w", u"W1"))
        self.assertTrue(self.passes("not_equals", u"w", u"W1"))
        self.assertTrue(self.passes("contains", u"EXTERIOR", u"Basic Wall : Exterior"))
        self.assertTrue(self.passes("not_contains", u"glass", u"Single-Flush"))
        self.assertTrue(self.passes("begins", u"basic", u"Basic Wall"))
        self.assertTrue(self.passes("ends", u"wall", u"Basic Wall"))
        self.assertFalse(self.passes("begins", u"wall", u"Basic Wall"))

    def test_empty_operators(self):
        self.assertTrue(self.passes("empty", u"", u""))
        self.assertTrue(self.passes("empty", u"", u"   "))
        self.assertFalse(self.passes("empty", u"", u"W1"))
        self.assertTrue(self.passes("not_empty", u"", u"W1"))
        self.assertFalse(self.passes("not_empty", u"", None))

    def test_numeric_operators_read_the_number_in_the_text(self):
        self.assertTrue(self.passes("num_eq", u"900", u"900 mm"))
        self.assertFalse(self.passes("num_eq", u"900", u"900.5 mm"))
        self.assertTrue(self.passes("gt", u"1000", u"3 250 mm"))
        self.assertTrue(self.passes("gt", u"1000", u"3250 mm"))
        self.assertTrue(self.passes("gte", u"3250", u"3250 mm"))
        self.assertTrue(self.passes("lt", u"1000", u"900 mm"))
        self.assertTrue(self.passes("lte", u"900", u"900 mm"))
        self.assertFalse(self.passes("lt", u"900", u"900 mm"))

    def test_numeric_with_no_number_fails(self):
        self.assertFalse(self.passes("gt", u"1", u"none"))
        self.assertFalse(self.passes("lt", u"1", u""))

    def test_numeric_locale(self):
        self.assertTrue(self.passes("gt", u"1,2", u"1,5 m", u","))
        self.assertFalse(self.passes("gt", u"1,6", u"1,5 m", u","))

    def test_is_active(self):
        self.assertFalse(FC.Rule(u"", "equals", u"x").is_active())
        self.assertFalse(FC.Rule(u"Mark", "equals", u"").is_active())
        self.assertFalse(FC.Rule(u"Mark", "equals", u"   ").is_active())
        self.assertTrue(FC.Rule(u"Mark", "equals", u"W1").is_active())
        self.assertTrue(FC.Rule(u"Mark", "empty", u"").is_active())
        self.assertFalse(FC.Rule(u"Length", "gt", u"abc").is_active())
        self.assertTrue(FC.Rule(u"Length", "gt", u"12").is_active())
        self.assertFalse(FC.Rule(u"Mark", "no_such_op", u"x").is_active())


class Matching(unittest.TestCase):
    def ids(self, state):
        return FC.match_ids(RECS, state, value_of)

    def test_no_restriction_keeps_everything(self):
        self.assertEqual(self.ids(FC.FilterState()), [1, 2, 3, 4, 5, 6, 7])

    def test_category_and_type(self):
        keys = set([(u"Walls", u"Basic Wall : Generic - 200mm"), (u"Doors", u"Single-Flush : 0915 x 2134mm")])
        self.assertEqual(self.ids(FC.FilterState(types=keys)), [1, 2, 4, 5])

    def test_nothing_ticked_means_nothing(self):
        self.assertEqual(self.ids(FC.FilterState(types=set())), [])

    def test_a_facet_narrows(self):
        state = FC.FilterState(facets={"level": set([u"Level 1"])})
        self.assertEqual(self.ids(state), [1, 3, 4])

    def test_facets_combine(self):
        state = FC.FilterState(facets={"level": set([u"Level 1", u"Level 2"]), "workset": set([u"Facade"])})
        self.assertEqual(self.ids(state), [3, 6])

    def test_untouched_facet_none_lets_everything_through(self):
        state = FC.FilterState(facets={"level": None, "workset": set([u"Facade"])})
        self.assertEqual(self.ids(state), [3, 6])

    def test_types_and_facet_and_rule_together(self):
        keys = set([(u"Walls", u"Basic Wall : Generic - 200mm"), (u"Walls", u"Basic Wall : Exterior - Brick")])
        state = FC.FilterState(types=keys, facets={"level": set([u"Level 1"])},
                               rules=[FC.Rule(u"Mark", "not_empty", u"")])
        self.assertEqual(self.ids(state), [1])

    def test_rules_all(self):
        state = FC.FilterState(rules=[FC.Rule(u"Mark", "begins", u"D"), FC.Rule(u"Mark", "contains", u"2")])
        self.assertEqual(self.ids(state), [5])

    def test_rules_any(self):
        state = FC.FilterState(rules=[FC.Rule(u"Mark", "equals", u"D1"), FC.Rule(u"Mark", "equals", u"W2")],
                               match_any=True)
        self.assertEqual(self.ids(state), [2, 4])

    def test_unfinished_rules_are_ignored(self):
        state = FC.FilterState(rules=[FC.Rule(u"Mark", "equals", u""), FC.Rule(u"", "equals", u"x")])
        self.assertEqual(self.ids(state), [1, 2, 3, 4, 5, 6, 7])

    def test_unfinished_rule_does_not_spoil_a_finished_one(self):
        state = FC.FilterState(rules=[FC.Rule(u"Mark", "equals", u"W1"), FC.Rule(u"Mark", "contains", u"")])
        self.assertEqual(self.ids(state), [1])

    def test_missing_parameter_counts_as_empty(self):
        state = FC.FilterState(rules=[FC.Rule(u"Fire Rating", "empty", u"")], types=set([(u"Doors", u"Double-Glass : 1830 x 2134mm")]))
        self.assertEqual(self.ids(state), [6])
        state = FC.FilterState(rules=[FC.Rule(u"Does Not Exist", "not_empty", u"")])
        self.assertEqual(self.ids(state), [])

    def test_numeric_rule_through_matching(self):
        state = FC.FilterState(rules=[FC.Rule(u"Length", "gt", u"1000")])
        self.assertEqual(self.ids(state), [1, 2])   # "3 250 mm" and "1,200.5 mm"

    def test_without_a_reader_rules_are_skipped(self):
        state = FC.FilterState(rules=[FC.Rule(u"Mark", "equals", u"W1")])
        self.assertEqual(FC.match_ids(RECS, state, None), [1, 2, 3, 4, 5, 6, 7])

    def test_reader_only_called_for_elements_that_pass_the_cheap_filters(self):
        calls = []

        def reader(eid, name):
            calls.append(eid)
            return u""
        state = FC.FilterState(types=set([(u"Doors", u"Double-Glass : 1830 x 2134mm")]),
                               rules=[FC.Rule(u"Mark", "empty", u"")])
        FC.match_ids(RECS, state, reader)
        self.assertEqual(calls, [6])

    def test_all_rules_stop_at_the_first_failure(self):
        calls = []

        def reader(eid, name):
            calls.append(name)
            return u"x"
        state = FC.FilterState(rules=[FC.Rule(u"A", "equals", u"nope"), FC.Rule(u"B", "equals", u"x")])
        FC.match_ids(RECS[:1], state, reader)
        self.assertEqual(calls, [u"A"])


class Helpers(unittest.TestCase):
    def test_merge_ids(self):
        self.assertEqual(FC.merge_ids([3, 1, 2], [2, 4], [], [1, 5]), [3, 1, 2, 4, 5])

    def test_summary_text(self):
        text = FC.summary_text(RECS, [1, 2, 3, 4, 6, 7])
        self.assertEqual(text, u"Walls 3, Doors 2, Levels 1")

    def test_summary_text_truncates(self):
        recs = [rec(i, u"Cat {0}".format(i), u"F", u"T") for i in range(1, 8)]
        text = FC.summary_text(recs, range(1, 8), limit=3)
        self.assertTrue(text.endswith(u"and 4 more categories"))
        recs = [rec(i, u"Cat {0}".format(i), u"F", u"T") for i in range(1, 3)]
        self.assertTrue(FC.summary_text(recs, [1, 2], limit=1).endswith(u"and 1 more category"))


if __name__ in ("__main__", "<module>"):
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
