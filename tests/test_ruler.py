"""The scale ruler (#265): Q draws a short line with a braille label saying what
real distance it stands for, in millimetres or inches.

The pure functions are tested on their own; the rest renders through the real
renderer and reads the pins back, as tests/test_xyz_marks.py does.
"""

from __future__ import annotations

from decimal import Decimal

import numpy as np
import pytest

from app import ruler
from app.model_units import MM_PER_UNIT

LADDER = [Decimal(text) for text in ("1", "1.5", "2", "3", "4", "5", "7.5")]


def _on_ladder(value):
    value = Decimal(str(value))
    exponent = value.adjusted()
    return value.scaleb(-exponent).normalize() in LADDER


# --- The ladder -----------------------------------------------------------------------


@pytest.mark.parametrize("unit", ["mm", "in"])
def test_the_line_is_ten_to_fifteen_pins_and_true_to_its_label(unit):
    """Across eight decades of scale: the value is a ladder step, and the line is
    the value to the nearest pin."""
    per_unit = MM_PER_UNIT[unit]
    for mm_per_dot in np.geomspace(1e-4, 1e4, 4001):
        found = ruler.choose_ruler(float(mm_per_dot), unit)
        units_per_dot = float(mm_per_dot) / per_unit
        assert 10 <= found.dots <= 15, (mm_per_dot, found)
        assert _on_ladder(found.value_text), (mm_per_dot, found)
        assert abs(found.dots * units_per_dot - found.value) <= units_per_dot / 2 + 1e-12 * found.value


def _next_step(value_text):
    value = Decimal(value_text)
    mantissa = value.scaleb(-value.adjusted()).normalize()
    index = LADDER.index(mantissa)
    if index + 1 < len(LADDER):
        return LADDER[index + 1].scaleb(value.adjusted())
    return Decimal(10).scaleb(value.adjusted())


@pytest.mark.parametrize("unit", ["mm", "in"])
def test_the_value_is_the_largest_step_that_fits(unit):
    per_unit = MM_PER_UNIT[unit]
    for mm_per_dot in np.geomspace(1e-3, 1e3, 1500):
        found = ruler.choose_ruler(float(mm_per_dot), unit)
        units_per_dot = float(mm_per_dot) / per_unit
        assert float(_next_step(found.value_text)) / units_per_dot >= 15.5, (mm_per_dot, found)


@pytest.mark.parametrize("mm_per_dot, unit, text, dots", [
    (1.0, "mm", "15", 15),
    (2.0, "mm", "30", 15),
    (0.5, "mm", "7.5", 15),
    (0.25, "mm", "3", 12),
    (0.05, "mm", "0.75", 15),
    (25.4, "in", "15", 15),
    (25.4 / 20, "in", "0.75", 15),
    (25.4 / 15, "in", "1", 15),
])
def test_values_print_exactly_with_no_float_noise(mm_per_dot, unit, text, dots):
    found = ruler.choose_ruler(mm_per_dot, unit)
    assert (found.value_text, found.dots) == (text, dots)
    assert found.unit == unit


@pytest.mark.parametrize("bad", [0.0, -1.0, float("nan"), float("inf"), float("-inf")])
def test_a_scale_that_means_nothing_gives_no_ruler(bad):
    assert ruler.choose_ruler(bad, "mm") is None


def test_the_label_is_value_and_unit_with_no_space_and_the_pins_drop_a_leading_zero():
    found = ruler.choose_ruler(25.4 / 20, "in")
    assert found.label == "0.75in"
    assert found.pin_text == ".75in"
    assert ruler.choose_ruler(0.5, "mm").pin_text == "7.5mm"
    assert ruler.choose_ruler(0.5, "mm").label == "7.5mm"


def test_the_ruler_as_a_dict_is_what_the_server_sends():
    found = ruler.choose_ruler(0.5, "mm")
    assert found.as_dict() == {"value": 7.5, "value_text": "7.5", "unit": "mm", "dots": 15}
    assert isinstance(ruler.choose_ruler(1.0, "mm").as_dict()["value"], int)


# --- The label's cells ---------------------------------------------------------------


