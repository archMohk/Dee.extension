# -*- coding: utf-8 -*-
"""
Checks lib/dee_viz_cloud.py (sign-in and ACC issues) against a stand-in
for Autodesk - nothing leaves this PC. Under IronPython the real .NET web
calls are run too, against a server on this PC.

    python tools/checks/test_deeviz_cloud.py
    powershell -ExecutionPolicy Bypass -File tools/checks/run_ironpython.ps1 tools/checks/test_deeviz_cloud.py
"""
import base64
import json
import os
import socket
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "lib"))

import dee_viz_cloud as cloud
import dee_viz_link as link

FAILED = []
IRONPYTHON = sys.platform == "cli"


def check(name, ok):
    print(("ok    " if ok else "FAIL  ") + name)
    if not ok:
        FAILED.append(name)


def raised(work):
    try:
        work()
    except Exception as err:
        return u"{0}".format(err)
    return u""


def ask(port, text):
    """one plain request to a server on this PC, the whole answer"""
    client = socket.create_connection(("127.0.0.1", port), 10)
    try:
        client.sendall(text.encode("latin-1"))
        got = b""
        while True:
            piece = client.recv(65536)
            if not piece:
                return got.decode("utf-8", "replace")
            got += piece
    finally:
        client.close()


def get(port, path, host=None):
    return ask(port, "GET {0} HTTP/1.1\r\nHost: {1}\r\nConnection: close\r\n\r\n".format(
        path, host or "localhost:{0}".format(port)))


