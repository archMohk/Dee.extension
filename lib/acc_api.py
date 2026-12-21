# -*- coding: utf-8 -*-
"""Minimal Autodesk Platform Services Data Management API client,
just enough to browse ACC/BIM360 hubs > projects > folders and find
Revit (.rvt) files."""
import json
import time

import clr
clr.AddReference("System")
clr.AddReference("System.Net.Http")
from System.Net.Http import HttpClient, HttpRequestMessage, HttpMethod
from System.Net.Http.Headers import AuthenticationHeaderValue

BASE_URL = "https://developer.api.autodesk.com"

# Reuse a single HttpClient (thread-safe) instead of creating one per
# request - avoids re-doing TCP/TLS handshakes on every call, which is
# what was making folder scans so slow.
_client = HttpClient()


def _get(url, token):
    request = HttpRequestMessage(HttpMethod.Get, url)
    request.Headers.Authorization = AuthenticationHeaderValue("Bearer", token)
    response = _client.SendAsync(request).Result
    body = response.Content.ReadAsStringAsync().Result
    if not response.IsSuccessStatusCode:
        raise Exception("GET {0} failed ({1}): {2}".format(url, response.StatusCode, body))
    return json.loads(body)


def api_get(url, token):
    """Public wrapper over the module's pooled-HttpClient GET.

    Exists so sibling modules (acc_links_service) can issue their own
    APS requests - against endpoints outside this module's Data
    Management focus, e.g. /construction/rcm/v1 - while still reusing
    the ONE shared HttpClient above. Creating a second client elsewhere
    would re-do a TCP/TLS handshake per request, which is exactly what
    made folder scans slow before this client was pooled."""
    return _get(url, token)


def api_post(url, token, body_dict=None, content_type="application/json"):
    """Public wrapper over the module's pooled-HttpClient POST, the
    counterpart to api_get above - so sibling modules can issue their own
    APS calls without standing up a second HttpClient."""
    return _post(url, token, body_dict, content_type)


def list_hubs(token):
    """Returns (hub_id, name, region) tuples. The hub's own "region" field
    (US/EMEA/etc.) is the reliable source for cloud GUID path conversion -
    projects don't reliably expose it themselves."""
    data = _get(BASE_URL + "/project/v1/hubs", token)
    return [
        (h["id"], h["attributes"]["name"], h["attributes"].get("region", "US"))
        for h in data.get("data", [])
    ]


def list_projects(hub_id, token):
    data = _get(BASE_URL + "/project/v1/hubs/{0}/projects".format(hub_id), token)
    return [(p["id"], p["attributes"]["name"]) for p in data.get("data", [])]


def search_cloud_models(project_id, token):
    """
    Use the Data Management v2 search API to find every C4R cloud model in
    the project in one (paginated) query — far faster and more complete than
    walking the folder tree.  Returns [(item_id, display_name)].
    """
    items = []
    url = (BASE_URL +
           "/data/v2/projects/{0}/search"
           "?filter[attributes.extension.type]=items:autodesk.bim360:C4RModel"
           "&page[limit]=200").format(project_id)
    while url:
        data = None
        # A page failing outright used to end the whole search silently
        # (this was the ONE call in the file-discovery path with no
        # retry at all) - a transient blip on any page but the first
        # would quietly truncate the native-model list with nothing to
        # show for it. The folder-tree walk (scan_level, called right
        # after this) covers the same models a second way, so this was
        # never a total-loss risk, but a page failing here still meant
        # fewer files found for no visible reason - a small retry closes
        # that gap cheaply.
        for attempt in range(3):
            try:
                data = _get(url, token)
                break
            except Exception as e:
                err_text = str(e)
            # Reached only after a failure (success broke out above). The
            # "break" stays outside the except: inside it, it would cost stack.
            # A 401/403 (permission/auth) failure can never succeed
            # on retry - burning 2 more attempts on it just adds
            # dead time. See acc_file_browser.scan_level's
            # _is_permanent_error docstring for the full story (a
            # live "Revit crashed" report turned out to be this
            # exact pattern of retrying a permanent failure as if
            # it were transient, multiplied across many folders).
            if "Unauthorized" in err_text or "Forbidden" in err_text:
                break
            if attempt < 2:
                time.sleep(2)
        if data is None:
            break
        for entry in data.get("data", []):
            name = entry.get("attributes", {}).get("displayName", "")
            if name.lower().endswith(".rvt"):
                items.append((entry["id"], name))
        raw_next = data.get("links", {}).get("next")
        if isinstance(raw_next, dict):
            url = raw_next.get("href")
        elif isinstance(raw_next, str):
            url = raw_next
        else:
            url = None
    return items


def get_top_folders(hub_id, project_id, token):
    data = _get(
        BASE_URL + "/project/v1/hubs/{0}/projects/{1}/topFolders".format(hub_id, project_id),
        token
    )
    return [(f["id"], f["attributes"]["displayName"]) for f in data.get("data", [])]


def _patch(url, token, body_dict):
    """PATCH request — used for version state changes like publish."""
    try:
        from urllib import quote as _quote
    except ImportError:
        from urllib.parse import quote as _quote

    body_str = json.dumps(body_dict)
    request = HttpRequestMessage(HttpMethod("PATCH"), url)
    request.Headers.Authorization = AuthenticationHeaderValue("Bearer", token)

    from System.Net.Http import StringContent
    from System.Net.Http.Headers import MediaTypeHeaderValue
    content = StringContent(body_str)
    content.Headers.ContentType = MediaTypeHeaderValue("application/vnd.api+json")
    request.Content = content

    response = _client.SendAsync(request).Result
    body = response.Content.ReadAsStringAsync().Result
    if not response.IsSuccessStatusCode:
        raise Exception("PATCH {0} failed ({1}): {2}".format(url, response.StatusCode, body))
    return json.loads(body) if body.strip() else {}


