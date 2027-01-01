# Changelog

## 1.0.1 - 2027-01-01

- Manifest-only update for LangPlayer's pluggable add-on core: this
  add-on now declares its category, capabilities, languages/hosts,
  sign-in needs, setup and settings schema version 2 in `plugin.json`.
  No behaviour change; it still works with LangPlayer 0.1.16.

## 1.0.0 - 2026-12-30

- First release: Google backup add-on for LangPlayer (plugin type
  `backup`, `auth: google`). Uploads LangPlayer backup archives to the
  private app folder in the user's Google Drive, lists/downloads/
  deletes them, and keeps only the latest backup — older ones are
  deleted only after the new backup is seen in the folder listing, and
  nothing is deleted if that listing fails.
- Google sign-in and the client secret stay in LangPlayer core; this
  add-on receives only a short-lived access token per request and
  never logs, stores or replies with it. An expired token answers
  `unauthorized` so core can refresh and retry.
