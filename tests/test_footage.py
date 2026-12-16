"""`Piece.footage` through the public interface, with the real ffmpeg and the real scene (each skips where absent).

A clip is written with colour-coded frames: frame `i` is the grey `10 * (i % 24 + 1)` over the whole picture. A piece is
asked for a moment and the grey that comes back says which frame of the file it shows. Expected frames are worked out
by hand from the clip's own timeline (frame `i` is shown from `i / 24` s), never from the code under test."""

from __future__ import annotations

import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest

import bullterrier_video as btv
from bullterrier_video import InvalidError, PortError

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg and ffprobe on PATH"
)
bts = pytest.importorskip("bullterrier_scene")

WIDTH, HEIGHT, FPS = 32, 48, 24


def make_clip(path: Path, count: int, fps: int = FPS) -> Path:
    """`count` frames, frame `i` the grey `10 * (i % 24 + 1)`, written as BT.709 h264 the way the encoder writes it."""
    raw = b"".join(np.full((HEIGHT, WIDTH, 3), 10 * (i % 24 + 1), np.uint8).tobytes() for i in range(count))
    subprocess.run(
        [
            *("ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{WIDTH}x{HEIGHT}"),
            *("-r", str(fps), "-i", "-", "-vf", "scale=in_range=full:out_range=tv:out_color_matrix=bt709"),
            *("-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "10", "-colorspace", "bt709"),
            *("-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv", str(path)),
        ],
        input=raw,
        check=True,
    )
    return path


def scene(**size: int) -> Any:
    """A scene of one picture hole, `screen`, that fills the frame."""
    return bts.Scene(size.get("width", WIDTH), size.get("height", HEIGHT)).add(bts.Layer.picture(None).named("screen"))


def piece_of(path: Path, **options: Any) -> btv.Piece:
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, FPS))
    piece.footage("clip", path, scene(), into="screen", **options)
    return piece


