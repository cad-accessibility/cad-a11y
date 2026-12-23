"""x+ is the view from +X, as z+ is the view from +Z (#268).

Before #268 the X pair was the other way round: x- was OpenSCAD's Right, the
view from +X. The swap is a rename only, so each X token has to draw the side
it names in every layout, and a page loaded before the deploy, which still
sends the old tokens, has to get the picture it asked for.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest
import trimesh

import app.cad_comparison_lib as lib
import app.db as db_module
from app import server
from app.cad_comparison_lib import CADComparisonRenderer
from app.server import app as flask_app
from app.x_view import x_side

ROOT = Path(__file__).resolve().parents[1]

# The bases the viewer sends for the two X views (static/js/viewer.js VIEW_BASIS).
FROM_PLUS_X = {"scheme": "basis-v1", "forward": [1, 0, 0], "up": [0, 0, 1], "right": [0, 1, 0]}
FROM_MINUS_X = {"scheme": "basis-v1", "forward": [-1, 0, 0], "up": [0, 0, 1], "right": [0, -1, 0]}

LAYOUTS = {
    "single": {"mode": "single"},
    "side-by-side": {"mode": "side-by-side"},
    "slice-graph": {"mode": "single", "compose_scrollbar": False, "compose_slicegraph": True},
}


@pytest.fixture(scope="module")
def renderer(tmp_path_factory):
    """A block with a post near +X/+Y and a step near -Y, so the views from +X
    and -X are different pictures, not mirror images of one. Its slice data is
    computed first, so the slice graph is the real one and not the placeholder."""
    parts = [
        trimesh.creation.box(bounds=[[0, 0, 0], [40, 24, 12]]),
        trimesh.creation.box(bounds=[[30, 16, 12], [38, 22, 30]]),
        trimesh.creation.box(bounds=[[2, 0, 12], [14, 6, 18]]),
    ]
    folder = Path(tmp_path_factory.mktemp("asym"))
    path = folder / "asym.stl"
    path.write_text(trimesh.exchange.stl.export_stl_ascii(trimesh.util.concatenate(parts)))
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("CAD_A11Y_PRECOMPUTE_DIR", str(folder))
        made = CADComparisonRenderer(str(path), str(path))
        made.start_background_slice_precompute()
        assert made._precompute_done.wait(120), "slice precompute did not finish"
    return made


def _image(renderer, view, layout, orientation=None):
    params = {"view": view, "depth": 30, "renderMode": "Cut", "zoom": 0, **LAYOUTS[layout]}
    if orientation is not None:
        params["orientation"] = orientation
    image = renderer.render(params, screen_size=[60, 40]).image
    assert renderer.slicegraph_ready, "drew the placeholder slice graph"
    return image


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("token,basis", [("x+", FROM_PLUS_X), ("x-", FROM_MINUS_X)])
def test_each_x_token_draws_the_side_it_names(renderer, layout, token, basis):
    """The token alone gives the same picture as the token with the basis of the
    side it names. Before #268, x+ alone drew the view from -X."""
    assert np.array_equal(_image(renderer, token, layout), _image(renderer, token, layout, basis))


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_two_x_views_are_different_pictures(renderer, layout):
    assert not np.array_equal(_image(renderer, "x+", layout), _image(renderer, "x-", layout))


def test_the_renderer_names_x_plus_right_and_x_minus_left(renderer):
    assert renderer._map_view_name("x+") == "right"
    assert renderer._map_view_name("x-") == "left"


@pytest.mark.parametrize("view,legend,cut", [
    ("x+", "bottom", "right"),
    ("x-", "top", "left"),
    ("y-", "right", "front"),
    ("y+", "left", "back"),
])
def test_side_by_side_shows_the_same_pair_as_before(renderer, monkeypatch, view, legend, cut):
    """Right has Bottom beside it and Left has Top, as before #268; Front and Back
    have Right and Left. The orientation does not reach the companion panel, so
    only its view key says which it is."""
    seen = []
    real = lib.get_side_view

    def spy(shape, bbox, cut_depth, view_key_legend, view_key_cut, *args, **kwargs):
        seen.append((view_key_legend, view_key_cut))
        return real(shape, bbox, cut_depth, view_key_legend, view_key_cut, *args, **kwargs)

    monkeypatch.setattr(lib, "get_side_view", spy)
    _image(renderer, view, "side-by-side")
    assert seen == [(legend, cut)]


