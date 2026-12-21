"""What an anonymous caller must not be able to do."""

from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest

import app.db as db_module
from app import limits, server
from app.server import app as flask_app

STL = (Path(__file__).resolve().parent.parent / "builtin_models" / "cube.stl").read_bytes()
TAB = "tab-" + "c" * 32


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "usage.db")
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()
    db_module.init_db()
    before = set(server.UPLOAD_DIR.iterdir())
    with flask_app.test_client() as c:
        yield c
    for path in set(server.UPLOAD_DIR.iterdir()) - before:
        path.unlink()
    with server.uploaded_models_lock:
        server.uploaded_models_by_session.clear()
    server._model_list_last_refresh = 0.0
    server._refresh_model_list_if_stale()
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()


def _upload(client, name="part.stl", **headers):
    return client.post(
        "/upload",
        data={"file": (io.BytesIO(STL), name), "upload_session_id": TAB},
        content_type="multipart/form-data",
        headers=headers,
    )


@pytest.mark.parametrize("path", ["/ingest", "/ingest-test"])
def test_ingest_is_gone(client, path):
    assert client.post(path, data=STL).status_code in (404, 405)


@pytest.mark.parametrize("kind", ["js", "css"])
@pytest.mark.parametrize("target", ["../../app/server.py", "..%2F..%2Fapp%2Fserver.py"])
def test_static_routes_stay_in_their_folder(client, kind, target):
    assert client.get(f"/static/{kind}/{target}").status_code == 404


def test_a_file_planted_in_the_model_folder_is_not_public(client, monkeypatch):
    monkeypatch.setenv("CAD_A11Y_SHIPPED_MODELS_ONLY", "1")
    planted = server.MODEL_DIR / "planted_by_ingest.stl"
    planted.write_bytes(STL)
    try:
        assert "planted_by_ingest" not in client.get("/models").get_json()["model_list"]
        assert client.post("/render", json={"model": "planted_by_ingest"}).status_code == 404
    finally:
        planted.unlink()


def test_the_public_deployment_lists_only_shipped_models():
    compose = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text()
    assert 'CAD_A11Y_SHIPPED_MODELS_ONLY:-1}' in compose


@pytest.mark.parametrize(
    "width,height", [(100000, 100000), (1, 100000), (100000, 1), (10**30, 10**30)]
)
def test_grid_size_is_bounded(width, height):
    grid = server._target_grid({"target_pixel_width": width, "target_pixel_height": height})
    assert max(grid) <= limits.MAX_GRID_PIXELS and min(grid) >= 1


@pytest.mark.parametrize(
    "path,body,key",
    [
        ("/render/export-source", {"export_width": 10**7}, "image_shape"),
        ("/render/preview", {"preview_width": 10**7}, "render_preview_shape"),
        (
            "/render/preview",
            {"preview_width": 10**7, "target_pixel_width": 1, "target_pixel_height": 512},
            "render_preview_shape",
        ),
    ],
)
def test_image_size_is_bounded(client, monkeypatch, path, body, key):
    asked = []
    real = server.CADComparisonRenderer.render

    def spy(self, params, *, screen_size=None):
        asked.append(screen_size)
        assert max(screen_size) <= limits.MAX_IMAGE_PIXELS, screen_size
        return real(self, params, screen_size=[96, 40])

    monkeypatch.setattr(server.CADComparisonRenderer, "render", spy)
    server.preview_payload_cache.clear()
    assert client.post(path, json=body).status_code == 200
    assert asked


def test_only_uploads_may_send_a_large_body(client):
    big = {"event_type": "export", "event_data": {"x": "a" * limits.MAX_JSON_BYTES}}
    assert client.post("/events/track", json=big).status_code == 413
    medium = {"event_type": "export", "event_data": {"x": "a" * limits.MAX_EVENT_DATA_BYTES}}
    assert client.post("/events/track", json=medium).status_code == 413


