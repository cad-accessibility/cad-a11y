#!/usr/bin/env python3
"""Accessible 3D viewer server.

Features:
- Receives render state from the viewer and renders with CADComparisonRenderer.
- Sends rendered output to a connected braille display using braille_display.py.
- Opens accessible-3d-viewer.html in the default browser at startup.

Input hardware is not handled here. The orientation cube, the slider, the Monarch
and the DotPad are all connected by the browser, to the window using them, so one
person's device moves that window and no other.
"""

from __future__ import annotations

import atexit
import base64
import copy
import contextlib
import hashlib
import io
import json
import os
import queue as _queue_module
import re
import filecmp
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import webbrowser
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote
import uuid

import numpy as np
from flask import Flask, Response, has_request_context, jsonify, redirect, request, send_file, send_from_directory, stream_with_context
from werkzeug.utils import secure_filename
from PIL import Image
from waitress import serve

from . import api, db, email_address, limits, model_units, recording, sse, tutorial, usage_routes
from .studies import engine as studies_engine
from .studies import registry as studies_registry
from .braille_display import (
    _pixels_to_braille_cells,
    _pixels_to_braille_cells_dotpad,
    _MONARCH_LINES,
    _MONARCH_COLS,
    _DOTPAD_LINES,
    _DOTPAD_COLS,
)
from .cad_comparison_lib import DEFAULT_SCREEN_SIZE, CADComparisonRenderer, RenderResult
from src.converter.render_low_res import dilate_mask, raised_ink_mask, save_binary_array_as_vector_pdf

app = Flask(__name__)
# No CORS: every page that calls these routes is served by this app.
# Cap upload bodies; default 100 MB. Every other body is held to
# limits.MAX_JSON_BYTES by _bound_the_request. Both answer 413 once waitress has
# read the body, up to its own limit in SERVER_OPTIONS.
app.config["MAX_CONTENT_LENGTH"] = int(os.getenv("MAX_UPLOAD_MB", "100") or "100") * 1024 * 1024
# /api/v1, where tools will send models (#236), and its one error shape.
api.install(app)


if getattr(sys, "frozen", False):
    # In bundled mode, runtime assets are expected next to the executable.
    REPO_ROOT = Path(sys.executable).resolve().parent
else:
    # app/server.py lives one level below the project root.
    REPO_ROOT = Path(__file__).resolve().parent.parent
# CAD_A11Y_MODEL_DIR moves it, the way UPLOAD_MODEL_DIR moves uploads. The test
# suite uses both, so a run cannot leave its fixture models in the real data/.
MODEL_DIR = Path(os.getenv("CAD_A11Y_MODEL_DIR", "").strip() or REPO_ROOT / "data" / "models")
# Tracked built-in models ship here, outside any Docker volume mount, and are
# copied into MODEL_DIR at startup by _seed_builtin_models(). Keeping the source
# outside the mount is what lets built-ins added later reach a server whose
# models volume already exists — Docker only seeds a named volume when empty.
BUILTIN_SOURCE_DIR = REPO_ROOT / "builtin_models"
RENDERS_DIR = REPO_ROOT / "data" / "renders"
STUDY_LOG_DIR = REPO_ROOT / "data" / "logs"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_writable_directory(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        return False

    # Write/unlink probe catches bind mounts that exist but are not writable.
    probe = path / f".cad_a11y_write_test_{uuid.uuid4().hex}"
    try:
        with probe.open("wb") as handle:
            handle.write(b"ok")
        probe.unlink(missing_ok=True)
        return True
    except Exception:
        with contextlib.suppress(Exception):
            probe.unlink(missing_ok=True)
        return False


# A writability probe touches the disk twice, and /health checks four directories
# on an endpoint that is unauthenticated by design and polled every 30 seconds by
# the container healthcheck. Cache briefly so traffic cannot turn a health check
# into disk load, while staying short enough that a mount going read-only is
# still reported within one healthcheck interval.
_WRITABILITY_CACHE_TTL = 10.0  # seconds
_writability_cache: dict[str, tuple[float, bool]] = {}
_writability_cache_lock = threading.Lock()


def _is_writable_directory_cached(path: Path) -> bool:
    key = str(path)
    now = time.monotonic()
    with _writability_cache_lock:
        cached = _writability_cache.get(key)
        if cached is not None and now - cached[0] < _WRITABILITY_CACHE_TTL:
            return cached[1]

    # Probed outside the lock: a hung filesystem should not block every other
    # caller, and a duplicated probe is harmless.
    writable = _is_writable_directory(path)
    with _writability_cache_lock:
        _writability_cache[key] = (now, writable)
    return writable


def _resolve_upload_dir() -> Path:
    """Resolve the directory uploads are written to.

    MODEL_DIR is deliberately NOT a candidate. Built-in vs. uploaded is decided
    by which directory a file sits in (see _is_builtin), so the two must never
    be the same directory. MODEL_DIR used to be the first candidate, which meant
    that merely making it writable — as the move to Docker named volumes did in
    #96 — silently collapsed the distinction and emptied the model dropdown (#102).
    """
    env_dir = os.getenv("UPLOAD_MODEL_DIR", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir))
    candidates.extend(
        [
            REPO_ROOT / "data" / "uploads",
            Path("/tmp/cad-a11y/uploads"),
        ]
    )

    # Preserve order while removing duplicates.
    deduped_candidates = list(dict.fromkeys(candidates))
    for candidate in deduped_candidates:
        if _is_writable_directory(candidate):
            return candidate
    raise RuntimeError(
        "No writable upload directory found. Tried: "
        + ", ".join(str(c) for c in deduped_candidates)
        + ". Set UPLOAD_MODEL_DIR to a writable path."
    )


# ---------------------------------------------------------------------------
# Demo station scratch space
#
# A demo station must leave nothing behind when it exits. The mesh loader and the
# slice precompute cache both take a *path* -- trimesh reads STL bytes from a file
# handle and the precompute cache is a gzipped file per model -- so an uploaded
# model does touch the disk while it is being explored. What this does is make
# that a directory the operating system hands out and this process removes: it is
# outside the repo, outside any Docker volume, named per run, and deleted whole
# when the process ends. Nothing in it survives the station being shut down, and
# no other station can see into it.
#
# Stated plainly because it is the one place the "nothing crosses the process
# boundary" rule is met by cleanup rather than by never writing: an upload's bytes
# exist on disk for as long as the tab is open. The tab's own unload handler
# (POST /uploads/cleanup) removes the file before that, so in practice the window
# is the exploration itself.
_demo_scratch: Path | None = None


def demo_scratch_dir() -> Path:
    """The per-run scratch directory, created on first use and removed at exit."""
    global _demo_scratch
    if _demo_scratch is None:
        _demo_scratch = Path(tempfile.mkdtemp(prefix="cad-a11y-demo-"))
        atexit.register(shutil.rmtree, _demo_scratch, True)
    return _demo_scratch


if recording.demo_only_process():
    # Uploads, print exports and the precompute cache all move into scratch, so a
    # demo station writes nothing into data/ at all.
    _scratch = demo_scratch_dir()
    os.environ.setdefault("UPLOAD_MODEL_DIR", str(_scratch / "uploads"))
    os.environ.setdefault("CAD_A11Y_PRECOMPUTE_DIR", str(_scratch / "precompute"))
    RENDERS_DIR = _scratch / "renders"

UPLOAD_DIR = _resolve_upload_dir()

# Structural invariant, not a preference. If uploads ever shared a directory with
# built-ins, every uploaded file would be classified public. Fail loudly at start
# rather than silently reshaping who can see what.
if UPLOAD_DIR.resolve() == MODEL_DIR.resolve():
    raise RuntimeError(
        f"UPLOAD_MODEL_DIR ({UPLOAD_DIR}) must not be the built-in model "
        f"directory ({MODEL_DIR}); uploads would be served to every visitor."
    )


# Built-ins generated by a script (scripts/build_tutorial_mug.py) whose data
# ships with the code, so a seeded copy must follow the shipped one.
_REFRESHED_BUILTINS = frozenset({"tutorial_mug.stl"})


def _seed_builtin_models() -> int:
    """Copy tracked built-ins into MODEL_DIR, skipping files already present,
    except a generated one in _REFRESHED_BUILTINS that no longer matches.

    Idempotent and safe on every boot. Docker seeds a named volume from the image
    only while the volume is empty, so without this a built-in added to the image
    later would never appear on an existing deployment (#124).
    """
    if not BUILTIN_SOURCE_DIR.is_dir():
        return 0
    try:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as error:
        _log(f"Could not create model directory {MODEL_DIR}: {error}", force=True)
        return 0

    copied = 0
    for source in sorted(BUILTIN_SOURCE_DIR.iterdir()):
        if not source.is_file() or source.name.startswith("."):
            continue
        target = MODEL_DIR / source.name
        if target.exists():
            # The tutorial mug is generated, never edited in place, and its
            # landmarks ship with the code: an older copy left on a volume would
            # make /tutorial/locate refuse (hash mismatch) and every band check
            # compare against a different mesh. So it is replaced when it differs.
            if source.name not in _REFRESHED_BUILTINS or filecmp.cmp(source, target, shallow=False):
                continue
        # Copied beside the target and moved into place, so a worker booting at
        # the same moment, or a render reading the mug, never sees a half-written
        # file (#245 review). os.replace is atomic within one directory.
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
            copied += 1
        except Exception as error:
            temporary.unlink(missing_ok=True)
            _log(f"Could not seed built-in model {source.name}: {error}", force=True)
    if copied:
        _log(f"Seeded {copied} built-in model(s) into {MODEL_DIR}", force=True)
    return copied


def _resolve_braille_log_path() -> Path:
    """Resolve a writable path for the braille-send study log.

    Mirrors _resolve_upload_dir(): on managed servers the repo-local
    ``data/logs`` directory is frequently not writable by the app user
    (root-owned bind mount, non-root container user, redeploy resets
    ownership, etc.). Study telemetry must never dictate whether the app can
    serve renders, so fall back to a writable location instead of pinning to
    an unwritable one.
    """
    env_path = os.getenv("BRAILLE_LOG_PATH", "").strip()
    if env_path:
        candidate = Path(env_path)
        if _is_writable_directory(candidate.parent):
            return candidate
        # An explicit but unwritable BRAILLE_LOG_PATH should not wedge
        # rendering; fall through to the auto-detected writable dirs below.
    for directory in (STUDY_LOG_DIR, Path("/tmp/cad-a11y/logs")):
        if _is_writable_directory(directory):
            return directory / "braille_send_events.jsonl"
    return STUDY_LOG_DIR / "braille_send_events.jsonl"


BRAILLE_LOG_PATH = _resolve_braille_log_path()
BRAILLE_LOG_MAX_BYTES = limits.env_int("BRAILLE_LOG_MAX_MB", 100) * 1024 * 1024

_SESSION_COOKIE = "cad_session"
_SESSION_MAX_AGE = 365 * 24 * 3600  # 1 year
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
# Allowlist for event_type values accepted by POST /events/track.
_ALLOWED_EVENT_TYPES = frozenset(
    {
        "section_dwell",
        "keyboard_shortcut",
        "device_connect",
        "export",
        "model_select",
        # The first-run tutorial's progress: which lesson was finished, skipped
        # or left. The data is cut down to {action, lesson} before it is
        # stored; see tutorial.clean_event_data.
        "tutorial",
    }
)


def _validate_session_cookie(value: str | None) -> str | None:
    """Return the cookie value if it is a well-formed UUID, else None."""
    if value and _UUID_RE.match(value):
        return value
    return None


def _get_or_create_session_id() -> str:
    """Read cad_session cookie from the current request; generate a new UUID if absent/invalid."""
    existing = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    return existing if existing else str(uuid.uuid4())


def _attach_session_cookie(response: Response, session_id: str) -> Response:
    is_https = (
        request.is_secure
        or request.environ.get("HTTP_X_FORWARDED_PROTO", "").lower() == "https"
    )
    response.set_cookie(
        _SESSION_COOKIE,
        session_id,
        max_age=_SESSION_MAX_AGE,
        httponly=True,
        samesite="Strict",
        secure=is_https,
    )
    return response


DEFAULT_RENDER_PARAMS: dict[str, Any] = {
    "view": "y-",
    "zoom": "0",
    "depth": 0,
    "renderMode": "Outline",
    "mode": "single",
    "move_camera_center": "none",
    "print_view": False,
}

# Keyed by model path, not by position in the discovered list. An upload or a
# delete renumbers that list, so an index-keyed entry silently came to mean a
# different model, which is why every one of them used to be thrown away on any
# change. Paths do not renumber, so only the model that actually changed is
# evicted and everyone else keeps a renderer that is still correct.
#
# Bounded, because nothing clears it wholesale any more: a long workshop would
# otherwise hold every mesh anyone had ever opened. Least recently used goes
# first; rebuilding one is a mesh load, not a correctness problem.
RENDERER_CACHE_MAX = int(os.getenv("RENDERER_CACHE_MAX", "24"))

# Startup only warms this many models; the rest stay cold until the render path
# builds them on demand the first time someone actually opens them (same
# fallback that already covers a model a warmup pass failed on). Warming every
# model up front doesn't scale as the model count grows, and most of a large
# library may never be opened in a given deployment's lifetime. Uploads still
# enqueue for warmup immediately via enqueue_model_for_warmup, independent of
# this limit — it only bounds what start_model_warmup() does at boot.
STARTUP_WARMUP_LIMIT = max(0, int(os.getenv("STARTUP_WARMUP_LIMIT", "1")))
renderers_by_model: OrderedDict[str, CADComparisonRenderer] = OrderedDict()
models_lock = threading.Lock()
# One per model being built, so a slow mesh load holds up only requests for that
# model. Taken without models_lock held; the dict itself is guarded by models_lock.
_model_load_locks: dict[str, threading.Lock] = {}
# Serialize all engine.render() calls, because matplotlib is not thread-safe:
# the converters below it drive the pyplot module globals and call a bare
# plt.close(). That is the whole reason. It used to also stand in for the camera
# pan state a render mutated on the shared renderer, which is gone: a render now
# takes its camera centre and grid as arguments and returns what it resolved.
# Do not put per-request state back on the renderer on the strength of this lock.
# It orders renders; it does not isolate them, and it is a global bottleneck
# rather than a concurrency mechanism.
render_lock = threading.Lock()
braille_log_lock = threading.Lock()
braille_send_sequence = 0
# Raised from 128 because this is now the only render cache, and because every
# window keys separately on its own camera centre, so N windows exploring the
# same model no longer share entries the way one window did. An entry is about
# 16 KB, so this ceiling is roughly 8 MB.
RENDER_QUANTIZED_CACHE_MAX = int(os.getenv("RENDER_QUANTIZED_CACHE_MAX", "512"))
quantized_render_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
quantized_render_cache_lock = threading.Lock()
PREVIEW_PAYLOAD_CACHE_MAX = int(os.getenv("PREVIEW_PAYLOAD_CACHE_MAX", "128"))
preview_payload_cache: OrderedDict[str, np.ndarray] = OrderedDict()
preview_payload_cache_lock = threading.Lock()

