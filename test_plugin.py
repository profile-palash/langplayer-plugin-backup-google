#!/usr/bin/env python3
"""Unit tests for the Google backup add-on.

A local HTTP server stands in for Google Drive (through the
LANGPLAYER_DRIVE_API_BASE override): no network beyond localhost, no
real account, and the access token is made up fresh for each run.
"""

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
import uuid
from unittest import mock

import main as plugin

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = "test-token-" + uuid.uuid4().hex


def backup_name(index):
    return "langplayer-backup-20260101T%06dZ.tar" % index


class FakeDrive:
    """Just enough Drive appDataFolder behaviour for the add-on."""

    def __init__(self):
        self.files = {}  # id -> {name, content, modifiedTime}
        self.requests = []  # (method, path, query, headers, body)
        self.fail_list = False
        self.hide_new_from_list = False
        self.unauthorized = False
        self.next_id = 1000

    def add(self, file_id, name, content=b"x", modified="2026-01-01T00:00:00Z"):
        self.files[file_id] = {
            "name": name,
            "content": content,
            "modifiedTime": modified,
        }


def make_handler(drive):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reply(self, code, payload=b"", content_type="application/json"):
            if isinstance(payload, dict):
                payload = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if payload:
                self.wfile.write(payload)

        def _handle(self, method):
            parsed = urllib.parse.urlparse(self.path)
            query = dict(urllib.parse.parse_qsl(parsed.query))
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            drive.requests.append(
                (method, parsed.path, query, dict(self.headers), body)
            )
            if drive.unauthorized:
                self._reply(401, {"error": {"code": 401, "message": "nope"}})
                return
            if method == "POST" and parsed.path == "/upload/drive/v3/files":
                # Multipart: JSON metadata part, then the archive bytes.
                meta_start = body.index(b"\r\n\r\n") + 4
                meta_end = body.index(b"\r\n--", meta_start)
                metadata = json.loads(body[meta_start:meta_end])
                media_start = body.index(b"\r\n\r\n", meta_end) + 4
                media_end = body.rindex(b"\r\n--")
                drive.next_id += 1
                file_id = "drive-%d" % drive.next_id
                drive.files[file_id] = {
                    "name": metadata["name"],
                    "content": body[media_start:media_end],
                    "modifiedTime": "2026-01-02T00:00:00Z",
                    "parents": metadata.get("parents"),
                }
                self._reply(
                    200,
                    {
                        "id": file_id,
                        "name": metadata["name"],
                        "size": str(media_end - media_start),
                    },
                )
                return
            if method == "GET" and parsed.path == "/drive/v3/files":
                if drive.fail_list:
                    self._reply(500, {"error": {"code": 500}})
                    return
                files = []
                for file_id, item in drive.files.items():
                    if drive.hide_new_from_list and file_id.startswith("drive-"):
                        continue
                    files.append(
                        {
                            "id": file_id,
                            "name": item["name"],
                            "size": str(len(item["content"])),
                            "modifiedTime": item["modifiedTime"],
                        }
                    )
                files.sort(key=lambda f: f["modifiedTime"], reverse=True)
                self._reply(200, {"files": files})
                return
            if parsed.path.startswith("/drive/v3/files/"):
                file_id = urllib.parse.unquote(
                    parsed.path[len("/drive/v3/files/"):]
                )
                item = drive.files.get(file_id)
                if item is None:
                    self._reply(404, {"error": {"code": 404}})
                    return
                if method == "GET" and query.get("alt") == "media":
                    self._reply(200, item["content"], "application/x-tar")
                    return
                if method == "DELETE":
                    del drive.files[file_id]
                    self._reply(204)
                    return
            self._reply(400, {"error": {"code": 400}})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_DELETE(self):
            self._handle("DELETE")

    return Handler


