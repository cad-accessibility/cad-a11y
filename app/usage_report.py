"""What the analytics database says about how the viewer is used.

``build_report`` reads usage.db and returns a ``Report``: a list of sections,
each a short summary, some headline numbers and some charts. ``render_html``
turns one into a self-contained page (inline CSS and SVG, no script, nothing
fetched) and ``report_to_json`` into plain data. ``export_zip`` gives the rows
behind it as one CSV file per view. ``app.usage_routes`` serves all three
behind a password; ``python -m app.usage_report hash`` makes the hash of that
password.

What it reads, and what it cannot
---------------------------------
The database is opened read-only, and every query goes through four TEMP views
(``s``, ``r``, ``e``, ``u``) with a fixed list of columns. A table or column an
older database lacks reads as empty or NULL, so no section needs to know which
version of the schema it is looking at. A column that could identify someone
(``sessions.identifier``, an upload's names and hash) is not in any view, so no
section can show it. Session ids are in the views, to count and join on, and
never become a label. The CSV export replaces each with a number that holds
only within one download.

A value the browser chose (a key, an export format, a section's name) is shown
only when the app itself could have sent it or, for the few where the app keeps
no list, once two sessions have sent it, so nothing one person typed is ever
shown. Anything else reads "Other". ``_Field`` is that rule, and every section
names its values through it. A model name is shown only when it names a
built-in model; anything else may be an uploaded file's name, and reads
"Uploaded model".
"""

from __future__ import annotations

import argparse
import csv
import getpass
import html
import io
import itertools
import json
import logging
import math
import sqlite3
import statistics
import sys
import zipfile
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from operator import itemgetter
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import tutorial_lessons
from .db import ENTRY_PATHS
from .studies import tokens

logger = logging.getLogger(__name__)

Value = int | float | str


# A session with fewer renders than this is abandoned and left out of the
# real-use numbers. The default is the 2026-12-14 meeting's proposal (#221);
# whoever reads the report can change it with ?abandoned=N, within these bounds.
ABANDONED_BELOW_RENDERS = 5
ABANDONED_CHOICES = (1, 3, 5, 10)
ABANDONED_MAX = 1000


@dataclass(frozen=True)
class Chart:
    """One chart and the table that always follows it.

    ``rows`` are ``(label, value, *more_values)``. The SVG draws the first
    value; the table shows them all. ``columns`` names every column, the label
    column first, when there is more than one value; otherwise the headers are
    ``(title, value_label)``. An empty chart is shown as its caption alone.
    """

    title: str
    caption: str
    kind: str  # "hbar", "columns", "table", "timeline", "scatter" or "box"
    rows: tuple[tuple[Value, ...], ...]
    value_label: str
    columns: tuple[str, ...] | None = None
    # What a timeline, scatter or box plot draws, beyond the table's rows.
    series: Any = None

    @property
    def headers(self) -> tuple[str, ...]:
        return self.columns or (self.title, self.value_label)


@dataclass(frozen=True)
class Section:
    title: str
    summary: str
    charts: tuple[Chart, ...] = ()
    tiles: tuple[tuple[str, Value], ...] = ()


@dataclass(frozen=True)
class Report:
    generated_at: str
    exclude_workshop: bool
    sections: tuple[Section, ...]
    # Sessions a team member marked at /usage/team (#325).
    exclude_team: bool = False
    abandoned_below: int = ABANDONED_BELOW_RENDERS


_OTHER = "Other"
_NOT_RECORDED = "(not recorded)"
_LABEL_LIMIT = 60

# What the app itself sends for the values the browser fills in. Each is a copy
# of its source, which tests/test_usage_report.py compares it with: importing
# the source would bring Flask or the renderer into `python -m app.usage_report
# hash`.

# The keydown listener's shortcuts in accessible-3d-viewer.html.
SHORTCUT_KEYS = (
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "PageUp",
    "PageDown",
    "Home",
    "End",
    "1",
    "2",
    "3",
    "4",
    "5",
    "6",
    "7",
    "8",
    "9",
    "0",
    # Pitch (i, k), yaw (j, l) and roll (u, o), for the strategy chart (#327).
    "i",
    "k",
    "j",
    "l",
    "u",
    "o",
)
# server._ALLOWED_EVENT_TYPES: every type /events/track takes, and the ones
# this report reads.
EVENT_TYPES = (
    "section_dwell",
    "keyboard_shortcut",
    "device_connect",
    "export",
    "model_select",
    "tutorial",
)
# CADComparisonRenderer._map_render_mode.
RENDERER_MODES = {
    "outline": "outline",
    "x-ray": "x-ray",
    "filled": "filled",
    "shaded": "filled",
    "slice": "cut",
    "cut": "cut",
}
_MODE_LABELS = {
    "outline": "Outline",
    "x-ray": "X-ray",
    "filled": "Filled",
    "cut": "Cut",
}
# The wire values of representationModes in static/js/viewer.js.
LAYOUTS = ("single", "side-by-side", "slice-graph")


class _Field:
    """One value the browser fills in, and the rule for showing it.

    With a ``vocabulary`` (what the app sends, mapped to its label) only those
    values are shown. Without one, a value is shown once two sessions have sent
    it. Either way a value that is long, holds a control character (anything
    ``str.isprintable`` refuses) or is not a string reads Other. Values are counted under the key ``saw`` returns while
    the rows are read, and named by ``label`` once they all have been.
    """

    def __init__(
        self, vocabulary: Mapping[str, str] | None = None, *, casefold: bool = False
    ) -> None:
        self.vocabulary = vocabulary
        self._casefold = casefold
        self._first_session: dict[str, str] = {}
        self._shared: set[str] = set()

    def saw(self, value: Any, session_id: str | None) -> str:
        if value is None or (isinstance(value, str) and not value.strip()):
            return _NOT_RECORDED
        if (
            not isinstance(value, str)
            or len(value) > _LABEL_LIMIT
            or not value.isprintable()
        ):
            return _OTHER
        key = " ".join(value.split())
        if self._casefold:
            key = key.casefold()
        if (
            self.vocabulary is None
            and session_id is not None
            and self._first_session.setdefault(key, session_id) != session_id
        ):
            self._shared.add(key)
        return key

    def label(self, key: str) -> str:
        if key in (_NOT_RECORDED, _OTHER):
            return key
        if self.vocabulary is not None:
            return self.vocabulary.get(key, _OTHER)
        return key if key in self._shared else _OTHER


def _fields() -> dict[str, _Field]:
    """A fresh rule for each value the browser fills in, for one report."""
    # Here rather than at the top: app.tutorial brings in numpy and trimesh,
    # which `python -m app.usage_report hash` must not need.
    from .tutorial import EVENT_ACTIONS

    def known(values: Iterable[str]) -> dict[str, str]:
        return {value: value for value in values}

    return {
        "event_type": _Field(known(EVENT_TYPES)),
        "key": _Field(known(SHORTCUT_KEYS)),
        "action": _Field(known(sorted(EVENT_ACTIONS))),
        "lesson": _Field(known(lesson["id"] for lesson in tutorial_lessons.LESSONS)),
        "render_mode": _Field(
            {wire: _MODE_LABELS[mode] for wire, mode in RENDERER_MODES.items()},
            casefold=True,
        ),
        "layout_mode": _Field(known(LAYOUTS), casefold=True),
        "entry_path": _Field(known(ENTRY_PATHS)),
        "input_source": _Field(),
        "format": _Field(),
        "device_type": _Field(),
        "status": _Field(),
        "section_label": _Field(),
    }


_DWELL_LIMIT_MS = 6 * 3600 * 1000
_MODIFIERS = (("ctrl", "Ctrl"), ("alt", "Alt"), ("shift", "Shift"))
_LESSON_ACTIONS = ("lesson_completed", "lesson_skipped", "exited")


def _model_label(name: Any, builtin_names: frozenset[str]) -> str:
    if not isinstance(name, str) or not name.strip():
        return _NOT_RECORDED
    name = name.strip()
    return Path(name).stem if name in builtin_names else "Uploaded model"


def _is_duration(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and 0 <= value <= _DWELL_LIMIT_MS
    )


@dataclass
class _Events:
    """What the report needs from page_events, counted as the rows go past,
    so no request holds every event at once. Browser values are counted under
    their ``_Field`` keys and named when a section is built."""

    fields: dict[str, _Field]
    builtin_names: frozenset[str]
    malformed: int = 0
    dwell: defaultdict[str, list[float]] = field(
        default_factory=lambda: defaultdict(list)
    )
    dwell_dropped: int = 0
    shortcuts: Counter = field(default_factory=Counter)
    devices: Counter = field(default_factory=Counter)
    exports: Counter = field(default_factory=Counter)
    models: Counter = field(default_factory=Counter)
    # Every session that sent a tutorial event, then the sessions per action
    # and per (lesson, action).
    tutorial: set[str] = field(default_factory=set)
    actions: defaultdict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    lessons: defaultdict[tuple[str, str], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )

    def add(
        self, session_id: str | None, event_type: str, data: dict[str, Any]
    ) -> None:
        def key(name: str, value: Any) -> str:
            return self.fields[name].saw(value, session_id)

        if event_type == "section_dwell":
            duration = data.get("duration_ms")
            if _is_duration(duration):
                section = data.get("section_label") or data.get("section_id")
                self.dwell[key("section_label", section)].append(duration / 1000)
            else:
                self.dwell_dropped += 1
        elif event_type == "keyboard_shortcut":
            held = tuple(name for flag, name in _MODIFIERS if data.get(flag) is True)
            self.shortcuts[held, key("key", data.get("key"))] += 1
        elif event_type == "device_connect":
            device = key("device_type", data.get("device_type"))
            self.devices[device, key("status", data.get("status"))] += 1
        elif event_type == "export":
            self.exports[key("format", data.get("format"))] += 1
        elif event_type == "model_select":
            self.models[_model_label(data.get("model_name"), self.builtin_names)] += 1
        elif event_type == "tutorial" and session_id is not None:
            action = key("action", data.get("action"))
            self.actions[action].add(session_id)
            if action in _LESSON_ACTIONS:
                self.lessons[key("lesson", data.get("lesson")), action].add(session_id)


