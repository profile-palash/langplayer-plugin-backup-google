#!/usr/bin/env python3
"""Google backup add-on for LangPlayer (plugin type "backup").

LangPlayer sends one JSON request on stdin and reads one JSON reply on
stdout, then this program exits -- nothing stays running and no memory is
used while you watch:

    {"action": "setup"}
    {"action": "status", "settings": {}}
    {"action": "backup", "archivePath": "/path/to/archive.tar",
     "name": "langplayer-backup-20261230T000000Z.tar",
     "settings": {}, "accessToken": "<short-lived token>"}
    {"action": "list", "settings": {}, "accessToken": "..."}
    {"action": "download", "id": "<Drive file id>",
     "archivePath": "/path/to/restore.tar",
     "settings": {}, "accessToken": "..."}
    {"action": "delete", "id": "<Drive file id>",
     "settings": {}, "accessToken": "..."}

LangPlayer builds and reads the backup archive itself, and LangPlayer
core owns Google sign-in: the client secret never leaves core, and this
add-on only receives a short-lived access token for the one request it
is serving. The token is put in the Authorization header to Google and
nowhere else -- never logged, stored, or included in a reply. There is
no secret and no client id in this add-on.

Backups go to the private app folder in the user's Google Drive
(appDataFolder), so nothing appears in their regular Drive files. Only
the latest backup is kept: after a new backup is uploaded and seen in
the folder listing, older LangPlayer backups are deleted. If that
listing fails, or the new backup is not in it, nothing is deleted.

Replies: {"ok": true, ...} or, on failure,
{"ok": false, "error": "<plain-language text>", "message": "<same>"}.
The one exception is an expired/rejected token, which replies
{"ok": false, "error": "unauthorized", "message": "unauthorized"} so
LangPlayer core can refresh the token and ask again.

For tests, LANGPLAYER_DRIVE_API_BASE overrides the Google API base URL
(default https://www.googleapis.com).
"""

import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid

# Only LangPlayer's own backup names are listed or pruned.
BACKUP_NAME = re.compile(r"^langplayer-backup-[A-Za-z0-9][A-Za-z0-9._-]*\.tar$")

DEFAULT_API_BASE = "https://www.googleapis.com"
# LangPlayer gives a backup add-on 180 seconds; an upload may take a
# while on a slow connection, so stay inside that but not by much.
TIMEOUT_SECONDS = 120
USER_AGENT = (
    "LangPlayer Google backup add-on "
    "(https://github.com/profile-palash/langplayer-plugin-backup-google)"
)
# The list reply is capped as a safety net, however many files there are.
LIST_LIMIT = 200


class BackupError(Exception):
    """A failure whose text is plain language and safe to show the user."""


class UnauthorizedError(BackupError):
    """The access token was missing or rejected (HTTP 401)."""


def api_base():
    base = os.environ.get("LANGPLAYER_DRIVE_API_BASE", "").strip()
    return (base or DEFAULT_API_BASE).rstrip("/")


def _token(request):
    token = request.get("accessToken")
    token = token.strip() if isinstance(token, str) else ""
    if not token:
        raise UnauthorizedError("unauthorized")
    return token


def _request(token, url, method="GET", data=None, content_type=None):
    headers = {"Authorization": "Bearer " + token, "User-Agent": USER_AGENT}
    if content_type:
        headers["Content-Type"] = content_type
    return urllib.request.Request(url, data=data, headers=headers, method=method)


def _open(request):
    try:
        return urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        # Plain words only: Google's own error text is not passed
        # through, so nothing it echoes reaches the screen or a log.
        if exc.code == 401:
            raise UnauthorizedError("unauthorized")
        if exc.code == 404:
            raise BackupError("That backup could not be found in Google Drive.")
        raise BackupError(
            "Google Drive could not do that right now (error %d). "
            "Try again in a moment." % exc.code
        )
    except Exception:
        raise BackupError(
            "Could not reach Google Drive. Check your internet and try again."
        )


def _open_json(request):
    with _open(request) as response:
        raw = response.read(16 * 1024 * 1024)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        raise BackupError("Google Drive sent back something unreadable. Try again.")
    return data if isinstance(data, dict) else {}


