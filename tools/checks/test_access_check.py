# -*- coding: utf-8 -*-
"""Tests for the access gate in lib/dee_telemetry.py - the offline grace
across categories and the honest "Access Check Failed" alert.

dee_telemetry needs .NET (clr), so this runs under pyRevit's IronPython,
not CPython:

    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_access_check.py

No Revit, no Supabase and no real account: the status file is a throwaway
temp file, pyrevit.forms is a stub that records the alert, and the HTTP
failures come from tiny local sockets so the exception shapes are the real
ones the .NET stack raises (a task's .Result wraps them in an
AggregateException - the very thing the old alert never looked inside).
"""
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import types
import unittest

import clr
clr.AddReference("System")
clr.AddReference("System.Net.Http")
from System import TimeSpan
from System.Net.Http import HttpClient

HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "lib"))
import dee_telemetry as T  # noqa: E402

EMAIL = "tester@example.com"
H = 3600
DAY = 24 * H


def tool_in(category):
    for name, cat in sorted(T.TOOL_CATEGORIES.items()):
        if cat == category:
            return name
    raise AssertionError("no tool in category " + category)


# ---- stubs --------------------------------------------------------------

class Alerts(object):
    def __init__(self):
        self.calls = []

    def alert(self, msg, **kw):
        self.calls.append((msg, kw))
        return "OK"


ALERTS = Alerts()
_forms = types.ModuleType("pyrevit.forms")
_forms.alert = ALERTS.alert
_pyrevit = types.ModuleType("pyrevit")
_pyrevit.forms = _forms
sys.modules["pyrevit"] = _pyrevit
sys.modules["pyrevit.forms"] = _forms


