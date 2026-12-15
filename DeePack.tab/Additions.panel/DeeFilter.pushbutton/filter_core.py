# -*- coding: utf-8 -*-
"""
filter_core
The logic of DeeFilter, with no Revit in it, so it is tested outside Revit
(tools/checks/test_filter_core.py) and runs the same under CPython and under
pyRevit's IronPython 2.7.

An element is reduced to a Rec: its id and the few facts the window filters
by (category, family, type, level, workset, phase, design option). Everything
else the user can filter on - any parameter - is read lazily through a
`value_of(eid, parameter_name)` callback the caller supplies, because reading
every parameter of every element up front would cost far more than the
filter is worth.

What matches (match_ids):
  - the element's (category, type) leaf is ticked in the Category / Type tree;
  - for each extra facet (level, workset, phase, design option) its value is
    ticked - a facet the user did not touch (None) lets everything through;
  - the parameter rules: all of them, or any one of them (state.match_any).
    A rule that is not finished yet (no parameter, or an operator that needs a
    value but has none) is ignored, so half-typing a rule never empties the
    result.
"""
import re

NONE_LABEL = u"(none)"

# extra facets, in the order the window lists them
FACETS = ("level", "workset", "phase", "design_option")
FACET_LABELS = {
    "level": u"Level",
    "workset": u"Workset",
    "phase": u"Phase created",
    "design_option": u"Design option",
}

# (key, text shown in the window)
OPERATORS = [
    ("equals", u"equals"),
    ("not_equals", u"does not equal"),
    ("contains", u"contains"),
    ("not_contains", u"does not contain"),
    ("begins", u"begins with"),
    ("ends", u"ends with"),
    ("empty", u"is empty"),
    ("not_empty", u"is not empty"),
    ("num_eq", u"= (number)"),
    ("gt", u"> (number)"),
    ("gte", u">= (number)"),
    ("lt", u"< (number)"),
    ("lte", u"<= (number)"),
]
OPERATOR_KEYS = [k for k, _ in OPERATORS]
NO_VALUE_OPS = ("empty", "not_empty")
NUMERIC_OPS = ("num_eq", "gt", "gte", "lt", "lte")


class Rec(object):
    """One element, reduced to what the filter needs."""
    __slots__ = ("eid", "category", "family", "type_name", "level", "workset",
                 "phase", "design_option")

    def __init__(self, eid, category, family=u"", type_name=u"", level=NONE_LABEL,
                 workset=NONE_LABEL, phase=NONE_LABEL, design_option=NONE_LABEL):
        self.eid = eid
        self.category = category
        self.family = family or u""
        self.type_name = type_name or u""
        self.level = level or NONE_LABEL
        self.workset = workset or NONE_LABEL
        self.phase = phase or NONE_LABEL
        self.design_option = design_option or NONE_LABEL


def type_label(family, type_name):
    """'Family : Type' as Revit's type selector shows it; just the type when
    the family adds nothing (system families such as Levels repeat it)."""
    family = (family or u"").strip()
    type_name = (type_name or u"").strip()
    if family and type_name and family != type_name:
        return u"{0} : {1}".format(family, type_name)
    return type_name or family or u"(no type)"


def type_key(rec):
    return (rec.category, type_label(rec.family, rec.type_name))


def natural_key(text):
    """'Level 2' sorts before 'Level 10'; case does not matter."""
    parts = re.split(r"(\d+)", text or u"")
    return [(int(p), u"") if p.isdigit() else (-1, p.lower()) for p in parts]


# ---------------------------------------------------------------- tree / facets
def build_tree(records):
    """[(category, count, [(label, key, count), ...]), ...] - categories A-Z,
    types A-Z inside each."""
    cats = {}
    for rec in records:
        key = type_key(rec)
        bucket = cats.setdefault(rec.category, {})
        bucket[key] = bucket.get(key, 0) + 1
    tree = []
    for cat in sorted(cats, key=natural_key):
        leaves = [(key[1], key, n) for key, n in cats[cat].items()]
        leaves.sort(key=lambda leaf: natural_key(leaf[0]))
        tree.append((cat, sum(n for _, _, n in leaves), leaves))
    return tree


def facet_values(records, facet):
    """[(value, count), ...] for one facet, naturally sorted, '(none)' last."""
    counts = {}
    for rec in records:
        value = getattr(rec, facet)
        counts[value] = counts.get(value, 0) + 1
    items = sorted(counts.items(), key=lambda kv: (kv[0] == NONE_LABEL, natural_key(kv[0])))
    return items