def test_uploads_are_rate_limited(client, monkeypatch):
    monkeypatch.setitem(limits.RATE_LIMITS, "upload_model", limits.RateLimiter(2, 10, 600))
    assert [_upload(client).status_code for _ in range(3)] == [200, 200, 429]


def test_a_forged_forwarded_header_buys_nothing_from_a_public_address():
    with flask_app.test_request_context(
        environ_base={"REMOTE_ADDR": "8.8.8.8"}, headers={"X-Forwarded-For": "1.2.3.4"}
    ):
        assert limits.client_key(server.request) == "8.8.8.8"
    with flask_app.test_request_context(
        environ_base={"REMOTE_ADDR": "172.18.0.1"}, headers={"X-Forwarded-For": "1.2.3.4, 9.9.9.9"}
    ):
        assert limits.client_key(server.request) == "9.9.9.9"


def test_uploads_stop_at_the_quota(client, monkeypatch):
    assert _upload(client, "first.stl").status_code == 200
    kept = set(server.UPLOAD_DIR.iterdir())
    monkeypatch.setattr(server, "MAX_UPLOAD_TOTAL_BYTES", len(STL))
    assert _upload(client, "second.stl").status_code == 507
    assert set(server.UPLOAD_DIR.iterdir()) == kept


def test_old_uploads_expire_but_not_on_the_first_run(client):
    marker = server.UPLOAD_DIR / ".retention-started"
    marker.unlink(missing_ok=True)
    name = _upload(client, "old.stl").get_json()["filename"]
    long_ago = time.time() - 90 * 86400
    os.utime(server.UPLOAD_DIR / name, (long_ago, long_ago))
    server._expire_uploads()
    assert (server.UPLOAD_DIR / name).exists()
    os.utime(marker, (long_ago, long_ago))
    server._expire_uploads()
    assert not (server.UPLOAD_DIR / name).exists()


def test_a_demo_header_cannot_take_over_another_upload(client):
    """Delete with the header kept the ownership row; the next upload made with
    the header took the same name and so belonged to the first browser."""
    client.post("/session/identify", json={"consent": True})
    name = _upload(client, "bracket.stl").get_json()["filename"]
    demo = {"X-CAD-Demo": "1"}
    assert client.delete(f"/models/{name}", headers=demo).status_code == 404
    assert (server.UPLOAD_DIR / name).exists()

    (server.UPLOAD_DIR / name).unlink()  # gone, its row still live
    with flask_app.test_client() as victim:
        assert _upload(victim, "bracket.stl", **demo).get_json()["filename"] != name


def test_print_exports_are_off_by_default(client, monkeypatch):
    written = []
    monkeypatch.setattr(server.recording.current(), "print_render", lambda *a: written.append(a))
    monkeypatch.delenv("CAD_A11Y_PRINT_EXPORT", raising=False)
    server._save_print_if_requested({"print_view": True}, None, None)
    assert not written


def test_the_braille_log_is_rotated_and_names_no_caller(tmp_path, monkeypatch):
    log = tmp_path / "events.jsonl"
    log.write_text("x" * 100)
    monkeypatch.setattr(server, "BRAILLE_LOG_PATH", log)
    monkeypatch.setattr(server, "BRAILLE_LOG_MAX_BYTES", 50)
    server._write_braille_event({"event": "braille_send"})
    assert (tmp_path / "events.jsonl.1").read_text() == "x" * 100
    assert "braille_send" in log.read_text()
    with flask_app.test_request_context("/render", method="POST"):
        assert set(server._collect_request_context()) == {"endpoint", "method"}


def test_event_streams_are_capped(client, monkeypatch):
    monkeypatch.setattr(limits.STREAMS, "per_client", 1)
    assert limits.STREAMS.take("127.0.0.1")
    assert client.get("/events").status_code == 503


