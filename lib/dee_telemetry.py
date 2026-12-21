# -*- coding: utf-8 -*-
"""Usage telemetry AND access control for Dee.extension, backed by Supabase.

Two things live in this one module because they share the same identity
resolution and the same "call this one line at the top of a tool" shape:

1. **Telemetry** - one row per tool run (who, which tool, when, which
   Revit model - doc.Title - was open, whether that model was
   workshared/cloud-hosted, the Revit version and the extension's commit),
   so usage is visible in one place across every machine this extension
   runs on. A run the access check REFUSED is recorded too, marked
   outcome="blocked" with the reason. All of this is only known at the
   moment a Dee tool is actually clicked (no separate "on file open" hook
   exists), which in practice covers the large majority of real sessions
   given how often these tools get used.
2. **Access control** - `check_access()` is a remote kill-switch. Every
   email is either enabled or disabled in the `allowed_users` Supabase
   table; a brand-new/never-seen email is DISABLED by default (opt-in,
   not opt-out - confirmed explicitly, not assumed) and gets a pending
   row created automatically so the owner can review and enable it from
   the dashboard. Emails are the source of truth: only the identity
   prompt is what changed from "name or email" to explicitly "email".

Design rules, in order of importance:
1. `check_access()` is a deliberate exception to "never block" - a
   license gate that doesn't actually gate anything is pointless. If the
   check itself can't be completed (no internet, Supabase down), it
   FAILS CLOSED: the tool is blocked rather than silently allowed -
   confirmed explicitly with the tool owner, not assumed, since the
   opposite (fail-open) is just as defensible a default and either one
   is a real product decision, not an engineering detail. The one
   softening is the 7-day offline grace: a recent "allowed" answer for
   the same email is trusted while the server cannot be reached (see
   _fresh_cached_allowed for how it treats categories). When even that
   is not enough, the alert names the real cause (timeout / no
   connection / server error) - see AccessCheckError.
   `log_usage()` alone (used internally by check_access on success)
   remains fire-and-forget/never-blocking - only the access CHECK itself
   is synchronous by necessity.
2. Identity is asked for ONCE per machine - a plain email via
   forms.ask_for_string (no password, no account), cached locally at
   .dee_identity.json next to this file. This function is only ever
   called from the very top of a tool's script.py, before that tool
   opens any window of its own - calling forms.ask_for_string from
   INSIDE another modal window crashes Revit (see
   feedback_no_nested_modal_ask_for_string.md); calling it first, before
   anything else runs, avoids that entirely.
3. The embedded Supabase key is the public "publishable" key, safe to
   ship in code distributed to any PC. tool_usage's RLS policy allows
   ONLY inserting new rows for anon (no select/update/delete - a leaked
   key can never read or tamper with usage data). allowed_users has NO
   direct anon access at all - anon can only call check_user_access(),
   a SECURITY DEFINER function that returns a single boolean for one
   email, never exposing the table itself - so a leaked key can check
   "is this one email enabled" and nothing else, not enumerate or read
   anyone's status.
"""
import json
import os
import sys
import threading
import time

import clr
clr.AddReference("System")
clr.AddReference("System.Net.Http")
from System import TimeSpan
from System.Net.Http import HttpClient, HttpRequestMessage, HttpMethod, StringContent
from System.Net.Http.Headers import MediaTypeHeaderValue

# archMohk's "Dee-extension-telemetry" Supabase project (a fresh project
# - a much older, long-dormant one was tried first and abandoned after
# extensive debugging: see project_dee_telemetry.md for the full story,
# including the real fix that mattered for inserts - return=minimal
# (below) avoids ever needing a SELECT policy for anon, which is also
# just the right design for tool_usage anyway (insert-only, by intent).
SUPABASE_URL = "https://gmuvmeolvkgqkmwvfbjj.supabase.co"
SUPABASE_ANON_KEY = "sb_publishable_uAWO1Q4nFmhDZ-wuMFMClw_-ezcJQtL"
TABLE_NAME = "tool_usage"

# Per-user, per-CATEGORY access control - a second, finer layer INSIDE the
# existing enabled/expires_at gate, not a replacement for it. A user who is
# globally enabled has every category allowed by default (opt-OUT, not
# opt-in - see check_user_access's own handling of allowed_users.categories:
# only an EXPLICIT `false` for a category blocks it, a missing key or `true`
# both pass through). That is the opposite default from a brand-new EMAIL
# (which starts disabled) - deliberately: this is about narrowing an
# existing grant, not about who gets in at all.
#
# These two dicts and the SQL function's own category logic share these
# same six codes - keep them in sync by hand if a category is ever renamed
# or added. The owner dashboard reads both dicts from this file, so keep
# them plain literals.
CATEGORY_NAMES = {
    "coordination": "Coordination & Links",
    "cloud": "Cloud (ACC)",
    "views_sheets": "Views, Sheets & Documentation",
    "health": "Health, Cleanup & Session",
    "rooms": "Rooms & Quantities",
    "productivity": "Productivity & Alignment Tools",
}

