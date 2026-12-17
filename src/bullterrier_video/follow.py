"""Follow a point across footage: where a feature of the picture is at each moment, as numbers a clip can map."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from ._native import _core
from .errors import InvalidError

if TYPE_CHECKING:
    from numpy.typing import ArrayLike, NDArray

__all__ = ["Followed", "follow"]


@dataclass(frozen=True)
class Followed:
    """The path of a followed point: its place in the file's pixels at `times` (seconds of the file)."""

    times: NDArray[np.float64]
    xs: NDArray[np.float64]
    ys: NDArray[np.float64]

    def x(self, time: ArrayLike) -> NDArray[np.float64]:
        """The column at `time` seconds of the file: straight between the looks, held at the ends."""
        return np.asarray(np.interp(np.asarray(time, dtype=np.float64), self.times, self.xs), dtype=np.float64)

    def y(self, time: ArrayLike) -> NDArray[np.float64]:
        """The row at `time` seconds of the file: straight between the looks, held at the ends."""
        return np.asarray(np.interp(np.asarray(time, dtype=np.float64), self.times, self.ys), dtype=np.float64)


def _grey(footage: _core.Footage, time: float) -> NDArray[np.float32]:
    """The frame at `time` as one grey plane of floats."""
    frame = footage.frame(time)
    return np.asarray(frame[..., :3], dtype=np.float32).mean(axis=2)


def follow(
    path: str | os.PathLike[str],
    at: tuple[float, float, float],
    *,
    until: float | None = None,
    step: float = 0.1,
    patch: int = 16,
    reach: int = 16,
) -> Followed:
    """Follows the feature at `at` = (second, column, row) of the file `path`, in file pixels, until `until` seconds.

    The picture is looked at every `step` seconds. At each, a square of `2 * patch + 1` pixels around where the feature
    was is searched for in the next frame, up to `reach` pixels away in each direction, by the least mean difference
    of grey; the best place is where it is now, and the square is cut from there for the next look. The feature is
    followed forward from `at`'s second; `until` of `None` is the file's end. A look that finds the feature further
    than `reach` away loses it: choose `step` so it cannot move that far between two looks.

    Refused (`InvalidError`, naming the second): a point whose square, or the search around it, leaves the picture; a
    square of one flat grey, which no place matches better than another; `until` not after the start; `step`,
    `patch` or `reach` not above zero.
    """
    second, column, row = at
    footage = _core.Footage(os.fspath(path))
    end = footage.duration if until is None else until
    if not (step > 0.0 and patch > 0 and reach > 0 and 0.0 <= second < end <= footage.duration):
        message = (
            f"follow: step, patch and reach are above zero and the span lies inside the file, 0 to "
            f"{footage.duration:.3f} s; got step {step}, patch {patch}, reach {reach}, from {second} to {end}"
        )
        raise InvalidError(message)
    times = np.append(np.arange(second, end, step), end)
    xs, ys = [float(column)], [float(row)]
    previous = _grey(footage, times[0])
    for time in times[1:]:
        x, y = round(xs[-1]), round(ys[-1])
        low_x, low_y = x - patch - reach, y - patch - reach
        high_x, high_y = x + patch + reach + 1, y + patch + reach + 1
        if min(low_x, low_y) < 0 or high_x > previous.shape[1] or high_y > previous.shape[0]:
            message = (
                f"follow: at {time:.3f} s the point ({x}, {y}) is less than {patch + reach} pixels from the edge "
                f"of the {previous.shape[1]} by {previous.shape[0]} picture: it has left, or the sizes are too big"
            )
            raise InvalidError(message)
        template = previous[y - patch : y + patch + 1, x - patch : x + patch + 1]
        if np.ptp(template) == 0.0:
            message = f"follow: at {time:.3f} s the square around ({x}, {y}) is one flat grey: nothing to follow"
            raise InvalidError(message)
        current = _grey(footage, time)
        region = current[low_y:high_y, low_x:high_x]
        cost = np.abs(sliding_window_view(region, template.shape) - template).mean(axis=(2, 3))
        best_y, best_x = np.unravel_index(int(np.argmin(cost)), cost.shape)
        xs.append(float(x + best_x - reach))
        ys.append(float(y + best_y - reach))
        previous = current
    return Followed(times, np.array(xs), np.array(ys))