def _post(url, token, body_dict=None, content_type="application/json"):
    """POST request."""
    from System.Net.Http import StringContent
    from System.Net.Http.Headers import MediaTypeHeaderValue

    request = HttpRequestMessage(HttpMethod.Post, url)
    request.Headers.Authorization = AuthenticationHeaderValue("Bearer", token)
    if body_dict is not None:
        body_str = json.dumps(body_dict)
        content = StringContent(body_str)
        content.Headers.ContentType = MediaTypeHeaderValue(content_type)
        request.Content = content

    response = _client.SendAsync(request).Result
    body = response.Content.ReadAsStringAsync().Result
    if not response.IsSuccessStatusCode:
        raise Exception("POST {0} failed ({1}): {2}".format(url, response.StatusCode, body))
    return json.loads(body) if body.strip() else {}


def publish_item(project_id, item_id, without_links, token):
    """
    Trigger ACC/BIM360 C4R model publish via the Commands API.
    POST /data/v1/projects/{id}/commands with C4RModelPublish — the same
    action the ACC Docs "Publish" button invokes.

    without_links=True  →  "Publish without Links"
    without_links=False →  "Normal Publish"

    Returns (success: bool, detail: str).
    """
    body = {
        "jsonapi": {"version": "1.0"},
        "data": {
            "type": "commands",
            "attributes": {
                "extension": {
                    "type": "commands:autodesk.bim360:C4RModelPublish",
                    "version": "1.0.0",
                    "data": {
                        "publishWithoutLinks": without_links
                    }
                }
            },
            "relationships": {
                "resources": {
                    "data": [
                        {"type": "items", "id": item_id}
                    ]
                }
            }
        }
    }

    url = BASE_URL + "/data/v1/projects/{0}/commands".format(project_id)

    try:
        _post(url, token, body, content_type="application/vnd.api+json")
        label = "without links" if without_links else "with links"
        return True, "queued ({0})".format(label)
    except Exception as e:
        return False, str(e)


def get_item_type(project_id, item_id, token):
    """The item's extension type, e.g. "items:autodesk.bim360:C4RModel"
    (a Revit cloud model) or "items:autodesk.bim360:File" (a plain
    uploaded file). Returns "" when it cannot be read."""
    try:
        data = _get(BASE_URL + "/data/v1/projects/{0}/items/{1}".format(project_id, item_id), token)
        return data.get("data", {}).get("attributes", {}).get("extension", {}).get("type", "") or ""
    except Exception:
        return ""


def download_item(project_id, item_id, target_path, token):
    """Downloads the latest version of a plain uploaded ACC file to
    target_path: tip version -> its OSS storage object -> a signed S3
    URL -> streamed to disk (no 100 s HttpClient timeout, so large models
    are fine). Raises with a readable message on failure."""
    import System
    from System.IO import File, FileMode
    from System.Net.Http import HttpCompletionOption

    tip = _get(BASE_URL + "/data/v1/projects/{0}/items/{1}/tip".format(project_id, item_id), token)
    storage_id = (tip.get("data", {}).get("relationships", {}).get("storage", {})
                     .get("data", {}).get("id", ""))
    # "urn:adsk.objects:os.object:<bucket>/<object key>"
    if "os.object:" not in storage_id or "/" not in storage_id:
        raise Exception("this ACC item has no downloadable file (storage id '{0}')".format(storage_id))
    bucket, object_key = storage_id.split("os.object:", 1)[1].split("/", 1)
    signed = _get(BASE_URL + "/oss/v2/buckets/{0}/objects/{1}/signeds3download".format(
        bucket, System.Uri.EscapeDataString(object_key)), token)
    url = signed.get("url") or (signed.get("urls") or [None])[0]
    if not url:
        raise Exception("ACC did not return a download link for this file")

    client = HttpClient()
    client.Timeout = System.TimeSpan.FromHours(4)
    try:
        response = client.GetAsync(url, HttpCompletionOption.ResponseHeadersRead).Result
        if not response.IsSuccessStatusCode:
            raise Exception("download failed ({0})".format(response.StatusCode))
        source = response.Content.ReadAsStreamAsync().Result
        target = File.Open(target_path, FileMode.Create)
        try:
            source.CopyTo(target)
        finally:
            target.Dispose()
            source.Dispose()
    finally:
        client.Dispose()
    return target_path


def list_folder_contents(project_id, folder_id, token):
    """Returns (subfolders, rvt_items) as lists of (id, name) tuples.
    Any page failure raises an exception so the caller can retry the whole
    folder from page 1 — we never silently return partial results."""
    folders = []
    items = []
    url = BASE_URL + "/data/v1/projects/{0}/folders/{1}/contents?page[limit]=200".format(project_id, folder_id)

    while url:
        data = _get(url, token)  # let exceptions propagate; caller will retry
        for entry in data.get("data", []):
            entry_type = entry.get("type", "")
            name = entry.get("attributes", {}).get("displayName", "")
            if not name:
                continue
            if entry_type.startswith("folders"):
                folders.append((entry["id"], name))
            elif entry_type.startswith("items") and name.lower().endswith(".rvt"):
                items.append((entry["id"], name))

        raw_next = data.get("links", {}).get("next")
        if isinstance(raw_next, dict):
            url = raw_next.get("href")
        elif isinstance(raw_next, str):
            url = raw_next
        else:
            url = None

    return folders, items
