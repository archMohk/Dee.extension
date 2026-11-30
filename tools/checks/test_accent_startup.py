# -*- coding: utf-8 -*-
"""The accent colour's startup swap must run ONCE, not on every idle tick.

Regression test for the "Revit UI is heavy" bug: dee_accent used to rely on
`sender.Idling -= handler` to stop itself. When that unsubscribe did not
take, the handler re-read ~120 icon files and re-assigned every ribbon image
on every Idling tick, holding Revit's UI thread at ~65% CPU.

The fake UIApplication below IGNORES `-=`, which is the failure being
guarded against. Needs IronPython (dee_accent uses System.Drawing):

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_accent_startup.py
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "lib"))
import dee_accent  # noqa: E402


class _Event(object):
    """An Idling event whose `-=` silently does nothing."""

    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        return self


class _UiApp(object):
    def __init__(self):
        self.Idling = _Event()

    def fire(self, times):
        for _i in range(times):
            for handler in list(self.Idling.handlers):
                handler(self, None)


class AccentStartup(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.results = []
        self._saved = (dee_accent.all_default, dee_accent.apply_to_ribbon,
                       dee_accent._STARTUP_GAP)
        dee_accent.all_default = lambda *a, **k: False
        dee_accent.apply_to_ribbon = self._fake_apply
        dee_accent._STARTUP_GAP = 0

    def tearDown(self):
        (dee_accent.all_default, dee_accent.apply_to_ribbon,
         dee_accent._STARTUP_GAP) = self._saved

    def _fake_apply(self, uiapp, *args, **kwargs):
        self.calls.append(uiapp)
        return self.results.pop(0) if self.results else 0

    def test_swaps_once_even_if_unsubscribe_does_nothing(self):
        self.results = [120]
        app = _UiApp()
        dee_accent.apply_on_startup(app)
        app.fire(500)
        self.assertEqual(len(self.calls), 1)

    def test_waits_for_the_ribbon_then_stops(self):
        self.results = [0, 0, 87]
        app = _UiApp()
        dee_accent.apply_on_startup(app)
        app.fire(500)
        self.assertEqual(len(self.calls), 3)

    def test_gives_up_when_there_is_no_ribbon(self):
        app = _UiApp()
        dee_accent.apply_on_startup(app)
        app.fire(500)
        self.assertEqual(len(self.calls), dee_accent._STARTUP_TRIES)

    def test_default_colours_never_subscribe(self):
        dee_accent.all_default = lambda *a, **k: True
        app = _UiApp()
        dee_accent.apply_on_startup(app)
        self.assertEqual(app.Idling.handlers, [])

    def test_a_reload_starts_a_fresh_swap(self):
        self.results = [10, 10]
        app = _UiApp()
        dee_accent.apply_on_startup(app)
        app.fire(20)
        dee_accent.apply_on_startup(app)      # pyRevit Reload runs startup.py again
        app.fire(20)
        self.assertEqual(len(self.calls), 2)


suite = unittest.TestLoader().loadTestsFromTestCase(AccentStartup)
result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
print("PASS" if result.wasSuccessful() else "FAIL")
