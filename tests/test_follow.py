"""`follow` over real files made with ffmpeg (skips without it).

A clip is a fixed random texture with a smaller random sprite that moves in a straight line at a known speed, so the
expected place of the sprite at any second is worked out by hand: its start plus its speed times the time."""

from __future__ import annotations

import shutil
import subprocess
from typing import TYPE_CHECKING

import numpy as np
import pytest

import bullterrier_video as btv
from bullterrier_video import InvalidError

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg and ffprobe on PATH"
)

WIDTH, HEIGHT, FPS, SECONDS = 160, 120, 10, 3
START = (50.0, 40.0)  # the sprite's centre at 0 s, in pixels
SPEED = (24.0, 8.0)  # pixels a second: 2.4 and 0.8 a frame
HALF = 12  # the sprite is 25 pixels square


def write(path: Path, frames: list[np.ndarray]) -> Path:
    subprocess.run(
        [
            *("ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}"),
            *("-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "8", str(path)),
        ],
        input=b"".join(f.tobytes() for f in frames),
        check=True,
    )
    return path


def textured(shape: tuple[int, ...], seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 256, shape, dtype=np.uint8)


@pytest.fixture(scope="module")
def sprite_clip(tmp_path_factory: pytest.TempPathFactory) -> Path:
    ground = textured((HEIGHT, WIDTH, 3), seed=1)
    sprite = textured((2 * HALF + 1, 2 * HALF + 1, 3), seed=2)
    frames = []
    for i in range(FPS * SECONDS):
        frame = ground.copy()
        x, y = round(START[0] + SPEED[0] * i / FPS), round(START[1] + SPEED[1] * i / FPS)
        frame[y - HALF : y + HALF + 1, x - HALF : x + HALF + 1] = sprite
        frames.append(frame)
    return write(tmp_path_factory.mktemp("sprite") / "sprite.mp4", frames)


@pytest.mark.parametrize("step", [pytest.param(0.1, id="every frame"), pytest.param(0.2, id="every other frame")])
def test_a_followed_sprite_is_where_the_known_path_puts_it(sprite_clip: Path, step: float):
    followed = btv.follow(sprite_clip, at=(0.0, *START), until=2.0, step=step)
    times = np.arange(0.0, 2.0, 0.1)
    np.testing.assert_allclose(followed.x(times), START[0] + SPEED[0] * times, atol=2.0)
    np.testing.assert_allclose(followed.y(times), START[1] + SPEED[1] * times, atol=2.0)


def test_following_from_a_later_second_and_to_the_files_end(sprite_clip: Path):
    followed = btv.follow(sprite_clip, at=(1.0, START[0] + SPEED[0], START[1] + SPEED[1]))
    assert followed.times[0] == 1.0
    assert followed.times[-1] == pytest.approx(SECONDS)
    assert followed.x(2.5) == pytest.approx(START[0] + SPEED[0] * 2.5, abs=2.0)
    assert followed.x(0.0) == followed.xs[0], "before the start the first place is held"


@pytest.mark.parametrize(
    ("options", "words"),
    [
        pytest.param({"at": (0.0, 5.0, 40.0)}, "edge", id="a point too near the edge for its patch and reach"),
        pytest.param({"at": (0.0, *START), "step": 0.0}, "step", id="a step of nothing"),
        pytest.param({"at": (0.0, *START), "until": 0.0}, "until|from", id="an end at the start"),
        pytest.param({"at": (0.0, *START), "until": 99.0}, "inside the file", id="an end past the file"),
        pytest.param({"at": (0.0, 20.0, 20.0), "patch": 0}, "patch", id="a patch of nothing"),
    ],
)
def test_a_point_that_cannot_be_followed_is_refused_naming_why(sprite_clip: Path, options: dict, words: str):
    with pytest.raises(InvalidError, match=words):
        btv.follow(sprite_clip, **options)


def test_a_flat_square_has_nothing_to_follow(tmp_path: Path):
    flat = write(tmp_path / "flat.mp4", [np.full((HEIGHT, WIDTH, 3), 128, np.uint8)] * (FPS * 2))
    with pytest.raises(InvalidError, match="flat"):
        btv.follow(flat, at=(0.0, 80.0, 60.0), until=1.0)
