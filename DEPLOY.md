# Deployment — IONOS Shared Hosting (Python CGI)

This plan does **not** support mod_passenger — despite older versions of
this doc saying otherwise. Any `PassengerEnabled`/`PassengerStartupFile`
directive in `.htaccess` 500s the whole directory. Production runs via
plain **Python CGI** instead, using the files in `slipscript-cgi/`.

## What's in `slipscript-cgi/`

| File | Purpose |
|---|---|
| `index.cgi` | CGI entry point — imports and runs the Flask app, logs any crash to `error.log` instead of showing a blank page |
| `app.py` | Flask web application |
| `fetch_callnumber_labels.py` | Alma API client |
| `make_callnumber_strips.py` | PDF generator |
| `templates/index.html` | Browser UI |
| `fonts/` | Martina Plantijn `.otf` files (not committed to git — licensed) |
| `requirements.txt` | Python dependencies |
| `.htaccess` | Routes all requests through `index.cgi`; denies direct access to `.env`/`.log`/etc. |
| `deploy.sh` | One-command deploy (see below) |
| `.env` *(you create this on the server, never commit it)* | Optional server-side Alma API key |

This folder is kept in sync with the canonical files one level up
(`app.py`, `make_callnumber_strips.py`, etc.) — always edit the canonical
copies and re-sync into `slipscript-cgi/` before deploying, not the other
way around.

---

## One-time server setup

1. IONOS Control Panel → enable SSH + Python for the hosting package.
2. SSH in and create the venv:
   ```bash
   ssh uXXXXXXXX@homeNNNNNNNNN.1and1-data.host   # Server/Host + User name from IONOS → SFTP & SSH
   cd ~/samlemley.info/slipscript   # or wherever your docroot subpath is
   python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   chmod -R +rX venv
   ```
3. Upload `slipscript-cgi/`'s contents once (SFTP is fine for this one-time
   bootstrap) so `deploy.sh` has something to sync against afterward.
4. `chmod 755 index.cgi` (CGI scripts must be group+other executable, or
   Apache 500s with a generic error page and no traceback — this exact
   failure mode bit us on 2026-08-19).
5. Optional: create `.env` on the server with `ALMA_API_KEY=...` so
   catalogers don't need to enter a key in the browser.

---

## Every deploy after that

```bash
cd slipscript-cgi
./deploy.sh
```

Edit `SSH_HOST` in `deploy.sh` once before the first run. It:
- `rsync`s the folder to the server, preserving permissions and deleting
  stray files that shouldn't be there (old debug scripts, etc.)
- re-runs `pip install -r requirements.txt` in case dependencies changed
- resets permissions on the server (755 dirs, 644 files, 755 `index.cgi`) —
  rsync copies local permissions, and iCloud-synced copies can be
  owner-only, which makes Apache serve a blank page
- curls the live site afterward and tells you if it didn't come back 200

No manual SFTP, no forgetting to `chmod`, no drift between what's on disk
locally and what's live.

---

## Troubleshooting

**`cannot execute: required file not found` / 500 with no error.log after an IONOS upgrade**
IONOS upgrades the system Python without notice (3.9 → 3.13 happened in
late 2026). The venv then points at an interpreter that no longer matches
its packages. `index.cgi` now uses `#!/usr/bin/python3` and picks the venv's
`lib/pythonX.Y` folder from the running interpreter, so the only fix needed
is rebuilding the venv:
```bash
ssh uXXXXXXXX@homeNNNNNNNNN.1and1-data.host 'cd ~/samlemley.info/slipscript && mv venv venv-old && python3 -m venv venv && venv/bin/pip install -r requirements.txt && chmod -R go+rX venv'
```
then run `deploy.sh` (it also removes `venv-old`). Check the server's
version with `ls -l /usr/bin/python3*`.

**Pasting multi-line commands after `ssh host`**
Only the `ssh` line runs on the server; the rest run on your Mac once the
session closes. Pass server commands in quotes: `ssh host 'cmd1 && cmd2'`.

**Blank page / bare 500 with no traceback**
This means the CGI process died before writing any output — Apache
substitutes its own generic error page. Two known causes on this host:

1. `index.cgi` lost its executable bit (SFTP sometimes strips it on
   upload). Check: `ls -la index.cgi` — want `-rwxr-xr-x`. Fix: `chmod 755`.
2. A crash happens at *import time*, before `index.cgi`'s own
   try/except is entered — extremely unlikely now since `os.chdir(_here)`
   runs first and the whole app run is wrapped in try/except, but if it
   ever recurs, IONOS shared hosting doesn't expose `~/logs/error.log` to
   this account; there's no Apache error log to `tail`. Use a throwaway
   probe script that imports step-by-step and logs each step to a file
   with `flush()`/`os.fsync()` after every line, so you can see the last
   thing that succeeded even if the process is killed with zero output.

**Normal app errors** (anything that happens after the app successfully
starts) get written to `error.log` next to `index.cgi` — `tail -f` it
after reproducing:
```bash
ssh uXXXXXXXX@homeNNNNNNNNN.1and1-data.host 'tail -50 ~/samlemley.info/slipscript/error.log'
```

**`ModuleNotFoundError` for a new dependency**
`deploy.sh` reinstalls `requirements.txt` on every deploy, so this
shouldn't recur — but if you add a dependency and deploy manually,
remember `venv/bin/pip install -r requirements.txt`.

**Barcodes not scanning / API errors**
Alma API key needs Read (and, for barcode write-back, Read/Write) access
to the Items API. Keys are managed in Alma under
**Configuration → General → Integration Profiles**.
