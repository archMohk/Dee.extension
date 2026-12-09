# -*- coding: utf-8 -*-
"""
DeeJournal (Health panel)
Reads Revit's journal as plain English.

    This Revit session            the journal Revit is writing right now
    Earlier journals, open files  every journal that opened a file open now
    All journals                  everything in the version's Journals folder

Pick a journal on the left; the right side lists what happened in it, one
row per action (model edits, commands, add-in tools, dialogs and messages,
views, files), newest first. Select a row to see it explained in the
preview underneath, with the raw journal lines folded away below that. Search
and the type filter narrow the list; "Show minor steps" adds the small
stuff (Escape presses, selections, ribbon tabs, dialog fields).

Nothing here touches the model or the journal: it only reads text files.

Architecture: lib/dee_journal_service.py does all the reading and wording
(no Revit API, tested by tools/checks/test_journal_service.py). This file is
only the window. Reading a big journal is slow on some PCs (3 MB/s here, so
a 9 MB journal takes 3 s), so a journal is parsed, and the other journals
are scanned for their file names, on a worker thread. The worker only writes
plain Python objects; a DispatcherTimer on the UI thread picks the result
up. No WPF object is touched from the worker.
"""
import os
import threading

import clr
clr.AddReference("PresentationCore")
clr.AddReference("PresentationFramework")
clr.AddReference("WindowsBase")
clr.AddReference("System.Windows.Forms")
from System import TimeSpan
from System.Windows import Clipboard
from System.Windows.Threading import DispatcherTimer
from System.Windows.Forms import SaveFileDialog, DialogResult
from System.Diagnostics import Process
from System.IO import File
from System.Text import UTF8Encoding

from pyrevit import forms
import dee_branding
import dee_journal_service as journal
import dee_telemetry
dee_telemetry.check_access("DeeJournal")

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_XAML_FILE = os.path.join(_THIS_DIR, "ui.xaml")

SCOPE_SESSION = 0
SCOPE_FILES = 1
SCOPE_ALL = 2
_SCOPES = [
    "This Revit session (running journal)",
    "Earlier journals for the open files",
    "All journals",
]


def _same_path(a, b):
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except Exception:
        return False


def _session_info():
    """What this Revit is: version, its own journal, who is signed in, and
    the files open right now. Every read is guarded: a missing value only
    costs the matching it feeds."""
    info = {"version": "", "journal": "", "user": "", "files": []}
    try:
        app = __revit__.Application
    except Exception:
        return info
    for key, getter in (("version", lambda: str(app.VersionNumber)),
                        ("journal", lambda: app.RecordingJournalFilename or ""),
                        ("user", lambda: app.Username or "")):
        try:
            info[key] = getter()
        except Exception:
            pass
    active_title = active_path = ""
    try:
        active = __revit__.ActiveUIDocument.Document
        active_title, active_path = active.Title, active.PathName
    except Exception:
        pass
    try:
        for d in app.Documents:
            try:
                if d.IsLinked:
                    continue
                title, path, guid = d.Title, d.PathName or "", ""
                try:
                    if d.IsModelInCloud:
                        guid = str(d.GetCloudModelPath().GetModelGUID())
                except Exception:
                    pass
                info["files"].append({"title": title, "path": path, "guid": guid,
                                      "active": title == active_title and path == active_path})
            except Exception:
                continue
    except Exception:
        pass
    return info