# SSE client registry — each connected browser tab gets its own queue.
_sse_clients: list[_queue_module.Queue] = []
_sse_clients_lock = threading.Lock()

# Quiet-by-default: set SERVER_VERBOSE=1 to see detailed logs.
QUIET_MODE = os.getenv("SERVER_VERBOSE", "0").lower() not in {"1", "true", "yes", "on"}


def _log(message: str, *, force: bool = False) -> None:
    if force or not QUIET_MODE:
        print(message)


def _push_sse(data: dict) -> None:
    """Broadcast a hardware-state event to all connected SSE clients."""
    message = f"data: {json.dumps(data)}\n\n"
    with _sse_clients_lock:
        stale = []
        for q in _sse_clients:
            try:
                q.put_nowait(message)
            except _queue_module.Full:
                stale.append(q)
        for q in stale:
            _sse_clients.remove(q)


class _Discard(io.TextIOBase):
    def write(self, text: str) -> int:
        return len(text)


_quiet_lock = threading.Lock()
_quiet_depth = 0
_quiet_saved: tuple[Any, Any] = (None, None)


@contextlib.contextmanager
def _quieted():
    """sys.stdout and sys.stderr belong to the process, and loads and renders
    overlap: the first in swaps them out and the last out puts them back.
    contextlib's redirects, nested across threads, could leave them swapped."""
    global _quiet_depth, _quiet_saved
    with _quiet_lock:
        if _quiet_depth == 0:
            _quiet_saved = (sys.stdout, sys.stderr)
            sys.stdout = sys.stderr = _Discard()
        _quiet_depth += 1
    try:
        yield
    finally:
        with _quiet_lock:
            _quiet_depth -= 1
            if _quiet_depth == 0:
                sys.stdout, sys.stderr = _quiet_saved


def _renderer_stdio_guard():
    quiet = _quieted() if QUIET_MODE else contextlib.nullcontext()
    return quiet, contextlib.nullcontext()


# The extensions a model file can carry, compared case-insensitively everywhere
# they are checked: discovery, the upload check and _stem_is_taken. Discovery
# used to glob a fixed set of spellings, and glob matches case even on a disk
# that ignores it, so an upload named MUG.STL passed the upload check, was saved,
# and was never found. The viewer then asked for MUG and silently got the default
# model (#238). Several CAD tools export .STL in capitals by default.
MODEL_SUFFIXES = frozenset({".stl", ".step"})


def _discover_models() -> list[Path]:
    models: list[Path] = []
    search_dirs = list(dict.fromkeys([MODEL_DIR, UPLOAD_DIR]))
    for model_dir in search_dirs:
        found = [p for p in model_dir.glob("*") if p.suffix.lower() in MODEL_SUFFIXES]
        # Everything listed from MODEL_DIR is public. On a public server only
        # what ships is listed: the removed /ingest route let anyone put a file
        # there, and nobody has a shell on those servers to take it out.
        if model_dir == MODEL_DIR and os.getenv("CAD_A11Y_SHIPPED_MODELS_ONLY", "") == "1":
            found = [p for p in found if (BUILTIN_SOURCE_DIR / p.name).is_file()]
        # STL ahead of STEP, as when each spelling was globbed in turn, so the
        # first model found, which is the default, is the same one as before.
        models.extend(sorted(found, key=lambda p: (p.suffix.lower() != ".stl", p)))
    # Deduplicate while preserving order.
    return list(dict.fromkeys(models))


def _find_default_model() -> Path:
    models = _discover_models()
    if models:
        return models[0]
    raise FileNotFoundError(f"No .stl/.step model found in {MODEL_DIR}")


# Seed before the first discovery so a fresh MODEL_DIR (or a Docker volume that
# predates a newly added built-in) is populated before anything globs it.
_seed_builtin_models()

DEFAULT_MODEL = _find_default_model()
AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
MODEL_NAME_LIST = [model_path.stem for model_path in AVAILABLE_MODELS]

_MODEL_DIR_RESOLVED = MODEL_DIR.resolve()

# The /studies endpoints live in their own package. They need two things from
# here -- the current model list (to check a study's models are all present) and
# the repo root (to serve the two HTML pages). Passed as callables rather than
# imported, because MODEL_NAME_LIST is rebound whenever the model set changes,
# and because the engine importing server.py would be a cycle.
studies_engine.set_model_list_provider(lambda: MODEL_NAME_LIST)
studies_engine.set_repo_root_provider(lambda: REPO_ROOT)
# Not registered at all on a demo station. The study path is not merely unused
# there -- it is the thing that allocates participant identifiers and opens
# session logs, and the surest way to know it cannot run is for its URLs not to
# exist. /studies and everything under it return 404.
#
# Elsewhere which studies are served is decided once, here, from each study's
# definition (app/studies/definitions). Nothing answers at /study any more: the
# comparison study that ran there is closed, which leaves only its data
# downloads, behind its own token, at /studies/comparison-2026/control.
DEMO_ONLY = recording.demo_only_process()
STUDY_LOAD_MESSAGES: list[str] = []
if not DEMO_ONLY:
    app.register_blueprint(studies_engine.studies_bp)
    STUDY_LOAD_MESSAGES = studies_registry.load()

# The usage report reads what the analytics database recorded, so a demo
# station, which records nothing and has nothing to show, does not serve it.
usage_routes.configure(builtin_dir=lambda: BUILTIN_SOURCE_DIR)
if not DEMO_ONLY:
    app.register_blueprint(usage_routes.usage_bp)

# The tutorial's endpoints, on every server a demo station included: they write
# nothing and record nothing, so there is nothing for a demo to be kept away
# from. /tutorial/locate has to read a render request the way /render does, so
# it is handed the functions /render uses, as lambdas because most of them are
# defined further down this file.
tutorial.configure(
    prepare_render_params=lambda data: _prepare_render_params(data),
    renderer_for_stem=lambda stem: get_or_create_renderer(stem),
    model_path_for_stem=lambda stem: _path_for_stem(stem),
    target_grid=lambda params: _target_grid(params),
    builtin_dir=lambda: BUILTIN_SOURCE_DIR,
)
app.register_blueprint(tutorial.tutorial_bp)


def _is_builtin(model_path: Path) -> bool:
    """True if this model ships with the app and is therefore public.

    Classification is by directory: built-ins live in MODEL_DIR, uploads in
    UPLOAD_DIR, and _resolve_upload_dir plus the startup guard above make it
    impossible for those to be the same place. This replaces a module-level
    BUILTIN_MODEL_STEMS that was computed once at import while the model list
    itself kept refreshing, so a model added at runtime was never classifiable.
    """
    try:
        return model_path.parent.resolve() == _MODEL_DIR_RESOLVED
    except OSError:
        return False


def _builtin_model_stems() -> list[str]:
    """Stems of the currently discovered built-in models."""
    return [p.stem for p in AVAILABLE_MODELS if _is_builtin(p)]


def _stem_is_taken(stem: str) -> bool:
    """True if any model in either directory already uses this stem.

    Built-ins and uploads live in different directories now, so two files can
    share a stem without ever colliding on a path. Stems have to stay unique:
    they are how a model is named to the client.
    """
    for directory in (MODEL_DIR, UPLOAD_DIR):
        for existing in directory.glob(f"{stem}.*"):
            if existing.suffix.lower() in MODEL_SUFFIXES:
                return True
    return False
_model_list_last_refresh: float = 0.0
_MODEL_LIST_REFRESH_INTERVAL = 2.0  # seconds


def _refresh_model_list_if_stale() -> None:
    """Refresh AVAILABLE_MODELS/MODEL_NAME_LIST from disk at most every 2 s.

    A file added or removed behind the app's back, by an operator or a cleanup
    script, shows up here, so open viewers are told the same way they are for an
    upload or a delete.
    """
    global AVAILABLE_MODELS, MODEL_NAME_LIST, _model_list_last_refresh
    now = time.monotonic()
    if now - _model_list_last_refresh < _MODEL_LIST_REFRESH_INTERVAL:
        return
    with models_lock:
        if now - _model_list_last_refresh < _MODEL_LIST_REFRESH_INTERVAL:
            return  # another thread already refreshed
        before = AVAILABLE_MODELS
        AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
        MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
        _model_list_last_refresh = time.monotonic()
    if AVAILABLE_MODELS != before:
        _announce_models_changed()


def _announce_models_changed() -> None:
    """Tell every open viewer that the set of models changed, so each asks for
    its list now instead of at its next poll, up to five seconds later. A list
    that still offers a model that has gone is how someone ends up choosing it
    (#238).

    It names nothing. What a viewer may see is for that viewer to ask.
    """
    _push_sse({"models_changed": True})


class ModelNotAvailable(LookupError):
    """A request named a model this server cannot show."""


@app.errorhandler(ModelNotAvailable)
def _model_not_available(_error: ModelNotAvailable):
    """Refused, in the same words whatever the reason, and without repeating the
    name back. The viewer knows which model it asked for."""
    return jsonify(
        {
            "status": "error",
            "code": "model_not_available",
            "message": "That model isn't available.",
        }
    ), 404


# ---------------------------------------------------------------------------
# Who can see which upload (#237)
#
# An upload belongs to the browser that sent it and to nobody else. Two things
# can say a request comes from that browser: its cad_session cookie, if it has
# answered the consent dialog, and its tab's upload id, which every request from
# the viewer carries. The tab id is the one that always exists, because pressing
# Escape on the consent dialog or using /demo leaves a tab with no cookie.
#
# The browser used to do this filtering and the server did none, so anyone who
# asked the server directly could list, render and export every upload.
# ---------------------------------------------------------------------------
def _request_upload_session_id() -> str | None:
    """The tab's upload id, from its header and nowhere else.

    Never from the address. The id grants access to the tab's uploads, and an
    address ends up in access logs and browser history; the event stream used to
    carry it there, since EventSource cannot set a header, so the stream no
    longer says anything that depends on who is asking (#243 review).
    """
    return _sanitize_upload_session_id(request.headers.get("X-Upload-Session"))


def _caller_upload_names(tab_id: str | None = None) -> set[str]:
    """Filenames in UPLOAD_DIR that the current request may see.

    Outside a request, such as the startup render, that is none.
    """
    if not has_request_context():
        return set()
    owned: set[str] = set()
    cookie_sid = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    # Not on the demo path, which keeps no ownership records to read.
    if cookie_sid and recording.current().records:
        owned.update(m["filename"] for m in db.get_session_models(cookie_sid))
    tab_id = tab_id or _request_upload_session_id()
    if tab_id:
        with uploaded_models_lock:
            owned.update(Path(p).name for p in uploaded_models_by_session.get(tab_id, ()))
    return owned


def _visible_models(tab_id: str | None = None) -> list[Path]:
    """The built-ins, plus the uploads the current request owns."""
    owned = _caller_upload_names(tab_id)
    return [p for p in AVAILABLE_MODELS if _is_builtin(p) or p.name in owned]


def _visible_model_names(tab_id: str | None = None) -> list[str]:
    return [p.stem for p in _visible_models(tab_id)]


def _resolve_model_stem(raw_value: Any) -> str:
    """The model a request means, named rather than numbered.

    A model used to be addressed by its position in the discovered list. That
    list is rebuilt from disk on a timer and on every upload, so a number meant a
    different file after anyone added one: a window sitting on index 18 silently
    started rendering somebody else's model. This is the crossover the workshop
    reported.

    A name does not renumber. One that names no model is refused with
    ModelNotAvailable, never answered with another model. It used to fall back
    to the default, so a model that had gone, or a name the server could not
    find, put a different object under the reader's fingers while the viewer
    went on announcing the one they chose (#238). Asking for no model at all
    still gets the default: that is how a page starts.

    Somebody else's upload is an unknown name here. It is refused exactly as a
    name that does not exist is, so the answer cannot be used to find out which
    uploads exist. Every endpoint that takes a model comes through
    this function, which is what makes it the one place ownership is enforced.

    Numeric values are still accepted, so a browser holding an older viewer.js
    keeps working until it reloads. They count within the models the caller can
    see, so a position cannot reach anyone else's upload either.
    """
    if raw_value is None:
        return DEFAULT_MODEL.stem

    text = str(raw_value).strip()
    if not text:
        return DEFAULT_MODEL.stem

    for path in AVAILABLE_MODELS:
        if path.stem == text:
            # Built-ins first, so the common case never reads ownership.
            if _is_builtin(path) or path.name in _caller_upload_names():
                return text
            raise ModelNotAvailable(text)

    # Legacy: a position in the list. Ambiguous by nature, which is the whole
    # problem, but resolving it once here is better than rejecting the request.
    try:
        index = int(text)
    except ValueError:
        raise ModelNotAvailable(text) from None
    visible = _visible_models()
    if 0 <= index < len(visible):
        return visible[index].stem
    raise ModelNotAvailable(text)


def _path_for_stem(model_stem: str) -> Path:
    """The file behind a model name, or the default if it has gone."""
    for path in AVAILABLE_MODELS:
        if path.stem == model_stem:
            return path
    return DEFAULT_MODEL