def _js_object(path, pattern):
    source = (ROOT / path).read_text(encoding="utf-8")
    block = re.search(pattern, source, re.DOTALL)
    assert block, f"{pattern} not found in {path}"
    return dict(re.findall(r"'?([xyz][+-]?)'?\s*:\s*'([xyz][+-])'", block.group(1)))


def test_the_viewers_panel_labels_name_the_servers_side_by_side_pair():
    labels = _js_object("static/js/viewer.js", r"const legendFromSlice = \{(.*?)\};")
    assert labels == lib.SIDE_BY_SIDE_COMPANION


# What a person hears for the view looking from each side (OpenSCAD's names).
SPOKEN = {
    (1, 0, 0): ("Right", "the right", "right"), (-1, 0, 0): ("Left", "the left", "left"),
    (0, 1, 0): ("Back", "the back", "back"), (0, -1, 0): ("Front", "the front", "front"),
    (0, 0, 1): ("Top", "above", "above"), (0, 0, -1): ("Bottom", "below", "below"),
}


def test_every_name_the_viewer_says_matches_the_side_its_basis_looks_from():
    source = (ROOT / "static/js/viewer.js").read_text(encoding="utf-8")
    depth = {
        token: tuple(int(v) for v in vec.split(","))
        for token, vec in re.findall(r"'([xyz][+-])': \{[^}]*depth: \[([^\]]*)\]", source)
    }
    assert len(depth) == 6
    tables = {}
    for name in ("VIEW_NAMES", "VIEW_SIDES", "VIEW_SIDES_BRAILLE"):
        block = re.search(rf"const {name} = \{{(.*?)\}};", source, re.DOTALL)
        tables[name] = dict(re.findall(r"'([xyz][+-])': '([^']+)'", block.group(1)))
    for token, vec in depth.items():
        assert (tables["VIEW_NAMES"][token], tables["VIEW_SIDES"][token],
                tables["VIEW_SIDES_BRAILLE"][token]) == SPOKEN[vec], token


def test_the_tutorials_mystery_axis_lands_on_each_axis_home_view():
    """mug_detective picks an axis and shows its home view, what X, Y or Z gives."""
    views = _js_object("static/js/tutorial.js", r"const views = \{(.*?)\};")
    homes = re.findall(r"([xyz]): \{ letter: '[XYZ]', views: \['([xyz][+-])'",
                       (ROOT / "static/js/viewer.js").read_text(encoding="utf-8"))
    assert views == dict(homes) == {"x": "x+", "y": "y-", "z": "z+"}


# ---------------------------------------------------------------------------
# A page loaded before the deploy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("sent,forward,meant", [
    ("x-", [1, 0, 0], "x+"),   # old page, view from +X
    ("x+", [-1, 0, 0], "x-"),  # old page, view from -X
    ("x+", [1, 0, 0], "x+"),   # new page
    ("x-", [-1, 0, 0], "x-"),
    ("X-", [0.9999, 0.0, 0.0], "x+"),
])
def test_an_old_pages_x_token_is_read_by_its_forward_vector(sent, forward, meant):
    params, _, _, fingerprint = server._prepare_render_params(
        {"view": sent, "orientation": {"forward": forward, "up": [0, 0, 1], "right": [0, 1, 0]}}
    )
    assert params["view"] == meant
    _, _, _, expected = server._prepare_render_params(
        {"view": meant, "orientation": {"forward": forward, "up": [0, 0, 1], "right": [0, 1, 0]}}
    )
    assert fingerprint == expected, "the cache must file both under the view they show"


