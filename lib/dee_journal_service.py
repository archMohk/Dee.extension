# -*- coding: utf-8 -*-
"""
dee_journal_service
Everything behind DeeJournal (Health panel): finds Revit's journal files,
turns one into a plain-English list of actions, and works out which
journals belong to which Revit file.

There is no Revit API in this module on purpose - a journal is just a text
file, so the parser runs (and is tested) outside Revit as well as inside it.
Python 2.7 / IronPython safe: no f-strings, no py3-only calls.

--------------------------------------------------------------------
What a journal is
--------------------------------------------------------------------
Revit writes one journal per session to
    %LOCALAPPDATA%\\Autodesk\\Revit\\Autodesk Revit <year>\\Journals\\journal.NNNN.txt
and keeps writing to it while Revit runs. A journal is a VBScript-looking
text: comment lines (start with an apostrophe, the 'C / 'E / 'H ones carry a
timestamp) and Jrn.* statements, which may continue over several lines with
a trailing underscore. Most of it is mouse movement and memory counters; the
parts that say WHAT the user did are:

    Jrn.Command "Ribbon", "Create a new project , ID_FILE_NEW_CHOOSE_TEMPLATE"
    Jrn.Data "Transaction Successful", "Delete Selection"      (a model edit)
    Jrn.RibbonEvent "Execute external command:CustomCtrl_%...%DeePack%Cloud%X:id"
    Jrn.PushButton "Modal , New Project , Dialog_Revit_NewProject", "OK, IDOK"
    Jrn.Data "TaskDialogResult", "<message>", "Yes", "IDYES"
    Jrn.Directive "ProjToPage", "[doc]", "Floor Plan: Level 1"  (view shown)
    ' [Jrn.WpfEvent.<Window>.<control>] Rvt.Attr.Action: Click()  (add-in UI)

Everything else is counted (mouse / keys) but not listed.

--------------------------------------------------------------------
Which file does a journal belong to
--------------------------------------------------------------------
The journal names the active document as Jrn.Directive "DocSymbol",
"[<title>]". A cloud model's symbol is its cache file name, a GUID, so the
journal's "ModelPath Created ... \\{<guid>}<name>.rvt" lines are used to turn
that GUID back into the model's real name. scan_header() reads only that
much (fast, cached in %APPDATA%\\Dee\\journal_index.json); match_tokens()
and journal_matches() compare it with the files open in Revit now.

Nothing here writes to a journal or to the model.
"""
import datetime
import io
import json
import os
import re

KIND_EDIT = "edit"
KIND_COMMAND = "command"
KIND_TOOL = "tool"
KIND_ADDIN = "addin"
KIND_DIALOG = "dialog"
KIND_MESSAGE = "message"
KIND_WARNING = "warning"
KIND_VIEW = "view"
KIND_FILE = "file"
KIND_SESSION = "session"
KIND_RIBBON = "ribbon"
KIND_SELECT = "select"

KIND_LABELS = {
    KIND_EDIT: "Model edit",
    KIND_COMMAND: "Command",
    KIND_TOOL: "Add-in tool",
    KIND_ADDIN: "Add-in window",
    KIND_DIALOG: "Dialog",
    KIND_MESSAGE: "Message",
    KIND_WARNING: "Warning",
    KIND_VIEW: "View",
    KIND_FILE: "File",
    KIND_SESSION: "Session",
    KIND_RIBBON: "Ribbon",
    KIND_SELECT: "Selection",
}

# The filter list in the window: label -> the kinds it shows (None = all).
GROUPS = [
    ("All actions", None),
    ("Model edits", (KIND_EDIT,)),
    ("Commands", (KIND_COMMAND, KIND_RIBBON)),
    ("Add-in tools and windows", (KIND_TOOL, KIND_ADDIN)),
    ("Dialogs and messages", (KIND_DIALOG, KIND_MESSAGE)),
    ("Warnings and errors", (KIND_WARNING,)),
    ("Views", (KIND_VIEW,)),
    ("Files and session", (KIND_FILE, KIND_SESSION)),
]

_MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
           "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}

_SOURCE_LABELS = {
    "Ribbon": "the ribbon",
    "KeyboardShortcut": "a keyboard shortcut",
    "AccelKey": "a key press",
    "Internal": "inside Revit",
    "ProjectBrowser": "the Project Browser",
    "SystemMenu": "the application menu",
    "QuickAccess": "the Quick Access toolbar",
    "ContextMenu": "a right-click menu",
}

# Commands that are bookkeeping rather than something the user chose.
_MINOR_COMMAND_IDS = ("ID_CANCEL_EDITOR", "ID_DISPLAY_PROFILE_DIALOG")

# Jrn.Data keys that carry no readable action.
_IGNORED_DATA = frozenset([
    "ViewManipPanFlag", "ViewManipZoomFlag", "ViewManipRotateFlag",
    "ViewManipRotate", "Restricted Propagation", "JournalDefaultTemplate",
    "JournalDefaultViewDiscipline", "DroppedMouseAction", "Control",
    "BrowserStateFlag", "APIStringStringMapJournalData", "RtfData",
])

