"""How complex an uploaded model is, measured when it loads and kept on its row (#326)."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
import trimesh

import app.db as db_module
from app import cad_comparison_lib, recording
from app import server as server_module


@pytest.fixture()
def usage_db(tmp_path, monkeypatch):
    path = tmp_path / "usage.db"
    monkeypatch.setattr(db_module, "DB_PATH", path)
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()
    db_module.init_db()
    yield path
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()


def _row(path, filename):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return dict(conn.execute("SELECT * FROM uploaded_models WHERE filename = ?", (filename,)).fetchone())
    finally:
        conn.close()


def _register(filename, session="11111111-1111-4111-8111-111111111111"):
    conn = db_module._get_conn()
    conn.execute("INSERT OR IGNORE INTO sessions (id) VALUES (?)", (session,))
    conn.commit()
    db_module.register_model(session, filename, filename, 100, "hash-" + filename)


def test_a_box_is_measured_as_uploaded():
    stats = cad_comparison_lib.measure_mesh(trimesh.creation.box(extents=(1, 2, 3)))

    assert stats["face_count"] == 12
    assert stats["vertex_count"] == 8
    assert stats["extents"] == pytest.approx([1, 2, 3])
    assert stats["body_count"] == 1
    assert stats["is_watertight"] is True
    assert stats["volume"] == pytest.approx(6)
    assert stats["surface_area"] == pytest.approx(22)
    assert stats["simplified"] is False


def test_an_open_surface_has_no_volume():
    stats = cad_comparison_lib.measure_mesh(trimesh.Trimesh([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [[0, 1, 2]]))

    assert stats["is_watertight"] is False
    assert "volume" not in stats


def test_two_parts_are_counted():
    two = trimesh.util.concatenate(
        [trimesh.creation.box(), trimesh.creation.box().apply_translation((5, 0, 0))]
    )

    assert cad_comparison_lib.measure_mesh(two)["body_count"] == 2


def test_the_renderer_measures_before_simplifying(tmp_path, monkeypatch):
    monkeypatch.setattr(cad_comparison_lib, "MAX_RENDER_FACES", 100)
    path = tmp_path / "sphere.stl"
    trimesh.creation.icosphere(subdivisions=3).export(path)  # 1,280 faces

    renderer = cad_comparison_lib.CADComparisonRenderer(str(path), str(path))

    assert renderer.source_stats["face_count"] == 1280
    assert renderer.source_stats["simplified"] is True


def test_stats_land_on_the_uploads_row_once(usage_db):
    _register("part_ab12.stl")

    assert db_module.save_model_stats(
        "part_ab12.stl",
        {"face_count": 12, "vertex_count": 8, "extents": [1, 2, 3], "body_count": 1,
         "is_watertight": True, "surface_area": 22.0, "volume": 6.0, "simplified": False},
    )
    # A second load (after its renderer was evicted) keeps the first measurement.
    assert not db_module.save_model_stats("part_ab12.stl", {"face_count": 999})

    row = _row(usage_db, "part_ab12.stl")
    assert (row["face_count"], row["vertex_count"], row["body_count"]) == (12, 8, 1)
    assert (row["extent_x"], row["extent_y"], row["extent_z"]) == (1, 2, 3)
    assert (row["is_watertight"], row["simplified"]) == (1, 0)
    assert row["volume"] == 6.0
    assert row["measured_at"]


def test_an_unregistered_upload_gets_nothing(usage_db):
    # A demo request's upload is never registered, so it has no row to fill in.
    assert not db_module.save_model_stats("demo_upload.stl", {"face_count": 12})


def test_only_uploads_are_recorded(usage_db, tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server_module, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(recording, "_process_recorder", recording.PersistentRecorder(
        analytics=db_module, braille_writer=lambda _e: None, study_render_writer=lambda *a, **k: None,
        print_writer=lambda *a, **k: None, cookie_writer=lambda r, _s: r,
    ))
    _register("mine_ab12.stl")
    _register("builtin.stl")
    renderer = SimpleNamespace(source_stats={"face_count": 12})

    server_module._record_upload_stats(uploads / "mine_ab12.stl", renderer)
    server_module._record_upload_stats(tmp_path / "builtin.stl", renderer)

    assert _row(usage_db, "mine_ab12.stl")["face_count"] == 12
    assert _row(usage_db, "builtin.stl")["face_count"] is None


def test_a_demo_station_records_no_stats(usage_db, tmp_path, monkeypatch):
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    monkeypatch.setattr(server_module, "UPLOAD_DIR", uploads)
    monkeypatch.setattr(recording, "_process_recorder", recording.NullRecorder())
    _register("mine_ab12.stl")

    server_module._record_upload_stats(uploads / "mine_ab12.stl", SimpleNamespace(source_stats={"face_count": 12}))

    assert _row(usage_db, "mine_ab12.stl")["face_count"] is None


def test_an_older_database_gains_the_columns(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """CREATE TABLE sessions (id TEXT PRIMARY KEY, identifier TEXT, consent_given INTEGER);
           CREATE TABLE uploaded_models (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT,
               filename TEXT NOT NULL, original_name TEXT NOT NULL, file_size INTEGER, sha256 TEXT,
               uploaded_at DATETIME, deleted_at DATETIME);"""
    )
    conn.close()
    monkeypatch.setattr(db_module, "DB_PATH", path)
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()
    try:
        db_module.init_db()
        columns = {row[1] for row in db_module._get_conn().execute("PRAGMA table_info(uploaded_models)")}
    finally:
        db_module._local.__dict__.clear()
        db_module._contacts_local.__dict__.clear()

    assert set(db_module.MODEL_STAT_COLUMNS) <= columns
