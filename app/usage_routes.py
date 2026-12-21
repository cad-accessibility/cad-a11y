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
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path

from flask import Blueprint, Response, abort, request

from . import db, limits, usage_report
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
    response.headers.update(_HEADERS)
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


def _exclude_workshop() -> bool:
    return request.args.get("workshop") == "exclude"


def _report() -> usage_report.Report:
    # A read, not a recording: build_report opens its own read-only connection
    # to the file, so it goes around the recorder the way no write may.
    return usage_report.build_report(
        db.DB_PATH,
        exclude_workshop=_exclude_workshop(),
        builtin_names=_builtin_names(),
    )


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
        data = usage_report.export_zip(db.DB_PATH, exclude_workshop=_exclude_workshop())
    except sqlite3.Error:
        return Response(
            "The usage database could not be read.\n", 503, mimetype="text/plain"
        )
    return Response(
        data,
        mimetype="application/zip",
        headers={"Content-Disposition": 'attachment; filename="cad-a11y-usage.zip"'},
    )
