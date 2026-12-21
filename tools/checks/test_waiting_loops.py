# -*- coding: utf-8 -*-
"""
Leaving an "except" block must not cost stack.

In IronPython a "continue" or "break" inside an "except" does not let go of the
error: each one leaves the loop a level deeper in the .NET stack, until the
loop has been compiled (some 30 turns). Revit's stacks are 1 MB, so about 30
errors in the first 30 turns take Revit down. DeeViz, waiting for its window
that way, did exactly that two minutes after it was opened; the ACC workers had
the same form.

No code anywhere in the extension may leave an except that way. Instead:

    except Exception:           except Exception:
        pass                        value = None
                                if value is None:     # after the try
                                    continue

("pass" only where the try is the last thing the loop does.)

The loops are measured with stand-ins made afresh for every case: a function
already run some 30 times has been compiled, and then hides the growth.

    python tools/checks/test_waiting_loops.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_waiting_loops.py
"""
import io
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..", "..")
LIB = os.path.join(ROOT, "lib")
sys.path.insert(0, LIB)

import dee_viz_cloud                                             # noqa: E402
import dee_viz_link                                              # noqa: E402

BROWSER = "lib/acc_file_browser.py"
LINKS = "lib/acc_links_service.py"
STATUS = "lib/dee_publish_status_service.py"
SPUBLISH = "DeePack.tab/Cloud.panel/CloudStack.stack/DeeSPublish.pushbutton/script.py"

FAILED = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        FAILED.append(name)


def flat(seen):
    return len(seen) == 26 and max(seen) - seen[0] <= 2


def fresh(source, **names):
    exec(compile(DEPTH + source, "stand-in", "exec"), names)
    return names


DEPTH = u'''
def depth():
    try:
        from System.Diagnostics import StackTrace
    except ImportError:
        import inspect
        return len(inspect.stack(0))
    return StackTrace().FrameCount
'''


# ---- DeeViz's two listeners -------------------------------------------------
# a listener on which every wait ends empty-handed; it stops after 26
LISTENER = u'''
def accept():
    seen.append(depth())
    if len(seen) >= 26:
        stop()
    raise socket.timeout("timed out")
'''


class Ready(object):
    """select() saying there is always someone there: the listener then has
    accept() fail on it, the worst a real wait can do"""
    @staticmethod
    def select(read, _write, _except, _wait=None):
        return read, [], []


class Names(object):
    def __init__(self, **names):
        self.__dict__.update(names)


class NoSleep(object):
    """time without the waiting; it also ends a loop that has stopped getting
    as far as accept(), so that a fault fails the check instead of hanging"""
    def __init__(self, stop):
        self.time, self.stop, self.left = time.time, stop, 100

    def sleep(self, _seconds):
        self.left -= 1
        if self.left < 0:
            self.stop()


def listens(label, module, owner, attribute, loop):
    seen = []

    def stop():
        setattr(owner, attribute, None)

    waiting = Names(accept=fresh(LISTENER, seen=seen, stop=stop, socket=socket)["accept"])
    setattr(owner, attribute, waiting)
    module.select, module.time = Ready, NoSleep(stop)
    loop(waiting)
    check("{0}: waiting does not deepen the stack".format(label), flat(seen))


link = dee_viz_link.Link()
listens("revit link", dee_viz_link, link, "_socket", link._serve)
session = dee_viz_cloud.Session(lambda: u"", None, lambda: None, None)
listens("sign-in listener", dee_viz_cloud, session, "_listener", session._listen)


# ---- the ACC workers --------------------------------------------------------
# Each is the tool's own function, taken from its file and run with a stand-in
# queue, one "thread" that runs where it is started, and a service that only
# ever refuses. The queue hands out `jobs`, then has nothing for `waits` turns
# while it looks as though other workers are still busy.
QUEUE = u'''
class Empty(Exception):
    pass


class Queue(object):
    unfinished_tasks = 1
    waits_left = waits

    def put(self, _entry):
        pass

    def task_done(self):
        pass

    def get(self, timeout=None):
        seen.append(depth())
        if jobs:
            return jobs.pop(0)
        self.waits_left -= 1
        if self.waits_left < 0:
            self.unfinished_tasks = 0
        raise Empty()


def refuse(*_args):
    raise ValueError("HTTP 403")
'''


