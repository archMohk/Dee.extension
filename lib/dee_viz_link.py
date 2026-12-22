# -*- coding: utf-8 -*-
"""
dee_viz_link
The line between an open DeeViz window and Revit: a very small web server
that listens on this PC only (127.0.0.1) and does four things for the
window - writes issues and comments into the model, opens one of their
views, saves reports into an ACC Docs folder that Autodesk Desktop
Connector keeps in step with the cloud, and creates ACC issues (that part
is in dee_viz_cloud).

Every request needs the token the window was given when DeeViz built its
page, so no other program or web page can use the line.

Revit's API may only be called from Revit's own thread, so model work is
queued and an ExternalEvent asks Revit to run it when it is free; the
window asks for the outcome afterwards. Nothing here runs on Idling.
"""
import io
import json
import os
import select
import shutil
import socket
import tempfile
import threading
import time
import uuid

SAVABLE = (".html", ".csv", ".json", ".bcf", ".bcfzip", ".png", ".jpg", ".mp4", ".webm")
MAX_BODY = 600 * 1024 * 1024
_KEY = "DeeVizLink"
_current = None


# ==========================================================================
# ACC Docs through Desktop Connector - plain folders
# ==========================================================================
def acc_root(environ=None, isdir=os.path.isdir):
    """Desktop Connector's folder for ACC Docs, or None."""
    environ = os.environ if environ is None else environ
    home = environ.get("USERPROFILE") or ""
    for parts in (("DC", "ACCDocs"), ("ACCDocs",)):
        path = os.path.join(home, *parts)
        if home and isdir(path):
            return path
    return None


def segments(rel):
    """A folder below ACC Docs as a list of names; refuses anything that
    could step outside it."""
    parts = [p for p in (rel or u"").replace(u"\\", u"/").split(u"/") if p]
    for part in parts:
        if part in (u".", u"..") or u":" in part:
            raise ValueError("That folder is not inside ACC Docs.")
    return parts


def list_folder(root, rel):
    """{path, folders, canSave}. Saving is offered inside a project's
    files only: hub / project / Project Files."""
    parts = segments(rel)
    path = os.path.join(root, *parts) if parts else root
    names = [n for n in os.listdir(path)
             if not n.startswith(".") and os.path.isdir(os.path.join(path, n))]
    return {"path": u"/".join(parts), "folders": sorted(names, key=lambda n: n.lower()),
            "canSave": len(parts) >= 3}


def file_name(name):
    cleaned = u"".join(u"_" if c in u'\\/:*?"<>|' or ord(c) < 32 else c
                       for c in (name or u"")).strip(u" .")
    stem, ext = os.path.splitext(cleaned)
    if ext.lower() not in SAVABLE or not stem:
        raise ValueError("DeeViz does not save that kind of file.")
    return stem[:120] + ext


def save_file(root, rel, name, data):
    """Writes into an ACC folder. A file of the same name becomes a new
    version there."""
    parts = segments(rel)
    if len(parts) < 3:
        raise ValueError("Choose a folder inside a project's Project Files.")
    folder = os.path.join(root, *parts)
    if not os.path.isdir(folder):
        raise ValueError("That ACC folder is not there any more.")
    path = os.path.join(folder, file_name(name))
    with open(path, "wb") as target:
        target.write(data)
    return path


# ==========================================================================
# the web server
# ==========================================================================
def close_socket(sock):
    """IronPython's socket.close() leaves a socket open - a listener goes on
    holding its port. The one underneath really closes it."""
    for target in (getattr(sock, "_sock", None), sock):
        if target is not None:
            try:
                target.close()
            except:                                              # noqa: E722
                pass


def hang_up(client):
    """Ends a connection, in either Python."""
    try:
        client.shutdown(socket.SHUT_RDWR)
    except:                                                      # noqa: E722
        pass
    close_socket(client)