_DIALOG_STATEMENTS = frozenset([
    "PushButton", "ComboBox", "CheckBox", "RadioButton", "Edit", "ListBox",
    "TreeCtrl", "TabCtrl", "Slider", "Spin", "Button", "EditBox",
])
_COUNTED_ONLY = {
    "MouseMove": "mouse", "Wheel": "mouse", "LButtonDown": "mouse",
    "LButtonUp": "mouse", "MButtonDown": "mouse", "MButtonUp": "mouse",
    "RButtonDown": "mouse", "RButtonUp": "mouse", "MButtonDblClk": "mouse",
    "LButtonDblClk": "mouse", "Key": "keys",
}

_STRING_RE = re.compile(r'"((?:[^"]|"")*)"')
_WPF_RE = re.compile(
    r"Wpf(?:Window|Popup)\((?:[^,)]*,)?([^)]*)\)\.(\w+)\((?:\d+),([^)]*)\)\.(\w+)\((.*)\)\s*$")
_WPF_ATTR_RE = re.compile(r"Rvt\.Attr\.(\w+):\s*(.*?)(?=\s+Rvt\.Attr\.\w+:|\s*$)")
# The name must not start with a dot: some lines read "\{guid}.rvt" with no name
# at all, and would otherwise overwrite the real one with ".rvt".
_MODELPATH_RE = re.compile(
    r'ModelPath Created:.*?Path = "[^"]*\\\{([0-9A-Fa-f-]{36})\}([^"\\{}.][^"\\{}]*?)(?:\.rv[tf])?"')
_DOCSYMBOL_RE = re.compile(r'"DocSymbol"\s*,\s*"\[([^\]"]*)\]"')
_SLOG_RE = re.compile(r'SLOG \$\w+ [\d-]+ [\d:.]+ >([A-Za-z:_]+)\s*(?:"([^"]*)")?')
_GUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

MAX_RAW_LINES = 14
COLLAPSE_SECONDS = 90


# ======================================================================
# reading
# ======================================================================
def _decode(data):
    """Journals are written in the Windows ANSI code page (Revit does not
    write UTF-8), but a path or add-in name can still hold anything, so try
    UTF-8 first and fall back rather than guess the code page.

    Not "isinstance(data, bytes)": under IronPython 2.7 that is False for
    what open(path, 'rb').read() returns, and the text then comes back as
    undecoded UTF-8 bytes. A Python 3 str has no .decode, which is how
    "already text" is told apart."""
    if not hasattr(data, "decode"):
        return data
    try:
        return data.decode("utf-8")
    except Exception:
        pass
    for name in _ansi_names():
        try:
            return data.decode(name, "replace")
        except Exception:
            continue
    return data.decode("latin-1", "replace")


def _ansi_names():
    names = []
    try:
        import clr  # noqa: F401  (only importable inside IronPython)
        from System.Text import Encoding
        names.append("cp%d" % Encoding.Default.CodePage)
    except Exception:
        pass
    names.append("cp1252")
    return names


def read_text(path):
    """The whole journal as text. Revit has the current journal open for
    writing, which is fine for a plain read."""
    with open(path, "rb") as f:
        return _decode(f.read())


# ======================================================================
# files on disk
# ======================================================================
def _local_appdata():
    return os.environ.get("LOCALAPPDATA") or os.path.join(
        os.path.expanduser("~"), "AppData", "Local")


def journal_roots():
    """[(version, folder)] for every Revit version that has a Journals
    folder on this PC, newest version first."""
    base = os.path.join(_local_appdata(), "Autodesk", "Revit")
    found = []
    try:
        names = os.listdir(base)
    except Exception:
        return found
    for name in names:
        m = re.match(r"^Autodesk Revit (\d{4})$", name)
        folder = os.path.join(base, name, "Journals")
        if m and os.path.isdir(folder):
            found.append((m.group(1), folder))
    found.sort(key=lambda t: t[0], reverse=True)
    return found


class JournalFile(object):
    """One journal on disk. The cheap facts come from the file system; the
    rest (started, files, finished) is filled in by scan_header()."""

    def __init__(self, path):
        self.path = path
        self.name = os.path.basename(path)
        try:
            st = os.stat(path)
            self.size = st.st_size
            self.mtime = st.st_mtime
        except Exception:
            self.size = 0
            self.mtime = 0
        self.scanned = False
        self.started = None
        self.started_text = ""
        self.build = ""
        self.finished = False
        self.docs = []          # readable names of the documents it opened
        self.tokens = []        # lower-case names to match against open files
        self.is_current = False
        self.is_match = False
        self.state_text = ""
        self.files_text = ""
        self.size_text = size_text(self.size)
        self.when_text = _fmt_dt(datetime.datetime.fromtimestamp(self.mtime)
                                 if self.mtime else None)
        self.sort_key = self.mtime


def list_journals(folder):
    """Every journal.NNNN.txt in the folder, newest first."""
    result = []
    try:
        names = os.listdir(folder)
    except Exception:
        return result
    for name in names:
        low = name.lower()
        if low.startswith("journal.") and low.endswith(".txt"):
            result.append(JournalFile(os.path.join(folder, name)))
    result.sort(key=lambda j: (j.mtime, j.name), reverse=True)
    return result


def size_text(n):
    if n >= 1024 * 1024:
        return "{0:.1f} MB".format(n / (1024.0 * 1024.0))
    return "{0:.0f} KB".format(max(n, 1) / 1024.0)