def test_the_label_is_north_american_computer_braille_with_no_number_sign():
    assert ruler.label_cells("1234567890.min") == [
        (2,), (2, 3), (2, 5), (2, 5, 6), (2, 6), (2, 3, 5), (2, 3, 5, 6), (2, 3, 6), (3, 5), (3, 5, 6),
        (4, 6), (1, 3, 4), (2, 4), (1, 3, 4, 5),
    ]


def test_a_cell_is_two_pins_wide_with_a_blank_column_between_cells():
    assert ruler.label_width("10mm") == 11
    assert ruler.label_width(".75in") == 14
    assert ruler.label_width("1000mm") == 17


def test_a_character_with_no_cell_is_an_error_not_a_blank():
    with pytest.raises(KeyError):
        ruler.label_cells("5 mm")


# --- The corner ----------------------------------------------------------------------


def _free(w=96, h=40):
    return np.zeros((h, w), dtype=bool)


def test_the_corner_is_the_first_of_bottom_left_bottom_right_top_right_with_no_raised_pin():
    mask = _free()
    assert ruler.choose_corner(mask, 14) == ("bottom left", False)
    mask[-1, 0] = True
    assert ruler.choose_corner(mask, 14) == ("bottom right", False)
    mask[-1, -1] = True
    assert ruler.choose_corner(mask, 14) == ("top right", False)


def test_top_left_is_never_offered_because_the_view_label_lives_there():
    mask = _free()
    mask[-1, 0] = mask[-1, -1] = mask[0, -1] = True
    corner, covers = ruler.choose_corner(mask, 14)
    assert covers and corner != "top left"


def test_the_padding_counts_as_part_of_the_patch():
    """A pin one row above the label rows touches the padding, so the corner is taken."""
    inner_w, inner_h = 14, 5
    box = ruler.patch_box("bottom left", inner_w, 96, 40)
    assert box == (0, 40 - (inner_h + 1), inner_w + 1, inner_h + 1)
    mask = _free()
    mask[box[1], 3] = True
    assert ruler.choose_corner(mask, inner_w) == ("bottom right", False)
    mask = _free()
    mask[box[1] - 1, 3] = True
    assert ruler.choose_corner(mask, inner_w) == ("bottom left", False)


def test_the_padding_faces_the_model_on_each_corner():
    assert ruler.patch_box("bottom left", 14, 96, 40)[:2] == (0, 34)
    assert ruler.inner_origin("bottom left", 14, 96, 40) == (0, 35)
    assert ruler.patch_box("bottom right", 14, 96, 40) == (81, 34, 15, 6)
    assert ruler.inner_origin("bottom right", 14, 96, 40) == (82, 35)
    assert ruler.patch_box("top right", 14, 96, 40) == (81, 0, 15, 6)
    assert ruler.inner_origin("top right", 14, 96, 40) == (82, 0)


def test_with_every_corner_full_it_is_bottom_left_and_covers_the_model():
    mask = np.ones((40, 96), dtype=bool)
    assert ruler.choose_corner(mask, 14) == ("bottom left", True)


def test_with_every_corner_full_and_the_marker_at_bottom_left_it_takes_the_first_corner_free_of_it():
    mask = np.ones((40, 96), dtype=bool)
    marker = _free()
    marker[-3:, 0:3] = True
    assert ruler.choose_corner(mask, 14, marker) == ("bottom right", True)
    marker[-3:, -3:] = True
    assert ruler.choose_corner(mask, 14, marker) == ("top right", True)
    marker[0:3, -3:] = True
    assert ruler.choose_corner(mask, 14, marker) == ("bottom left", True)


def test_a_frame_too_small_for_the_patch_has_no_corner():
    assert ruler.choose_corner(_free(10, 40), 14) is None
    assert ruler.choose_corner(_free(96, 5), 14) is None


# --- The ruler drawn by the renderer -----------------------------------------------------

import trimesh  # noqa: E402

import app.cad_comparison_lib as cad_lib  # noqa: E402
from app.server import _build_preview_payload_cache_key, _build_quantized_render_key  # noqa: E402