class DeeJournalWindow(dee_branding.DeeBrandedWindow):
    # Class-level so an event the XAML loader raises before __init__ has run
    # (a combo box announcing its first selection) finds them already set.
    _ready = False
    _quiet = False                   # True while code (not the user) changes a selection

    def __init__(self, xaml_file, session):
        dee_branding.DeeBrandedWindow.__init__(self, xaml_file)
        self._session = session
        self._tokens = journal.match_tokens(session["files"], session["user"])
        self._index = journal.load_index()
        self._roots = self._find_roots()
        self._rows = []              # every JournalFile of the chosen version
        self._shown = []             # the ones the scope lets through
        self._current = None         # the JournalFile on screen
        self._journal = None         # its parsed Journal
        self._rows_in_grid = []
        self._load_id = 0
        self._job = None
        self._scan = None

        self._timer = DispatcherTimer()
        self._timer.Interval = TimeSpan.FromMilliseconds(250)
        self._timer.Tick += self._tick
        self.Closed += self._on_closed

        for label in _SCOPES:
            self.scope_cb.Items.Add(label)
        for label, _kinds in journal.GROUPS:
            self.group_cb.Items.Add(label)
        self.group_cb.SelectedIndex = 0
        for ver, folder in self._roots:
            self.version_cb.Items.Add(ver)
        want = session["version"]
        names = [v for v, _f in self._roots]
        self.version_cb.SelectedIndex = names.index(want) if want in names else 0
        self.scope_cb.SelectedIndex = SCOPE_SESSION

        names_open = [f["title"] for f in session["files"] if f["title"]]
        self.files_tb.Text = ("Open in this Revit: " + ", ".join(names_open)) if names_open else \
            "No file is open in this Revit."
        self._ready = True
        if not self._roots:
            self.status_tb.Text = "No Revit journals folder was found on this PC."
            self.sum_title_tb.Text = "No journals found"
            return
        self._reload_list()

    # ------------------------------------------------------------------
    # which folders and rows
    # ------------------------------------------------------------------
    def _find_roots(self):
        roots = journal.journal_roots()
        own = self._session["journal"]
        if own:
            folder = os.path.dirname(own)
            if os.path.isdir(folder) and not any(_same_path(folder, f) for _v, f in roots):
                label = (self._session["version"] or "this session") + " (custom folder)"
                roots.insert(0, (label, folder))
        return roots

    def _folder(self):
        i = self.version_cb.SelectedIndex
        return self._roots[i][1] if 0 <= i < len(self._roots) else None

    def _stop_scan(self):
        if self._scan is not None:
            self._scan["stop"] = True
            self._scan = None

    def _reload_list(self, prefer=None, force=False):
        """List the journals on disk for the chosen version, put what the
        cache already knows on each, and start reading the rest. prefer = the
        journal path to keep selected; force = read it again even if it is
        already on screen (Refresh)."""
        self._stop_scan()
        folder = self._folder()
        if not folder:
            return
        own = self._session["journal"]
        rows = journal.list_journals(folder)
        for jf in rows:
            jf.is_current = bool(own) and _same_path(jf.path, own)
            if jf.is_current:
                # Its files are the ones open now; it is never read for a header
                # because it is still growing.
                jf.docs = [f["title"] for f in self._session["files"] if f["title"]]
                jf.tokens = list(self._tokens)
                jf.scanned = True
                journal.read_started(jf)
            elif not journal.apply_cached(jf, self._index):
                # not read yet: the first few KB still give its start date
                journal.read_started(jf)
        self._rows = rows
        scope = self.scope_cb.SelectedIndex
        todo = [jf for jf in rows if not jf.scanned] if scope in (SCOPE_FILES, SCOPE_ALL) else []
        if todo:
            self._scan = {"stop": False, "done": 0, "total": len(todo), "finished": False,
                          "shown": -1}
            t = threading.Thread(target=self._scan_worker, args=(self._scan, todo, self._index))
            t.daemon = True
            t.start()
            self._timer.Start()
        self._refresh_rows(select_first=True, prefer=prefer, force=force)

    def _scan_worker(self, state, todo, index):
        """Worker thread: read each journal's file names. Plain Python only."""
        for jf in todo:
            if state["stop"]:
                break
            try:
                journal.scan_header(jf)
                journal.remember(jf, index)
            except Exception:
                jf.scanned = True
            state["done"] += 1
        try:
            journal.save_index(index)
        except Exception:
            pass
        state["finished"] = True

    def _refresh_rows(self, select_first=False, prefer=None, force=False):
        """Show the rows the scope allows. Keeps the journal on screen selected
        (or prefer); only reads a journal when a different one gets selected,
        or when force says to."""
        scope = self.scope_cb.SelectedIndex
        rows = self._rows
        for jf in rows:
            jf.is_match = (not jf.is_current) and journal.journal_matches(jf, self._tokens)
        if scope == SCOPE_SESSION:
            current = [jf for jf in rows if jf.is_current]
            shown = current or rows[:1]
            hint = ("The journal this Revit is writing now." if current else
                    "This Revit's own journal was not found, so the newest journal is shown.")
        elif scope == SCOPE_FILES:
            shown = [jf for jf in rows if jf.is_current or jf.is_match]
            hint = ("Journals that opened a file you have open now (green), newest first. "
                    "The running session is in bold.")
            if self._scan is not None and not self._scan["finished"]:
                hint = "Reading journals... {0} of {1}. {2}".format(
                    self._scan["done"], self._scan["total"], hint)
            elif not self._tokens:
                hint = "No file is open, so there is nothing to match. Open a file or pick All journals."
        else:
            shown = rows
            hint = "Every journal in the folder. Journals that opened a file you have open now are green."
            if self._scan is not None and not self._scan["finished"]:
                hint = "Reading journals... {0} of {1}. {2}".format(
                    self._scan["done"], self._scan["total"], hint)
        self._shown = shown
        self.journals_hint_tb.Text = hint

        keep = prefer or (self._current.path if self._current is not None else None)
        target = None
        self._quiet = True
        try:
            self.journals_grid.ItemsSource = None
            self.journals_grid.ItemsSource = shown
            for jf in shown:
                if keep and jf.path == keep:
                    target = jf
            if target is None and select_first and shown:
                target = shown[0]
            if target is not None:
                self.journals_grid.SelectedItem = target
        finally:
            self._quiet = False
        if target is None:
            if not shown:
                self._clear_view("No journal to show here.")
            return
        same = self._current is not None and target.path == self._current.path
        if force or not same or self._journal is None and self._job is None:
            self._load_journal(target)
        else:
            self._current = target      # same journal, fresh row object

    # ------------------------------------------------------------------
    # reading a journal (worker thread) and showing it
    # ------------------------------------------------------------------
    def _load_journal(self, jf):
        self._load_id += 1
        self._current = jf
        self._journal = None
        self._rows_in_grid = []
        self.history_grid.ItemsSource = None
        self._show_preview(None)
        job = {"id": self._load_id, "jf": jf, "done": False, "result": None, "error": None}
        self._job = job
        self.sum_title_tb.Text = "Reading {0} ({1})...".format(jf.name, jf.size_text)
        self.sum_when_tb.Text = ""
        self.sum_meta_tb.Text = ""
        self.sum_counts_tb.Text = ""
        self.status_tb.Text = "Reading {0} ...".format(jf.name)
        t = threading.Thread(target=self._parse_worker, args=(job,))
        t.daemon = True
        t.start()
        self._timer.Start()

    def _parse_worker(self, job):
        try:
            job["result"] = journal.parse_file(job["jf"].path, running=job["jf"].is_current)
        except Exception as e:
            job["error"] = "{0}: {1}".format(type(e).__name__, e)
        job["done"] = True

    def _tick(self, sender, args):
        """UI thread, every 250 ms while something is being read."""
        busy = False
        job = self._job
        if job is not None:
            if job["done"]:
                self._job = None
                if job["id"] == self._load_id:
                    self._on_loaded(job)
            else:
                busy = True
        scan = self._scan
        if scan is not None:
            if scan["done"] != scan["shown"]:
                scan["shown"] = scan["done"]
                self._refresh_rows()
            if scan["finished"]:
                self._scan = None
                self._refresh_rows()
            else:
                busy = True
        if not busy:
            self._timer.Stop()

    def _on_loaded(self, job):
        jf = job["jf"]
        if job["error"]:
            self._clear_view("Could not read {0}: {1}".format(jf.name, job["error"]))
            return
        j = job["result"]
        self._journal = j
        for e in j.entries:
            e.blob = u" ".join([e.title, e.detail, e.where_text, e.kind_label]).lower()
        # What the journal itself says about its files and its end beats the
        # cache or the guess, so the row on the left is brought up to date.
        jf.started = j.started or jf.started
        if jf.is_current:
            journal.finish_row(jf)
        else:
            jf.finished = j.finished
            if j.docs:
                jf.docs = list(j.docs)
                jf.tokens = []
                for d in j.docs:
                    journal.add_token(jf.tokens, d)
            jf.scanned = True
            journal.finish_row(jf)
            self._refresh_rows()
        self.sum_title_tb.Text = j.name
        lines = j.summary_lines()
        self.sum_when_tb.Text = lines[0]
        self.sum_meta_tb.Text = lines[1]
        counts = j.counts_text()
        if j.docs:
            counts += "\nFiles: " + ", ".join(j.docs)
        self.sum_counts_tb.Text = counts
        self._apply_filter(select_latest=True)

    def _clear_view(self, message):
        self._journal = None
        self.history_grid.ItemsSource = None
        self.sum_title_tb.Text = message
        self.sum_when_tb.Text = ""
        self.sum_meta_tb.Text = ""
        self.sum_counts_tb.Text = ""
        self.status_tb.Text = message
        self._show_preview(None)

    # ------------------------------------------------------------------
    # the action list
    # ------------------------------------------------------------------
    def _filtered(self):
        j = self._journal
        if j is None:
            return []
        kinds = journal.GROUPS[max(self.group_cb.SelectedIndex, 0)][1]
        show_minor = bool(self.minor_cb.IsChecked)
        q = (self.search_tb.Text or u"").strip().lower()
        rows = []
        for e in j.entries:
            if e.minor and not show_minor and not q:
                continue
            if kinds is not None and e.kind not in kinds:
                continue
            if q and q not in getattr(e, "blob", u""):
                continue
            rows.append(e)
        return rows

    def _apply_filter(self, select_latest=False):
        j = self._journal
        if j is None:
            return
        keep = self.history_grid.SelectedItem
        rows = self._filtered()
        newest_first = bool(self.newest_cb.IsChecked)
        ordered = list(reversed(rows)) if newest_first else rows
        self._rows_in_grid = ordered
        self._quiet = True
        try:
            self.history_grid.ItemsSource = None
            self.history_grid.ItemsSource = ordered
        finally:
            self._quiet = False
        total = len(j.entries)
        self.status_tb.Text = "{0}: showing {1} of {2} steps.".format(j.name, len(rows), total)
        if not ordered:
            self._show_preview(None)
            return
        target = keep if (keep is not None and keep in ordered and not select_latest) else None
        if target is None:
            # the latest action is the one the user opened this to see
            target = ordered[0] if newest_first else ordered[-1]
        self.history_grid.SelectedItem = target
        try:
            self.history_grid.ScrollIntoView(target)
        except Exception:
            pass

    def _show_preview(self, e):
        if e is None:
            self.pv_title_tb.Text = "Select an action to preview it."
            self.pv_meta_tb.Text = ""
            self.pv_detail_tb.Text = ""
            self.pv_raw_tb.Text = ""
            return
        self.pv_title_tb.Text = e.title
        when = journal.format_time(e.time) if e.time else "time unknown"
        if e.count > 1 and e.end_time:
            when += "  to  " + journal.format_time(e.end_time, False)
        meta = [e.kind_label, when]
        if e.where_text:
            meta.append(e.where_text)
        self.pv_meta_tb.Text = "   |   ".join(meta)
        detail = e.detail or ""
        if e.count > 1:
            detail += "\n\nThis happened {0} times in a row.".format(e.count)
        if e.minor:
            detail += "\n\n(A minor step - hidden unless Show minor steps is on.)"
        if e.line:
            detail += "\n\nJournal line {0}.".format(e.line)
        self.pv_detail_tb.Text = detail
        self.pv_raw_tb.Text = e.raw or ""

    # ------------------------------------------------------------------
    # events from the XAML
    # ------------------------------------------------------------------
    def source_changed(self, sender, args):
        if not self._ready or self._quiet:
            return
        if sender is self.version_cb:
            # another Revit version: its journals are a different set
            self._current = None
            self._journal = None
        # a new scope keeps the journal on screen when it is still in the list
        self._reload_list()

    def refresh_click(self, sender, args):
        keep = self._current.path if self._current is not None else None
        # a running journal keeps growing, so the same one is read again
        self._reload_list(prefer=keep, force=True)

    def journal_selected(self, sender, args):
        if not self._ready or self._quiet:
            return
        jf = self.journals_grid.SelectedItem
        if jf is not None and (self._current is None or jf.path != self._current.path
                               or self._journal is None):
            self._load_journal(jf)

    def history_selected(self, sender, args):
        if self._quiet:
            return
        self._show_preview(self.history_grid.SelectedItem)

    def filter_changed(self, sender, args):
        if self._ready and self._journal is not None:
            self._apply_filter()

    def search_changed(self, sender, args):
        if self._ready and self._journal is not None:
            self._apply_filter()

    def _report_text(self):
        rows = sorted(self._rows_in_grid, key=lambda e: e.n)
        return journal.readable_report(self._journal, rows, include_minor=True)

    def copy_click(self, sender, args):
        if self._journal is None:
            return
        try:
            Clipboard.SetText(self._report_text())
            self.status_tb.Text = "Copied {0} steps to the clipboard.".format(len(self._rows_in_grid))
        except Exception as e:
            forms.alert("Could not copy: {0}".format(e), title="DeeJournal")

    def save_click(self, sender, args):
        if self._journal is None:
            return
        dlg = SaveFileDialog()
        dlg.Filter = "Text file (*.txt)|*.txt"
        dlg.FileName = "DeeJournal_{0}.txt".format(os.path.splitext(self._journal.name)[0])
        if dlg.ShowDialog() != DialogResult.OK:
            return
        try:
            File.WriteAllText(dlg.FileName, self._report_text(), UTF8Encoding(True))
        except Exception as e:
            forms.alert("Could not save the file: {0}".format(e), title="DeeJournal")
            return
        self.status_tb.Text = "Saved {0}".format(dlg.FileName)

    def open_file_click(self, sender, args):
        if self._current is None:
            return
        try:
            Process.Start(self._current.path)
        except Exception as e:
            forms.alert("Could not open the journal: {0}".format(e), title="DeeJournal")

    def open_folder_click(self, sender, args):
        if self._current is None:
            return
        try:
            Process.Start("explorer.exe", '/select,"{0}"'.format(self._current.path))
        except Exception as e:
            forms.alert("Could not open the folder: {0}".format(e), title="DeeJournal")

    def close_click(self, sender, args):
        self.Close()

    def _on_closed(self, sender, args):
        self._timer.Stop()
        self._stop_scan()
        self._load_id += 1       # a read still running is ignored when it ends


def main():
    window = DeeJournalWindow(_XAML_FILE, _session_info())
    window.ShowDialog()


main()
