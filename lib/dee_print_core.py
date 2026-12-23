# -*- coding: utf-8 -*-
"""The Revit-free part of DeePrinter: searching by parameter value, the
folder preview, repeated file names and the preset file.

No Revit and no WPF here: tools/checks/test_print_core.py runs it on its
own. Works on IronPython 2.7 and CPython. A "row" is a dict of
{parameter name: the value as text}.
"""
import io
import json
import os

PRESET_KINDS = ("name", "folder", "export")
PRESET_FORMAT = "DeePrinter presets"


# ── search ────────────────────────────────────────────────────────────────

def matches(row, query, chips):
    """True when `row` passes the typed query and the picked filters.

    Every word of the query must be found in some value of the row (not
    necessarily the same one). `chips` is [(parameter, value)]: two values
    of one parameter mean either, two parameters mean both."""
    wanted = {}
    for name, value in chips:
        wanted.setdefault(name, []).append(value)
    for name in wanted:
        if row.get(name, u"") not in wanted[name]:
            return False
    values = [v.lower() for v in row.values()]
    for word in (query or u"").lower().split():
        if not any(word in v for v in values):
            return False
    return True


def suggestions(rows, query, limit=12):
    """[(parameter, value, how many rows)] for every value containing the
    typed text, most common first."""
    text = (query or u"").strip().lower()
    if not text:
        return []
    counts = {}
    for row in rows:
        for name, value in row.items():
            if value and text in value.lower():
                key = (name, value)
                counts[key] = counts.get(key, 0) + 1
    found = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0][0].lower(), kv[0][1].lower()))
    return [(k[0], k[1], n) for k, n in found[:limit]]


# ── output preview ────────────────────────────────────────────────────────

def repeated_names(pairs):
    """How many (folder, file name) pairs occur more than once. Windows file
    names ignore case, so this does too."""
    counts = {}
    for folder, name in pairs:
        key = (folder.lower(), name.lower())
        counts[key] = counts.get(key, 0) + 1
    return sum(1 for n in counts.values() if n > 1)


def folder_tree(pairs, roots, extension=u"", limit=400):
    """The folders an export will create with the files inside each, as
    lines of text. `pairs` is [(folder, file name)], `roots` the format
    folders ([""] when the output is not split). Long exports are cut off
    after `limit` file lines and say how many are not shown."""
    files = {}
    for folder, name in pairs:
        files.setdefault(folder, []).append(name)
    lines, shown, hidden = [], 0, 0
    for root in roots:
        if root:
            lines.append(root + os.sep)
        indent = u"    " if root else u""
        for folder in sorted(files, key=lambda f: f.lower()):
            lines.append(u"{0}{1}  ({2})".format(
                indent, folder or u"(output folder)", len(files[folder])))
            for name in files[folder]:
                if shown < limit:
                    lines.append(u"{0}    {1}{2}".format(indent, name, extension))
                    shown += 1
                else:
                    hidden += 1
    if hidden:
        lines.append(u"... and {0} more file(s)".format(hidden))
    return lines


# ── file name parts ───────────────────────────────────────────────────────
# A file name is saved as a flat token list: parameters (and date/time) with
# separator tokens between them. The window shows it as parts with one
# editable separator in each gap.

SEPARATOR_CHARS = (u"_", u"-", u".", u" ", u";", u"")
SEPARATOR_CHOICES = (u"_", u"-", u" ", u".", u" - ", u"")


def split_tokens(values):
    """(lead, parts, separators, tail): len(separators) is one less than
    len(parts); lead and tail are separators outside the first and last."""
    lead, parts, separators, pending = u"", [], [], u""
    for value in values:
        if value in SEPARATOR_CHARS:
            pending += value
        else:
            if parts:
                separators.append(pending)
            else:
                lead = pending
            parts.append(value)
            pending = u""
    if not parts:
        return pending, [], [], u""
    return lead, parts, separators, pending


def join_tokens(lead, parts, separators, tail):
    """The reverse of split_tokens: back to the flat token list."""
    values = list(lead)
    for i, part in enumerate(parts):
        if i:
            gap = separators[i - 1]
            values.extend(list(gap) if gap else [u""])
        values.append(part)
    values.extend(list(tail))
    return values


def next_separator(current):
    if current not in SEPARATOR_CHOICES:
        return SEPARATOR_CHOICES[0]
    return SEPARATOR_CHOICES[(SEPARATOR_CHOICES.index(current) + 1) % len(SEPARATOR_CHOICES)]


# ── presets ───────────────────────────────────────────────────────────────

def empty_presets():
    return dict((kind, {}) for kind in PRESET_KINDS)


def _clean(data):
    """Only the known kinds, each {name: settings dict}."""
    result = empty_presets()
    for kind in PRESET_KINDS:
        entries = data.get(kind) if isinstance(data, dict) else None
        if isinstance(entries, dict):
            for name, settings in entries.items():
                if isinstance(settings, dict):
                    result[kind][name] = settings
    return result


def read_json(path):
    with open(path, "rb") as f:
        return json.loads(f.read().decode("utf-8-sig"))


def load_presets(path):
    """The saved presets; empty when there is no file yet. A file that is
    there but unreadable raises, so it is never silently written over."""
    if not os.path.isfile(path):
        return empty_presets()
    return _clean(read_json(path))


def write_json(path, data):
    """UTF-8 JSON. ensure_ascii=False on purpose: IronPython 2.7's ASCII
    escaping fails on non-English text."""
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False)
    with io.open(path, "wb") as f:
        f.write(text.encode("utf-8"))


def save_presets(path, presets):
    data = _clean(presets)
    data["format"] = PRESET_FORMAT
    write_json(path, data)


def export_presets(path, presets, picked):
    """Writes the ticked presets, [(kind, name)], to a file to share."""
    chosen = empty_presets()
    for kind, name in picked:
        chosen[kind][name] = presets[kind][name]
    save_presets(path, chosen)


def file_kinds(path):
    """The parts that a preset file holds presets for."""
    data = _preset_file(path)
    return [kind for kind in PRESET_KINDS if data[kind]]


def _preset_file(path):
    data = read_json(path)
    if not isinstance(data, dict) or data.get("format") != PRESET_FORMAT:
        raise ValueError("this is not a DeePrinter preset file")
    return _clean(data)


def import_presets(path, presets, kinds=PRESET_KINDS):
    """Adds the file's presets to `presets` and returns [(kind, name)] of
    what was added, taking only the parts in `kinds`. An existing preset is
    never replaced: a different one
    with the same name comes in as "name (2)"."""
    data = _preset_file(path)
    added = []
    for kind in kinds:
        entries = data[kind]
        for name in sorted(entries):
            settings = entries[name]
            new_name, n = name, 2
            while new_name in presets[kind] and presets[kind][new_name] != settings:
                new_name = u"{0} ({1})".format(name, n)
                n += 1
            if new_name not in presets[kind]:
                presets[kind][new_name] = settings
                added.append((kind, new_name))
    return added