# ======================================================================
# timestamps
# ======================================================================
def parse_stamp(text):
    """'08-Dec-2026 11:12:14.103' -> datetime, or None."""
    try:
        text = text.strip()
        day, mon, rest = text.split("-", 2)
        year, clock = rest.split(" ", 1)
        hh, mm, ss = clock.split(":")
        sec, _, ms = ss.partition(".")
        return datetime.datetime(int(year), _MONTHS[mon.lower()], int(day), int(hh),
                                 int(mm), int(sec), int((ms + "000")[:3]) * 1000)
    except Exception:
        return None


_MONTH_NAMES = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
                "Nov", "Dec")


def _stamp_text(dt):
    """datetime -> the journal's own 'dd-Mon-yyyy hh:mm:ss.mmm' form, with
    English month names whatever the PC's language (strftime would localise
    them and parse_stamp could not read them back)."""
    if dt is None:
        return ""
    return "{0:02d}-{1}-{2:04d} {3:02d}:{4:02d}:{5:02d}.{6:03d}".format(
        dt.day, _MONTH_NAMES[dt.month - 1], dt.year, dt.hour, dt.minute, dt.second,
        dt.microsecond // 1000)


def _short_stamp(dt, with_date):
    """'11:16:50', or '09 Dec 11:16:50' when the journal spans several days.
    English month names (like _stamp_text) so the column reads the same on
    every PC."""
    if dt is None:
        return ""
    clock = "{0:02d}:{1:02d}:{2:02d}".format(dt.hour, dt.minute, dt.second)
    if with_date:
        return "{0:02d} {1} {2}".format(dt.day, _MONTH_NAMES[dt.month - 1], clock)
    return clock


def _fmt_dt(dt, with_date=True):
    if dt is None:
        return ""
    return dt.strftime("%d %b %Y %H:%M:%S" if with_date else "%H:%M:%S")


def format_time(dt, with_date=True):
    """'08 Dec 2026 11:12:14' (or just the clock time) for the window."""
    return _fmt_dt(dt, with_date)


def duration_text(a, b):
    if a is None or b is None or b < a:
        return ""
    secs = int((b - a).total_seconds())
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h:
        return "{0} h {1:02d} min".format(h, m)
    if m:
        return "{0} min {1:02d} s".format(m, s)
    return "{0} s".format(s)


# ======================================================================
# wording
# ======================================================================
def _unq(s):
    return s.replace('""', '"')


def _unescape_name(name):
    """Model names inside a cloud path are URL-encoded ('%20' for a space)."""
    return re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), name)


def _comment_stamp(s):
    """(letter, 'dd-Mon-yyyy hh:mm:ss.mmm') for a timestamped comment line
    ('C / 'E / 'H, sometimes written with a space after the apostrophe)."""
    c = s[1:2]
    if c in ("C", "E", "H") and s[2:3] == " ":
        return c, s[3:27]
    if c == " " and s[2:3] in ("C", "E", "H") and s[3:4] == " ":
        return s[2:3], s[4:28]
    return None, None


def _strings(text):
    return [_unq(m.group(1)) for m in _STRING_RE.finditer(text)]


_ID_WORDS = (("prjbrowser", "project browser"),)


def _pretty_id(cmd_id):
    """ID_PRJBROWSER_RENAME -> 'Project browser rename', for commands Revit
    gave no description for."""
    name = cmd_id
    if name.upper().startswith("ID_"):
        name = name[3:]
    name = name.replace("_", " ").strip().lower()
    for old, new in _ID_WORDS:
        name = name.replace(old, new)
    return name[:1].upper() + name[1:] if name else cmd_id


def _clean_dialog_title(title):
    """Some dialogs are titled '{[guid.rvt]}{3D View: x}' (document, view):
    keep the readable part."""
    t = re.sub(r"\{\[[^\]]*\]\}", "", title).strip()
    if t.startswith("{") and t.endswith("}"):
        t = t[1:-1]
    return t or title


def _split_command(text):
    """'Create a new project , ID_FILE_NEW' -> ('Create a new project', 'ID_FILE_NEW')."""
    idx = text.rfind(" , ")
    if idx >= 0:
        return text[:idx].strip(), text[idx + 3:].strip()
    idx = text.rfind(",")
    if idx >= 0 and text[idx + 1:].strip().upper().startswith(("ID_", "CUSTOMCTRL")):
        return text[:idx].strip(), text[idx + 1:].strip()
    return text.strip(), ""


def _pretty_window(name):
    return name.replace("_", " ").replace("  ", " ").strip()


def _tool_from_ribbon(text):
    """'Execute external command:CustomCtrl_%CustomCtrl_%DeePack%Cloud%DeeX:cmd_id'
    -> ('DeeX', 'DeePack > Cloud')."""
    body = text[len("Execute external command:"):]
    ctrl = body.rsplit(":", 1)[0] if ":" in body else body
    parts = [p for p in ctrl.split("%") if p and not p.startswith("CustomCtrl_")]
    if not parts:
        return body.strip() or "external command", ""
    return parts[-1], " > ".join(parts[:-1])


