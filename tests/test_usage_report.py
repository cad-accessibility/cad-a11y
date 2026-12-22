"""Behavior tests for the password-protected usage report at /usage."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import itertools
import json
import os
import re
import sqlite3
import subprocess
import sys
import zipfile
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import app.db as db_module
from app import recording, usage_report, usage_routes
from app.server import app as flask_app
from app.studies import tokens

PASSWORD = "correct horse battery staple"
PASSWORD_HASH = tokens.hash_token(PASSWORD)
ENV = "CAD_A11Y_USAGE_PASSWORD_HASH"

DISTINCTIVE = "a1b2c3d4-distinctive-session-0001"
REGULAR = "e5f6a7b8-regular-session-0002"
WORKSHOP = "9f9f9f9f-workshop-session-0003"
IDLE = "0d0d0d0d-idle-session-0004"

PRIVATE_VALUES = (
    DISTINCTIVE,
    REGULAR,
    WORKSHOP,
    IDLE,
    "Alicia",
    "private-name",
    "private-deleted",
    "stored-model",
    "secret_upload",
    "not-for-report",
)


def _basic(password, username="anyone"):
    raw = f"{username}:{password}".encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode("ascii")}


AUTH = _basic(PASSWORD)
ROUTES = ("/usage", "/usage.json", "/usage.zip")


@pytest.fixture()
def usage_db(tmp_path, monkeypatch):
    """The application's own schema in a temp file, with no rows yet."""
    path = tmp_path / "usage.db"
    monkeypatch.setattr(db_module, "DB_PATH", path)
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()
    db_module.init_db()
    # Dropping the app's connection closes it, so the seed below is the only
    # writer and the file's bytes settle once it commits.
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()
    yield path
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setenv(ENV, PASSWORD_HASH)
    tokens.forget_verified()
    usage_routes._failures.clear()
    yield
    tokens.forget_verified()
    usage_routes._failures.clear()


@pytest.fixture()
def client():
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as c:
        yield c