class Base(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        os.remove(self.path)
        self._saved = (T._STATUS_PATH, T.get_or_prompt_identity, T.log_usage,
                       T._check_user_access_sync, T._client, T.SUPABASE_URL,
                       T.get_cached_identity, T.log_blocked)
        T._STATUS_PATH = self.path
        T.get_or_prompt_identity = lambda: EMAIL
        T.get_cached_identity = lambda: EMAIL        # never read this PC's real identity file
        self.logged = []
        T.log_usage = lambda name: self.logged.append(name)
        self.blocked = []
        T.log_blocked = lambda name, reason: self.blocked.append((name, reason))
        self.live_calls = []
        del ALERTS.calls[:]

    def tearDown(self):
        (T._STATUS_PATH, T.get_or_prompt_identity, T.log_usage,
         T._check_user_access_sync, T._client, T.SUPABASE_URL,
         T.get_cached_identity, T.log_blocked) = self._saved
        if os.path.exists(self.path):
            os.remove(self.path)

    # -- fixtures
    def seed(self, answers, email=EMAIL, legacy=False):
        """answers: [(category or None, allowed, age_seconds)]. The status
        file's top level is the most recent one, as _save_status writes it."""
        now = time.time()
        entries, newest = {}, None
        for category, allowed, age in answers:
            e = {"allowed": allowed, "reason": "ok" if allowed else "category_disabled",
                 "checked_at": now - age, "email": email}
            if category:
                e["category"] = category
            entries[category or ""] = e
            if newest is None or e["checked_at"] > newest["checked_at"]:
                newest = e
        data = dict(newest)
        if not legacy:
            data["by_category"] = entries
        with open(self.path, "w") as f:
            json.dump(data, f)

    def server_down(self, kind="timeout"):
        def boom(email, tool_category=None):
            self.live_calls.append(tool_category)
            raise T.AccessCheckError(kind, u"simulated {0}".format(kind), seconds=5)
        T._check_user_access_sync = boom

    def server_says(self, allowed=True):
        def reply(email, tool_category=None):
            self.live_calls.append(tool_category)
            return {"allowed": allowed, "reason": "ok" if allowed else "disabled"}
        T._check_user_access_sync = reply

    def run_gate(self, tool):
        """check_access(tool) -> True if it let the tool run."""
        try:
            T.check_access(tool)
        except SystemExit:
            return False
        return True


# ---- offline grace ------------------------------------------------------

class OfflineGrace(Base):
    def test_other_category_inherits_the_grace(self):
        # The live case: the only cached answer was "cloud", 15 h old.
        self.seed([("cloud", True, 15 * H)])
        self.server_down()
        self.assertTrue(self.run_gate(tool_in("productivity")))
        self.assertEqual(ALERTS.calls, [])
        self.assertEqual(len(self.logged), 1)

    def test_same_category_still_gets_the_grace(self):
        self.seed([("cloud", True, 15 * H)])
        self.server_down()
        self.assertTrue(self.run_gate(tool_in("cloud")))

    def test_uncategorised_tool_gets_the_grace(self):
        self.seed([("cloud", True, 15 * H)])
        self.server_down()
        self.assertTrue(self.run_gate("DeeControl"))      # About.panel: category None

    def test_a_known_denial_of_this_category_is_not_bypassed(self):
        self.seed([("cloud", False, 1 * H), ("productivity", True, 1 * H)])
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("cloud")))
        self.assertIn("not active", ALERTS.calls[0][0])
        # ...while the category that was allowed keeps working
        del ALERTS.calls[:]
        self.assertTrue(self.run_gate(tool_in("productivity")))

    def test_grace_runs_out_after_seven_days(self):
        self.seed([("cloud", True, 8 * DAY)])
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("productivity")))
        text = ALERTS.calls[0][0]
        self.assertIn("8 days ago", text)
        self.assertIn("7 days", text)

    def test_another_account_is_not_trusted(self):
        self.seed([("cloud", True, 1 * H)], email="someone.else@example.com")
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("cloud")))
        self.assertIn("nothing to fall back on", ALERTS.calls[0][0])

    def test_no_cache_at_all(self):
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("cloud")))
        self.assertIn("nothing to fall back on", ALERTS.calls[0][0])

    def test_cache_written_before_by_category_existed(self):
        self.seed([("cloud", True, 15 * H)], legacy=True)
        self.server_down()
        self.assertTrue(self.run_gate(tool_in("cloud")))
        self.assertTrue(self.run_gate(tool_in("rooms")))

    def test_legacy_denial_blocks_its_category_only_for_that_category(self):
        self.seed([("cloud", False, 1 * H)], legacy=True)
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("cloud")))

    def test_is_allowed_for_deeschedule(self):
        self.seed([("cloud", True, 15 * H)])
        self.server_down()
        ok, why = T.is_allowed(tool_in("productivity"))
        self.assertTrue(ok, why)
        self.seed([("cloud", True, 8 * DAY)])
        ok, why = T.is_allowed(tool_in("productivity"))
        self.assertFalse(ok)
        self.assertIn("did not answer in time", why)


# ---- the 6 h reuse window must stay per-category ---------------------------

class FreshReuse(Base):
    def test_fresh_answer_is_reused_only_for_its_own_category(self):
        self.seed([("cloud", True, 1 * H)])
        self.server_says(True)
        self.assertTrue(self.run_gate(tool_in("cloud")))
        self.assertEqual(self.live_calls, [])                    # served from cache
        self.assertTrue(self.run_gate(tool_in("coordination")))
        self.assertEqual(self.live_calls, ["coordination"])      # had to ask the server


# ---- what is remembered -----------------------------------------------------