def get_or_create_renderer(model_stem: str | None = None) -> CADComparisonRenderer:
    stem = _resolve_model_stem(model_stem)
    with models_lock:
        model_path = _path_for_stem(stem)
    return _renderer_for_path(model_path)


def _cached_renderer(key: str) -> CADComparisonRenderer | None:
    """Caller holds models_lock."""
    existing = renderers_by_model.get(key)
    if existing is not None:
        renderers_by_model.move_to_end(key)
    return existing


def _renderer_for_path(model_path: Path) -> CADComparisonRenderer:
    """The renderer for this file, building it if nobody has yet.

    Caller must not hold models_lock. The mesh load runs under this model's own
    lock, so two different new models load at once and the model list stays
    free, while a second request for the same model waits and gets the first
    one's renderer instead of building another (#168).
    """
    key = str(model_path)
    with models_lock:
        existing = _cached_renderer(key)
        if existing is not None:
            return existing
        load_lock = _model_load_locks.setdefault(key, threading.Lock())

    with load_lock:
        with models_lock:
            existing = _cached_renderer(key)
        if existing is not None:
            return existing
        renderer = _build_renderer(model_path)
        with models_lock:
            if _model_load_locks.get(key) is not load_lock:
                # Deleted while it loaded, and perhaps uploaded again under the
                # same name: _forget_renderer dropped this lock. Deleting no longer
                # waits for a load, so caching this renderer would bring back the
                # old file, and its precompute would write a cache nothing matches.
                renderer._discarded = True
                return renderer
            del _model_load_locks[key]
            renderers_by_model[key] = renderer
            while len(renderers_by_model) > max(1, RENDERER_CACHE_MAX):
                renderers_by_model.popitem(last=False)
        return renderer


# Different models load side by side, but a mesh load is the largest allocation
# there is, and anyone can ask for one.
MAX_CONCURRENT_LOADS = 2
_load_slots = threading.BoundedSemaphore(MAX_CONCURRENT_LOADS)


def _build_renderer(model_path: Path) -> CADComparisonRenderer:
    _log(f"Initializing CAD renderer with: {model_path}")
    out_guard, err_guard = _renderer_stdio_guard()
    with _load_slots, out_guard, err_guard:
        # Slice-graph precompute is expensive and only feeds a mode the
        # simplified workshop viewer can't reach, so it's kicked off lazily
        # (CADComparisonRenderer._get_zoom_filtered_slice_profile) on first
        # actual use instead of unconditionally here.
        renderer = CADComparisonRenderer(str(model_path), str(model_path))
    renderer.model_units = model_units.units_for(model_path)
    _record_upload_stats(model_path, renderer)
    return renderer


def _record_upload_stats(model_path: Path, renderer: CADComparisonRenderer) -> None:
    """Keep how complex an uploaded model is, measured by the load just done (#326).

    Usually runs on the warm-up thread, outside any request, so it goes to the
    process's recorder: null on a demo station. A demo request's upload on any
    other server was never registered, and db.save_model_stats only fills in a
    row that exists, so it records nothing either. Built-in models are not
    uploads and are not measured.
    """
    stats = getattr(renderer, "source_stats", None)
    if not stats:
        return
    try:
        Path(model_path).resolve().relative_to(UPLOAD_DIR.resolve())
    except ValueError:
        return
    try:
        recording.current().model_stats(Path(model_path).name, stats)
    except Exception as err:
        _log(f"Could not record model stats for {Path(model_path).name}: {err}")


def _forget_renderer(model_path: Path) -> None:
    """Drop one model's renderer and its precomputed slice data.

    Caller holds models_lock. The cache file goes too: it is keyed by the model's
    signature, so a deleted upload would otherwise leave megabytes behind that
    nothing can ever match again. A workshop's worth of uploads and deletions
    would fill the volume with data for models that no longer exist.
    """
    # A load still running for this path finds its lock gone and keeps nothing.
    _model_load_locks.pop(str(model_path), None)
    engine = renderers_by_model.pop(str(model_path), None)
    if engine is None:
        return
    # Tell the background precompute (if it is still running) that this model is
    # gone, so it does not write its cache file back after we unlink it here.
    engine._discarded = True
    with contextlib.suppress(Exception):
        Path(engine.cache_path).unlink(missing_ok=True)


# Models are processed up front rather than when someone first opens them, so
# nobody pays the mesh load and the slice precompute by being the first to look.
# One worker, one model at a time: the work is CPU-bound and a pool would simply
# take the GIL away from request handling for longer.
_warmup_queue: _queue_module.Queue = _queue_module.Queue()
_warmup_state_lock = threading.Lock()
_warmup_state: dict[str, Any] = {"total": 0, "processed": 0, "current": None, "started": False}


def _warmup_snapshot() -> dict[str, Any]:
    """What the warm-up has got through, for /health."""
    with _warmup_state_lock:
        state_copy = dict(_warmup_state)
    state_copy["pending"] = max(0, state_copy["total"] - state_copy["processed"])
    state_copy["complete"] = state_copy["started"] and state_copy["pending"] == 0
    return state_copy


def enqueue_model_for_warmup(model_path: Path) -> None:
    """Process this model soon, in the background.

    Called for every model at startup and for each new upload, so a model is
    ready before anyone asks for it rather than at the cost of whoever asks
    first.
    """
    with _warmup_state_lock:
        _warmup_state["total"] += 1
    _warmup_queue.put(Path(model_path))


def _warm_one_model(model_path: Path) -> None:
    """Load a model and make sure its slice data exists.

    Skipped cheaply when a previous run already cached it: the renderer's own
    loader checks the signature, so an unchanged model costs a file read.
    """
    engine = _renderer_for_path(model_path)
    # Slice data is minutes of CPU for a heavy mesh, and anyone can upload one:
    # an upload gets it when somebody first opens its slice graph.
    if not _is_builtin(model_path):
        return
    engine.start_background_slice_precompute()
    # Wait, so the queue really is one model at a time. Without this the worker
    # would start every model's precompute thread at once, which is the pool this
    # is meant not to be.
    engine._precompute_done.wait()


def _warmup_worker() -> None:
    while True:
        model_path = _warmup_queue.get()
        try:
            with _warmup_state_lock:
                _warmup_state["current"] = model_path.stem
            out_guard, err_guard = _renderer_stdio_guard()
            with out_guard, err_guard:
                _warm_one_model(model_path)
        except Exception as error:
            # One bad model must not stop the rest being processed, and must not
            # stop the server: it will simply be built on demand like before.
            _log(f"Warm-up failed for {model_path.name}: {error}", force=True)
        finally:
            with _warmup_state_lock:
                _warmup_state["processed"] += 1
                _warmup_state["current"] = None
            _warmup_queue.task_done()


def start_model_warmup() -> None:
    """Start the worker and hand it up to STARTUP_WARMUP_LIMIT models on disk.

    The rest are left cold; the render path builds one the first time someone
    actually asks for it, same as a model that failed warmup already did.
    """
    with _warmup_state_lock:
        if _warmup_state["started"]:
            return
        _warmup_state["started"] = True

    threading.Thread(target=_warmup_worker, name="cad-model-warmup", daemon=True).start()
    with models_lock:
        models = list(AVAILABLE_MODELS)

    # The tutorial mug goes first. A first visit to /viewer opens the tutorial
    # on it, so without this the very first thing a new user meets is the
    # wait for a cold model. The default model still gets its renderer from
    # initialize_default_braille_render either way.
    tutorial_first = [p for p in models if p.stem == tutorial.TUTORIAL_MODEL_STEM and _is_builtin(p)]
    models = tutorial_first + [p for p in models if p not in tutorial_first]
    to_warm = models[:STARTUP_WARMUP_LIMIT]

    # A fixed cache size smaller than the warmup batch would otherwise have
    # warmup evict its own earlier work before anyone's even hit the server —
    # raising it here, once, at startup, so warming a batch at boot actually
    # keeps that batch warm. A later upload that pushes the count higher still
    # can trigger ordinary LRU eviction, same as before this existed.
    global RENDERER_CACHE_MAX
    if len(to_warm) > RENDERER_CACHE_MAX:
        _log(
            f"Raising RENDERER_CACHE_MAX from {RENDERER_CACHE_MAX} to {len(to_warm)} "
            "so warming the startup batch doesn't evict its own work.",
            force=True,
        )
        RENDERER_CACHE_MAX = len(to_warm)

    for model_path in to_warm:
        enqueue_model_for_warmup(model_path)
    _log(
        f"Warming {len(to_warm)} of {len(models)} model(s) in the background at startup; "
        "the rest build on demand when first requested.",
        force=True,
    )


def _ensure_minimum_feature_thickness(mask: np.ndarray) -> np.ndarray:
    """Dilate raised content by one pixel if nothing in the render is two pixels
    thick, so a degenerate view (e.g. a flat model seen edge-on) doesn't come out
    as an all-but-invisible scattering of isolated pixels on the physical display.

    Only fires when the render as a whole is uniformly hairline; a normal render
    with crisp 1px edges alongside thicker filled or curved regions is left
    untouched, so this cannot re-thicken the single-pixel lines the majority
    threshold produces. Two pixels thick means two set pixels side by side, so
    the test is a pair of shifted comparisons rather than a per-row/column scan.
    """
    if not mask.any():
        return mask

    two_thick = (mask[1:, :] & mask[:-1, :]).any() or (mask[:, 1:] & mask[:, :-1]).any()
    if two_thick:
        return mask

    return dilate_mask(mask)


def _to_braille_payload(rendered_rgba: np.ndarray) -> np.ndarray:
    # Convert renderer output to braille payload using a single deterministic
    # rule for all modes: majority coverage is raised.
    #
    # The high-res render is downsampled to display resolution with an area-
    # average filter (resize_local_mean), so a pixel's value reflects the
    # fraction of its physical footprint actually covered by ink, not just
    # whether it was touched at all. A thin line straddling a pixel boundary
    # therefore leaves BOTH neighboring pixels partially gray. Any-non-white
    # ("< 255") marks both of them raised regardless of how thin the source
    # line is; a true majority rule (more than half covered) raises only the one
    # that a physical display pin's footprint would actually justify.
    #
    # Majority alone would drop sub-pixel features outright, so faint ink with no
    # majority pixel beside it is kept too (see raised_ink_mask, which the
    # outline detection shares so the two can't disagree on the model boundary).
    channel = rendered_rgba[:, :, 0].astype(np.uint8, copy=False)
    raised = raised_ink_mask(channel)
    raised = _ensure_minimum_feature_thickness(raised)
    return np.where(raised, 255, 0).astype(np.uint8)


def _payload_stats(payload: np.ndarray) -> dict[str, Any]:
    total_cells = int(payload.size)
    raised_cells = int(np.count_nonzero(payload > 0))
    payload_bytes = payload.astype(np.uint8, copy=False).tobytes()
    return {
        "shape": list(payload.shape),
        "dtype": str(payload.dtype),
        "total_cells": total_cells,
        "raised_cells": raised_cells,
        "raised_ratio": float(raised_cells / total_cells) if total_cells else 0.0,
        "sum": int(np.sum(payload, dtype=np.int64)),
        "min": int(np.min(payload)) if total_cells else 0,
        "max": int(np.max(payload)) if total_cells else 0,
        "sha256": hashlib.sha256(payload_bytes).hexdigest(),
    }


def _collect_request_context() -> dict[str, Any]:
    if not has_request_context():
        return {}
    return {
        "endpoint": request.path,
        "method": request.method,
    }


def _write_braille_event(event: dict[str, Any]) -> None:
    # Study telemetry is strictly best-effort: the actual device send happens
    # browser-side (Web HID / Web BLE), so a failure to append this research
    # log must never turn an otherwise-successful render into an HTTP 400.
    # Swallow and warn (e.g. read-only log dir on a managed server) rather
    # than propagating into the /render exception handler.
    try:
        BRAILLE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with braille_log_lock:
            # One older file is kept, so the log cannot fill the disk.
            if (
                BRAILLE_LOG_PATH.exists()
                and BRAILLE_LOG_PATH.stat().st_size >= BRAILLE_LOG_MAX_BYTES
            ):
                os.replace(BRAILLE_LOG_PATH, f"{BRAILLE_LOG_PATH}.1")
            with BRAILLE_LOG_PATH.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except OSError as error:
        _log(f"Braille event logging skipped (write failed): {error}", force=True)


def _next_braille_send_sequence() -> int:
    global braille_send_sequence
    with braille_log_lock:
        braille_send_sequence += 1
        return braille_send_sequence


def _target_grid(params: dict[str, Any]) -> tuple[int, int] | None:
    """The display grid the client named, or None if it named none.

    One reader for `target_pixel_width`/`target_pixel_height`, so the render, the
    payload sent to the display and both previews cannot disagree about the size
    they are describing.

    Always a (width, height) tuple or None, never a list: it is a fixed pair that
    nothing should append to, and it ends up inside a cache key. A tuple and a
    list of the same numbers serialise identically through json.dumps, so mixing
    them could not split the cache, but a single stated convention beats relying
    on that.

    None means the caller named no size and should use the renderer's own grid,
    DEFAULT_SCREEN_SIZE. Every consumer guards for it rather than substituting a
    size the caller did not ask for.
    """
    width = params.get("target_pixel_width")
    height = params.get("target_pixel_height")
    if width is None or height is None:
        return None
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError, OverflowError):
        return None
    if width <= 0 or height <= 0:
        return None
    return limits.fit_size(width, height, limits.MAX_GRID_PIXELS)


