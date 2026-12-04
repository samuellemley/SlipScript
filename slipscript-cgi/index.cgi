#!/usr/bin/python3
"""
index.cgi  —  CGI entry point for the Flask strip-generator app on IONOS
shared hosting (no mod_passenger on this plan — see DEPLOY.md).

Any uncaught exception — including ones raised at import time, before
Flask ever runs — is caught here and logged with a full traceback to
error.log next to this file. The browser only ever sees a generic
message, never a raw traceback. This file is meant to stay this way
in production permanently (not a temporary debug hack) so a bad
deploy shows up as a line in error.log instead of a blank page.

Design notes:
  - os.chdir(_here) runs before any import that might pull in reportlab.
    suexec on this host doesn't allow os.getcwd() to resolve otherwise,
    and reportlab's rl_config._startUp() calls it at import time —
    without the chdir, the process dies with FileNotFoundError before
    writing any output at all (this is what caused the 2026-08-19
    blank-page incident; see reference_ionos_cgi_deploy notes).
  - No exec() of activate_this.py; we just append venv site-packages to
    sys.path directly.
  - SCRIPT_FILENAME (set by Apache) is the authoritative path under CGI;
    __file__ is the fallback for shell testing.
"""
import sys
import os
import traceback
import datetime

# 1. Locate ourselves.
script_path = os.environ.get("SCRIPT_FILENAME") or __file__
_here = os.path.dirname(script_path) if os.path.isabs(script_path) else \
        "/homepages/15/d578180479/htdocs/samlemley.info/slipscript"

# 1b. Must happen before any reportlab-triggering import — see docstring.
os.chdir(_here)

sys.path.insert(0, _here)

# 2. Make the venv's site-packages importable without activate_this.py.
# Version comes from the running interpreter, not a hard-coded "3.9":
# IONOS upgrades the system Python (3.9 -> 3.13 in late 2026) without
# notice, and the venv must be rebuilt with whatever /usr/bin/python3 is.
_venv_sp = os.path.join(
    _here, "venv", "lib",
    f"python{sys.version_info.major}.{sys.version_info.minor}", "site-packages",
)
if os.path.isdir(_venv_sp):
    sys.path.insert(0, _venv_sp)

# 3. Optional .env loader (for ALMA_API_KEY etc.).
_env = os.path.join(_here, ".env")
if os.path.exists(_env):
    try:
        with open(_env) as ef:
            for line in ef:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
    except Exception:
        pass


def _log_error(exc_text: str) -> None:
    """Append a timestamped traceback to error.log. Never raises —
    a broken log write must not hide the real error from the browser."""
    try:
        with open(os.path.join(_here, "error.log"), "a") as lf:
            lf.write("\n" + "=" * 60 + "\n")
            lf.write(datetime.datetime.now().isoformat() + "\n")
            lf.write(exc_text)
    except Exception:
        pass


def _print_generic_error() -> None:
    print("Content-Type: text/html\n")
    print("<h1>Something went wrong</h1>")
    print("<p>The strip generator hit an error and it's been logged. "
          "Check error.log on the server for the traceback.</p>")


# 4. Run the Flask app via the stdlib CGI handler. Anything that goes
# wrong here — a bad import, a crash before Flask can produce its own
# error page — gets logged instead of producing a blank page.
try:
    from app import app
    from wsgiref.handlers import CGIHandler
    CGIHandler().run(app)
except Exception:
    _log_error(traceback.format_exc())
    _print_generic_error()
