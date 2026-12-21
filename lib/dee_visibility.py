# -*- coding: utf-8 -*-
"""
The owner's per-user ON/OFF switch for DeePack (dashboard, "DeePack in Revit").

startup.py asks Supabase at every Revit start:

  show    normal
  hide    the ribbon tab is hidden and the tools refuse to run; no file changes
  rename  DeePack.tab is renamed to DeePack.tab.off, so pyRevit never loads it

startup.py and lib/ are never renamed: they are what turns DeePack back on.

pyRevit reads the bundle folders BEFORE it runs startup.py (checked in the
7.0 session loader), so a rename only empties the ribbon from the NEXT start.
The tab is therefore also hidden on the start that applies the switch, and
switching back on from "rename" needs one more restart, which the message says.

The last answer is kept in lib/.dee_visibility.json, so it still applies with
no connection. A server that cannot be asked changes nothing.
"""
import json
import os
import shutil

MODES = ("show", "hide", "rename")
TAB_NAME = "DeePack"
TAB_FOLDER = "DeePack.tab"
OFF_FOLDER = "DeePack.tab.off"
STATE_NAME = ".dee_visibility.json"

BACK_MESSAGE = (u"DeePack is turned on again.\n\n"
                u"Close Revit and open it once more to see the DeePack tab.")

_EXT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TIMEOUT_SECONDS = 4


def off_message():
    try:
        import dee_telemetry
        contact = dee_telemetry.CONTACT_INFO
    except Exception:
        contact = u"the DeePack owner"
    return (u"DeePack is turned off for your account.\n\n"
            u"To turn it on again, contact:\n{0}".format(contact))


# ---- the saved answer ------------------------------------------------------

def _state_path(root):
    return os.path.join(root, "lib", STATE_NAME)


def saved_mode(root=None):
    try:
        with open(_state_path(root or _EXT_ROOT), "r") as f:
            mode = json.load(f).get("mode")
    except Exception:
        mode = None
    return mode if mode in MODES else "show"


def _save_mode(root, mode):
    try:
        with open(_state_path(root), "w") as f:
            json.dump({"mode": mode}, f)
    except Exception:
        pass


def is_off(root=None):
    """For check_access(): no network, just what the last start was told."""
    return saved_mode(root) != "show"


# ---- asking the server -----------------------------------------------------

def fetch_mode(email):
    """Raises on any failure, including ribbon_switch.sql not having been run
    yet (HTTP 404)."""
    import clr
    clr.AddReference("System")
    clr.AddReference("System.Net.Http")
    from System import TimeSpan
    from System.Net.Http import HttpClient, HttpRequestMessage, HttpMethod, StringContent
    from System.Net.Http.Headers import MediaTypeHeaderValue
    import dee_telemetry

    client = HttpClient()
    client.Timeout = TimeSpan.FromSeconds(_TIMEOUT_SECONDS)
    request = HttpRequestMessage(
        HttpMethod.Post,
        dee_telemetry.SUPABASE_URL.rstrip("/") + "/rest/v1/rpc/dee_ribbon_state")
    request.Headers.Add("apikey", dee_telemetry.SUPABASE_ANON_KEY)
    request.Headers.Add("Authorization", "Bearer " + dee_telemetry.SUPABASE_ANON_KEY)
    content = StringContent(json.dumps({"check_email": email}))
    content.Headers.ContentType = MediaTypeHeaderValue("application/json")
    request.Content = content
    response = client.SendAsync(request).Result
    if not response.IsSuccessStatusCode:
        raise IOError("HTTP {0}".format(int(response.StatusCode)))
    return json.loads(response.Content.ReadAsStringAsync().Result)


def resolve_mode(root, email, fetch):
    answer = None
    if email:
        try:
            answer = fetch(email)
        except Exception:
            answer = None
    if answer in MODES:
        _save_mode(root, answer)
        return answer
    return saved_mode(root)


# ---- the folder ------------------------------------------------------------

def _merge(source, target):
    """Both folders exist (something recreated DeePack.tab while it was off).
    `target` is the newer copy: only what it lacks - the user's own settings -
    is moved across, then `source` goes."""
    for current, _dirs, files in os.walk(source):
        there = os.path.join(target, os.path.relpath(current, source))
        for name in files:
            wanted = os.path.join(there, name)
            if not os.path.exists(wanted):
                if not os.path.isdir(there):
                    os.makedirs(there)
                os.rename(os.path.join(current, name), wanted)
    shutil.rmtree(source)


def set_renamed(root, off):
    """Puts the tab folder in the wanted state. True if it was renamed."""
    tab = os.path.join(root, TAB_FOLDER)
    stash = os.path.join(root, OFF_FOLDER)
    if os.path.isdir(stash) and os.path.isdir(tab):
        _merge(stash, tab)
    if off and os.path.isdir(tab):
        os.rename(tab, stash)
        return True
    if not off and os.path.isdir(stash):
        os.rename(stash, tab)
        return True
    return False


def is_owner_copy(root):
    """The owner's source folder (only it has dashboard/) is never renamed."""
    return os.path.isdir(os.path.join(root, "dashboard"))


def apply_state(root, mode):
    """The folder side of the switch. Returns (mode in effect, restored).
    Never raises: if the folder is locked the tab is still hidden, and the
    next start tries again."""
    restored = False
    try:
        renamed = set_renamed(root, mode == "rename" and not is_owner_copy(root))
        restored = renamed and mode == "show"
    except Exception:
        pass
    if mode == "rename" and not os.path.isdir(os.path.join(root, OFF_FOLDER)):
        mode = "hide"
    return mode, restored


# ---- Revit -----------------------------------------------------------------

def _hide_tab():
    import clr
    clr.AddReference("AdWindows")
    from Autodesk.Windows import ComponentManager
    for tab in ComponentManager.Ribbon.Tabs:
        if tab.Title == TAB_NAME or tab.Id == TAB_NAME:
            tab.IsVisible = False


def _after_startup(uiapp, message, hide):
    """At the first Idling the ribbon exists: hide the tab, say why."""
    state = {"done": False}

    def hide_again(sender=None, args=None):
        try:
            _hide_tab()
        except Exception:
            pass

    def on_idling(sender, args):
        # A flag as well as an unsubscribe: IronPython does not always
        # detach a handler (see dee_accent).
        if state["done"]:
            return
        state["done"] = True
        try:
            uiapp.Idling -= on_idling
        except Exception:
            pass
        if hide:
            hide_again()
        try:
            from pyrevit import forms
            forms.alert(message, title="DeePack")
        except Exception:
            pass

    uiapp.Idling += on_idling
    if hide:
        # Opening or switching a document can redraw the ribbon.
        uiapp.ViewActivated += hide_again


def apply_at_startup(root, uiapp, email=None, fetch=None, later=None):
    """Called by startup.py. Returns the mode in effect: "show", "hide" or
    "rename". `email`, `fetch` and `later` are replaced by the tests."""
    if email is None:
        import dee_telemetry
        email = dee_telemetry.get_cached_identity()
    mode, restored = apply_state(root, resolve_mode(root, email, fetch or fetch_mode))
    later = later or _after_startup
    if mode != "show":
        later(uiapp, off_message(), True)
    elif restored:
        later(uiapp, BACK_MESSAGE, False)
    return mode