def _make_hifi_preview(
    params: dict[str, Any], model_stem: str, preview_width: int = 800, *, use_cache: bool = True
) -> tuple[str, list[int]]:
    """Render at high resolution and return (base64_png, [height, width]).

    Return strict binary black-on-white preview (no grayscale).

    The shape follows the grid the client named, so this preview describes the
    same display as the tactile one beside it. It used to take its aspect from
    the renderer's default screen size, which meant that with a DotPad attached
    the tactile preview reported the device while this one silently kept showing
    the 96x40 default (#52).

    Never carries the scale ruler (#265): its value is chosen for the tactile
    grid's pin size, and at 800 pixels the ladder would pick another.
    """
    params = {**params, "show_ruler": False}
    grid = _target_grid(params)
    if grid is None:
        grid = DEFAULT_SCREEN_SIZE
    w0, h0 = grid
    preview_width, hifi_h = limits.fit_size(
        preview_width, max(1, int(round(preview_width * h0 / w0))), limits.MAX_IMAGE_PIXELS
    )

    payload = _get_braille_payload_at_size(
        params,
        model_stem=model_stem,
        pixel_width=preview_width,
        pixel_height=hifi_h,
        use_cache=use_cache,
    )
    # Preview is visual black-on-white while payload semantics are raised=255.
    preview_bw = np.where(payload > 0, 0, 255).astype(np.uint8)
    return _img_to_base64_png(preview_bw), list(preview_bw.shape)


def _render_and_send(
    params: dict[str, Any], *, source: str, model_stem: str,
    render_size: tuple[int, int] | None = None,
) -> tuple[np.ndarray, list[float] | None, np.ndarray, RenderResult, list[float] | None]:
    engine = get_or_create_renderer(model_stem)
    out_guard, err_guard = _renderer_stdio_guard()
    grid = None
    if render_size is not None:
        grid = [max(1, int(render_size[0])), max(1, int(render_size[1]))]
    with render_lock:
        with out_guard, err_guard:
            result = engine.render(params, screen_size=grid)
    rendered = result.image

    braille_payload = _to_braille_payload(rendered)
    sequence = _next_braille_send_sequence()
    event: dict[str, Any] = {
        "event": "braille_send",
        "sequence": sequence,
        "source": source,
        "input_source": params.get("input_source", "unknown"),
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "model": str(_path_for_stem(model_stem)),
        "model_stem": model_stem,
        "params": {
            "view": params.get("view"),
            "zoom": params.get("zoom"),
            "depth": params.get("depth"),
            "renderMode": params.get("renderMode"),
            "mode": params.get("mode"),
            "move_camera_center": params.get("move_camera_center"),
            "print_view": params.get("print_view"),
        },
        "render_shape": list(rendered.shape),
        "payload": _payload_stats(braille_payload),
        "request": _collect_request_context(),
    }

    # Device sends are handled browser-side (Web HID / Web BLE).
    event.update({"status": "success", "send_duration_ms": 0.0})
    # This line carries the model, the view, the depth, the render mode and the
    # caller's address, so it is interaction data and goes through the recorder.
    recording.current().braille_event(event)

    bbox = getattr(engine, "bbox", None)
    # From the engine that drew this frame, not a second lookup that could find
    # it evicted, or find another model's after a delete.
    extent_mm = model_units.bounds_mm(getattr(engine, "raw_bbox", None), getattr(engine, "model_units", None))
    return rendered, bbox, braille_payload, result, extent_mm


def _save_print_if_requested(params: dict[str, Any], result: RenderResult, img_data: np.ndarray) -> None:
    """A print export is a file on disk carrying what was on the display, so it
    goes through the recorder like every other write rather than straight to
    RENDERS_DIR. On the demo path the recorder is null and no file appears.

    Off unless CAD_A11Y_PRINT_EXPORT=1: nothing ever deletes these files, and
    the viewer never asks for one."""
    if os.getenv("CAD_A11Y_PRINT_EXPORT", "") != "1" or not params.get("print_view"):
        return
    recording.current().print_render(params, result, img_data)


def _write_print_render(params: dict[str, Any], result: RenderResult, img_data: np.ndarray) -> None:
    RENDERS_DIR.mkdir(parents=True, exist_ok=True)
    next_index = 0
    for file_path in RENDERS_DIR.glob("print_*.pdf"):
        parts = file_path.stem.split("_")
        if len(parts) < 2:
            continue
        try:
            idx = int(parts[1])
            next_index = max(next_index, idx + 1)
        except ValueError:
            continue

    stem = (
        f"print_{next_index}_"
        f"{result.render_mode}_"
        f"{result.cut_depth}_"
        f"{result.view_axis}_"
        f"{np.array(result.framing_bounds).tolist()}"
    )
    pdf_path = RENDERS_DIR / f"{stem}.pdf"
    npy_path = RENDERS_DIR / f"{stem}.npy"
    save_binary_array_as_vector_pdf(img_data, str(pdf_path))
    with npy_path.open("wb") as handle:
        np.save(handle, img_data)


def _img_to_base64_png(img_array: np.ndarray) -> str:
    image = Image.fromarray(img_array.astype("uint8"))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("utf-8")


def _img_to_png_bytes(img_array: np.ndarray) -> io.BytesIO:
    """Return an in-memory PNG file (BytesIO) for send_file."""
    image = Image.fromarray(img_array.astype("uint8"))
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if parsed <= 0:
        return default
    return parsed


def _prepare_render_params(data: dict[str, Any] | None) -> tuple[dict[str, Any], int, bool, str]:
    """Merge incoming request data with defaults and return (params, model_stem, is_pan, fingerprint)."""
    if data is None:
        data = {}
    merged = dict(DEFAULT_RENDER_PARAMS)
    merged.update({k: v for k, v in data.items() if v is not None})

    # Normalise view to lowercase string.
    merged["view"] = str(merged.get("view", "")).lower()

    orientation = merged.get("orientation")
    if isinstance(orientation, dict):
        def _vec3(value: Any) -> list[float] | None:
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                return None
            out: list[float] = []
            for component in value:
                try:
                    out.append(float(component))
                except (TypeError, ValueError):
                    return None
            return out

        forward = _vec3(orientation.get("forward"))
        up = _vec3(orientation.get("up"))
        right = _vec3(orientation.get("right"))
        if forward is not None and up is not None and right is not None:
            merged["orientation"] = {
                "scheme": str(orientation.get("scheme", "basis-v1")),
                "forward": forward,
                "up": up,
                "right": right,
            }
        else:
            merged["orientation"] = None
    else:
        merged["orientation"] = None

    camera_center = merged.get("camera_center")
    if isinstance(camera_center, (list, tuple)) and len(camera_center) == 2:
        try:
            merged["camera_center"] = [float(camera_center[0]), float(camera_center[1])]
        except (TypeError, ValueError):
            merged["camera_center"] = None
    else:
        merged["camera_center"] = None

    world_camera_center = merged.get("world_camera_center")
    if isinstance(world_camera_center, (list, tuple)) and len(world_camera_center) == 3:
        try:
            merged["world_camera_center"] = [
                float(world_camera_center[0]),
                float(world_camera_center[1]),
                float(world_camera_center[2]),
            ]
        except (TypeError, ValueError):
            merged["world_camera_center"] = None
    else:
        merged["world_camera_center"] = None

    model_stem = _resolve_model_stem(data.get("model", data.get("current_model")))

    # Camera moves are computed relative to the supplied camera_center, so they
    # must bypass cache lookup; otherwise a move request can hit a cached image
    # for the pre-move center and appear to do nothing.
    is_pan_request = str(merged.get("move_camera_center", "none")).lower() != "none"

    # Fingerprint for caching (excludes transient fields).
    fp_keys = ("view", "zoom", "depth", "renderMode", "projectionMode", "mode", "current_model",
               "orientation",
               "camera_center",
               "world_camera_center",
               "compose_scrollbar", "compose_cursor", "cursor_col", "cursor_row", "cursor_state", "compose_slicegraph", "show_view_info_box",
               "show_origin_marker", "show_axis_letters", "show_ruler", "ruler_unit",
               "output_device", "slicegraph_locked", "slicegraph_view", "slicegraph_depth", "slicegraph_mode",
               "shape", "superpositionMode",
               # The frame is drawn at this size, so two requests that differ only
               # here are different renders. Omitting it meant connecting a display
               # returned the previous size's frame from cache, and the preview then
               # reported that stale size against the new display's name.
               "target_pixel_width", "target_pixel_height")
    fp_dict = {k: merged.get(k) for k in fp_keys}
    fp_dict["model_stem"] = model_stem
    fingerprint = hashlib.sha256(json.dumps(fp_dict, sort_keys=True).encode()).hexdigest()

    return merged, model_stem, is_pan_request, fingerprint


def _build_quantized_render_key(params: dict[str, Any], model_stem: str) -> str:
    """Build a stable coarse key for near-identical interactive requests."""
    quantized = {
        "model_stem": model_stem,
        "view": str(params.get("view", "")).lower(),
        "orientation": params.get("orientation"),
        "camera_center": params.get("camera_center"),
        "world_camera_center": params.get("world_camera_center"),
        "depth": round(float(params.get("depth", 0)), 0),
        "zoom": round(float(params.get("zoom", 0.0)), 2),
        "renderMode": str(params.get("renderMode", "")).lower(),
        "projectionMode": str(params.get("projectionMode", "orthographic")).lower(),
        "mode": str(params.get("mode", "single")).lower(),
        "compose_scrollbar": bool(params.get("compose_scrollbar", False)),
        "compose_cursor": bool(params.get("compose_cursor", False)), # compose cursor parameters added to quantized key
        "cursor_col": int(params.get("cursor_col", 0)),
        "cursor_row": int(params.get("cursor_row", 0)),
        "cursor_state": str(params.get("cursor_state", "none")).lower(),
        "compose_slicegraph": bool(params.get("compose_slicegraph", False)),
        "slicegraph_locked": bool(params.get("slicegraph_locked", False)),
        "slicegraph_view": str(params.get("slicegraph_view", "")).lower(),
        "slicegraph_depth": round(float(params.get("slicegraph_depth", 0)), 0),
        "slicegraph_mode": str(params.get("slicegraph_mode", "difference")).lower(),
        # Same reason as the exact fingerprint: this decides the size drawn.
        "target_grid": _target_grid(params),
        # Drawn onto the image, so leaving it out meant the checkbox was ignored
        # whenever the render came from cache, even within one window.
        "show_view_info_box": bool(params.get("show_view_info_box", False)),
        # XYZ mode's marks, drawn onto the image for the same reason.
        "show_origin_marker": bool(params.get("show_origin_marker", False)),
        "show_axis_letters": bool(params.get("show_axis_letters", False)),
        # The scale ruler (#265) is drawn onto the image too, and its unit
        # changes what it says.
        "show_ruler": bool(params.get("show_ruler", False)),
        "ruler_unit": "in" if params.get("ruler_unit") == "in" else "mm",
        # Decides whether the response carries monarch_cells_hex, so a cached
        # answer made for another device arrived without the cells the Monarch
        # needs. Narrower than it looks, since target_grid usually differs too,
        # but not reliably: nothing stops two devices sharing a grid.
        "output_device": str(params.get("output_device", "")).strip().lower(),
        # Neither of these is reachable from the viewer today, and "shape" cannot
        # change the picture while a renderer is built from one file passed twice.
        # Keyed anyway: a key that is right only because of how the caller happens
        # to behave is a trap for whoever changes the caller.
        "shape": str(params.get("shape", "after")).lower(),
        "superpositionMode": str(params.get("superpositionMode", "outline")).lower(),
    }
    return hashlib.sha256(json.dumps(quantized, sort_keys=True).encode()).hexdigest()


def _get_quantized_cached_response(cache_key: str) -> dict[str, Any] | None:
    with quantized_render_cache_lock:
        cached = quantized_render_cache.get(cache_key)
        if cached is None:
            return None
        quantized_render_cache.move_to_end(cache_key)
        return copy.deepcopy(cached)


def _set_quantized_cached_response(cache_key: str, response: dict[str, Any]) -> None:
    with quantized_render_cache_lock:
        quantized_render_cache[cache_key] = copy.deepcopy(response)
        quantized_render_cache.move_to_end(cache_key)
        while len(quantized_render_cache) > max(1, RENDER_QUANTIZED_CACHE_MAX):
            quantized_render_cache.popitem(last=False)


def _build_preview_payload_cache_key(
    params: dict[str, Any], model_stem: str, pixel_width: int, pixel_height: int
) -> str:
    fp_keys = (
        "view",
        "zoom",
        "depth",
        "renderMode",
        "projectionMode",
        "mode",
        "orientation",
        "camera_center",
        "world_camera_center",
        "compose_scrollbar",
        "compose_cursor", # compose cursor parameters added to preview payload cache key
        "cursor_col",
        "cursor_row",
        "cursor_state",
        "compose_slicegraph",
        "show_view_info_box",
        "show_origin_marker",
        "show_axis_letters",
        "show_ruler",
        "ruler_unit",
        "slicegraph_locked",
        "slicegraph_view",
        "slicegraph_depth",
        "slicegraph_mode",
        "shape",
        "superpositionMode",
    )
    fp_dict = {k: params.get(k) for k in fp_keys}
    fp_dict["model_stem"] = model_stem
    fp_dict["pixel_width"] = int(pixel_width)
    fp_dict["pixel_height"] = int(pixel_height)
    return hashlib.sha256(json.dumps(fp_dict, sort_keys=True).encode()).hexdigest()


def _get_preview_payload_cached(cache_key: str) -> np.ndarray | None:
    with preview_payload_cache_lock:
        cached = preview_payload_cache.get(cache_key)
        if cached is None:
            return None
        preview_payload_cache.move_to_end(cache_key)
        return cached.copy()


def _set_preview_payload_cached(cache_key: str, payload: np.ndarray) -> None:
    with preview_payload_cache_lock:
        preview_payload_cache[cache_key] = payload.copy()
        preview_payload_cache.move_to_end(cache_key)
        while len(preview_payload_cache) > max(1, PREVIEW_PAYLOAD_CACHE_MAX):
            preview_payload_cache.popitem(last=False)


def _render_braille_payload_at_size(
    params: dict[str, Any], *, model_stem: str, pixel_width: int, pixel_height: int
) -> np.ndarray:
    engine = get_or_create_renderer(model_stem)
    out_guard, err_guard = _renderer_stdio_guard()
    with render_lock:
        with out_guard, err_guard:
            result = engine.render(
                params, screen_size=[max(1, int(pixel_width)), max(1, int(pixel_height))]
            )
    return _to_braille_payload(result.image)


