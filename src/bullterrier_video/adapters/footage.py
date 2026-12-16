"""The footage adapter: a scene with a picture hole whose picture is a frame of a clip file.

It is a Picture in the shape of `bullterrier_scene.Scene`: the scene's own addresses, plus `footage.time`, the second
of the file to show. `Piece.footage` maps that address from the piece's clock; the scene's looks and layers are
mapped as for any scene. The scene is only called (`parameters`, `with_values`), never imported here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bullterrier_video._native import _core
from bullterrier_video.errors import InvalidError

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["TIME", "FootageScene"]

TIME = "footage.time"


@dataclass(frozen=True)
class _Seconds:
    """What `footage.time` says of itself: a number of seconds of the file, from its start to its end."""

    max: float
    kind: str = "float"
    meaning: str = "the second of the file to show"
    unit: str = "seconds"
    min: float = 0.0
    cyclic: bool = False
    choices: tuple[str, ...] = ()


class FootageScene:
    """A scene whose hole `into` shows the frame of `footage` at `footage.time`."""

    def __init__(self, scene: Any, footage: _core.Footage, into: str) -> None:
        """`scene` with the picture hole `into` (a layer's name) over `footage`; refused, naming the holes there are."""
        self.footage = footage
        self._scene = scene
        self._hole = f"{into}.picture"
        parameters = scene.parameters()
        if getattr(parameters.get(self._hole), "kind", None) != "picture":
            holes = ", ".join(f"`{a.removesuffix('.picture')}`" for a, p in parameters.items() if p.kind == "picture")
            message = f"the scene has no picture hole named `{into}`: its holes are {holes or 'none'}"
            raise InvalidError(message)

    def parameters(self) -> dict[str, Any]:
        """The scene's own parameters and `footage.time`."""
        return {**self._scene.parameters(), TIME: _Seconds(max=self.footage.duration)}

    def with_values(self, values: Mapping[str, Any]) -> Any:
        """The scene with `values` and the frame of the file at `footage.time` (the first frame if it is not set)."""
        rest = dict(values)
        time = rest.pop(TIME, 0.0)
        rest[self._hole] = self.footage.frame(time)
        return self._scene.with_values(rest)

    def render(self, size: int) -> Any:
        """The scene at its first frame, `size` pixels along its long side."""
        return self.with_values({}).render(size)
