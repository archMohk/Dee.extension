# -*- coding: utf-8 -*-
"""
DeeViz waits for its window on background threads inside Revit, and waiting
must cost nothing.

In IronPython "continue" inside an "except" does not let go of the error:
every one takes the .NET stack deeper, until the loop has been compiled (some
30 turns). Revit's stacks are 1 MB, so DeeViz, which waited that way, took
Revit down about two minutes after it was opened.

Kept apart from the other checks, so that neither loop has been run - and
compiled - before it is measured.

    python tools/checks/test_deeviz_waiting.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_deeviz_waiting.py
"""
import io
import os
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "..", "lib")
sys.path.insert(0, LIB)

import dee_viz_cloud                                             # noqa: E402
import dee_viz_link                                              # noqa: E402

FAILED = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        FAILED.append(name)


def depth():
    try:
        from System.Diagnostics import StackTrace                # IronPython
    except ImportError:
        import inspect
        return len(inspect.stack(0))
    return StackTrace().FrameCount


class NothingArrives(object):
    """a listener on which every wait ends empty-handed; stops after 25"""
    def __init__(self, stop):
        self.depths, self.stop = [], stop

    def accept(self):
        self.depths.append(depth())
        if len(self.depths) >= 25:
            self.stop()
        raise socket.timeout("timed out")


class Ready(object):
    """select() saying there is always someone there: the listener then has
    accept() fail on it, the worst a real wait can do"""
    @staticmethod
    def select(read, _write, _except, _wait=None):
        return read, [], []


class NoSleep(object):
    """time without the waiting; it also ends a loop that has stopped getting
    as far as accept(), so that a fault fails the check instead of hanging"""
    def __init__(self, stop):
        self.time, self.stop, self.left = time.time, stop, 100

    def sleep(self, _seconds):
        self.left -= 1
        if self.left < 0:
            self.stop()


def waits(label, module, owner, attribute, loop):
    def stop():
        setattr(owner, attribute, None)

    waiting = NothingArrives(stop)
    setattr(owner, attribute, waiting)
    module.select, module.time = Ready, NoSleep(stop)
    loop(waiting)
    seen = waiting.depths
    check("{0}: waiting does not deepen the stack".format(label),
          len(seen) == 25 and seen[-1] - seen[0] <= 2)


link = dee_viz_link.Link()
waits("revit link", dee_viz_link, link, "_socket", link._serve)
session = dee_viz_cloud.Session(lambda: u"", None, lambda: None, None)
waits("sign-in listener", dee_viz_cloud, session, "_listener", session._listen)


# ---- and none creeps back in ------------------------------------------------
def risky_lines(source):
    """lines with a "continue" inside an "except" whose loop is a "while\""""
    import ast
    found = []

    def visit(node, loop, handled):
        if isinstance(node, ast.Continue):
            if handled and loop == "while":
                found.append(node.lineno)
            return
        if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Lambda)):
            loop, handled = None, False
        for name, value in ast.iter_fields(node):
            for child in (value if isinstance(value, list) else [value]):
                if not isinstance(child, ast.AST):
                    continue
                if isinstance(node, (ast.While, ast.For)) and name == "body":
                    visit(child, "while" if isinstance(node, ast.While) else "for", False)
                else:
                    visit(child, loop, handled or isinstance(node, ast.ExceptHandler))

    visit(ast.parse(source), None, False)
    return found


try:
    import clr                                                   # noqa: F401
except ImportError:                              # IronPython has no full ast
    bad = []
    for name in sorted(os.listdir(LIB)):
        if name.startswith("dee_viz") or name == "dee_3d_export_service.py":
            with io.open(os.path.join(LIB, name), encoding="utf-8-sig") as source:
                bad += ["{0}:{1}".format(name, line) for line in risky_lines(source.read())]
    check("DeeViz has no continue inside an except in a while loop {0}".format(u", ".join(bad)), not bad)

print("")
print("{0} failed".format(len(FAILED)) if FAILED else "all passed")
if FAILED:
    raise SystemExit(1)