def _size(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _list_files(token, page_token="", fields="files(id,name,size,modifiedTime)"):
    """One page of the app folder's LangPlayer backups, newest first."""
    query = {
        "q": "name contains 'langplayer-backup-' and trashed = false",
        "spaces": "appDataFolder",
        "orderBy": "modifiedTime desc",
        "pageSize": str(LIST_LIMIT),
        "fields": fields,
    }
    if page_token:
        query["pageToken"] = page_token
    url = api_base() + "/drive/v3/files?" + urllib.parse.urlencode(query)
    data = _open_json(_request(token, url))
    files = data.get("files")
    files = files if isinstance(files, list) else []
    entries = []
    for item in files:
        if not isinstance(item, dict):
            continue
        name = item.get("name") if isinstance(item.get("name"), str) else ""
        file_id = item.get("id") if isinstance(item.get("id"), str) else ""
        if not file_id or not BACKUP_NAME.match(name):
            continue
        entries.append(
            {
                "id": file_id,
                "name": name,
                "size": _size(item.get("size")),
                "when": item.get("modifiedTime")
                if isinstance(item.get("modifiedTime"), str)
                else "",
            }
        )
    next_token = data.get("nextPageToken")
    return entries, next_token if isinstance(next_token, str) else ""


def _delete_file(token, file_id):
    url = api_base() + "/drive/v3/files/" + urllib.parse.quote(file_id, safe="")
    with _open(_request(token, url, method="DELETE")) as response:
        response.read(1024 * 1024)


def _prune(token, keep_id):
    """Keep only the just-uploaded backup; delete older LangPlayer ones.

    Nothing is deleted unless the new backup is seen in the listing:
    if listing fails, or the new backup is missing from it, every
    existing backup stays exactly where it is.
    """
    entries = []
    page_token = ""
    try:
        for _page in range(50):
            page, page_token = _list_files(
                token,
                page_token,
                fields="nextPageToken,files(id,name,size,modifiedTime)",
            )
            entries.extend(page)
            if not page_token:
                break
    except UnauthorizedError:
        raise
    except BackupError:
        raise BackupError(
            "Backup uploaded, but older backups could not be listed, "
            "so none were deleted."
        )
    if keep_id not in [entry["id"] for entry in entries]:
        return
    failures = 0
    for entry in entries:
        if entry["id"] == keep_id:
            continue
        try:
            _delete_file(token, entry["id"])
        except UnauthorizedError:
            raise
        except BackupError:
            failures += 1
    if failures:
        raise BackupError(
            "Backup uploaded, but %d older backup(s) could not be deleted."
            % failures
        )


def do_backup(request):
    token = _token(request)
    archive = request.get("archivePath")
    if not isinstance(archive, str) or not archive or not os.path.isfile(archive):
        raise BackupError("The backup archive could not be found.")
    name = request.get("name")
    if not isinstance(name, str) or not BACKUP_NAME.match(name) or ".." in name:
        raise BackupError("That is not a LangPlayer backup name.")
    with open(archive, "rb") as fh:
        payload = fh.read()
    boundary = "langplayer-backup-" + uuid.uuid4().hex
    metadata = json.dumps(
        {"name": name, "parents": ["appDataFolder"]}
    ).encode("utf-8")
    body = b"".join(
        [
            ("--%s\r\n" % boundary).encode("utf-8"),
            b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
            metadata,
            b"\r\n",
            ("--%s\r\n" % boundary).encode("utf-8"),
            b"Content-Type: application/x-tar\r\n\r\n",
            payload,
            b"\r\n",
            ("--%s--\r\n" % boundary).encode("utf-8"),
        ]
    )
    url = (
        api_base()
        + "/upload/drive/v3/files?"
        + urllib.parse.urlencode(
            {"uploadType": "multipart", "fields": "id,name,size"}
        )
    )
    data = _open_json(
        _request(
            token,
            url,
            method="POST",
            data=body,
            content_type="multipart/related; boundary=%s" % boundary,
        )
    )
    file_id = data.get("id") if isinstance(data.get("id"), str) else ""
    if not file_id:
        raise BackupError("Google Drive did not confirm the backup. Try again.")
    size = _size(data.get("size")) or len(payload)
    reply = {
        "ok": True,
        "id": file_id,
        "name": data.get("name") if isinstance(data.get("name"), str) else name,
        "size": size,
    }
    # Only now that the new backup is safely uploaded, remove the older
    # ones -- and only if the new one shows up in the listing.
    _prune(token, file_id)
    return reply


def do_list(request):
    token = _token(request)
    entries, _next = _list_files(token)
    entries.sort(key=lambda entry: entry["when"], reverse=True)
    return {"ok": True, "backups": entries[:LIST_LIMIT]}


def _file_id(request):
    file_id = request.get("id")
    file_id = file_id.strip() if isinstance(file_id, str) else ""
    if not file_id or "/" in file_id or any(c.isspace() for c in file_id):
        raise BackupError("That backup could not be found in Google Drive.")
    return file_id


def do_download(request):
    token = _token(request)
    file_id = _file_id(request)
    archive = request.get("archivePath")
    if not isinstance(archive, str) or not archive:
        raise BackupError("The backup could not be downloaded.")
    url = (
        api_base()
        + "/drive/v3/files/"
        + urllib.parse.quote(file_id, safe="")
        + "?"
        + urllib.parse.urlencode({"alt": "media"})
    )
    parent = os.path.dirname(os.path.abspath(archive))
    os.makedirs(parent, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=parent, prefix=".langplayer-backup-")
    try:
        with _open(_request(token, url)) as response, os.fdopen(fd, "wb") as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
        os.replace(temp, archive)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return {"ok": True}


def do_delete(request):
    token = _token(request)
    _delete_file(token, _file_id(request))
    return {"ok": True}


def do_status(request):
    return {"ok": True, "label": "Google Drive"}


ACTIONS = {
    "backup": do_backup,
    "list": do_list,
    "download": do_download,
    "delete": do_delete,
    "status": do_status,
}


def handle(request):
    if not isinstance(request, dict):
        raise BackupError("The Google backup add-on could not read that request.")
    action = request.get("action")
    if action == "setup":
        # Nothing to download or prepare; sign-in belongs to LangPlayer
        # core and happens only when a backup is asked for.
        return {"ok": True}
    handler = ACTIONS.get(action)
    if handler is None:
        raise BackupError("The Google backup add-on could not do that.")
    return handler(request)


def _reply(payload):
    print(json.dumps(payload, ensure_ascii=False))


def _fail(message):
    # "error" is the contract field; "message" is the same plain text for
    # LangPlayer's plugin runner, which shows that field to the user.
    _reply({"ok": False, "error": message, "message": message})


def main():
    try:
        request = json.load(sys.stdin)
    except Exception:
        _fail("The Google backup add-on could not read that request.")
        return
    try:
        _reply(handle(request))
    except UnauthorizedError:
        _fail("unauthorized")
    except BackupError as exc:
        _fail(str(exc))
    except Exception:
        # Plain words only; no token or Google details in the reply.
        _fail("The Google backup add-on could not do that right now. Try again.")


if __name__ == "__main__":
    main()
