"""Shared wheel-to-pixel translation for scrollable views.

``pixelDelta`` maps 1:1 per axis; ``angleDelta`` (Windows' only channel for
wheels and trackpads alike) scales by ``PIXELS_PER_NOTCH`` per 120 units
and carries its fraction per axis so sub-notch deltas accumulate instead of
snapping; a direction flip drops the stale fraction.  Steps follow the wheel
sign convention (positive = up/left), so callers move a scrollbar with
``value - delta``.  ``None`` means no usable delta: fall through to base
handling.
"""

from __future__ import annotations

from PySide6 import QtGui

# Pixel distance for one full wheel notch (120 angle units).
PIXELS_PER_NOTCH = 60.0


class PixelWheelScroller:
    """Stateful wheel translator: one instance per scrolling widget."""

    def __init__(self) -> None:
        # Carried fractional pixels per axis (0 = horizontal, 1 = vertical).
        self._remainder = [0.0, 0.0]

    def pixel_steps(self, event: QtGui.QWheelEvent) -> tuple[int, int] | None:
        """Signed pixel steps ``(dx, dy)`` for one wheel event."""
        pixels = event.pixelDelta()
        if not pixels.isNull():
            dx, dy = pixels.x(), pixels.y()
            if event.inverted():
                dx, dy = -dx, -dy
            return dx, dy

        angle = event.angleDelta()
        if angle.isNull():
            return None

        scale = PIXELS_PER_NOTCH / 120.0
        if event.inverted():
            scale = -scale
        steps = [0, 0]
        for axis, delta in enumerate((angle.x(), angle.y())):
            if delta == 0:
                continue
            remainder = self._remainder[axis]
            if remainder and delta * remainder < 0:
                remainder = 0.0
            remainder += delta * scale
            steps[axis] = int(remainder)
            self._remainder[axis] = remainder - steps[axis]
        return steps[0], steps[1]