def test_a_closed_event_stream_gives_its_slot_back(client):
    stream = client.get("/events", buffered=False)
    assert stream.status_code == 200 and limits.STREAMS._held == {"127.0.0.1": 1}
    stream.close()
    assert limits.STREAMS._held == {}


def test_an_upload_is_not_precomputed_until_asked(monkeypatch):
    started = []

    class Engine:
        def start_background_slice_precompute(self):
            started.append(1)

    monkeypatch.setattr(server, "_renderer_for_path", lambda path: Engine())
    server._warm_one_model(server.UPLOAD_DIR / "heavy.stl")
    assert not started


def test_errors_do_not_name_server_folders(client):
    (server.UPLOAD_DIR / "broken.step").write_bytes(b"not a model")
    server._model_list_last_refresh = 0.0
    server._refresh_model_list_if_stale()
    with server.uploaded_models_lock:
        server.uploaded_models_by_session[TAB] = {str((server.UPLOAD_DIR / "broken.step").resolve())}
    reply = client.post("/render", json={"model": "broken"}, headers={"X-Upload-Session": TAB})
    assert reply.status_code == 400
    assert str(server.UPLOAD_DIR) not in reply.get_json()["message"]


def test_without_paths():
    assert limits.without_paths("Failed to load '/a/b c/x/broken.step': bad").endswith("broken.step': bad")
    assert "/tmp/" not in limits.without_paths("no file /tmp/q/converted.glb")
    assert limits.without_paths("read/write failed") == "read/write failed"


def test_huge_test_pattern_is_refused_not_a_crash(client):
    reply = client.post("/tutorial/test-pattern", data='{"corner":"tl","width":1e999,"height":4}',
                        content_type="application/json")
    assert reply.status_code == 400


