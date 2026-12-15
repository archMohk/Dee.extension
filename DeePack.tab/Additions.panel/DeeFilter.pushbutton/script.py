# -*- coding: utf-8 -*-
"""
DeeFilter (Additions)
Filter the elements you have selected - by Category and Type first, then by as
many more things as you need - and keep the result: select it, add it to what
is already selected, or save it as a named selection.

The elements come from the Revit selection (or, with nothing selected, from the
active view). Each is reduced to a small record (filter_core.Rec): category,
family, type, level, workset, phase, design option. The window then shows

  - a tree Category -> "Family : Type", every node ticked with its element count;
  - extra filters (Level, Workset, Phase, Design option) - one drop-down each,
    listed only when the elements really have more than one value;
  - parameter rules: any instance or type parameter, with an operator
    (equals, contains, begins with, is empty, > a number ...), all rules or any.

and a live "N of M elements match". Every parameter value is read lazily - only
for the elements the cheap filters already let through, and once per element.

What it can do with the matches
  Select           the matches become THE Revit selection
  Add to selection the matches are added to the current Revit selection - change
                   the filters and click again to keep adding more
  Save / Add to saved / Load / Delete
                   named selections kept in the project as SelectionFilterElement
                   (the same thing Revit's Manage > Selection > Save / Load makes),
                   so they survive closing the window and the session. "Add to
                   saved" grows an existing one with the current matches.

Everything that changes the model (saving, adding to or deleting a saved
selection) is one transaction. Selecting changes nothing in the model.
"""
import os

import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
from System import TimeSpan
from System.Globalization import CultureInfo
from System.Collections.Generic import List
from System.Windows import (Visibility, Thickness, GridLength, GridUnitType, FontWeights)
from System.Windows.Controls import (CheckBox, TextBlock, TreeViewItem, ComboBox, TextBox, Button,
                                     Expander, StackPanel, Grid, ColumnDefinition, ScrollViewer,
                                     ScrollBarVisibility, Orientation)
from System.Windows.Input import Mouse, Cursors
from System.Windows.Threading import DispatcherTimer

from Autodesk.Revit.DB import (Element, ElementId, FilteredElementCollector, SelectionFilterElement,
                               Transaction, BuiltInParameter, StorageType)

from pyrevit import forms
import dee_branding
import dee_telemetry
dee_telemetry.check_access("DeeFilter")

from dee_ui import SafeProgress as _SafeProgress
from dee_ui import eid_int
import filter_core as core

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "ui.xaml")
_TITLE = "DeeFilter"

# Where an element's level lives when Element.LevelId is empty (walls take it
# from the base constraint, many families from the schedule level, ...).
# getattr: a name that this Revit release does not have is just skipped.
_LEVEL_PARAMS = [getattr(BuiltInParameter, n) for n in (
    "SCHEDULE_LEVEL_PARAM", "FAMILY_LEVEL_PARAM", "LEVEL_PARAM", "WALL_BASE_CONSTRAINT",
    "INSTANCE_REFERENCE_LEVEL_PARAM") if hasattr(BuiltInParameter, n)]

_DEBOUNCE_MS = 250
_MANY_LEAVES = 40          # more types than this and the tree starts collapsed


# ============================================================================
# Revit helpers
# ============================================================================
def _name(elem):
    """An element's name. Element.Name sometimes fails to resolve under
    IronPython's interop; Element.Name.GetValue is the workaround already used
    in DeeLevels / DeeGrid."""
    if elem is None:
        return u""
    try:
        return elem.Name or u""
    except Exception:
        pass
    try:
        return Element.Name.GetValue(elem) or u""
    except Exception:
        return u""


def _param_text(doc, param):
    """What a parameter shows in Revit's own Properties palette, as text."""
    try:
        if not param.HasValue:
            return u""
        storage = param.StorageType
        if storage == StorageType.String:
            return param.AsString() or u""
        text = param.AsValueString()
        if text:
            return text
        if storage == StorageType.Integer:
            return u"{0}".format(param.AsInteger())
        if storage == StorageType.Double:
            return u"{0}".format(param.AsDouble())
        if storage == StorageType.ElementId:
            return _name(doc.GetElement(param.AsElementId()))
    except Exception:
        pass
    return u""