def shown(piece: btv.Piece, t: float) -> int:
    """Which frame of the file the piece shows at `t`: the grey of its middle pixel, read back."""
    grey = round(float(piece.frame(t)[HEIGHT // 2, WIDTH // 2, 0]) * 255)
    return (grey + 5) // 10 - 1


@pytest.fixture(scope="module")
def clip24(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """24 frames at 24 fps: one second, frame `i` shown from `i / 24`."""
    return make_clip(tmp_path_factory.mktemp("footage") / "clip24.mp4", 24)


@pytest.mark.parametrize(
    ("options", "at", "frame"),
    [
        pytest.param({}, 0.0, 0, id="the first moment shows the first frame"),
        pytest.param({}, 5 / 24, 5, id="a frame's own instant shows it"),
        pytest.param({}, 5.5 / 24, 5, id="and so does the rest of its interval"),
        pytest.param({"trim": (0.25, None)}, 0.0, 6, id="trim starts at the source's 0.25 s, frame 6"),
        pytest.param({"trim": (0.25, None)}, 3 / 24, 9, id="and goes on from there at the source's rate"),
        pytest.param({"trim": (0.25, 0.5)}, 5 / 24, 11, id="a trim keeps its last frame, 0.25 s long"),
        pytest.param({"speed": 2.0}, 3 / 24, 6, id="speed 2 shows every second frame"),
        pytest.param({"speed": 2.0}, 7 / 24, 14, id="speed 2 at the clip's end"),
        pytest.param({"speed": 0.5}, 0.0, 0, id="speed 0.5 starts on the first frame"),
        pytest.param({"speed": 0.5}, 1 / 24, 0, id="speed 0.5 holds each frame for two"),
        pytest.param({"speed": 0.5}, 2 / 24, 1, id="speed 0.5 then moves on"),
        pytest.param({"speed": 0.5}, 9 / 24, 4, id="speed 0.5 half way through"),
        pytest.param({"start": 1.0}, 1.0, 0, id="a clip placed at one second starts there"),
        pytest.param({"start": 1.0}, 1.0 + 7 / 24, 7, id="and runs from there"),
        pytest.param({"start": 1.0, "trim": (0.5, None), "speed": 2.0}, 1.0 + 2 / 24, 16, id="all three together"),
    ],
)
def test_the_clip_shows_the_frame_its_trim_speed_and_place_give(
    clip24: Path, options: dict[str, Any], at: float, frame: int
):
    assert shown(piece_of(clip24, **options), at) == frame


def test_the_clip_lasts_as_long_as_its_trim_at_its_speed(clip24: Path):
    assert piece_of(clip24).duration == pytest.approx(1.0)
    assert piece_of(clip24, trim=(0.25, 0.75)).duration == pytest.approx(0.5)
    assert piece_of(clip24, speed=2.0).duration == pytest.approx(0.5)
    assert piece_of(clip24, speed=0.5).duration == pytest.approx(2.0)
    assert piece_of(clip24, start=3.0).duration == pytest.approx(4.0)


def test_a_moment_before_the_clip_starts_is_black(clip24: Path):
    piece = piece_of(clip24, start=1.0)
    assert piece.frame(0.5)[..., :3].max() == 0.0


def test_a_frame_rate_change_takes_the_frame_shown_then(clip24: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 30))  # the piece at 30 fps over footage at 24
    piece.footage("clip", clip24, scene(), into="screen")
    # output frame k is at k / 30 s: the footage frame floor(k * 24 / 30), by hand
    for k, expected in [(0, 0), (1, 0), (2, 1), (3, 2), (4, 3), (5, 4), (6, 4), (7, 5), (14, 11), (29, 23)]:
        assert shown(piece, k / 30) == expected, f"output frame {k}"


def test_a_render_at_the_footage_rate_writes_the_footage_frames_in_order(clip24: Path, tmp_path: Path):
    out = tmp_path / "out.mp4"
    stats = piece_of(clip24).render(out)
    assert stats.frames == 24
    again = btv.Piece(btv.Profile(WIDTH, HEIGHT, FPS))
    again.footage("again", out, scene(), into="screen")
    assert [shown(again, i / 24) for i in range(24)] == list(range(24))


def test_the_footage_is_opaque_where_it_plays_and_clear_where_it_does_not(clip24: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, FPS, alpha=True))
    piece.footage("clip", clip24, scene(), into="screen", start=1.0)
    assert piece.frame(0.5)[..., 3].max() == 0.0, "nothing plays before the clip"
    assert piece.frame(1.5)[..., 3].min() == pytest.approx(1.0, abs=0.01), "the footage is opaque"


def test_the_hole_is_named_and_a_scene_without_it_is_refused(clip24: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, FPS))
    with pytest.raises(InvalidError, match=r"nothing.*screen"):
        piece.footage("clip", clip24, scene(), into="nothing")


@pytest.mark.parametrize(
    ("options", "words"),
    [
        pytest.param({"speed": 0.0}, "speed", id="speed zero"),
        pytest.param({"speed": -1.0}, "speed", id="a negative speed"),
        pytest.param({"trim": (0.5, 0.5)}, "trim", id="a trim with nothing in it"),
        pytest.param({"trim": (0.75, 0.25)}, "trim", id="a trim that ends before it starts"),
        pytest.param({"trim": (-0.1, None)}, "trim", id="a trim that starts before the file"),
        pytest.param({"trim": (0.0, 5.0)}, "trim", id="a trim that ends after the file"),
        pytest.param({"trim": (1.5, None)}, "trim", id="a trim that starts after the file"),
    ],
)
def test_a_trim_or_speed_the_file_cannot_give_is_refused_naming_it(clip24: Path, options: dict[str, Any], words: str):
    with pytest.raises(InvalidError, match=words):
        piece_of(clip24, **options)


def test_a_file_that_is_missing_is_a_port_error_naming_it(tmp_path: Path):
    with pytest.raises(PortError, match=r"nothing\.mp4"):
        piece_of(tmp_path / "nothing.mp4")


def test_a_missing_ffprobe_is_a_port_error_naming_it(clip24: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("BT_VIDEO_FFMPEG", "/nonexistent/ffmpeg")
    with pytest.raises(PortError, match="ffprobe"):
        piece_of(clip24)


PEAK = """
import resource, sys
import bullterrier_scene as bts
import bullterrier_video as btv

path, frames, budget = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
base = bts.Scene(360, 640).with_cache_budget(budget)
scene = base.add(bts.Layer.picture(None).named("screen"))
piece = btv.Piece(btv.Profile(360, 640, 30))
piece.footage("clip", path, scene, into="screen", trim=(0.0, frames / 30))
assert piece.render(sys.argv[4]).frames == frames
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak // 1024 if sys.platform == "darwin" else peak)  # kilobytes
"""


def peak_mb(footage: Path, frames: int, budget_mb: int, out: Path) -> float:
    """The peak resident memory of a process that renders `frames` distinct frames of `footage` under a cache budget."""
    done = subprocess.run(
        [sys.executable, "-c", PEAK, str(footage), str(frames), str(budget_mb << 20), str(out)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout) / 1024


def test_a_render_of_footage_holds_no_more_memory_for_a_longer_clip_under_a_cache_budget(tmp_path: Path):
    """Scene's own cache is what grows: 2.5 MB a distinct frame at 360 by 640 under its default 2 GiB bound (measured:
    905 MB from 120 to 480 frames), 80 MB over the same frames under a 64 MiB budget. Both runs are past the point where
    the decoder's ring and the cache have filled, so the difference is what a longer clip adds."""
    source = tmp_path / "moving.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30", "-t", "16", str(source)],
        check=True,
    )
    short = peak_mb(source, 120, 64, tmp_path / "short.mp4")
    long = peak_mb(source, 480, 64, tmp_path / "long.mp4")
    assert long - short < 200, f"360 more frames grew the peak from {short:.0f} to {long:.0f} MB"