# tool_name (exactly the string every check_access("X") call already
# passes) -> category code, or None for a tool that is DELIBERATELY never
# category-gated (About.panel's meta/admin tools). None as an explicit
# value - rather than simply leaving the tool out of this dict - lets
# tools/checks/check_tool_categories.py tell "excluded on purpose" apart from
# "developer forgot to categorize this", which a bare KeyError could not.
# A tool_name genuinely ABSENT from this dict behaves identically to None
# at runtime (see check_access() below) - a gap here fails safe for the
# user (never silently blocks anyone), never safe for the developer (the
# checker exists precisely to make that gap loud instead of invisible).
# Generated by scanning every check_access("X") call site under
# DeePack.tab and mapping its panel to one of the six categories above
# (scratchpad/generate_tool_categories.py, not committed) - not hand-typed.
TOOL_CATEGORIES = {
    # Coordination & Links (10 tools)
    "DeeBIMview": "coordination",
    "DeeCoord": "coordination",
    "DeeLINK": "coordination",
    "DeeLinkDist": "coordination",
    "DeeLinkMAP": "coordination",
    "DeeLinkReview": "coordination",
    "DeeMAPLink": "coordination",
    "DeeRelink": "coordination",
    "DeeSheetLinks": "coordination",
    "DeeSuperLINK": "coordination",
    "DeeLinkManagement": "coordination",
    # Cloud (ACC) (16 tools)
    "DeeGUID": "cloud",
    "DeePubCheck": "cloud",
    "DeePublisher": "cloud",
    "DeeRelinquish": "cloud",
    "DeeSPublish": "cloud",
    "DeeInitiator": "cloud",
    "DeeWAudit": "cloud",
    "DeeWBatchSaveToCloud": "cloud",
    "DeeWBatchUpgrade": "cloud",
    "DeeWClean": "cloud",
    "DeeWConsume": "cloud",
    "DeeWPackage": "cloud",
    "DeeWPublish": "cloud",
    "DeeWSharing": "cloud",
    "DeeWSync": "cloud",
    "DeeWTransfer": "cloud",
    "DeeWTransmit": "cloud",
    "DeeDropToSurface": "productivity",
    "DeeSVTemplate": "views_sheets",
    "DeeDWG2Draft": "views_sheets",
    "DeePDF2Draft": "views_sheets",
    # Views, Sheets & Documentation (16 tools)
    "Dee3D": "views_sheets",
    "DeeViz": "views_sheets",
    "DeeAligner": "views_sheets",
    "DeeCordiPoint": "views_sheets",
    "DeeGrid": "views_sheets",
    "DeeIFC": "views_sheets",
    "DeeLevels": "views_sheets",
    "DeeMono": "views_sheets",
    "DeeNWCs": "views_sheets",
    "DeePrinter": "views_sheets",
    "DeeReLevel": "views_sheets",
    "DeeSchedule": "views_sheets",
    "DeeScheduleXL": "views_sheets",
    "DeeSheet": "views_sheets",
    "DeeVSDupl": "views_sheets",
    "DeeVTemplate": "views_sheets",
    "DeeView": "views_sheets",
    "DeeViewAdjust": "views_sheets",
    "Dee3DView": "views_sheets",
    # Health, Cleanup & Session (8 tools)
    "DeeCleaner": "health",
    "DeeCloseAll": "health",
    "DeeForce": "health",
    "DeeGetDWG": "health",
    "DeeHealth": "health",
    "DeeJournal": "health",
    "DeeJoin": "health",
    "DeeOpener": "health",
    "DeeParam": "health",
    "DeeRehoster": "health",
    "DeeSYNC": "health",
    # Rooms & Quantities (5 tools)
    "DeeDistributor": "rooms",
    "DeeFinisher": "rooms",
    "DeeQs": "rooms",
    "DeeRoomStamp": "rooms",
    "DeeRoomXYD": "rooms",
    # Productivity & Alignment Tools (14 tools)
    "AlignBottom": "productivity",
    "AlignCenter": "productivity",
    "AlignLeft": "productivity",
    "AlignMiddle": "productivity",
    "AlignRight": "productivity",
    "AlignTop": "productivity",
    "DeeAI": "productivity",
    "DeeAssemb": "productivity",
    "DeeBlocktoFamily": "productivity",
    "DeeFacade": "productivity",
    "DeeFamily": "productivity",
    "DeeStairs": "productivity",
    "DeeFilter": "productivity",
    "DeeLazy": "productivity",
    "DeeTransmit": "productivity",
    "DeeCtotopo": "productivity",
    "DeeMCP": "productivity",
    "DistributeHorizontal": "productivity",
    "DistributeVertical": "productivity",
    # About.panel - meta/admin, deliberately never category-gated.
    "DeeControl": None,
    "DeeInterface": None,
    "DeeAccount": None,
    "DeeIcon": None,
    "Update": None,
    "Version": None,
    "WebSite": None,
    "WhatsApp": None,
}

