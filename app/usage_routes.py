"""/usage, /usage.json and /usage.zip: the usage report and its rows, behind a password.

The password's scrypt hash comes from ``CAD_A11Y_USAGE_PASSWORD_HASH``, made by
``python -m app.usage_report hash``. With no hash, or one that is not well
formed, both routes answer 404 as if they did not exist: the report is off
until someone turns it on, never open because a setting was forgotten.

The browser's own Basic auth prompt asks for the password, so there is no
sign-in page, cookie or session to build, and the prompt is one screen readers
already know. The username is ignored. The check is ``tokens.verify``, the one
the study panels use, with its cache of passwords that have verified and its
limit on how many checks run at once. After ``FAILURE_LIMIT`` wrong passwords
from one address within ``FAILURE_WINDOW`` seconds, every password from there is refused with 429 until the
oldest is that old, so guessing runs at that rate and costs no scrypt.

Not registered on a demo station, and every path in ``usage_bp`` is closed to
demo requests on any other server (``_bind_recorder_for_request`` in server.py).

/usage/team marks this browser's session as a team member's, so the report can
leave the team's own testing out (#325). It says which browser, never who: the
flag is on the session, and nothing ties a session to a person (#220). The
report leaves team sessions out unless asked with ?team=include.

/usage.zip follows the same filters. /usage/export/contacts.csv downloads the
addresses people left in the welcome dialog, on their own (see
app.usage_export). Anyone with the report's password can download them too.
"""

from __future__ import annotations

import contextlib
import html
import json
import math
import os
import re
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from flask import Blueprint, Response, abort, redirect, request, stream_with_context

from . import db, limits, recording, usage_export, usage_report
from .studies import tokens

HASH_ENV = "CAD_A11Y_USAGE_PASSWORD_HASH"

_CHALLENGE = 'Basic realm="CAD A11y usage", charset="UTF-8"'
_HEADERS = {
    "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}

# The viewer's session cookie, named and checked as server.py names and checks it
# (_SESSION_COOKIE, _validate_session_cookie). Not imported: server.py imports
# this module. tests/test_usage_report.py checks the two agree.
SESSION_COOKIE = "cad_session"
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)

FAILURE_LIMIT = 10
FAILURE_WINDOW = 60

usage_bp = Blueprint("usage", __name__)

_now: Callable[[], float] = time.monotonic
# By caller's address, so guessers cannot lock the owner out. What they can try
# between them is still held down by tokens.verify's limit on checks at once.
_failures: dict[str, deque[float]] = {}
_failures_lock = threading.Lock()

_builtin_dir: Callable[[], Path] = (
    lambda: Path(__file__).resolve().parent.parent / "builtin_models"
)


def configure(*, builtin_dir: Callable[[], Path]) -> None:
    """Where the built-in models are, so a selected model can be named only when it is one."""
    global _builtin_dir
    _builtin_dir = builtin_dir


def _password_hash() -> str | None:
    value = os.environ.get(HASH_ENV, "").strip()
    return value if tokens.is_well_formed(value) else None


def start_message() -> str:
    if _password_hash():
        return "Usage report: on, at /usage."
    return f"Usage report: off. Set {HASH_ENV} to a hash from `python -m app.usage_report hash` to turn it on."


@usage_bp.before_request
def _require_password():
    expected = _password_hash()
    if expected is None:
        abort(404)
    credentials = request.authorization
    password = (
        credentials.password
        if credentials is not None and credentials.type == "basic"
        else None
    )
    if password:
        client = limits.client_key(request)
        with _failures_lock:
            for key, times in list(_failures.items()):
                while times and _now() - times[0] >= FAILURE_WINDOW:
                    times.popleft()
                if not times:
                    del _failures[key]
            mine = _failures.get(client, ())
            if len(mine) >= FAILURE_LIMIT:
                wait = FAILURE_WINDOW - (_now() - mine[0])
                return Response(
                    "Too many wrong passwords. Try again later.\n",
                    429,
                    {"Retry-After": str(max(1, math.ceil(wait)))},
                    mimetype="text/plain",
                )
            # Counted before the check, so attempts sent at once cannot all pass.
            attempt = _now()
            _failures.setdefault(client, deque()).append(attempt)
    if tokens.verify(password, expected):
        if password:
            with _failures_lock, contextlib.suppress(KeyError, ValueError):
                _failures[client].remove(attempt)
        return None
    return Response(
        "Authentication required.\n",
        401,
        {"WWW-Authenticate": _CHALLENGE},
        mimetype="text/plain",
    )