def test_other_sites_get_no_cors_grant(client):
    reply = client.options(
        "/upload", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert "Access-Control-Allow-Origin" not in reply.headers


def test_one_address_cannot_lock_everyone_out_of_usage(client, monkeypatch):
    from app import usage_routes
    from app.studies import tokens

    monkeypatch.setenv(usage_routes.HASH_ENV, "set")
    monkeypatch.setattr(tokens, "is_well_formed", lambda value: True)
    monkeypatch.setattr(tokens, "verify", lambda password, expected: password == "right")
    usage_routes._failures.clear()
    wrong = {"Authorization": "Basic dTp3cm9uZw=="}
    right = {"Authorization": "Basic dTpyaWdodA=="}
    attacker = {"REMOTE_ADDR": "8.8.8.8"}
    for _ in range(usage_routes.FAILURE_LIMIT):
        client.get("/usage", headers=wrong, environ_base=attacker)
    assert client.get("/usage", headers=right, environ_base=attacker).status_code == 429
    assert client.get("/usage", headers=right, environ_base={"REMOTE_ADDR": "9.9.9.9"}).status_code == 200
    usage_routes._failures.clear()


def test_many_addresses_do_not_lock_the_owner_out_of_usage(client, monkeypatch):
    from app import usage_routes
    from app.studies import tokens

    monkeypatch.setenv(usage_routes.HASH_ENV, "set")
    monkeypatch.setattr(tokens, "is_well_formed", lambda value: True)
    monkeypatch.setattr(tokens, "verify", lambda password, expected: password == "right")
    usage_routes._failures.clear()
    for n in range(20):
        for _ in range(usage_routes.FAILURE_LIMIT):
            client.get("/usage", headers={"Authorization": "Basic dTp3cm9uZw=="},
                       environ_base={"REMOTE_ADDR": f"8.8.{n}.8"})
    reply = client.get("/usage", headers={"Authorization": "Basic dTpyaWdodA=="},
                       environ_base={"REMOTE_ADDR": "9.9.9.9"})
    assert reply.status_code == 200
    usage_routes._failures.clear()


def test_an_ipv6_caller_is_counted_by_its_64():
    keys = set()
    for address in ("2001:db8::1", "2001:db8::ffff:2"):
        with flask_app.test_request_context(environ_base={"REMOTE_ADDR": address}):
            keys.add(limits.client_key(server.request))
    assert keys == {"2001:db8::/64"}


def test_one_address_cannot_use_up_everyone_elses_room(client, monkeypatch):
    monkeypatch.setattr(server, "_upload_sources", {})
    monkeypatch.setattr(server, "MAX_UPLOAD_CLIENT_BYTES", 2 * len(STL))
    codes = [_upload(client, f"mine{n}.stl").status_code for n in range(3)]
    assert codes == [200, 200, 507]
    other = client.post(
        "/upload",
        data={"file": (io.BytesIO(STL), "theirs.stl")},
        content_type="multipart/form-data",
        environ_base={"REMOTE_ADDR": "9.9.9.9"},
    )
    assert other.status_code == 200


def test_a_chunked_body_is_held_to_the_same_cap(client, monkeypatch):
    seen = []
    monkeypatch.setattr(server.recording.current(), "page_event", lambda *a: seen.append(a))
    body = b'{"event_type": "export", "pad": "' + b"a" * limits.MAX_JSON_BYTES + b'"}'
    reply = client.post(
        "/events/track",
        input_stream=io.BytesIO(body),
        content_type="application/json",
        headers={"Transfer-Encoding": "chunked"},
        environ_overrides={"wsgi.input_terminated": True},
    )
    assert reply.status_code in (400, 413) and not seen


def test_overlapping_quiet_sections_restore_the_streams(monkeypatch):
    import sys

    monkeypatch.setattr(server, "QUIET_MODE", True)
    before = (sys.stdout, sys.stderr)
    first, second = server._quieted(), server._quieted()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert sys.stdout is not before[0]
    second.__exit__(None, None, None)
    assert (sys.stdout, sys.stderr) == before


def test_viewers_cannot_use_up_a_studys_streams(monkeypatch):
    monkeypatch.setattr(limits.STREAMS, "total", 0)
    assert limits.STUDY_STREAMS.take("a")


def test_one_address_cannot_use_up_the_file_count(client, monkeypatch):
    monkeypatch.setattr(server, "_upload_sources", {})
    monkeypatch.setattr(server, "MAX_UPLOAD_CLIENT_FILES", 2)
    assert [_upload(client, f"n{n}.stl").status_code for n in range(3)] == [200, 200, 507]


def test_only_so_many_meshes_load_at_once(monkeypatch, tmp_path):
    import threading

    release, lock, running, most = threading.Event(), threading.Lock(), [0], [0]

    class Slow:
        def __init__(self, *_paths):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            release.wait(0.5)
            with lock:
                running[0] -= 1

    monkeypatch.setattr(server, "CADComparisonRenderer", Slow)
    monkeypatch.setattr(server, "renderers_by_model", type(server.renderers_by_model)())
    threads = [
        threading.Thread(target=server._renderer_for_path, args=(tmp_path / f"{n}.stl",))
        for n in range(5)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert most[0] == server.MAX_CONCURRENT_LOADS


def test_study_tokens_in_a_header_are_rate_limited(client, monkeypatch):
    monkeypatch.setitem(limits.RATE_LIMITS, "study_token_header", limits.RateLimiter(2, 10, 60))
    codes = [
        client.get("/studies/comparison-2026/control/config", headers={"X-Study-Token": "wrong"}).status_code
        for _ in range(3)
    ]
    assert codes[-1] == 429 and 429 not in codes[:2], codes


def test_a_deleted_name_can_be_used_again_at_the_file_limit(client, monkeypatch):
    monkeypatch.setattr(server, "_upload_sources", {})
    monkeypatch.setattr(server, "MAX_UPLOAD_CLIENT_FILES", 1)
    name = _upload(client, "again.stl").get_json()["filename"]
    (server.UPLOAD_DIR / name).unlink()
    assert _upload(client, "again.stl").status_code == 200