class SaveStatus(Base):
    def test_per_category_memory_and_unchanged_top_level(self):
        T._save_status({"allowed": True, "reason": "ok", "is_admin": True}, email=EMAIL, category="cloud")
        T._save_status({"allowed": False, "reason": "category_disabled"}, email=EMAIL, category="rooms")
        top = T.load_cached_status()
        # top level = the LAST answer, exactly what UserInfo / the branding bar read
        self.assertFalse(top["allowed"])
        self.assertEqual(top["reason"], "category_disabled")
        self.assertEqual(top["category"], "rooms")
        self.assertEqual(sorted(top["by_category"]), ["cloud", "rooms"])
        self.assertTrue(top["by_category"]["cloud"]["allowed"])
        self.assertTrue(top["by_category"]["cloud"]["is_admin"])
        self.assertEqual(T.status_summary(), "Access: " + T._DENIAL_HEADLINES["category_disabled"])

    def test_by_category_is_not_nested_into_itself(self):
        for cat in ("cloud", "rooms", "cloud", None):
            T._save_status({"allowed": True, "reason": "ok"}, email=EMAIL, category=cat)
        top = T.load_cached_status()
        self.assertEqual(sorted(top["by_category"]), ["", "cloud", "rooms"])
        for entry in top["by_category"].values():
            self.assertNotIn("by_category", entry)
            self.assertNotIn("pending_new_users", entry)

    def test_a_different_account_starts_clean(self):
        T._save_status({"allowed": True, "reason": "ok"}, email=EMAIL, category="cloud")
        T._save_status({"allowed": True, "reason": "ok"}, email="new@example.com", category="rooms")
        self.assertEqual(sorted(T.load_cached_status()["by_category"]), ["rooms"])

    def test_legacy_file_is_upgraded_on_the_next_save(self):
        self.seed([("cloud", True, 2 * H)], legacy=True)
        T._save_status({"allowed": True, "reason": "ok"}, email=EMAIL, category="rooms")
        self.assertEqual(sorted(T.load_cached_status()["by_category"]), ["cloud", "rooms"])


# ---- real failures from the real .NET stack -----------------------------------

class Server(object):
    """One-connection-at-a-time HTTP server on loopback. reply=None accepts
    and then never answers (a hung database behind a live gateway)."""

    def __init__(self, reply):
        self.reply = reply          # one (status, text), or a list of them
        self.bodies = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.conns = []
        t = threading.Thread(target=self._run)
        t.daemon = True
        t.start()

    def _run(self):
        try:
            while True:
                conn, _ = self.sock.accept()
                self.conns.append(conn)
                if self.reply is None:
                    continue
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                head, _, body = data.partition(b"\r\n\r\n")
                m = re.search(b"content-length: *([0-9]+)", head, re.I)
                need = int(m.group(1)) if m else 0
                while len(body) < need:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    body += chunk
                self.bodies.append(body)
                status, text = self.reply.pop(0) if isinstance(self.reply, list) else self.reply
                payload = text.encode("utf-8")
                conn.sendall(("HTTP/1.1 {0}\r\nContent-Type: application/json\r\n"
                              "Content-Length: {1}\r\nConnection: close\r\n\r\n"
                              .format(status, len(payload))).encode("ascii") + payload)
                conn.close()
        except Exception:
            pass

    def close(self):
        for c in self.conns + [self.sock]:
            try:
                c.close()
            except Exception:
                pass


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class RealFailures(Base):
    def point_at(self, port, seconds=1):
        T.SUPABASE_URL = "http://127.0.0.1:{0}".format(port)
        client = HttpClient()
        client.Timeout = TimeSpan.FromSeconds(seconds)
        T._client = client

    def check(self, reply, seconds=1):
        server = Server(reply)
        try:
            self.point_at(server.port, seconds)
            return T._check_user_access_sync(EMAIL)
        finally:
            server.close()

    def failure(self, reply, seconds=1):
        try:
            self.check(reply, seconds)
        except T.AccessCheckError as e:
            return e
        self.fail("expected AccessCheckError")

    def test_a_good_answer_passes_straight_through(self):
        r = self.check(("200 OK", json.dumps({"allowed": True, "reason": "ok"})))
        self.assertTrue(r["allowed"])

    def test_hung_server_is_a_timeout_not_an_internet_problem(self):
        started = time.time()
        e = self.failure(None, seconds=1)
        self.assertLess(time.time() - started, 6)
        self.assertEqual(e.kind, "timeout")
        self.assertEqual(e.seconds, 1)
        self.assertNotIn("One or more errors", e.detail)         # unwrapped the AggregateException
        self.assertIn("TaskCanceled", e.detail)

    # Windows retries SYNs to a closed loopback port for ~2 s before it
    # reports "refused", so these two need a timeout longer than that or
    # the timeout would (correctly) win.
    def test_refused_connection_is_offline(self):
        self.point_at(free_port(), seconds=8)
        try:
            T._check_user_access_sync(EMAIL)
            self.fail("expected AccessCheckError")
        except T.AccessCheckError as e:
            self.assertEqual(e.kind, "offline", e.detail)

    def test_http_503_is_a_server_error_with_the_servers_own_words(self):
        e = self.failure(("503 Service Unavailable", json.dumps({"message": "database is restarting"})))
        self.assertEqual((e.kind, e.status), ("server", 503))
        self.assertIn("database is restarting", e.detail)

    def test_missing_function_is_explained(self):
        e = self.failure(("404 Not Found", json.dumps({
            "code": "PGRST202", "message": "Could not find the function public.check_user_access"})))
        self.assertEqual(e.status, 404)
        text = T._failure_dialog_text(e, EMAIL, "cloud")
        self.assertIn("function was not found on the server", text)
        self.assertIn("PGRST202" if "PGRST202" in e.detail else "Could not find the function", text)

    def test_unreadable_reply_is_a_server_error(self):
        e = self.failure(("200 OK", "<html>captive portal</html>"))
        self.assertEqual(e.kind, "server")
        self.assertIn("unexpected reply", e.detail)

    def test_reply_without_allowed_is_a_server_error(self):
        e = self.failure(("200 OK", json.dumps({"hello": 1})))
        self.assertEqual(e.kind, "server")

    def test_the_alert_a_user_would_see_for_a_hung_server(self):
        self.seed([("cloud", True, 9 * DAY)])                    # grace used up
        server = Server(None)
        try:
            self.point_at(server.port, seconds=1)
            self.assertFalse(self.run_gate(tool_in("rooms")))
        finally:
            server.close()
        msg, kw = ALERTS.calls[0]
        self.assertEqual(kw["title"], "Dee.extension - Access Check Failed")
        self.assertIn("did not answer within 1 seconds", msg)
        self.assertIn("probably fine", msg)
        self.assertIn("Details: TaskCanceledException", msg)
        self.assertIn("9 days ago", msg)
        self.assertIn("contact us", msg)
        self.assertNotIn("check your internet connection and try again", msg)

    def test_the_alert_for_no_connection_says_so(self):
        self.point_at(free_port(), seconds=8)
        self.assertFalse(self.run_gate(tool_in("rooms")))
        msg = ALERTS.calls[0][0]
        self.assertIn("Could not reach the Dee access server", msg)
        self.assertIn("internet connection", msg)