class _ParamReader(object):
    """value(eid, name): the text of one parameter of one element, instance
    parameter first, then the type's. Read on demand and remembered."""

    def __init__(self, doc, eid_map):
        self.doc = doc
        self.eid_map = eid_map
        self._cache = {}

    def value(self, eid, name):
        key = (eid, name)
        try:
            return self._cache[key]
        except KeyError:
            pass
        text = self._read(eid, name)
        self._cache[key] = text
        return text

    def _read(self, eid, name):
        try:
            elem = self.doc.GetElement(self.eid_map[eid])
        except Exception:
            return u""
        if elem is None:
            return u""
        param = None
        try:
            param = elem.LookupParameter(name)
        except Exception:
            param = None
        if param is None:
            try:
                tid = elem.GetTypeId()
                if eid_int(tid) >= 0:
                    type_elem = self.doc.GetElement(tid)
                    if type_elem is not None:
                        param = type_elem.LookupParameter(name)
            except Exception:
                param = None
        return _param_text(self.doc, param) if param is not None else u""


class _Facts(object):
    """Turns an element into a core.Rec. The names of types, levels, worksets and
    phases are looked up once each and remembered - a selection of thousands of
    elements has a handful of each."""

    def __init__(self, doc):
        self.doc = doc
        self.workshared = bool(getattr(doc, "IsWorkshared", False))
        self._types = {}
        self._levels = {}
        self._worksets = {}
        self._phases = {}

    def record(self, elem):
        cat = elem.Category
        if cat is None:
            return None
        family, type_name = self._type(elem)
        return core.Rec(eid_int(elem.Id), _name(cat), family, type_name,
                        self._level(elem), self._workset(elem), self._phase(elem),
                        self._design_option(elem))

    def _type(self, elem):
        try:
            tid = elem.GetTypeId()
        except Exception:
            return u"", u""
        key = eid_int(tid)
        if key < 0:
            return u"", u""
        hit = self._types.get(key)
        if hit is None:
            type_elem = self.doc.GetElement(tid)
            family = u""
            try:
                family = type_elem.FamilyName or u""
            except Exception:
                pass
            hit = (family, _name(type_elem))
            self._types[key] = hit
        return hit

    def _level(self, elem):
        lid = None
        try:
            lid = elem.LevelId
        except Exception:
            lid = None
        if lid is None or eid_int(lid) < 0:
            lid = None
            for bip in _LEVEL_PARAMS:
                try:
                    param = elem.get_Parameter(bip)
                    if param is not None and param.HasValue:
                        pid = param.AsElementId()
                        if eid_int(pid) >= 0:
                            lid = pid
                            break
                except Exception:
                    pass
        if lid is None:
            return core.NONE_LABEL
        key = eid_int(lid)
        if key not in self._levels:
            self._levels[key] = _name(self.doc.GetElement(lid)) or core.NONE_LABEL
        return self._levels[key]

    def _workset(self, elem):
        if not self.workshared:
            return core.NONE_LABEL
        try:
            wid = elem.WorksetId
            key = wid.IntegerValue
        except Exception:
            return core.NONE_LABEL
        if key not in self._worksets:
            try:
                self._worksets[key] = self.doc.GetWorksetTable().GetWorkset(wid).Name
            except Exception:
                self._worksets[key] = core.NONE_LABEL
        return self._worksets[key]

    def _phase(self, elem):
        try:
            pid = elem.CreatedPhaseId
        except Exception:
            return core.NONE_LABEL
        key = eid_int(pid)
        if key < 0:
            return core.NONE_LABEL
        if key not in self._phases:
            self._phases[key] = _name(self.doc.GetElement(pid)) or core.NONE_LABEL
        return self._phases[key]

    def _design_option(self, elem):
        try:
            option = elem.DesignOption
        except Exception:
            return core.NONE_LABEL
        return (_name(option) or core.NONE_LABEL) if option is not None else u"Main Model"