def _get_braille_payload_at_size(
    params: dict[str, Any], *, model_stem: str, pixel_width: int, pixel_height: int, use_cache: bool = True
) -> np.ndarray:
    if not use_cache:
        return _render_braille_payload_at_size(
            params,
            model_stem=model_stem,
            pixel_width=pixel_width,
            pixel_height=pixel_height,
        )

    cache_key = _build_preview_payload_cache_key(
        params,
        model_stem=model_stem,
        pixel_width=pixel_width,
        pixel_height=pixel_height,
    )
    cached = _get_preview_payload_cached(cache_key)
    if cached is not None:
        return cached

    payload = _render_braille_payload_at_size(
        params,
        model_stem=model_stem,
        pixel_width=pixel_width,
        pixel_height=pixel_height,
    )
    _set_preview_payload_cached(cache_key, payload)
    return payload


def _render_response(params: dict[str, Any], *, source: str) -> dict[str, Any]:
    """Render, send to braille display, and build JSON response dict."""
    _refresh_model_list_if_stale()
    model_stem = _resolve_model_stem(params.get("model", params.get("current_model")))
    # A client that names a target pixel size used to cost two full renders per
    # interaction: one at the default grid, whose payload only fed telemetry, and
    # a second at the device size that actually reached the display. Render once
    # at the size the client asked for and let it serve both.
    #
    # The Monarch used to be excluded here, on the grounds that its cell packing
    # assumes the default grid. It does, and it still gets it: a Monarch is 48
    # cells by 10 lines and a braille cell is 2x4 pixels, so its size *is* 96x40.
    # Excluding it was also counterproductive, because leaving render_size unset
    # is precisely what sent it down the second-render path it was meant to avoid.
    render_size = _target_grid(params)

    rendered, bbox, braille_payload, render_result, extent_mm = _render_and_send(
        params, source=source, model_stem=model_stem, render_size=render_size
    )

    # What the previews show is the payload that reaches the display, so the two
    # cannot describe different things. There is no second render to reconcile:
    # the frame was drawn at the requested size in the first place.
    preview_payload = braille_payload

    if render_size is not None:
        # Seed the shared cache so the follow-up /render/dotpad-hex request for
        # the same size is a lookup rather than another render.
        _set_preview_payload_cached(
            _build_preview_payload_cache_key(
                params,
                model_stem=model_stem,
                pixel_width=render_size[0],
                pixel_height=render_size[1],
            ),
            braille_payload,
        )
    session_id = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE)) if has_request_context() else None
    # A render the tutorial asked for is a pose a lesson set, not something the
    # person chose to look at, so it stays out of the usage analytics. Only
    # this row is skipped: the braille log and the study's own record are
    # unchanged, and a demo request still reaches the null recorder for them.
    if not (has_request_context() and tutorial.is_tutorial_request(request)):
        recording.current().render(
            session_id=session_id,
            view=str(params.get("view", "")),
            render_mode=str(params.get("renderMode", "")),
            depth=float(params.get("depth", 0)),
            zoom=float(params.get("zoom", 0)),
            layout_mode=str(params.get("mode", "single")),
            input_source=source,
        )

    _save_print_if_requested(params, render_result, rendered)

    response: dict[str, Any] = {
        "status": "success",
        "image_base64": _img_to_base64_png(preview_payload),
        "image_shape": list(preview_payload.shape),
        # Which model this is, so the viewer's list and status bar can always
        # name the model actually on the display.
        "model": model_stem,
        "model_list": _visible_model_names(),
        # Where this render ended up looking, so the window that asked can send
        # it back next time. This is what keeps a pan inside the window that
        # made it: the renderer no longer remembers, and must not.
        "camera_center": render_result.camera_center,
        # Whether the object is fully outside the viewport this render settled
        # on, and if so which way(s) to pan to bring it back (#153). Up to two
        # entries -- an object out on both axes needs both a horizontal and a
        # vertical pan. Same per-window reasoning as camera_center above.
        "object_out_of_frame": render_result.object_out_of_frame,
        "pan_guidance_directions": render_result.pan_guidance_directions,
    }
    if bbox is not None:
        response["bbox"] = bbox
    # The object's extent in millimetres, so the viewer can say where the slice
    # is (#264). None when the model's unit is not known (#234).
    response["bounds_mm"] = extent_mm
    # Where the origin landed on this frame, across from the left edge and up
    # from the bottom, as fractions of the display: what "," and "." say
    # (#235 review). Absent when the layout has no single view to place it in.
    if render_result.origin_display is not None:
        response["origin_display"] = [float(value) for value in render_result.origin_display]
    # What the scale ruler drew, or why not (#265); only for a request that asked.
    if render_result.ruler is not None:
        response["ruler"] = render_result.ruler
    # Only meaningful for a request that actually asked for the slice graph:
    # slicegraph_ready otherwise carries whatever a previous request left it at,
    # which would misreport for one that wasn't building a graph. The render just
    # done cached this model's engine, so reading the flag is a lookup, not a build.
    if params.get("compose_slicegraph"):
        with models_lock:
            engine = renderers_by_model.get(str(_path_for_stem(model_stem)))
        if engine is not None and not getattr(engine, "slicegraph_ready", True):
            response["slicegraph_ready"] = False
    if str(params.get("output_device", "")).strip().lower() == "monarch_hid":
        cells = _pixels_to_braille_cells(braille_payload, lines=_MONARCH_LINES, cols=_MONARCH_COLS)
        response["monarch_cells_hex"] = cells.hex()
    return response


def initialize_default_braille_render() -> None:
    _log("Preparing initial render...", force=True)

    try:
        merged_params, model_stem, _is_pan_request, _fingerprint = _prepare_render_params(dict(DEFAULT_RENDER_PARAMS))
        rendered, _, _, _, _ = _render_and_send(merged_params, source="startup", model_stem=model_stem)
        _log(f"Initial render ready: shape={tuple(rendered.shape)}", force=True)
    except Exception as error:
        _log(f"Initial render failed: {error}", force=True)


def open_viewer_in_browser(port: int = 6969) -> None:
    # A demo station opens on /demo, so nobody has to remember to type it and
    # nobody can land on the recording viewer by opening the shortcut. Anywhere
    # else the viewer is the site's own address (#232).
    path = "/demo" if DEMO_ONLY else "/"
    url = f"http://localhost:{port}{path}"
    try:
        webbrowser.open(url, new=1)
        _log(f"Opened viewer: {url}", force=True)
    except Exception as error:
        _log(f"Could not open viewer in browser: {error}", force=True)


# ---------------------------------------------------------------------------
# Recording: the single injection point
#
# Everything below that could later say what somebody did goes through
# recording.current(). There is deliberately no `if demo:` at any of those call
# sites -- the object they get back is the whole difference. See app/recording.py.
# ---------------------------------------------------------------------------

if DEMO_ONLY:
    # No handles are constructed at all: this process has no analytics module,
    # no log path and no cookie writer to reach for.
    #
    # The same instance the per-request binding uses, so that on a demo station
    # the count of writes that did not happen is one number rather than two --
    # /demo/status reports it, and a reading that only covered half the requests
    # would be worse than no reading.
    recording.install(recording.null_recorder())
else:
    recording.install(
        recording.PersistentRecorder(
            analytics=db,
            braille_writer=_write_braille_event,
            study_render_writer=studies_engine.record_render_for_request,
            print_writer=_write_print_render,
            cookie_writer=_attach_session_cookie,
        )
    )


# Paths a demo client has no business on. /studies writes durable state that
# does not pass through the recorder -- it allocates participant identifiers and
# opens session logs -- so there the recorder swap is not the whole answer and
# the request is refused outright.
#
# On a station launched with CAD_A11Y_DEMO=1 the study routes do not exist at
# all, which is the stronger guarantee. This closes the same door on a server
# that is serving both, where a demo page shares an origin with a study session.
#
# /api is closed too. It only describes itself today, but the routes coming to
# it take models in from other tools, and a demo station takes nothing in (#244
# review).
#
# /usage is the usage report: it shows what other people did with the viewer.
_CLOSED_TO_DEMO = ("/studies", "/api")
# By path, not request.blueprint: a method the route does not take fails routing,
# which leaves the blueprint unset.
_USAGE_PATHS = frozenset(
    rule.rule
    for rule in app.url_map.iter_rules()
    if rule.endpoint.startswith(usage_routes.usage_bp.name + ".")
)


@app.before_request
def _bind_recorder_for_request():
    """Bind demo requests to the null recorder before any handler runs.

    Ordinary requests are left alone and fall through to the process recorder,
    which on a demo station is itself null. Binding here rather than in each
    handler is what makes a handler added later safe by default.
    """
    if not recording.request_is_demo(request):
        return None
    recording.bind_null()

    path = request.path
    if path in _USAGE_PATHS or any(
        path == closed or path.startswith(closed + "/") for closed in _CLOSED_TO_DEMO
    ):
        return jsonify(
            {
                "status": "error",
                "message": "Not available in demo mode.",
            }
        ), 404
    return None


@app.before_request
def _bound_the_request():
    """Rate limits, and a small body everywhere a file is not expected."""
    endpoint = request.endpoint or ""
    limiter = limits.RATE_LIMITS.get(endpoint)
    # The panel routes check the same token as sign-in does.
    if limiter is None and endpoint.startswith("studies.") and request.headers.get("X-Study-Token"):
        limiter = limits.RATE_LIMITS["study_token_header"]
    if limiter is not None:
        wait = limiter.wait_for(limits.client_key(request))
        if wait:
            response = jsonify({"status": "error", "message": "Too many requests. Try again shortly."})
            return response, 429, {"Retry-After": str(int(wait))}
    if request.endpoint != "upload_model":
        request.max_content_length = limits.MAX_JSON_BYTES
        if (request.content_length or 0) > limits.MAX_JSON_BYTES:
            return jsonify({"status": "error", "message": "Request body too large."}), 413
    return None


# ---------------------------------------------------------------------------
# The demo endpoint
# ---------------------------------------------------------------------------

# The models the demo chooser offers: the six the comparison study compared, each
# pair's original then its edited version. Listed here rather than read from the
# study, which has finished: the demo goes on offering them, and a future study's
# choice of models is not a reason for the demo's to change.
DEMO_MODEL_STEMS: tuple[str, ...] = (
    "pencil_holder_2x2",
    "pencil_holder_2x3",
    "cane_tip_hook",
    "cane_tip_fitted",
    "lego_2x3",
    "lego_2x4",
)


def _demo_model_stems() -> list[str]:
    """The models the demo chooser offers. The onboarding mug is deliberately not
    here: the ask was for the six objects under comparison."""
    return list(DEMO_MODEL_STEMS)


@app.route("/demo", methods=["GET"])
def demo_view():
    """Exploration with nothing recorded, at its own address.

    Same HTML as /viewer, so every control -- depth, the U/O/I/K/J/L rotation
    cluster, R for render mode, the display's own buttons -- is the one that has
    always been there. What differs is decided in three places and nowhere else:

    * ``before_request`` above bound this request, and every request the page
      makes, to the null recorder;
    * ``static/js/demo-bootstrap.js`` replaces the browser's own persistence and
      network transports before the application's code runs;
    * ``viewer.js`` refuses to start on this path if that shim did not run.

    There is no consent flow, no onboarding, no task sequence and no facilitator
    panel here: those live under /studies, which a demo station does not register
    at all.
    """
    return send_file(REPO_ROOT / "accessible-3d-viewer.html")


@app.route("/demo/status", methods=["GET"])
def demo_status():
    """What the page's indicator reads, and what to show a host who asks.

    Deliberately answerable from the running app rather than from the source. It
    reports the recorder this very request resolved to, so it cannot say
    "recording off" while some other code path is on: it is the same
    ``recording.current()`` every write goes through.
    """
    recorder = recording.current()
    return jsonify(
        {
            "demo": True,
            "recording": bool(recorder.records),
            "recorder": recorder.name,
            "process_demo_only": recording.demo_only_process(),
            "study_routes_registered": any(
                str(rule).startswith("/studies") for rule in app.url_map.iter_rules()
            ),
            # Counts calls that reached the null recorder and wrote nothing. Zero
            # is normal on a freshly opened page; it climbs as somebody explores,
            # and it is the count of writes that did *not* happen.
            "suppressed_writes": getattr(recorder, "writes", 0),
            # The stems the demo chooser is limited to, DEMO_MODEL_STEMS.
            #
            # This filters what the page displays. It does not change where
            # models are loaded from, what the server will render, or what an
            # upload does; anything not in this list is simply not offered.
            "models": _demo_model_stems(),
        }
    ), 200


@app.route("/viewer", methods=["GET"], strict_slashes=False)
def serve_viewer():
    """Serve the main HTML viewer. The site's address serves it too (home); this
    stays for the links, bookmarks and CI steps that name /viewer, with or
    without a trailing slash.

    No session cookie or DB row is created here. Under GDPR/ePrivacy even an
    anonymous persistent identifier requires prior consent, so the session is
    established only once the user answers the consent dialog (POST /session/identify).
    """
    return send_file(REPO_ROOT / "accessible-3d-viewer.html")


@app.route("/workshop", methods=["GET"])
def workshop():
    """The simplified viewer (viewer.js renders it in simplified mode)."""
    if request.args.get("model"):
        return send_file(REPO_ROOT / "accessible-3d-viewer.html")
    return redirect("/", code=302)


@app.route("/", methods=["GET"])
def home():
    """The site's address is the viewer (#232).

    It used to answer with a hand-written list of endpoints, so the first thing
    anyone following a link saw, and heard read out a line at a time, was raw
    JSON naming routes the release keeps out of sight. The list had also drifted
    from the routes that exist. Maintainers can list every route with
    `flask --app app.server routes`; the API tools integrate with is described
    at /api/v1/openapi.json.

    Served here rather than redirected to /viewer, so there is no extra hop and
    no second entry in the history (#244 review). Nothing in the page depends on
    being at /viewer: the scripts compare the path only with /studies/<slug>,
    /demo and /workshop, and the tutorial starts by itself at / as at /viewer.
    A demo station sends its address to /demo instead, the page that records
    nothing and says so, as open_viewer_in_browser does.
    """
    if DEMO_ONLY:
        query = request.query_string.decode("utf-8", "replace")
        return redirect("/demo" + (f"?{query}" if query else ""), code=302)
    return serve_viewer()