class Entry(object):
    """One readable action. Plain attributes so a WPF grid can bind them."""

    def __init__(self, n, time, kind, title, detail="", doc="", view="", line=0,
                 raw="", minor=False):
        self.n = n
        self.time = time
        self.end_time = None
        self.kind = kind
        self.title = title
        self.detail = detail
        self.doc = doc
        self.view = view
        self.line = line
        self.raw = raw
        self.minor = minor
        self.count = 1
        self.refresh()

    def refresh(self):
        """The text the grid shows. Called again after a merge."""
        self.kind_key = self.kind
        self.kind_label = KIND_LABELS.get(self.kind, self.kind)
        self.time_text = _short_stamp(self.time, getattr(self, "show_date", False))
        self.title_text = self.title if self.count <= 1 else "{0}  x{1}".format(
            self.title, self.count)
        where = [p for p in (self.doc, self.view) if p]
        self.where_text = "  >  ".join(where)
        self.minor_key = "minor" if self.minor else ""
        self.line_text = str(self.line) if self.line else ""


class Journal(object):
    """A parsed journal: header facts, the readable entries, some counters."""

    def __init__(self, path=""):
        self.path = path
        self.name = os.path.basename(path) if path else ""
        self.size = 0
        self.started = None
        self.ended = None
        self.finished = False
        self.running = False
        self.release = ""
        self.build = ""
        self.user = ""
        self.docs = []
        self.entries = []
        self.stats = {"mouse": 0, "keys": 0, "lines": 0}
        self.counts = {}

    def state_text(self):
        if self.running:
            return "Running now"
        if self.finished:
            return "Closed normally"
        return "No normal exit recorded (crash, force-close, or still open elsewhere)"

    def summary_lines(self):
        lines = []
        span = duration_text(self.started, self.ended)
        if self.started and self.ended:
            same_day = self.started.date() == self.ended.date()
            when = "{0} to {1}".format(_fmt_dt(self.started), _fmt_dt(self.ended, not same_day))
        else:
            when = "time unknown"
        lines.append("{0}{1}".format(when, "  ({0})".format(span) if span else ""))
        bits = []
        if self.release:
            bits.append("Revit " + self.release)
        if self.user:
            bits.append("user " + self.user)
        bits.append(self.state_text())
        lines.append("  |  ".join(bits))
        return lines

    def counts_text(self):
        order = (KIND_EDIT, KIND_COMMAND, KIND_TOOL, KIND_ADDIN, KIND_DIALOG,
                 KIND_WARNING, KIND_VIEW, KIND_FILE)
        bits = []
        for k in order:
            n = self.counts.get(k, 0)
            if n:
                bits.append("{0} {1}".format(n, KIND_LABELS[k].lower() + ("s" if n != 1 else "")))
        return "  |  ".join(bits) if bits else "No actions recorded"


# ======================================================================
# the parser
# ======================================================================
def parse_file(path, running=False, collapse=True):
    j = parse_text(read_text(path), path=path, collapse=collapse)
    j.running = running
    try:
        j.size = os.path.getsize(path)
    except Exception:
        pass
    return j


