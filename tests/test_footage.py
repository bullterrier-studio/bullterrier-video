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


def make_clip(path: Path, count: int, fps: int = FPS, *, green: bool = True) -> Path:
    """`count` frames, frame `i` the grey `10 * (i % 24 + 1)`, written as BT.709 h264 the way the encoder writes it.

    Without `green` the clip is magenta, so a frame says which clip it is from (green) and which frame (red)."""
    channels = np.array([1, 1 if green else 0, 1], np.uint8)
    raw = b"".join(
        (np.full((HEIGHT, WIDTH, 3), 10 * (i % 24 + 1), np.uint8) * channels).tobytes() for i in range(count)
    )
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


def seen(piece: btv.Piece, t: float, column: int = WIDTH // 2) -> str:
    """Which clip and frame the piece shows at `t` in `column`: `A7` is the grey clip's frame 7, `B3` the magenta's."""
    red, green, _ = (round(float(v) * 255) for v in piece.frame(t)[HEIGHT // 2, column, :3])
    return f"{'A' if green > 5 else 'B'}{(red + 5) // 10 - 1}"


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


@pytest.fixture(scope="module")
def grey48(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two seconds at 24 fps (the grey code repeats every 24 frames): clip A of a cut."""
    return make_clip(tmp_path_factory.mktemp("cuts") / "grey48.mp4", 48)


@pytest.fixture(scope="module")
def magenta48(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two seconds at 24 fps, magenta: clip B of a cut."""
    return make_clip(tmp_path_factory.mktemp("cuts") / "magenta48.mp4", 48, green=False)


@pytest.mark.parametrize(
    ("options", "at", "frame"),
    [
        pytest.param(
            {"start": 1.0, "end": 1.5}, 1.0 + 11 / 24, 11, id="a clip that ends at 1.5 shows its 12th frame last"
        ),
        pytest.param(
            {"trim": (0.25, None), "start": 1.0, "end": 1.25, "speed": 2.0}, 1.0 + 5 / 24, 16, id="with trim and speed"
        ),
        pytest.param({"end": 0.5, "speed": 0.5}, 7 / 24, 3, id="at half speed the end is a quarter of the file"),
    ],
)
def test_end_is_the_piece_second_where_the_clip_stops(clip24: Path, options: dict[str, Any], at: float, frame: int):
    piece = piece_of(clip24, **options)
    assert shown(piece, at) == frame
    assert piece.duration == pytest.approx(options["end"])


@pytest.mark.parametrize(
    "end",
    [
        pytest.param(1.0 + 1e-9, id="a float rounding past the file"),
        pytest.param(1.0 + 0.5 / FPS, id="half a piece frame past, as a snapped beat can be"),
        pytest.param(1.0 + 0.9 / FPS, id="nearly a whole piece frame past"),
    ],
)
def test_an_end_a_frame_past_the_file_is_allowed_and_holds_the_last_frame(clip24: Path, end: float):
    piece = piece_of(clip24, end=end)
    assert piece.duration == pytest.approx(end)
    assert shown(piece, 22 / 24) == 22
    assert shown(piece, 23 / 24) == 23
    assert shown(piece, end - 1e-3) == 23, "the file has no frame there: its last is held"


@pytest.mark.parametrize(
    ("options", "words"),
    [
        pytest.param(
            {"end": 0.5, "trim": (0.0, 0.5)}, "end.*trim", id="end and the trim's end both say where it stops"
        ),
        pytest.param({"end": 1.0, "start": 1.0}, "end", id="an end at the start has nothing in it"),
        pytest.param({"end": 0.5, "start": 1.0}, "end", id="an end before the start"),
        pytest.param({"end": 1.5}, "end", id="an end past the file"),
        pytest.param({"end": 1.0 + 2 / FPS}, "end", id="an end two piece frames past the file"),
        pytest.param({"end": 0.75, "speed": 2.0}, "end", id="an end past the file at speed 2"),
    ],
)
def test_an_end_the_clip_cannot_have_is_refused_naming_it(clip24: Path, options: dict[str, Any], words: str):
    with pytest.raises(InvalidError, match=words):
        piece_of(clip24, **options)


def cut(a: Path, b: Path, at: float, a_options: dict[str, Any], b_options: dict[str, Any]) -> btv.Piece:
    """A piece of clip A until `at` snapped to the piece's frames, then clip B, both over one shared scene."""
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, FPS))
    base = scene()
    cut_at = piece.snap(at)
    piece.footage("a", a, base, into="screen", end=cut_at, **a_options)
    piece.footage("b", b, base, into="screen", start=cut_at, **b_options)
    return piece


@pytest.mark.parametrize(
    ("at", "a_options", "b_options", "before", "after"),
    [
        pytest.param(0.4, {}, {}, "A9", "B0", id="0.4 s snaps to frame 10: A's 10th frame last, B's first"),
        pytest.param(0.41, {}, {}, "A9", "B0", id="a cut a little late snaps to the same frame"),
        pytest.param(0.43, {}, {}, "A9", "B0", id="and so does one a little early"),
        pytest.param(
            0.4,
            {"speed": 2.0},
            {"speed": 0.5},
            "A18",
            "B0",
            id="A at speed 2 skips on, B at half speed starts at its first",
        ),
        pytest.param(
            0.4, {"trim": (0.5, None)}, {"trim": (0.25, None)}, "A21", "B6", id="trims start each clip where they say"
        ),
    ],
)
def test_the_frame_before_a_snapped_cut_is_the_first_clip_and_the_frame_at_it_the_second(
    grey48: Path,
    magenta48: Path,
    at: float,
    a_options: dict[str, Any],
    b_options: dict[str, Any],
    before: str,
    after: str,
):
    piece = cut(grey48, magenta48, at, a_options, b_options)
    cut_frame = round(at * FPS)
    assert seen(piece, (cut_frame - 1) / FPS) == before
    assert seen(piece, cut_frame / FPS) == after


# A transition over a cut at 1.0 s, half a second long: its window is 0.75 to 1.25 s. A runs on past its end (the file
# has its next frames) and B reaches back before its start (the file has the frames before its trim): both are real.
def transitioned(grey48: Path, magenta48: Path, kind: Any) -> btv.Piece:
    piece = cut(grey48, magenta48, 1.0, {}, {"trim": (0.5, None)})
    return piece.transition("a", "b", 1.0, 0.5, kind)


@pytest.mark.parametrize(
    ("t", "expected"),
    [
        pytest.param(18 / 24, (190, 190), id="the window opens on A alone: its frame 18"),
        pytest.param(
            24 / 24,
            (70, 5),
            id="halfway the two are averaged: A runs past its trim to its frame 24 (grey 10), B starts at 12 (130)",
        ),
        pytest.param(30 / 24, (190, 0), id="the window closes on B alone: its frame 18"),
    ],
)
def test_a_dissolve_over_a_cut_blends_the_frames_both_clips_really_have(
    grey48: Path, magenta48: Path, t: float, expected: tuple[int, int]
):
    piece = transitioned(grey48, magenta48, btv.Dissolve())
    red, green, _ = (round(float(v) * 255) for v in piece.frame(t)[HEIGHT // 2, WIDTH // 2, :3])
    assert (red, green) == pytest.approx(expected, abs=6)


@pytest.mark.parametrize(
    ("t", "left", "right"),
    [
        pytest.param(18 / 24, "A18", "A18", id="a sweep opens on A alone"),
        pytest.param(21 / 24, "B9", "A21", id="B's side shows the frames before B's start, A's the frames it has"),
        pytest.param(
            27 / 24,
            "B15",
            "A3",
            id="A's side shows the frames past A's end: frame 27, whose grey is the code's 3 again",
        ),
        pytest.param(30 / 24, "B18", "B18", id="and closes on B alone"),
    ],
)
def test_a_sweep_over_a_cut_shows_each_clip_on_its_side_of_the_edge(
    grey48: Path, magenta48: Path, t: float, left: str, right: str
):
    piece = transitioned(grey48, magenta48, btv.Sweep("light", angle=0.0, feather=0.15))
    assert (seen(piece, t, 0), seen(piece, t, WIDTH - 1)) == (left, right)


def test_a_piece_of_cuts_and_transitions_is_the_same_file_on_one_worker_and_four(
    grey48: Path, magenta48: Path, tmp_path: Path
):
    piece = transitioned(grey48, magenta48, btv.Dissolve())
    piece.render(tmp_path / "one.mp4", workers=1)
    piece.render(tmp_path / "four.mp4", workers=4)
    assert (tmp_path / "one.mp4").read_bytes() == (tmp_path / "four.mp4").read_bytes()


PILE = """
import resource, sys
import bullterrier_scene as bts
import bullterrier_video as btv

path, clips, out = sys.argv[1], int(sys.argv[2]), sys.argv[3]
scene = bts.Scene(360, 640).with_cache_budget(64 << 20).add(bts.Layer.picture(None).named("screen"))
piece = btv.Piece(btv.Profile(360, 640, 30))
for i in range(clips):  # the same file as clips of their own: each has a decoder and a ring
    piece.footage(f"c{i}", path, scene, into="screen", trim=(0.0, 2.0), start=2.0 * i)
assert piece.render(out).frames == 60 * clips
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak // 1024 if sys.platform == "darwin" else peak)  # kilobytes
"""


def test_a_piece_of_many_clips_holds_no_more_memory_than_one_of_few(tmp_path: Path):
    """A clip that has played out keeps nothing: its ring is released and its ffmpeg closed. Measured before: clips of
    two seconds at 720 by 1280, each ring 220 MB, the peak grew 150 MB a clip."""
    source = tmp_path / "moving.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=30", "-t", "2", str(source)],
        check=True,
    )

    def peak(clips: int) -> float:
        done = subprocess.run(
            [sys.executable, "-c", PILE, str(source), str(clips), str(tmp_path / f"{clips}.mp4")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert done.returncode == 0, done.stderr
        return int(done.stdout) / 1024

    few, many = peak(2), peak(8)
    assert many - few < 300, f"six more clips grew the peak from {few:.0f} to {many:.0f} MB"


SHEET = """
import os, subprocess, sys
import bullterrier_scene as bts
import bullterrier_video as btv

path, clips = sys.argv[1], int(sys.argv[2])
scene = bts.Scene(90, 160).add(bts.Layer.picture(None).named("screen"))
piece = btv.Piece(btv.Profile(90, 160, 30))
for i in range(clips):  # the same file as clips of their own: each opens a decoder when asked
    piece.footage(f"c{i}", path, scene, into="screen", trim=(0.0, 1.0), start=float(i))
piece.sheet(sys.argv[3], [i + 0.5 for i in range(clips)], 60)
alive = subprocess.run(["pgrep", "-P", str(os.getpid()), "-f", "ffmpeg"], capture_output=True, text=True, check=False)
print(len(alive.stdout.split()))
"""


def test_a_contact_sheet_over_many_clips_leaves_only_a_few_decoders_running(tmp_path: Path):
    """Each clip asked for one frame has its own ffmpeg waiting for the next; the decoders open at once are bounded."""
    source = tmp_path / "moving.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30", "-t", "2", str(source)],
        check=True,
    )
    done = subprocess.run(
        [sys.executable, "-c", SHEET, str(source), "14", str(tmp_path / "sheet.png")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert int(done.stdout) <= 6, f"{done.stdout.strip()} ffmpeg processes are still running after the sheet"