@dataclass
class _Session:
    """One session: when it started, where, and what it did."""

    created: date | None = None
    entry_path: Any = None
    renders: int = 0
    events: int = 0
    first: datetime | None = None
    last: datetime | None = None
    dates: set[date] = field(default_factory=set)
    # (ISO week, "r" or "e") -> renders or events that week
    weekly: Counter = field(default_factory=Counter)
    abandoned_below: int = ABANDONED_BELOW_RENDERS

    def saw(self, kind: str, at: datetime | None) -> None:
        if kind == "r":
            self.renders += 1
        else:
            self.events += 1
        if at is None:
            return
        self.first = min(self.first or at, at)
        self.last = max(self.last or at, at)
        self.dates.add(at.date())
        self.weekly[_iso_week(at.date()), kind] += 1

    @property
    def active(self) -> bool:
        return bool(self.renders or self.events)

    @property
    def abandoned(self) -> bool:
        return self.renders < self.abandoned_below

    @property
    def minutes(self) -> float:
        if self.first is None or self.last is None:
            return 0.0
        return (self.last - self.first).total_seconds() / 60

    @property
    def week(self) -> str | None:
        """The week it started: its first activity, else when it was created."""
        start = self.first.date() if self.first else self.created
        return _iso_week(start) if start else None


@dataclass(frozen=True)
class Context:
    exclude_workshop: bool
    fields: dict[str, _Field]
    events: _Events
    sessions: dict[str, _Session]
    exclude_team: bool = False
    abandoned_below: int = ABANDONED_BELOW_RENDERS


# ---------------------------------------------------------------------------
# Reading the database
# ---------------------------------------------------------------------------

# view name -> (table, the columns it exposes)
_VIEWS = {
    "s": (
        "sessions",
        ("id", "consent_given", "is_workshop", "is_team", "entry_path", "created_at"),
    ),
    "r": (
        "render_stats",
        (
            "session_id",
            # Which face is shown. Only the Exploration section reads it (#327):
            # the paper's charts are about moving between faces, though which
            # face is "front" depends on how the model sits in its file.
            "view",
            "render_mode",
            "depth",
            "zoom",
            "layout_mode",
            "input_source",
            "created_at",
        ),
    ),
    "e": ("page_events", ("session_id", "event_type", "event_data", "created_at")),
    "u": (
        "uploaded_models",
        (
            "session_id",
            "file_size",
            "uploaded_at",
            "deleted_at",
            # How complex the model is (#326), measured when it first loaded.
            "face_count",
            "vertex_count",
            "extent_x",
            "extent_y",
            "extent_z",
            "body_count",
            "is_watertight",
            "surface_area",
            "volume",
            "simplified",
            "measured_at",
            # Whether the same file was uploaded before, by anyone and by this
            # session. Worked out from the file's hash inside the database
            # (_UPLOAD_REPEATS); the hash itself is in no view.
            "repeat_upload",
            "repeat_in_session",
        ),
    ),
}

# uploaded_models with its repeat flags. Only earlier uploads that the report
# itself counts are compared against, so a file the team uploaded first does
# not make a visitor's copy a repeat when team sessions are left out.
_UPLOAD_REPEATS = """
CREATE TEMP VIEW upl AS SELECT m.*,
  EXISTS (SELECT 1 FROM main.uploaded_models p
          WHERE p.sha256 = m.sha256 AND p.id < m.id
            AND COALESCE(p.session_id, '') NOT IN (SELECT id FROM w)) AS repeat_upload,
  EXISTS (SELECT 1 FROM main.uploaded_models p
          WHERE p.sha256 = m.sha256 AND p.id < m.id
            AND p.session_id = m.session_id) AS repeat_in_session
FROM main.uploaded_models m
"""

# Every render and every event, as (session_id, created_at).
_ACTIVITY = "SELECT session_id, created_at FROM r UNION ALL SELECT session_id, created_at FROM e"


def _create_views(
    conn: sqlite3.Connection, exclude_workshop: bool, exclude_team: bool = False
) -> None:
    present = {
        table: {row[1] for row in conn.execute(f"PRAGMA main.table_info({table})")}
        for table, _ in _VIEWS.values()
    }
    # w: every session left out of the report. Each view below drops their rows.
    excluded = []
    if exclude_workshop and "is_workshop" in present["sessions"]:
        excluded.append("is_workshop = 1")
    if exclude_team and "is_team" in present["sessions"]:
        excluded.append("is_team = 1")
    if excluded:
        left_out = f"SELECT id FROM main.sessions WHERE ({' OR '.join(excluded)}) AND id IS NOT NULL"
    else:
        left_out = "SELECT NULL AS id WHERE 0"
    conn.execute(f"CREATE TEMP VIEW w AS {left_out}")
    sources = {table: f"main.{table}" for table, _ in _VIEWS.values()}
    if {"id", "sha256"} <= present["uploaded_models"]:
        conn.execute(_UPLOAD_REPEATS)
        sources["uploaded_models"] = "upl"
        present["uploaded_models"] = {
            row[1] for row in conn.execute("PRAGMA temp.table_info(upl)")
        }
    for view, (table, columns) in _VIEWS.items():
        found = present[table]
        if not found:
            nulls = ", ".join(f"NULL AS {column}" for column in columns)
            conn.execute(f"CREATE TEMP VIEW {view} AS SELECT {nulls} WHERE 0")
            continue
        select = ", ".join(
            column if column in found else f"NULL AS {column}" for column in columns
        )
        key = "id" if view == "s" else "session_id"
        conn.execute(
            f"CREATE TEMP VIEW {view} AS SELECT {select} FROM {sources[table]}"
            f" WHERE COALESCE({key}, '') NOT IN (SELECT id FROM w)"
        )


def _read_events(
    conn: sqlite3.Connection, fields: dict[str, _Field], builtin_names: frozenset[str]
) -> _Events:
    events = _Events(fields, builtin_names)
    marks = ", ".join("?" * len(EVENT_TYPES))
    for session_id, event_type, blob in conn.execute(
        f"SELECT session_id, event_type, event_data FROM e WHERE event_type IN ({marks})",
        EVENT_TYPES,
    ):
        try:
            data = json.loads(blob) if blob else {}
        except (TypeError, ValueError, RecursionError):
            data = None
        if isinstance(data, dict):
            if event_type == "tutorial" and session_id is not None:
                events.tutorial.add(session_id)
            events.add(session_id, event_type, data)
        else:
            events.malformed += 1
    return events


def _read_sessions(
    conn: sqlite3.Connection, abandoned_below: int = ABANDONED_BELOW_RENDERS
) -> dict[str, _Session]:
    sessions: defaultdict[str, _Session] = defaultdict(
        lambda: _Session(abandoned_below=abandoned_below)
    )
    for session_id, created, path in conn.execute(
        "SELECT id, created_at, entry_path FROM s WHERE id IS NOT NULL"
    ):
        sessions[session_id].created = _date(created)
        sessions[session_id].entry_path = path
    for session_id, at, kind in conn.execute(
        "SELECT session_id, created_at, 'r' FROM r WHERE session_id IS NOT NULL"
        " UNION ALL SELECT session_id, created_at, 'e' FROM e WHERE session_id IS NOT NULL"
    ):
        sessions[session_id].saw(kind, _datetime(at))
    return dict(sessions)


@contextmanager
def _open(
    path: Path, exclude_workshop: bool, exclude_team: bool = False
) -> Iterator[sqlite3.Connection]:
    """A read-only connection to usage.db with the four views made."""
    conn = sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)
    try:
        _create_views(conn, exclude_workshop, exclude_team)
        yield conn
    finally:
        conn.close()


def build_report(
    db_path: str | Path,
    *,
    exclude_workshop: bool = False,
    exclude_team: bool = False,
    abandoned_below: int = ABANDONED_BELOW_RENDERS,
    builtin_names: Iterable[str] = (),
) -> Report:
    """Read usage.db at ``db_path`` without writing to it, and summarise it."""
    generated_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    path = Path(db_path)
    if not path.is_file():
        return Report(
            generated_at,
            exclude_workshop,
            (
                Section(
                    "Overview",
                    "No usage has been recorded: there is no usage database yet.",
                ),
            ),
            exclude_team,
            abandoned_below,
        )
    try:
        with _open(path, exclude_workshop, exclude_team) as conn:
            fields = _fields()
            events = _read_events(conn, fields, frozenset(builtin_names))
            ctx = Context(
                exclude_workshop,
                fields,
                events,
                _read_sessions(conn, abandoned_below),
                exclude_team,
                abandoned_below,
            )
            sections = tuple(builder(conn, ctx) for builder in SECTIONS)
    except sqlite3.Error as error:
        # A corrupt file, or a WAL database whose -shm a read-only connection
        # cannot create.
        logger.warning("The usage report could not read %s: %s", path, error)
        sections = (
            Section(
                "Overview",
                f"The usage database could not be read ({type(error).__name__}).",
            ),
        )
    return Report(
        generated_at, exclude_workshop, sections, exclude_team, abandoned_below
    )


def report_to_json(report: Report) -> dict[str, Any]:
    return asdict(report)


# ---------------------------------------------------------------------------
# Small helpers the sections share
# ---------------------------------------------------------------------------


def _scalar(conn: sqlite3.Connection, sql: str) -> Any:
    return conn.execute(sql).fetchone()[0]


def _pct(part: float, whole: float) -> str:
    return f"{part / whole:.0%}" if whole else "0%"


def _relabel(counts: Counter, label: Callable[[Any], Any]) -> Counter:
    """``counts`` under new labels, adding up keys that get the same one."""
    relabelled: Counter = Counter()
    for key, count in counts.items():
        relabelled[label(key)] += count
    return relabelled


def _merge(
    groups: Mapping[Any, list[float]], label: Callable[[Any], Any]
) -> dict[Any, list[float]]:
    """``_relabel`` for groups of values rather than counts."""
    merged: dict[Any, list[float]] = defaultdict(list)
    for key, values in groups.items():
        merged[label(key)].extend(values)
    return merged


def _rank(item: tuple[Any, float]) -> tuple[bool, float, str]:
    """Sort key for (label, size): largest first, Other last."""
    return (item[0] == _OTHER, -item[1], str(item[0]))