GRID = (96, 40)
PLATE_MM = (40.0, 30.0)
DIGITS = {
    "1": (2,), "2": (2, 3), "3": (2, 5), "4": (2, 5, 6), "5": (2, 6), "6": (2, 3, 5),
    "7": (2, 3, 5, 6), "8": (2, 3, 6), "9": (3, 5), "0": (3, 5, 6), ".": (4, 6),
    "m": (1, 3, 4), "i": (2, 4), "n": (1, 3, 4, 5),
}
BASE = {"view": "z+", "depth": 50, "renderMode": "Filled", "mode": "single", "zoom": 0}


def _cell3(dots):
    positions = {1: (0, 0), 2: (1, 0), 3: (2, 0), 4: (0, 1), 5: (1, 1), 6: (2, 1)}
    cell = np.zeros((3, 2), dtype=bool)
    for dot in dots:
        cell[positions[dot]] = True
    return cell


def _write(path, mesh):
    path.write_text(trimesh.exchange.stl.export_stl_ascii(mesh))
    return str(path)


def _plate_renderer(tmp_path_factory, units, name="plate", at=(0.0, 0.0)):
    mesh = trimesh.creation.box(extents=(*PLATE_MM, 5.0))
    mesh.apply_translation([at[0] + 20.0, at[1] + 15.0, 2.5])
    path = _write(tmp_path_factory.mktemp("ruler") / f"{name}.stl", mesh)
    renderer = cad_lib.CADComparisonRenderer(path, path)
    renderer.model_units = units
    return renderer


@pytest.fixture(scope="module")
def plate(tmp_path_factory):
    return _plate_renderer(tmp_path_factory, "mm")


def _frame(renderer, size=GRID, **params):
    return renderer.render({**BASE, **params}, screen_size=list(size))


def _ruled(renderer, size=GRID, **params):
    return _frame(renderer, size, show_ruler=True, **params)


def _raised(result):
    return result.image[..., 0] < 128


def _patch(report, size=GRID):
    """Where the renderer says it put the ruler: the line's first pin, and the
    width of the line-and-label area."""
    text = report["value_text"] + report["unit"]
    text = text[1:] if text.startswith("0.") else text
    inner_w = max(report["dots"], ruler.label_width(text))
    x, y = ruler.inner_origin(report["corner"], inner_w, *size)
    return x, y, inner_w, text


def _read_label(raised, x, y, text):
    out = []
    for index in range(len(text)):
        cell = raised[y + 2:y + 5, x + 3 * index:x + 3 * index + 2]
        match = [char for char, dots in DIGITS.items() if np.array_equal(cell, _cell3(dots))]
        out.append(match[0] if match else "?")
    return "".join(out)