def parse_text(text, path="", collapse=True):
    lines = text.splitlines()
    j = Journal(path)
    j.stats["lines"] = len(lines)
    entries = j.entries
    friendly = {}            # model guid (lower) -> readable name
    docs_seen = []           # document symbols in order of first sight
    state = {"doc": "", "view": "", "ts": "", "ts_line": ""}
    last_any_ts = [""]

    def stamp():
        return parse_stamp(state["ts"]) if state["ts"] else None

    def nice_doc(symbol):
        key = symbol.strip()
        low = key.lower()
        if low.endswith(".rvt") or low.endswith(".rfa"):
            low = low[:-4]
        if low in friendly:
            return friendly[low]
        return key[:-4] if key.lower().endswith((".rvt", ".rfa")) else key

    def add(kind, title, detail="", line=0, raw="", minor=False):
        e = Entry(len(entries) + 1, stamp(), kind, title, detail,
                  state["doc"], state["view"], line, raw, minor)
        entries.append(e)
        return e

    def raw_of(first_line_no, phys):
        out = []
        if state["ts_line"]:
            out.append(state["ts_line"])
        out.extend(phys[:MAX_RAW_LINES])
        if len(phys) > MAX_RAW_LINES:
            out.append("   ... ({0} more lines)".format(len(phys) - MAX_RAW_LINES))
        return "\n".join(out)

    def set_view(doc_symbol, view_name, line_no, raw):
        doc = nice_doc(doc_symbol)
        changed_doc = doc != state["doc"]
        changed_view = view_name != state["view"] or changed_doc
        if doc_symbol and doc_symbol not in docs_seen:
            docs_seen.append(doc_symbol)
        state["doc"] = doc
        state["view"] = view_name
        if changed_view and view_name:
            add(KIND_VIEW, view_name,
                "Showed the view \"{0}\"{1}.".format(
                    view_name, " in " + doc if doc else ""), line_no, raw)

    n = len(lines)
    i = 0
    while i < n:
        ln = lines[i]
        s = ln.strip()
        i += 1
        if not s:
            continue
        first = s[0]

        # ---------------------------------------------------- comment lines
        if first == "'":
            c, ts = _comment_stamp(s)
            if c:
                last_any_ts[0] = ts
                if c != "C":
                    state["ts"] = ts
                    state["ts_line"] = s[:60]
                    continue
                low = s
                if "recording journal file" in low:
                    if "started" in low:
                        j.started = parse_stamp(ts)
                    elif "finished" in low:
                        j.finished = True
                    continue
                if "File: Open" in low:
                    state["ts"] = ts
                    state["ts_line"] = s[:60]
                    add(KIND_FILE, "Opening a file",
                        "Revit started opening a document. The document's own entry "
                        "follows once Revit has loaded it.", i, raw_of(i, [s]), True)
                continue
            if s.startswith("' [Jrn.WpfEvent."):
                _wpf_event(s, i, add, state, raw_of)
                continue
            if "ModelPath Created" in s:
                m = _MODELPATH_RE.search(s)
                if m:
                    friendly[m.group(1).lower()] = _unescape_name(m.group(2)).strip()
                continue
            if "SLOG " in s and ">" in s:
                m = _SLOG_RE.search(s)
                if m:
                    _slog_event(m, i, add, raw_of, s, nice_doc)
                continue
            if s.startswith("' Build:"):
                j.build = s[8:].strip()
            elif s.startswith("' Release:"):
                j.release = s[10:].strip()
            continue

        # ---------------------------------------------------- statements
        if not s.startswith("Jrn."):
            continue
        name_end = s.find(" ", 4)
        name = s[4:name_end] if name_end > 0 else s[4:]
        if name in _COUNTED_ONLY:
            j.stats[_COUNTED_ONLY[name]] += 1
            continue
        if name in ("Size", "Grid", "PropertiesPalette"):
            continue

        start_line = i
        phys = [ln.rstrip()]
        joined = s
        while joined.endswith("_") and i < n:
            nxt = lines[i]
            phys.append(nxt.rstrip())
            joined = joined[:-1].rstrip() + " " + nxt.strip()
            i += 1
        body = joined[len("Jrn." + name):].strip()
        args = _strings(body)

        if name == "Command":
            _command(args, start_line, add, entries, state, raw_of, phys)
        elif name == "Data":
            _data(args, start_line, add, entries, state, raw_of, phys)
        elif name == "Directive":
            _directive(args, j, start_line, add, set_view, state, raw_of, phys, nice_doc,
                       docs_seen)
        elif name == "Activate":
            if len(args) >= 2:
                set_view(args[0].strip("[]"), args[1], start_line, raw_of(start_line, phys))
        elif name == "RibbonEvent":
            _ribbon(args, start_line, add, raw_of, phys)
        elif name == "AddInEvent":
            _addin_event(args, start_line, add, state, raw_of, phys)
        elif name in _DIALOG_STATEMENTS:
            _dialog(name, args, start_line, add, raw_of, phys)
        elif name == "Browser":
            _browser(args, start_line, add, raw_of, phys)

    j.ended = parse_stamp(last_any_ts[0]) or j.started
    j.docs = [nice_doc(d) for d in docs_seen]
    if collapse:
        j.entries = collapse_repeats(entries)
        for k, e in enumerate(j.entries):
            e.n = k + 1
    for e in j.entries:
        if not e.minor:
            j.counts[e.kind] = j.counts.get(e.kind, 0) + e.count
    # The session's own start and end, so the history has both ends.
    head = Entry(0, j.started, KIND_SESSION, "Revit session started",
                 "Revit began recording this journal." + (
                     "  Release {0}.".format(j.release) if j.release else ""),
                 "", "", 1, "")
    j.entries.insert(0, head)
    if j.finished:
        j.entries.append(Entry(0, j.ended, KIND_SESSION, "Revit session ended",
                               "Revit closed normally and finished the journal.", "", "",
                               n, ""))
    # A journal left running overnight spans days: then every time carries its
    # date, or 11:16 listed above 23:27 looks out of order.
    multi_day = bool(j.started and j.ended and j.started.date() != j.ended.date())
    for k, e in enumerate(j.entries):
        e.n = k + 1
        if multi_day:
            e.show_date = True
            e.refresh()
    return j


# ---------------------------------------------------------------- handlers
def _command(args, line_no, add, entries, state, raw_of, phys):
    if len(args) < 2:
        return
    source, text = args[0], args[1]
    desc, cmd_id = _split_command(text)
    if not desc:
        desc = _pretty_id(cmd_id) if cmd_id else "(unnamed command)"
    via = _SOURCE_LABELS.get(source, source or "Revit")
    minor = (cmd_id in _MINOR_COMMAND_IDS) or source == "Internal"
    detail = "You ran \"{0}\" from {1}.".format(desc, via)
    if cmd_id:
        detail += "\nCommand id: " + cmd_id
    add(KIND_COMMAND, desc, detail, line_no, raw_of(line_no, phys), minor)