def _top(totals: Counter, limit: int) -> Callable[[Any], Any]:
    """A label mapper keeping the ``limit`` largest and turning the rest into Other."""
    named = (item for item in totals.items() if item[0] != _OTHER)
    largest = sorted(named, key=lambda item: (-item[1], str(item[0])))
    keep = {label for label, _ in largest[:limit]}
    return lambda label: label if label in keep else _OTHER


def _ranked(counts: Counter, limit: int = 10) -> tuple[tuple[Value, ...], ...]:
    """Largest first, the first ``limit`` of them, the rest summed as Other."""
    return tuple(sorted(_relabel(counts, _top(counts, limit)).items(), key=_rank))


def _lead(rows: tuple[tuple[Value, ...], ...], phrase: str, unit: str) -> str:
    """'Filled is the most used render mode: 412 of 600 renders (69%).'"""
    total = sum(row[1] for row in rows)
    label, count = rows[0][0], rows[0][1]
    return f"{label} is {phrase}: {count:,} of {total:,} {unit} ({_pct(count, total)})."


def _hbar(title: str, counts: Counter, phrase: str, unit: str, empty: str) -> Chart:
    rows = _ranked(counts)
    caption = _lead(rows, phrase, unit) if rows else empty
    return Chart(title, caption, "hbar", rows, unit.capitalize())


def _date(text: Any) -> date | None:
    try:
        return date.fromisoformat(str(text)[:10])
    except ValueError:
        return None


def _datetime(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text)[:19])
    except ValueError:
        return None


def _iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def _days(first: date, last: date) -> Iterable[date]:
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def _bucket(value: float, buckets: tuple[tuple[str, float, float], ...]) -> str:
    return next(
        (label for label, low, high in buckets if low <= value < high), buckets[-1][0]
    )


def _bucket_rows(
    values: Iterable[float], buckets: tuple[tuple[str, float, float], ...]
) -> tuple:
    counts = Counter(
        _bucket(value, buckets) for value in values if math.isfinite(value)
    )
    return tuple((label, counts[label]) for label, _, _ in buckets)


def _top_bucket_caption(rows: tuple, unit: str, suffix: str = "") -> str:
    """'The most common is 2-5 renders: 30 of 60 active sessions (50%).'"""
    total = sum(row[1] for row in rows)
    label, count = max(rows, key=lambda row: row[1])
    return f"The most common is {label}{suffix}: {count:,} of {total:,} {unit} ({_pct(count, total)})."


# ---------------------------------------------------------------------------
# Sections, in the order the report shows them
# ---------------------------------------------------------------------------


def overview(conn: sqlite3.Connection, ctx: Context) -> Section:
    sessions = _scalar(conn, "SELECT COUNT(*) FROM s")
    consented = _scalar(conn, "SELECT COUNT(*) FROM s WHERE consent_given = 1")
    workshop: Value = (
        "excluded"
        if ctx.exclude_workshop
        else _scalar(conn, "SELECT COUNT(*) FROM s WHERE is_workshop = 1")
    )
    team: Value = (
        "excluded"
        if ctx.exclude_team
        else _scalar(conn, "SELECT COUNT(*) FROM s WHERE is_team = 1")
    )
    active = _scalar(conn, f"SELECT COUNT(DISTINCT session_id) FROM ({_ACTIVITY})")
    renders = _scalar(conn, "SELECT COUNT(*) FROM r")
    events = _scalar(conn, "SELECT COUNT(*) FROM e")
    live = _scalar(conn, "SELECT COUNT(*) FROM u WHERE deleted_at IS NULL")
    deleted = _scalar(conn, "SELECT COUNT(*) FROM u WHERE deleted_at IS NOT NULL")
    first, last, days = conn.execute(
        f"SELECT MIN(created_at), MAX(created_at), COUNT(DISTINCT substr(created_at, 1, 10)) FROM ({_ACTIVITY})"
    ).fetchone()
    tiles = (
        ("Sessions", sessions),
        ("Sessions with analytics consent", consented),
        ("Workshop sessions", workshop),
        ("Team sessions", team),
        ("Active sessions", active),
        ("Renders", renders),
        ("Interaction events", events),
        ("Uploads kept", live),
        ("Uploads deleted", deleted),
        ("First activity", str(first)[:10] if first else "none"),
        ("Last activity", str(last)[:10] if last else "none"),
        ("Days with activity", days),
    )
    if not (sessions or renders or events):
        summary = "No usage has been recorded yet."
    else:
        summary = (
            f"{sessions:,} sessions, {active:,} of them active (at least one render or event),"
            f" with {renders:,} renders and {events:,} interaction events."
        )
    if ctx.exclude_workshop:
        summary += " Workshop sessions are excluded."
    if ctx.exclude_team:
        summary += " Team sessions are excluded."
    return Section("Overview", summary, (), tiles)


def _median(values: list[float]) -> Value:
    return round(statistics.median(values), 1) if values else "none"


