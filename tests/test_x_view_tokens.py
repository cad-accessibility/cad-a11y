"""x+ is the view from +X, as z+ is the view from +Z (#268).

Before #268 the X pair was the other way round: x- was OpenSCAD's Right, the
view from +X. The swap is a rename only, so each X token has to draw the side
it names in every layout, and a page loaded before the deploy, which still
sends the old tokens, has to get the picture it asked for.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
import trimesh

from app import server
from app.cad_comparison_lib import CADComparisonRenderer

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
    and -X are different pictures, not mirror images of one."""
    parts = [
        trimesh.creation.box(bounds=[[0, 0, 0], [40, 24, 12]]),
        trimesh.creation.box(bounds=[[30, 16, 12], [38, 22, 30]]),
        trimesh.creation.box(bounds=[[2, 0, 12], [14, 6, 18]]),
    ]
    path = Path(tmp_path_factory.mktemp("asym")) / "asym.stl"
    path.write_text(trimesh.exchange.stl.export_stl_ascii(trimesh.util.concatenate(parts)))
    return CADComparisonRenderer(str(path), str(path))


def _image(renderer, view, layout, orientation=None):
    params = {"view": view, "depth": 30, "renderMode": "Cut", "zoom": 0, **LAYOUTS[layout]}
    if orientation is not None:
        params["orientation"] = orientation
    return renderer.render(params, screen_size=[60, 40]).image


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


@pytest.mark.parametrize("orientation", [
    {"forward": "100"},
    {"forward": [float("nan"), 0, 0]},
    {"forward": [float("inf"), 0, 0]},
    {"forward": ["a", 0, 0]},
    "not a dict",
])
def test_a_malformed_forward_vector_leaves_the_token_alone(orientation):
    assert server._x_view_matching_forward("x-", orientation) == "x-"