@app.route("/health", methods=["GET"])
def health():
    """Report whether this deployment is configured and working correctly.

    Exists so the servers can be checked without shell access to them, which we
    do not have. Everything here is something that has actually broken in
    production: the database the app could not open during the 2026-07-22
    outage, and the storage layout that made uploads public and emptied the
    model list (#102).

    Deliberately reports counts and booleans only, never paths, filenames or
    model names, so it is safe to expose on a public deployment.
    """
    _refresh_model_list_if_stale()

    # Cached: this endpoint is unauthenticated by design and polled every 30s by
    # the container healthcheck, and each probe writes and unlinks a file.
    #
    # "logs" deliberately checks STUDY_LOG_DIR, the real directory, and not the
    # resolved BRAILLE_LOG_PATH.parent. Reporting the resolved path would make
    # /health green whenever braille telemetry had fallen back to /tmp, and the
    # fallback is not equivalent: /tmp is inside the container and is discarded
    # on every redeploy, and studies write participant session logs under
    # data/logs/studies with no fallback at all, so they fail outright while the
    # deployment still looked healthy. The entrypoint repairs the ownership that
    # made the directory unwritable, so this reports a condition that is now
    # fixable rather than one we have to live with.
    writable = {
        "models": _is_writable_directory_cached(MODEL_DIR),
        "uploads": _is_writable_directory_cached(UPLOAD_DIR),
        "renders": _is_writable_directory_cached(RENDERS_DIR),
        "logs": _is_writable_directory_cached(STUDY_LOG_DIR),
    }

    # Opening the file is the thing that failed in the 2026-07-22 outage, and it
    # is a separate question from whether the schema has been created: init_db()
    # runs from main(), so a database can be perfectly openable and still empty.
    # Conflating the two reports a healthy deployment as broken.
    try:
        with contextlib.closing(sqlite3.connect(db.DB_PATH)) as conn:
            conn.execute("SELECT 1").fetchone()
            initialised = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='sessions'"
            ).fetchone()
        database = "ok" if initialised else "uninitialised"
    except Exception:
        database = "error"

    shipped = 0
    if BUILTIN_SOURCE_DIR.is_dir():
        shipped = sum(
            1 for p in BUILTIN_SOURCE_DIR.iterdir() if p.is_file() and not p.name.startswith(".")
        )
    public_models = len(_builtin_model_stems())

    storage_separated = UPLOAD_DIR.resolve() != MODEL_DIR.resolve()
    checks = {
        # The invariant the built-in/upload distinction rests on (#102).
        "storage_separated": storage_separated,
        "builtin_models_shipped": shipped,
        "public_models": public_models,
        # Files public despite not shipping with the app: left over from before
        # uploads were separated. Not an error, but they are visible to everyone.
        "unexpected_public_models": max(0, public_models - shipped),
        "writable": writable,
        "database": database,
        # Reported so a slow first start reads as work in progress rather than a
        # hang. Deliberately not part of `healthy`: a server that is still
        # warming answers renders perfectly well, just without the head start.
        "warmup": _warmup_snapshot(),
    }

    healthy = (
        storage_separated
        and all(writable.values())
        # "uninitialised" still means the file opened, which is what the outage
        # broke. The schema appears as soon as the server's own startup runs.
        and database in ("ok", "uninitialised")
        and shipped > 0
        and public_models >= shipped
    )
    return jsonify({"status": "ok" if healthy else "degraded", "checks": checks}), (
        200 if healthy else 503
    )


@app.route("/render", methods=["POST"])
def render_view():
    try:
        t0 = time.perf_counter()
        _refresh_model_list_if_stale()
        merged_params, model_stem, is_pan_request, fingerprint = _prepare_render_params(request.get_json(silent=True))
        quantized_cache_key = _build_quantized_render_key(merged_params, model_stem)

        # A slice-graph response is not a pure function of these params: the
        # precompute it plots finishes in the background, independent of any
        # request, so identical params legitimately produce a different (correct)
        # response once that finishes. A response cached while precompute was
        # still pending would then be served forever, even once the real graph
        # was ready, because nothing here knows precompute state changed on its
        # own. Skip the cache entirely for these; the render is cheap once
        # precompute is done, so this only costs the redundant plot.
        skip_cache = bool(merged_params.get("compose_slicegraph"))

        if not skip_cache and not is_pan_request and merged_params.get("print_view") is not True:
            cached_response = _get_quantized_cached_response(quantized_cache_key)
            if cached_response is not None:
                cached_response["model_list"] = _visible_model_names()
                debug = dict(cached_response.get("debug", {}))
                debug.update(
                    {
                        "phase1_exact_cache_hit": False,
                        "phase1_quantized_cache_hit": True,
                        "phase1_total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
                    }
                )
                cached_response["debug"] = debug
                # Recorded on the cache path too: a cached response still put a
                # new image under the participant's fingers, and dropping those
                # would lose most of a fast arrow-key traversal from the record.
                recording.current().study_render(
                    {**merged_params, **model_units.slice_coordinate_fields(merged_params, cached_response.get("bounds_mm"))},
                    model_stem=model_stem, cache_hit=True,
                )
                return jsonify(cached_response), 200

        response = _render_response(merged_params, source="http_render")
        debug = dict(response.get("debug", {}))
        debug.update(
            {
                "phase1_exact_cache_hit": False,
                "phase1_quantized_cache_hit": False,
                "phase1_total_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }
        )
        response["debug"] = debug
        recording.current().study_render(
            {**merged_params, **model_units.slice_coordinate_fields(merged_params, response.get("bounds_mm"))},
            model_stem=model_stem, cache_hit=False,
        )

        # A pan is not cacheable in either direction. "move left" means move from
        # wherever this window already was, and neither key carries that starting
        # point or the verb, so the same key describes two different pictures.
        # Reads were already guarded; writes were not, so a pan stored its result
        # under the unpanned key and the next window to ask got it. The request
        # after a pan carries the new centre explicitly and caches correctly.
        cacheable = not skip_cache and not is_pan_request and merged_params.get("print_view") is not True
        if cacheable:
            _set_quantized_cached_response(quantized_cache_key, response)
        return jsonify(response), 200
    except ModelNotAvailable:
        raise  # answered by _model_not_available: a 404, not a failed render
    except Exception as error:
        _log(f"Error rendering: {error}", force=True)
        return jsonify({"status": "error", "message": limits.without_paths(str(error))}), 400


@app.route("/render/status", methods=["POST"])
def render_status():
    """Per-model async-work status — today, whether slice-graph precompute has
    finished. A cheap, render_lock-free check, deliberately separate from
    /render itself (unlike /health, this is per-model, so it can't live there:
    /health is a fixed, unauthenticated, model-name-free deployment check
    polled by infra, not something with per-viewer-session context).

    The client polls this while waiting for a locked slice graph's first real
    render (see viewer.js's scheduleSliceGraphStatusCheck). Polling /render
    itself for this would repeatedly re-run the same, non-trivial
    matplotlib/shapely-based render() under render_lock — real CPU competing
    with the very background precompute thread the poll is waiting on, which
    can starve it indefinitely under constrained CPU. This only reads a flag
    already set by the background thread; it never renders and never blocks
    on render_lock, so it cannot compete with the thing it's checking on.

    Looks the renderer up directly rather than through get_or_create_renderer,
    so calling this can't itself construct a renderer (and thus can't be the
    thing that kicks off a mesh load) for a model nobody has actually rendered
    yet — "not ready" is the correct answer for that case anyway.
    """
    data = request.get_json(silent=True) or {}
    try:
        model_stem = _resolve_model_stem(data.get("model", data.get("current_model")))
    except ModelNotAvailable:
        return jsonify({"slice_graphs_ready": False}), 200
    with models_lock:
        engine = renderers_by_model.get(str(_path_for_stem(model_stem)))
    slice_graphs_ready = bool(engine is not None and getattr(engine, "_slice_graphs_ready", False))
    return jsonify({"slice_graphs_ready": slice_graphs_ready}), 200


@app.route("/render/fit-view", methods=["POST"])
def fit_render_view():
    data = request.get_json(silent=True) or {}
    merged_params, model_stem, _, _ = _prepare_render_params(data)
    engine = get_or_create_renderer(model_stem)
    fit = engine.compute_fit_view(merged_params, screen_size=_target_grid(merged_params))
    return jsonify({"status": "success", **fit}), 200


@app.route("/models", methods=["GET"])
def models_endpoint():
    """List the built-ins and the caller's own uploads, by name.

    Read only. Selecting a model is not a server-side action: a render names the
    model it wants, so there is nothing here to set. The POST branch that used to
    write a process-wide "current model" is gone, since one window choosing a
    model would change what every other window rendered next.

    It used to list every upload on the server, with each file's absolute path.
    """
    global AVAILABLE_MODELS, MODEL_NAME_LIST

    with models_lock:
        AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
        MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
    return jsonify(
        {
            "status": "success",
            "model_list": _visible_model_names(),
        }
    ), 200


# The form viewer.js generates: "tab-" and 128 random bits in hex. Nothing else is
# accepted, because the id is what grants a tab its uploads (#237): the server
# used to take any 1 to 128 characters, which let a guessable id in, and a viewer
# from before #237 made its ids from the clock and Math.random (#243 review).
_UPLOAD_SESSION_ID_RE = re.compile(r"^tab-[0-9a-f]{32}$")

# Tracks uploaded model paths by browser-tab session id so they can be cleaned up
# when the page closes. Values are absolute path strings under UPLOAD_DIR.
uploaded_models_by_session: dict[str, set[str]] = {}
uploaded_models_lock = threading.Lock()


def _sanitize_upload_session_id(raw_value: Any) -> str | None:
    """The tab id if it is one the viewer could have made, else None."""
    if not isinstance(raw_value, str):
        return None
    value = raw_value.strip()
    return value if _UPLOAD_SESSION_ID_RE.match(value) else None


def _register_uploaded_model(session_id: str | None, model_path: Path) -> None:
    if not session_id:
        return
    resolved_upload_root = UPLOAD_DIR.resolve()
    resolved_model_path = model_path.resolve()
    try:
        resolved_model_path.relative_to(resolved_upload_root)
    except ValueError:
        return
    with uploaded_models_lock:
        session_models = uploaded_models_by_session.setdefault(session_id, set())
        session_models.add(str(resolved_model_path))


def _cleanup_uploaded_models_for_session(session_id: str | None) -> dict[str, Any]:
    if not session_id:
        return {"deleted": [], "errors": []}

    with uploaded_models_lock:
        tracked_models = uploaded_models_by_session.pop(session_id, set())

    if not tracked_models:
        return {"deleted": [], "errors": []}

    deleted: list[str] = []
    errors: list[str] = []
    upload_root = UPLOAD_DIR.resolve()
    for model_str in tracked_models:
        model_path = Path(model_str)
        try:
            resolved_model_path = model_path.resolve()
            resolved_model_path.relative_to(upload_root)
            if resolved_model_path.exists() and resolved_model_path.is_file():
                resolved_model_path.unlink()
                deleted.append(str(resolved_model_path))
        except Exception as exc:
            errors.append(f"{model_path}: {exc}")

    # The rows go with the files. Left behind, a row went on saying its session
    # owned the name, so whoever uploaded a file of that name next had it listed,
    # rendered and deletable by the first session (#243 review).
    for removed in deleted:
        recording.current().forget_file(Path(removed).name)

    # Refresh in-memory model list and invalidate caches after cleanup.
    global AVAILABLE_MODELS, MODEL_NAME_LIST
    with models_lock:
        AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
        MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
        # Only the files this tab actually removed. Dropping every renderer made
        # one visitor closing a tab reload every mesh for everyone still working.
        for removed in deleted:
            _forget_renderer(Path(removed))


    with quantized_render_cache_lock:
        quantized_render_cache.clear()
    with preview_payload_cache_lock:
        preview_payload_cache.clear()

    if deleted:
        _announce_models_changed()
    return {"deleted": deleted, "errors": errors}


UPLOAD_RETENTION_DAYS = float(os.getenv("UPLOAD_RETENTION_DAYS", "").strip() or 30)
_EXPIRY_INTERVAL = 3600.0
_last_expiry = float("-inf")


def _expire_uploads() -> int:
    """Delete uploads older than the retention period; 0 days keeps them all.

    The first run leaves a marker, and nothing counts as older than it, so
    files already on a server get the whole period from the first deploy.
    """
    global _last_expiry, AVAILABLE_MODELS, MODEL_NAME_LIST
    _last_expiry = time.monotonic()
    recorder = recording.process_recorder()
    if UPLOAD_RETENTION_DAYS <= 0 or not recorder.records or not UPLOAD_DIR.is_dir():
        return 0
    marker = UPLOAD_DIR / ".retention-started"
    try:
        if not marker.exists():
            marker.touch()
    except OSError as error:
        # /health reports an unwritable volume; it must not stop the server.
        _log(f"Upload expiry skipped: {error}", force=True)
        return 0
    cutoff = time.time() - UPLOAD_RETENTION_DAYS * 86400
    if marker.stat().st_mtime > cutoff:
        return 0
    removed: list[Path] = []
    # All under models_lock, where a new upload claims its name: freed any
    # earlier, a name could be claimed and then lose its new owner here.
    with models_lock:
        for path in UPLOAD_DIR.iterdir():
            if path.suffix.lower() not in MODEL_SUFFIXES:
                continue
            try:
                if path.stat().st_mtime > cutoff:
                    continue
                resolved = path.resolve()
                path.unlink()
            except OSError as error:
                _log(f"Could not expire upload {path.name}: {error}", force=True)
                continue
            removed.append(path)
            recorder.forget_file(path.name)
            with uploaded_models_lock:
                for paths in uploaded_models_by_session.values():
                    paths.discard(str(resolved))
            _forget_renderer(path)
        if removed:
            AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
            MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
    if not removed:
        return 0
    with quantized_render_cache_lock:
        quantized_render_cache.clear()
    with preview_payload_cache_lock:
        preview_payload_cache.clear()
    _announce_models_changed()
    return len(removed)


def _reconcile_uploads() -> dict[str, int]:
    """Make the upload directory and the ownership rows agree, at start-up.

    They drift two ways, both found in #243's review:

    * A row whose file is gone. Cleanup used to delete files and leave their rows,
      so the deployed databases hold live rows for names no file has. Marked
      deleted here; the name check in _save_and_index_stl covers any that appear
      later.
    * A file no row owns. An upload made without a cookie belongs only to its
      tab's entry in memory, which a restart forgets, so the file stayed on disk
      where nobody could see or delete it. Removed here.

    Only the upload directory, and never a built-in: if the two directories were
    ever the same, nothing is removed.
    """
    result = {"stale_rows": 0, "orphan_files": 0}
    if not recording.current().records or not UPLOAD_DIR.is_dir():
        return result

    on_disk = {
        path.name: path
        for path in UPLOAD_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in MODEL_SUFFIXES
    }
    live = db.live_upload_filenames()
    for name in live - set(on_disk):
        result["stale_rows"] += recording.current().forget_file(name)

    if UPLOAD_DIR.resolve() == _MODEL_DIR_RESOLVED:
        return result
    for name in set(on_disk) - live:
        path = on_disk[name]
        if _is_builtin(path):
            continue
        try:
            path.unlink()
            result["orphan_files"] += 1
        except OSError as error:
            _log(f"Could not remove orphaned upload {name}: {error}")
    if result["orphan_files"]:
        global AVAILABLE_MODELS, MODEL_NAME_LIST
        with models_lock:
            AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
            MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
    return result


MAX_UPLOAD_TOTAL_BYTES = limits.env_int("MAX_UPLOAD_TOTAL_MB", 2048) * 1024 * 1024
MAX_UPLOAD_FILES = limits.env_int("MAX_UPLOAD_FILES", 500)
# What one address may have stored, so that one caller cannot fill either quota.
MAX_UPLOAD_CLIENT_FILES = limits.env_int("MAX_UPLOAD_CLIENT_FILES", 100)
MAX_UPLOAD_CLIENT_BYTES = limits.env_int("MAX_UPLOAD_CLIENT_MB", 400) * 1024 * 1024
# Which address sent each upload. In memory: a restart starts every address anew.
_upload_sources: dict[str, str] = {}
# One upload is weighed and written at a time, so two cannot both take the last room.
_upload_quota_lock = threading.Lock()


class UploadsFull(Exception):
    """Keeping this upload would pass the quota."""


def _check_upload_quota(size: int, source: str) -> None:
    """Raise UploadsFull if size more bytes from source would pass a limit.
    The name being claimed is already on disk, empty."""
    count = total = from_source = files_from_source = 0
    for path in UPLOAD_DIR.iterdir():
        if path.suffix.lower() in MODEL_SUFFIXES:
            with contextlib.suppress(OSError):
                held = path.stat().st_size
                count += 1
                total += held
                # An empty file is a name just claimed, perhaps one a deleted
                # upload of this address had.
                if held and _upload_sources.get(path.name) == source:
                    from_source += held
                    files_from_source += 1
    if (
        count > MAX_UPLOAD_FILES
        or total + size > MAX_UPLOAD_TOTAL_BYTES
        or from_source + size > MAX_UPLOAD_CLIENT_BYTES
        or files_from_source >= MAX_UPLOAD_CLIENT_FILES
    ):
        raise UploadsFull()


def _save_and_index_stl(
    save_fn: Callable[[Path], Any],
    requested_name: str,
    *,
    session_id: str | None = None,
    original_name: str | None = None,
    size: int,
    source: str,
    units: str | None = None,
) -> tuple[str, Path, int]:
    """Persist an uploaded STL/STEP file and refresh the in-memory model list.

    ``save_fn(dest)`` writes the bytes to the chosen path (e.g. ``FileStorage.save``).

    Returns ``(filename, dest_path, new_index)``. Raises ``ValueError`` for a
    missing name or unsupported extension and ``UploadsFull`` past the quota;
    save/registration errors propagate.
    """
    global AVAILABLE_MODELS, MODEL_NAME_LIST

    filename = secure_filename(requested_name or "")
    if not filename:
        raise ValueError("No file selected")
    suffix = Path(filename).suffix.lower()
    if suffix not in MODEL_SUFFIXES:
        raise ValueError(f"Unsupported file type '{suffix}'. Use .stl or .step")

    target_dir = UPLOAD_DIR
    # Uniqueness is checked on the stem across BOTH directories, not just on
    # whether the destination path is free. Models are addressed by stem on the
    # wire, and the client tells built-ins apart from uploads by stem too, so an
    # upload allowed to reuse a built-in's stem would both collide and be shown
    # to every visitor. Before the storage split a plain dest.exists() sufficed,
    # because everything lived in one directory.
    # Claimed under models_lock, because the check and the write have to be one
    # step. Two uploads of the same name could otherwise both look free, both
    # rename to the same stem, and end up as two models claiming one name.
    target_dir.mkdir(parents=True, exist_ok=True)
    with models_lock:
        dest = target_dir / filename
        # A name some session still holds a live row for is taken too, file or no
        # file. A stale row would otherwise hand the new upload to its old owner;
        # the deployed servers have such rows, since cleanup used to delete files
        # without their rows (#243 review).
        if (
            dest.exists()
            or _stem_is_taken(Path(filename).stem)
            # The process's recorder, not the request's: a demo header must not
            # skip the check and hand this upload to a name's old owner.
            or (recording.process_recorder().records and db.filename_has_live_owner(filename))
        ):
            stem = Path(filename).stem
            filename = f"{stem}_{uuid.uuid4().hex[:8]}{suffix}"
            dest = target_dir / filename
        # Reserve the name before releasing the lock, so a second upload arriving
        # now sees it taken. The real bytes overwrite this immediately below.
        dest.touch()

    try:
        with _upload_quota_lock:
            _check_upload_quota(size, source)
            save_fn(dest)
            # A STEP file declares its own unit; an STL carries the one chosen for it.
            if units and suffix == ".stl":
                model_units.declare_stl_units(dest, units)
            _upload_sources[filename] = source
            for gone in [n for n in _upload_sources if not (UPLOAD_DIR / n).exists()]:
                del _upload_sources[gone]
    except Exception:
        dest.unlink(missing_ok=True)
        raise

    if session_id:
        try:
            recording.current().register_model(
                session_id,
                filename,
                original_name or filename,
                dest.stat().st_size,
                _sha256_file(dest),
            )
        except Exception as err:
            _log(f"register_model failed for {filename}: {err}")

    with models_lock:
        AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
        MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
        # Nothing to evict: this path is new, and a name collision is renamed
        # rather than overwritten, so no cached renderer can be stale. Renderers
        # are keyed by path, so the list reordering underneath them is harmless.
        new_index = next((i for i, p in enumerate(AVAILABLE_MODELS) if p == dest), 0)

    # Processed in the background, so whoever uploaded it is not also the one who
    # waits for its first render.
    enqueue_model_for_warmup(dest)
    _announce_models_changed()

    with quantized_render_cache_lock:
        quantized_render_cache.clear()
    with preview_payload_cache_lock:
        preview_payload_cache.clear()

    return filename, dest, new_index


@app.route("/upload", methods=["POST"])
def upload_model():
    """Accept an STL or STEP file upload and add it to the model list."""
    if "file" not in request.files:
        return jsonify({"status": "error", "message": "No file field in request"}), 400

    file = request.files["file"]
    if not file.filename:
        return jsonify({"status": "error", "message": "No file selected"}), 400

    upload_session_id = _sanitize_upload_session_id(
        request.form.get("upload_session_id") or request.headers.get("X-Upload-Session")
    )
    cookie_sid = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))

    size = file.stream.seek(0, os.SEEK_END)
    file.stream.seek(0)

    try:
        filename, dest, new_index = _save_and_index_stl(
            file.save,
            file.filename,
            session_id=cookie_sid,
            original_name=file.filename,
            size=size,
            source=limits.client_key(request),
            units=model_units.parse_units(request.form.get("units")),
        )
    except ValueError as err:
        return jsonify({"status": "error", "message": str(err)}), 400
    except UploadsFull:
        return jsonify(
            {"status": "error", "message": "The server has no room for more uploads. Try again later."}
        ), 507
    except Exception as error:
        _log(f"Could not save upload in '{UPLOAD_DIR}': {error}", force=True)
        return jsonify({"status": "error", "message": "Could not save the file."}), 500

    _register_uploaded_model(upload_session_id, dest)

    _log(f"Model uploaded: {filename}", force=True)
    return jsonify({
        "status": "success",
        "filename": filename,
        # The form field names the tab as well as the header does, so the new
        # upload is in the list whichever of the two the client sent.
        "model_list": _visible_model_names(upload_session_id),
        # The name is how a model is addressed. new_model_index is kept for one
        # release for anything still reading it; it is a position in a list that
        # the next upload renumbers.
        "model_stem": Path(filename).stem,
        "new_model_index": new_index,
        # The unit kept for it, which for a STEP file or an OpenSCAD export may
        # not be the one chosen; None when it is not known.
        "units": model_units.units_for(dest),
    }), 200


