# -*- coding: utf-8 -*-
"""
dee_viz_cloud
Autodesk's cloud, for DeeViz: sign in, and create ACC issues from DeeViz's
issues. It talks to Autodesk Platform Services only.

The sign-in is the one every other Dee ACC tool uses (lib/acc_auth): the same
Autodesk app from acc_config.json and the same saved login, so whoever is
signed in there is signed in here, and the other way round. Only the waiting
for the browser is DeeViz's own, because acc_auth's would freeze Revit until
the sign-in page comes back. That page is Autodesk's own (3-legged OAuth with
PKCE): there is no app secret and DeeViz never sees a password.

No Revit API here. All HTTP goes through one function, so the whole module
runs against a stand-in (tools/checks/test_deeviz_cloud.py).
"""
import base64
import hashlib
import json
import os
import select
import socket
import threading
import time
import uuid

from dee_viz_link import close_socket, hang_up, parse_head

BASE = "https://developer.api.autodesk.com"
SIGN_IN_WAIT = 300                      # Autodesk's code lasts five minutes
_STATUS = {u"Open": u"open", u"In progress": u"in_progress",
           u"Resolved": u"completed", u"Closed": u"closed"}
_UNRESERVED = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.~"


class CloudError(Exception):
    def __init__(self, message, status=0):
        Exception.__init__(self, message)
        self.status = status


# ==========================================================================
# small pieces
# ==========================================================================
def quote(value):
    raw = bytearray(u"{0}".format(value).encode("utf-8"))
    return "".join(chr(b) if chr(b) in _UNRESERVED else "%%%02X" % b for b in raw)


def query(pairs):
    return "&".join("{0}={1}".format(quote(k), quote(v)) for k, v in pairs)


def _b64url(raw):
    text = base64.urlsafe_b64encode(raw)
    if not isinstance(text, str):
        text = text.decode("ascii")
    return text.rstrip("=")


def challenge_of(verifier):
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def bare_id(project):
    """The Issues API wants the project id without the "b." in front."""
    return project[2:] if (project or u"").startswith(u"b.") else project


def error_text(status, raw):
    """What Autodesk said, whichever of its shapes it used."""
    said = u""
    try:
        data = json.loads(raw.decode("utf-8"))
        first = (data.get("errors") or [{}])[0] if isinstance(data, dict) else {}
        for source in (data, first):
            for key in ("detail", "developerMessage", "errorMessage", "reason", "message",
                        "error_description", "title", "error"):
                value = source.get(key)
                if value and isinstance(value, type(u"")):
                    said = value
                    break
            if said:
                break
    except Exception:
        said = raw[:200].decode("utf-8", "replace") if raw else u""
    hint = u""
    if status == 403:
        hint = (u" Check that you may create issues in this project, and that your ACC admin "
                u"added the Client ID in acc_config.json under Custom Integrations.")
    return u"Autodesk said {0}: {1}{2}".format(status, said or u"no reason", hint)


def description(item):
    """Everything about a DeeViz issue that ACC has no field for, within
    ACC's limit of 1000 characters."""
    lines = []
    if item.get("desc"):
        lines += [item["desc"], u""]
    for label, value in ((u"Priority", item.get("priority")), (u"Assigned to", item.get("who")),
                         (u"About", item.get("on")), (u"Raised by", item.get("by"))):
        if value:
            lines.append(u"{0}: {1}".format(label, value))
    keys = item.get("els") or []
    if keys:
        ids = u", ".join(k.rsplit(u"/", 1)[-1] for k in keys[:20])
        lines.append(u"Revit element ids: " + ids + (u" ..." if len(keys) > 20 else u""))
    point = item.get("p")
    if point:
        lines.append(u"Position in the model (m): {0:.2f}, {1:.2f}, {2:.2f}".format(*point))
    for reply in item.get("replies") or []:
        lines.append(u"- {0}: {1}".format(reply.get("by") or u"Reply", reply.get("text") or u""))
    last = u"From DeeViz issue #{0}".format(item.get("n") or u"?")
    return u"\n".join(lines)[:1000 - len(last) - 1] + u"\n" + last