@pytest.mark.parametrize("data", [
    {"view": "x-"},
    {"view": "x-", "orientation": None},
    {"view": "x-", "orientation": {"forward": [1, 0, 0]}},  # incomplete: dropped, so no orientation
    {"view": "x-", "orientation": {"forward": [0, 0, 1], "up": [0, 1, 0], "right": [1, 0, 0]}},
])
def test_without_a_forward_vector_along_x_the_token_is_trusted(data):
    params, _, _, _ = server._prepare_render_params(data)
    assert params["view"] == "x-"


def test_other_views_are_never_changed():
    params, _, _, _ = server._prepare_render_params(
        {"view": "y-", "orientation": {"forward": [1, 0, 0], "up": [0, 0, 1], "right": [0, 1, 0]}}
    )
    assert params["view"] == "y-"


def test_an_old_pages_locked_slice_graph_is_read_the_same_way():
    """The slice graph stays on the view it was locked on, under the page's token."""
    stale, _, _, _ = server._prepare_render_params({
        "view": "x-", "orientation": FROM_PLUS_X, "compose_slicegraph": True,
        "slicegraph_locked": True, "slicegraph_view": "x-",
    })
    fresh, _, _, _ = server._prepare_render_params({
        "view": "x+", "orientation": FROM_PLUS_X, "compose_slicegraph": True,
        "slicegraph_locked": True, "slicegraph_view": "x+",
    })
    assert (stale["view"], stale["slicegraph_view"]) == ("x+", "x+")
    assert (fresh["view"], fresh["slicegraph_view"]) == ("x+", "x+")
    assert server._build_quantized_render_key(stale, "m") == server._build_quantized_render_key(fresh, "m")


def test_a_new_pages_slice_graph_on_the_other_x_side_is_left_alone():
    params, _, _, _ = server._prepare_render_params({
        "view": "x+", "orientation": FROM_PLUS_X, "slicegraph_locked": True, "slicegraph_view": "x-",
    })
    assert params["slicegraph_view"] == "x-"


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
    db_module._local.__dict__.clear()
    db_module._contacts_local.__dict__.clear()


@pytest.mark.parametrize("path", ["/render/preview", "/render/export-source"])
@pytest.mark.parametrize("orientation,rendered", [
    (FROM_PLUS_X, "x+"),          # an old page, corrected
    ({"forward": [1, 0, 0]}, "x-"),  # incomplete basis: no orientation, the token is trusted
])
def test_each_endpoint_reads_an_old_page_the_same_way(client, monkeypatch, path, orientation, rendered):
    asked = []
    real = server.CADComparisonRenderer.render

    def spy(self, params, *, screen_size=None):
        asked.append(params["view"])
        return real(self, params, screen_size=[60, 40])

    monkeypatch.setattr(server.CADComparisonRenderer, "render", spy)
    server.preview_payload_cache.clear()
    response = client.post(path, data=json.dumps({"view": "x-", "orientation": orientation}),
                           content_type="application/json")
    assert response.status_code == 200, response.get_json()
    assert asked and set(asked) == {rendered}


@pytest.mark.parametrize("forward,side", [
    ([1, 0, 0], 1), ([-1, 0, 0], -1), ((0.9999, 0.0, 0.0), 1),
    ([2, 0, 0], 1),  # scaled, as the renderer normalises it
    ([0, 0, 1], None),
    ([0.5001, 0.5, 0.5], None),  # a diagonal, not an X view
    ([True, False, False], None), ("100", None), ({"1": 0, "0": 0, "0.0": 0}, None),
    (["1", 0, 0], None), ([float("nan"), 0, 0], None), ([float("inf"), 0, 0], None),
    ([10**400, 0, 0], None), ([1e200, 0, 0], 1), ([1, 0, 0, 0], None), ([0, 0, 0], None), (None, None),
])
def test_only_a_vector_along_x_names_an_x_side(forward, side):
    assert x_side(forward) == side
