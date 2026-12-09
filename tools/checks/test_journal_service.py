# -*- coding: utf-8 -*-
"""Tests for lib/dee_journal_service.py (DeeJournal's reader). No Revit needed:

    python tools/checks/test_journal_service.py

Also runs under the IronPython that pyRevit ships (the code must stay
Python 2.7 safe, and journals really do hold non-ASCII text):

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_journal_service.py

The journals below are made up, in the shape Revit writes them. None of the
names in them belong to a real project.
"""
# NOTE: "from __future__" is deliberately not used - IronPython 2.7 and
# CPython 3 must both read this file as it is.
import datetime
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "lib"))
import dee_journal_service as J  # noqa: E402

GUID_A = "11111111-aaaa-4bbb-8ccc-222222222222"
PROJ = "99999999-aaaa-4bbb-8ccc-000000000000"


def build_journal(finished=True):
    L = []
    a = L.append
    a("' 0:< Initial VM: Avail 134213280 MB, Used 27 MB, Peak 27; RAM: Avail 70742 MB")
    a("'C 08-Dec-2026 09:00:00.100;  started recording journal file ")
    a("' Build: 20261015_1515(x64)")
    a("' Release: 2026.5.1")
    a("Dim Jrn")
    a("Set Jrn = CrsJournalScript")
    a("  Jrn.Directive  _")
    a('          "Username"  , "tester" ')
    # a mouse-only stretch must be counted, never listed
    for _ in range(5):
        a("  'E 08-Dec-2026 09:00:01.000;   0:< ")
        a("  Jrn.MouseMove    0 ,    419 ,    566")
    a("  'E 08-Dec-2026 09:00:02.000;   0:< ")
    a("  Jrn.Key 0 , 65 , 1 , 0")
    # cloud model: the guid in the cache name is turned back into a name
    a("' 0:< ModelPath Created: Is server path = True, Region = \"US\", Central server = \"\", "
      "Path = \"CLD:\\\\US\\{%s}Some%%20Project\\{%s}Tower A - Arch.rvt\" " % (PROJ, GUID_A))
    a("' 0:< ModelPath Created: Is server path = True, Region = \"US\", Central server = \"\", "
      "Path = \"CLD:\\\\US\\{%s}Some%%20Project\\{%s}.rvt\" " % (PROJ, GUID_A))
    a("'C 08-Dec-2026 09:01:00.000;  File: Open ")
    a("  'H 08-Dec-2026 09:01:05.000;   0:< ")
    a("  Jrn.Directive  _")
    a('          "DocSymbol"  , "[%s.rvt]" ' % GUID_A)
    for _ in range(2):  # zooming repeats the same view: one entry, not two
        a("  'H 08-Dec-2026 09:01:06.000;   0:< ")
        a("  Jrn.Directive  _")
        a('          "ProjToPage"  , "[%s.rvt]" , "Floor Plan: Level 1"  _' % GUID_A)
        a("          , 4510.74 _")
        a("          , 4510.74, 0.00, 0.00")
    # a command that produces an edit is ONE row
    a("  'E 08-Dec-2026 09:02:00.000;   0:< ")
    a('  Jrn.Command "KeyboardShortcut"  , "Delete the selection , ID_BUTTON_DELETE" ')
    a("  'H 08-Dec-2026 09:02:00.050;   1:< ")
    a("  Jrn.Data  _")
    a('          "Transaction Successful"  , "Delete Selection" ')
    # five nudges in a row collapse
    for k in range(5):
        a("  'E 08-Dec-2026 09:03:0%d.000;   0:< " % k)
        a('  Jrn.Command "AccelKey"  , "Move right , ID_NUDGE_RIGHT" ')
        a("  'H 08-Dec-2026 09:03:0%d.100;   1:< " % k)
        a("  Jrn.Data  _")
        a('          "Transaction Successful"  , "Nudge Right" ')
    # Escape presses are bookkeeping: minor
    a("  'E 08-Dec-2026 09:04:00.000;   0:< ")
    a('  Jrn.Command "AccelKey"  , "Cancel the current operation , ID_CANCEL_EDITOR" ')
    # an add-in button, then a stacked one
    a("  'E 08-Dec-2026 09:05:00.000;   0:< ")
    a('  Jrn.RibbonEvent "Execute external command:CustomCtrl_%CustomCtrl_%DeePack%Cloud%DeeInitiator'
      ':dee_deepack_cloud_cloudstack_deeinitiator" ')
    a("  'E 08-Dec-2026 09:05:00.500;   0:< ")
    a('  Jrn.RibbonEvent "TabActivated:Manage" ')
    # the same add-in click logged twice, 1 ms apart, with a non-ASCII window name
    title = u"DeeInitiator \u2014 Batch \u0645\u0631\u062d\u0628\u0627"
    a("  'E 08-Dec-2026 09:06:00.000;   0:< ")
    a('  Jrn.AddInEvent "AddInJournaling"  , "WpfWindow(,%s).WpfButton(0,run_b).Click()" ' % title)
    a("  'E 08-Dec-2026 09:06:00.001;   0:< ")
    a("  ' [Jrn.WpfEvent.x.run_b] Rvt.Attr.WindowType: WpfWindow Rvt.Attr.WindowName: %s "
      "Rvt.Attr.ControlType: WpfButton Rvt.Attr.ControlName: run_b Rvt.Attr.Action: Click() "
      % title.replace(" ", "_"))
    # dialogs and messages
    a("  'E 08-Dec-2026 09:07:00.000;   0:< ")
    a('  Jrn.PushButton "Modal , New Project , Dialog_Revit_NewProject"  _')
    a('            , "OK, IDOK" ')
    a("  'H 08-Dec-2026 09:07:05.000;   0:< ")
    a("  Jrn.Data  _")
    a('          "TaskDialogResult"  , "The schedule field ""Area"" is not valid.  Fix it?"  _')
    a('          , "Yes"  _')
    a('          , "IDYES" ')
    a("  'H 08-Dec-2026 09:07:10.000;   0:< ")
    a("  Jrn.Data  _")
    a('          "Error dialog"  , "0 failures, 0 errors, 3 warnings" ')
    if finished:
        a("'C 08-Dec-2026 09:30:00.000;  <-desktop ExitNativeInstance ")
        a("'C 08-Dec-2026 09:30:00.001;  finished recording journal file ")
    return u"\n".join(L) + u"\n"


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.j = J.parse_text(build_journal(), path="journal.0001.txt")
        self.visible = [e for e in self.j.entries if not e.minor]

    def titles(self, kind=None):
        return [e.title for e in self.visible if kind is None or e.kind == kind]

    def test_header(self):
        self.assertEqual(self.j.release, "2026.5.1")
        self.assertEqual(self.j.user, "tester")
        self.assertEqual(self.j.started, datetime.datetime(2026, 12, 8, 9, 0, 0, 100000))
        self.assertTrue(self.j.finished)
        self.assertEqual(self.j.ended.minute, 30)
        self.assertEqual(self.j.state_text(), "Closed normally")

    def test_mouse_and_keys_are_counted_not_listed(self):
        self.assertEqual(self.j.stats["mouse"], 5)
        self.assertEqual(self.j.stats["keys"], 1)

    def test_cloud_guid_becomes_the_model_name(self):
        self.assertEqual(self.j.docs, ["Tower A - Arch"])
        self.assertIn("Document opened: Tower A - Arch", self.titles(J.KIND_FILE))

    def test_view_listed_once(self):
        self.assertEqual(self.titles(J.KIND_VIEW), ["Floor Plan: Level 1"])
        view = [e for e in self.visible if e.kind == J.KIND_VIEW][0]
        self.assertEqual(view.doc, "Tower A - Arch")

    def test_command_and_its_edit_are_one_row(self):
        edits = self.titles(J.KIND_EDIT)
        self.assertIn("Delete Selection", edits)
        self.assertNotIn("Delete the selection", self.titles(J.KIND_COMMAND))
        row = [e for e in self.visible if e.title == "Delete Selection"][0]
        self.assertIn("Delete the selection", row.detail)
        self.assertEqual(row.time, datetime.datetime(2026, 12, 8, 9, 2, 0))

    def test_repeats_collapse(self):
        nudge = [e for e in self.visible if e.title == "Nudge Right"]
        self.assertEqual(len(nudge), 1)
        self.assertEqual(nudge[0].count, 5)
        self.assertEqual(nudge[0].title_text, "Nudge Right  x5")
        self.assertEqual(self.j.counts[J.KIND_EDIT], 6)

    def test_cancel_is_minor_and_ribbon_tab_is_minor(self):
        minor = [e.title for e in self.j.entries if e.minor]
        self.assertIn("Cancel the current operation", minor)
        self.assertIn("Ribbon tab: Manage", minor)

    def test_tool_name_and_where(self):
        tool = [e for e in self.visible if e.kind == J.KIND_TOOL][0]
        self.assertEqual(tool.title, "DeeInitiator")
        self.assertIn("DeePack > Cloud", tool.detail)

    def test_addin_click_logged_twice_is_one_row_with_unicode_title(self):
        rows = [e for e in self.visible if e.kind == J.KIND_ADDIN]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].count, 1)
        self.assertIn(u"\u2014", rows[0].title)
        self.assertIn(u"\u0645", rows[0].title_text)

    def test_dialog_and_messages(self):
        self.assertIn("New Project: OK", self.titles(J.KIND_DIALOG))
        msg = [e for e in self.visible if e.kind == J.KIND_MESSAGE][0]
        self.assertIn('The schedule field "Area" is not valid.', msg.detail)
        self.assertIn("You answered: Yes", msg.detail)
        warn = [e for e in self.visible if e.kind == J.KIND_WARNING][0]
        self.assertIn("3 warnings", warn.title)

    def test_session_rows_frame_the_history(self):
        self.assertEqual(self.j.entries[0].title, "Revit session started")
        self.assertEqual(self.j.entries[-1].title, "Revit session ended")

    def test_unfinished_journal_says_so(self):
        j = J.parse_text(build_journal(finished=False))
        self.assertFalse(j.finished)
        self.assertNotEqual(j.entries[-1].title, "Revit session ended")
        self.assertIn("No normal exit", j.state_text())
        j.running = True
        self.assertEqual(j.state_text(), "Running now")

    def test_every_entry_is_numbered_in_order_and_has_raw_text(self):
        self.assertEqual([e.n for e in self.j.entries], list(range(1, len(self.j.entries) + 1)))
        edit = [e for e in self.visible if e.title == "Delete Selection"][0]
        self.assertIn("ID_BUTTON_DELETE", edit.raw)
        self.assertGreater(edit.line, 0)

    def test_report_is_plain_readable_text(self):
        text = J.readable_report(self.j)
        self.assertIn("Delete Selection", text)
        self.assertIn("09:02:00", text)
        self.assertNotIn("Cancel the current operation", text)
        self.assertIn("Cancel the current operation", J.readable_report(self.j, include_minor=True))

    def test_times_carry_the_date_only_when_the_journal_spans_days(self):
        one_day = [e for e in self.j.entries if e.title == "Delete Selection"][0]
        self.assertEqual(one_day.time_text, "09:02:00")
        overnight = J.parse_text(build_journal(finished=False)
                                 + u"'C 09-Dec-2026 01:00:00.000;   0:< later \n")
        edit = [e for e in overnight.entries if e.title == "Delete Selection"][0]
        self.assertEqual(edit.time_text, "08 Dec 09:02:00")
        self.assertIn("08 Dec 09:02:00", J.readable_report(overnight))

    def test_garbage_never_raises(self):
        j = J.parse_text(u"Jrn.Command\nJrn.Data _\n'E zzz\n  Jrn.Directive\n\x00\n")
        self.assertTrue(len(j.entries) >= 1)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="dee_journal_test_")
        self._old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self.root

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, name, text, encoding="cp1252"):
        path = os.path.join(self.root, name)
        with open(path, "wb") as f:
            f.write(text.encode(encoding, "replace") if not isinstance(text, bytes) else text)
        return path

    def test_ansi_journal_is_decoded(self):
        raw = build_journal().replace(u"\u0645\u0631\u062d\u0628\u0627", u"")  # cp1252 has no Arabic
        path = self.write("journal.0001.txt", raw, "cp1252")
        j = J.parse_file(path)
        self.assertTrue(any(u"\u2014" in e.title for e in j.entries if e.kind == J.KIND_ADDIN))

    def test_utf8_journal_is_decoded(self):
        path = self.write("journal.0002.txt", build_journal(), "utf-8")
        j = J.parse_file(path, running=True)
        self.assertTrue(j.running)
        self.assertTrue(any(u"\u0645" in e.title for e in j.entries if e.kind == J.KIND_ADDIN))

    def test_list_is_newest_first_and_ignores_other_files(self):
        a = self.write("journal.0001.txt", build_journal())
        b = self.write("journal.0002.txt", build_journal())
        self.write("journal.0002.worker1.log", u"x")
        self.write("journal.0003.0001.dmp", u"x")
        os.utime(a, (1000000000, 1000000000))
        os.utime(b, (1100000000, 1100000000))
        names = [jf.name for jf in J.list_journals(self.root)]
        self.assertEqual(names, ["journal.0002.txt", "journal.0001.txt"])

    def test_header_scan_and_file_matching(self):
        path = self.write("journal.0001.txt", build_journal())
        jf = J.JournalFile(path)
        J.scan_header(jf)
        self.assertEqual(jf.docs, ["Tower A - Arch"])
        self.assertTrue(jf.finished)
        self.assertEqual(jf.state_text, "Closed")
        self.assertEqual(jf.started, datetime.datetime(2026, 12, 8, 9, 0, 0, 100000))
        title_match = J.match_tokens([{"title": "Tower A - Arch", "path": "", "guid": ""}])
        guid_match = J.match_tokens([{"title": "", "path": "", "guid": GUID_A.upper()}])
        other = J.match_tokens([{"title": "Tower B - Arch", "path": "", "guid": ""}])
        self.assertTrue(J.journal_matches(jf, title_match))
        self.assertTrue(J.journal_matches(jf, guid_match))
        self.assertFalse(J.journal_matches(jf, other))
        self.assertFalse(J.journal_matches(jf, []))

    def test_local_copy_matches_its_central(self):
        jf = J.JournalFile(self.write("journal.0001.txt", build_journal()))
        jf.tokens = [J.normalise_name("Tower A - Arch_tester")]
        by_user = J.match_tokens([{"title": "Tower A - Arch", "path": "", "guid": ""}])
        self.assertTrue(J.journal_matches(jf, by_user))
        by_path = J.match_tokens([{"title": "", "path": "C:/Work/Tower A - Arch_tester.rvt",
                                   "guid": ""}], user="tester")
        self.assertTrue(J.journal_matches(jf, by_path))

    def test_cache_round_trip_and_staleness(self):
        path = self.write("journal.0001.txt", build_journal())
        jf = J.JournalFile(path)
        J.scan_header(jf)
        index = J.load_index()
        self.assertEqual(index, {})
        J.remember(jf, index)
        J.save_index(index)
        again = J.JournalFile(path)
        self.assertTrue(J.apply_cached(again, J.load_index()))
        self.assertEqual(again.docs, ["Tower A - Arch"])
        self.assertEqual(again.started, jf.started)
        with open(path, "ab") as f:      # the journal grew: the cache must not be trusted
            f.write(b"' more\n")
        grown = J.JournalFile(path)
        self.assertFalse(J.apply_cached(grown, J.load_index()))

    def test_read_started_needs_only_the_head(self):
        jf = J.JournalFile(self.write("journal.0001.txt", build_journal(finished=False)))
        J.read_started(jf)
        self.assertEqual(jf.started, datetime.datetime(2026, 12, 8, 9, 0, 0, 100000))
        self.assertEqual(jf.build, "2026.5.1")
        self.assertEqual(jf.when_text, "08 Dec 2026 09:00:00")
        self.assertFalse(jf.scanned)      # a head read is not a full scan

    def test_unreadable_journal_is_listed_not_fatal(self):
        jf = J.JournalFile(os.path.join(self.root, "journal.9999.txt"))
        J.scan_header(jf)
        self.assertTrue(jf.scanned)
        self.assertEqual(jf.docs, [])


def _run():
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for case in (ParseTests, FileTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return result.wasSuccessful()


# "<module>" is the name run_ironpython.ps1 gives the script.
if __name__ in ("__main__", "<module>"):
    ok = _run()
    if not ok:
        sys.exit(1)