_THIS_DIR = os.path.dirname(__file__)
_IDENTITY_PATH = os.path.join(_THIS_DIR, ".dee_identity.json")
_STATUS_PATH = os.path.join(_THIS_DIR, ".dee_access_status.json")

_client = HttpClient()
# Every check_access() call used to wait on this client with the .NET
# default timeout (100 s) ON THE UI THREAD - a flaky connection meant a
# frozen Revit for well over a minute before the "could not verify"
# alert. 5 s is plenty for one small RPC; a slow network falls through
# to the cached answer below instead.
_REQUEST_TIMEOUT_SECONDS = 5
_client.Timeout = TimeSpan.FromSeconds(_REQUEST_TIMEOUT_SECONDS)

# A fresh "allowed" answer is reused for this long without a round-trip
# (so a user clicking ten tools in a row pays for one check, not ten).
# Denials are never cached - enabling a user on the dashboard takes
# effect on their very next click.
_ACCESS_CACHE_TTL_SECONDS = 6 * 60 * 60
# When Supabase cannot be reached at all, the last "allowed" answer is
# trusted for this long so a flight / site visit / outage does not lock
# a paying user out of every tool. After that, fail closed as before.
# Unlike the 6 h reuse window above, this grace is NOT limited to the
# one category that was checked last - see _fresh_cached_allowed.
_OFFLINE_GRACE_SECONDS = 7 * 24 * 60 * 60


class AccessCheckError(Exception):
    """The access check could not be COMPLETED - as opposed to completing
    and answering "no". `kind` says why, so the alert can tell the user
    the truth instead of always blaming their internet:

      "timeout" - the server accepted the connection but did not answer
                  inside _REQUEST_TIMEOUT_SECONDS (live case: Supabase's
                  gateway was up but its Postgres never replied)
      "offline" - could not reach it at all (DNS, refused, TLS, proxy)
      "server"  - it answered with an HTTP error or an unreadable reply
      "other"   - anything else

    `detail` is the technical one-liner (exception type + message, or
    the HTTP status and the server's own message); `status` is the HTTP
    status code for kind "server", else None."""

    def __init__(self, kind, detail, status=None, seconds=None):
        Exception.__init__(self, detail)
        self.kind = kind
        self.detail = detail
        self.status = status
        self.seconds = seconds

    def short(self):
        """One line, for logs and the small alerts that show str(e)."""
        if self.kind == "timeout":
            return u"the access server did not answer in time"
        if self.kind == "offline":
            return u"no connection to the access server"
        if self.kind == "server":
            return u"the access server returned an error ({0})".format(self.detail)
        return self.detail

    def __unicode__(self):
        return u"{0} - {1}".format(self.short(), self.detail) if self.kind in ("timeout", "offline") else self.short()

    def __str__(self):
        # IronPython's str IS unicode, so non-English .NET messages (a
        # localized Windows) pass through intact - an ascii-"replace"
        # here turned them into "?????" in UserInfo's "Could not check".
        return self.__unicode__()


def _exception_chain(exc):
    """[(type name, message), ...] from `exc` down through its .NET
    InnerException chain. IronPython hands a .NET failure over as a
    Python exception whose .clsException is the real one; a task's
    .Result wraps the real failure in an AggregateException, so the
    outermost message is always the useless "One or more errors
    occurred."."""
    chain = []
    cur = getattr(exc, "clsException", None) or exc
    while cur is not None and len(chain) < 6:
        try:
            name = cur.GetType().Name
        except Exception:
            name = type(cur).__name__
        try:
            msg = cur.Message
        except Exception:
            try:
                msg = str(cur)
            except Exception:
                msg = repr(cur)
        chain.append((name, msg))
        cur = getattr(cur, "InnerException", None)
    return chain


def _classify_failure(exc):
    """Turn whatever the HTTP stack raised into an AccessCheckError."""
    if isinstance(exc, AccessCheckError):
        return exc
    chain = _exception_chain(exc)
    names = " ".join(n for n, _ in chain).lower()
    texts = " ".join(m for _, m in chain if m).lower()
    # The most specific entry is the innermost one that is not just the
    # AggregateException wrapper.
    shown = [c for c in chain if c[0] != "AggregateException"] or chain
    name, msg = shown[-1]
    detail = u"{0}: {1}".format(name, msg)[:300]
    if ("taskcanceled" in names or "operationcanceled" in names
            or "timed out" in texts or "timeout" in texts):
        return AccessCheckError("timeout", detail, seconds=int(_client.Timeout.TotalSeconds))
    if any(k in names for k in ("webexception", "httprequestexception",
                                "socketexception", "ioexception")):
        return AccessCheckError("offline", detail)
    return AccessCheckError("other", detail)


def _as_access_error(exc):
    try:
        return _classify_failure(exc)
    except Exception:
        return AccessCheckError("other", u"{0}".format(repr(exc)))