def unquote(text):
    """%xx escapes holding UTF-8."""
    raw, i = bytearray(), 0
    while i < len(text):
        if text[i] == "%" and i + 2 < len(text):
            try:
                raw.append(int(text[i + 1:i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        raw.append(ord(text[i]) & 255)
        i += 1
    return bytes(raw).decode("utf-8", "replace")


def parse_head(head):
    """(method, path, {query}, {headers}) from a request's first lines."""
    lines = head.split("\r\n")
    words = (lines[0].split(" ") + ["", ""])[:2]
    path, _mark, query = words[1].partition("?")
    params = {}
    for pair in query.split("&"):
        key, _eq, value = pair.partition("=")
        if key:
            params[key] = unquote(value)
    headers = {}
    for line in lines[1:]:
        key, colon, value = line.partition(":")
        if colon:
            headers[key.strip().lower()] = value.strip()
    return words[0], path, params, headers


def response(status, payload):
    body = b""
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    head = ("HTTP/1.1 {0} {1}\r\n"
            "Content-Type: application/json; charset=utf-8\r\n"
            "Content-Length: {2}\r\n"
            "Access-Control-Allow-Origin: *\r\n"
            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
            "Access-Control-Allow-Headers: content-type\r\n"
            "Access-Control-Allow-Private-Network: true\r\n"
            "Cache-Control: no-store\r\n"
            "Connection: close\r\n\r\n").format(status, "OK" if status < 400 else "Refused", len(body))
    return head.encode("ascii") + body


class Link(object):
    def __init__(self, port=0, token=None, environ=None):
        self.port = port
        self.token = token or uuid.uuid4().hex
        self.environ = environ
        self.wake = None             # asks Revit to run what is queued
        self.cloud = None            # a dee_viz_cloud.Session
        self._creating = False
        self.handlers = {}           # job kind -> fn(context, data), on Revit's thread
        self._jobs, self._queue = {}, []
        self._lock = threading.Lock()
        self._socket = None

    # ---- the socket ------------------------------------------------------
    def start(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind(("127.0.0.1", self.port))
        except Exception:
            sock.bind(("127.0.0.1", 0))
        sock.listen(16)
        sock.settimeout(1.0)
        self.port = sock.getsockname()[1]
        self._socket = sock
        self._background(self._serve, sock)
        return self

    def stop(self):
        if self.cloud is not None:
            self.cloud.cancel()
        sock, self._socket = self._socket, None
        if sock is not None:
            close_socket(sock)

    def alive(self):
        return self._socket is not None

    def _background(self, target, argument):
        thread = threading.Thread(target=target, args=(argument,))
        thread.daemon = True
        thread.start()

    def _serve(self, sock):
        # An error escaping a background thread could take Revit with it. So
        # can "continue" inside an "except": IronPython never lets go of that
        # error, every one takes the stack deeper, and Revit dies of it. Waiting
        # is done with select, which raises nothing, and every except here
        # simply ends.
        while self._socket is sock:
            try:
                if select.select([sock], [], [], 1.0)[0]:
                    client = sock.accept()[0]
                    self._background(self._talk, client)
            except:                                              # noqa: E722
                time.sleep(0.2)

    def _talk(self, client):
        try:
            client.settimeout(120)
            request = self._read(client)
            if request is not None:
                answer = self.handle
                client.sendall(response(*answer(*request)))
        except:                                                  # noqa: E722
            pass
        finally:
            hang_up(client)

    def _read(self, client):
        data = b""
        while b"\r\n\r\n" not in data:
            piece = client.recv(65536)
            if not piece or len(data) > 262144:
                return None
            data += piece
        head, _gap, rest = data.partition(b"\r\n\r\n")
        method, path, params, headers = parse_head(head.decode("latin-1"))
        length = int(headers.get("content-length") or 0)
        if length < 0 or length > MAX_BODY:
            return None
        pieces, got = [rest], len(rest)
        while got < length:
            piece = client.recv(min(262144, length - got))
            if not piece:
                return None
            pieces.append(piece)
            got += len(piece)
        return method, path, params, headers, b"".join(pieces)[:length]

    # ---- requests --------------------------------------------------------
    def handle(self, method, path, params, headers, body):
        """(status, reply). No socket involved, so it can be tested."""
        if headers.get("host") not in ("127.0.0.1:{0}".format(self.port),
                                       "localhost:{0}".format(self.port)):
            return 403, {"error": "Not for this address."}
        origin = headers.get("origin")
        if origin and origin != "null" and not origin.startswith("file:"):
            return 403, {"error": "Only DeeViz's own window may use this."}
        if method == "OPTIONS":
            return 204, None
        if params.get("t") != self.token:
            return 403, {"error": "This window belongs to an earlier DeeViz. Run DeeViz again."}
        try:
            return 200, self._route(method, path, params, body)
        except Exception as err:
            return 400, {"error": u"{0}".format(err)}

    def _route(self, method, path, params, body):
        if path == "/ping":
            return {"ok": True, "acc": acc_root(self.environ) is not None}
        if path == "/job":
            return self.job(params.get("id"))
        if path.startswith("/cloud/"):
            return self._cloud(method, path[len("/cloud/"):], params, body)
        if path.startswith("/params/"):
            return self._params(method, path[len("/params/"):], params, body)
        if path == "/revit" and method == "POST":
            data = json.loads(body.decode("utf-8"))
            return {"job": self.submit(data.get("kind"), data)}
        if path in ("/acc/list", "/acc/save"):
            root = acc_root(self.environ)
            if root is None:
                raise ValueError("Autodesk Desktop Connector's ACC Docs folder was not found "
                                 "on this PC.")
            if path == "/acc/list":
                return list_folder(root, params.get("path"))
            if method == "POST":
                return {"saved": save_file(root, params.get("path"), params.get("name"), body)}
        raise ValueError("Unknown request.")

    # ---- parameter lists: files only, no Revit needed ----------------------
    def _params(self, method, what, params, body):
        import dee_viz_params
        if what == "presets" and method == "GET":
            return {"presets": dee_viz_params.presets()}
        if what in ("list", "values") and method == "POST":
            read = dee_viz_params.parse_xlsx if what == "list" else dee_viz_params.parse_values
            # not mkstemp: IronPython keeps the file it returns locked
            folder = tempfile.mkdtemp()
            try:
                path = os.path.join(folder, "upload.xlsx")
                with io.open(path, "wb") as target:
                    target.write(body)
                found = read(path)
            finally:
                shutil.rmtree(folder, True)
            if what == "values":
                return {"rows": found}
            name = os.path.splitext(params.get("name") or u"My list")[0]
            return {"name": name, "params": found}
        raise ValueError("Unknown request.")

    # ---- Autodesk's cloud ------------------------------------------------
    def _cloud(self, method, what, params, body):
        cloud = self.cloud
        if cloud is None:
            raise ValueError("ACC issues are not available here. Run DeeViz again.")
        if method == "GET":
            if what == "status":
                return cloud.status()
            if what == "hubs":
                return {"hubs": cloud.hubs()}
            if what == "projects":
                return {"projects": cloud.projects(params.get("hub"))}
            if what == "project":
                return {"name": cloud.project_name(params.get("hub"), params.get("project"))}
            if what == "types":
                return {"types": cloud.issue_types(params.get("project"), params.get("region"))}
        if method == "POST":
            data = json.loads(body.decode("utf-8")) if body else {}
            if what == "signin":
                return cloud.sign_in()
            if what == "issues":
                return {"job": self._create(data)}
        raise ValueError("Unknown request.")

    def _create(self, data):
        """ACC issues take a while: made on their own thread, one run at a time."""
        with self._lock:
            if self._creating:
                raise ValueError("Issues are being created already. Wait for them to finish.")
            self._creating = True
        job = {"id": uuid.uuid4().hex[:12], "kind": "cloud", "data": None,
               "state": "working", "result": None, "error": None, "progress": None}
        self._jobs[job["id"]] = job

        def progress(done, total):
            job["progress"] = [done, total]

        def run(_nothing):
            try:
                job["result"] = self.cloud.create_issues(data, progress)
                job["state"] = "done"
            except Exception as err:
                job["error"] = u"{0}".format(err)
                job["state"] = "error"
            finally:
                self._creating = False

        self._background(run, None)
        return job["id"]

    # ---- work for Revit --------------------------------------------------
    def submit(self, kind, data):
        if kind not in self.handlers:
            raise ValueError("Unknown request.")
        job = {"id": uuid.uuid4().hex[:12], "kind": kind, "data": data,
               "state": "waiting", "result": None, "error": None}
        with self._lock:
            self._jobs[job["id"]] = job
            self._queue.append(job)
        if self.wake is not None:
            self.wake()
        return job["id"]

    def job(self, job_id):
        job = self._jobs.get(job_id)
        if job is None:
            raise ValueError("That request is not known.")
        if job["state"] == "waiting" and self.wake is not None:
            self.wake()                       # Revit was busy: ask again
        out = {"state": job["state"], "result": job["result"], "error": job["error"]}
        if job.get("progress"):
            out["progress"] = job["progress"]
        return out

    def run_pending(self, context):
        """On Revit's thread."""
        while True:
            with self._lock:
                if not self._queue:
                    return
                job = self._queue.pop(0)
            job["state"] = "working"
            try:
                job["result"] = self.handlers[job["kind"]](context, job["data"])
                job["state"] = "done"
            except Exception as err:
                job["error"] = u"{0}".format(err)
                job["state"] = "error"
            job["data"] = None


# ==========================================================================
# Revit
# ==========================================================================
def doc_key(doc):
    return u"{0}".format(doc.PathName or doc.Title)


def _find_doc(uiapp, key):
    for doc in uiapp.Application.Documents:
        if not doc.IsLinked and doc_key(doc) == key:
            return doc
    raise ValueError("That model is not open in Revit any more.")


def _apply(uiapp, data):
    import dee_viz_revit
    doc = _find_doc(uiapp, data.get("doc"))
    uidoc = uiapp.ActiveUIDocument
    if uidoc is not None and doc_key(uidoc.Document) != data.get("doc"):
        uidoc = None
    result = dee_viz_revit.apply_items(doc, data.get("items"), uidoc)
    result["text"] = dee_viz_revit.describe_result(result)
    return result


def _open(uiapp, data):
    import dee_viz_revit
    uidoc = uiapp.ActiveUIDocument
    if uidoc is None or doc_key(uidoc.Document) != data.get("doc"):
        raise ValueError("Make this model the active one in Revit, then try again.")
    return {"view": dee_viz_revit.open_view(uidoc, data.get("id"), bool(data.get("picture")))}


def _still_open(uiapp, data):
    doc = _find_doc(uiapp, data.get("doc"))
    if doc is None:
        raise ValueError("That model is not open in Revit any more.")
    return doc


def _match(uiapp, data):
    """What Revit's 3D view shows now, for the window to copy."""
    import dee_viz_service
    return dee_viz_service.match_view(uiapp, _still_open(uiapp, data), data.get("name"),
                                      data.get("origin"))


def _send(uiapp, data):
    """Turns Revit's 3D view to what the window shows."""
    import dee_viz_revit
    return dee_viz_revit.send_view(uiapp, _still_open(uiapp, data), data)


def _params_job(work):
    """A handler for one piece of the Parameter panel's work."""
    def run(uiapp, data):
        import dee_viz_params
        doc = _find_doc(uiapp, data.get("doc"))
        uidoc = uiapp.ActiveUIDocument
        if uidoc is not None and doc_key(uidoc.Document) != data.get("doc"):
            uidoc = None
        return work(dee_viz_params, doc, uidoc, data)

    return run


def _check(params, doc, _uidoc, data):
    wanted = data.get("list")
    if wanted:
        preset = params.clean_list(wanted)
    elif data.get("preset") == params.MODEL_KEY:
        preset = {"key": params.MODEL_KEY, "name": u"All added parameters", "params": []}
    else:
        preset = params.load_preset(data.get("preset"))
    return params.check(doc, preset)


def _fill(params, doc, _uidoc, data):
    return params.fill(doc, data.get("changes"))


def _add_parameter(params, doc, _uidoc, data):
    return params.add_parameters(doc, data.get("items"))


def _param_views(params, doc, uidoc, data):
    return params.make_views(doc, uidoc, data)


def _param_select(params, _doc, uidoc, data):
    return params.select(uidoc, data.get("ids"))


PARAM_JOBS = {"params_check": _check, "params_fill": _fill, "params_add": _add_parameter,
              "params_view": _param_views, "params_select": _param_select}


def cloud_of(doc):
    """The model's ACC project, {hub, project, region}, or None."""
    try:
        if not doc.IsModelInCloud:
            return None
        region = u""
        try:
            region = u"{0}".format(doc.GetCloudModelPath().Region)
        except Exception:
            pass
        # not the cloud model path's project GUID: that is another id
        return {"hub": doc.GetHubId(), "project": doc.GetProjectId(), "region": region}
    except Exception:
        return None


def _cloud_session():
    """ACC issues use the sign-in the other Dee ACC tools use."""
    import acc_auth
    import dee_viz_cloud
    return dee_viz_cloud.Session(acc_auth)


def _start_in_revit(port, token):
    from Autodesk.Revit.UI import ExternalEvent, IExternalEventHandler

    class Handler(IExternalEventHandler):
        def __init__(self, link):
            self.link = link

        def Execute(self, uiapp):
            try:
                self.link.run_pending(uiapp)
            except:                                              # noqa: E722
                pass

        def GetName(self):
            return "DeeViz link"

    link = Link(port, token)
    link.handlers = {"apply": _apply, "open": _open, "match": _match, "send": _send}
    for kind, work in PARAM_JOBS.items():
        link.handlers[kind] = _params_job(work)
    event = ExternalEvent.Create(Handler(link))       # needs Revit's API context
    link.wake = event.Raise
    try:
        link.cloud = _cloud_session()
    except Exception:
        link.cloud = None            # the rest of the line still works
    return link.start()


def start_for(doc):
    """What a DeeViz page needs to reach this Revit: {port, token, doc, cloud}.
    One server per Revit session; it keeps its port and token, so windows
    already open stay connected. Call from a button, never from a thread."""
    global _current
    from System import AppDomain
    old = AppDomain.CurrentDomain.GetData(_KEY)
    if _current is None or old is not _current or not _current.alive():
        port, token = (old.port, old.token) if old is not None else (0, None)
        if old is not None:
            old.stop()
        _current = _start_in_revit(port, token)
        AppDomain.CurrentDomain.SetData(_KEY, _current)
    return {"port": _current.port, "token": _current.token, "doc": doc_key(doc), "cloud": cloud_of(doc)}
