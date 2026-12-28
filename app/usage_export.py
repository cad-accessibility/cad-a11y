"""The contact list as CSV, for /usage/export/contacts.csv.

It holds addresses only. contacts.db keeps no link from an address to a session
(#220), and neither does this: nothing in it can be joined to /usage.zip.

It opens the database read-only and writes nothing, so a download never changes
what it reads. Nothing here is reachable on a demo station, where usage_bp is
not registered.
"""

from __future__ import annotations

import csv
import io
import sqlite3
from collections.abc import Iterable, Iterator
from pathlib import Path
from urllib.parse import quote

# A spreadsheet runs a cell that starts with one of these as a formula, so an
# address someone typed could run in whoever opens the file.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: object) -> object:
    if isinstance(value, str) and value.startswith(_FORMULA_START):
        return "'" + value
    return value


def _lines(header: Iterable[str], rows: Iterable[Iterable[object]]) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    def take() -> str:
        line = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate()
        return line

    writer.writerow(header)
    yield take()
    for row in rows:
        writer.writerow([_cell(value) for value in row])
        yield take()


def _read_only(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{quote(str(path.resolve()))}?mode=ro", uri=True)


def contacts_csv(contacts_path: str | Path) -> Iterator[str]:
    """Every address in contacts.db, one per line, and nothing else."""
    path = Path(contacts_path)
    if not path.is_file():
        yield from _lines(("email",), ())
        return
    conn = _read_only(path)
    try:
        present = {row[1] for row in conn.execute("PRAGMA table_info(contacts)")}
        rows = (
            conn.execute("SELECT email FROM contacts ORDER BY email COLLATE NOCASE")
            if "email" in present
            else ()
        )
        yield from _lines(("email",), rows)
    finally:
        conn.close()