# ---- what gets recorded ------------------------------------------------------

class BlockedAttempts(Base):
    def test_a_denial_is_recorded_with_its_reason(self):
        self.server_says(False)
        self.assertFalse(self.run_gate(tool_in("rooms")))
        self.assertEqual(self.blocked, [(tool_in("rooms"), "disabled")])
        self.assertEqual(self.logged, [])

    def test_an_unattended_denial_is_recorded_too(self):
        self.server_says(False)
        ok, _ = T.is_allowed(tool_in("rooms"))
        self.assertFalse(ok)
        self.assertEqual(self.blocked, [(tool_in("rooms"), "disabled")])

    def test_an_allowed_run_is_not_a_block(self):
        self.server_says(True)
        self.assertTrue(self.run_gate(tool_in("rooms")))
        self.assertEqual(self.blocked, [])

    def test_a_check_that_could_not_complete_is_not_a_block(self):
        self.server_down()
        self.assertFalse(self.run_gate(tool_in("rooms")))
        self.assertEqual(self.blocked, [])


class UsageRows(Base):
    """What goes on the wire, against a database with and without the new columns."""

    def send(self, statuses, details):
        server = Server([(s, "") for s in statuses])
        try:
            T.SUPABASE_URL = "http://127.0.0.1:{0}".format(server.port)
            client = HttpClient()
            client.Timeout = TimeSpan.FromSeconds(5)
            T._client = client
            T._send("DeeSheet", EMAIL, "Tower", True, False, details)
            return [json.loads(b.decode("utf-8")) for b in server.bodies]
        finally:
            server.close()

    def test_new_columns_go_when_the_database_takes_them(self):
        rows = self.send(["201 Created"], {"revit_version": "2026", "ext_version": "abc1234"})
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["revit_version"], rows[0]["ext_version"]), ("2026", "abc1234"))

    def test_an_older_database_still_gets_the_usage_row(self):
        rows = self.send(["400 Bad Request", "201 Created"],
                         {"revit_version": "2026", "ext_version": None})
        self.assertEqual(len(rows), 2)
        self.assertNotIn("revit_version", rows[1])
        self.assertNotIn("ext_version", rows[0])                 # unknown values are left out
        self.assertEqual(rows[1]["tool_name"], "DeeSheet")

    def test_an_older_database_never_counts_a_block_as_a_run(self):
        rows = self.send(["400 Bad Request", "201 Created"],
                         {"outcome": "blocked", "reason": "disabled"})
        self.assertEqual(len(rows), 1)

    def test_the_real_log_calls_reach_the_wire(self):
        server = Server(("201 Created", ""))
        try:
            T.SUPABASE_URL = "http://127.0.0.1:{0}".format(server.port)
            client = HttpClient()
            client.Timeout = TimeSpan.FromSeconds(5)
            T._client = client
            real_log_usage, real_log_blocked = self._saved[2], self._saved[7]
            real_log_blocked("DeeSheet", "expired")
            real_log_usage("DeeView")
            deadline = time.time() + 10
            while len(server.bodies) < 2 and time.time() < deadline:
                time.sleep(0.05)
            rows = dict((r["tool_name"], r) for r in
                        (json.loads(b.decode("utf-8")) for b in server.bodies))
            self.assertEqual(rows["DeeSheet"]["outcome"], "blocked")
            self.assertEqual(rows["DeeSheet"]["reason"], "expired")
            self.assertNotIn("outcome", rows["DeeView"])
            self.assertEqual(rows["DeeView"]["user_name"], EMAIL)
            self.assertEqual(len(rows["DeeView"]["ext_version"]), 7)   # this checkout's commit
        finally:
            server.close()

    def test_a_server_error_is_not_retried(self):
        rows = self.send(["503 Service Unavailable", "201 Created"], {"revit_version": "2026"})
        self.assertEqual(len(rows), 1)