def _data(args, line_no, add, entries, state, raw_of, phys):
    if not args:
        return
    key = args[0]
    rest = args[1:]
    raw = raw_of(line_no, phys)
    if key in _IGNORED_DATA:
        return
    if key.startswith("Transaction "):
        status = key[len("Transaction "):].strip()
        name = rest[0] if rest else "(unnamed transaction)"
        ok = status.lower().startswith("success")
        detail = ("Revit saved the change \"{0}\" into the model (one undo step).".format(name)
                  if ok else
                  "Revit did not finish the change \"{0}\" - transaction {1}.".format(
                      name, status.lower()))
        e = add(KIND_EDIT if ok else KIND_WARNING, name if ok else "{0} - {1}".format(name, status),
                detail, line_no, raw)
        _fold_command_into(e, entries)
        return
    if key == "TaskDialogResult":
        message = rest[0] if rest else ""
        answer = rest[1] if len(rest) > 1 else ""
        short = " ".join(message.split())
        title = (short[:110] + "...") if len(short) > 112 else short
        add(KIND_MESSAGE, title or "Revit message",
            "Revit showed a message:\n{0}\n\nYou answered: {1}".format(short, answer or "(no answer)"),
            line_no, raw)
        return
    if key in ("Error dialog", "Mini warning dialog"):
        what = rest[0] if rest else ""
        add(KIND_WARNING, "Revit showed a warnings dialog" + (": " + what if what else ""),
            "Revit listed {0}. Open the Warnings dialog in Revit for the items.".format(
                what or "some warnings"), line_no, raw)
        return
    if key == "Interrupt":
        add(KIND_MESSAGE, "Revit reminder: " + (rest[0] if rest else "interrupt"),
            "Revit interrupted work to show a reminder.", line_no, raw, True)
        return
    if key == "Selection action":
        add(KIND_SELECT, "Selection " + (rest[0].lower() if rest else "changed"),
            "The selection in the model changed.", line_no, raw, True)
        return
    if key == "File Name":
        path = ""
        for a in reversed(rest):
            if a and a not in ("IDOK", "IDCANCEL"):
                path = a
                break
        if path:
            add(KIND_FILE, "File chosen: " + os.path.basename(path.replace("/", "\\")),
                "A file dialog was confirmed with:\n" + path, line_no, raw)
        return
    if len(rest) >= 1 and not key.startswith("ViewManip"):
        add(KIND_DIALOG, key, "Revit recorded the setting \"{0}\" = {1}".format(
            key, ", ".join(rest)), line_no, raw, True)


def _fold_command_into(edit, entries):
    """A command that immediately produced this edit is the same action - show
    one row, not 'Delete the selection' and 'Delete Selection'."""
    if len(entries) < 2:
        return
    prev = entries[-2]
    if prev.kind == KIND_COMMAND and not prev.minor:
        edit.detail = "{0}\nStarted by the command \"{1}\".".format(edit.detail, prev.title)
        edit.raw = prev.raw + "\n" + edit.raw
        edit.line = prev.line or edit.line
        if prev.time is not None:
            edit.time = prev.time
            edit.refresh()
        del entries[-2]


def _directive(args, j, line_no, add, set_view, state, raw_of, phys, nice_doc, docs_seen):
    if not args:
        return
    key = args[0]
    if key == "DocSymbol" and len(args) > 1:
        symbol = args[1].strip("[]")
        first_sight = bool(symbol) and symbol not in docs_seen
        if first_sight:
            docs_seen.append(symbol)
        doc = nice_doc(symbol)
        if doc != state["doc"]:
            state["doc"] = doc
            state["view"] = ""
        if first_sight:
            add(KIND_FILE, "Document opened: " + doc,
                "Revit made the document \"{0}\" active for the first time in this "
                "session.".format(doc), line_no, raw_of(line_no, phys))
    elif key in ("ProjToPage", "WindowSize") and len(args) > 2:
        set_view(args[1].strip("[]"), args[2], line_no, raw_of(line_no, phys))
    elif key == "Username" and len(args) > 1:
        j.user = args[1]
    elif key == "Version" and len(args) > 1 and not j.release:
        j.release = args[1]


def _ribbon(args, line_no, add, raw_of, phys):
    if not args:
        return
    text = args[0]
    raw = raw_of(line_no, phys)
    if text.startswith("Execute external command:"):
        tool, where = _tool_from_ribbon(text)
        detail = "You clicked the add-in button \"{0}\"{1}.".format(
            tool, " ({0})".format(where) if where else "")
        add(KIND_TOOL, tool, detail, line_no, raw)
    elif text.startswith("TabActivated:"):
        add(KIND_RIBBON, "Ribbon tab: " + text.split(":", 1)[1],
            "You switched to a ribbon tab.", line_no, raw, True)
    elif text.startswith("ModelBrowserIsOpenChangedEvent:"):
        opened = text.split(":", 1)[1].strip().lower() == "open"
        add(KIND_RIBBON, "Project Browser " + ("opened" if opened else "closed"),
            "The Project Browser was shown or hidden.", line_no, raw, True)
    else:
        add(KIND_RIBBON, "Ribbon: " + text, "A ribbon event was recorded.", line_no, raw, True)


def _addin_event(args, line_no, add, state, raw_of, phys):
    if len(args) < 2:
        return
    m = _WPF_RE.search(args[1])
    raw = raw_of(line_no, phys)
    if not m:
        add(KIND_ADDIN, args[1][:120], "An add-in window event was recorded.", line_no, raw, True)
        return
    window, ctype, cname, action, arg = [g.strip() for g in m.groups()]
    _add_window_action(add, state, window, ctype, cname, action, arg, line_no, raw)


def _wpf_event(s, line_no, add, state, raw_of):
    attrs = dict((k, v.strip()) for k, v in _WPF_ATTR_RE.findall(s))
    window = attrs.get("WindowName", "")
    if not window:
        return
    action = attrs.get("Action", "")
    verb = action.split("(", 1)[0]
    arg = action[len(verb) + 1:].rstrip(")") if "(" in action else ""
    _add_window_action(add, state, window, attrs.get("ControlType", ""),
                       attrs.get("ControlName", ""), verb, arg, line_no, raw_of(line_no, [s]))


