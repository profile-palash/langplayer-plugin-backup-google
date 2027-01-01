# Google backup — LangPlayer add-on

Back up your saved words in
[LangPlayer](https://github.com/profile-palash/langplayer-desktop) to a
private folder in your Google Drive. LangPlayer makes and reads the
backup archive itself; this add-on only uploads, lists, downloads and
deletes it in Drive, so a Drive change can be fixed by updating this
add-on alone, without waiting for a LangPlayer update.

Install it in LangPlayer under **Settings → Add-ons**. Backup buttons
appear only while this add-on is installed. It has no settings of its
own. Only the latest backup is kept: after a new backup is uploaded,
older LangPlayer backups in the private Drive folder are deleted. If
the folder cannot be listed after an upload, nothing is deleted.

**Privacy, in plain words:** backups go to a hidden folder in your own
Google Drive that only LangPlayer can see — nothing is added to your
regular Drive files. Google sign-in belongs to LangPlayer itself: this
add-on never sees your password or any secret. For each backup request,
LangPlayer hands it a short-lived access token, which it sends only to
Google in the request header; it never logs it, stores it, or puts it
in a reply. If you do not want backups in Google Drive, do not install
this add-on; use Local backup instead.

## How LangPlayer talks to it

One JSON request on stdin, one JSON reply on stdout, then the add-on
exits — nothing stays running and no memory is used while you watch.

```json
{"action": "setup"}
{"action": "status", "settings": {}}
{"action": "backup", "archivePath": "/path/to/archive.tar",
 "name": "langplayer-backup-20261230T000000Z.tar",
 "settings": {}, "accessToken": "<short-lived token>"}
{"action": "list", "settings": {}, "accessToken": "..."}
{"action": "download", "id": "<Drive file id>",
 "archivePath": "/path/to/restore.tar", "settings": {},
 "accessToken": "..."}
{"action": "delete", "id": "<Drive file id>", "settings": {},
 "accessToken": "..."}
```

The manifest declares `"auth": "google"`, which tells LangPlayer core
to add the `accessToken` for each request; the secret stays in core.
Backups are uploaded to Drive's `appDataFolder`. `list` answers newest
first, at most 200 entries: `{"ok": true, "backups": [{"id", "name",
"size", "when"}]}`. `backup` answers `{"ok": true, "id", "name",
"size"}`. `status` answers `{"ok": true, "label": "Google Drive"}`.
Setup downloads nothing: `{"action": "setup"}` simply replies
`{"ok": true}`.

On failure it replies `{"ok": false, "error": "<plain-language text>",
"message": "<same text>"}` and LangPlayer shows that plain text. The
one exception is a missing or expired token, which replies
`{"ok": false, "error": "unauthorized", "message": "unauthorized"}` so
LangPlayer can sign in again or refresh the token and ask once more.
Google's own error text is never passed through.

## Development

```sh
python3 -m unittest test_plugin -v   # local fake Drive, no real account
echo '{"action":"status","settings":{}}' | python3 main.py
python3 make_release.py              # release zip + latest.json
```

Tests point the add-on at a local server with the
`LANGPLAYER_DRIVE_API_BASE` environment variable (default
`https://www.googleapis.com`); LangPlayer never sets it.

## Licence

MIT — see `LICENSE`. Google Drive is a third-party service; its terms
apply to the requests this add-on makes.

## Add-on contract

`plugin.json` declares this add-on's category, capabilities,
languages/hosts, sign-in needs, setup and settings schema version 2
for LangPlayer's pluggable add-on core. The older fields stay, so
LangPlayer 0.1.16 keeps working with it.