# ---- small pieces ----------------------------------------------------------
check("sign-in: the challenge matches the standard's own example",
      cloud.challenge_of("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
      == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM")
check("addresses are escaped", cloud.query([("a b", u"x/y&\u0646")]) == "a%20b=x%2Fy%26%D9%86")
check("project id without its b.", cloud.bare_id(u"b.12-3") == u"12-3" and cloud.bare_id(u"12-3") == u"12-3")

ITEM = {"id": "i1", "n": 4, "title": u"Door swing \u0628\u0627\u0628", "desc": u"x" * 1200, "status": "Open",
        "priority": "High", "who": u"Sara", "by": u"Omar", "els": [u"Host model/1003", u"STR.rvt/77"],
        "p": [1.0, 2.5, 3.0], "replies": [{"by": "A", "text": "B"}], "due": "2026-12-30",
        "img": u"data:image/jpeg;base64," + base64.b64encode(b"JPEGBYTES").decode("ascii")}
text = cloud.description(ITEM)
check("description: kept within ACC's 1000 characters, the DeeViz number always last",
      len(text) == 1000 and text.endswith(u"\nFrom DeeViz issue #4"))
short = cloud.description(dict(ITEM, desc=u"Fix it"))
check("description: what ACC has no field for is written out",
      all(w in short for w in (u"Fix it", u"Priority: High", u"Assigned to: Sara", u"Revit element ids: 1003, 77",
                               u"1.00, 2.50, 3.00", u"- A: B")))
check("picture: read from the issue", cloud.picture(ITEM["img"]) == (u".jpg", b"JPEGBYTES")
      and cloud.picture(u"") is None and cloud.picture(u"data:text/html;base64,AAAA") is None)
check("refusals say what Autodesk said",
      u"403" in cloud.error_text(403, b'{"developerMessage":"not allowed"}')
      and u"not allowed" in cloud.error_text(403, b'{"developerMessage":"not allowed"}')
      and u"Custom Integrations" in cloud.error_text(403, b"{}")
      and u"bad subtype" in cloud.error_text(400, b'{"errors":[{"detail":"bad subtype"}]}'))


# ---- a stand-in for Autodesk -----------------------------------------------
class Autodesk(object):
    def __init__(self):
        self.calls, self.issues, self.fail = [], [], {}
        self.tokens = 0

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        for part, answer in list(self.fail.items()):
            if part in url:
                status, payload = answer(method, body)
                if status:
                    return status, json.dumps(payload).encode("utf-8")
        return self.answer(method, url, headers, body)

    def answer(self, method, url, headers, body):
        def ok(payload, status=200):
            return status, json.dumps(payload).encode("utf-8")
        if url.endswith("/authentication/v2/token"):
            self.tokens += 1
            return ok({"access_token": "access{0}".format(self.tokens),
                       "refresh_token": "refresh{0}".format(self.tokens), "expires_in": 3599})
        if url.startswith("https://s3.example/"):
            return 200, b""
        if url.endswith("/project/v1/hubs"):
            return ok({"data": [{"id": "b.hub", "attributes": {"name": "Office", "region": "EMEA"}}]})
        if "topFolders" in url:
            return ok({"data": [{"id": "urn:folder:files", "attributes": {"name": "Project Files"},
                                 "relationships": {"parent": {"data": {"id": "urn:folder:root"}}}}]})
        if "projects?page" in url:
            return ok({"data": [{"id": "b.two", "attributes": {"name": "Zeta"}}],
                       "links": {"next": {"href": cloud.BASE + "/next-page"}}})
        if url.endswith("/next-page"):
            return ok({"data": [{"id": "b.one", "attributes": {"name": "alpha"}}]})
        if url.endswith("/projects/b.proj"):
            return ok({"data": {"attributes": {"name": "Tower"}}})
        if "issue-types" in url:
            return ok({"results": [
                {"title": "Design", "isActive": True, "subtypes": [
                    {"id": "sub1", "title": "Coordination", "isActive": True},
                    {"id": "sub2", "title": "Old", "isActive": False}]},
                {"title": "Gone", "isActive": False, "subtypes": [{"id": "sub3", "title": "x"}]}]})
        if url.endswith("/issues"):
            self.issues.append(json.loads(body.decode("utf-8")))
            return ok({"id": "acc{0}".format(len(self.issues)), "displayId": 100 + len(self.issues)}, 201)
        if url.endswith("/storage"):
            name = json.loads(body.decode("utf-8"))["data"]["attributes"]["name"]
            return ok({"data": {"id": "urn:adsk.objects:os.object:wip.dm.prod/" + name}}, 201)
        if "signeds3upload" in url:
            return ok({"uploadKey": "key1", "urls": ["https://s3.example/put?sig=abc"]})
        if url.endswith("/attachments"):
            return ok({"attachments": []})
        return 404, b"{}"


class Box(object):
    """what Revit keeps: the Client ID on disk, the tokens in memory"""
    def __init__(self):
        self.client, self.tokens, self.now, self.opened = u"", None, 1000.0, []

    def session(self, http, port=0):
        def save_id(value):
            self.client = value

        def save_tokens(value):
            self.tokens = None if value is None else json.loads(json.dumps(value))

        return cloud.Session(lambda: self.client, save_id, lambda: self.tokens, save_tokens,
                             http=http, opener=self.opened.append, clock=lambda: self.now, port=port)


def parts(url):
    return dict((k, link.unquote(v)) for k, _e, v in (p.partition("=") for p in url.split("?", 1)[1].split("&")))


def until(test):
    for _turn in range(200):
        if test():
            return True
        time.sleep(0.02)
    return False


def signing_in():
    autodesk, box = Autodesk(), Box()
    session = box.session(autodesk)
    check("sign-in: asks for the Client ID first",
          u"Client ID" in raised(session.sign_in) and not session.status()["configured"]
          and u"Client ID" in raised(lambda: session.setup(u"no <spaces> here"))
          and u"Client ID" in raised(lambda: session.setup(u"short")))
    session.setup(u"  abcDEF123456789  ")
    check("sign-in: the Client ID is saved", box.client == u"abcDEF123456789" and session.status()["configured"])

    status = session.sign_in()
    asked = parts(box.opened[-1])
    check("sign-in: the browser goes to Autodesk with PKCE and no secret",
          box.opened[-1].startswith(cloud.BASE + "/authentication/v2/authorize?") and status["waiting"]
          and asked["response_type"] == "code" and asked["client_id"] == u"abcDEF123456789"
          and asked["code_challenge_method"] == "S256" and asked["scope"] == cloud.SCOPES
          and asked["redirect_uri"] == u"http://localhost:{0}/callback".format(session.port)
          and "secret" not in box.opened[-1])
    port = session.port
    check("sign-in: other requests to the waiting port get nothing",
          "404" in get(port, "/favicon.ico") and "404" in get(port, "/callback?code=x", "evil.example"))
    reply = get(port, "/callback?code=stolen&state=wrong")
    check("sign-in: a wrong state is refused and the wait goes on",
          "out of date" in reply and box.tokens is None and session.status()["waiting"])
    reply = get(port, "/callback?code=CODE1&state={0}".format(asked["state"]))
    check("sign-in: the browser is told it worked", "200 OK" in reply and "Signed in" in reply)
    check("sign-in: done, and no longer waiting",
          until(lambda: not session.status()["waiting"]) and session.status()["signedIn"])
    method, url, headers, body = autodesk.calls[-1]
    sent = parts("?" + body.decode("ascii"))
    check("sign-in: the code is exchanged with the matching verifier and no Authorization header",
          method == "POST" and url.endswith("/token") and sent["code"] == "CODE1"
          and sent["grant_type"] == "authorization_code" and "Authorization" not in headers
          and cloud.challenge_of(str(sent["code_verifier"])) == asked["code_challenge"]
          and 43 <= len(sent["code_verifier"]) <= 128)
    check("sign-in: no token is ever in what the window is told",
          "access1" not in json.dumps(session.status()) and "refresh1" not in json.dumps(session.status()))

    check("token: used while fresh", session.access_token() == "access1")
    box.now += 3600
    check("token: renewed when old, with the newest refresh token",
          session.access_token() == "access2" and box.tokens["refresh"] == "refresh2"
          and parts("?" + autodesk.calls[-1][3].decode("ascii"))["refresh_token"] == "refresh1")
    box.now += 3600
    autodesk.fail["/token"] = lambda m, b: (400, {"error_description": "expired"})
    check("token: a refused renewal signs out", u"Sign in again" in raised(session.access_token)
          and box.tokens is None and not session.status()["signedIn"])
    autodesk.fail.clear()

    session.sign_in()
    asked = parts(box.opened[-1])
    get(session.port, "/callback?error=access_denied&state={0}".format(asked["state"]))
    check("sign-in: a refusal at Autodesk is reported",
          until(lambda: not session.status()["waiting"]) and "access_denied" in session.status()["error"]
          and not session.status()["signedIn"])
    session.sign_in()
    session.cancel()
    check("sign-in: can be given up", not session.status()["waiting"])


def signed_in(autodesk, box):
    box.client, box.tokens = u"abcDEF123456789", {"client_id": u"abcDEF123456789", "access": "a", "refresh": "r",
                                                  "expires": box.now + 3000}
    return box.session(autodesk)


def reading():
    autodesk, box = Autodesk(), Box()
    session = signed_in(autodesk, box)
    check("hubs, with their region", session.hubs() == [{"id": "b.hub", "name": "Office", "region": "EMEA"}])
    check("projects: every page, by name", [p["name"] for p in session.projects("b.hub")] == ["alpha", "Zeta"])
    check("project name", session.project_name("b.hub", "b.proj") == "Tower")
    types = session.issue_types("b.proj", "EMEA")
    method, url, headers, _body = autodesk.calls[-1]
    check("issue types: only the live ones, category > type",
          types == [{"id": "sub1", "name": u"Design > Coordination"}])
    check("issue types: bare project id, the hub's region",
          "/projects/proj/issue-types" in url and headers.get("x-ads-region") == "EMEA")
    session.issue_types("b.proj", "US")
    check("no region header for US", "x-ads-region" not in autodesk.calls[-1][2])


def creating():
    autodesk, box = Autodesk(), Box()
    session = signed_in(autodesk, box)
    steps = []
    result = session.create_issues({"project": "b.proj", "hub": "b.hub", "region": "EMEA", "subtype": "sub1",
                                    "publish": True, "attach": True, "items": [ITEM]},
                                   lambda done, total: steps.append((done, total)))["issues"]
    body = autodesk.issues[0]
    check("issue: made, with ACC's number", result == [{"id": "i1", "ok": True, "acc": "acc1", "no": 101}]
          and steps == [(0, 1), (1, 1)])
    check("issue: what ACC is told",
          body["title"] == ITEM["title"] and body["issueSubtypeId"] == "sub1" and body["status"] == "open"
          and body["published"] is True and body["dueDate"] == "2026-12-30" and len(body["description"]) == 1000)
    urls = [(c[0], c[1].replace(cloud.BASE, "")) for c in autodesk.calls]
    check("picture: root folder, storage, upload, finish, attach - in that order",
          [u[0] for u in urls] == ["POST", "GET", "POST", "GET", "PUT", "POST", "POST"]
          and urls[0][1] == "/construction/issues/v1/projects/proj/issues"
          and urls[1][1] == "/project/v1/hubs/b.hub/projects/b.proj/topFolders"
          and urls[2][1] == "/data/v1/projects/b.proj/storage"
          and urls[3][1].startswith("/oss/v2/buckets/wip.dm.prod/objects/")
          and urls[6][1] == "/construction/issues/v1/projects/proj/attachments")
    put = autodesk.calls[4]
    check("picture: the bytes go up with no token", put[2] == {} and put[3] == b"JPEGBYTES")
    stored = json.loads(autodesk.calls[2][3].decode("utf-8"))
    attached = json.loads(autodesk.calls[6][3].decode("utf-8"))
    one = attached["attachments"][0]
    check("picture: stored in the root folder and attached to the new issue",
          stored["data"]["relationships"]["target"]["data"]["id"] == "urn:folder:root"
          and attached["domainEntityId"] == "acc1" and one["attachmentType"] == "issue-attachment"
          and one["fileName"] == one["attachmentId"] + ".jpg" and one["storageUrn"].endswith(one["fileName"]))

    autodesk.fail["/issues"] = lambda m, b: ((400, {"detail": "status not permitted"})
                                             if b'"completed"' in b else (0, None))
    result = session.create_issues({"project": "b.proj", "subtype": "sub1", "publish": False,
                                    "items": [dict(ITEM, status="Resolved", title=u"T" * 150)]})["issues"]
    body = autodesk.issues[-1]
    check("issue: a status the project refuses falls back to Open, and says so",
          result[0]["ok"] and body["status"] == "open" and "Open" in result[0]["warning"]
          and len(body["title"]) == 100 and body["published"] is False)

    autodesk.fail["/storage"] = lambda m, b: (403, {"detail": "no upload"})
    autodesk.fail.pop("/issues")
    result = session.create_issues({"project": "b.proj", "hub": "b.hub", "subtype": "sub1", "attach": True,
                                    "items": [ITEM]})["issues"]
    check("picture: its failure does not undo the issue",
          result[0]["ok"] and "not attached" in result[0]["warning"])

    autodesk.fail = {"/issues": lambda m, b: (403, {"detail": "no access"})}
    before = len(autodesk.calls)
    result = session.create_issues({"project": "b.proj", "subtype": "sub1",
                                    "items": [ITEM, dict(ITEM, id="i2"), dict(ITEM, id="i3")]})["issues"]
    check("issue: a refused permission stops the run after one call",
          [r["ok"] for r in result] == [False, False, False] and len(autodesk.calls) == before + 1
          and "no access" in result[2]["error"])
    check("issue: nothing without a type", u"type" in raised(lambda: session.create_issues({"project": "b.p"})))
    box.tokens = None
    check("issue: nothing when not signed in",
          u"Sign in" in raised(lambda: session.issue_types("b.proj")))


def through_the_line():
    autodesk, box = Autodesk(), Box()
    line = link.Link(token="t0ken")
    line.port = 5555
    line.cloud = signed_in(autodesk, box)
    heads = {"host": "127.0.0.1:5555", "origin": "null"}

    def call(method, path, params=None, data=None):
        params = dict(params or {}, t="t0ken")
        return line.handle(method, path, params, heads,
                           b"" if data is None else json.dumps(data).encode("utf-8"))

    status, said = call("GET", "/cloud/status")
    check("line: sign-in state", status == 200 and said["signedIn"] and "access" not in said)
    check("line: needs the window's token",
          line.handle("GET", "/cloud/status", {}, heads, b"")[0] == 403)
    check("line: types and project name",
          call("GET", "/cloud/types", {"project": "b.proj"})[1]["types"][0]["id"] == "sub1"
          and call("GET", "/cloud/project", {"hub": "b.hub", "project": "b.proj"})[1]["name"] == "Tower")
    check("line: changes only by POST", call("GET", "/cloud/signout")[0] == 400 and box.tokens is not None)
    status, made = call("POST", "/cloud/issues", data={"project": "b.proj", "subtype": "sub1",
                                                       "items": [ITEM]})
    until(lambda: call("GET", "/job", {"id": made["job"]})[1]["state"] != "working")
    job = call("GET", "/job", {"id": made["job"]})[1]
    check("line: issues are made in the background and reported",
          status == 200 and job["state"] == "done" and job["result"]["issues"][0]["no"] == 101
          and job["progress"] == [1, 1])
    line._creating = True
    check("line: one run at a time",
          call("POST", "/cloud/issues", data={"project": "b.proj", "subtype": "sub1", "items": []})[0] == 400)
    line._creating = False
    check("line: sign out", call("POST", "/cloud/signout")[1]["signedIn"] is False and box.tokens is None)
    check("line: the Client ID", call("POST", "/cloud/setup", data={"clientId": "zzzzzzzzzzzz"})[0] == 200
          and box.client == u"zzzzzzzzzzzz")
    line.cloud = None
    check("line: without the cloud part, a plain answer", call("GET", "/cloud/status")[0] == 400)


# ---- the real .NET calls (IronPython) --------------------------------------
def net_calls():
    seen = []
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    port = server.getsockname()[1]

    def serve():
        while True:
            try:
                client = server.accept()[0]
            except Exception:
                return
            data = b""
            while b"\r\n\r\n" not in data:
                data += client.recv(65536)
            head, _gap, body = data.partition(b"\r\n\r\n")
            method, path, _params, headers = link.parse_head(head.decode("latin-1"))
            if headers.get("expect"):
                client.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
            while len(body) < int(headers.get("content-length") or 0):
                body += client.recv(65536)
            seen.append((method, path, headers, body))
            refused = path == "/no"
            reply = b'{"detail":"nope"}' if refused else b'{"ok":"\xd9\x86"}'
            client.sendall(("HTTP/1.1 {0}\r\nContent-Type: application/json\r\nContent-Length: {1}\r\n"
                            "Connection: close\r\n\r\n").format("400 Bad Request" if refused else "200 OK",
                                                                len(reply)).encode("ascii") + reply)
            client.shutdown(socket.SHUT_RDWR)
            client.close()

    thread = threading.Thread(target=serve)
    thread.daemon = True
    thread.start()
    base = "http://127.0.0.1:{0}".format(port)
    status, raw = cloud.net_http("GET", base + "/a?page%5Blimit%5D=200",
                                 {"Authorization": "Bearer abc", "Accept": "application/json"}, None)
    check(".NET: GET with headers, the reply's bytes",
          status == 200 and json.loads(raw.decode("utf-8")) == {"ok": u"\u0646"}
          and seen[-1][2]["authorization"] == "Bearer abc" and seen[-1][1] == "/a")
    status, raw = cloud.net_http("POST", base + "/b", {"Content-Type": "application/vnd.api+json",
                                                       "x-ads-region": "EMEA"}, u"\u0646 body".encode("utf-8"))
    check(".NET: POST body, type and region",
          status == 200 and seen[-1][3].decode("utf-8") == u"\u0646 body"
          and seen[-1][2]["content-type"] == "application/vnd.api+json" and seen[-1][2]["x-ads-region"] == "EMEA")
    status, raw = cloud.net_http("PUT", base + "/c?sig=a%2Fb", {}, b"\x00\x01\xff")
    check(".NET: PUT raw bytes, no token",
          status == 200 and seen[-1][3] == b"\x00\x01\xff" and "authorization" not in seen[-1][2])
    status, raw = cloud.net_http("GET", base + "/no", {}, None)
    check(".NET: a refusal is an answer", status == 400 and b"nope" in raw)
    server.close()
    check(".NET: nobody there is said plainly",
          u"could not be reached" in raised(lambda: cloud.net_http("GET", "http://127.0.0.1:1/x", {}, None)))


signing_in()
reading()
creating()
through_the_line()
if IRONPYTHON:
    net_calls()
else:
    print("skip  .NET web calls (need IronPython)")

print("")
print("all passed" if not FAILED else "FAILED: " + ", ".join(FAILED))
if FAILED:
    sys.exit(1)