def _pins_across(renderer, **params):
    return int(_raised(_frame(renderer, **params))[GRID[1] // 2].sum())


def test_the_line_is_as_long_as_its_label_says_against_a_plate_of_known_size(plate):
    """The plate is 40 mm and some number of pins across, so a pin is 40 / pins mm
    at zoom 0, and half that at zoom 1: the line is its value over that, to within
    a pin."""
    mm_per_pin_at_zoom_0 = PLATE_MM[0] / _pins_across(plate)
    for zoom in (0, 1, 2):
        result = _ruled(plate, zoom=zoom)
        report = result.ruler
        x, y, inner_w, _ = _patch(report)
        assert report["status"] == "shown"
        assert _raised(result)[y, x:x + report["dots"]].all()
        assert not _raised(result)[y, x + report["dots"]:x + inner_w + 1].any(), "the line ends where it says"
        assert abs(report["dots"] - report["value"] / (mm_per_pin_at_zoom_0 / (1 + zoom))) <= 1.0, report


def test_the_label_cells_read_back_as_the_right_characters(plate):
    for zoom in (0, 1, 2):
        result = _ruled(plate, zoom=zoom)
        x, y, _, text = _patch(result.ruler)
        assert _read_label(_raised(result), x, y, text) == text


def test_the_patch_is_a_line_a_blank_row_a_label_and_nothing_else_changes(plate):
    plain = _raised(_frame(plate))
    result = _ruled(plate)
    marked = _raised(result)
    x, y, inner_w, _ = _patch(result.ruler)
    changed = np.argwhere(marked != plain)
    assert changed.size
    assert changed[:, 1].min() >= x and changed[:, 1].max() < x + inner_w
    assert changed[:, 0].min() >= y and changed[:, 0].max() < y + ruler.INNER_ROWS
    assert not marked[y + 1, x:x + inner_w].any(), "the row under the line is blank"


def test_the_ruler_is_not_drawn_unless_asked_and_off_is_byte_identical(plate):
    asked_not = _frame(plate, show_ruler=False)
    never_said = _frame(plate)
    assert asked_not.ruler is None and never_said.ruler is None
    assert np.array_equal(asked_not.image, never_said.image)
    assert not np.array_equal(asked_not.image, _ruled(plate).image)


@pytest.mark.parametrize("size", [(78, 40), (96, 40)])
@pytest.mark.parametrize("zoom", [0, 1, 3])
def test_zooming_changes_the_value_and_the_line_keeps_up(plate, size, zoom):
    report = _ruled(plate, size, zoom=zoom).ruler
    first = _ruled(plate, size, zoom=0).ruler
    assert 10 <= report["dots"] <= 15
    per_pin = report["value"] / report["dots"]
    first_per_pin = first["value"] / first["dots"]
    assert per_pin == pytest.approx(first_per_pin / (1 + zoom), rel=0.1)


def test_the_patch_keeps_its_size_as_the_value_steps(plate):
    values = set()
    for zoom in np.linspace(0, 3, 13):
        result = _ruled(plate, zoom=float(zoom))
        report = result.ruler
        values.add(report["value_text"])
        assert 10 <= report["dots"] <= 15
        x, y, inner_w, _ = _patch(report)
        assert inner_w <= 15
        assert _raised(result)[y, x:x + report["dots"]].all()
    assert len(values) > 2


@pytest.mark.parametrize("model_unit", ["mm", "in", "m"])
@pytest.mark.parametrize("ruler_unit", ["mm", "in"])
def test_the_ruler_follows_the_models_unit_and_the_units_setting(tmp_path_factory, model_unit, ruler_unit):
    """The same plate 40 across, declared as 40 mm, 40 in or 40 m: the line is as
    many millimetres as its pins are."""
    renderer = _plate_renderer(tmp_path_factory, model_unit, f"plate_{model_unit}")
    mm_per_pin = PLATE_MM[0] * MM_PER_UNIT[model_unit] / _pins_across(renderer)
    report = _ruled(renderer, ruler_unit=ruler_unit).ruler
    assert report["status"] == "shown" and report["unit"] == ruler_unit
    value_mm = report["value"] * MM_PER_UNIT[ruler_unit]
    assert abs(report["dots"] * mm_per_pin - value_mm) <= 1.2 * mm_per_pin


def test_anything_but_inches_is_millimetres(plate):
    assert _ruled(plate, ruler_unit="furlongs").ruler["unit"] == "mm"
    assert _ruled(plate).ruler["unit"] == "mm"
    assert _ruled(plate, ruler_unit="in").ruler["unit"] == "in"


def test_an_unknown_unit_draws_nothing_and_leaves_the_frame_identical(tmp_path_factory):
    renderer = _plate_renderer(tmp_path_factory, None, "unknown")
    asked = _ruled(renderer)
    assert asked.ruler == {"status": "unit_unknown"}
    assert np.array_equal(asked.image, _frame(renderer).image)


def test_a_new_renderer_does_not_know_its_unit(plate):
    fresh = cad_lib.CADComparisonRenderer(plate.before_model_path, plate.after_model_path)
    assert fresh.model_units is None


# --- Where it goes ---------------------------------------------------------------------


def _camera(renderer, dx_mm=0.0, dy_mm=0.0):
    view = renderer._map_view_name("z+")
    limits = renderer._limits_for_orientation(None, renderer._get_view_index(view), view)
    centre = renderer._default_camera_center(limits)
    return [centre[0] + dx_mm * renderer.model_scale, centre[1] + dy_mm * renderer.model_scale]


@pytest.mark.parametrize("size", [(78, 40), (96, 40)])
def test_at_zoom_0_bottom_left_is_empty_so_that_is_the_corner(plate, size):
    report = _ruled(plate, size).ruler
    assert (report["corner"], report["covers_model"]) == ("bottom left", False)


def test_the_corner_moves_to_the_first_one_that_is_empty(plate):
    full = _ruled(plate, zoom=1).ruler
    assert (full["corner"], full["covers_model"]) == ("bottom left", True)
    right = _ruled(plate, zoom=1, camera_center=_camera(plate, dx_mm=12)).ruler
    assert (right["corner"], right["covers_model"]) == ("bottom right", False)
    top = _ruled(plate, zoom=1, camera_center=_camera(plate, dy_mm=10)).ruler
    assert (top["corner"], top["covers_model"]) == ("top right", False)


def test_with_every_corner_full_the_patch_is_blanked_and_the_model_is_reported_covered(plate):
    plain = _raised(_frame(plate, zoom=1))
    result = _ruled(plate, zoom=1)
    report = result.ruler
    marked = _raised(result)
    x, y, inner_w, text = _patch(report)
    assert report["covers_model"] is True
    assert plain[y:y + ruler.INNER_ROWS, :inner_w + 1].any(), "the model is under the patch, so this proves nothing"
    assert marked[y, x:x + report["dots"]].all()
    assert not marked[y + 1, :inner_w + 1].any()
    assert not marked[y - 1, :inner_w + 1].any(), "the padding above the line is blank"
    assert not marked[y:y + ruler.INNER_ROWS, inner_w].any(), "and so is the padding beside it"
    assert _read_label(marked, x, y, text) == text


def test_the_cursor_never_moves_the_ruler_and_is_drawn_over_it(plate):
    quiet = _ruled(plate)
    for col, row in [(3, 37), (50, 20), (90, 2), (10, 35)]:
        busy = _ruled(plate, compose_cursor=True, cursor_state="crosshair", cursor_col=col, cursor_row=row)
        assert busy.ruler == quiet.ruler
    over = _ruled(plate, compose_cursor=True, cursor_state="crosshair", cursor_col=3, cursor_row=37)
    raised = _raised(over)
    assert raised[37, 1:6].all() and raised[35:40, 3].all(), "the crosshair is whole"
    outside = np.ones(raised.shape, dtype=bool)
    outside[35:40, 1:6] = False
    assert np.array_equal(raised[outside], _raised(quiet)[outside])


def test_the_scrollbars_and_their_spacer_are_never_drawn_over(plate):
    params = {"zoom": 1, "compose_scrollbar": True, "compose_slicegraph": False}
    plain = _frame(plate, **params)
    result = _ruled(plate, **params)
    assert result.ruler["status"] == "shown"
    assert np.array_equal(result.image[-2:, :], plain.image[-2:, :])
    assert np.array_equal(result.image[:, -2:], plain.image[:, -2:])
    x, y, _, _ = _patch(result.ruler, (GRID[0] - 2, GRID[1] - 2))
    assert y == GRID[1] - 2 - ruler.INNER_ROWS


@pytest.mark.parametrize("labels", [
    {"show_axis_letters": True},
    {"show_view_info_box": True},
    {"show_axis_letters": True, "show_view_info_box": True},
])
def test_the_ruler_goes_inside_the_label_strips_and_never_over_them(plate, labels):
    strips = plate._label_strips({**BASE, **labels}, GRID)
    plain = _raised(_frame(plate, **labels))
    marked = _ruled(plate, **labels)
    raised = _raised(marked)
    assert marked.ruler["status"] == "shown"
    left, top = strips["left"], strips["top"]
    inner_w, inner_h = strips["inner"]
    inside = np.zeros(raised.shape, dtype=bool)
    inside[top:top + inner_h, left:left + inner_w] = True
    if strips["corner"]:
        inside[:strips["corner"], :strips["corner"]] = False
    assert np.array_equal(raised[~inside], plain[~inside])
    assert (raised != plain).any()


def test_the_origin_marker_is_left_whole_and_the_ruler_keeps_clear_of_it(plate):
    marker_only = _raised(_frame(plate, show_origin_marker=True))
    plain = _raised(_frame(plate))
    both = _raised(_ruled(plate, show_origin_marker=True))
    marker_pins = marker_only & ~plain
    assert marker_pins.any()
    assert both[marker_pins].all()


def test_the_origin_marker_in_the_ruler_s_corner_sends_the_ruler_to_the_next(tmp_path_factory):
    """A plate 100 mm from its origin puts the origin off the display, so the
    marker is a square in the bottom left corner."""
    renderer = _plate_renderer(tmp_path_factory, "mm", "far", at=(100.0, 100.0))
    report = _ruled(renderer, show_origin_marker=True).ruler
    assert report["corner"] == "bottom right" and report["covers_model"] is False


def test_other_layouts_say_so_and_draw_nothing(plate):
    for params in ({"mode": "side-by-side"}, {"compose_slicegraph": True, "compose_scrollbar": False}):
        asked = _ruled(plate, **params)
        assert asked.ruler == {"status": "other_layout"}, params
        assert np.array_equal(asked.image, _frame(plate, **params).image)


def test_a_frame_too_small_for_the_patch_has_no_room(plate):
    asked = _ruled(plate, (12, 40))
    assert asked.ruler == {"status": "no_room"}
    assert np.array_equal(asked.image, _frame(plate, (12, 40)).image)


# --- The server -------------------------------------------------------------------------


@pytest.mark.parametrize("change", [{"show_ruler": False}, {"ruler_unit": "in"}])
def test_the_ruler_changes_all_three_render_keys(change):
    from app.server import _prepare_render_params
    base = {"view": "z+", "depth": 50, "renderMode": "Cut", "mode": "single", "zoom": 0,
            "show_ruler": True, "ruler_unit": "mm"}
    changed = {**base, **change}
    assert _build_quantized_render_key(base, "m") != _build_quantized_render_key(changed, "m")
    assert (_build_preview_payload_cache_key(base, "m", 60, 40)
            != _build_preview_payload_cache_key(changed, "m", 60, 40))
    assert _prepare_render_params(dict(base))[3] != _prepare_render_params(dict(changed))[3]


def _post(path, **overrides):
    from app.server import app as flask_app
    body = {
        "current_model": "tutorial_mug", "view": "z+", "zoom": 0, "depth": 50, "renderMode": "Cut",
        "mode": "single", "target_pixel_width": 96, "target_pixel_height": 40, **overrides,
    }
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as client:
        response = client.post(path, json=body)
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


def test_render_returns_the_ruler_when_asked_and_not_otherwise():
    plain = _post("/render")
    asked = _post("/render", show_ruler=True)
    assert "ruler" not in plain
    assert asked["ruler"]["status"] == "shown"
    assert set(asked["ruler"]) == {"status", "value", "value_text", "unit", "dots", "corner", "covers_model"}
    assert asked["image_base64"] != plain["image_base64"]
    assert _post("/render", show_ruler=True, ruler_unit="in")["ruler"]["unit"] == "in"


def test_a_cached_render_still_has_the_ruler_and_the_other_unit_is_not_served_from_it():
    first = _post("/render", show_ruler=True, depth=41)
    again = _post("/render", show_ruler=True, depth=41)
    other = _post("/render", show_ruler=True, depth=41, ruler_unit="in")
    assert again["debug"]["phase1_quantized_cache_hit"] is True
    assert again["ruler"] == first["ruler"]
    assert other["ruler"]["unit"] == "in" and other["image_base64"] != first["image_base64"]


def test_a_model_whose_unit_is_not_known_gets_no_ruler():
    asked = _post("/render", show_ruler=True, current_model="cube")
    assert asked["ruler"] == {"status": "unit_unknown"}
    assert asked["image_base64"] == _post("/render", current_model="cube")["image_base64"]


def test_the_preview_and_the_export_source_never_carry_the_ruler():
    """At 800 pixels a pin is another size, so the ladder would pick another value."""
    for path, key in (("/render/preview", "render_preview_base64"), ("/render/export-source", "image_base64")):
        assert _post(path, show_ruler=True)[key] == _post(path)[key], path


def test_the_dotpad_hex_carries_the_ruler_of_the_grid_it_is_for():
    asked = _post("/render/dotpad-hex", show_ruler=True)
    plain = _post("/render/dotpad-hex")
    assert asked != plain