class GoogleBackupTest(unittest.TestCase):
    def setUp(self):
        self.drive = FakeDrive()
        self.server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.drive)
        )
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.05),
            daemon=True,
        )
        self.thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        env = mock.patch.dict(os.environ, {"LANGPLAYER_DRIVE_API_BASE": base})
        env.start()
        self.addCleanup(env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = os.path.join(self.tmp.name, "archive.tar")
        with open(self.archive, "wb") as fh:
            fh.write(b"archive-bytes")

    def request(self, action, **extra):
        request = {"action": action, "settings": {}, "accessToken": TOKEN}
        request.update(extra)
        return request

    def test_upload_prunes_to_latest_only(self):
        self.drive.add("old-1", backup_name(1), modified="2025-12-01T00:00:00Z")
        self.drive.add("old-2", backup_name(2), modified="2025-12-02T00:00:00Z")
        self.drive.add("other", "holiday.tar", modified="2025-12-03T00:00:00Z")
        reply = plugin.handle(
            self.request(
                "backup", archivePath=self.archive, name=backup_name(100)
            )
        )
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["name"], backup_name(100))
        self.assertEqual(reply["size"], len(b"archive-bytes"))
        # Only the new backup and the foreign file remain.
        self.assertEqual(sorted(self.drive.files), sorted(["other", reply["id"]]))
        stored = self.drive.files[reply["id"]]
        self.assertEqual(stored["content"], b"archive-bytes")
        self.assertEqual(stored["parents"], ["appDataFolder"])
        # The upload went to the multipart endpoint with the token in
        # the header -- and the token is nowhere in the reply.
        method, path, query, headers, _body = self.drive.requests[0]
        self.assertEqual((method, path), ("POST", "/upload/drive/v3/files"))
        self.assertEqual(query["uploadType"], "multipart")
        self.assertEqual(headers.get("Authorization"), "Bearer " + TOKEN)
        self.assertNotIn(TOKEN, json.dumps(reply))

    def test_list_query_and_shape(self):
        self.drive.add("a", backup_name(1), b"12345", "2026-01-01T00:00:00Z")
        self.drive.add("b", backup_name(2), b"123", "2026-01-02T00:00:00Z")
        self.drive.add("c", "notes.txt", b"1", "2026-01-03T00:00:00Z")
        reply = plugin.handle(self.request("list"))
        self.assertTrue(reply["ok"])
        self.assertEqual([b["id"] for b in reply["backups"]], ["b", "a"])
        self.assertEqual(
            reply["backups"][0],
            {
                "id": "b",
                "name": backup_name(2),
                "size": 3,
                "when": "2026-01-02T00:00:00Z",
            },
        )
        _method, _path, query, _headers, _body = self.drive.requests[-1]
        self.assertEqual(
            query["q"], "name contains 'langplayer-backup-' and trashed = false"
        )
        self.assertEqual(query["spaces"], "appDataFolder")
        self.assertEqual(query["orderBy"], "modifiedTime desc")
        self.assertEqual(query["pageSize"], "200")
        self.assertEqual(query["fields"], "files(id,name,size,modifiedTime)")

    def test_list_caps_at_200(self):
        for index in range(205):
            self.drive.add(
                "id-%d" % index,
                backup_name(index),
                b"x",
                "2026-01-01T%02d:%02d:00Z" % (index // 60, index % 60),
            )
        reply = plugin.handle(self.request("list"))
        self.assertEqual(len(reply["backups"]), 200)
        self.assertEqual(reply["backups"][0]["id"], "id-204")

    def test_download_and_delete(self):
        self.drive.add("a", backup_name(1), b"stored-bytes")
        restored = os.path.join(self.tmp.name, "restore.tar")
        reply = plugin.handle(
            self.request("download", id="a", archivePath=restored)
        )
        self.assertEqual(reply, {"ok": True})
        with open(restored, "rb") as fh:
            self.assertEqual(fh.read(), b"stored-bytes")
        _method, _path, query, _headers, _body = self.drive.requests[-1]
        self.assertEqual(query.get("alt"), "media")

        reply = plugin.handle(self.request("delete", id="a"))
        self.assertEqual(reply, {"ok": True})
        self.assertNotIn("a", self.drive.files)
        with self.assertRaises(plugin.BackupError):
            plugin.handle(self.request("delete", id="a"))

    def test_401_is_unauthorized_and_token_stays_hidden(self):
        self.drive.unauthorized = True
        with self.assertRaises(plugin.UnauthorizedError):
            plugin.handle(self.request("list"))
        with self.assertRaises(plugin.UnauthorizedError):
            plugin.handle(
                self.request(
                    "backup", archivePath=self.archive, name=backup_name(1)
                )
            )
        # Through the real stdin/stdout contract, exactly this shape.
        proc = subprocess.run(
            [sys.executable, os.path.join(HERE, "main.py")],
            input=json.dumps(self.request("list")),
            capture_output=True,
            text=True,
            timeout=30,
            env=dict(os.environ),
        )
        reply = json.loads(proc.stdout)
        self.assertEqual(
            reply,
            {"ok": False, "error": "unauthorized", "message": "unauthorized"},
        )
        self.assertNotIn(TOKEN, proc.stdout)
        self.assertNotIn(TOKEN, proc.stderr)

    def test_missing_token_is_unauthorized_without_a_request(self):
        with self.assertRaises(plugin.UnauthorizedError):
            plugin.handle({"action": "list", "settings": {}})
        self.assertEqual(self.drive.requests, [])

    def test_prune_listing_failure_deletes_nothing(self):
        self.drive.add("old-1", backup_name(1))
        self.drive.fail_list = True
        with self.assertRaises(plugin.BackupError) as caught:
            plugin.handle(
                self.request(
                    "backup", archivePath=self.archive, name=backup_name(100)
                )
            )
        self.assertIn("none were deleted", str(caught.exception))
        self.assertIn("old-1", self.drive.files)
        deletes = [r for r in self.drive.requests if r[0] == "DELETE"]
        self.assertEqual(deletes, [])

    def test_prune_new_backup_not_seen_deletes_nothing(self):
        self.drive.add("old-1", backup_name(1))
        self.drive.hide_new_from_list = True
        reply = plugin.handle(
            self.request(
                "backup", archivePath=self.archive, name=backup_name(100)
            )
        )
        self.assertTrue(reply["ok"])
        self.assertIn("old-1", self.drive.files)
        deletes = [r for r in self.drive.requests if r[0] == "DELETE"]
        self.assertEqual(deletes, [])

    def test_status_setup_and_bad_name(self):
        self.assertEqual(plugin.handle({"action": "setup"}), {"ok": True})
        self.assertEqual(
            plugin.handle(self.request("status")),
            {"ok": True, "label": "Google Drive"},
        )
        with self.assertRaises(plugin.BackupError):
            plugin.handle(
                self.request(
                    "backup", archivePath=self.archive, name="../evil.tar"
                )
            )

    def test_token_is_not_in_any_plugin_file(self):
        for root, dirs, files in os.walk(HERE):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".git")]
            for name in files:
                with open(os.path.join(root, name), "rb") as fh:
                    self.assertNotIn(TOKEN.encode(), fh.read(), name)


class ManifestTest(unittest.TestCase):
    def test_manifest(self):
        with open(os.path.join(HERE, "plugin.json"), encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(manifest["id"], "org.langplayer.backup.google")
        self.assertEqual(manifest["name"], "Google backup")
        self.assertEqual(manifest["type"], "backup")
        self.assertEqual(manifest["auth"], "google")
        self.assertEqual(manifest["hosts"], [])
        self.assertEqual(manifest["permissions"], ["network"])
        self.assertNotIn("settings", manifest)
        self.assertNotIn("fileExport", manifest)


if __name__ == "__main__":
    unittest.main()
