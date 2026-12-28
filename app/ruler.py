"""The scale ruler (#265): a short line with a braille label saying what real
distance it stands for at the current zoom.

Pure functions only: which value to draw, what its label reads in braille, and
which corner of the frame it goes in. The renderer draws what these decide.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from app.model_units import MM_PER_UNIT

# 1, 1.5, 2, 3, 4, 5 and 7.5 times a power of ten: no step is more than 1.5 times
# the one below, so the largest that fits is never shorter than ten pins.
_STEPS = tuple(Decimal(text) for text in ("1", "1.5", "2", "3", "4", "5", "7.5"))
# A line rounds to 15 pins below this many.
_LONGEST = 15.5

# North American computer braille, no number sign: a digit is the dots of the
# letter a to j lowered by a row.
_CELLS = {
    "1": (2,), "2": (2, 3), "3": (2, 5), "4": (2, 5, 6), "5": (2, 6),
    "6": (2, 3, 5), "7": (2, 3, 5, 6), "8": (2, 3, 6), "9": (3, 5), "0": (3, 5, 6),
    ".": (4, 6), "m": (1, 3, 4), "i": (2, 4), "n": (1, 3, 4, 5),
}

# The line, a blank row, and a three-row cell.
INNER_ROWS = 5
LABEL_ROW = 2
CORNERS = ("bottom left", "bottom right", "top right")


@dataclass(frozen=True)
class Ruler:
    value: float
    unit: str
    dots: int
    value_text: str

    @property
    def label(self) -> str:
        return f"{self.value_text}{self.unit}"

    @property
    def pin_text(self) -> str:
        """The label as the pins spell it: a pin is dear, so ".75in" drops the zero."""
        return self.label[1:] if self.label.startswith("0.") else self.label

    @property
    def inner_width(self) -> int:
        return max(self.dots, label_width(self.pin_text))

    def as_dict(self) -> dict:
        value = int(self.value) if self.value == int(self.value) else self.value
        return {"value": value, "value_text": self.value_text, "unit": self.unit, "dots": self.dots}


def choose_ruler(mm_per_dot: float, unit: str) -> Ruler | None:
    """The longest ladder step that is at most 15 pins after rounding, with the
    line rounded to the nearest pin. None where the scale means nothing."""
    if not (math.isfinite(mm_per_dot) and mm_per_dot > 0):
        return None
    units_per_dot = mm_per_dot / MM_PER_UNIT[unit]
    top = math.floor(math.log10(units_per_dot * _LONGEST))
    value = max(
        step.scaleb(exponent)
        for exponent in (top - 1, top, top + 1)
        for step in _STEPS
        if float(step.scaleb(exponent)) / units_per_dot < _LONGEST
    )
    return Ruler(float(value), unit, int(float(value) / units_per_dot + 0.5), format(value, "f"))


def label_cells(text: str) -> list[tuple[int, ...]]:
    return [_CELLS[char] for char in text]


def label_width(text: str) -> int:
    """Two pins to a cell and a blank column between cells."""
    return 3 * len(text) - 1


def patch_box(corner: str, inner_width: int, width: int, height: int) -> tuple[int, int, int, int]:
    """The blank patch (x, y, w, h) for a corner: the ruler plus a pin of padding
    on the sides that face the model."""
    box_w, box_h = inner_width + 1, INNER_ROWS + 1
    return (0 if corner == "bottom left" else width - box_w,
            0 if corner == "top right" else height - box_h, box_w, box_h)


def inner_origin(corner: str, inner_width: int, width: int, height: int) -> tuple[int, int]:
    """Where the line's first pin goes, inside the patch."""
    x, y, _, _ = patch_box(corner, inner_width, width, height)
    return (x if corner == "bottom left" else x + 1, y + 1 if corner != "top right" else y)


def choose_corner(raised: np.ndarray, inner_width: int, marker: np.ndarray | None = None):
    """(corner, covers_model) for the first corner whose padded patch holds no
    raised pin, or None when the frame is too small for the patch.

    With every corner taken it is bottom left, or the first corner the origin
    marker's own pins are not in, and covers_model is true. The view label has
    top left, so that is never offered."""
    height, width = raised.shape
    if inner_width + 1 > width or INNER_ROWS + 1 > height:
        return None

    def holds(mask, corner):
        x, y, box_w, box_h = patch_box(corner, inner_width, width, height)
        return mask[y:y + box_h, x:x + box_w].any()

    for corner in CORNERS:
        if not holds(raised, corner):
            return corner, False
    if marker is not None:
        for corner in CORNERS:
            if not holds(marker, corner):
                return corner, True
    return CORNERS[0], True
