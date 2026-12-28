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
