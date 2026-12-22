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


def folder_lines(pairs, roots):
    """The folders an export will create, with a file count on each.
    `pairs` is [(folder, file name)], `roots` the format folders ([""] when
    the output is not split)."""
    counts = {}
    for folder, _name in pairs:
        counts[folder] = counts.get(folder, 0) + 1
    lines = []
    for root in roots:
        if root:
            lines.append(root + os.sep)
        for folder in sorted(counts, key=lambda f: f.lower()):
            lines.append(u"{0}{1}  ({2})".format(
                u"    " if root else u"", folder or u"(output folder)", counts[folder]))
    return lines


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


def import_presets(path, presets):
    """Adds the file's presets to `presets` and returns [(kind, name)] of
    what was added. An existing preset is never replaced: a different one
    with the same name comes in as "name (2)"."""
    data = read_json(path)
    if not isinstance(data, dict) or data.get("format") != PRESET_FORMAT:
        raise ValueError("this is not a DeePrinter preset file")
    added = []
    for kind, entries in _clean(data).items():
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