def _seed(path):
    conn = sqlite3.connect(path)
    conn.executemany(
        """INSERT INTO sessions
           (id, identifier, consent_given, is_workshop, created_at, last_seen_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            (DISTINCTIVE, None, 1, 0, "2026-01-01T08:00:00Z", "2026-01-02T10:00:00Z"),
            (REGULAR, None, 1, 0, "2026-01-02T09:00:00Z", "2026-01-02T11:00:00Z"),
            (WORKSHOP, "Alicia", 0, 1, "2026-01-02T09:30:00Z", "2026-01-02T12:00:00Z"),
            (IDLE, None, 0, 0, "2026-01-02T13:00:00Z", "2026-01-02T13:00:00Z"),
        ],
    )
    conn.executemany(
        """INSERT INTO render_stats
           (session_id, view, render_mode, depth, zoom, layout_mode, input_source, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                DISTINCTIVE,
                "front",
                "Filled",
                0.2,
                1.0,
                "single",
                "keyboard",
                "2026-01-01T09:00:00Z",
            ),
            (
                DISTINCTIVE,
                "top",
                "Filled",
                0.4,
                1.5,
                "split",
                "keyboard",
                "2026-01-02T09:00:00Z",
            ),
            (
                REGULAR,
                "front",
                "Outline",
                0.8,
                2.0,
                "single",
                "slider",
                "2026-01-02T10:00:00Z",
            ),
            (
                WORKSHOP,
                "side",
                "Filled",
                0.6,
                1.0,
                "single",
                "keyboard",
                "2026-01-02T11:00:00Z",
            ),
        ],
    )

    def event(session, event_type, data, at):
        blob = data if isinstance(data, str) else json.dumps(data)
        return (session, event_type, blob, at)

    conn.executemany(
        "INSERT INTO page_events (session_id, event_type, event_data, created_at) VALUES (?, ?, ?, ?)",
        [
            event(
                DISTINCTIVE,
                "section_dwell",
                {
                    "section_id": "render",
                    "section_label": "Render controls",
                    "duration_ms": 3000,
                },
                "2026-01-01T09:02:00Z",
            ),
            event(
                DISTINCTIVE,
                "keyboard_shortcut",
                {"key": "ArrowUp", "ctrl": False, "alt": False, "shift": True},
                "2026-01-01T09:03:00Z",
            ),
            event(
                WORKSHOP,
                "keyboard_shortcut",
                {"key": "ArrowUp", "ctrl": False, "alt": False, "shift": False},
                "2026-01-02T11:01:00Z",
            ),
            event(
                REGULAR,
                "device_connect",
                {"device_type": "dotpad", "status": "connected"},
                "2026-01-02T10:01:00Z",
            ),
            event(REGULAR, "export", {"format": "pdf"}, "2026-01-02T10:02:00Z"),
            event(DISTINCTIVE, "export", {"format": "pdf"}, "2026-01-01T09:07:00Z"),
            event(
                REGULAR,
                "model_select",
                {"model_name": "secret_upload_ab12.stl"},
                "2026-01-02T10:03:00Z",
            ),
            event(
                REGULAR, "model_select", {"model_name": "mug"}, "2026-01-02T10:03:30Z"
            ),
            event(REGULAR, "export", "{bad json", "2026-01-02T10:04:00Z"),
            event(
                DISTINCTIVE,
                "tutorial",
                {"action": "loaded", "lesson": None},
                "2026-01-01T09:04:00Z",
            ),
            event(
                DISTINCTIVE,
                "tutorial",
                {"action": "lesson_completed", "lesson": "intro"},
                "2026-01-01T09:05:00Z",
            ),
            event(
                DISTINCTIVE,
                "tutorial",
                {"action": "completed", "lesson": None},
                "2026-01-01T09:06:00Z",
            ),
            event(
                WORKSHOP,
                "tutorial",
                {"action": "loaded", "lesson": None},
                "2026-01-02T11:02:00Z",
            ),
            event(
                WORKSHOP,
                "tutorial",
                {"action": "lesson_skipped", "lesson": "intro"},
                "2026-01-02T11:03:00Z",
            ),
            event(
                WORKSHOP,
                "tutorial",
                {"action": "completed", "lesson": None},
                "2026-01-02T11:04:00Z",
            ),
        ],
    )
    conn.executemany(
        """INSERT INTO uploaded_models
           (session_id, filename, original_name, file_size, sha256, uploaded_at, deleted_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        [
            (
                DISTINCTIVE,
                "stored-model.step",
                "private-name.step",
                500_000,
                "not-for-report",
                "2026-01-02T09:30:00Z",
                None,
            ),
            (
                WORKSHOP,
                "stored-model-2.stl",
                "private-deleted.stl",
                2_000_000,
                "not-for-report-2",
                "2026-01-02T10:30:00Z",
                "2026-01-03T10:30:00Z",
            ),
        ],
    )
    conn.commit()
    # Folded into the file now: another test's thread may hold a connection
    # open, and then closing this one would leave the rows in the -wal file for
    # a later checkpoint to move, changing the file's bytes but not its content.
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _files_digest(path):
    """The database and its write-ahead log, so a write lands in one of them."""
    digest = hashlib.sha256(path.read_bytes())
    wal = path.with_name(path.name + "-wal")
    if wal.exists():
        digest.update(wal.read_bytes())
    return digest.hexdigest()


def _section(document, title):
    return next(
        section for section in document["sections"] if section["title"] == title
    )


def _tile(section, label):
    return next(value for name, value in section["tiles"] if name == label)


def _chart(section, title):
    return next(chart for chart in section["charts"] if chart["title"] == title)


def _rows(chart):
    return {row[0]: row[1] for row in chart["rows"]}


# ---------------------------------------------------------------------------
# The password
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "configured", [None, "", "a-plaintext-password", "scrypt$1$2$3$4$5"]
)
def test_report_is_not_served_without_a_well_formed_hash(
    client, usage_db, monkeypatch, configured
):
    if configured is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, configured)

    for path in ROUTES:
        response = client.get(path, headers=_basic(configured or "x"))
        assert response.status_code == 404, path


@pytest.mark.parametrize(
    "headers",
    [
        {},
        _basic("wrong password"),
        {"Authorization": "Basic !!!"},
        {"Authorization": "Bearer x"},
        {
            "Authorization": "Basic "
            + base64.b64encode(b"\xff\xfe:\xff\xfe").decode("ascii")
        },
        {"Authorization": "Basic"},
    ],
    ids=["missing", "wrong", "bad-base64", "bearer", "not-utf8", "empty-basic"],
)
def test_bad_credentials_get_a_basic_challenge_and_no_report(
    client, usage_db, enabled, headers
):
    _seed(usage_db)
    for path in ROUTES:
        response = client.get(path, headers=headers)
        assert response.status_code == 401, path
        assert (
            response.headers["WWW-Authenticate"]
            == 'Basic realm="CAD A11y usage", charset="UTF-8"'
        )
        assert response.headers["Cache-Control"] == "no-store"
        body = response.get_data(as_text=True)
        assert "Render" not in body and "Sessions" not in body
        assert len(body) < 200


def test_the_username_is_ignored(client, usage_db, enabled):
    response = client.get("/usage.json", headers=_basic(PASSWORD, username=""))
    assert response.status_code == 200


def test_a_demo_station_does_not_register_the_report(tmp_path, data_env):
    """Decided at import, so checked by importing the way a station starts."""
    env = {
        "CAD_A11Y_DEMO": "1",
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "MPLBACKEND": "Agg",
        **data_env,
    }
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from app.server import app; print([str(r) for r in app.url_map.iter_rules() if 'usage' in str(r)])",
        ],
        cwd=Path(__file__).resolve().parents[1],
        check=False,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith("[]"), result.stdout


def test_wrong_passwords_are_throttled_and_the_right_one_waits_too(
    client, usage_db, enabled, monkeypatch
):
    clock = [1000.0]
    monkeypatch.setattr(usage_routes, "_now", lambda: clock[0])
    for _ in range(usage_routes.FAILURE_LIMIT):
        assert client.get("/usage.json", headers=_basic("wrong")).status_code == 401

    verified = []
    monkeypatch.setattr(
        tokens, "verify", lambda *args: verified.append(args) or True
    )
    clock[0] += 0.6
    refused = client.get("/usage.json", headers=AUTH)
    assert refused.status_code == 429
    assert refused.headers["Retry-After"] == str(usage_routes.FAILURE_WINDOW)
    assert refused.headers["Cache-Control"] == "no-store"
    assert verified == []

    clock[0] += usage_routes.FAILURE_WINDOW + 1
    assert client.get("/usage.json", headers=AUTH).status_code == 200


def test_wrong_passwords_sent_at_once_are_throttled_too(usage_db, enabled, monkeypatch):
    import threading

    release = threading.Event()
    entered = []

    def slow_wrong(*args):
        entered.append(args)
        release.wait(5)
        return False

    monkeypatch.setattr(tokens, "verify", slow_wrong)
    statuses = []

    def attempt():
        with flask_app.test_client() as c:
            statuses.append(c.get("/usage.json", headers=_basic("wrong")).status_code)

    threads = [
        threading.Thread(target=attempt)
        for _ in range(usage_routes.FAILURE_LIMIT + 1)
    ]
    for thread in threads:
        thread.start()
    for _ in range(500):
        if len(entered) + len(statuses) > usage_routes.FAILURE_LIMIT:
            break
        threading.Event().wait(0.01)
    release.set()
    for thread in threads:
        thread.join(5)

    assert len(entered) == usage_routes.FAILURE_LIMIT
    assert sorted(statuses) == [401] * usage_routes.FAILURE_LIMIT + [429]


def test_a_request_without_a_password_is_not_a_failed_attempt(
    client, usage_db, enabled
):
    for _ in range(usage_routes.FAILURE_LIMIT + 5):
        assert client.get("/usage").status_code == 401
    assert client.get("/usage.json", headers=AUTH).status_code == 200


def test_every_usage_route_is_closed_to_demo_requests(client, usage_db, enabled):
    paths = [
        rule.rule
        for rule in flask_app.url_map.iter_rules()
        if rule.endpoint.startswith(usage_routes.usage_bp.name + ".")
    ]
    assert paths
    for path, send in itertools.product(paths, (client.get, client.post)):
        response = send(path, headers={**AUTH, recording.DEMO_HEADER: "1"})
        assert response.status_code == 404, path
        assert response.get_json()["message"] == "Not available in demo mode."


def test_a_demo_request_is_refused(client, usage_db, enabled):
    _seed(usage_db)
    for path in ROUTES:
        response = client.get(path, headers={**AUTH, recording.DEMO_HEADER: "1"})
        assert response.status_code == 404, path
        assert "Render" not in response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------


def test_report_counts_usage(client, usage_db, enabled):
    _seed(usage_db)

    response = client.get("/usage.json", headers=AUTH)

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Robots-Tag"] == "noindex"
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    document = response.get_json()
    overview = _section(document, "Overview")
    assert _tile(overview, "Sessions") == 4
    assert _tile(overview, "Active sessions") == 3
    assert _tile(overview, "Renders") == 4
    assert _tile(overview, "Days with activity") == 2
    assert _rows(_chart(_section(document, "Rendering choices"), "Render mode")) == {
        "Filled": 3,
        "Outline": 1,
    }
    assert (
        _tile(
            _section(document, "Tutorial funnel"),
            "Sessions that completed the tutorial",
        )
        == 2
    )
    interaction = _section(document, "Interaction")
    assert _rows(_chart(interaction, "Keyboard shortcuts")) == {
        "Shift+ArrowUp": 1,
        "ArrowUp": 1,
    }
    assert _rows(_chart(interaction, "Models selected")) == {
        "Uploaded model": 1,
        "mug": 1,
    }
    assert _tile(interaction, "Malformed event data") == 1
    assert _rows(_chart(interaction, "Event types"))["export"] == 3
    assert _rows(_chart(interaction, "Exports")) == {"pdf": 2}
    engagement = _section(document, "Engagement")
    assert _tile(engagement, "Returning sessions") == 1


def test_excluding_workshops_drops_their_activity(client, usage_db, enabled):
    _seed(usage_db)

    document = client.get("/usage.json?workshop=exclude", headers=AUTH).get_json()

    overview = _section(document, "Overview")
    assert _tile(overview, "Sessions") == 3
    assert _tile(overview, "Renders") == 3
    assert _rows(_chart(_section(document, "Rendering choices"), "Render mode")) == {
        "Filled": 2,
        "Outline": 1,
    }
    assert (
        _tile(
            _section(document, "Tutorial funnel"),
            "Sessions that completed the tutorial",
        )
        == 1
    )
    assert _rows(_chart(_section(document, "Interaction"), "Keyboard shortcuts")) == {
        "Shift+ArrowUp": 1
    }
    html = client.get("/usage?workshop=exclude", headers=AUTH).get_data(as_text=True)
    assert 'href="/usage"' in html


def test_report_holds_no_identifying_values(client, usage_db, enabled):
    _seed(usage_db)

    for path in (
        "/usage",
        "/usage.json",
        "/usage?workshop=exclude",
        "/usage.json?workshop=exclude",
    ):
        body = client.get(path, headers=AUTH).get_data(as_text=True)
        leaked = [value for value in PRIVATE_VALUES if value in body]
        assert not leaked, f"{path} shows {leaked}"


def test_reading_the_report_leaves_the_database_untouched(client, usage_db, enabled):
    _seed(usage_db)
    before = _files_digest(usage_db)

    for path in ("/usage", "/usage.json", "/usage?workshop=exclude"):
        assert client.get(path, headers=AUTH).status_code == 200

    assert _files_digest(usage_db) == before


def test_every_chart_is_a_captioned_figure_with_a_table(client, usage_db, enabled):
    _seed(usage_db)

    html = client.get("/usage", headers=AUTH).get_data(as_text=True)

    assert '<html lang="en">' in html
    figures = re.findall(r"<figure\b.*?</figure>", html, flags=re.DOTALL)
    assert figures
    for figure in figures:
        assert re.search(r"<figcaption>[^<]+\S", figure), figure[:200]
        assert (
            "<table>" in figure
            and "<caption>" in figure
            and '<th scope="col">' in figure
        )
        for svg in re.findall(r"<svg\b[^>]*>", figure):
            assert 'aria-hidden="true"' in svg
    levels = [int(level) for level in re.findall(r"<h([1-6])\b", html)]
    assert levels[0] == 1
    assert all(later - earlier <= 1 for earlier, later in itertools.pairwise(levels))
    assert "<script" not in html and "http://" not in html and "https://" not in html


def test_an_empty_database_says_nothing_was_recorded(client, usage_db, enabled):
    response = client.get("/usage", headers=AUTH)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "No renders recorded." in html
    assert "No interaction events recorded." in html
    assert "<figure" not in html


def test_a_missing_database_says_no_usage_was_recorded(
    client, tmp_path, monkeypatch, enabled
):
    missing = tmp_path / "nowhere" / "usage.db"
    monkeypatch.setattr(db_module, "DB_PATH", missing)

    html = client.get("/usage", headers=AUTH)
    document = client.get("/usage.json", headers=AUTH)

    assert html.status_code == 200 and document.status_code == 200
    assert "No usage has been recorded" in html.get_data(as_text=True)
    assert not missing.parent.exists()


def test_an_older_database_without_later_tables_still_reports(
    client, tmp_path, monkeypatch, enabled
):
    old = tmp_path / "old.db"
    conn = sqlite3.connect(old)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, consent_given INTEGER, created_at DATETIME)"
    )
    conn.execute(
        "INSERT INTO sessions VALUES ('old-session', 1, '2025-06-01T10:00:00Z')"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_module, "DB_PATH", old)

    response = client.get("/usage.json?workshop=exclude", headers=AUTH)

    assert response.status_code == 200
    assert _tile(_section(response.get_json(), "Overview"), "Sessions") == 1
    assert client.get("/usage", headers=AUTH).status_code == 200


def test_the_html_is_built_from_the_same_report_as_the_json(usage_db):
    _seed(usage_db)

    report = usage_report.build_report(usage_db, exclude_workshop=True)

    document = usage_report.report_to_json(report)
    html = usage_report.render_html(report)
    assert _tile(_section(document, "Overview"), "Renders") == 3
    assert "Workshop sessions are excluded" in html


# ---------------------------------------------------------------------------
# Building a database row by row
# ---------------------------------------------------------------------------

S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
S3 = "33333333-3333-4333-8333-333333333333"
DEFAULT_AT = "2026-03-02T10:00:00Z"
_RENDER_COLUMNS = (
    "session_id",
    "view",
    "render_mode",
    "depth",
    "zoom",
    "layout_mode",
    "input_source",
    "created_at",
)


def _sessions(path, *ids):
    conn = sqlite3.connect(path)
    conn.executemany(
        "INSERT INTO sessions (id, consent_given, is_workshop, created_at) VALUES (?, 1, 0, ?)",
        [(session_id, DEFAULT_AT) for session_id in ids],
    )
    conn.commit()
    conn.close()


def _events(path, rows):
    """``rows`` are (session, event_type, data) or (session, event_type, data, created_at)."""
    conn = sqlite3.connect(path)
    conn.executemany(
        "INSERT INTO page_events (session_id, event_type, event_data, created_at) VALUES (?, ?, ?, ?)",
        [
            (
                row[0],
                row[1],
                row[2] if isinstance(row[2], str) else json.dumps(row[2]),
                row[3] if len(row) > 3 else DEFAULT_AT,
            )
            for row in rows
        ],
    )
    conn.commit()
    conn.close()


def _renders(path, rows):
    """Each row names the render_stats columns it sets; the rest are an ordinary render."""
    plain = {
        "session_id": S1,
        "view": "y-",
        "render_mode": "Filled",
        "depth": 0.5,
        "zoom": 1.0,
        "layout_mode": "single",
        "input_source": "http_render",
        "created_at": DEFAULT_AT,
    }
    conn = sqlite3.connect(path)
    conn.executemany(
        f"INSERT INTO render_stats ({', '.join(_RENDER_COLUMNS)}) VALUES ({', '.join('?' * len(_RENDER_COLUMNS))})",
        [tuple({**plain, **row}[column] for column in _RENDER_COLUMNS) for row in rows],
    )
    conn.commit()
    conn.close()


def _build(path, **options):
    """The report as /usage.json serves it."""
    report = usage_report.build_report(path, **options)
    return json.loads(json.dumps(usage_report.report_to_json(report)))


def _labels(chart):
    return [row[0] for row in chart["rows"]]


# ---------------------------------------------------------------------------
# What the browser can make the report say
# ---------------------------------------------------------------------------


def test_a_free_form_value_is_shown_only_once_two_sessions_sent_it(usage_db):
    _sessions(usage_db, S1, S2)
    too_long = "x" * 61
    _events(
        usage_db,
        [
            (S1, "export", {"format": "stl"}),
            (S2, "export", {"format": "stl"}),
            (S1, "export", {"format": "Jane Doe thesis"}),
            (S1, "export", {"format": "Jane Doe thesis"}),
            (S1, "export", {"format": too_long}),
            (S2, "export", {"format": too_long}),
            (S1, "export", {"format": "bell\x07"}),
            (S2, "export", {"format": "bell\x07"}),
            (S1, "export", {"format": 7}),
            (S2, "export", {"format": 7}),
            (S1, "device_connect", {"device_type": "dotpad", "status": "connected"}),
            (S2, "device_connect", {"device_type": "dotpad", "status": "Jane's pad"}),
            (
                S1,
                "section_dwell",
                {"section_label": "Jane's notes", "duration_ms": 1000},
            ),
            (S1, "section_dwell", {"section_label": "Render", "duration_ms": 1000}),
            (S2, "section_dwell", {"section_label": "Render", "duration_ms": 1000}),
        ],
    )

    document = _build(usage_db)

    interaction = _section(document, "Interaction")
    assert _rows(_chart(interaction, "Exports")) == {"stl": 2, "Other": 8}
    devices = _chart(interaction, "Device connections")
    assert devices["columns"] == ["Device", "Other"]
    assert devices["rows"] == [["dotpad", 2]]
    assert _labels(_chart(interaction, "Time in each section")) == ["Render", "Other"]
    assert "Jane" not in json.dumps(document)


def test_a_value_typed_into_a_real_request_never_reaches_the_report(
    client, usage_db, enabled
):
    assert (
        client.post(
            "/session/identify", json={"email": None, "consent": True}
        ).status_code
        == 200
    )
    typed = "Jane Doe thesis draft"
    for body in (
        {"event_type": "export", "event_data": {"format": typed}},
        {
            "event_type": "device_connect",
            "event_data": {"device_type": typed, "status": typed},
        },
        {
            "event_type": "section_dwell",
            "event_data": {"section_label": typed, "duration_ms": 1200},
        },
        {"event_type": "keyboard_shortcut", "event_data": {"key": typed}},
        {"event_type": "model_select", "event_data": {"model_name": typed}},
    ):
        assert client.post("/events/track", json=body).status_code == 200
    conn = sqlite3.connect(usage_db)
    assert conn.execute("SELECT COUNT(*) FROM page_events").fetchone()[0] == 5
    conn.close()

    for path in ("/usage", "/usage.json"):
        body = client.get(path, headers=AUTH).get_data(as_text=True)
        assert "Jane" not in body, path
    interaction = _section(
        client.get("/usage.json", headers=AUTH).get_json(), "Interaction"
    )
    assert _rows(_chart(interaction, "Exports")) == {"Other": 1}
    assert _rows(_chart(interaction, "Keyboard shortcuts")) == {"Other": 1}
    assert _rows(_chart(interaction, "Models selected")) == {"Uploaded model": 1}


def test_a_key_the_viewer_does_not_track_reads_other(usage_db):
    _sessions(usage_db, S1, S2)
    _events(
        usage_db,
        [
            (S1, "keyboard_shortcut", {"key": "q"}),
            (S2, "keyboard_shortcut", {"key": "q"}),
            (S1, "keyboard_shortcut", {"key": "PageUp", "ctrl": True}),
        ],
    )

    interaction = _section(_build(usage_db), "Interaction")

    assert _rows(_chart(interaction, "Keyboard shortcuts")) == {
        "Other": 2,
        "Ctrl+PageUp": 1,
    }


def test_rendering_choices_name_only_what_the_viewer_sends(usage_db):
    _sessions(usage_db, S1, S2)
    _renders(
        usage_db,
        [
            {"view": "z+", "render_mode": "Filled"},
            {"view": "y-", "render_mode": "filled", "session_id": S2},
            {"view": "front", "render_mode": "Shaded"},
            {
                "view": "Jane",
                "render_mode": "Jane",
                "layout_mode": "Jane",
                "input_source": "Jane",
                "session_id": S2,
            },
            {"view": None, "render_mode": " ", "layout_mode": "side-by-side"},
            {"view": " ", "render_mode": None},
        ],
    )

    choices = _section(_build(usage_db), "Rendering choices")

    assert [chart["title"] for chart in choices["charts"]] == [
        "Render mode",
        "Layout",
        "Input source",
        "Depth",
        "Zoom",
    ]
    assert _rows(_chart(choices, "Render mode")) == {
        "Filled": 3,
        "Other": 1,
        "(not recorded)": 2,
    }
    assert _rows(_chart(choices, "Layout")) == {
        "single": 4,
        "side-by-side": 1,
        "Other": 1,
    }
    assert _rows(_chart(choices, "Input source")) == {"http_render": 5, "Other": 1}


def test_event_types_the_report_does_not_read_are_counted_but_not_parsed(usage_db):
    _sessions(usage_db, S1)
    _events(
        usage_db,
        [
            (S1, "page_view", "{not json"),
            (S1, "export", "[" * 100_000 + "]" * 100_000),
        ],
    )

    document = _build(usage_db)

    assert _tile(_section(document, "Overview"), "Interaction events") == 2
    interaction = _section(document, "Interaction")
    assert _tile(interaction, "Malformed event data") == 1
    assert _rows(_chart(interaction, "Event types")) == {"export": 1, "Other": 1}


def test_the_shortcut_keys_are_the_ones_the_viewer_tracks():
    page = (
        Path(__file__).resolve().parents[1] / "accessible-3d-viewer.html"
    ).read_text()
    listener = re.search(r"const shortcuts = new Set\(\[(.*?)\]\)", page, re.DOTALL)
    assert listener, "the viewer's keydown listener moved"
    listened = set(re.findall(r"'([^']*)'", listener.group(1)))
    # The turn keys are logged by viewer.js when it makes a turn, not by this
    # listener, which would also count held keys, Ctrl shortcuts and letters
    # switched off.
    viewer = (
        Path(__file__).resolve().parents[1] / "static" / "js" / "viewer.js"
    ).read_text()
    turn = re.search(r"turn:\s*\[(.*?)\]", viewer, re.DOTALL)
    assert turn, "the viewer's turn keys moved"
    turn_keys = set(re.findall(r"'([^']*)'", turn.group(1)))
    assert turn_keys == {"i", "k", "j", "l", "u", "o"}
    assert not listened & turn_keys
    assert listened | turn_keys == set(usage_report.SHORTCUT_KEYS)


def test_the_event_types_are_the_ones_the_server_accepts():
    from app import server

    assert frozenset(usage_report.EVENT_TYPES) == server._ALLOWED_EVENT_TYPES


def _renderer_mapping(method, name):
    import ast

    source = (
        Path(__file__).resolve().parents[1] / "app" / "cad_comparison_lib.py"
    ).read_text()
    function = next(
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == method
    )
    assignment = next(
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Assign) and node.targets[0].id == name
    )
    return ast.literal_eval(assignment.value)


def test_the_render_modes_are_the_ones_the_renderer_reads():
    assert usage_report.RENDERER_MODES == _renderer_mapping(
        "_map_render_mode", "mode_mapping"
    )


def test_the_layouts_are_the_ones_the_viewer_sends():
    script = (
        Path(__file__).resolve().parents[1] / "static" / "js" / "viewer.js"
    ).read_text()
    modes = re.search(r"const representationModes = \[(.*?)\];", script, re.DOTALL)
    assert modes, "viewer.js no longer lists its view modes there"
    assert tuple(re.findall(r"wire: '([^']+)'", modes.group(1))) == usage_report.LAYOUTS


# ---------------------------------------------------------------------------
# Tables stay small, whatever is sent
# ---------------------------------------------------------------------------


def test_a_flood_of_distinct_labels_is_cut_to_the_largest_and_other(usage_db):
    _sessions(usage_db, S1, S2)
    rows = []
    for i in range(40):
        for session_id in (S1, S2):
            rows.append(
                (
                    session_id,
                    "device_connect",
                    {"device_type": f"device {i}", "status": f"status {i}"},
                )
            )
            rows.append(
                (
                    session_id,
                    "section_dwell",
                    {"section_label": f"section {i}", "duration_ms": 1000 + i},
                )
            )
    _events(usage_db, rows)

    report = usage_report.build_report(usage_db)

    interaction = _section(usage_report.report_to_json(report), "Interaction")
    devices = _chart(interaction, "Device connections")
    assert len(devices["rows"]) == 11 and devices["rows"][-1][0] == "Other"
    assert len(devices["columns"]) == 8 and devices["columns"][-1] == "Other"
    assert sum(sum(row[1:]) for row in devices["rows"]) == 80
    dwell = _chart(interaction, "Time in each section")
    assert len(dwell["rows"]) == 16 and dwell["rows"][-1][0] == "Other"
    assert sum(row[2] for row in dwell["rows"]) == 80
    assert len(usage_report.render_html(report)) < 100_000


# ---------------------------------------------------------------------------
# Numbers
# ---------------------------------------------------------------------------


def test_a_histogram_counts_renders_by_range(usage_db):
    _sessions(usage_db, S1)
    _renders(usage_db, [{"depth": float(depth)} for depth in range(0, 101, 10)])

    depth = _chart(_section(_build(usage_db), "Rendering choices"), "Depth")

    assert depth["rows"] == [
        [f"{low} to {low + 10}", 2 if low == 90 else 1] for low in range(0, 100, 10)
    ]


def test_histogram_edges_are_told_apart_when_three_digits_cannot(usage_db):
    _sessions(usage_db, S1)
    _renders(usage_db, [{"depth": 1000.0}, {"depth": 1000.5}])

    depth = _chart(_section(_build(usage_db), "Rendering choices"), "Depth")

    edges = [label.split(" to ") for label in _labels(depth)]
    assert len(edges) == 10 and all(low != high for low, high in edges)
    assert len({label for label in _labels(depth)}) == 10


def test_values_that_are_not_finite_numbers_are_left_out(usage_db):
    _sessions(usage_db, S1)
    _renders(
        usage_db,
        [
            {"zoom": float("inf")},
            {"zoom": 1.0},
            {"zoom": 2.0},
            {"depth": -1e308},
            {"depth": 1e308},
        ],
    )

    report = usage_report.build_report(usage_db)

    choices = _section(usage_report.report_to_json(report), "Rendering choices")
    zoom = _chart(choices, "Zoom")
    assert sum(_rows(zoom).values()) == 4
    assert "1 render" in zoom["caption"] and "left out" in zoom["caption"]
    depth = _chart(choices, "Depth")
    assert len(depth["rows"]) == 10
    assert depth["rows"][0][1] == 1 and depth["rows"][-1][1] == 1
    assert sum(_rows(depth).values()) == 5
    assert "<svg" in usage_report.render_html(report)


def test_values_that_read_the_same_are_counted_together(usage_db):
    _sessions(usage_db, S1, S2)
    _renders(
        usage_db,
        [{"input_source": None}, {"input_source": " "}, {"input_source": "  "}],
    )

    choices = _section(_build(usage_db), "Rendering choices")

    assert _rows(_chart(choices, "Input source")) == {"(not recorded)": 3}


def test_buckets_take_out_of_range_values_and_leave_out_non_finite_ones():
    rows = usage_report._bucket_rows(
        [-1.0, 0.5, float("inf"), float("nan")], usage_report._MINUTE_BUCKETS
    )

    assert dict(rows) == {
        "under 1 min": 1,
        "1-5 min": 0,
        "5-15 min": 0,
        "15-60 min": 0,
        "60+ min": 1,
    }


def test_a_value_in_a_table_cell_is_escaped():
    chart = usage_report.Chart("T", "Caption.", "table", (("row", "<b>bold</b>"),), "V")
    report = usage_report.Report(
        "now", False, (usage_report.Section("S", "Summary.", (chart,)),)
    )

    html = usage_report.render_html(report)

    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt;" in html


def test_axis_lines_reach_three_to_one_against_the_background():
    def luminance(hex_colour):
        if len(hex_colour) == 4:
            hex_colour = "#" + "".join(digit * 2 for digit in hex_colour[1:])
        channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
            for c in channels
        ]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = usage_report._CSS.split("@media")
    for block in (light, dark):
        colours = dict(re.findall(r"--(bg|line):(#[0-9a-f]{6}|#[0-9a-f]{3})\b", block))
        lighter, darker = sorted(
            (luminance(colours["bg"]), luminance(colours["line"])), reverse=True
        )
        assert (lighter + 0.05) / (darker + 0.05) >= 3, colours


# ---------------------------------------------------------------------------
# Sections the seed above does not reach
# ---------------------------------------------------------------------------


def _renders_for(session, count, at=DEFAULT_AT, minutes=0):
    """``count`` renders by ``session``, the last ``minutes`` after the first."""
    start = datetime.fromisoformat(at)
    return [
        {
            "session_id": session,
            "created_at": (
                start + timedelta(minutes=minutes * i / max(count - 1, 1))
            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        for i in range(count)
    ]


def test_the_report_leads_with_weekly_use(usage_db):
    _sessions(usage_db, S1)
    _renders(usage_db, [{"created_at": "2026-01-05T10:00:00Z"}])
    _renders(usage_db, [{"created_at": "2026-02-02T10:00:00Z"}])

    document = _build(usage_db)

    assert document["sections"][0]["title"] == "Weekly use"
    chart = _chart(document["sections"][0], "Active sessions per week")
    assert chart["columns"][:6] == [
        "ISO week",
        "Active sessions",
        "New sessions",
        "Abandoned sessions",
        "Renders",
        "Interaction events",
    ]
    # The renders' weeks, through the week the session was created, gaps included.
    assert _labels(chart)[0] == "2026-W02" and _labels(chart)[-1] == "2026-W10"
    assert len(chart["rows"]) == 9


def test_abandoned_sessions_are_counted_apart_from_real_use(usage_db):
    threshold = usage_report.ABANDONED_BELOW_RENDERS
    _sessions(usage_db, S1, S2, S3)
    # S1 reaches the threshold over 10 minutes; S2 stops one render short; S3 only clicks.
    _renders(usage_db, _renders_for(S1, threshold, minutes=10))
    _renders(usage_db, _renders_for(S2, threshold - 1, minutes=2))
    _events(usage_db, [(S1, "export", {"format": "pdf"}), (S3, "export", {"format": "pdf"})])

    weekly = _section(_build(usage_db), "Weekly use")

    assert _tile(weekly, "Sessions in real use") == 1
    assert _tile(weekly, "Abandoned sessions") == 2
    assert _tile(weekly, "Median minutes from first to last activity") == 10.0
    assert _tile(weekly, "Median renders per session") == threshold
    week = _chart(weekly, "Active sessions per week")["rows"][0]
    assert week == ["2026-W10", 1, 3, 2, threshold, 1, 10.0, threshold]
    assert f"fewer than {threshold} renders" in weekly["summary"]


def test_the_reader_chooses_the_abandoned_threshold(client, usage_db, enabled):
    _sessions(usage_db, S1, S2)
    _renders(usage_db, _renders_for(S1, 2) + _renders_for(S2, 6))

    def weekly(query):
        report = client.get(f"/usage.json{query}", headers=AUTH).get_json()
        return report["abandoned_below"], _section(report, "Weekly use")

    threshold, section = weekly("")
    assert threshold == usage_report.ABANDONED_BELOW_RENDERS
    assert _tile(section, "Abandoned sessions") == 1
    threshold, section = weekly("?abandoned=1")
    assert threshold == 1
    assert _tile(section, "Abandoned sessions") == 0
    assert "fewer than 1 renders" in section["summary"]
    threshold, section = weekly("?abandoned=10")
    assert _tile(section, "Abandoned sessions") == 2
    # Anything that is not a whole number from 1 to the cap is the default.
    # "²" passes str.isdigit but not int(), and a very long number must not be
    # parsed at all: both used to be a 500.
    for odd in ("0", "-3", "2.5", "x", "1001", "", "²", "٣x", "9" * 5000):
        assert weekly(f"?abandoned={odd}")[0] == usage_report.ABANDONED_BELOW_RENDERS, odd


def test_the_page_offers_thresholds_and_keeps_them_in_its_links(client, usage_db, enabled):
    page = client.get("/usage?abandoned=3&workshop=exclude", headers=AUTH).get_data(as_text=True)

    assert '<a href="/usage?workshop=exclude&amp;team=include&amp;abandoned=3">Include team' in page
    assert 'href="/usage?abandoned=3">Include workshop sessions' in page
    assert 'href="/usage.json?workshop=exclude&amp;abandoned=3"' in page
    assert '<a href="/usage?workshop=exclude&amp;abandoned=3" aria-current="true">3</a>' in page
    assert '<a href="/usage?workshop=exclude">5</a>' in page
    # The zip holds rows, not the threshold, so its link does not carry it.
    assert 'href="/usage.zip?workshop=exclude"' in page


def test_a_session_counts_as_active_in_each_week_and_in_the_median_of_its_first(
    usage_db,
):
    threshold = usage_report.ABANDONED_BELOW_RENDERS
    _sessions(usage_db, S1)
    # Monday of week 10, then Monday of week 11.
    _renders(usage_db, _renders_for(S1, threshold - 1, minutes=0))
    _renders(usage_db, _renders_for(S1, 1, at="2026-03-09T10:00:00Z"))

    weekly = _section(_build(usage_db), "Weekly use")

    rows = _chart(weekly, "Active sessions per week")["rows"]
    assert rows == [
        ["2026-W10", 1, 1, 0, threshold - 1, 0, 10080.0, threshold],
        ["2026-W11", 1, 0, 0, 1, 0, "none", "none"],
    ]
    assert "started that week" in _chart(weekly, "Active sessions per week")["columns"][-1]


def test_a_week_with_only_abandoned_sessions_has_no_median(usage_db):
    _sessions(usage_db, S1)
    _renders(usage_db, _renders_for(S1, 1))

    weekly = _section(_build(usage_db), "Weekly use")

    assert _chart(weekly, "Active sessions per week")["rows"] == [
        ["2026-W10", 0, 1, 1, 0, 0, "none", "none"]
    ]
    assert _tile(weekly, "Median renders per session") == "none"


def test_section_dwell_noise_is_left_out(usage_db):
    _sessions(usage_db, S1, S2)
    _events(
        usage_db,
        [
            (S1, "section_dwell", {"section_label": "Render", "duration_ms": -5}),
            (
                S1,
                "section_dwell",
                {"section_label": "Render", "duration_ms": 7 * 3600 * 1000},
            ),
            (S1, "section_dwell", {"section_label": "Render", "duration_ms": "1500"}),
            (S1, "section_dwell", {"section_label": "Render", "duration_ms": True}),
            (S1, "section_dwell", {"section_label": "Render", "duration_ms": 1500}),
            (S2, "section_dwell", {"section_label": "Render", "duration_ms": 4500}),
        ],
    )

    interaction = _section(_build(usage_db), "Interaction")

    assert _chart(interaction, "Time in each section")["rows"] == [
        ["Render", 0.1, 2, 3.0]
    ]
    assert "4 section dwell times" in interaction["summary"]


def test_what_the_team_does_not_use_is_gone(usage_db):
    _seed(usage_db)

    document = _build(usage_db)

    titles = [section["title"] for section in document["sections"]]
    assert "When people use it" not in titles and "Activity over time" not in titles
    assert "View" not in [
        chart["title"] for chart in _section(document, "Rendering choices")["charts"]
    ]


def test_the_session_span_is_named_for_what_it_measures(usage_db):
    _seed(usage_db)

    weekly = _section(_build(usage_db), "Weekly use")

    assert _tile(weekly, "Median minutes from first to last activity") is not None


# ---------------------------------------------------------------------------
# The tutorial
# ---------------------------------------------------------------------------


def test_a_tutorial_started_from_the_menu_counts_as_entered(usage_db):
    _sessions(usage_db, S1, S2)
    _events(
        usage_db,
        [
            (S1, "tutorial", {"action": "lesson_completed", "lesson": "connect"}),
            (S1, "tutorial", {"action": "completed", "lesson": None}),
            (S2, "tutorial", {"action": "loaded", "lesson": None}),
        ],
    )

    funnel = _section(_build(usage_db), "Tutorial funnel")

    assert _chart(funnel, "Tutorial progress")["rows"] == [
        ["Entered the tutorial", 2],
        ["Completed a lesson", 1],
        ["Completed the tutorial", 1],
    ]
    assert _tile(funnel, "Completion rate") == "50%"


def test_lessons_are_listed_in_the_tutorials_order(usage_db):
    from app import tutorial_lessons

    order = [lesson["id"] for lesson in tutorial_lessons.LESSONS]
    _sessions(usage_db, S1, S2, S3)
    _events(
        usage_db,
        [
            (S1, "tutorial", {"action": "lesson_completed", "lesson": order[4]}),
            (S2, "tutorial", {"action": "lesson_skipped", "lesson": order[1]}),
            (S3, "tutorial", {"action": "lesson_completed", "lesson": "not_a_lesson"}),
            (S1, "tutorial", {"action": "exited", "lesson": order[0]}),
            (S2, "tutorial", {"action": "lesson_completed", "lesson": order[1]}),
        ],
    )

    funnel = _section(_build(usage_db), "Tutorial funnel")

    assert _chart(funnel, "Lessons")["rows"] == [
        [order[0], 0, 0, 1],
        [order[1], 1, 1, 0],
        [order[4], 1, 0, 0],
        ["Other", 1, 0, 0],
    ]
    assert _rows(_chart(funnel, "Tutorial progress"))["Completed a lesson"] == 3


# ---------------------------------------------------------------------------
# A hash that cannot be checked
# ---------------------------------------------------------------------------

HUGE_N_HASH = "scrypt$18446744073709551616$1$1$YQ$" + base64.urlsafe_b64encode(
    b"k" * 32
).decode("ascii").rstrip("=")


def test_a_hash_whose_cost_cannot_be_computed_turns_the_report_off(
    client, usage_db, monkeypatch
):
    monkeypatch.setenv(ENV, HUGE_N_HASH)

    for path in ROUTES:
        assert client.get(path, headers=AUTH).status_code == 404, path


# ---------------------------------------------------------------------------
# Making the hash
# ---------------------------------------------------------------------------


def test_the_hash_command_needs_none_of_the_apps_dependencies():
    blocked = ("flask", "numpy", "trimesh", "shapely", "PIL", "matplotlib", "OCC")
    code = (
        "import getpass, runpy, sys\n"
        f"for name in {blocked!r}: sys.modules[name] = None\n"
        "getpass.getpass = lambda prompt='': ''\n"
        "sys.argv = ['usage_report', 'hash']\n"
        "runpy.run_module('app.usage_report', run_name='__main__')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=Path(__file__).resolve().parents[1],
        input="",
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1, result.stderr
    assert "nothing printed" in result.stderr and "Error" not in result.stderr


def test_hash_command_prints_a_hash_of_the_typed_password(monkeypatch, capsys):
    answers = iter([PASSWORD, PASSWORD])
    monkeypatch.setattr(
        usage_report.getpass, "getpass", lambda prompt="": next(answers)
    )

    assert usage_report.main(["hash"]) == 0

    printed = capsys.readouterr().out.strip()
    assert tokens.is_well_formed(printed)
    assert tokens.verify(PASSWORD, printed)
    assert PASSWORD not in printed


def test_hash_command_refuses_a_mismatch_or_an_empty_password(monkeypatch, capsys):
    for typed in ([PASSWORD, "something else"], ["", ""]):
        answers = iter(typed)
        monkeypatch.setattr(
            usage_report.getpass,
            "getpass",
            lambda prompt="", typed=answers: next(typed),
        )

        assert usage_report.main(["hash"]) != 0
        assert capsys.readouterr().out == ""


def test_start_message_says_whether_the_report_is_on(monkeypatch):
    from app import usage_routes

    monkeypatch.delenv(ENV, raising=False)
    assert "off" in usage_routes.start_message()
    monkeypatch.setenv(ENV, PASSWORD_HASH)
    assert (
        "/usage" in usage_routes.start_message()
        and "off" not in usage_routes.start_message()
    )


def test_an_existing_other_bucket_does_not_take_a_named_slot():
    counts = Counter({f"device{i}": 50 - i for i in range(10)})
    counts["Other"] = 100
    rows = usage_report._ranked(counts, limit=10)
    assert [row[0] for row in rows[:10]] == [f"device{i}" for i in range(10)]
    assert rows[-1] == ("Other", 100)


def test_a_database_sqlite_cannot_read_reports_that_instead_of_failing(tmp_path):
    unreadable = tmp_path / "usage.db"
    unreadable.write_bytes(b"not a database" * 100)

    overview = _section(_build(unreadable), "Overview")

    assert overview["summary"] == "The usage database could not be read (DatabaseError)."


def test_a_tutorial_event_that_cannot_be_read_does_not_count_as_entered(usage_db):
    _sessions(usage_db, S1, S2)
    _events(
        usage_db,
        [
            (S1, "tutorial", "{not json"),
            (S2, "tutorial", {"action": "completed", "lesson": None}),
        ],
    )

    funnel = _section(_build(usage_db), "Tutorial funnel")

    assert _chart(funnel, "Tutorial progress")["rows"][0] == [
        "Entered the tutorial",
        1,
    ]
    assert _tile(funnel, "Completion rate") == "100%"


@pytest.mark.parametrize(
    "low, high",
    [
        (-sys.float_info.max, sys.float_info.max),
        (sys.float_info.max * 0.9, sys.float_info.max),
        (sys.float_info.max * (1 - 2**-50), sys.float_info.max),
    ],
)
def test_histogram_edges_near_the_largest_double_stay_finite(usage_db, low, high):
    _sessions(usage_db, S1)
    _renders(usage_db, [{"depth": low}, {"depth": high}])

    depth = _chart(_section(_build(usage_db), "Rendering choices"), "Depth")

    assert sum(row[1] for row in depth["rows"]) == 2
    assert not any("inf" in label for label in _labels(depth))


# ---------------------------------------------------------------------------
# Where a session started
# ---------------------------------------------------------------------------


def _entry_path(path, session_id):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(
            "SELECT entry_path FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()[0]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Team browsers (#325)
# ---------------------------------------------------------------------------


def _is_team(path, session_id):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT is_team FROM sessions WHERE id = ?", (session_id,)).fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        ("/workshop", "/workshop"),
        ("/viewer/", "/viewer"),
        ("/", "/"),
        ("/workshop?name=Alicia", None),
        ("", None),
        ("///", None),
        ("//", None),
        ("//viewer", None),
        ("/studies/x", None),
        (None, None),
        (["/"], None),
    ],
)
def test_a_new_session_keeps_only_the_page_it_started_on(client, usage_db, sent, kept):
    client.post("/session/identify", json={"consent": True, "entry_path": sent})
    session_id = client.get_cookie("cad_session").value

    assert _entry_path(usage_db, session_id) == kept


def test_a_returning_session_keeps_the_page_it_first_started_on(client, usage_db):
    client.post("/session/identify", json={"consent": True, "entry_path": "/workshop"})
    client.post("/session/identify", json={"consent": True, "entry_path": "/viewer"})

    assert _entry_path(usage_db, client.get_cookie("cad_session").value) == "/workshop"


def test_an_older_database_gets_the_entry_path_column(tmp_path, monkeypatch):
    old = tmp_path / "usage.db"
    conn = sqlite3.connect(old)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, identifier TEXT, consent_given INTEGER,"
        " is_workshop INTEGER DEFAULT 0, created_at DATETIME, last_seen_at DATETIME)"
    )
    conn.commit()
    conn.close()
    monkeypatch.setattr(db_module, "DB_PATH", old)
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()

    db_module.init_db()
    db_module.upsert_session(S1, "/demo")

    assert _entry_path(old, S1) == "/demo"
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()


def test_the_report_splits_sessions_by_where_they_started(usage_db):
    _sessions(usage_db, S1, S2, S3)
    conn = sqlite3.connect(usage_db)
    conn.executemany(
        "UPDATE sessions SET entry_path = ? WHERE id = ?",
        [("/workshop", S1), ("/", S2), ("Jane", S3)],
    )
    conn.commit()
    conn.close()
    _renders(usage_db, _renders_for(S1, usage_report.ABANDONED_BELOW_RENDERS))

    chart = _chart(
        _section(_build(usage_db), "Where sessions start"),
        "Sessions by the page they started on",
    )

    assert chart["rows"] == [["/", 1, 0, 1], ["/workshop", 1, 1, 0], ["Other", 1, 0, 1]]


# ---------------------------------------------------------------------------
# The CSV export
# ---------------------------------------------------------------------------


def _unzip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {
            name: list(csv.DictReader(io.StringIO(archive.read(name).decode())))
            for name in archive.namelist()
        }


def test_the_csv_export_needs_the_password(client, usage_db, enabled):
    assert client.get("/usage.zip").status_code == 401
    assert client.get("/usage.zip", headers=_basic("wrong")).status_code == 401


def test_the_csv_export_has_one_file_per_view(client, usage_db, enabled):
    _seed(usage_db)

    response = client.get("/usage.zip", headers=AUTH)

    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    assert "attachment" in response.headers["Content-Disposition"]
    files = _unzip(response.data)
    assert sorted(files) == ["events.csv", "renders.csv", "sessions.csv", "uploads.csv"]
    assert len(files["sessions.csv"]) == 4
    assert len(files["renders.csv"]) == 4
    assert len(files["events.csv"]) == 15
    assert len(files["uploads.csv"]) == 2
    assert "view" not in files["renders.csv"][0]


def test_the_csv_export_holds_no_identifier_or_upload_name(client, usage_db, enabled):
    _seed(usage_db)

    for path in ("/usage.zip", "/usage.zip?workshop=exclude"):
        files = _unzip(client.get(path, headers=AUTH).data)
        text = json.dumps(files)
        leaked = [value for value in PRIVATE_VALUES if value in text]
        assert not leaked, f"{path} holds {leaked}"
        for rows in files.values():
            assert not {"identifier", "filename", "original_name", "sha256"} & set(rows[0])


def test_csv_session_keys_join_the_files_within_one_download(usage_db):
    _seed(usage_db)

    files = _unzip(usage_report.export_zip(usage_db))

    keys = [row["session"] for row in files["sessions.csv"]]
    assert keys == ["1", "2", "3", "4"]
    # DISTINCTIVE was created first and made the first render and the first upload.
    assert files["renders.csv"][0]["session"] == "1"
    assert files["uploads.csv"][0]["session"] == "1"
    assert {row["session"] for row in files["events.csv"]} <= set(keys)


def test_csv_excludes_workshop_sessions_when_asked(client, usage_db, enabled):
    _seed(usage_db)

    files = _unzip(client.get("/usage.zip?workshop=exclude", headers=AUTH).data)

    assert len(files["sessions.csv"]) == 3
    assert {row["is_workshop"] for row in files["sessions.csv"]} == {"0"}
    assert len(files["renders.csv"]) == 3


def test_csv_values_follow_the_reports_rules(usage_db):
    _sessions(usage_db, S1, S2)
    _renders(
        usage_db,
        [
            {"input_source": "jane@example.com", "render_mode": "Jane"},
            {"input_source": "jane@example.com", "session_id": S2},
            {"depth": "Jane", "zoom": float("inf")},
        ],
    )
    conn = sqlite3.connect(usage_db)
    conn.execute("UPDATE sessions SET entry_path = '/workshop' WHERE id = ?", (S1,))
    conn.commit()
    conn.close()

    files = _unzip(usage_report.export_zip(usage_db))

    renders = files["renders.csv"]
    assert [row["render_mode"] for row in renders] == ["Other", "Filled", "Filled"]
    assert "input_source" not in renders[0]
    assert renders[2]["depth"] == "" and renders[2]["zoom"] == ""
    assert {row["entry_path"] for row in files["sessions.csv"]} == {
        "/workshop",
        "(not recorded)",
    }
    text = json.dumps(files)
    assert "Jane" not in text and "jane@example.com" not in text


def test_a_missing_database_exports_empty_files(tmp_path):
    files = _unzip(usage_report.export_zip(tmp_path / "nowhere.db"))

    assert sorted(files) == ["events.csv", "renders.csv", "sessions.csv", "uploads.csv"]
    assert all(rows == [] for rows in files.values())


def test_exporting_leaves_the_database_untouched(client, usage_db, enabled):
    _seed(usage_db)
    before = _files_digest(usage_db)

    assert client.get("/usage.zip", headers=AUTH).status_code == 200

    assert _files_digest(usage_db) == before


def test_the_page_links_to_the_csv_export(client, usage_db, enabled):
    html = client.get("/usage?workshop=exclude", headers=AUTH).get_data(as_text=True)

    assert 'href="/usage.zip?workshop=exclude"' in html


def test_a_database_sqlite_cannot_read_answers_503_for_the_export(
    client, tmp_path, monkeypatch, enabled
):
    unreadable = tmp_path / "usage.db"
    unreadable.write_bytes(b"not a database" * 100)
    monkeypatch.setattr(db_module, "DB_PATH", unreadable)

    response = client.get("/usage.zip", headers=AUTH)

    assert response.status_code == 503
    assert response.get_data(as_text=True) == "The usage database could not be read.\n"


@pytest.mark.parametrize(
    "stored",
    ["2026-01-01T10:00:00Z\n=SUM(1,1)", "2026-01-01T10:00:00Z,extra", "2026-01-01T10:00:00Jane"],
)
def test_a_csv_timestamp_is_written_from_its_parsed_value(usage_db, stored):
    conn = sqlite3.connect(usage_db)
    conn.execute(
        "INSERT INTO sessions (id, consent_given, created_at) VALUES (?, 1, ?)", (S1, stored)
    )
    conn.commit()
    conn.close()

    files = _unzip(usage_report.export_zip(usage_db))

    assert files["sessions.csv"][0]["created_at"] == "2026-01-01T10:00:00Z"
def test_the_team_page_needs_the_password(client, usage_db, enabled):
    assert client.get("/usage/team").status_code == 401
    assert client.post("/usage/team", data={"team": "1"}).status_code == 401


def test_the_session_cookie_is_the_one_the_viewer_sets():
    from app import server

    assert usage_routes.SESSION_COOKIE == server._SESSION_COOKIE


def test_a_browser_without_a_session_has_nothing_to_mark(client, usage_db, enabled):
    page = client.get("/usage/team", headers=AUTH).get_data(as_text=True)

    assert "no viewer session yet" in page
    assert "<form" not in page


def test_a_cookie_naming_no_session_marks_nothing(client, usage_db, enabled):
    client.set_cookie(usage_routes.SESSION_COOKIE, S1)

    response = client.post("/usage/team", data={"team": "1"}, headers=AUTH)

    assert response.status_code == 303
    assert "no viewer session yet" in client.get("/usage/team", headers=AUTH).get_data(as_text=True)


def test_marking_and_unmarking_this_browser(client, usage_db, enabled):
    _sessions(usage_db, S1)
    client.set_cookie(usage_routes.SESSION_COOKIE, S1)
    page = client.get("/usage/team", headers=AUTH)
    assert "is not marked" in page.get_data(as_text=True)
    assert "form-action 'self'" in page.headers["Content-Security-Policy"]

    response = client.post("/usage/team", data={"team": "1"}, headers=AUTH)

    assert response.status_code == 303
    assert response.headers["Location"].endswith("/usage/team")
    assert _is_team(usage_db, S1) == 1
    assert "is marked" in client.get("/usage/team", headers=AUTH).get_data(as_text=True)

    client.post("/usage/team", data={"team": "0"}, headers=AUTH)

    assert _is_team(usage_db, S1) == 0


def test_only_the_team_page_may_post_a_form(client, usage_db, enabled):
    report = client.get("/usage", headers=AUTH)

    assert "form-action 'none'" in report.headers["Content-Security-Policy"]


def test_a_marked_browser_is_left_out_including_what_it_did_before(client, usage_db, enabled):
    _sessions(usage_db, S1, S2)
    # S2's renders are recorded before it is marked: they are left out all the same.
    _renders(usage_db, [{"session_id": S1}, {"session_id": S2}, {"session_id": S2}])
    client.set_cookie(usage_routes.SESSION_COOKIE, S2)
    client.post("/usage/team", data={"team": "1"}, headers=AUTH)

    default = _section(client.get("/usage.json", headers=AUTH).get_json(), "Overview")
    included = _section(
        client.get("/usage.json?team=include", headers=AUTH).get_json(), "Overview"
    )

    assert _tile(default, "Sessions") == 1
    assert _tile(default, "Renders") == 1
    assert _tile(default, "Team sessions") == "excluded"
    assert _tile(included, "Sessions") == 2
    assert _tile(included, "Renders") == 3
    assert _tile(included, "Team sessions") == 1


def test_each_filter_link_keeps_the_other(client, usage_db, enabled):
    page = client.get("/usage?workshop=exclude", headers=AUTH).get_data(as_text=True)

    assert 'href="/usage"' in page  # include workshops, team still excluded
    assert 'href="/usage?workshop=exclude&amp;team=include"' in page
    assert 'href="/usage.json?workshop=exclude"' in page
    assert 'href="/usage/team"' in page


def test_a_database_without_the_team_column_still_reports(usage_db):
    conn = sqlite3.connect(usage_db)
    conn.execute("ALTER TABLE sessions DROP COLUMN is_team")
    conn.commit()
    conn.close()
    _sessions(usage_db, S1)

    overview = _section(_build(usage_db, exclude_team=True), "Overview")

    assert _tile(overview, "Sessions") == 1


def test_a_demo_station_marks_nothing():
    assert recording.NullRecorder().mark_team_session(S1, True) is False


# ---------------------------------------------------------------------------
# The contact list, and the team filter in /usage.zip
# ---------------------------------------------------------------------------


def _download(client, path):
    response = client.get(path, headers=AUTH)
    assert response.status_code == 200, path
    assert response.mimetype == "text/csv"
    assert response.headers["Content-Disposition"].startswith("attachment;")
    return list(csv.reader(io.StringIO(response.get_data(as_text=True))))


def test_the_contact_list_needs_the_password(client, usage_db, enabled):
    assert client.get("/usage/export/contacts.csv").status_code == 401


def test_only_the_contact_list_is_served_from_export(client, usage_db, enabled):
    for name in ("sessions", "renders", "events", "uploads", "contacts_and_sessions"):
        assert client.get(f"/usage/export/{name}.csv", headers=AUTH).status_code == 404


def test_sessions_csv_says_which_sessions_are_the_teams(client, usage_db, enabled):
    _sessions(usage_db, S1, S2)
    _renders(usage_db, [{"session_id": S1}, {"session_id": S2}])
    client.set_cookie(usage_routes.SESSION_COOKIE, S2)
    client.post("/usage/team", data={"team": "1"}, headers=AUTH)

    default = _unzip(client.get("/usage.zip", headers=AUTH).data)
    included = _unzip(client.get("/usage.zip?team=include", headers=AUTH).data)

    assert "is_team" in included["sessions.csv"][0]
    assert [row["is_team"] for row in default["sessions.csv"]] == ["0"]
    assert sorted(row["is_team"] for row in included["sessions.csv"]) == ["0", "1"]


def test_the_zip_follows_the_team_filter(client, usage_db, enabled):
    _sessions(usage_db, S1, S2)
    _renders(usage_db, [{"session_id": S1}, {"session_id": S2}])
    client.set_cookie(usage_routes.SESSION_COOKIE, S2)
    client.post("/usage/team", data={"team": "1"}, headers=AUTH)

    default = _unzip(client.get("/usage.zip", headers=AUTH).data)
    included = _unzip(client.get("/usage.zip?team=include", headers=AUTH).data)

    assert len(default["renders.csv"]) == 1
    assert len(included["renders.csv"]) == 2


def test_the_report_links_to_the_zip_and_contacts_with_its_filters(client, usage_db, enabled):
    page = client.get("/usage?workshop=exclude&team=include", headers=AUTH).get_data(as_text=True)

    assert 'href="/usage.zip?workshop=exclude&amp;team=include"' in page
    assert 'href="/usage/export/contacts.csv"' in page


def test_the_contact_list_holds_addresses_and_nothing_else(client, usage_db, enabled):
    _seed(usage_db)
    db_module.add_contact("reader@example.org")
    db_module.add_contact("Another@Example.org")

    header, *rows = _download(client, "/usage/export/contacts.csv")

    assert header == ["email"]
    assert sorted(row[0].lower() for row in rows) == ["another@example.org", "reader@example.org"]
    assert all(len(row) == 1 for row in rows)


def test_a_missing_contacts_database_downloads_a_header_only(client, tmp_path, monkeypatch, enabled):
    monkeypatch.setattr(db_module, "CONTACTS_DB_PATH", tmp_path / "absent-contacts.db")

    assert _download(client, "/usage/export/contacts.csv") == [["email"]]


def test_a_cell_a_spreadsheet_would_run_is_defused():
    from app import usage_export

    lines = "".join(usage_export._lines(("v",), [("=HYPERLINK(1)",), ("-1",), (-1,), ("ok",)]))

    assert lines.splitlines() == ["v", "'=HYPERLINK(1)", "'-1", "-1", "ok"]


# ---------------------------------------------------------------------------
# Model complexity and repeat uploads (#326)
# ---------------------------------------------------------------------------


def _uploads(path, rows):
    """Each row: (session, sha256, face_count, extents) or with measured=False."""
    conn = sqlite3.connect(path)
    for index, (session, sha, faces, extents) in enumerate(rows):
        measured = faces is not None
        conn.execute(
            "INSERT INTO uploaded_models (session_id, filename, original_name, file_size, sha256,"
            " uploaded_at, face_count, body_count, is_watertight, simplified,"
            " extent_x, extent_y, extent_z, measured_at)"
            " VALUES (?, ?, ?, 1000, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?)",
            (
                session, f"f{index}.stl", f"f{index}.stl", sha,
                f"2026-03-02T10:{index:02d}:00Z",
                faces, int(bool(faces and faces > 40_000)),
                *(extents or (None, None, None)),
                DEFAULT_AT if measured else None,
            ),
        )
    conn.commit()
    conn.close()


def test_repeat_uploads_are_counted_without_showing_a_hash(usage_db):
    _sessions(usage_db, S1, S2)
    _uploads(usage_db, [
        (S1, "aaa", 12, (1, 2, 3)),
        (S1, "aaa", 12, (1, 2, 3)),     # same file, same session
        (S2, "aaa", 12, (1, 2, 3)),     # same file, another session
        (S2, "bbb", 12, (3, 2, 1.005)),  # different file, same geometry within 1%
        (S2, "ccc", 50_000, (9, 9, 9)),
    ])

    document = _build(usage_db)
    section = _section(document, "Uploads")

    assert _tile(section, "Repeats of a file uploaded before") == 2
    assert _tile(section, "Repeats by the same session") == 1
    assert _tile(section, "Same geometry as an earlier upload, different file") == 1
    assert _tile(section, "Measured for complexity") == 5
    assert _tile(section, "Simplified for display") == "20%"
    assert _rows(_chart(section, "Model complexity"))["40,000 to 200,000"] == 1
    assert "aaa" not in json.dumps(document)


def test_an_excluded_sessions_upload_does_not_make_a_repeat(usage_db):
    _sessions(usage_db, S1, S2)
    conn = sqlite3.connect(usage_db)
    conn.execute("UPDATE sessions SET is_team = 1 WHERE id = ?", (S1,))
    conn.commit()
    conn.close()
    _uploads(usage_db, [(S1, "aaa", None, None), (S2, "aaa", None, None)])

    section = _section(_build(usage_db, exclude_team=True), "Uploads")

    assert _tile(section, "Uploads") == 1
    assert _tile(section, "Repeats of a file uploaded before") == 0


def test_the_uploads_csv_carries_the_measurements_and_flags(client, usage_db, enabled):
    _sessions(usage_db, S1)
    _uploads(usage_db, [(S1, "aaa", 12, (1, 2, 3)), (S1, "aaa", 12, (1, 2, 3))])

    rows = _unzip(client.get("/usage.zip", headers=AUTH).data)["uploads.csv"]

    assert "sha256" not in rows[0]
    assert [row["repeat_upload"] for row in rows] == ["0", "1"]
    assert {row["face_count"] for row in rows} == {"12"}


# ---------------------------------------------------------------------------
# Exploration: the paper's timeline, strategy and face-time charts (#327)
# ---------------------------------------------------------------------------


def _at(seconds):
    return (datetime(2026, 3, 2, 10, 0, tzinfo=UTC) + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _explorer(path):
    """S1: six active minutes, turning early and slicing late. S2: one render."""
    rows = []
    # First half: four faces, a minute each, depth untouched.
    for index, view in enumerate(("x-", "y+", "z+", "x-")):
        rows.append({"session_id": S1, "view": view, "depth": 50.0, "render_mode": "slice", "created_at": _at(60 * index)})
    # Second half: on x-, six depth moves of 20 seconds each, then outline.
    for step in range(1, 7):
        rows.append({"session_id": S1, "view": "x-", "depth": 50.0 + step * 5, "render_mode": "slice", "created_at": _at(240 + 20 * step)})
    rows.append({"session_id": S1, "view": "x-", "depth": 80.0, "render_mode": "outline", "created_at": _at(360)})
    # A two-hour gap counts as IDLE_CAP_S, not two hours.
    rows.append({"session_id": S1, "view": "x-", "depth": 80.0, "render_mode": "outline", "created_at": _at(360 + 7200)})
    rows.append({"session_id": S2, "created_at": _at(0)})
    _renders(path, rows)
    _events(path, [(S1, "keyboard_shortcut", {"key": key}, _at(seconds))
                   for key, seconds in (("j", 59), ("i", 119), ("l", 179), ("o", 300))]
            + [(S1, "keyboard_shortcut", {"key": "ArrowUp"}, _at(250))])


def test_exploration_reckons_active_time_and_depth_moves(usage_db):
    _sessions(usage_db, S1, S2)
    _explorer(usage_db)

    section = _section(_build(usage_db), "Exploration")

    assert _tile(section, "Sessions with renders") == 2
    assert _tile(section, "Depth moves") == 6
    assert _tile(section, "Rotation keypresses") == 4
    timeline = _chart(section, "Session 1: face, depth and render mode over time")
    assert timeline["caption"].startswith("8.0 active minutes, 4 stays on a face across 3 of the 6 faces, and 6 depth moves")
    assert [row[1] for row in timeline["rows"]] == ["X−", "Y+", "Z+", "X−"]
    assert timeline["rows"][-1][2:] == ["Cut, Outline", 6]
    # The one-render session is too short for a timeline.
    assert not any(chart["title"].startswith("Session 2") for chart in section["charts"])


def test_depths_of_0_50_and_100_land_on_the_depth_lanes_gridlines(usage_db):
    _sessions(usage_db, S1)
    _renders(
        usage_db,
        [
            {"session_id": S1, "view": "x-", "depth": depth, "render_mode": "slice", "created_at": _at(60 * index)}
            for index, depth in enumerate((0.0, 50.0, 100.0, 100.0))
        ],
    )

    page = usage_report.render_html(usage_report.build_report(usage_db))

    path = re.search(r'<path class="depth" d="([^"]*)"', page).group(1)
    drawn = [float(a or b) for a, b in re.findall(r"M[\d.]+,([\d.]+)|V([\d.]+)", path)]
    gridlines = [float(y) for y in re.findall(r'<line class="grid" x1="80" y1="([\d.]+)"', page)]
    # 0, 50 and 100 are the bottom, middle and top gridlines, in that order.
    assert len(gridlines) == 3
    # The last depth is drawn once more where the final step runs to the end.
    assert drawn == [gridlines[0], gridlines[1], gridlines[2], gridlines[2]]
    assert gridlines == sorted(gridlines, reverse=True)


def test_the_strategy_chart_splits_each_session_in_half(usage_db):
    _sessions(usage_db, S1)
    _explorer(usage_db)

    strategy = _chart(_section(_build(usage_db), "Exploration"), "Strategy: depth moves against turns, per minute")

    # Eight active minutes: three turns and no depth moves in the first four,
    # one turn and six depth moves in the second.
    assert strategy["rows"] == [["Session 1", 0.8, 0.0, 0.2, 1.5]]
    assert "1 of 1 sessions moved toward depth" in strategy["caption"]


def test_without_rotation_keys_the_strategy_chart_says_why(usage_db):
    _sessions(usage_db, S1)
    _renders(usage_db, [{"created_at": _at(s), "depth": 10.0 * (s // 60)} for s in range(0, 600, 60)])

    strategy = _chart(_section(_build(usage_db), "Exploration"), "Strategy: depth moves against turns, per minute")

    assert strategy["rows"] == []
    assert "No rotation keypresses are recorded yet" in strategy["caption"]


def test_time_on_each_face_uses_active_seconds(usage_db):
    _sessions(usage_db, S1)
    _explorer(usage_db)

    faces = _rows(_chart(_section(_build(usage_db), "Exploration"), "Time on each face"))

    assert faces["X−"] == 360  # 60 at the start, 60 back, 120 slicing, 120 of capped idle
    assert faces["Y+"] == 60
    assert faces["X+"] == 0


def test_the_exploration_charts_draw_and_name_no_session(client, usage_db, enabled):
    _sessions(usage_db, S1)
    _explorer(usage_db)

    page = client.get("/usage", headers=AUTH).get_data(as_text=True)

    assert page.count('class="face"') == 1
    assert 'class="median"' in page and 'class="end"' in page
    assert S1 not in page


def test_a_report_with_no_renders_has_an_empty_exploration(usage_db):
    section = _section(_build(usage_db), "Exploration")

    assert section["charts"] == []