@app.route("/session/me", methods=["GET"])
def session_me():
    session_id = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    if not session_id:
        return jsonify({"session_id": None, "consent_given": None}), 200
    row = db.get_session(session_id)
    if not row:
        return jsonify({"session_id": None, "consent_given": None}), 200
    model_count = len(db.get_session_models(session_id))
    return jsonify(
        {
            "session_id": row["id"],
            "identifier": row["identifier"],
            "consent_given": row["consent_given"],
            "created_at": row["created_at"],
            "last_seen_at": row["last_seen_at"],
            "model_count": model_count,
        }
    ), 200


@app.route("/session/identify", methods=["POST"])
def session_identify():
    """Record the user's consent choice (and optional email), creating the session.

    This is the first point at which a session is persisted: /viewer deliberately
    does not, so no identifier is stored before the user answers the consent dialog.
    Email is validated before the row is created, so a rejected request leaves no
    orphan session behind. The response carries the persistent cad_session cookie.

    The email is a contact address and nothing more. It used to double as a key,
    so typing somebody else's address listed their uploads and let you delete
    them (#237). It is now kept apart from the session altogether, so nothing
    ties it to the usage data recorded under one, which is what lets the dialog
    call that data anonymous (#220).
    """
    data = request.get_json(silent=True) or {}
    email = data.get("email")
    consent = data.get("consent", False)

    # One check, the one db.add_contact applies too (app/email_address.py). An
    # empty field is no address rather than a wrong one.
    if email is not None and not (isinstance(email, str) and not email.strip()):
        try:
            email = email_address.normalise(email)
        except email_address.InvalidEmail as error:
            return jsonify(
                {"status": "error", "reason": error.reason, "message": email_address.message_for(error)}
            ), 400
    else:
        email = None

    session_id = _get_or_create_session_id()  # reuse a valid cookie or mint a new UUID
    recorder = recording.current()
    recorder.touch_session(session_id, data.get("entry_path"))
    recorder.identify_session(session_id, consent=bool(consent))
    if email:
        recorder.add_contact(email)

    response = jsonify({"status": "success"})
    # The cookie is a write too: it is the identifier that would survive the tab
    # closing. The null recorder returns the response untouched.
    recorder.attach_session_cookie(response, session_id)
    return response, 200


@app.route("/session/models", methods=["GET"])
def session_models():
    session_id = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    if not session_id:
        return jsonify({"models": []}), 200
    raw_models = db.get_session_models(session_id)
    # Cross-check each filename against disk; surface availability to the client.
    models = []
    for m in raw_models:
        on_disk = (UPLOAD_DIR / m["filename"]).exists()
        models.append({**m, "available": on_disk})
    return jsonify({"models": models}), 200


@app.route("/models/<filename>", methods=["DELETE"])
def delete_model(filename: str):
    session_id = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    if not session_id:
        return jsonify({"status": "error", "message": "No active session"}), 400

    safe_name = secure_filename(filename)
    if not safe_name or safe_name != filename:
        return jsonify({"status": "error", "message": "Invalid filename"}), 400

    # The null recorder would unlink the file and leave its ownership rows.
    if not recording.current().records:
        return jsonify({"status": "error", "message": "Not available in demo mode."}), 404

    if not db.session_owns_model(session_id, safe_name):
        return jsonify({"status": "error", "message": "Model not found or already deleted"}), 404

    dest = UPLOAD_DIR / safe_name
    try:
        if dest.exists():
            dest.unlink()
    except Exception as err:
        return jsonify({"status": "error", "message": limits.without_paths(f"Could not remove file: {err}")}), 500

    # Every row for the file, not only this session's, and every tab still
    # holding its path: either one left behind would claim the next upload of
    # the same name, and a tab's cleanup on closing would delete it (#243 review).
    recording.current().forget_file(safe_name)
    resolved = str(dest.resolve())
    with uploaded_models_lock:
        for paths in uploaded_models_by_session.values():
            paths.discard(resolved)

    global AVAILABLE_MODELS, MODEL_NAME_LIST
    with models_lock:
        AVAILABLE_MODELS = _discover_models() or [DEFAULT_MODEL]
        MODEL_NAME_LIST = [p.stem for p in AVAILABLE_MODELS]
        _forget_renderer(dest)
    with quantized_render_cache_lock:
        quantized_render_cache.clear()
    with preview_payload_cache_lock:
        preview_payload_cache.clear()

    _announce_models_changed()
    return jsonify({"status": "success", "filename": safe_name}), 200