class ExtensionVersion(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, path, text):
        full = os.path.join(self.root, *path.split("/"))
        if not os.path.isdir(os.path.dirname(full)):
            os.makedirs(os.path.dirname(full))
        with open(full, "w") as f:
            f.write(text)

    def test_from_a_git_checkout(self):
        self.write(".git/HEAD", "ref: refs/heads/master\n")
        self.write(".git/refs/heads/master", "0123456789abcdef\n")
        self.assertEqual(T._extension_version(self.root), "0123456")

    def test_from_packed_refs(self):
        self.write(".git/HEAD", "ref: refs/heads/master\n")
        self.write(".git/packed-refs", "# pack-refs\nfedcba9876543210 refs/heads/master\n")
        self.assertEqual(T._extension_version(self.root), "fedcba9")

    def test_from_the_update_mirror(self):
        self.write("lib/.dee_mirror_manifest.json", json.dumps({"commit": "abcdef0123456789"}))
        self.assertEqual(T._extension_version(self.root), "abcdef0")

    def test_a_hand_copied_folder_has_none(self):
        self.assertIsNone(T._extension_version(self.root))


# ---- the error object itself -------------------------------------------------

class ErrorObject(unittest.TestCase):
    def test_non_ascii_detail_never_breaks_str_or_format(self):
        e = T.AccessCheckError("other", u"اختبار é")
        self.assertIsInstance(str(e), str)
        self.assertIn(u"ا", u"Could not check - {0}".format(e))   # the way UserInfo prints it
        self.assertTrue("Could not check - {0}".format(e))

    def test_classifier_passes_python_errors_through_as_other(self):
        e = T._as_access_error(ValueError("bad"))
        self.assertEqual(e.kind, "other")
        self.assertIn("bad", e.detail)

    def test_human_age(self):
        self.assertEqual(T._human_age(30), u"1 minute")
        self.assertEqual(T._human_age(15 * H), u"15 hours")
        self.assertEqual(T._human_age(3 * DAY), u"3 days")


if __name__ in ("__main__", "<module>"):
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]) \
        if __name__ == "__main__" else unittest.TestSuite(
            unittest.defaultTestLoader.loadTestsFromTestCase(c)
            for c in (OfflineGrace, FreshReuse, SaveStatus, RealFailures,
                      BlockedAttempts, UsageRows, ExtensionVersion, ErrorObject))
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