def weekly_use(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Weekly use"
    sessions = ctx.sessions.values()
    days = {day for session in sessions for day in session.dates} | {
        session.created for session in sessions if session.created
    }
    if not days:
        return Section(title, "No activity recorded.")

    real = [session for session in sessions if session.active and not session.abandoned]
    abandoned = [session for session in sessions if session.abandoned]
    new = Counter(_iso_week(s.created) for s in sessions if s.created)
    gave_up = Counter(session.week for session in abandoned)
    active: Counter = Counter()
    counts: Counter = Counter()
    started: defaultdict[str, list[_Session]] = defaultdict(list)
    for session in real:
        counts.update(session.weekly)
        active.update({week for week, _ in session.weekly})
        started[session.week].append(session)

    weeks = dict.fromkeys(_iso_week(day) for day in _days(min(days), max(days)))
    rows = tuple(
        (
            week,
            active[week],
            new[week],
            gave_up[week],
            counts[week, "r"],
            counts[week, "e"],
            _median([session.minutes for session in started[week]]),
            _median([session.renders for session in started[week]]),
        )
        for week in weeks
    )
    busiest = max(rows, key=lambda row: row[1])
    caption = (
        f"The busiest week was {busiest[0]}, with {busiest[1]:,} active sessions in real use."
        if busiest[1]
        else "No session has reached real use yet."
    )
    chart = Chart(
        "Active sessions per week",
        caption,
        "columns",
        rows,
        "Active sessions",
        (
            "ISO week",
            "Active sessions",
            "New sessions",
            "Abandoned sessions",
            "Renders",
            "Interaction events",
            "Median minutes from first to last activity, sessions started that week",
            "Median renders, sessions started that week",
        ),
    )
    tiles = (
        ("Sessions in real use", len(real)),
        ("Abandoned sessions", len(abandoned)),
        ("Median minutes from first to last activity", _median([s.minutes for s in real])),
        ("Median renders per session", _median([s.renders for s in real])),
    )
    summary = (
        f"A session with fewer than {ctx.abandoned_below} renders is abandoned:"
        f" {len(abandoned):,} of {len(ctx.sessions):,} sessions were. Active sessions,"
        " renders, interaction events and the medians count only the rest, the"
        " sessions in real use, so sessions that never got going do not pull them down."
        " A session counts as active in each week it did something. Abandoned"
        " sessions and the medians go by the week a session started. New sessions"
        " counts every session created that week."
    )
    return Section(title, summary, (chart,), tiles)


def entry_paths(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Where sessions start"
    if not ctx.sessions:
        return Section(title, "No sessions recorded.")
    path = ctx.fields["entry_path"]
    counts: defaultdict[str, Counter] = defaultdict(Counter)
    for session in ctx.sessions.values():
        label = path.label(path.saw(session.entry_path, None))
        counts[label]["sessions"] += 1
        counts[label]["abandoned" if session.abandoned else "real"] += 1
    order = {label: index for index, label in enumerate(ENTRY_PATHS)}
    rows = tuple(
        (label, count["sessions"], count["real"], count["abandoned"])
        for label, count in sorted(
            counts.items(), key=lambda item: (order.get(item[0], len(order)), item[0])
        )
    )
    return Section(
        title,
        "The page a session was on when it was created. Sessions from before this"
        " was recorded read (not recorded).",
        (
            Chart(
                "Sessions by the page they started on",
                _lead(tuple(sorted(rows, key=_rank)), "where most sessions started", "sessions"),
                "hbar",
                rows,
                "Sessions",
                ("Page", "Sessions", "In real use", "Abandoned"),
            ),
        ),
    )


_RENDER_BUCKETS = (
    ("0", 0, 1),
    ("1", 1, 2),
    ("2-5", 2, 6),
    ("6-20", 6, 21),
    ("21-100", 21, 101),
    ("101+", 101, math.inf),
)
_MINUTE_BUCKETS = (
    ("under 1 min", 0, 1),
    ("1-5 min", 1, 5),
    ("5-15 min", 5, 15),
    ("15-60 min", 15, 60),
    ("60+ min", 60, math.inf),
)


def engagement(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Engagement"
    active = [session for session in ctx.sessions.values() if session.active]
    if not active:
        return Section(title, "No active sessions recorded.")

    returning = sum(1 for session in active if len(session.dates) >= 2)
    render_rows = _bucket_rows([s.renders for s in active], _RENDER_BUCKETS)
    minute_rows = _bucket_rows([s.minutes for s in active], _MINUTE_BUCKETS)
    tiles = (
        ("Active sessions", len(active)),
        ("Returning sessions", returning),
    )
    charts = (
        Chart(
            "Renders per active session",
            _top_bucket_caption(render_rows, "active sessions", " renders"),
            "columns",
            render_rows,
            "Sessions",
            ("Renders", "Sessions"),
        ),
        Chart(
            "Time from first to last activity",
            _top_bucket_caption(minute_rows, "active sessions"),
            "columns",
            minute_rows,
            "Sessions",
            ("Time from first to last activity", "Sessions"),
        ),
    )
    summary = (
        f"Every active session, abandoned ones included, so the threshold of"
        f" {ctx.abandoned_below} renders can be checked against the first chart."
        f" A session is active once it has a render or an event. {returning:,} of {len(active):,}"
        f" ({_pct(returning, len(active))}) were active on two or more days."
    )
    return Section(title, summary, charts, tiles)


_RENDER_CHOICES = (
    ("render_mode", "Render mode"),
    ("layout_mode", "Layout"),
    ("input_source", "Input source"),
)
_HISTOGRAM_BINS = 10


def _edge_labels(edges: list[float]) -> list[str]:
    """Three significant digits, or as many more as tell neighbouring edges apart."""
    for digits in range(3, 18):
        labels = [f"{edge:.{digits}g}" for edge in edges]
        if all(left != right for left, right in itertools.pairwise(labels)):
            break
    return labels


def _histogram(conn: sqlite3.Connection, column: str, title: str) -> Chart:
    # SQLite keeps an infinity as a real and a NaN as NULL.
    finite = f"typeof({column}) IN ('integer', 'real') AND abs({column}) <= ?"
    low, high, left_out = conn.execute(
        f"SELECT MIN(CASE WHEN {finite} THEN {column} END),"
        f" MAX(CASE WHEN {finite} THEN {column} END),"
        f" COUNT(*) FILTER (WHERE typeof({column}) = 'real' AND NOT abs({column}) <= ?) FROM r",
        (sys.float_info.max,) * 3,
    ).fetchone()
    note = (
        f" {left_out:,} {'render' if left_out == 1 else 'renders'} with a {title.lower()}"
        " that is not a finite number left out."
        if left_out
        else ""
    )
    if low is None:
        return Chart(
            title, f"No {title.lower()} recorded.{note}", "columns", (), "Renders"
        )
    bins = 1 if high == low else _HISTOGRAM_BINS
    # Each end divided first, so the full range of a double cannot overflow.
    width = high / bins - low / bins or 1.0
    counts = Counter()
    for index, count in conn.execute(
        f"SELECT CAST({column} / ? - ? / ? AS INTEGER), COUNT(*) FROM r WHERE {finite} GROUP BY 1",
        (width, low, width, sys.float_info.max),
    ):
        counts[min(max(int(index), 0), bins - 1)] += count

    if bins == 1:
        rows = ((f"{low:.3g}", counts[0]),)
    else:
        edges = _edge_labels(
            [low * (1 - i / bins) + high * (i / bins) for i in range(bins + 1)]
        )
        rows = tuple((f"{edges[i]} to {edges[i + 1]}", counts[i]) for i in range(bins))
    top = max(rows, key=lambda row: row[1])
    total = sum(counts.values())
    caption = (
        f"Most renders were at {title.lower()} {top[0]}: {top[1]:,} of {total:,}"
        f" ({_pct(top[1], total)}).{note}"
    )
    return Chart(
        title, caption, "columns", rows, "Renders", (f"{title} range", "Renders")
    )


def rendering_choices(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Rendering choices"
    total = _scalar(conn, "SELECT COUNT(*) FROM r")
    if not total:
        return Section(title, "No renders recorded.")
    charts = []
    for column, name in _RENDER_CHOICES:
        values = ctx.fields[column]
        counts = Counter()
        for value, session_id, count in conn.execute(
            f"SELECT {column}, session_id, COUNT(*) FROM r GROUP BY 1, 2"
        ):
            counts[values.saw(value, session_id)] += count
        charts.append(
            _hbar(
                name,
                _relabel(counts, values.label),
                f"the most used {name.lower()}",
                "renders",
                "",
            )
        )
    charts.append(_histogram(conn, "depth", "Depth"))
    charts.append(_histogram(conn, "zoom", "Zoom"))
    return Section(title, f"What the {total:,} renders asked for.", tuple(charts))


_DEVICE_ROWS = 10
_STATUS_COLUMNS = 6
_DWELL_ROWS = 15


def interaction(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Interaction"
    total = _scalar(conn, "SELECT COUNT(*) FROM e")
    if not total:
        return Section(title, "No interaction events recorded.")
    events, fields = ctx.events, ctx.fields

    types = Counter()
    for event_type, count in conn.execute(
        "SELECT event_type, COUNT(*) FROM e GROUP BY 1"
    ):
        types[fields["event_type"].saw(event_type, None)] += count

    key = fields["key"].label

    def shortcut(pressed: tuple[tuple[str, ...], str]) -> str:
        held, name = pressed[0], key(pressed[1])
        return name if name == _OTHER else "+".join((*held, name))

    dwell = _merge(events.dwell, fields["section_label"].label)
    dwell = _merge(
        dwell,
        _top(
            Counter({label: sum(values) for label, values in dwell.items()}),
            _DWELL_ROWS,
        ),
    )
    dwell_rows = tuple(
        sorted(
            (
                (
                    label,
                    round(sum(seconds) / 60, 1),
                    len(seconds),
                    round(statistics.median(seconds), 1),
                )
                for label, seconds in dwell.items()
            ),
            key=_rank,
        )
    )
    if dwell_rows:
        total_minutes = sum(row[1] for row in dwell_rows)
        top = dwell_rows[0]
        dwell_caption = (
            f"Most time was spent in {top[0]}: {top[1]:,} of {total_minutes:,.1f} minutes"
            f" ({_pct(top[1], total_minutes)})."
        )
    else:
        dwell_caption = "No section dwell times recorded."

    device, status = fields["device_type"].label, fields["status"].label
    pairs = _relabel(events.devices, lambda pair: (device(pair[0]), status(pair[1])))
    row_of = _top(_relabel(pairs, itemgetter(0)), _DEVICE_ROWS)
    column_of = _top(_relabel(pairs, itemgetter(1)), _STATUS_COLUMNS)
    pairs = _relabel(pairs, lambda pair: (row_of(pair[0]), column_of(pair[1])))
    statuses = [
        label for label, _ in sorted(_relabel(pairs, itemgetter(1)).items(), key=_rank)
    ]
    device_rows = tuple(
        (label, *(pairs[label, column] for column in statuses))
        for label, _ in sorted(_relabel(pairs, itemgetter(0)).items(), key=_rank)
    )
    if device_rows:
        (top_device, top_status), count = max(pairs.items(), key=itemgetter(1))
        device_caption = (
            f"{sum(pairs.values()):,} device events. The most frequent is"
            f" {top_device} with status {top_status}: {count:,}."
        )
    else:
        device_caption = "No device connections recorded."

    charts = (
        _hbar(
            "Event types",
            _relabel(types, fields["event_type"].label),
            "the most frequent event type",
            "events",
            "",
        ),
        _hbar(
            "Keyboard shortcuts",
            _relabel(events.shortcuts, shortcut),
            "the most used shortcut",
            "shortcut presses",
            "No keyboard shortcuts recorded.",
        ),
        Chart(
            "Time in each section",
            dwell_caption,
            "hbar",
            dwell_rows,
            "Total minutes",
            ("Section", "Total minutes", "Visits", "Median seconds"),
        ),
        Chart(
            "Device connections",
            device_caption,
            "table",
            device_rows,
            "Events",
            ("Device", *statuses),
        ),
        _hbar(
            "Exports",
            _relabel(events.exports, fields["format"].label),
            "the most exported format",
            "exports",
            "No exports recorded.",
        ),
        _hbar(
            "Models selected",
            events.models,
            "the most selected model",
            "selections",
            "No model selections recorded.",
        ),
    )
    summary = f"{total:,} interaction events sent by the viewer."
    if events.dwell_dropped:
        summary += f" {events.dwell_dropped:,} section dwell times under 0 or over 6 hours, or not a number, were left out as noise."
    if events.malformed:
        summary += f" {events.malformed:,} events had event data that was not a JSON object, and count only by type."
    tiles = (
        ("Interaction events", total),
        ("Malformed event data", events.malformed),
    )
    return Section(title, summary, charts, tiles)


def tutorial_funnel(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Tutorial funnel"
    events, fields = ctx.events, ctx.fields
    # Any tutorial event, not "loaded": the tutorial sends that only when it
    # starts by itself, not when it is started from its menu.
    entered = len(events.tutorial)
    if not entered:
        return Section(title, "No tutorial activity recorded.")

    action = fields["action"].label
    steps: dict[str, set[str]] = defaultdict(set)
    for key, sessions in events.actions.items():
        steps[action(key)] |= sessions
    completed, finished_one = len(steps["completed"]), len(steps["lesson_completed"])
    funnel = (
        ("Entered the tutorial", entered),
        ("Completed a lesson", finished_one),
        ("Completed the tutorial", completed),
    )

    lesson = fields["lesson"]
    lessons: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for (key, step), sessions in events.lessons.items():
        lessons[lesson.label(key)][step] |= sessions
    position = {name: index for index, name in enumerate(lesson.vocabulary or {})}
    lesson_rows = tuple(
        (
            name,
            len(actions["lesson_completed"]),
            len(actions["lesson_skipped"]),
            len(actions["exited"]),
        )
        for name, actions in sorted(
            lessons.items(),
            key=lambda item: (position.get(item[0], len(position)), item[0]),
        )
    )
    skipped = max(lesson_rows, key=lambda row: row[2], default=None)
    if not lesson_rows:
        lesson_caption = "No lesson was completed, skipped or exited."
    elif skipped and skipped[2]:
        lesson_caption = f"The most skipped lesson is {skipped[0]}, skipped in {skipped[2]:,} sessions."
    else:
        lesson_caption = "No lesson was skipped."
    charts = (
        Chart(
            "Tutorial progress",
            f"{completed:,} of {entered:,} sessions that entered the tutorial completed it ({_pct(completed, entered)}).",
            "columns",
            funnel,
            "Sessions",
            ("Step", "Sessions"),
        ),
        Chart(
            "Lessons",
            lesson_caption,
            "table",
            lesson_rows,
            "Sessions",
            ("Lesson", "Completed", "Skipped", "Exited here"),
        ),
    )
    tiles = (
        ("Sessions that entered the tutorial", entered),
        ("Sessions that completed the tutorial", completed),
        ("Completion rate", _pct(completed, entered)),
    )
    return Section(
        title,
        "Sessions, not events: a session that repeats a step counts once. A session"
        " entered the tutorial if it sent any tutorial event.",
        charts,
        tiles,
    )


_SIZE_BUCKETS = (
    ("under 100 KB", 0, 100_000),
    ("100 KB to 1 MB", 100_000, 1_000_000),
    ("1 to 10 MB", 1_000_000, 10_000_000),
    ("10 MB or more", 10_000_000, math.inf),
)


# ---------------------------------------------------------------------------
# Exploration: the paper's per-session charts (#327)
#
# Each mirrors a figure in research-scripts/scripts/make_figures.py, reckoned the
# way study_data.py reckons it, from what usage.db records rather than from a
# study export. Time is active time: the gap between one action and the next
# counts for at most IDLE_CAP_S, so a tab left open overnight is not hours of
# looking (study_data.renders). A depth move is a change of depth on the same
# face, because changing face lands depth back in the middle on its own
# (study_data.depth_moves). Sessions are numbered by how active they were, most
# active first, and a session id is never shown.
# ---------------------------------------------------------------------------

IDLE_CAP_S = 120
# Long enough to show a pattern, or for the strategy chart to split in two.
MIN_ACTIVE_MINUTES = 2.0
MIN_STRATEGY_MINUTES = 4.0
TIMELINE_SESSIONS = 3
ROTATION_KEYS = frozenset({"i", "k", "j", "l", "u", "o"})
FACES = ("x+", "x-", "y+", "y-", "z+", "z-")
FACE_LABEL = {
    "x+": "X+",
    "x-": "X\u2212",
    "y+": "Y+",
    "y-": "Y\u2212",
    "z+": "Z+",
    "z-": "Z\u2212",
}
MODE_ORDER = ("Cut", "Outline", "X-ray", "Filled")


@dataclass
class _ExploredSession:
    label: str = ""
    active_s: float = 0.0
    # (active seconds, face or None, depth 0..100 or None, mode label or None)
    renders: list = field(default_factory=list)
    rotations: list = field(default_factory=list)  # active seconds of each press


def _exploration_sessions(conn: sqlite3.Connection) -> list[_ExploredSession]:
    """Every session's renders and rotation keypresses on its active clock,
    most active first, numbered in that order."""
    actions: dict[str, list] = defaultdict(list)
    for session_id, created, view, mode, depth in conn.execute(
        "SELECT session_id, created_at, view, render_mode, depth FROM r WHERE session_id IS NOT NULL"
    ):
        at = _datetime(created)
        if at is None:
            continue
        face = (
            view.casefold()
            if isinstance(view, str) and view.casefold() in FACES
            else None
        )
        wire = RENDERER_MODES.get(mode.casefold()) if isinstance(mode, str) else None
        level = (
            depth if isinstance(depth, (int, float)) and math.isfinite(depth) else None
        )
        actions[session_id].append((at, 0, (face, level, _MODE_LABELS.get(wire))))
    for session_id, created, blob in conn.execute(
        "SELECT session_id, created_at, event_data FROM e"
        " WHERE event_type = 'keyboard_shortcut' AND session_id IS NOT NULL"
    ):
        at = _datetime(created)
        try:
            data = json.loads(blob) if blob else {}
        except (TypeError, ValueError, RecursionError):
            continue
        key = data.get("key") if isinstance(data, dict) else None
        if at is not None and isinstance(key, str) and key.casefold() in ROTATION_KEYS:
            actions[session_id].append((at, 1, None))
    sessions = []
    for items in actions.values():
        items.sort(key=lambda item: (item[0], item[1]))
        session, clock, previous = _ExploredSession(), 0.0, None
        for at, kind, payload in items:
            if previous is not None:
                clock += min(max((at - previous).total_seconds(), 0.0), IDLE_CAP_S)
            previous = at
            if kind == 0:
                session.renders.append((clock, *payload))
            else:
                session.rotations.append(clock)
        session.active_s = clock
        if session.renders:
            sessions.append(session)
    sessions.sort(key=lambda session: -session.active_s)
    for rank, session in enumerate(sessions, 1):
        session.label = f"Session {rank}"
    return sessions


def _depth_moves(session: _ExploredSession) -> list[int]:
    """The index of each render that moved depth on the face already shown."""
    renders = session.renders
    return [
        index
        for index in range(1, len(renders))
        if renders[index][1] == renders[index - 1][1]
        and None not in (renders[index][2], renders[index - 1][2])
        and renders[index][2] != renders[index - 1][2]
    ]


def _depth_move_times(session: _ExploredSession) -> list[float]:
    return [session.renders[index][0] for index in _depth_moves(session)]


def _timeline_chart(session: _ExploredSession) -> Chart:
    renders, end = session.renders, session.active_s
    moves = set(_depth_moves(session))
    visits = []
    for index, (at, face, _, mode) in enumerate(renders):
        if index == 0 or face != renders[index - 1][1]:
            visits.append([at, face, [], 0])
        visit = visits[-1]
        if mode and mode not in visit[2]:
            visit[2].append(mode)
        if index in moves:
            visit[3] += 1
    rows = tuple(
        (
            f"{start / 60:.1f} to {(visits[i + 1][0] if i + 1 < len(visits) else end) / 60:.1f}",
            FACE_LABEL.get(face, _NOT_RECORDED),
            ", ".join(modes) or _NOT_RECORDED,
            depth_moves,
        )
        for i, (start, face, modes, depth_moves) in enumerate(visits)
    )
    faces_seen = len({face for _, face, _, _ in visits if face})
    return Chart(
        f"{session.label}: face, depth and render mode over time",
        (
            f"{end / 60:.1f} active minutes, {len(visits):,} stays on a face across"
            f" {faces_seen} of the 6 faces, and {len(moves):,} depth moves."
        ),
        "timeline",
        rows,
        "Depth moves",
        ("Active minutes", "Face", "Render modes", "Depth moves"),
        {
            "end": end / 60,
            "points": [
                [
                    at / 60,
                    FACES.index(face) if face else None,
                    None if depth is None else round(depth, 1),
                    mode,
                ]
                for at, face, depth, mode in renders
            ],
        },
    )


def _rates(session: _ExploredSession) -> tuple[float, float, float, float]:
    half = session.active_s / 2
    moves = _depth_move_times(session)
    per_minute = 60 / half

    def rate(times: list[float], first: bool) -> float:
        return round(sum(1 for t in times if (t < half) == first) * per_minute, 1)

    return (
        rate(session.rotations, True),
        rate(moves, True),
        rate(session.rotations, False),
        rate(moves, False),
    )


def _strategy_chart(sessions: list[_ExploredSession]) -> Chart:
    long_enough = [s for s in sessions if s.active_s >= MIN_STRATEGY_MINUTES * 60]
    any_rotations = any(s.rotations for s in long_enough)
    rows = tuple((s.label, *_rates(s)) for s in long_enough) if any_rotations else ()
    if not long_enough:
        caption = (
            f"No session has been active for {MIN_STRATEGY_MINUTES:g} minutes yet."
        )
    elif not any_rotations:
        caption = (
            "No rotation keypresses are recorded yet. The viewer has sent pitch, yaw"
            " and roll keys only since #327, so sessions before it cannot be placed."
        )
    else:
        shifted = sum(1 for row in rows if row[4] - row[2] > row[3] - row[1])
        caption = (
            f"Each arrow runs from a session's first half to its second half."
            f" {shifted:,} of {len(rows):,} sessions moved toward depth relative to rotation."
            " Above the diagonal, depth moves outnumber turns."
        )
    return Chart(
        "Strategy: depth moves against turns, per minute",
        caption,
        "scatter",
        rows,
        "Per active minute",
        (
            "Session",
            "Turns, first half",
            "Depth moves, first half",
            "Turns, second half",
            "Depth moves, second half",
        ),
    )


def _face_time_chart(sessions: list[_ExploredSession]) -> Chart:
    long_enough = [s for s in sessions if s.active_s >= MIN_ACTIVE_MINUTES * 60]
    seconds: dict[str, list[float]] = {face: [] for face in FACES}
    for session in long_enough:
        spent = Counter()
        for (at, face, _, _), (after, *_rest) in itertools.pairwise(session.renders):
            if face:
                spent[face] += after - at
        for face in FACES:
            seconds[face].append(round(spent[face], 1))
    rows = []
    for face in FACES:
        values = sorted(seconds[face])
        if not values:
            continue
        q1, median, q3 = (
            statistics.quantiles(values, n=4, method="inclusive")
            if len(values) > 1
            else values * 3
        )
        rows.append(
            (
                FACE_LABEL[face],
                round(median, 1),
                round(q1, 1),
                round(q3, 1),
                values[-1],
                len(values),
            )
        )
    busiest = max(rows, key=lambda row: row[1]) if rows else None
    return Chart(
        "Time on each face",
        (
            f"Across {len(long_enough):,} sessions active for at least {MIN_ACTIVE_MINUTES:g} minutes,"
            f" the face with the longest typical stay is {busiest[0]}, at a median of {busiest[1]:,.0f} seconds."
            " Each dot is one session; the box spans the middle half, the line marks the median."
            if busiest
            else f"No session has been active for {MIN_ACTIVE_MINUTES:g} minutes yet."
        ),
        "box",
        tuple(rows),
        "Seconds",
        (
            "Face",
            "Median seconds",
            "Lower quartile",
            "Upper quartile",
            "Most",
            "Sessions",
        ),
        {FACE_LABEL[face]: seconds[face] for face in FACES},
    )


def exploration(conn: sqlite3.Connection, ctx: Context) -> Section:
    sessions = _exploration_sessions(conn)
    if not sessions:
        return Section("Exploration", "No renders recorded from a browser session yet.")
    shown = [s for s in sessions if s.active_s >= MIN_ACTIVE_MINUTES * 60][
        :TIMELINE_SESSIONS
    ]
    charts = (
        *(_timeline_chart(session) for session in shown),
        _strategy_chart(sessions),
        _face_time_chart(sessions),
    )
    active = [s.active_s / 60 for s in sessions]
    summary = (
        f"How sessions move through a model, reckoned as in the paper's figures:"
        f" {len(sessions):,} sessions with renders, a median of"
        f" {statistics.median(active):.1f} active minutes each."
        f" Timelines show the {len(shown)} most active."
    )
    tiles = (
        ("Sessions with renders", len(sessions)),
        ("Median active minutes", round(statistics.median(active), 1)),
        ("Depth moves", sum(len(_depth_move_times(s)) for s in sessions)),
        ("Rotation keypresses", sum(len(s.rotations) for s in sessions)),
    )
    return Section("Exploration", summary, charts, tiles)


_FACE_BUCKETS = (
    ("under 1,000 faces", 0, 1_000),
    ("1,000 to 10,000", 1_000, 10_000),
    # The renderer simplifies anything over MAX_RENDER_FACES (40,000).
    ("10,000 to 40,000", 10_000, 40_001),
    ("40,000 to 200,000", 40_001, 200_000),
    ("200,000 or more", 200_000, math.inf),
)

_PART_BUCKETS = (
    ("1 part", 1, 2),
    ("2 to 5 parts", 2, 6),
    ("6 to 20 parts", 6, 21),
    ("21 or more parts", 21, math.inf),
)


def _same_geometry_as_earlier(measured) -> int:
    """Uploads whose face count matches an earlier upload's and whose sorted
    extents are each within 1% of it, though the file itself differs: a rough
    count of the same model saved again, not proof of it."""
    seen: dict[int, list[tuple[float, ...]]] = defaultdict(list)
    count = 0
    for faces, extents, repeat in measured:
        shape = tuple(sorted(extents))
        earlier = seen[faces]
        if not repeat and any(
            all(
                abs(a - b) <= 0.01 * max(abs(a), abs(b), 1e-12)
                for a, b in zip(shape, other)
            )
            for other in earlier
        ):
            count += 1
        earlier.append(shape)
    return count


def uploads(conn: sqlite3.Connection, ctx: Context) -> Section:
    title = "Uploads"
    rows = conn.execute("SELECT file_size, uploaded_at, deleted_at FROM u").fetchall()
    if not rows:
        return Section(title, "No uploads recorded.")
    deleted = sum(1 for _, _, gone in rows if gone)
    weeks = Counter()
    days = [day for day in (_date(uploaded) for _, uploaded, _ in rows) if day]
    for day in days:
        weeks[_iso_week(day)] += 1
    week_rows = (
        tuple(
            (week, weeks[week])
            for week in dict.fromkeys(_iso_week(d) for d in _days(min(days), max(days)))
        )
        if days
        else ()
    )
    sizes = [
        size for size, _, _ in rows if isinstance(size, (int, float)) and size >= 0
    ]
    size_rows = _bucket_rows(sizes, _SIZE_BUCKETS) if sizes else ()
    busiest = max(week_rows, key=lambda row: row[1]) if week_rows else None
    charts = (
        Chart(
            "Uploads per week",
            (
                f"The busiest week was {busiest[0]}, with {busiest[1]:,} uploads."
                if busiest
                else "No upload dates recorded."
            ),
            "columns",
            week_rows,
            "Uploads",
            ("ISO week", "Uploads"),
        ),
        Chart(
            "Upload size",
            (
                _top_bucket_caption(size_rows, "uploads")
                if size_rows
                else "No upload sizes recorded."
            ),
            "columns",
            size_rows,
            "Uploads",
            ("File size", "Uploads"),
        ),
    )
    total = len(rows)
    repeats, repeats_in_session = conn.execute(
        "SELECT COALESCE(SUM(repeat_upload), 0), COALESCE(SUM(repeat_in_session), 0) FROM u"
    ).fetchone()
    stats = conn.execute(
        "SELECT face_count, body_count, is_watertight, simplified, extent_x, extent_y, extent_z,"
        " repeat_upload FROM u WHERE measured_at IS NOT NULL ORDER BY uploaded_at"
    ).fetchall()
    measured = len(stats)
    faces = [row[0] for row in stats if isinstance(row[0], (int, float))]
    parts = [row[1] for row in stats if isinstance(row[1], (int, float))]
    watertight = sum(1 for row in stats if row[2] == 1)
    simplified = sum(1 for row in stats if row[3] == 1)
    same_geometry = _same_geometry_as_earlier(
        (row[0], (row[4], row[5], row[6]), row[7] == 1)
        for row in stats
        if isinstance(row[0], int)
        and all(isinstance(v, (int, float)) for v in row[4:7])
    )
    face_rows = _bucket_rows(faces, _FACE_BUCKETS) if faces else ()
    part_rows = _bucket_rows(parts, _PART_BUCKETS) if parts else ()
    charts += (
        Chart(
            "Model complexity",
            (
                _top_bucket_caption(face_rows, "measured uploads")
                if face_rows
                else "No upload has been measured yet."
            ),
            "columns",
            face_rows,
            "Uploads",
            ("Triangles in the model as uploaded", "Uploads"),
        ),
        Chart(
            "Separate parts per model",
            (
                _top_bucket_caption(part_rows, "measured uploads")
                if part_rows
                else "No upload has been measured yet."
            ),
            "columns",
            part_rows,
            "Uploads",
            ("Separate parts", "Uploads"),
        ),
    )
    tiles = (
        ("Uploads", total),
        ("Kept", total - deleted),
        ("Deleted", deleted),
        ("Share deleted", _pct(deleted, total)),
        ("Repeats of a file uploaded before", repeats),
        ("Repeats by the same session", repeats_in_session),
        ("Same geometry as an earlier upload, different file", same_geometry),
        ("Measured for complexity", measured),
        (
            "Closed (watertight) models",
            _pct(watertight, measured) if measured else "none measured",
        ),
        (
            "Simplified for display",
            _pct(simplified, measured) if measured else "none measured",
        ),
    )
    summary = (
        f"{total:,} models uploaded, {deleted:,} of them since deleted ({_pct(deleted, total)})."
        f" {repeats:,} ({_pct(repeats, total)}) were a file uploaded before,"
        f" {repeats_in_session:,} of them by the same session."
    )
    return Section(title, summary, charts, tiles)


SECTIONS: tuple[Callable[[sqlite3.Connection, Context], Section], ...] = (
    weekly_use,
    overview,
    entry_paths,
    engagement,
    rendering_choices,
    exploration,
    interaction,
    tutorial_funnel,
    uploads,
)


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------

# How complex each upload is and whether it repeats an earlier one (#326).
_UPLOAD_MEASURES = (
    "face_count",
    "vertex_count",
    "extent_x",
    "extent_y",
    "extent_z",
    "body_count",
    "is_watertight",
    "surface_area",
    "volume",
    "simplified",
    "repeat_upload",
    "repeat_in_session",
)

# file name -> (query on the views, columns, what each column after the
# session holds: "time", "number" or the name of its _Field)
_EXPORTS = {
    "sessions.csv": (
        "SELECT id, created_at, entry_path, consent_given, is_workshop, is_team FROM s ORDER BY created_at, id",
        ("session", "created_at", "entry_path", "consent_given", "is_workshop", "is_team"),
        ("time", "entry_path", "number", "number", "number"),
    ),
    "renders.csv": (
        "SELECT session_id, created_at, render_mode, layout_mode, depth, zoom FROM r ORDER BY created_at",
        ("session", "created_at", "render_mode", "layout_mode", "depth", "zoom"),
        ("time", "render_mode", "layout_mode", "number", "number"),
    ),
    "events.csv": (
        "SELECT session_id, created_at, event_type FROM e ORDER BY created_at",
        ("session", "created_at", "event_type"),
        ("time", "event_type"),
    ),
    "uploads.csv": (
        "SELECT session_id, uploaded_at, deleted_at, file_size, "
        + ", ".join(_UPLOAD_MEASURES)
        + " FROM u ORDER BY uploaded_at",
        ("session", "uploaded_at", "deleted_at", "file_size", *_UPLOAD_MEASURES),
        ("time", "time", "number", *("number",) * len(_UPLOAD_MEASURES)),
    ),
}


def _cell(kind: str, value: Any) -> Value:
    """A finite number or a timestamp the database wrote, else blank."""
    if kind == "time":
        parsed = _datetime(value)
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ") if parsed else ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value if math.isfinite(value) else ""
    return ""


def export_zip(
    db_path: str | Path, *, exclude_workshop: bool = False, exclude_team: bool = False
) -> bytes:
    """The rows of the four views as CSV files in a zip, read without writing.

    Only columns with a fixed list of values are exported, through the same
    ``_Field`` rules as the report, so no cell holds text anyone typed. Each
    session id becomes a number that means something only within this one zip."""
    path = Path(db_path)
    tables: dict[str, list[tuple[Any, ...]]] = {name: [] for name in _EXPORTS}
    fields = _fields()
    if path.is_file():
        with _open(path, exclude_workshop, exclude_team) as conn:
            for name, (sql, _, kinds) in _EXPORTS.items():
                for session_id, *rest in conn.execute(sql):
                    tables[name].append(
                        (
                            session_id,
                            [
                                fields[kind].saw(value, session_id)
                                if kind in fields
                                else _cell(kind, value)
                                for kind, value in zip(kinds, rest, strict=True)
                            ],
                        )
                    )
    keys: dict[str, int] = {}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, (_, columns, kinds) in _EXPORTS.items():
            text = io.StringIO()
            writer = csv.writer(text)
            writer.writerow(columns)
            for session_id, cells in tables[name]:
                key = keys.setdefault(session_id, len(keys) + 1) if session_id else ""
                writer.writerow(
                    [key]
                    + [
                        fields[kind].label(cell) if kind in fields else cell
                        for kind, cell in zip(kinds, cells, strict=True)
                    ]
                )
            archive.writestr(name, text.getvalue())
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1a1a1a;--muted:#4a4a4a;--bar:#1f5fa8;--line:#767676;
--link:#0b57d0;--tile:#f2f4f7;--c1:#6b46c1;--c2:#2f6db3;--c3:#a8641c;--c4:#4f6b12;--c5:#7a4aa8}
@media (prefers-color-scheme:dark){:root{--bg:#121212;--fg:#f0f0f0;--muted:#c8c8c8;--bar:#7fb2ff;
--line:#6a6a6a;--link:#9cc3ff;--tile:#1e2329;--c1:#b49cff;--c2:#7fb2ff;--c3:#f0a95b;--c4:#a9c96b;
--c5:#d0a8f5}}
body{font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg);
margin:0 auto;max-width:62rem;padding:1rem 1.25rem 3rem}
a{color:var(--link)}
a:focus-visible{outline:3px solid var(--link);outline-offset:2px}
.skip{position:absolute;left:-10000px}
.skip:focus{position:static}
.meta,dt{color:var(--muted)}
section{margin-top:2.5rem}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(12rem,1fr));gap:.5rem;margin:1rem 0}
.tiles div{background:var(--tile);padding:.5rem .75rem;border-radius:4px}
dt{font-size:.9rem}
dd{margin:0;font-size:1.4rem;font-weight:600}
figure{margin:0 0 2rem}
figcaption{margin-bottom:.5rem}
svg{display:block;width:100%;max-width:44rem;height:auto;margin-bottom:.75rem}
svg text{fill:var(--fg);font-size:12px}
svg .bar{fill:var(--bar)}
svg .axis{stroke:var(--line)}
a[aria-current]{font-weight:700;text-decoration-thickness:3px}
svg .grid{stroke:var(--line);stroke-opacity:.35}
svg .muted{fill:var(--muted)}
svg .face{fill:none;stroke:var(--c1);stroke-width:2}
svg .depth{fill:none;stroke:var(--c2);stroke-width:2}
svg .m0{fill:var(--c2)} svg .m1{fill:var(--c3)} svg .m2{fill:var(--c4)} svg .m3{fill:var(--c5)}
svg .move{stroke:var(--c1);stroke-width:1.5;fill:none}
svg .start{fill:var(--bg);stroke:var(--c1);stroke-width:1.5}
svg .end{fill:var(--c1)}
svg .box{fill:var(--tile);stroke:var(--line)}
svg .median{stroke:#b3261e;stroke-width:3}
svg .dot{fill:var(--c2);fill-opacity:.75}
svg .diag{stroke:var(--line);stroke-dasharray:4 4}
table{border-collapse:collapse}
caption{text-align:left;font-weight:600;padding-bottom:.25rem}
th,td{border-bottom:1px solid var(--line);padding:.2rem .75rem .2rem 0;text-align:left;vertical-align:top}
td{text-align:right;font-variant-numeric:tabular-nums}
"""


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _number(value: Value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    return f"{value:,}" if isinstance(value, int) else f"{value:,.1f}"


def _svg_hbar(chart: Chart) -> str:
    label_width, bar_width, row_height = 200, 360, 26
    peak = max((row[1] for row in chart.rows), default=0) or 1
    parts = []
    for index, row in enumerate(chart.rows):
        y = index * row_height
        width = bar_width * row[1] / peak
        label = str(row[0]) if len(str(row[0])) <= 28 else str(row[0])[:27] + "…"
        parts.append(
            f'<text x="{label_width - 8}" y="{y + 17}" text-anchor="end">{_esc(label)}</text>'
            f'<rect class="bar" x="{label_width}" y="{y + 4}" width="{width:.1f}" height="{row_height - 8}"/>'
            f'<text x="{label_width + width + 6:.1f}" y="{y + 17}">{_esc(_number(row[1]))}</text>'
        )
    height = len(chart.rows) * row_height
    return (
        f'<svg aria-hidden="true" focusable="false" viewBox="0 0 640 {height}"'
        f' width="640" height="{height}">{"".join(parts)}</svg>'
    )


def _svg_columns(chart: Chart) -> str:
    left, top, plot_height, plot_width = 40, 18, 160, 560
    count = len(chart.rows)
    peak = max((row[1] for row in chart.rows), default=0) or 1
    step = plot_width / count
    # About 7 units per character at 12px, so axis labels never overlap.
    label_width = 7 * max(len(str(row[0])) for row in chart.rows) + 10
    every = math.ceil(label_width / step)
    baseline = top + plot_height
    parts = [
        f'<line class="axis" x1="{left}" y1="{baseline}" x2="{left + plot_width}" y2="{baseline}"/>'
    ]
    for index, row in enumerate(chart.rows):
        x = left + index * step
        height = plot_height * row[1] / peak
        parts.append(
            f'<rect class="bar" x="{x + step * 0.1:.1f}" y="{baseline - height:.1f}"'
            f' width="{step * 0.8:.1f}" height="{height:.1f}"/>'
        )
        if count <= 24:
            parts.append(
                f'<text x="{x + step / 2:.1f}" y="{baseline - height - 4:.1f}"'
                f' text-anchor="middle">{_esc(_number(row[1]))}</text>'
            )
        if index % every == 0:
            parts.append(
                f'<text x="{x + step / 2:.1f}" y="{baseline + 16}" text-anchor="middle">{_esc(row[0])}</text>'
            )
    height = baseline + 24
    return (
        f'<svg aria-hidden="true" focusable="false" viewBox="0 0 640 {height}"'
        f' width="640" height="{height}">{"".join(parts)}</svg>'
    )


def _svg(width: int, height: int, parts: Iterable[str]) -> str:
    return (
        f'<svg aria-hidden="true" focusable="false" viewBox="0 0 {width} {height}"'
        f' width="{width}" height="{height}">{"".join(parts)}</svg>'
    )


def _ticks(peak: float, count: int = 4) -> list[float]:
    """Round-numbered gridlines from zero to at least ``peak``."""
    if peak <= 0:
        return [0, 1]
    rough = peak / count
    magnitude = 10 ** math.floor(math.log10(rough))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= rough)
    return [step * i for i in range(math.ceil(peak / step - 1e-9) + 1)]


def _tick_label(value: float) -> str:
    return f"{value:,.0f}" if value == int(value) else f"{value:,.1f}"


def _svg_timeline(chart: Chart) -> str:
    """Three lanes on one active-time axis, after the paper's timeline figures."""
    left, width = 80, 540
    points = chart.series["points"]
    end = max(chart.series["end"], 1e-9)
    ticks = [minutes for minutes in _ticks(end, 6) if minutes <= end]

    def x(minutes: float) -> float:
        return left + width * minutes / end

    face_top, depth_top, mode_top = 24, 176, 278
    face_y = {i: face_top + 6 + i * 18 for i in range(len(FACES))}
    mode_y = {mode: mode_top + 6 + i * 18 for i, mode in enumerate(MODE_ORDER)}
    bottom = mode_top + 6 + 3 * 18 + 14

    def depth_y(level: float) -> float:
        return depth_top + 70 - level * 0.7

    parts = []
    for minutes in ticks:
        parts.append(
            f'<line class="grid" x1="{x(minutes):.1f}" y1="{face_top - 6}" x2="{x(minutes):.1f}" y2="{bottom}"/>'
        )
        parts.append(
            f'<text x="{x(minutes):.1f}" y="{bottom + 16}" text-anchor="middle">{_tick_label(minutes)}</text>'
        )
    for title, top in (
        ("Face", face_top),
        ("Depth (%)", depth_top),
        ("Render mode", mode_top),
    ):
        parts.append(
            f'<text x="{left}" y="{top - 10}" class="muted">{_esc(title)}</text>'
        )
    for i, face in enumerate(FACES):
        parts.append(
            f'<text x="{left - 6}" y="{face_y[i] + 4}" text-anchor="end">{_esc(FACE_LABEL[face])}</text>'
        )
    for level in (0, 50, 100):
        parts.append(
            f'<line class="grid" x1="{left}" y1="{depth_y(level):.1f}" x2="{left + width}" y2="{depth_y(level):.1f}"/>'
        )
        parts.append(
            f'<text x="{left - 6}" y="{depth_y(level) + 4:.1f}" text-anchor="end">{level}</text>'
        )
    for mode, y in mode_y.items():
        parts.append(
            f'<text x="{left - 6}" y="{y + 4}" text-anchor="end">{_esc(mode)}</text>'
        )
    parts.append(
        f'<line class="axis" x1="{left}" y1="{bottom}" x2="{left + width}" y2="{bottom}"/>'
    )
    parts.append(
        f'<text x="{left + width}" y="{bottom + 32}" text-anchor="end">Active minutes</text>'
    )

    def steps(values) -> str:
        path, last = [], None
        for minutes, y in values:
            if y is None:
                last = None
                continue
            path.append(
                f"M{x(minutes):.1f},{y:.1f}"
                if last is None
                else f"H{x(minutes):.1f}V{y:.1f}"
            )
            last = y
        if last is not None:
            path.append(f"H{x(chart.series['end']):.1f}")
        return "".join(path)

    parts.append(
        f'<path class="face" d="{steps((p[0], None if p[1] is None else face_y[p[1]]) for p in points)}"/>'
    )
    parts.append(
        f'<path class="depth" d="{steps((p[0], None if p[2] is None else depth_y(p[2])) for p in points)}"/>'
    )
    # One bar per run of a mode, so a long stretch of Cut is one shape.
    runs: list[list] = []
    for point in points:
        if runs and runs[-1][0] == point[3]:
            continue
        if runs:
            runs[-1][2] = point[0]
        runs.append([point[3], point[0], None])
    if runs:
        runs[-1][2] = chart.series["end"]
    for mode, start, stop in runs:
        if mode in mode_y:
            parts.append(
                f'<rect class="m{MODE_ORDER.index(mode)}" x="{x(start):.1f}" y="{mode_y[mode] - 6}"'
                f' width="{max(x(stop) - x(start), 1.5):.1f}" height="12"/>'
            )
    return _svg(640, bottom + 40, parts)


def _svg_scatter(chart: Chart) -> str:
    """First half to second half of each session, after the paper's strategy figure."""
    left, top, size = 56, 28, 320
    ticks = _ticks(max((max(row[1:]) for row in chart.rows), default=1), 5)
    peak = ticks[-1]

    def xy(turns: float, depth: float) -> tuple[float, float]:
        return left + size * turns / peak, top + size - size * depth / peak

    parts = [f'<text x="{left}" y="14" class="muted">Depth moves per minute</text>']
    for value in ticks:
        offset = size * value / peak
        parts.append(
            f'<line class="grid" x1="{left + offset:.1f}" y1="{top}" x2="{left + offset:.1f}" y2="{top + size}"/>'
        )
        parts.append(
            f'<line class="grid" x1="{left}" y1="{top + size - offset:.1f}" x2="{left + size}" y2="{top + size - offset:.1f}"/>'
        )
        parts.append(
            f'<text x="{left + offset:.1f}" y="{top + size + 16}" text-anchor="middle">{_tick_label(value)}</text>'
        )
        parts.append(
            f'<text x="{left - 6}" y="{top + size - offset + 4:.1f}" text-anchor="end">{_tick_label(value)}</text>'
        )
    parts += [
        f'<line class="axis" x1="{left}" y1="{top + size}" x2="{left + size}" y2="{top + size}"/>',
        f'<line class="axis" x1="{left}" y1="{top}" x2="{left}" y2="{top + size}"/>',
        f'<line class="diag" x1="{left}" y1="{top + size}" x2="{left + size}" y2="{top}"/>',
        (
            f'<text class="muted" transform="translate({left + size * 0.78:.1f},{top + size * 0.22 - 6:.1f})'
            ' rotate(-45)" text-anchor="middle">equal use</text>'
        ),
        f'<text x="{left + size / 2}" y="{top + size + 36}" text-anchor="middle">Turns per minute</text>',
    ]
    for row in chart.rows:
        x1, y1 = xy(row[1], row[2])
        x2, y2 = xy(row[3], row[4])
        parts.append(
            f'<line class="move" x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}"/>'
        )
        parts.append(f'<circle class="start" cx="{x1:.1f}" cy="{y1:.1f}" r="4"/>')
        parts.append(f'<circle class="end" cx="{x2:.1f}" cy="{y2:.1f}" r="4.5"/>')
    legend_y = top + size + 58
    parts += [
        f'<circle class="start" cx="{left + 6}" cy="{legend_y - 4}" r="4"/>',
        f'<text x="{left + 16}" y="{legend_y}">first half</text>',
        f'<circle class="end" cx="{left + 96}" cy="{legend_y - 4}" r="4.5"/>',
        f'<text x="{left + 106}" y="{legend_y}">second half</text>',
    ]
    return _svg(400, legend_y + 10, parts)


def _svg_box(chart: Chart) -> str:
    """One box and the sessions' dots per face, after the paper's occupancy figure."""
    left, width, row_height = 60, 520, 40
    values = chart.series or {}
    ticks = _ticks(max((v for row in values.values() for v in row), default=1), 5)
    peak = ticks[-1]
    bottom = len(chart.rows) * row_height

    def x(value: float) -> float:
        return left + width * value / peak

    parts = []
    for value in ticks:
        parts.append(
            f'<line class="grid" x1="{x(value):.1f}" y1="0" x2="{x(value):.1f}" y2="{bottom}"/>'
        )
        parts.append(
            f'<text x="{x(value):.1f}" y="{bottom + 16}" text-anchor="middle">{_tick_label(value)}</text>'
        )
    for index, row in enumerate(chart.rows):
        label, median, q1, q3 = row[0], row[1], row[2], row[3]
        dots = values.get(label, ())
        middle = index * row_height + row_height / 2
        parts.append(
            f'<text x="{left - 8}" y="{middle + 4:.1f}" text-anchor="end">{_esc(label)}</text>'
        )
        if dots:
            parts.append(
                f'<line class="axis" x1="{x(min(dots)):.1f}" y1="{middle:.1f}" x2="{x(max(dots)):.1f}" y2="{middle:.1f}"/>'
            )
        parts.append(
            f'<rect class="box" x="{x(q1):.1f}" y="{middle - 11:.1f}" width="{max(x(q3) - x(q1), 1):.1f}" height="22"/>'
        )
        parts.append(
            f'<line class="median" x1="{x(median):.1f}" y1="{middle - 11:.1f}" x2="{x(median):.1f}" y2="{middle + 11:.1f}"/>'
        )
        for n, value in enumerate(dots):
            jitter = ((n * 37) % 15) - 7
            parts.append(
                f'<circle class="dot" cx="{x(value):.1f}" cy="{middle + jitter:.1f}" r="3.5"/>'
            )
    parts.append(
        f'<line class="axis" x1="{left}" y1="{bottom}" x2="{left + width}" y2="{bottom}"/>'
    )
    parts.append(
        f'<text x="{left + width / 2}" y="{bottom + 36}" text-anchor="middle">Active seconds on the face</text>'
    )
    return _svg(640, bottom + 44, parts)


_SVG: dict[str, Callable[[Chart], str]] = {
    "hbar": _svg_hbar,
    "columns": _svg_columns,
    "table": lambda chart: "",
    "timeline": _svg_timeline,
    "scatter": _svg_scatter,
    "box": _svg_box,
}


def _table(chart: Chart) -> str:
    head = "".join(f'<th scope="col">{_esc(name)}</th>' for name in chart.headers)
    body = "".join(
        f'<tr><th scope="row">{_esc(row[0])}</th>{"".join(f"<td>{_esc(_number(v))}</td>" for v in row[1:])}</tr>'
        for row in chart.rows
    )
    return f"<table><caption>{_esc(chart.title)}</caption><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _chart_html(chart: Chart) -> str:
    if not chart.rows:
        return f"<h3>{_esc(chart.title)}</h3><p>{_esc(chart.caption)}</p>"
    return (
        f"<h3>{_esc(chart.title)}</h3><figure><figcaption>{_esc(chart.caption)}</figcaption>"
        f"{_SVG[chart.kind](chart)}{_table(chart)}</figure>"
    )


def _section_html(index: int, section: Section) -> str:
    tiles = ""
    if section.tiles:
        items = "".join(
            f"<div><dt>{_esc(label)}</dt><dd>{_esc(_number(value))}</dd></div>"
            for label, value in section.tiles
        )
        tiles = f'<dl class="tiles">{items}</dl>'
    charts = "".join(_chart_html(chart) for chart in section.charts)
    return (
        f'<section id="section-{index}" aria-labelledby="section-{index}-title">'
        f'<h2 id="section-{index}-title">{_esc(section.title)}</h2>'
        f"<p>{_esc(section.summary)}</p>{tiles}{charts}</section>"
    )


def render_html(report: Report) -> str:
    """One self-contained page: inline CSS and SVG, no script, nothing fetched."""

    workshop, team = report.exclude_workshop, report.exclude_team
    threshold = report.abandoned_below

    def query(
        exclude_workshop: bool, exclude_team: bool, abandoned: int = threshold
    ) -> str:
        # Each link changes one setting and keeps the others as they are.
        parts = []
        if exclude_workshop:
            parts.append("workshop=exclude")
        if not exclude_team:
            parts.append("team=include")
        if abandoned != ABANDONED_BELOW_RENDERS:
            parts.append(f"abandoned={abandoned}")
        return "?" + "&amp;".join(parts) if parts else ""

    scope = (
        f"Workshop sessions are {'excluded' if workshop else 'included'}."
        f" Team sessions are {'excluded' if team else 'included'}."
        f" A session with fewer than {threshold} renders counts as abandoned."
    )
    toggle = (
        f'<a href="/usage{query(not workshop, team)}">'
        f"{'Include' if workshop else 'Exclude'} workshop sessions</a>."
        f' <a href="/usage{query(workshop, not team)}">'
        f"{'Include' if team else 'Exclude'} team sessions</a>."
        ' <a href="/usage/team">Mark this browser as a team member\'s</a>'
    )
    choices = " ".join(
        f'<a href="/usage{query(workshop, team, n)}" aria-current="true">{n}</a>'
        if n == threshold
        else f'<a href="/usage{query(workshop, team, n)}">{n}</a>'
        for n in sorted({*ABANDONED_CHOICES, threshold})
    )
    abandoned_choice = (
        f"<p>Count a session as abandoned below {choices} renders"
        f" (default {ABANDONED_BELOW_RENDERS}; any number works as ?abandoned=N).</p>"
    )
    json_link = f"/usage.json{query(workshop, team)}"
    zip_link = f"/usage.zip{query(workshop, team, ABANDONED_BELOW_RENDERS)}"
    contents = "".join(
        f'<li><a href="#section-{index}">{_esc(section.title)}</a></li>'
        for index, section in enumerate(report.sections, 1)
    )
    sections = "".join(
        _section_html(index, section)
        for index, section in enumerate(report.sections, 1)
    )
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex">\n'
        "<title>CAD A11y usage report</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n"
        '<a class="skip" href="#report">Skip to the report</a>\n'
        "<header><h1>CAD A11y usage report</h1>"
        f'<p class="meta">Generated {_esc(report.generated_at)}. All times are UTC. {scope}</p>'
        f'<p>{toggle}. <a href="{json_link}">The same report as JSON</a>.'
        f' <a href="{zip_link}">The rows behind it as CSV files, in a zip</a>.'
        ' <a href="/usage/export/contacts.csv">The email addresses people left in the'
        " welcome dialog</a>, on their own.</p>"
        f"{abandoned_choice}</header>\n"
        f'<nav aria-labelledby="contents-title"><h2 id="contents-title">Contents</h2><ol>{contents}</ol></nav>\n'
        f'<main id="report">{sections}</main>\n</body>\n</html>\n'
    )


# ---------------------------------------------------------------------------
# python -m app.usage_report hash
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.usage_report",
        description="Tools for the usage report at /usage.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    hash_command = commands.add_parser(
        "hash",
        help="Ask for a password twice and print the hash to set as CAD_A11Y_USAGE_PASSWORD_HASH.",
    )
    hash_command.add_argument(
        "--stdin",
        action="store_true",
        help="Read the password from standard input instead, for the deploy workflow.",
    )
    args = parser.parse_args(argv)

    try:
        if args.stdin:
            # One line ending dropped: a browser's prompt cannot send it back.
            password = again = sys.stdin.read().removesuffix("\n").removesuffix("\r")
        else:
            password = getpass.getpass("Password for /usage: ")
            again = getpass.getpass("The same password again: ") if password else ""
    except (EOFError, KeyboardInterrupt):
        print("\nNo password read; nothing printed.", file=sys.stderr)
        return 1
    if not password:
        print("No password given; nothing printed.", file=sys.stderr)
        return 1
    if again != password:
        print("The two passwords differ; nothing printed.", file=sys.stderr)
        return 1
    print(tokens.hash_token(password))
    return 0


if __name__ == "__main__":
    sys.exit(main())