# ============================================================================
# The window
# ============================================================================
class DeeFilterWindow(dee_branding.DeeBrandedWindow):
    def __init__(self, xaml_file, uidoc):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self.uidoc = uidoc
        self.doc = uidoc.Document
        self._ready = False
        self._records = []
        self._eid_map = {}              # int id -> ElementId
        self._reader = None
        self._param_names = None        # filled the first time a rule is added
        self._leaves = []               # tree leaves: {"item","cb","key","label","parent"}
        self._cats = []                 # tree categories: {"item","cb","name","leaves"}
        self._facets = {}               # facet -> {"expander","header","checks","label"}
        self._rules = []                # rows: {"grid","param","op","value"}
        self._matches = []              # int ids that match right now
        try:
            self._decimal = CultureInfo.CurrentCulture.NumberFormat.NumberDecimalSeparator or u"."
        except Exception:
            self._decimal = u"."

        self._timer = DispatcherTimer()
        self._timer.Interval = TimeSpan.FromMilliseconds(_DEBOUNCE_MS)
        self._timer.Tick += self._on_timer
        self.Closed += self._on_closed

        # Set in code, after every control exists: setting these in XAML would
        # fire their handlers while the window is still being built.
        self.match_mode_cb.Items.Add(u"all rules")
        self.match_mode_cb.Items.Add(u"any rule")
        self.match_mode_cb.SelectedIndex = 0
        self.match_mode_cb.SelectionChanged += self._queue_handler
        self.close_after_cb.IsChecked = True
        if getattr(self.doc, "IsFamilyDocument", False):
            for ctl in (self.saved_cb, self.save_b, self.add_saved_b, self.load_b, self.delete_b):
                ctl.IsEnabled = False
            self.saved_cb.ToolTip = u"Saved selections need a project - this is a family."
        else:
            self._refresh_saved()

        count = self._selection_count()
        if count:
            self.source_selection_rb.IsChecked = True
        else:
            self.source_view_rb.IsChecked = True
        self._ready = True
        self._load_source()
        if not count:
            self._say(u"Nothing was selected in Revit, so the active view is shown. Select elements and "
                      u"click Reload to filter just those.")

    # ------------------------------------------------------------------ small helpers
    def _say(self, text):
        self.status_tb.Text = text or u""

    def _fail(self, ex, what):
        self._say(u"{0} failed: {1}".format(what, ex))
        try:
            forms.alert(u"{0} failed.\n\n{1}".format(what, ex), title=_TITLE, warn_icon=True)
        except Exception:
            pass

    def _selection_count(self):
        try:
            return self.uidoc.Selection.GetElementIds().Count
        except Exception:
            return 0

    def _on_closed(self, sender, args):
        try:
            self._timer.Stop()
            Mouse.OverrideCursor = None
        except Exception:
            pass

    def close_click(self, sender, args):
        self.Close()

    # ------------------------------------------------------------------ the source
    def source_click(self, sender, args):
        if self._ready:
            self._load_source()

    def reload_click(self, sender, args):
        if self._ready:
            self._load_source()

    def _source_elements(self, from_view):
        if from_view:
            return list(FilteredElementCollector(self.doc, self.doc.ActiveView.Id)
                        .WhereElementIsNotElementType().ToElements())
        elements = []
        for eid in self.uidoc.Selection.GetElementIds():
            elem = self.doc.GetElement(eid)
            if elem is not None:
                elements.append(elem)
        return elements

    def _load_source(self):
        from_view = bool(self.source_view_rb.IsChecked)
        try:
            elements = self._source_elements(from_view)
        except Exception as ex:
            self._fail(ex, u"Reading the elements")
            return
        selected_now = self._selection_count()
        self.source_selection_rb.Content = u"Selected elements ({0})".format(selected_now)

        facts = _Facts(self.doc)
        records, eid_map = [], {}
        skipped = 0
        total = len(elements)
        finished = False
        with _SafeProgress(window=self, title=u"DeeFilter - reading elements {value} of {max_value}...",
                           cancellable=True) as pb:
            for i, elem in enumerate(elements):
                if i % 50 == 0:
                    pb.update_progress(i, total)
                try:
                    rec = facts.record(elem)
                except Exception:
                    rec = None
                if rec is None:
                    skipped += 1
                    continue
                records.append(rec)
                eid_map[rec.eid] = elem.Id
            finished = True

        self._records = records
        self._eid_map = eid_map
        self._reader = _ParamReader(self.doc, eid_map)
        self._param_names = None
        self._build_tree()
        self._build_facets()
        self._refill_rule_params()
        self._update_matches()

        where = u"the active view" if from_view else u"the selection"
        text = u"{0} element{1} read from {2}".format(len(records), u"" if len(records) == 1 else u"s", where)
        if skipped:
            text += u" ({0} without a category left out)".format(skipped)
        if not finished:
            text += u" - stopped early, only the first {0} of {1} are here".format(len(records) + skipped, total)
        self.source_tb.Text = text
        if not records:
            self._say(u"There is nothing to filter. Select some elements in Revit and click Reload, "
                      u"or pick the active view.")
        else:
            self._say(u"")

    # ------------------------------------------------------------------ category / type tree
    def _build_tree(self):
        self.tree.Items.Clear()
        self._leaves, self._cats = [], []
        data = core.build_tree(self._records)
        expand = sum(len(cat[2]) for cat in data) <= _MANY_LEAVES
        for cat, count, leaves in data:
            cat_cb = CheckBox()
            cat_cb.IsThreeState = True
            cat_cb.IsChecked = True
            cat_cb.FontWeight = FontWeights.SemiBold
            cat_cb.Content = u"{0}   ({1})".format(cat, count)
            cat_item = TreeViewItem()
            cat_item.Header = cat_cb
            cat_item.IsExpanded = expand
            node = {"item": cat_item, "cb": cat_cb, "name": cat, "leaves": []}
            cat_cb.Tag = node
            cat_cb.Click += self._cat_click
            for label, key, n in leaves:
                cb = CheckBox()
                cb.IsChecked = True
                cb.Content = u"{0}   ({1})".format(label, n)
                item = TreeViewItem()
                item.Header = cb
                leaf = {"item": item, "cb": cb, "key": key, "label": label, "parent": node}
                cb.Tag = leaf
                cb.Click += self._leaf_click
                cat_item.Items.Add(item)
                node["leaves"].append(leaf)
                self._leaves.append(leaf)
            self.tree.Items.Add(cat_item)
            self._cats.append(node)
        self.search_tb.Text = u""

    def _sync_category(self, node):
        states = set(bool(leaf["cb"].IsChecked) for leaf in node["leaves"])
        node["cb"].IsChecked = True if states == set([True]) else (False if states == set([False]) else None)

    def _cat_click(self, sender, args):
        node = sender.Tag
        target = sender.IsChecked is True       # a click that lands on "partly" means off
        for leaf in node["leaves"]:
            if leaf["item"].Visibility == Visibility.Visible:
                leaf["cb"].IsChecked = target
        self._sync_category(node)
        self._queue_update()

    def _leaf_click(self, sender, args):
        self._sync_category(sender.Tag["parent"])
        self._queue_update()

    def search_changed(self, sender, args):
        if not self._ready:
            return
        query = (self.search_tb.Text or u"").strip().lower()
        for node in self._cats:
            any_visible = False
            cat_hit = query in node["name"].lower()
            for leaf in node["leaves"]:
                show = (not query) or cat_hit or query in leaf["label"].lower()
                leaf["item"].Visibility = Visibility.Visible if show else Visibility.Collapsed
                any_visible = any_visible or show
            node["item"].Visibility = Visibility.Visible if any_visible else Visibility.Collapsed
            if query and any_visible:
                node["item"].IsExpanded = True

    def _visible_leaves(self):
        return [leaf for leaf in self._leaves
                if leaf["item"].Visibility == Visibility.Visible
                and leaf["parent"]["item"].Visibility == Visibility.Visible]

    def _set_visible_leaves(self, fn):
        for leaf in self._visible_leaves():
            leaf["cb"].IsChecked = fn(bool(leaf["cb"].IsChecked))
        for node in self._cats:
            self._sync_category(node)
        self._queue_update()

    def tree_all_click(self, sender, args):
        self._set_visible_leaves(lambda on: True)

    def tree_none_click(self, sender, args):
        self._set_visible_leaves(lambda on: False)

    def tree_invert_click(self, sender, args):
        self._set_visible_leaves(lambda on: not on)

    # ------------------------------------------------------------------ extra filters
    def _build_facets(self):
        self.facets_panel.Children.Clear()
        self._facets = {}
        for facet in core.FACETS:
            values = core.facet_values(self._records, facet)
            if len(values) < 2:
                continue
            body = StackPanel()
            body.Margin = Thickness(18, 4, 0, 4)
            bar = StackPanel()
            bar.Orientation = Orientation.Horizontal
            bar.Margin = Thickness(0, 0, 0, 4)
            for text, on in ((u"All", True), (u"None", False)):
                button = Button()
                button.Content = text
                button.Width = 50
                button.Height = 22
                button.Margin = Thickness(0, 0, 4, 0)
                button.Click += self._make_facet_setter(facet, on)
                bar.Children.Add(button)
            body.Children.Add(bar)
            scroll = ScrollViewer()
            scroll.MaxHeight = 190
            scroll.VerticalScrollBarVisibility = ScrollBarVisibility.Auto
            inner = StackPanel()
            checks = []
            for value, n in values:
                cb = CheckBox()
                cb.IsChecked = True
                cb.Content = u"{0}   ({1})".format(value, n)
                cb.Tag = facet
                cb.Margin = Thickness(0, 2, 0, 2)
                cb.Click += self._facet_click
                inner.Children.Add(cb)
                checks.append((cb, value))
            scroll.Content = inner
            body.Children.Add(scroll)
            header = TextBlock()
            expander = Expander()
            expander.Header = header
            expander.Content = body
            expander.Margin = Thickness(0, 0, 0, 6)
            self.facets_panel.Children.Add(expander)
            self._facets[facet] = {"expander": expander, "header": header, "checks": checks,
                                   "label": core.FACET_LABELS[facet]}
            self._refresh_facet_header(facet)
        if self._facets or not self._records:
            self.no_facets_tb.Visibility = Visibility.Collapsed
        else:
            self.no_facets_tb.Text = (u"These elements all share the same level, workset, phase and design "
                                      u"option, so there is nothing to filter on there.")
            self.no_facets_tb.Visibility = Visibility.Visible

    def _refresh_facet_header(self, facet):
        box = self._facets[facet]
        ticked = sum(1 for cb, _ in box["checks"] if cb.IsChecked)
        total = len(box["checks"])
        box["header"].Text = (u"{0}   (all {1})".format(box["label"], total) if ticked == total
                              else u"{0}   ({1} of {2} ticked)".format(box["label"], ticked, total))
        box["header"].FontWeight = FontWeights.Normal if ticked == total else FontWeights.Bold

    def _facet_click(self, sender, args):
        self._refresh_facet_header(sender.Tag)
        self._queue_update()

    def _make_facet_setter(self, facet, on):
        def handler(sender, args):
            for cb, _ in self._facets[facet]["checks"]:
                cb.IsChecked = on
            self._refresh_facet_header(facet)
            self._queue_update()
        return handler

    # ------------------------------------------------------------------ parameter rules
    def _ensure_param_names(self):
        """Every parameter name found on one example element of each type (its
        own and its type's) - the drop-down's list. Built the first time a rule
        is added, since reading parameters is the slow part."""
        if self._param_names is not None:
            return
        names, seen_types = set(), set()
        with _SafeProgress(window=self, title=u"DeeFilter - listing the parameters...",
                           indeterminate=True, cancellable=False):
            for rec in self._records:
                key = core.type_key(rec)
                if key in seen_types:
                    continue
                seen_types.add(key)
                try:
                    elem = self.doc.GetElement(self._eid_map[rec.eid])
                    sources = [elem]
                    if eid_int(elem.GetTypeId()) >= 0:
                        sources.append(self.doc.GetElement(elem.GetTypeId()))
                    for source in sources:
                        if source is None:
                            continue
                        for param in source.Parameters:
                            try:
                                names.add(param.Definition.Name)
                            except Exception:
                                pass
                except Exception:
                    continue
        self._param_names = sorted(names, key=core.natural_key)

    def _refill_rule_params(self):
        """After a Reload the example elements changed: refresh the lists."""
        if not self._rules:
            return
        self._ensure_param_names()
        for row in self._rules:
            text = row["param"].Text
            row["param"].Items.Clear()
            for name in self._param_names:
                row["param"].Items.Add(name)
            row["param"].Text = text

    def add_rule_click(self, sender, args):
        self._add_rule()

    def _add_rule(self):
        if not self._records:
            self._say(u"Read some elements first - there is nothing to make a rule for.")
            return
        self._ensure_param_names()
        grid = Grid()
        grid.Margin = Thickness(0, 0, 0, 4)
        for width in (GridLength(200), GridLength(150), GridLength(1, GridUnitType.Star), GridLength(30)):
            column = ColumnDefinition()
            column.Width = width
            grid.ColumnDefinitions.Add(column)

        param_cb = ComboBox()
        param_cb.IsEditable = True
        param_cb.ToolTip = u"Pick a parameter, or type its name."
        for name in self._param_names:
            param_cb.Items.Add(name)
        op_cb = ComboBox()
        for _, label in core.OPERATORS:
            op_cb.Items.Add(label)
        op_cb.SelectedIndex = 0
        op_cb.Margin = Thickness(6, 0, 0, 0)
        value_tb = TextBox()
        value_tb.Margin = Thickness(6, 0, 0, 0)
        value_tb.ToolTip = u"The value to compare with. Not case sensitive. Number tests read the number shown in the parameter."
        remove_b = Button()
        remove_b.Content = unichr(0xD7)         # the multiplication sign; kept out of the source text
        remove_b.Margin = Thickness(6, 0, 0, 0)
        remove_b.ToolTip = u"Remove this rule"
        for index, ctl in enumerate((param_cb, op_cb, value_tb, remove_b)):
            Grid.SetColumn(ctl, index)
            grid.Children.Add(ctl)

        row = {"grid": grid, "param": param_cb, "op": op_cb, "value": value_tb}
        param_cb.SelectionChanged += self._queue_handler
        param_cb.LostFocus += self._queue_handler
        op_cb.SelectionChanged += self._make_op_changed(row)
        value_tb.TextChanged += self._queue_handler
        remove_b.Click += self._make_rule_remover(row)
        self._rules.append(row)
        self.rules_panel.Children.Add(grid)
        param_cb.Focus()

    def _make_op_changed(self, row):
        def handler(sender, args):
            key = self._row_op(row)
            row["value"].IsEnabled = key not in core.NO_VALUE_OPS
            self._queue_update()
        return handler

    def _make_rule_remover(self, row):
        def handler(sender, args):
            self.rules_panel.Children.Remove(row["grid"])
            self._rules.remove(row)
            self._queue_update()
        return handler

    def _row_op(self, row):
        index = row["op"].SelectedIndex
        return core.OPERATOR_KEYS[index] if 0 <= index < len(core.OPERATOR_KEYS) else core.OPERATOR_KEYS[0]

    def _row_param(self, row):
        text = row["param"].Text
        if not text and row["param"].SelectedItem is not None:
            text = row["param"].SelectedItem
        return text or u""

    # ------------------------------------------------------------------ what matches
    def _queue_handler(self, sender, args):
        self._queue_update()

    def _queue_update(self):
        if not self._ready:
            return
        self._timer.Stop()
        self._timer.Start()

    def _on_timer(self, sender, args):
        self._timer.Stop()
        self._update_matches()

    def _state(self):
        ticked = set(leaf["key"] for leaf in self._leaves if leaf["cb"].IsChecked)
        types = None if len(ticked) == len(self._leaves) else ticked
        facets = {}
        for facet, box in self._facets.items():
            values = set(value for cb, value in box["checks"] if cb.IsChecked)
            facets[facet] = None if len(values) == len(box["checks"]) else values
        rules = [core.Rule(self._row_param(row), self._row_op(row), row["value"].Text or u"")
                 for row in self._rules]
        return core.FilterState(types=types, facets=facets, rules=rules,
                                match_any=(self.match_mode_cb.SelectedIndex == 1), decimal=self._decimal)

    def _update_matches(self):
        state = self._state()
        reading = bool(state.active_rules())
        if reading:
            Mouse.OverrideCursor = Cursors.Wait
        try:
            ids = core.match_ids(self._records, state, self._reader.value if self._reader else None)
        finally:
            if reading:
                Mouse.OverrideCursor = None
        self._matches = ids
        total = len(self._records)
        self.matches_tb.Text = u"{0} of {1} element{2} match".format(len(ids), total, u"" if total == 1 else u"s")
        self.detail_tb.Text = core.summary_text(self._records, ids)
        has = len(ids) > 0
        for ctl in (self.select_b, self.add_sel_b):
            ctl.IsEnabled = has
        if not getattr(self.doc, "IsFamilyDocument", False):
            for ctl in (self.save_b, self.add_saved_b):
                ctl.IsEnabled = has

    # ------------------------------------------------------------------ selecting
    def _id_list(self, ints, first=()):
        """A List[ElementId] of `first` (ElementIds) then the ints, each once."""
        out = List[ElementId]()
        seen = set()
        for eid in first:
            key = eid_int(eid)
            if key not in seen:
                seen.add(key)
                out.Add(eid)
        for key in ints:
            if key not in seen and key in self._eid_map:
                seen.add(key)
                out.Add(self._eid_map[key])
        return out

    def _set_selection(self, ids):
        """Select `ids` (a List[ElementId]) in Revit. Returns how many ended up
        selected; ids that are not visible in the active view are dropped if
        Revit refuses the whole list."""
        try:
            self.uidoc.Selection.SetElementIds(ids)
            kept = ids
        except Exception:
            visible = set(eid_int(i) for i in
                          FilteredElementCollector(self.doc, self.doc.ActiveView.Id).ToElementIds())
            kept = List[ElementId]()
            for eid in ids:
                if eid_int(eid) in visible:
                    kept.Add(eid)
            self.uidoc.Selection.SetElementIds(kept)
        try:
            self.uidoc.RefreshActiveView()
        except Exception:
            pass
        try:
            return self.uidoc.Selection.GetElementIds().Count      # what Revit really holds now
        except Exception:
            return kept.Count

    def _finish_selecting(self, text, ok=True):
        self._say(text)
        if ok and self.close_after_cb.IsChecked:
            self.Close()

    def select_click(self, sender, args):
        if not self._matches:
            return
        try:
            wanted = self._id_list(self._matches)
            kept = self._set_selection(wanted)
            note = u"" if kept == wanted.Count else u" ({0} not visible in this view were left out)".format(
                wanted.Count - kept)
            self._finish_selecting(u"Selected {0} element{1} in Revit{2}.".format(
                kept, u"" if kept == 1 else u"s", note))
        except Exception as ex:
            self._fail(ex, u"Selecting")

    def add_selection_click(self, sender, args):
        if not self._matches:
            return
        try:
            current = list(self.uidoc.Selection.GetElementIds())
            before = len(set(eid_int(i) for i in current))
            wanted = self._id_list(self._matches, current)
            kept = self._set_selection(wanted)
            added = max(0, kept - before)
            text = u"Added {0} element{1} - {2} selected in Revit now.".format(
                added, u"" if added == 1 else u"s", kept)
            if not self.close_after_cb.IsChecked:
                text += u" Change the filters and click again to add more."
            self._finish_selecting(text)
        except Exception as ex:
            self._fail(ex, u"Adding to the selection")

    # ------------------------------------------------------------------ saved selections
    def _saved_sets(self):
        """name -> SelectionFilterElement, for every saved selection in the project."""
        found = {}
        for elem in FilteredElementCollector(self.doc).OfClass(SelectionFilterElement):
            found[_name(elem)] = elem
        return found

    def _find_saved(self, text):
        """The saved selection called `text` (Revit treats names as unique
        whatever the case), or None."""
        wanted = (text or u"").strip().lower()
        if not wanted:
            return None
        for name, elem in self._saved_sets().items():
            if name.lower() == wanted:
                return elem
        return None

    def _refresh_saved(self, keep=None):
        text = keep if keep is not None else self.saved_cb.Text
        try:
            names = sorted(self._saved_sets().keys(), key=core.natural_key)
        except Exception:
            names = []
        self.saved_cb.Items.Clear()
        for name in names:
            self.saved_cb.Items.Add(name)
        self.saved_cb.Text = text or u""

    def _in_transaction(self, label, fn):
        t = Transaction(self.doc, u"DeeFilter - {0}".format(label))
        t.Start()
        try:
            result = fn()
            t.Commit()
            return result
        except Exception:
            try:
                t.RollBack()
            except Exception:
                pass
            raise

    def _saved_name(self):
        name = (self.saved_cb.Text or u"").strip()
        if not name:
            self._say(u"Type a name for the saved selection first.")
            self.saved_cb.Focus()
        return name

    def save_click(self, sender, args):
        name = self._saved_name()
        if not name or not self._matches:
            return
        try:
            existing = self._find_saved(name)
            wanted = self._id_list(self._matches)
            if existing is not None:
                held = existing.GetElementIds().Count
                if forms.alert(u"A saved selection called '{0}' already exists with {1} element{2}.\n\n"
                               u"Replace them with these {3}?".format(
                                   _name(existing), held, u"" if held == 1 else u"s", wanted.Count),
                               title=_TITLE, options=[u"Replace", u"Cancel"]) != u"Replace":
                    return

            def save():
                target = existing if existing is not None else SelectionFilterElement.Create(self.doc, name)
                target.SetElementIds(wanted)
                return _name(target)
            saved_as = self._in_transaction(u"save selection", save)
            self._refresh_saved(saved_as)
            self._say(u"Saved {0} element{1} as '{2}'. Pick it again any time and click Load, or find it in "
                      u"Revit under Manage - Selection - Load.".format(
                          wanted.Count, u"" if wanted.Count == 1 else u"s", saved_as))
        except Exception as ex:
            self._fail(ex, u"Saving the selection")

    def add_saved_click(self, sender, args):
        name = self._saved_name()
        if not name or not self._matches:
            return
        try:
            existing = self._find_saved(name)
            if existing is None:
                self._say(u"There is no saved selection called '{0}' yet - click Save to create it.".format(name))
                return
            held = list(existing.GetElementIds())
            before = len(set(eid_int(i) for i in held))
            combined = self._id_list(self._matches, held)
            self._in_transaction(u"add to saved selection", lambda: existing.SetElementIds(combined))
            added = combined.Count - before
            self._say(u"Added {0} element{1} to '{2}' - it holds {3} now. Change the filters and click again "
                      u"to add more.".format(added, u"" if added == 1 else u"s", _name(existing), combined.Count))
        except Exception as ex:
            self._fail(ex, u"Adding to the saved selection")

    def load_click(self, sender, args):
        name = self._saved_name()
        if not name:
            return
        try:
            existing = self._find_saved(name)
            if existing is None:
                self._say(u"There is no saved selection called '{0}'.".format(name))
                return
            alive = List[ElementId]()
            for eid in existing.GetElementIds():
                if self.doc.GetElement(eid) is not None:
                    alive.Add(eid)
            if alive.Count == 0:
                self._say(u"'{0}' holds no elements that still exist.".format(_name(existing)))
                return
            kept = self._set_selection(alive)
            gone = existing.GetElementIds().Count - alive.Count
            note = u""
            if gone:
                note += u" ({0} deleted since)".format(gone)
            if kept < alive.Count:
                note += u" ({0} not visible in this view were left out)".format(alive.Count - kept)
            self._finish_selecting(u"Selected {0} element{1} from '{2}'{3}.".format(
                kept, u"" if kept == 1 else u"s", _name(existing), note))
        except Exception as ex:
            self._fail(ex, u"Loading the saved selection")

    def delete_click(self, sender, args):
        name = self._saved_name()
        if not name:
            return
        try:
            existing = self._find_saved(name)
            if existing is None:
                self._say(u"There is no saved selection called '{0}'.".format(name))
                return
            shown = _name(existing)
            if forms.alert(u"Delete the saved selection '{0}'?\n\nThe elements in it are not touched.".format(shown),
                           title=_TITLE, options=[u"Delete", u"Cancel"]) != u"Delete":
                return
            self._in_transaction(u"delete saved selection", lambda: self.doc.Delete(existing.Id))
            self._refresh_saved(u"")
            self._say(u"Deleted the saved selection '{0}'.".format(shown))
        except Exception as ex:
            self._fail(ex, u"Deleting the saved selection")


def main():
    uidoc = __revit__.ActiveUIDocument
    if uidoc is None:
        forms.alert(u"Open a Revit project first.", title=_TITLE)
        return
    window = DeeFilterWindow(_XAML_FILE, uidoc)
    window.ShowDialog()


main()