def picture(data_url):
    """(extension, bytes) of a data: picture, or None."""
    head, comma, body = (data_url or u"").partition(u",")
    if not comma or not head.startswith(u"data:image/") or not head.endswith(u";base64"):
        return None
    ext = u".png" if u"png" in head else u".jpg"
    try:
        return ext, base64.b64decode(body.encode("ascii"))
    except Exception:
        return None


def local_address(url):
    """(port, path) of an address on this PC, or None."""
    for start in (u"http://localhost:", u"http://127.0.0.1:"):
        if (url or u"").startswith(start):
            port, _slash, path = url[len(start):].partition(u"/")
            if port.isdigit():
                return int(port), u"/" + path
    return None


def net_http(method, url, headers, body):
    """(status, bytes), through .NET - IronPython's own SSL is not to be
    relied on. A refusal is an answer, not an exception."""
    import clr
    clr.AddReference("System")        # Uri and WebRequest may not be loaded yet
    from System import Array, Byte, Uri
    from System.IO import MemoryStream
    from System.Net import ServicePointManager, SecurityProtocolType, WebException, WebRequest
    try:
        ServicePointManager.SecurityProtocol = (ServicePointManager.SecurityProtocol
                                                | SecurityProtocolType.Tls12)
    except Exception:
        pass
    request = WebRequest.Create(Uri(url))
    request.Method = method
    request.Timeout = 90000
    for key, value in headers.items():
        if key.lower() == "content-type":
            request.ContentType = value
        elif key.lower() == "accept":
            request.Accept = value
        else:
            request.Headers.Add(key, value)
    try:
        if body is not None:
            data = Array[Byte](bytearray(body))
            request.ContentLength = data.Length
            stream = request.GetRequestStream()
            try:
                stream.Write(data, 0, data.Length)
            finally:
                stream.Close()
        answer = request.GetResponse()
    except WebException as err:
        answer = err.Response
        if answer is None:
            raise CloudError(u"Autodesk could not be reached: {0}".format(err.Message))
    try:
        memory = MemoryStream()
        answer.GetResponseStream().CopyTo(memory)
        return int(answer.StatusCode), bytes(bytearray(memory.ToArray()))
    finally:
        answer.Close()


def open_browser(url):
    import clr
    clr.AddReference("System")
    from System.Diagnostics import Process, ProcessStartInfo
    start = ProcessStartInfo(url)
    start.UseShellExecute = True
    Process.Start(start)