@usage_bp.after_request
def _protect(response: Response) -> Response:
    # setdefault, so the one page with a form can allow posting to itself.
    for name, value in _HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def _builtin_names() -> frozenset[str]:
    folder = _builtin_dir()
    if not folder.is_dir():
        return frozenset()
    return frozenset(
        name
        for path in folder.iterdir()
        if path.is_file()
        for name in (path.name, path.stem)
    )


def _filters() -> dict[str, bool]:
    return {
        "exclude_workshop": request.args.get("workshop") == "exclude",
        "exclude_team": request.args.get("team") != "include",
    }


def _abandoned_below() -> int:
    """?abandoned=N: below how many renders a session counts as abandoned."""
    value = request.args.get("abandoned", "")
    # isdecimal, not isdigit: "²" is a digit that int() rejects. The length
    # check keeps int() from parsing a huge number.
    if (
        value.isdecimal()
        and len(value) <= len(str(usage_report.ABANDONED_MAX))
        and 1 <= int(value) <= usage_report.ABANDONED_MAX
    ):
        return int(value)
    return usage_report.ABANDONED_BELOW_RENDERS


def _report() -> usage_report.Report:
    # A read, not a recording: build_report opens its own read-only connection
    # to the file, so it goes around the recorder the way no write may.
    return usage_report.build_report(
        db.DB_PATH,
        **_filters(),
        abandoned_below=_abandoned_below(),
        builtin_names=_builtin_names(),
    )


def _csv(lines, name: str) -> Response:
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    return Response(
        stream_with_context(lines),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="cad-a11y-{name}-{day}.csv"'},
    )


@usage_bp.get("/usage/export/contacts.csv")
def export_contacts() -> Response:
    # A read, like the report: it opens contacts.db read-only.
    return _csv(usage_export.contacts_csv(db.contacts_db_path()), "contacts")


@usage_bp.get("/usage")
def usage_page() -> Response:
    return Response(usage_report.render_html(_report()), mimetype="text/html")


@usage_bp.get("/usage.json")
def usage_json() -> Response:
    return Response(
        json.dumps(usage_report.report_to_json(_report())), mimetype="application/json"
    )


@usage_bp.get("/usage.zip")
def usage_zip() -> Response:
    try:
        data = usage_report.export_zip(db.DB_PATH, **_filters())
    except sqlite3.Error:
        return Response(
            "The usage database could not be read.\n", 503, mimetype="text/plain"
        )
    return Response(
        data,
        mimetype="application/zip",
        headers={"Content-Disposition": 'attachment; filename="cad-a11y-usage.zip"'},
    )
def _this_browsers_session() -> dict | None:
    value = request.cookies.get(SESSION_COOKIE, "")
    if not _UUID_RE.match(value):
        return None
    return db.get_session(value)


_TEAM_CSP = _HEADERS["Content-Security-Policy"].replace(
    "form-action 'none'", "form-action 'self'"
)


@usage_bp.get("/usage/team")
def team_page() -> Response:
    session = _this_browsers_session()
    if session is None:
        state = (
            "This browser has no viewer session yet, so there is nothing to mark."
            " Open the viewer, answer the welcome dialog, then come back to this page."
        )
        form = ""
    else:
        marked = bool(session.get("is_team"))
        state = (
            "This browser is marked as a team member's. Its usage is left out of the report."
            if marked
            else "This browser is not marked. Its usage counts in the report."
        )
        label = "Stop treating this browser as a team member's" if marked else "Mark this browser as a team member's"
        form = (
            '<form method="post" action="/usage/team">'
            f'<input type="hidden" name="team" value="{"0" if marked else "1"}">'
            f"<button type=\"submit\">{html.escape(label)}</button></form>"
        )
    page = (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex">\n'
        "<title>Team browsers - CAD A11y usage</title>\n</head>\n<body>\n<main>\n"
        "<h1>Team browsers</h1>\n"
        f"<p role=\"status\">{html.escape(state)}</p>\n{form}\n"
        "<p>Mark each browser you use to test CAD A11y, so the usage report shows"
        " real use. A mark belongs to this browser, not to you: clearing cookies or"
        " switching browsers means marking again.</p>\n"
        '<p><a href="/usage">Back to the usage report</a></p>\n'
        "</main>\n</body>\n</html>\n"
    )
    return Response(
        page, mimetype="text/html", headers={"Content-Security-Policy": _TEAM_CSP}
    )


@usage_bp.post("/usage/team")
def mark_team() -> Response:
    # Needs this browser's session cookie, which is SameSite=Strict, so a post
    # from another site arrives without one and marks nothing, whatever Basic
    # auth credentials the browser sends along with it.
    session = _this_browsers_session()
    if session is not None:
        recording.current().mark_team_session(
            session["id"], request.form.get("team") == "1"
        )
    return redirect("/usage/team", code=303)
