"""Which side of X a view's forward vector looks from (#268).

Before #268, x- was the view from +X. The forward vector never changed meaning,
so the server reads an old page's token by it, and the study export reads which
naming a session's rows use.
"""

from __future__ import annotations

import math
from typing import Any


def x_side(forward: Any) -> int | None:
    """1 when ``forward`` points along +X, -1 along -X, and None for any other
    direction or for anything that is not three finite numbers. A scaled vector
    counts, since the renderer normalises it (single_view_stl._safe_unit)."""
    if not isinstance(forward, (list, tuple)) or len(forward) != 3:
        return None
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in forward):
        return None
    try:
        x, y, z = (float(v) for v in forward)
    except OverflowError:
        return None
    norm = math.hypot(x, y, z)
    if not math.isfinite(norm) or norm < 1e-12 or abs(x) / norm < 0.999:
        return None
    return 1 if x > 0 else -1