def _human_age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 3600:
        n = max(1, seconds // 60)
        return u"{0} minute{1}".format(n, u"" if n == 1 else u"s")
    if seconds < 2 * 86400:
        n = seconds // 3600
        return u"{0} hour{1}".format(n, u"" if n == 1 else u"s")
    return u"{0} days".format(seconds // 86400)


# What a cached answer is made of. The status file's top level is always
# the LAST answer (UserInfo, the branding bar and DeeCall read that and
# must keep working); "by_category" additionally remembers the latest
# answer per category, so one fresh check can vouch for the rest.
_ENTRY_FIELDS = ("allowed", "reason", "warning", "expires_at", "is_admin",
                 "checked_at", "email", "category")


def _compact_entry(entry):
    return dict((k, entry[k]) for k in _ENTRY_FIELDS if k in entry)


def _status_entries(status, email):
    """{category key: cached answer} for `email`, from a status dict as
    load_cached_status() returns it. The key is the category code, or ""
    for a check with no category. {} if the cache belongs to someone else.
    A cache written before by_category existed has only its top level,
    which is then the single entry."""
    if not status or (status.get("email") or "") != (email or ""):
        return {}
    entries = {}
    by_category = status.get("by_category")
    if isinstance(by_category, dict):
        for key, entry in by_category.items():
            if isinstance(entry, dict):
                entries[key] = entry
    top_key = status.get("category") or ""
    if top_key not in entries:
        entries[top_key] = status
    return entries


def _is_fresh_allowed(entry, max_age_seconds):
    if not entry.get("allowed"):
        return False
    checked_at = float(entry.get("checked_at") or 0)
    return checked_at > 0 and (time.time() - checked_at) <= max_age_seconds


def _fresh_cached_allowed(email, category, max_age_seconds, any_category=False):
    """A cached ALLOWED answer for this email younger than
    max_age_seconds, else None. Never raises.

    Default: only an answer for this same category counts - the 6 h
    reuse window must not let a "cloud" check vouch for a tool in a
    category that was never asked about.

    any_category=True is for the OFFLINE grace only. check_user_access
    allows a category unless it is EXPLICITLY switched off, so a fresh
    allowed answer for ANY category proves the account is enabled and
    not expired, and a category nobody has ever seen switched off
    inherits that - exactly what the server would have said. What it
    never does is override a known denial: if the last answer for this
    very category was "no", it stays no until a live check says
    otherwise."""
    try:
        entries = _status_entries(load_cached_status(), email)
        own = entries.get(category or "")
        if own is not None and not own.get("allowed"):
            return None
        if own is not None and _is_fresh_allowed(own, max_age_seconds):
            return own
        if not any_category:
            return None
        best = None
        for entry in entries.values():
            if not _is_fresh_allowed(entry, max_age_seconds):
                continue
            if best is None or float(entry.get("checked_at") or 0) > float(best.get("checked_at") or 0):
                best = entry
        return best
    except Exception:
        return None


def _offline_note(email, category):
    """Why the offline grace did not apply - the last line of the
    failure alert, so "could not verify" never leaves the user guessing
    whether waiting would help."""
    try:
        entries = _status_entries(load_cached_status(), email)
        own = entries.get(category or "")
        if own is not None and not own.get("allowed"):
            return (u"At the last check ({0} ago) access to this tool was not "
                    u"active, so it cannot run without a connection."
                    .format(_human_age(time.time() - float(own.get("checked_at") or 0))))
        allowed = [float(e.get("checked_at") or 0) for e in entries.values() if e.get("allowed")]
        if not allowed:
            return (u"No successful access check is saved on this PC for this "
                    u"account yet, so there is nothing to fall back on.")
        return (u"The last successful check was {0} ago. Tools can only run "
                u"without a connection for {1} days after one."
                .format(_human_age(time.time() - max(allowed)),
                        _OFFLINE_GRACE_SECONDS // 86400))
    except Exception:
        return u""


def _failure_dialog_text(err, email, category):
    """The body of the "Access Check Failed" alert: what actually went
    wrong, the technical detail, and why the offline grace did not help."""
    if err.kind == "timeout":
        lead = (u"The Dee access server did not answer within {0} seconds.\n\n"
                u"Your internet connection is probably fine - the server may be "
                u"down or overloaded. Try again in a few minutes."
                .format(err.seconds or _REQUEST_TIMEOUT_SECONDS))
    elif err.kind == "offline":
        lead = (u"Could not reach the Dee access server.\n\n"
                u"Check your internet connection (and any VPN or firewall) "
                u"and try again.")
    elif err.kind == "server":
        hint = u"This is a problem on the server side, not your connection."
        if err.status in (401, 403):
            hint = u"The server rejected this extension's access key."
        elif err.status == 404:
            hint = u"The access function was not found on the server."
        lead = (u"The Dee access server returned an error.\n\n{0} "
                u"Try again in a few minutes.".format(hint))
    else:
        lead = u"Could not verify access to this tool."
    parts = [lead, u"Details: {0}".format(err.detail), _offline_note(email, category)]
    if err.kind != "offline":
        parts.append(u"If it keeps happening, contact us:\n{0}".format(CONTACT_INFO))
    return u"\n\n".join(p for p in parts if p)


def clear_identity():
    """Deletes the saved email so the next check_access() call prompts
    again - used by the User Info window's "Re-enter Email", and
    internally by check_access() itself for the same option. Never
    raises: a missing file is not an error."""
    try:
        os.remove(_IDENTITY_PATH)
    except Exception:
        pass


def get_cached_identity():
    """Returns the saved email WITHOUT prompting - None if never set.
    Safe to call from any context (e.g. the branding bar) since it
    never opens a dialog and never blocks or touches the network."""
    return _load_identity()


def _save_status(result, email=None, category=None):
    """Best-effort local cache of the last check_access() result - used
    for display (the branding bar) and, when stamped with email /
    category / checked_at, as the short-TTL and offline-grace cache
    check_access() consults (see _fresh_cached_allowed). Never raises -
    losing this is harmless, the next click simply does a live check."""
    try:
        data = dict(result)
        data.pop("by_category", None)
        data["checked_at"] = time.time()
        if email:
            data["email"] = email
        if category:
            data["category"] = category
        # Remember the latest answer per category too (same email only -
        # a different account starts clean), so the offline grace can tell
        # "never asked about this category" from "was told no".
        by_category = {}
        if email:
            for key, entry in _status_entries(load_cached_status(), email).items():
                by_category[key] = _compact_entry(entry)
        by_category[category or ""] = _compact_entry(data)
        data["by_category"] = by_category
        with open(_STATUS_PATH, "w") as f:
            json.dump(data, f)
    except Exception:
        pass


def load_cached_status():
    """Returns the last check_access() result dict (allowed/reason/
    warning/expires_at), or None if never checked yet or unreadable.
    Purely local/cached - never hits the network - so it must never be
    used to GATE access, only to display it."""
    try:
        if os.path.exists(_STATUS_PATH):
            with open(_STATUS_PATH, "r") as f:
                return json.load(f)
    except Exception:
        pass
    return None


def status_summary():
    """A short, display-ready status string for the branding bar, e.g.
    "Active", "Active - renew soon", or "Access: <reason>" for the rare
    case a stale cached status shows denied (a genuinely denied user's
    tool window never opens in the first place, since check_access()
    exits before that - this branch is defensive, not a normal path).
    Returns "" if check_access() has never run yet (e.g. this module
    was imported some other way)."""
    status = load_cached_status()
    if not status:
        return ""
    if not status.get("allowed"):
        headline = _DENIAL_HEADLINES.get(status.get("reason"), "inactive")
        return "Access: " + headline
    if status.get("warning"):
        return "Active - renew soon"
    return "Active"


def _load_identity():
    if os.path.exists(_IDENTITY_PATH):
        try:
            with open(_IDENTITY_PATH, "r") as f:
                data = json.load(f)
            email = (data.get("email") or data.get("name") or "").strip().lower()
            if email:
                return email
        except Exception:
            pass
    return None


def _save_identity(email):
    try:
        with open(_IDENTITY_PATH, "w") as f:
            json.dump({"email": email}, f)
    except Exception:
        pass


def _windows_username():
    try:
        return os.environ.get("USERNAME") or "unknown"
    except Exception:
        return "unknown"


def _machine_name():
    try:
        return os.environ.get("COMPUTERNAME") or "unknown"
    except Exception:
        return "unknown"


def _active_file_name():
    """The currently open Revit model's name (doc.Title - works for both
    local and cloud/ACC-hosted models, and already excludes the .rvt
    extension). None if there's no active document (e.g. a zero-doc
    tool) or anything about reading it fails - never raises, and a
    missing value here must never block check_access()/log_usage()."""
    try:
        from pyrevit import HOST_APP
        doc = HOST_APP.doc
        if doc is None:
            return None
        return doc.Title or None
    except Exception:
        return None


def _is_workshared():
    """doc.IsWorkshared - same property this codebase already reads
    elsewhere (e.g. lib/dee_align_service.py, DeeCloseAll.pushbutton).
    None (not False) when it can't be determined at all, so the
    dashboard can tell "checked, not workshared" apart from "unknown"."""
    try:
        from pyrevit import HOST_APP
        doc = HOST_APP.doc
        if doc is None:
            return None
        return bool(doc.IsWorkshared)
    except Exception:
        return None


def _is_cloud_model():
    """Whether the open model is ACC/BIM360-hosted. GetCloudModelPath() is
    documented to THROW (not return None) for a non-cloud document -
    confirmed before writing this, not assumed - so a caught exception
    there means "confirmed local", a definite False, not "unknown". The
    outer try/except still covers genuine unknowns (no doc at all)."""
    try:
        from pyrevit import HOST_APP
        doc = HOST_APP.doc
        if doc is None:
            return None
        try:
            return doc.GetCloudModelPath() is not None
        except Exception:
            return False
    except Exception:
        return None


def _revit_version():
    """"2026" and so on, or None."""
    try:
        from pyrevit import HOST_APP
        return str(HOST_APP.version) or None
    except Exception:
        return None


def _extension_version(root=None):
    """Short commit id of the extension on this PC, so the dashboard can
    show who has not updated. Read straight from the files (no git.exe).
    None for a copy that came from neither git nor the update mirror."""
    try:
        root = root or os.path.dirname(_THIS_DIR)
        git = os.path.join(root, ".git")
        if os.path.isdir(git):
            with open(os.path.join(git, "HEAD"), "r") as f:
                head = f.read().strip()
            if not head.startswith("ref: "):
                return head[:7] or None
            ref = head[5:]
            loose = os.path.join(git, *ref.split("/"))
            if os.path.isfile(loose):
                with open(loose, "r") as f:
                    return f.read().strip()[:7] or None
            with open(os.path.join(git, "packed-refs"), "r") as f:
                for line in f:
                    if line.strip().endswith(" " + ref):
                        return line[:7]
            return None
        import dee_update_source
        commit = dee_update_source.installed_commit(root)
        return str(commit)[:7] if commit else None
    except Exception:
        return None


def get_or_prompt_identity():
    """Returns the saved email, prompting ONCE (a single text-entry
    dialog) the very first time any Dee tool runs on this machine. Must
    be called before the calling tool opens any window of its own - see
    this module's docstring. Never raises: if the prompt itself fails
    for any reason, falls back to the Windows username so a usage row
    can still be recorded rather than lost (that fallback value will
    never match a real email in allowed_users, so check_access() would
    correctly treat it as an unrecognized/disabled identity)."""
    email = _load_identity()
    if email:
        return email

    try:
        from pyrevit import forms
        entered = forms.ask_for_string(
            default="",
            prompt="First time using a Dee tool on this PC - enter your "
                   "email (asked once, then remembered):",
            title="Dee.extension"
        )
        # Lowercased here (not just in the SQL check_user_access function,
        # which already normalizes case for the access DECISION) so the
        # value actually STORED in tool_usage matches allowed_users
        # consistently - otherwise "Name@x.com" vs "name@x.com" pass the
        # same access check but show up as two different people in the
        # dashboard (live-caught: exactly this happened on first use).
        email = (entered or "").strip().lower()
    except Exception:
        email = ""

    if not email:
        email = _windows_username()

    _save_identity(email)
    return email


def _post_row(row):
    """POST one tool_usage row; returns the HTTP status."""
    url = "{0}/rest/v1/{1}".format(SUPABASE_URL.rstrip("/"), TABLE_NAME)
    request = HttpRequestMessage(HttpMethod.Post, url)
    request.Headers.Add("apikey", SUPABASE_ANON_KEY)
    request.Headers.Add("Authorization", "Bearer " + SUPABASE_ANON_KEY)
    request.Headers.Add("Prefer", "return=minimal")
    content = StringContent(json.dumps(row))
    content.Headers.ContentType = MediaTypeHeaderValue("application/json")
    request.Content = content
    return int(_client.SendAsync(request).Result.StatusCode)


def _send(tool_name, user_email, file_name, is_workshared, is_cloud, details=None):
    """`details` holds the newer columns (revit_version, ext_version,
    outcome, reason). A database that does not have them yet refuses the
    whole row, so a normal run is then sent again without them. A blocked
    attempt is dropped instead: without "outcome" it would be counted as a
    tool that ran."""
    try:
        if not SUPABASE_URL or not SUPABASE_ANON_KEY:
            return
        row = {
            "tool_name": tool_name,
            "user_name": user_email,
            "windows_username": _windows_username(),
            "machine_name": _machine_name(),
            "file_name": file_name,
            "is_workshared": is_workshared,
            "is_cloud": is_cloud,
        }
        extra = dict((k, v) for k, v in (details or {}).items() if v is not None)
        status = _post_row(dict(row, **extra))
        if extra and 400 <= status < 500 and extra.get("outcome") != "blocked":
            _post_row(row)
    except Exception:
        pass


def log_usage(tool_name):
    """Fire-and-forget usage log - never blocks, never raises. Called
    internally by check_access() on a successful (allowed) check; also
    safe to call standalone if a tool ever needs logging without the
    access gate for some reason."""
    _log(tool_name, {})


def log_blocked(tool_name, reason):
    """Same, for a run the access check refused."""
    try:
        _log(tool_name, {"outcome": "blocked", "reason": reason})
    except Exception:
        pass


def _log(tool_name, details):
    """Every Revit-API-derived value (file name, workshared/cloud status) is
    read HERE, synchronously, on the calling thread - Revit's API is not
    safe to call from a background thread. Live-caught: file_name (a
    cheap, near-instant property read) worked fine when this was computed
    inside the background thread, but is_workshared/is_cloud silently
    came back None for real events - moving all of it here, before the
    thread is spawned, fixed it. Only the actual network POST (the slow,
    blocking part _send() exists to hide) stays backgrounded."""
    try:
        user_email = get_or_prompt_identity()
    except Exception:
        user_email = _windows_username()

    file_name = _active_file_name()
    is_workshared = _is_workshared()
    is_cloud = _is_cloud_model()
    details = dict(details, revit_version=_revit_version(),
                   ext_version=_extension_version())

    t = threading.Thread(target=_send, args=(tool_name, user_email, file_name,
                                             is_workshared, is_cloud, details))
    t.daemon = True
    t.start()


CONTACT_INFO = (
    "WhatsApp: https://wa.me/archMKD\n"
    "Website: https://www.archmkd.com"
)

# Keyed on the "reason" field check_user_access() returns for a denial -
# see that SQL function's own definition for the exact set of reasons.
# "category_disabled" is templated - {0} is filled from CATEGORY_NAMES by
# check_access() below, since the headline needs to name the SPECIFIC
# category that is blocked, not just say access is off.
_DENIAL_HEADLINES = {
    "not_registered": "This email has not been set up for Dee.extension access yet.",
    "disabled": "Your access to Dee.extension tools is not currently active.",
    "expired": "Your Dee.extension subscription has expired.",
    "category_disabled": "Your access to {0} tools is not currently active.",
}


def _check_user_access_sync(email, tool_category=None):
    """Calls the check_user_access(text, text) RPC. Returns the parsed
    response dict - {"allowed": bool, "reason": str, "warning": str|None,
    "expires_at": str|None, "pending_new_users": list|None, "is_admin":
    bool} - see that SQL function's own definition for exactly what each
    field means. "is_admin" lets a caller (e.g. DeeCall) know instantly,
    from the cached status alone, whether to show admin-only controls -
    always re-verify live right before anything that actually acts on
    it, since a cached value can go stale. Raises on any failure (network,
    non-2xx, bad/unexpected JSON) so the caller can tell 'checked and
    disallowed' apart from 'could not check at all' - those two cases are
    handled differently by check_access() below.

    `tool_category` is included in the request body ONLY when truthy, so
    a call for an uncategorized tool (see TOOL_CATEGORIES) is byte-
    identical to a call from before category gating existed at all - the
    RPC's own `tool_category text DEFAULT NULL` then applies exactly the
    same as if this were still the old 1-argument function."""
    url = "{0}/rest/v1/rpc/check_user_access".format(SUPABASE_URL.rstrip("/"))
    payload = {"check_email": email}
    if tool_category:
        payload["tool_category"] = tool_category
    body = json.dumps(payload)
    request = HttpRequestMessage(HttpMethod.Post, url)
    request.Headers.Add("apikey", SUPABASE_ANON_KEY)
    request.Headers.Add("Authorization", "Bearer " + SUPABASE_ANON_KEY)
    content = StringContent(body)
    content.Headers.ContentType = MediaTypeHeaderValue("application/json")
    request.Content = content
    try:
        response = _client.SendAsync(request).Result
        response_body = response.Content.ReadAsStringAsync().Result
        status = int(response.StatusCode)
        ok = bool(response.IsSuccessStatusCode)
    except Exception as e:
        raise _as_access_error(e)
    if not ok:
        raise AccessCheckError("server", _server_error_detail(status, response_body), status=status)
    try:
        result = json.loads(response_body)
    except Exception:
        result = None
    if not isinstance(result, dict) or "allowed" not in result:
        raise AccessCheckError(
            "server", u"HTTP {0}: unexpected reply: {1}".format(status, (response_body or u"")[:120]),
            status=status)
    return result


def _server_error_detail(status, body):
    """'HTTP 404: <the server's own message>' - PostgREST and Supabase's
    gateway both answer errors as JSON with a "message" field."""
    message = u""
    try:
        parsed = json.loads(body)
        if isinstance(parsed, dict):
            message = parsed.get("message") or parsed.get("error") or u""
    except Exception:
        pass
    if not message:
        message = (body or u"").strip()
    message = u"{0}".format(message)[:200]
    return u"HTTP {0}: {1}".format(status, message) if message else u"HTTP {0}".format(status)


def refresh_status(email, tool_category=None):
    """Runs a live check_user_access call for `email`, caches the
    result (same cache check_access() itself uses), and returns it.
    Raises AccessCheckError on failure (network/Supabase problem) -
    unlike check_access()
    this does NOT show an alert or exit, since it's meant for a caller
    (the User Info window's "Check Now") that wants to handle the
    failure itself rather than being gated/blocked by it.

    `tool_category` defaults to None - UserInfo.pushbutton's existing
    call site (`refresh_status(email)`, checking overall status rather
    than any one tool) needs no change and always sees the true global
    status, never a stale category-specific denial."""
    result = _check_user_access_sync(email, tool_category=tool_category)
    _save_status(result, email=email, category=tool_category)
    return result


def _switched_off():
    """True if the dashboard switched DeePack off for this user."""
    try:
        import dee_visibility
        return dee_visibility.is_off()
    except Exception:
        return False


def is_allowed(tool_name):
    """check_access() for code that runs with nobody watching (DeeSchedule):
    the same rules and the same caches, but it never prompts, alerts or
    exits. Returns (allowed, reason). Logs the usage when allowed."""
    if _switched_off():
        return False, "DeePack is turned off for this account."
    email = get_cached_identity()
    if not email:
        return False, "Not signed in to Dee.extension on this PC yet - open any Dee tool once."
    category = TOOL_CATEGORIES.get(tool_name)
    result = _fresh_cached_allowed(email, category, _ACCESS_CACHE_TTL_SECONDS)
    if result is None:
        try:
            result = _check_user_access_sync(email, tool_category=category)
            _save_status(result, email=email, category=category)
        except Exception as e:
            result = _fresh_cached_allowed(email, category, _OFFLINE_GRACE_SECONDS,
                                           any_category=True)
            if result is None:
                return False, u"Could not verify access to {0} ({1}).".format(
                    tool_name, _as_access_error(e).short())
    if not result.get("allowed"):
        reason = result.get("reason")
        log_blocked(tool_name, reason)
        headline = _DENIAL_HEADLINES.get(reason, _DENIAL_HEADLINES["disabled"])
        return False, headline.format(CATEGORY_NAMES.get(category, "these"))
    try:
        log_usage(tool_name)
    except Exception:
        pass
    return True, ""


def check_access(tool_name):
    """Call this ONE line, first thing, at the top of a tool's script.py
    (before any window/forms call of its own - see get_or_prompt_identity's
    docstring for why). Resolves the user's email (prompting once per
    machine), checks it against allowed_users, and either returns
    normally (access granted - also fires log_usage() in the background,
    and shows a one-time non-blocking reminder if the subscription is
    expiring within 30 days) or ends the script via sys.exit() after
    showing why: not registered / disabled / expired, or undeterminable
    (network/Supabase problem - fails CLOSED by design, see this module's
    docstring point 1). A denied user gets an "Re-enter Email" option in
    case they mistyped it the first time - clears the local cache and
    re-checks rather than leaving them stuck with a typo forever."""
    from pyrevit import forms

    # The owner's switch. A hidden tab can still be reached by a keyboard
    # shortcut or a Quick Access button.
    if _switched_off():
        import dee_visibility
        forms.alert(dee_visibility.off_message(), title="DeePack")
        sys.exit()
        return

    try:
        email = get_or_prompt_identity()
    except Exception:
        email = _windows_username()

    # None for a tool that's either deliberately excluded (TOOL_CATEGORIES
    # maps it to None) or simply not yet categorized (absent from the
    # dict entirely) - both cases skip category gating identically, see
    # TOOL_CATEGORIES's own docstring comment for why that's the safe
    # direction for a gap to fail in.
    category = TOOL_CATEGORIES.get(tool_name)

    from_cache = False
    result = _fresh_cached_allowed(email, category, _ACCESS_CACHE_TTL_SECONDS)
    if result is not None:
        from_cache = True
    else:
        try:
            result = refresh_status(email, tool_category=category)
        except Exception as e:
            # Server unreachable / slow: honour the last allowed answer
            # for a while rather than locking the user out on the spot.
            # Any category's fresh "allowed" counts (never over a known
            # denial of THIS category) - see _fresh_cached_allowed.
            result = _fresh_cached_allowed(email, category, _OFFLINE_GRACE_SECONDS,
                                           any_category=True)
            if result is None:
                # Say what actually failed. This used to always read
                # "check your internet connection", which sent a user
                # chasing their wifi while the server's database was down.
                forms.alert(
                    _failure_dialog_text(_as_access_error(e), email, category),
                    title="Dee.extension - Access Check Failed")
                sys.exit()
                return
            from_cache = True

    if not result.get("allowed"):
        reason = result.get("reason")
        log_blocked(tool_name, reason)   # before the alert: the script ends after it
        headline = _DENIAL_HEADLINES.get(reason, _DENIAL_HEADLINES["disabled"])
        if reason == "category_disabled":
            headline = headline.format(CATEGORY_NAMES.get(category, "these"))
        choice = forms.alert(
            "{0}\n\nSigned in as: {1}\n\nContact us to activate or renew:\n{2}"
            .format(headline, email, CONTACT_INFO),
            title="Dee.extension - Access Required",
            options=["OK", "Re-enter Email"])
        if choice == "Re-enter Email":
            clear_identity()
            check_access(tool_name)
            return
        sys.exit()
        return

    # Reminders and admin notices only on a LIVE check - a cached answer
    # would otherwise repeat the same popup on every click for hours.
    warning = None if from_cache else result.get("warning")
    if warning:
        forms.alert(warning, title="Dee.extension - Subscription Reminder")

    # Only present at all when the calling email is an admin
    # (allowed_users.is_admin) - check_user_access() stamps notified_at on
    # the rows it returns here in the same call, so this fires exactly
    # once per new pending user, not on every subsequent click.
    pending = None if from_cache else result.get("pending_new_users")
    if pending:
        lines = "\n".join(
            u"- {0} (first seen {1})".format(p.get("email"), p.get("first_seen"))
            for p in pending)
        forms.alert(
            u"New user(s) waiting for approval:\n\n{0}\n\nEnable them from the "
            u"dashboard.".format(lines),
            title="Dee.extension - New User(s)")

    log_usage(tool_name)