# ==========================================================================
# one user's session
# ==========================================================================
class Session(object):
    def __init__(self, auth, http=None, opener=None, clock=time.time):
        self.auth = auth                # lib/acc_auth, or a stand-in
        self.http = http or net_http
        self.opener = opener or open_browser
        self.clock = clock
        self.error = u""
        self.url = u""
        self._pending = None            # (state, verifier, client id, redirect uri)
        self._listener = None
        self._port, self._path = 0, u"/"
        self._refused = None            # a token Autodesk will not take
        self._folders = {}
        self._lock = threading.Lock()

    # ---- the sign-in ------------------------------------------------------
    def app(self):
        """(client id, redirect uri) from acc_config.json, or None."""
        try:
            client, redirect = self.auth.app_settings()
        except Exception:
            return None
        if not client or not redirect or client.startswith("YOUR_"):
            return None
        return client, redirect

    def _stored(self):
        """The saved login, if it can be used without a browser."""
        with self._lock:      # a refresh token works once: one thread at a time
            try:
                token = self.auth.get_access_token(interactive=False, scope=self.auth.SCOPE_CREATE)
            except Exception:
                return None
        return None if token == self._refused else token

    def status(self):
        waiting = self._listener is not None
        configured = self.app() is not None
        return {"configured": configured, "waiting": waiting, "error": self.error, "url": self.url,
                "signedIn": configured and not waiting and self._stored() is not None,
                "account": self.auth.get_active_account() if configured else u""}

    def cancel(self):
        """Stops waiting for the browser."""
        sock, self._listener = self._listener, None
        self._pending, self.url = None, u""
        if sock is not None:
            close_socket(sock)

    def sign_in(self):
        app = self.app()
        if app is None:
            raise CloudError(u"This PC has no acc_config.json, which Dee's ACC tools sign in with.")
        client, redirect = app
        address = local_address(redirect)
        if address is None:
            raise CloudError(u"The redirect_uri in acc_config.json has to start with http://localhost:")
        self.cancel()
        port, self._path = address
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", port))
        except Exception:
            close_socket(sock)
            raise CloudError(u"Port {0} is in use on this PC, so the sign-in cannot come back. "
                             u"Close other sign-in windows and try again.".format(port))
        sock.listen(4)
        sock.settimeout(1.0)
        self._port = sock.getsockname()[1]
        verifier = _b64url(os.urandom(48))
        state = uuid.uuid4().hex
        self._pending = (state, verifier, client, redirect)
        self.url = u"{0}/authentication/v2/authorize?{1}".format(BASE, query([
            ("response_type", "code"), ("client_id", client), ("redirect_uri", redirect),
            ("scope", self.auth.SCOPES), ("state", state), ("code_challenge", challenge_of(verifier)),
            ("code_challenge_method", "S256")]))
        self.error = u""
        self._listener = sock
        thread = threading.Thread(target=self._listen, args=(sock,))
        thread.daemon = True
        thread.start()
        try:
            self.opener(self.url)
        except Exception:
            self.error = u"The browser did not open: use the link below."
        return self.status()

    def _listen(self, sock):
        # an error escaping a background thread could take Revit with it, and
        # so can "continue" inside an "except": see dee_viz_link.Link._serve
        deadline = self.clock() + SIGN_IN_WAIT
        while self._listener is sock:
            client = None
            try:
                if self.clock() > deadline:
                    self.cancel()
                    self.error = u"The sign-in was not finished in time. Try again."
                    return
                if select.select([sock], [], [], 1.0)[0]:
                    client = sock.accept()[0]
            except:                                              # noqa: E722
                time.sleep(0.2)
            if client is None:
                continue
            try:
                self._answer(client, sock)
            except:                                              # noqa: E722
                pass
            finally:
                hang_up(client)

    def _answer(self, client, sock):
        client.settimeout(10)
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 65536:
            piece = client.recv(8192)
            if not piece:
                return
            data += piece
        method, path, params, headers = parse_head(data.partition(b"\r\n\r\n")[0].decode("latin-1"))
        ours = headers.get("host") in ("localhost:{0}".format(self._port), "127.0.0.1:{0}".format(self._port))
        if method != "GET" or path.rstrip("/") != self._path.rstrip("/") or not ours:
            client.sendall(_page(404, u"Nothing here."))
            return
        # an old tab coming back must not end the sign-in that is under way
        mine = self._pending is not None and params.get("state") == self._pending[0]
        ok, message = self.finish_sign_in(params)
        client.sendall(_page(200 if ok else 400, message))
        if mine and self._listener is sock:
            self.cancel()

    def finish_sign_in(self, params):
        """(ok, what to tell the user) for what the browser came back with."""
        pending = self._pending
        if not pending or params.get("state") != pending[0]:
            return False, u"This sign-in page is out of date. Press Sign in again in DeeViz."
        if params.get("error") or not params.get("code"):
            self.error = u"Autodesk did not sign you in: {0}".format(
                params.get("error_description") or params.get("error") or u"no code came back")
            return False, self.error
        try:
            status, raw = self.http(
                "POST", BASE + "/authentication/v2/token", {"Content-Type": "application/x-www-form-urlencoded"},
                query([("client_id", pending[2]), ("grant_type", "authorization_code"), ("code", params["code"]),
                       ("redirect_uri", pending[3]), ("code_verifier", pending[1])]).encode("ascii"))
            if status != 200:
                raise CloudError(error_text(status, raw), status)
            self.auth.save_login(json.loads(raw.decode("utf-8")))
        except Exception as err:
            self.error = u"{0}".format(err)
            return False, self.error
        self.error, self._refused = u"", None
        return True, u"Signed in. You can close this tab and go back to DeeViz."

    def access_token(self, refused=None):
        """The saved login's token; with `refused`, a newer one than that."""
        if refused is None:
            token = self._stored()
            if token is None:
                raise CloudError(u"Sign in to Autodesk first.", 401)
            return token
        with self._lock:
            token = self.auth.renew_access_token(scope=self.auth.SCOPE_CREATE)
        if not token or token == refused:
            self._refused = refused
            raise CloudError(u"Your Autodesk sign-in has expired. Sign in again.", 401)
        return token

    # ---- calls -----------------------------------------------------------
    def api(self, method, url, body=None, region=None, kind="application/json"):
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        token = None
        for _turn in (0, 1):
            token = self.access_token(refused=token)
            headers = {"Authorization": "Bearer " + token, "Accept": kind}
            if data is not None:
                headers["Content-Type"] = kind
            if region and region != "US":
                headers["x-ads-region"] = str(region)
            status, raw = self.http(method, url if url.startswith("https:") else BASE + url, headers, data)
            if status != 401:
                break
        if status == 401:
            self._refused = token          # offer the sign-in again
        if status >= 300:
            raise CloudError(error_text(status, raw), status)
        return json.loads(raw.decode("utf-8")) if raw else {}

    def hubs(self):
        found = self.api("GET", "/project/v1/hubs").get("data") or []
        return [{"id": h["id"], "name": h["attributes"]["name"],
                 "region": h["attributes"].get("region") or u""} for h in found]

    def projects(self, hub):
        url = "/project/v1/hubs/{0}/projects?page%5Blimit%5D=200".format(quote(hub))
        out = []
        for _page_number in range(50):
            data = self.api("GET", url)
            out += [{"id": p["id"], "name": p["attributes"]["name"]} for p in data.get("data") or []]
            url = ((data.get("links") or {}).get("next") or {}).get("href")
            if not url:
                break
        return sorted(out, key=lambda p: p["name"].lower())

    def project_name(self, hub, project):
        data = self.api("GET", "/project/v1/hubs/{0}/projects/{1}".format(quote(hub), quote(project)))
        return data["data"]["attributes"]["name"]

    def issue_types(self, project, region=None):
        """The project's issue types, as ACC lists them: category > type."""
        data = self.api("GET", "/construction/issues/v1/projects/{0}/issue-types?include=subtypes&limit=200"
                        .format(quote(bare_id(project))), region=region)
        out = []
        for group in data.get("results") or []:
            if group.get("isActive") is False:
                continue
            for sub in group.get("subtypes") or []:
                if sub.get("isActive") is not False:
                    out.append({"id": sub["id"], "name": u"{0} > {1}".format(group.get("title"), sub.get("title"))})
        return out

    # ---- issues ----------------------------------------------------------
    def create_issues(self, data, progress=None):
        """One ACC issue for each item. {issues: [{id, ok, acc, no, error,
        warning}]}; a refused sign-in or permission stops the run."""
        project, region = data.get("project"), data.get("region")
        subtype, items = data.get("subtype"), data.get("items") or []
        if not project or not subtype:
            raise CloudError(u"Choose the project and the issue type first.")
        url = "/construction/issues/v1/projects/{0}/issues".format(quote(bare_id(project)))
        out, stopped = [], None
        for number, item in enumerate(items):
            if progress:
                progress(number, len(items))
            result = {"id": item.get("id"), "ok": False}
            out.append(result)
            if stopped:
                result["error"] = stopped
                continue
            body = {"title": (item.get("title") or u"DeeViz issue {0}".format(item.get("n")))[:100],
                    "issueSubtypeId": subtype, "status": _STATUS.get(item.get("status"), u"open"),
                    "description": description(item), "published": bool(data.get("publish"))}
            if item.get("due"):
                body["dueDate"] = item["due"]
            try:
                try:
                    made = self.api("POST", url, body, region)
                except CloudError as err:
                    if err.status != 400 or body["status"] == u"open":
                        raise
                    body["status"] = u"open"      # the project does not allow that one on a new issue
                    made = self.api("POST", url, body, region)
                    result["warning"] = u"ACC made it as Open: {0}".format(err)
                result.update({"ok": True, "acc": made["id"], "no": made.get("displayId")})
            except Exception as err:
                result["error"] = u"{0}".format(err)
                if getattr(err, "status", 0) in (401, 403):
                    stopped = result["error"]
                made = None
            if made is None:
                continue
            if data.get("attach") and picture(item.get("img")):
                try:
                    self.attach(data.get("hub"), project, region, made["id"], item)
                except Exception as err:
                    result["warning"] = u"The picture was not attached: {0}".format(err)
        if progress:
            progress(len(items), len(items))
        return {"issues": out}

    def _upload_folders(self, hub, project):
        """Where an attachment's storage may be made: the project's root
        folder, else Project Files itself."""
        if project not in self._folders:
            data = self.api("GET", "/project/v1/hubs/{0}/projects/{1}/topFolders"
                            .format(quote(hub), quote(project)))
            found = []
            for folder in data.get("data") or []:
                attributes = folder.get("attributes") or {}
                if (attributes.get("name") or attributes.get("displayName")) == u"Project Files":
                    parent = (((folder.get("relationships") or {}).get("parent") or {}).get("data") or {}).get("id")
                    found = [f for f in (parent, folder.get("id")) if f]
                    break
            if not found:
                raise CloudError(u"The project's Project Files folder was not found.")
            self._folders[project] = found
        return self._folders[project]

    def attach(self, hub, project, region, issue_id, item):
        """The issue's picture: storage, upload, then attach."""
        ext, raw = picture(item.get("img"))
        if not hub:
            raise CloudError(u"The project's hub is not known.")
        ident = str(uuid.uuid4())
        name = ident + ext
        folders = self._upload_folders(hub, project)
        made = None
        for turn, folder in enumerate(folders):
            try:
                made = self.api("POST", "/data/v1/projects/{0}/storage".format(quote(project)), {
                    "jsonapi": {"version": "1.0"},
                    "data": {"type": "objects", "attributes": {"name": name},
                             "relationships": {"target": {"data": {"type": "folders", "id": folder}}}}},
                    kind="application/vnd.api+json")
                break
            except CloudError:
                if turn == len(folders) - 1:
                    raise
        urn = made["data"]["id"]
        bucket, key = urn.split(":os.object:", 1)[1].split("/", 1)
        signed_url = "/oss/v2/buckets/{0}/objects/{1}/signeds3upload".format(quote(bucket), quote(key))
        signed = self.api("GET", signed_url)
        # the signed address carries its own permission: no token goes with it
        status, answer = self.http("PUT", signed["urls"][0], {}, raw)
        if status >= 300:
            raise CloudError(u"The upload was refused ({0}).".format(status), status)
        self.api("POST", signed_url, {"uploadKey": signed["uploadKey"]})
        self.api("POST", "/construction/issues/v1/projects/{0}/attachments".format(quote(bare_id(project))), {
            "domainEntityId": issue_id,
            "attachments": [{"attachmentId": ident, "fileName": name, "storageUrn": urn,
                             "displayName": u"DeeViz issue {0}{1}".format(item.get("n") or u"", ext),
                             "attachmentType": "issue-attachment"}]}, region)


def _page(status, message):
    """The little page the browser shows after signing in."""
    safe = message.replace(u"&", u"&amp;").replace(u"<", u"&lt;").replace(u">", u"&gt;")
    body = (u"<!DOCTYPE html><meta charset='utf-8'><title>DeeViz</title>"
            u"<body style='font:16px Segoe UI,sans-serif;background:#141920;color:#eee;padding:48px'>"
            u"<h2>DeeViz</h2><p>{0}</p>").format(safe).encode("utf-8")
    head = ("HTTP/1.1 {0} {1}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {2}\r\n"
            "Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nConnection: close\r\n\r\n"
            ).format(status, "OK" if status < 400 else "Error", len(body))
    return head.encode("ascii") + body