@app.route("/events/track", methods=["POST"])
def track_event():
    """Record a client-side interaction event (section dwell, shortcut, device connect, etc.)."""
    session_id = _validate_session_cookie(request.cookies.get(_SESSION_COOKIE))
    data = request.get_json(silent=True) or {}
    event_type = str(data.get("event_type", "")).strip()
    if event_type not in _ALLOWED_EVENT_TYPES:
        return jsonify({"status": "error", "message": f"Unknown event_type '{event_type}'"}), 400
    event_data = data.get("event_data")
    if event_data is not None and not isinstance(event_data, dict):
        return jsonify({"status": "error", "message": "event_data must be an object"}), 400
    if event_type == "tutorial":
        event_data = tutorial.clean_event_data(event_data)
        if event_data is None:
            return jsonify(
                {"status": "error", "message": "a tutorial event needs a known action and a lesson id"}
            ), 400
    if event_data and len(json.dumps(event_data)) > limits.MAX_EVENT_DATA_BYTES:
        return jsonify({"status": "error", "message": "event_data is too large"}), 413
    recording.current().page_event(session_id, event_type, event_data)
    return jsonify({"status": "success"}), 200


@app.route("/uploads/cleanup", methods=["POST"])
def cleanup_uploaded_models():
    payload = request.get_json(silent=True) or {}
    # From the body or the header, never the address, for the reason in
    # _request_upload_session_id.
    upload_session_id = _sanitize_upload_session_id(
        payload.get("upload_session_id")
        or request.form.get("upload_session_id")
        or request.headers.get("X-Upload-Session")
    )
    if not upload_session_id:
        return jsonify({"status": "error", "message": "Missing upload_session_id"}), 400

    result = _cleanup_uploaded_models_for_session(upload_session_id)
    return jsonify(
        {
            "status": "success",
            "deleted_count": len(result["deleted"]),
            "error_count": len(result["errors"]),
        }
    ), 200


@app.route("/events", methods=["GET"])
def sse_events():
    """Server-Sent Events stream for hardware state changes (WitMotion IMU, Slider).

    Replaces 1-second polling for hardware input — events are pushed immediately
    when device state changes, reducing perceived latency from ~1000 ms to ~10 ms.
    """
    # Nothing that depends on who is asking. The first message used to be the
    # caller's model list, which meant the tab id rode in the stream's address,
    # into access logs (#243 review). The list comes from /get_data and /render,
    # which send the id in a header.
    initial: dict[str, Any] = {}
    client = limits.client_key(request)
    if not limits.STREAMS.take(client):
        return jsonify({"status": "error", "message": "Too many open streams."}), 503

    # Read now: the generator runs after this returns.
    environ = request.environ

    def generate():
        client_queue = _queue_module.Queue(maxsize=20)
        with _sse_clients_lock:
            _sse_clients.append(client_queue)
        try:
            # Send current state immediately on connect so the client is in sync.
            yield f"data: {json.dumps(initial)}\n\n"
            yield from sse.messages(client_queue, environ)
        finally:
            with _sse_clients_lock:
                if client_queue in _sse_clients:
                    _sse_clients.remove(client_queue)

    response = Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
    # On close, not in generate(): a generator never started runs no finally.
    response.call_on_close(lambda: limits.STREAMS.give_back(client))
    return response


@app.route("/get_data", methods=["GET"])
def get_data():
    # Every open viewer polls this, so a file added or removed behind the app's
    # back is noticed here even when nobody is rendering.
    _refresh_model_list_if_stale()
    if time.monotonic() - _last_expiry >= _EXPIRY_INTERVAL:
        _expire_uploads()
    with models_lock:
        payload = {
            "status": "success",
            "model_list": _visible_model_names(),
            "builtin_model_stems": _builtin_model_stems(),
        }
    return jsonify(payload), 200


@app.route("/render/export-source", methods=["POST"])
def render_export_source():
    """Render a high-fidelity tactile source image for export workflows.

    This endpoint intentionally avoids sending anything to braille hardware.
    """
    try:
        params = request.get_json(silent=True) or {}
        merged_params = dict(DEFAULT_RENDER_PARAMS)
        merged_params.update(params)
        merged_params["view"] = str(merged_params.get("view", "")).lower()
        merged_params["print_view"] = False
        merged_params["show_ruler"] = False  # same reason as _make_hifi_preview
        # The client names the model on this request too. It used to be ignored,
        # so an export handed back whatever model the server-wide value happened
        # to hold: you could export somebody else's model.
        export_stem = _resolve_model_stem(
            merged_params.get("model", merged_params.get("current_model"))
        )

        export_width = min(
            _coerce_positive_int(params.get("export_width", 1000), 1000), limits.MAX_IMAGE_PIXELS
        )

        engine = get_or_create_renderer(export_stem)

        aspect_ratio = float(DEFAULT_SCREEN_SIZE[1]) / float(DEFAULT_SCREEN_SIZE[0])
        export_height = max(1, int(round(export_width * aspect_ratio)))
        with render_lock:
            out_guard, err_guard = _renderer_stdio_guard()
            with out_guard, err_guard:
                result = engine.render(
                    merged_params, screen_size=[export_width, export_height]
                )

        tactile_payload = _to_braille_payload(result.image)
        response = {
            "status": "success",
            "message": "Export source render complete",
            "image_shape": list(tactile_payload.shape),
            "image_base64": _img_to_base64_png(tactile_payload),
            "export_width": export_width,
            "export_height": export_height,
        }
        return jsonify(response), 200
    except ModelNotAvailable:
        raise  # answered by _model_not_available: a 404, not a failed render
    except Exception as error:
        _log(f"Error rendering export source: {error}", force=True)
        return jsonify({"status": "error", "message": limits.without_paths(str(error))}), 400


@app.route("/render/preview", methods=["POST"])
def render_preview():
    """Render only the high-fidelity browser preview.

    This endpoint avoids braille-device work so the main tactile render can
    return immediately and the preview can be fetched afterward.
    """
    try:
        _refresh_model_list_if_stale()
        merged_params, model_stem, is_pan_request, _fingerprint = _prepare_render_params(request.get_json(silent=True))
        preview_width = min(
            _coerce_positive_int(merged_params.get("preview_width", 800), 800), limits.MAX_IMAGE_PIXELS
        )
        use_cache = (
            not is_pan_request
            and merged_params.get("print_view") is not True
            # See render_view(): a slice-graph output is time-dependent
            # (precompute finishes on its own), so it must not be cached.
            and not merged_params.get("compose_slicegraph")
        )
        preview_b64, preview_shape = _make_hifi_preview(
            merged_params,
            model_stem,
            preview_width=preview_width,
            use_cache=use_cache,
        )
        return jsonify(
            {
                "status": "success",
                "render_preview_base64": preview_b64,
                "render_preview_shape": preview_shape,
            }
        ), 200
    except ModelNotAvailable:
        raise  # answered by _model_not_available: a 404, not a failed render
    except Exception as error:
        _log(f"Error rendering preview: {error}", force=True)
        return jsonify({"status": "error", "message": limits.without_paths(str(error))}), 400


@app.route("/render/dotpad-hex", methods=["POST"])
def render_dotpad_hex():
    """Return the current render as a DotPad-compatible hex string.

    The hex string can be passed directly to the DotPad Web SDK's
    ``displayGraphicData(hexString)`` method.
    """
    try:
        params = request.get_json(silent=True) or {}
        merged_params, model_stem, is_pan_request, _fingerprint = _prepare_render_params(params)

        # Use device-reported cell grid if provided; fall back to DotPad 300A defaults.
        dotpad_cols = max(1, min(int(params.get("dotpad_cols", _DOTPAD_COLS)), 128))
        dotpad_rows = max(1, min(int(params.get("dotpad_rows", _DOTPAD_LINES)), 64))
        total_cells = dotpad_cols * dotpad_rows
        # Each braille cell is 2 px wide × 4 px tall.
        pixel_width  = dotpad_cols * 2
        pixel_height = dotpad_rows * 4

        use_cache = (
            not is_pan_request
            and merged_params.get("print_view") is not True
            # See render_view(): a slice-graph output is time-dependent
            # (precompute finishes on its own), so it must not be cached.
            and not merged_params.get("compose_slicegraph")
        )
        braille_payload = _get_braille_payload_at_size(
            merged_params,
            model_stem=model_stem,
            pixel_width=pixel_width,
            pixel_height=pixel_height,
            use_cache=use_cache,
        )
        cells = _pixels_to_braille_cells_dotpad(
            braille_payload, lines=dotpad_rows, cols=dotpad_cols,
        )
        cell_bytes = cells[:total_cells].ljust(total_cells, b"\x00")
        hex_string = cell_bytes.hex().upper()

        return jsonify({
            "status": "success",
            "dotpad_graphic_hex": hex_string,
            "cell_count": total_cells,
        }), 200
    except ModelNotAvailable:
        raise  # answered by _model_not_available: a 404, not a failed render
    except Exception as error:
        _log(f"Error rendering DotPad hex: {error}", force=True)
        return jsonify({"status": "error", "message": limits.without_paths(str(error))}), 400


@app.route("/static/js/<path:filename>", methods=["GET"])
def serve_static_js(filename):
    """Serve JavaScript files from the static/js directory."""
    response = send_from_directory(REPO_ROOT / "static" / "js", filename, mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.route("/static/css/<path:filename>", methods=["GET"])
def serve_static_css(filename):
    """Serve CSS files from the static/css directory."""
    response = send_from_directory(REPO_ROOT / "static" / "css", filename, mimetype="text/css")
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.teardown_appcontext
def _close_thread_db_connections(_error) -> None:
    """Each request's database connections end with it. Waitress reuses its
    threads, so connections kept per thread held file descriptors, up to two per
    database per thread, and any transaction left open, into later requests."""
    db.close_thread_connections()
    for served in studies_registry.runtimes():
        served.store.close_thread_connection()


# Production runs under waitress, not Flask's development server (#211). A viewer
# tab holds one thread for its /events stream, and a study participant's page two
# (/events and the study's /stream), for as long as the page is open and until
# waitress sees its connection close. Once every thread holds a stream, every
# other request waits, /health included. So the pool is every stream the limits
# in limits.py let open at once, and 112 threads more for the control panels,
# which those limits leave out, and for ordinary requests. A render waiting for
# render_lock holds a thread too. A parked thread costs little.
SERVER_THREADS = limits.STREAMS.total + limits.STUDY_STREAMS.total + 112
SERVER_OPTIONS = {
    "threads": SERVER_THREADS,
    # Pages keep streams open and poll on other connections. Past the limit, new
    # connections wait in the listen backlog rather than being refused.
    "connection_limit": 4 * SERVER_THREADS,
    # Apache ends TLS and says so in X-Forwarded-Proto, which is what gives the
    # session and study panel cookies Secure. Waitress drops proxy headers unless
    # told to keep them; the development server passed them through.
    "clear_untrusted_proxy_headers": False,
    # select() cannot wait on a descriptor numbered 1024 or more, and waitress's
    # loop dies of it. poll() has no such limit.
    "asyncore_use_poll": True,
    # Read ahead on a connection while its request runs, so a page that closes
    # frees its stream's thread then, not two heartbeats (up to 75 s) later.
    "channel_request_lookahead": 1,
    # Waitress stores a whole body before the app sees it, on disk past 512 KB,
    # for every open connection. This bounds that to 1 MB past Flask's limit, so a
    # body just over Flask's limit still gets Flask's 413 and anything larger gets
    # waitress's.
    "max_request_body_size": app.config["MAX_CONTENT_LENGTH"] + 1024 * 1024,
}


def main() -> int:
    # One station per process, so three stations on one machine need three ports.
    # See the demo section of the README.
    port = int(os.getenv("PORT", "6969") or "6969")
    _log(f"Server starting on http://localhost:{port}", force=True)
    _log(f"Model directory: {MODEL_DIR}", force=True)
    _log(f"Upload directory: {UPLOAD_DIR}", force=True)
    _log(f"Upload directory writable: {_is_writable_directory(UPLOAD_DIR)}", force=True)
    _log(f"Models found: {len(AVAILABLE_MODELS)}", force=True)
    _log("Endpoints: POST /render, GET /get_data", force=True)

    if DEMO_ONLY:
        # Said loudly, at the top, because it is the thing to check before letting
        # anybody sit down at this station.
        _log("", force=True)
        _log("=" * 60, force=True)
        _log("DEMO STATION - RECORDING IS OFF", force=True)
        _log("  Nothing is written: no databases, no logs, no cookies.", force=True)
        _log(f"  Open: http://localhost:{port}/demo", force=True)
        _log(f"  Confirm: http://localhost:{port}/demo/status", force=True)
        _log("  The study endpoints are not served by this process.", force=True)
        _log(f"  Scratch (deleted on exit): {demo_scratch_dir()}", force=True)
        _log("=" * 60, force=True)
        _log("", force=True)
    else:
        _log(f"Braille send logs: {BRAILLE_LOG_PATH}", force=True)
    if QUIET_MODE:
        _log("Output mode: quiet (set SERVER_VERBOSE=1 for debug logs)", force=True)

    db.init_db()
    if not DEMO_ONLY:
        _expire_uploads()
        reconciled = _reconcile_uploads()
        if any(reconciled.values()):
            _log(
                f"Uploads reconciled: {reconciled['stale_rows']} row(s) for missing files "
                f"marked deleted, {reconciled['orphan_files']} unowned file(s) removed",
                force=True,
            )
    # Each study has a database of its own, separate from the analytics one, so
    # a session that cannot be re-run is never at the mercy of a change to
    # product telemetry. They were opened when the registry loaded; this says
    # which studies are served and which definitions were refused.
    for message in STUDY_LOAD_MESSAGES or ["No studies are served by this process."]:
        _log(message, force=True)
    if not DEMO_ONLY:
        _log(usage_routes.start_message(), force=True)
    # Backgrounded rather than awaited: this used to run before app.run(), so
    # nothing -- not even /health -- answered until the first default-params
    # render finished. A cold model's mesh load and slice precompute is easily
    # several seconds, which is several seconds the whole site was down for on
    # every restart for no reason a visitor should ever wait on. The render
    # path already builds a renderer on demand if this hasn't finished yet, the
    # same fallback a model that missed warmup entirely already relies on.
    threading.Thread(
        target=initialize_default_braille_render, name="cad-initial-render", daemon=True
    ).start()
    start_model_warmup()
    open_viewer_in_browser(port)

    _log("Ready.", force=True)
    serve(app, host="0.0.0.0", port=port, **SERVER_OPTIONS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())