# ---------------------------------------------------------------- numbers
def parse_number(text, decimal=u"."):
    """The first number in a parameter's displayed text ('3 250 mm', '12.5 m',
    '1,200.5 m2'), or None. `decimal` is the locale's decimal separator; the
    other of . , (or a space between groups of three digits) is read as a
    thousands separator."""
    if text is None:
        return None
    text = u"{0}".format(text)
    # digit grouping with a space, '3 250 mm' (also the no-break spaces Revit uses)
    text = re.sub(u"(?<=\\d)[ \u00a0\u202f](?=\\d{3}(?!\\d))", u"", text)
    match = re.search(r"[-+]?\d[\d.,]*|[-+]?[.,]\d+", text)
    if not match:
        return None
    token = match.group(0)
    if decimal == u",":
        token = token.replace(u".", u"").replace(u",", u".")
    else:
        token = token.replace(u",", u"")
    try:
        return float(token)
    except ValueError:
        return None


# ---------------------------------------------------------------- rules
class Rule(object):
    """One parameter test: `param` <op> `value`."""
    __slots__ = ("param", "op", "value")

    def __init__(self, param, op, value=u""):
        self.param = (param or u"").strip()
        self.op = op
        self.value = value if value is not None else u""

    def is_active(self):
        if not self.param or self.op not in OPERATOR_KEYS:
            return False
        if self.op in NO_VALUE_OPS:
            return True
        if self.op in NUMERIC_OPS:
            return parse_number(self.value) is not None
        return self.value.strip() != u""


def rule_passes(rule, actual, decimal=u"."):
    """Does a parameter's displayed text `actual` satisfy `rule`? A parameter the
    element does not have is passed in as u"" - the same as an empty one."""
    actual = (actual or u"").strip()
    op = rule.op
    if op == "empty":
        return actual == u""
    if op == "not_empty":
        return actual != u""
    if op in NUMERIC_OPS:
        have = parse_number(actual, decimal)
        want = parse_number(rule.value, decimal)
        if have is None or want is None:
            return False
        if op == "num_eq":
            return abs(have - want) < 1e-9
        if op == "gt":
            return have > want
        if op == "gte":
            return have >= want
        if op == "lt":
            return have < want
        return have <= want
    a = actual.lower()
    b = rule.value.strip().lower()
    if op == "equals":
        return a == b
    if op == "not_equals":
        return a != b
    if op == "contains":
        return b in a
    if op == "not_contains":
        return b not in a
    if op == "begins":
        return a.startswith(b)
    if op == "ends":
        return a.endswith(b)
    return False


# ---------------------------------------------------------------- matching
class FilterState(object):
    """What the window currently asks for.

    types      set of (category, label) keys that are ticked, or None = all
    facets     {facet: set of ticked values or None}
    rules      list of Rule
    match_any  True: an element needs only ONE finished rule; False: all
    """

    def __init__(self, types=None, facets=None, rules=None, match_any=False, decimal=u"."):
        self.types = types
        self.facets = facets or {}
        self.rules = rules or []
        self.match_any = match_any
        self.decimal = decimal

    def active_rules(self):
        return [r for r in self.rules if r.is_active()]


def match_ids(records, state, value_of=None):
    """Ids of the records that pass `state`, in the order given."""
    keep = []
    for rec in records:
        if state.types is not None and type_key(rec) not in state.types:
            continue
        ok = True
        for facet, allowed in state.facets.items():
            if allowed is not None and getattr(rec, facet) not in allowed:
                ok = False
                break
        if ok:
            keep.append(rec)
    rules = state.active_rules()
    if not rules or value_of is None:
        return [rec.eid for rec in keep]
    out = []
    for rec in keep:
        results = (rule_passes(r, value_of(rec.eid, r.param), state.decimal) for r in rules)
        if (any(results) if state.match_any else all(results)):
            out.append(rec.eid)
    return out


def merge_ids(*lists):
    """The ids of all the lists, first appearance order, each once."""
    seen = set()
    out = []
    for ids in lists:
        for eid in ids:
            if eid not in seen:
                seen.add(eid)
                out.append(eid)
    return out


def summary_text(records, ids, limit=4):
    """'Walls 30, Doors 12, Windows 4 and 2 more categories' for the status line."""
    wanted = set(ids)
    counts = {}
    for rec in records:
        if rec.eid in wanted:
            counts[rec.category] = counts.get(rec.category, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], natural_key(kv[0])))
    shown = [u"{0} {1}".format(name, n) for name, n in ranked[:limit]]
    text = u", ".join(shown)
    extra = len(ranked) - limit
    if extra > 0:
        text += u" and {0} more categor{1}".format(extra, u"y" if extra == 1 else u"ies")
    return text