def _add_window_action(add, state, window, ctype, cname, action, arg, line_no, raw):
    # Revit logs one click twice, 1 ms apart: an AddInEvent statement and a
    # WpfEvent comment. The same control and action within 2 s is one event.
    key = (cname.lower(), action.lower())
    now = parse_stamp(state["ts"]) if state["ts"] else None
    last = state.get("addin")
    state["addin"] = (key, now)
    if last and last[0] == key and now is not None and last[1] is not None:
        if abs((now - last[1]).total_seconds()) <= 2:
            return
    wname = _pretty_window(window)
    ctrl = cname.replace("_", " ").strip() or ctype
    clicked = action.lower().startswith("click")
    if clicked:
        title = "{0}: clicked {1}".format(wname, ctrl)
        detail = "In the add-in window \"{0}\" you clicked \"{1}\".".format(wname, ctrl)
    else:
        what = "{0} {1}".format(action, arg).strip()
        title = "{0}: {1} - {2}".format(wname, ctrl, what)
        detail = "In the add-in window \"{0}\", control \"{1}\": {2}.".format(wname, ctrl, what)
    add(KIND_ADDIN, title, detail, line_no, raw, not clicked)


def _dialog(name, args, line_no, add, raw_of, phys):
    if not args:
        return
    head = [p.strip() for p in args[0].split(" , ")]
    title = head[1] if len(head) > 1 else (head[0] if head else "dialog")
    if title.startswith("Dialog_"):
        title = title[7:].replace("_", " ")
    title = _clean_dialog_title(title)
    raw = raw_of(line_no, phys)
    if name == "PushButton":
        label = args[1].split(",")[0].strip() if len(args) > 1 else "a button"
        add(KIND_DIALOG, "{0}: {1}".format(title, label),
            "In the dialog \"{0}\" you pressed {1}.".format(title, label), line_no, raw)
        return
    parts = [a for a in args[1:] if a]
    control = parts[0].replace("Control_Revit_", "").replace("_", " ") if parts else ""
    value = parts[-1] if len(parts) > 1 else ""
    add(KIND_DIALOG, "{0}: {1}{2}".format(title, control, " = " + value if value else ""),
        "In the dialog \"{0}\" a setting changed: {1}.".format(title, ", ".join(parts)),
        line_no, raw, True)


def _browser(args, line_no, add, raw_of, phys):
    if not args:
        return
    action = args[0]
    path = ""
    for a in reversed(args[1:]):
        if "\\" in a and not a.startswith("Control;"):
            path = a
            break
    if action in ("LButtonDblClk", "SelChange") and path:
        verb = "opened" if action == "LButtonDblClk" else "selected"
        add(KIND_VIEW if action == "LButtonDblClk" else KIND_SELECT,
            "Project Browser: {0} {1}".format(verb, path.split("\\")[-1]),
            "In the Project Browser you {0} \"{1}\".".format(verb, path), line_no,
            raw_of(line_no, phys), action != "LButtonDblClk")


def _slog_event(m, line_no, add, raw_of, s, nice_doc):
    """The worksharing log lines Revit copies into the journal. Only opening a
    local copy, loading a link and synchronizing say something a person did."""
    op, path = m.group(1), m.group(2) or ""
    base = os.path.basename(path.replace("/", "\\")) if path else ""
    shown = nice_doc(base) if base else ""
    raw = raw_of(line_no, [s])
    if op == "Open:Local" and base:
        add(KIND_FILE, "Opened local copy: " + shown,
            "Worksharing log: opened the local copy of \"{0}\".\n{1}".format(shown, path),
            line_no, raw)
    elif op == "OpenLink" and base:
        add(KIND_FILE, "Loaded link: " + shown,
            "Worksharing log: loaded the linked model \"{0}\".\n{1}".format(shown, path),
            line_no, raw, True)
    elif op in ("SyncToCentral", "STC", "SyncWithCentral"):
        add(KIND_FILE, "Synchronized with central",
            "Worksharing log: synchronized with central.", line_no, raw)


# ---------------------------------------------------------------- collapse
def collapse_repeats(entries):
    """Nudge Right x5 in a row is one line, not five. Only identical, adjacent,
    close-in-time entries are merged; the first one keeps the time."""
    out = []
    for e in entries:
        if out:
            p = out[-1]
            same = (p.kind == e.kind and p.title == e.title and p.doc == e.doc
                    and p.view == e.view)
            near = True
            if p.time is not None and e.time is not None:
                near = abs((e.time - (p.end_time or p.time)).total_seconds()) <= COLLAPSE_SECONDS
            if same and near and e.kind not in (KIND_FILE, KIND_SESSION):
                p.count += 1
                p.end_time = e.time
                p.raw = _join_raw(p.raw, e.raw)
                p.refresh()
                continue
        out.append(e)
    return out


def _join_raw(a, b):
    lines = a.split("\n")
    if len(lines) > 60:
        return a
    return a + "\n" + b


# ======================================================================
# index (which journal belongs to which file)
# ======================================================================
def read_started(jf):
    """Just the start time and release, from the first few KB. Cheap enough
    to do for every journal in the list (and for the running one, which is
    never scanned because it keeps growing)."""
    try:
        with open(jf.path, "rb") as f:
            head = _decode(f.read(6000))
    except Exception:
        return jf
    m = re.search(r"'C (\d{2}-\w{3}-\d{4} [\d:.]+);\s+started recording", head)
    if m:
        jf.started = parse_stamp(m.group(1))
    m = re.search(r"' Release: (\S+)", head)
    if m:
        jf.build = m.group(1)
    finish_row(jf)
    return jf