class Here(object):
    def __init__(self, target=None):
        self.target = target

    def start(self):
        self.target()

    def is_alive(self):
        return False

    def join(self, _wait=None):
        pass


def function_from(path, name, stand_in):
    with io.open(os.path.join(ROOT, path), encoding="utf-8-sig") as source:
        lines = source.read().split(u"\n")
    start = [i for i, line in enumerate(lines) if line.startswith(u"def %s(" % name)][0]
    end = start + 1
    while end < len(lines) and (not lines[end].strip() or lines[end][0] in u" \t"):
        end += 1
    refuse = stand_in["refuse"]
    names = {
        "queue": Names(Queue=stand_in["Queue"], Empty=stand_in["Empty"]),
        "threading": Names(Thread=Here, Lock=threading.Lock),
        "time": time,
        "acc_api": Names(list_folder_contents=refuse),
        "_is_permanent_error": lambda _text: True,
        "_retry_delay_seconds": lambda _attempt, _text: 0,
        "_SCAN_MAX_ATTEMPTS": 3,
        "_SCAN_TIME_BUDGET_SECONDS": 600,
        "scan_host": refuse,
        "get_publish_job": refuse,
        "API_ERROR": "api", "ERROR": "error",
        "JOB_UNKNOWN": "unknown", "TYPE_UNKNOWN": "unknown",
    }
    exec(compile(u"\n".join(lines[start:end]) + u"\n", path, "exec"), names)
    return names[name]


def folders(count):
    return [("id%d" % i, "folder %d" % i) for i in range(count)]


def models(count):
    return [(i, ("id%d" % i, "model %d" % i)) for i in range(count)]


def run_folder_scan(scan, name, _count):
    if name == "scan_level":
        scan([], "project", "token", max_workers=1)
    else:
        scan([], "project", "token", None, "Project", max_workers=1)


def run_model_scan(scan, _name, count):
    items = [("id%d" % i, "model %d" % i) for i in range(max(count, 1))]
    scan("project", items, "token", max_workers=1)


for label, path, name, runner, jobs_for in (
        ("ACC file browser", BROWSER, "scan_level", run_folder_scan, folders),
        ("ACC links", LINKS, "scan_project", run_model_scan, models),
        ("publish status", STATUS, "scan_statuses", run_model_scan, models),
        ("DeeSPublish", SPUBLISH, "_scan_all_folders", run_folder_scan, folders)):
    for what, count, waits in (("waiting", 0, 25), ("refused jobs", 25, 0)):
        seen = []
        stand_in = fresh(QUEUE, jobs=jobs_for(count), waits=waits, seen=seen)
        runner(function_from(path, name, stand_in), name, count)
        check("{0}: {1} does not deepen the stack".format(label, what), flat(seen))


# ---- and none creeps back in ------------------------------------------------
def risky_lines(source):
    """lines with a "continue" or "break" that leaves an "except" for a loop
    outside it"""
    import ast
    found = []

    def visit(node, handled):
        if isinstance(node, (ast.Continue, ast.Break)):
            if handled:
                found.append(node.lineno)
            return
        if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Lambda)):
            handled = False
        for name, value in ast.iter_fields(node):
            for child in (value if isinstance(value, list) else [value]):
                if not isinstance(child, ast.AST):
                    continue
                if isinstance(node, (ast.While, ast.For)) and name == "body":
                    visit(child, False)
                else:
                    visit(child, handled or isinstance(node, ast.ExceptHandler))

    visit(ast.parse(source), False)
    return found


try:
    import clr                                                   # noqa: F401
except ImportError:                              # IronPython has no full ast
    bad = []
    for folder, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", ".claude", "__pycache__")]
        for name in sorted(files):
            if name.endswith(".py"):
                path = os.path.join(folder, name)
                with io.open(path, encoding="utf-8-sig") as source:
                    bad += ["{0}:{1}".format(os.path.relpath(path, ROOT), line)
                            for line in risky_lines(source.read())]
    check("no continue or break leaves an except block, anywhere in Dee {0}".format(u", ".join(bad[:8])), not bad)

print("")
print("{0} failed".format(len(FAILED)) if FAILED else "all passed")
if FAILED:
    raise SystemExit(1)
