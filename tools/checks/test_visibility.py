# -*- coding: utf-8 -*-
"""The dashboard's per-user ON/OFF switch (lib/dee_visibility.py), on a
throwaway copy of the folder layout. No Revit, no network.

    python tools/checks/test_visibility.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_visibility.py
"""
import io
import os
import shutil
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(_ROOT, "lib"))
import dee_visibility as vis

_failed = []
_made = []


def check(name, ok):
    print("{0}  {1}".format("ok  " if ok else "FAIL", name))
    if not ok:
        _failed.append(name)


def put(path, text=u"x"):
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(path):
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def new_copy(owner=False):
    root = tempfile.mkdtemp(prefix="dee_vis_")
    _made.append(root)
    os.makedirs(os.path.join(root, "lib"))
    put(os.path.join(root, "DeePack.tab", "A.panel", "B.pushbutton", "script.py"), u"code")
    if owner:
        os.makedirs(os.path.join(root, "dashboard"))
    return root


def has(root, *parts):
    return os.path.exists(os.path.join(root, *parts))


def start(root, answer, email="a@b.com"):
    """One Revit start. `answer` is what the server says, or an exception."""
    shown = []

    def fetch(_email):
        if isinstance(answer, Exception):
            raise answer
        return answer

    mode = vis.apply_at_startup(root, None, email=email, fetch=fetch,
                                later=lambda _ui, message, hide: shown.append((message, hide)))
    return mode, shown


SCRIPT = ("A.panel", "B.pushbutton", "script.py")

root = new_copy()
mode, shown = start(root, "show")
check("show: nothing changes, nothing is said", mode == "show" and not shown and has(root, "DeePack.tab"))

mode, shown = start(root, "hide")
check("hide: tab hidden, message, no files changed",
      mode == "hide" and shown and shown[0][1] is True and has(root, "DeePack.tab", *SCRIPT))
check("hide: check_access sees it", vis.is_off(root))

mode, shown = start(root, IOError("offline"))
check("offline: the last answer stays", mode == "hide" and bool(shown))

mode, shown = start(root, "show")
check("on again after hide: no message, not off", mode == "show" and not shown and not vis.is_off(root))

mode, shown = start(root, "rename")
check("rename: DeePack.tab becomes DeePack.tab.off",
      mode == "rename" and not has(root, "DeePack.tab") and has(root, "DeePack.tab.off", *SCRIPT))
check("rename: message and hide", shown and shown[0][1] is True)

mode, shown = start(root, "rename")
check("rename again: stays renamed", mode == "rename" and has(root, "DeePack.tab.off", *SCRIPT))

mode, shown = start(root, IOError("offline"))
check("rename offline: stays renamed", mode == "rename" and not has(root, "DeePack.tab"))

mode, shown = start(root, "show")
check("on again: folder is back", mode == "show" and has(root, "DeePack.tab", *SCRIPT)
      and not has(root, "DeePack.tab.off"))
check("on again: asks for one more restart",
      shown and shown[0] == (vis.BACK_MESSAGE, False))

start(root, "rename")
mode, shown = start(root, "hide")
check("rename -> hide: folder back, still off",
      mode == "hide" and has(root, "DeePack.tab", *SCRIPT) and not has(root, "DeePack.tab.off"))

# An update or reinstall recreated DeePack.tab while it was off.
root = new_copy()
put(os.path.join(root, "DeePack.tab", "A.panel", "B.pushbutton", "user.json"), u"mine")
start(root, "rename")
put(os.path.join(root, "DeePack.tab", *SCRIPT), u"newer")
mode, shown = start(root, "show")
check("both folders: newer code kept", read(os.path.join(root, "DeePack.tab", *SCRIPT)) == u"newer")
check("both folders: user's settings kept",
      read(os.path.join(root, "DeePack.tab", "A.panel", "B.pushbutton", "user.json")) == u"mine")
check("both folders: only one left", not has(root, "DeePack.tab.off"))

root = new_copy()
start(root, "rename")
put(os.path.join(root, "DeePack.tab", *SCRIPT), u"newer")
mode, shown = start(root, "rename")
check("both folders while off: merged and renamed again",
      mode == "rename" and not has(root, "DeePack.tab")
      and read(os.path.join(root, "DeePack.tab.off", *SCRIPT)) == u"newer")

root = new_copy(owner=True)
mode, shown = start(root, "rename")
check("owner's source folder is never renamed",
      mode == "hide" and has(root, "DeePack.tab") and not has(root, "DeePack.tab.off"))

root = new_copy()
mode, shown = start(root, IOError("HTTP 404"))
check("SQL not run yet / server down, nothing saved: shown", mode == "show" and not shown)
mode, shown = start(root, "garbage")
check("an unreadable answer changes nothing", mode == "show" and not shown)
mode, shown = start(root, "hide", email="")
check("no signed-in email: server not asked, shown", mode == "show")

real_rename = os.rename


def locked(_a, _b):
    raise OSError("in use")


root = new_copy()
os.rename = locked
try:
    mode, shown = start(root, "rename")
finally:
    os.rename = real_rename
check("folder locked: falls back to hiding the tab",
      mode == "hide" and bool(shown) and has(root, "DeePack.tab", *SCRIPT))
mode, shown = start(root, "rename")
check("folder locked: renamed at the next start", mode == "rename")



class Event(object):
    def __init__(self):
        self.handlers = []

    def __iadd__(self, handler):
        self.handlers.append(handler)
        return self

    def __isub__(self, handler):
        self.handlers.remove(handler)
        return self

    def fire(self):
        for handler in list(self.handlers):
            handler(None, None)


class App(object):
    def __init__(self):
        self.Idling, self.ViewActivated = Event(), Event()


hidden = []
vis._hide_tab = lambda: hidden.append(1)
app = App()
vis._after_startup(app, u"message", True)
check("tab not touched before the ribbon exists", not hidden)
app.Idling.fire()
app.Idling.fire()
check("first idle: hidden once, handler gone", len(hidden) == 1 and not app.Idling.handlers)
app.ViewActivated.fire()
check("view or document switch: hidden again", len(hidden) == 2)
app = App()
vis._after_startup(app, u"message", False)
app.Idling.fire()
check("back-on message hides nothing", len(hidden) == 2 and not app.ViewActivated.handlers)

for folder in _made:
    shutil.rmtree(folder, ignore_errors=True)

print("")
print("{0} failed".format(len(_failed)))
if _failed:
    sys.exit(1)