def scan_header(jf):
    """Fill jf with the cheap facts: start time, whether it finished, and the
    documents it touched. Reads the text once, no line-by-line parse."""
    try:
        text = read_text(jf.path)
    except Exception:
        jf.scanned = True
        return jf
    head = text[:6000]
    m = re.search(r"'C (\d{2}-\w{3}-\d{4} [\d:.]+);\s+started recording", head)
    if m:
        jf.started = parse_stamp(m.group(1))
    m = re.search(r"' Release: (\S+)", head)
    jf.build = m.group(1) if m else ""
    jf.finished = "finished recording journal file" in text[-4000:]
    friendly = {}
    for guid, name in _MODELPATH_RE.findall(text):
        friendly[guid.lower()] = _unescape_name(name).strip()
    docs = []
    for sym in _DOCSYMBOL_RE.findall(text):
        sym = sym.strip()
        low = sym.lower()
        if low.endswith(".rvt") or low.endswith(".rfa"):
            low = low[:-4]
        name = friendly.get(low) or (sym[:-4] if sym.lower().endswith((".rvt", ".rfa")) else sym)
        if name not in docs:
            docs.append(name)
        for t in (name, sym, low):
            add_token(jf.tokens, t)
    jf.docs = docs
    jf.scanned = True
    finish_row(jf)
    return jf


def add_token(tokens, value):
    v = normalise_name(value)
    if v and v not in tokens:
        tokens.append(v)


def normalise_name(value):
    """Lower-case, no brackets, no .rvt/.rfa - the form names are compared in."""
    if not value:
        return ""
    v = value.strip().strip("[]").strip().lower()
    for ext in (".rvt", ".rfa", ".rte"):
        if v.endswith(ext):
            v = v[:-len(ext)]
    return v


def finish_row(jf):
    jf.files_text = ", ".join(jf.docs[:3]) + (
        "  (+{0})".format(len(jf.docs) - 3) if len(jf.docs) > 3 else "")
    if jf.is_current:
        jf.state_text = "Running now"
    elif jf.finished:
        jf.state_text = "Closed"
    else:
        jf.state_text = "No normal exit"
    if jf.started:
        jf.when_text = _fmt_dt(jf.started)


def match_tokens(open_files, user=""):
    """Names to look for, from the files open in Revit right now.
    open_files = [{"title":, "path":, "guid":}]; any key may be empty."""
    tokens = []
    for f in open_files:
        cands = [f.get("title", ""), f.get("guid", "")]
        p = f.get("path", "")
        if p:
            cands.append(os.path.basename(p.replace("/", "\\")))
        for c in cands:
            add_token(tokens, c)
            v = normalise_name(c)
            if user and v.endswith("_" + user.lower()):
                add_token(tokens, v[:-(len(user) + 1)])
    return tokens


def journal_matches(jf, tokens):
    if not tokens or not jf.tokens:
        return False
    mine = set(jf.tokens)
    for t in tokens:
        if t in mine:
            return True
        # a local copy is "<central>_<user>": match on the central's name too
        for m in mine:
            if len(m) > len(t) + 1 and m.startswith(t + "_"):
                return True
    return False


# --------------------------------------------------------------- the cache
def _index_path():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Dee", "journal_index.json")


def load_index():
    try:
        with io.open(_index_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_index(index):
    try:
        path = _index_path()
        folder = os.path.dirname(path)
        if not os.path.isdir(folder):
            os.makedirs(folder)
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(index, ensure_ascii=True))
    except Exception:
        pass


def apply_cached(jf, index):
    """True when the cache already knows this journal (same size + mtime) and
    a finished journal never changes, so it is never read twice."""
    rec = index.get(jf.path)
    if not rec or rec.get("size") != jf.size or abs(rec.get("mtime", 0) - jf.mtime) > 1:
        return False
    jf.docs = rec.get("docs", [])
    jf.tokens = rec.get("tokens", [])
    jf.finished = bool(rec.get("finished"))
    jf.build = rec.get("build", "")
    st = rec.get("started")
    jf.started = parse_stamp(st) if st else None
    jf.scanned = True
    finish_row(jf)
    return True


def remember(jf, index):
    index[jf.path] = {
        "size": jf.size, "mtime": jf.mtime, "docs": jf.docs, "tokens": jf.tokens,
        "finished": jf.finished, "build": jf.build,
        "started": _stamp_text(jf.started),
    }


# ======================================================================
# a readable report
# ======================================================================
def readable_report(journal, entries=None, include_minor=False):
    """The history as plain text a person can read or send."""
    rows = entries if entries is not None else journal.entries
    out = ["Revit journal: " + (journal.name or "(unnamed)")]
    out.extend(journal.summary_lines())
    out.append(journal.counts_text())
    if journal.docs:
        out.append("Files: " + ", ".join(journal.docs))
    out.append("")
    for e in rows:
        if e.minor and not include_minor:
            continue
        where = "   [{0}]".format(e.where_text) if e.where_text else ""
        out.append("{0}  {1:<14} {2}{3}".format(e.time_text or "--:--:--", e.kind_label,
                                                e.title_text, where))
    return "\n".join(out)
