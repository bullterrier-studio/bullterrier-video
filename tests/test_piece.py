"""A piece through the package's public interface, with fakes of everything outside it: a picture that draws its
`level`, a stand-in program for ffmpeg that keeps what it is fed, and a stand-in `bullterrier_audio`. No sibling
library is needed."""

from __future__ import annotations

import shutil
import stat
import subprocess
import sys
import threading
import types
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

import bullterrier_video as btv
from bullterrier_video import InvalidError, PortError

if TYPE_CHECKING:
    from pathlib import Path

WIDTH, HEIGHT = 4, 6
FRAME_BYTES = WIDTH * HEIGHT * 6  # 16-bit RGB


@dataclass(frozen=True)
class Described:
    """What a picture says of one parameter: the fields of scene's `Parameter` that video reads."""

    kind: str
    meaning: str = ""
    unit: str | None = None
    min: float = 0.0
    max: float = 1.0
    cyclic: bool = False
    choices: tuple[str, ...] = ()


@dataclass
class FakeScene:
    """A picture of one flat red whose level is `level`; it keeps every value it was given, as a scene's caller would
    see."""

    values: dict[str, Any] = field(default_factory=dict)
    seen: list[dict[str, Any]] = field(default_factory=list)
    shape: tuple[int, int] = (HEIGHT, WIDTH)

    def parameters(self) -> dict[str, Described]:
        return {
            "level": Described("float", unit="fraction"),
            "angle": Described("float", unit="degrees", max=360.0, cyclic=True),
            "count": Described("int", max=10.0),
            "title": Described("text"),
            "tint": Described("color"),
            "mode": Described("choice", choices=("normal", "screen")),
            "on": Described("bool"),
        }

    def with_values(self, values: dict[str, Any]) -> FakeScene:
        self.seen.append(dict(values))
        return FakeScene({**self.values, **values}, self.seen, self.shape)

    def render(self, size: int) -> np.ndarray:
        pixels = np.zeros((*self.shape, 4), dtype=np.float32)
        pixels[..., 0] = self.values.get("level", 0.0)
        pixels[..., 3] = 1.0
        return pixels


class Time:
    """A signal that is the time itself."""

    def sample(self, times: Any) -> np.ndarray:
        return np.asarray(times, dtype=np.float64)


class Constant:
    """A signal that is `value` at every time."""

    def __init__(self, value: float) -> None:
        self.value = value

    def sample(self, times: Any) -> np.ndarray:
        return np.full(len(times), self.value)


@pytest.fixture
def ffmpeg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in program for ffmpeg that writes its standard input to the last argument; `BT_VIDEO_FFMPEG` points at
    it."""
    script = tmp_path / "fake-ffmpeg"
    keep_sound = f'case "$a" in *.audio.part) cp "$a" "{tmp_path}/sound.wav";; esac'
    script.write_text(f'#!/bin/sh\nfor a; do last="$a"; {keep_sound}; done\ncat > "$last"\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("BT_VIDEO_FFMPEG", str(script))
    return script


def first_values(path: Path) -> list[int]:
    """The red of the first pixel of every frame in what the stand-in kept."""
    data = path.read_bytes()
    return [int.from_bytes(data[at : at + 2], "little") for at in range(0, len(data), FRAME_BYTES)]


def piece_of(*, fps: float = 4.0, end: float = 1.0) -> tuple[btv.Piece, FakeScene]:
    scene = FakeScene()
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, fps))
    piece.clip("a", scene, end=end)
    return piece, scene


def test_a_mapped_signal_becomes_the_frames_in_order(ffmpeg: Path, tmp_path: Path):
    piece, _ = piece_of()
    piece["a"].map("level", Time())
    out = tmp_path / "clip.mp4"
    piece.render(out)
    # one second at four a second: the level is the time (0, .25, .5, .75), times 65535 rounded, in 16-bit
    assert first_values(out) == [0, 16384, 32768, 49151]


def test_a_plain_function_of_the_times_is_a_signal():
    piece, _ = piece_of()
    piece["a"].map("level", lambda times: times * 2)
    assert piece.frame(0.25)[0, 0, 0] == 0.5


def test_a_signal_of_whole_numbers_works_and_a_failing_one_names_the_address_and_the_clip():
    piece, _ = piece_of()
    piece["a"].map("level", lambda times: np.ones(len(times), dtype=np.int64))
    assert piece.frame(0.25)[0, 0, 0] == 1.0
    other, _ = piece_of()
    other["a"].map("level", lambda times: 1 / 0)
    with pytest.raises(PortError, match=r"`level` of clip `a`.*ZeroDivisionError"):
        other.frame(0.25)


def test_one_frame_is_a_float_array_of_the_profiles_shape():
    piece, _ = piece_of()
    piece["a"].map("level", Constant(0.5))
    frame = piece.frame(0.25)
    assert frame.shape == (HEIGHT, WIDTH, 4)
    assert frame.dtype == np.float32
    assert frame[0, 0, 0] == pytest.approx(0.5)


@pytest.mark.parametrize("workers", [1, 3])
def test_the_file_does_not_depend_on_the_number_of_workers(ffmpeg: Path, tmp_path: Path, workers: int):
    piece, _ = piece_of(fps=40.0)
    piece["a"].map("level", Time())
    serial, parallel = tmp_path / "serial.mp4", tmp_path / "parallel.mp4"
    piece.render(serial, workers=1)
    piece.render(parallel, workers=workers)
    assert serial.read_bytes() == parallel.read_bytes()


def test_values_reach_the_picture_in_its_own_terms():
    piece, scene = piece_of()
    clip = piece["a"]
    clip.map("angle", Constant(370.0)).map("count", Constant(3.6)).map("on", Constant(0.7))
    clip.set({"title": "PILOT", "tint": "#ff00ff", "mode": "screen"})
    piece.frame(0.0)
    seen = scene.seen[-1]
    assert seen["angle"] == pytest.approx(10.0), "a turn wraps"
    assert seen["count"] == 4
    assert isinstance(seen["count"], int), "a whole-number parameter is given as an int"
    assert seen["on"] is True
    assert (seen["title"], seen["tint"], seen["mode"]) == ("PILOT", "#ff00ff", "screen")


def test_a_value_is_held_to_the_described_range_and_a_lag_reads_late():
    piece, scene = piece_of()
    piece["a"].map("level", Time(), lag=0.1)
    piece.frame(0.0)
    assert scene.seen[-1]["level"] == 0.0, "t - lag is held at zero"
    piece.frame(0.75)
    assert scene.seen[-1]["level"] == pytest.approx(0.65)
    held, _ = piece_of()
    held["a"].map("level", Constant(7.0))
    held.frame(0.0)
    assert held["a"].name == "a"


def test_what_the_caller_gets_wrong_is_an_invalid_error_naming_it():
    piece, _ = piece_of()
    with pytest.raises(InvalidError, match=r"`levle`.*`level`"):
        piece["a"].map("levle", Time())
    with pytest.raises(InvalidError, match="title"):
        piece["a"].map("title", Time())
    with pytest.raises(InvalidError, match="no clip `zz`"):
        piece["zz"]
    with pytest.raises(InvalidError, match="already"):
        piece.clip("a", FakeScene())
    piece["a"].map("level", Time())
    with pytest.raises(InvalidError, match="already mapped"):
        piece["a"].map("level", Constant(1.0))
    with pytest.raises(InvalidError, match="one of normal, screen"):
        piece["a"].set({"mode": "multiply"})
    with pytest.raises(InvalidError, match="even"):
        btv.Profile(5, 6, 30)


def test_an_object_that_is_not_a_picture_is_a_port_error_naming_what_it_lacks():
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4))
    with pytest.raises(PortError, match=r"picture: AttributeError.*parameters"):
        piece.clip("a", object(), end=1.0)


def test_a_picture_of_the_wrong_shape_is_refused_naming_both_sizes():
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4))
    piece.clip("a", FakeScene(shape=(HEIGHT - 2, WIDTH)), end=1.0)
    with pytest.raises(PortError, match=r"4 by 4.*4 by 6"):
        piece.frame(0.0)


def test_copy_is_independent_of_its_source():
    piece, _ = piece_of()
    piece["a"].map("level", Constant(0.25))
    other = piece.copy()
    with pytest.raises(InvalidError, match="already mapped"):
        other["a"].map("level", Constant(0.5))  # the copy has what the source had
    other["a"].map("count", Constant(1.0))
    piece["a"].map("count", Constant(2.0))  # the copy's mapping did not reach the source
    piece.frame(0.0)
    other.frame(0.0)


def test_ffmpeg_that_is_missing_or_failing_is_a_port_error_in_its_own_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    piece, _ = piece_of()
    piece["a"].map("level", Time())
    monkeypatch.setenv("BT_VIDEO_FFMPEG", str(tmp_path / "nowhere"))
    with pytest.raises(PortError, match="BT_VIDEO_FFMPEG"):
        piece.render(tmp_path / "clip.mp4")
    failing = tmp_path / "failing"
    failing.write_text("#!/bin/sh\ncat > /dev/null\necho 'Unknown encoder libx264' >&2\nexit 3\n", encoding="utf-8")
    failing.chmod(failing.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("BT_VIDEO_FFMPEG", str(failing))
    with pytest.raises(PortError, match="Unknown encoder libx264"):
        piece.render(tmp_path / "clip.mp4")
    assert not (tmp_path / "clip.mp4").exists()


def test_a_profile_says_its_shape_and_the_presets_have_theirs():
    vertical = btv.Profile.vertical(720, 30, depth=10, loudness=-14)
    assert (vertical.width, vertical.height, vertical.fps, vertical.depth, vertical.loudness) == (
        720,
        1280,
        30,
        10,
        -14,
    )
    assert vertical.safe == (0.12, 0.80)
    assert (btv.Profile.landscape(1920, 24).height, btv.Profile.square(1080, 30).height) == (1080, 1080)
    with pytest.raises(InvalidError, match="depth"):
        btv.Profile.vertical(720, 30, depth=12)


# ---- the song: a stand-in for bullterrier_audio -------------------------------------------------------------------


@dataclass
class Event:
    t: float
    strength: float


class FakeSound:
    """A 20 s stereo song: beats every half second, a drop at 14, kicks, two sections, rising bass; it keeps what was
    done to it."""

    def __init__(self, start: float = 0.0, end: float = 20.0, ops: tuple[Any, ...] = ()) -> None:
        self.start, self.end, self.ops = start, end, ops

    rate, channels = 4, 2

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def samples(self) -> np.ndarray:
        return np.stack([np.arange(8, dtype=np.float32), -np.arange(8, dtype=np.float32)])  # one row a channel

    def grid(self) -> Any:
        return types.SimpleNamespace(beats=np.arange(0.0, 20.0, 0.5), downbeats=np.arange(0.0, 20.0, 2.0))

    def drops(self) -> list[Event]:
        return [Event(5.0, 0.4), Event(14.0, 0.9)]

    def hits(self, hit: str) -> list[Event]:
        assert hit == "KICK"
        return [Event(t, strength) for t, strength in ((9.0, 0.2), (10.5, 0.9), (12.0, 0.5), (21.0, 1.0))]

    def sections(self) -> list[Any]:
        return [
            types.SimpleNamespace(start=0.0, end=8.0, label="a"),
            types.SimpleNamespace(start=8.0, end=20.0, label="b"),
        ]

    def cut(self, start: float, end: float) -> FakeSound:
        return FakeSound(start, end, (*self.ops, ("cut", start, end)))

    def fade(self, in_: float, out: float) -> FakeSound:
        return FakeSound(self.start, self.end, (*self.ops, ("fade", in_, out)))

    def normalised(self, lufs: float) -> FakeSound:
        return FakeSound(self.start, self.end, (*self.ops, ("lufs", lufs)))

    def energy(self, band: str) -> Any:
        assert band == "BASS"
        values = np.arange(self.start, self.end, 1.0 / 10)  # rises with time, ten a second
        scaled = (values - values.min()) / (values.max() - values.min())
        return types.SimpleNamespace(percentile_scaled=lambda: types.SimpleNamespace(rate=10.0, values=scaled))


@pytest.fixture
def audio(monkeypatch: pytest.MonkeyPatch) -> FakeSound:
    """`bullterrier_audio` as the adapter finds it: its `Hit` and `Band` names, and a song to hand over."""
    library = types.ModuleType("bullterrier_audio")
    library.Hit = types.SimpleNamespace(KICK="KICK", SNARE="SNARE", HAT="HAT")  # type: ignore[attr-defined]
    library.Band = types.SimpleNamespace(BASS="BASS")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bullterrier_audio", library)
    return FakeSound()


def test_the_song_is_cut_to_its_span_and_everything_it_knows_is_in_piece_seconds(audio: FakeSound):
    piece, _ = piece_of(end=10.0)
    music = piece.song(audio, btv.around_drop(before=4.0, length=10.0), fade_out=0.5)
    assert piece.duration == 10.0
    assert music.drop == 4.0, "the strongest drop is at 14, in a span that starts at 10"
    assert [k["t"] for k in music.kicks] == [0.5, 2.0], "kicks at 10.5 and 12; 9 and 21 are outside"
    assert music.beats[:3] == [0.0, 0.5, 1.0]
    assert music.tempo == pytest.approx(120.0)
    assert [tuple(s) for s in music.sections] == [(0.0, 10.0, "b")], "section a ends before the span"
    assert music.duration == 10.0


def test_a_loud_hit_drives_an_envelope_higher_than_a_soft_one(audio: FakeSound):
    lib = pytest.importorskip("bullterrier_control.lib")
    piece, _ = piece_of(end=10.0)
    music = piece.song(audio, btv.between(10.0, 20.0))
    assert music.kicks == [{"t": 0.5, "strength": 0.9}, {"t": 2.0, "strength": 0.5}], "each hit keeps its strength"
    flare = lib.envelope(events=music.kicks, attack=0.0, decay=0.2)
    assert flare.compute([0.5, 2.0]) == pytest.approx([0.9, 0.5]), "the peak is the hit's strength"


def test_bars_run_downbeat_to_downbeat_to_the_end_and_phrases_group_them(audio: FakeSound):
    piece, _ = piece_of(end=10.0)
    music = piece.song(audio, btv.between(10.0, 20.0))
    assert [tuple(b) for b in music.bars] == [(0.0, 2.0), (2.0, 4.0), (4.0, 6.0), (6.0, 8.0), (8.0, 10.0)]
    assert [tuple(p) for p in music.phrases(bars=4)] == [(0.0, 8.0), (8.0, 10.0)], "the last phrase may be short"
    assert [tuple(p) for p in music.phrases(bars=1)] == [tuple(b) for b in music.bars]
    with pytest.raises(InvalidError, match="at least 1 bar"):
        music.phrases(bars=0)


def test_levels_are_plain_data_scaled_over_the_span_and_over_a_stretch(audio: FakeSound):
    piece, _ = piece_of(end=10.0)
    music = piece.song(audio, btv.between(10.0, 20.0))
    levels = music.band("bass")
    assert (levels.rate, levels.start, len(levels.values)) == (10.0, 0.0, 100)
    assert (levels.values[0], levels.values[-1]) == (0.0, 1.0), "the span's own range"
    tail = music.band("bass", over=(5.0, None))
    assert (tail.start, len(tail.values)) == (5.0, 50)
    assert isinstance(levels.values, np.ndarray)


def test_a_song_without_a_drop_in_the_piece_and_a_second_song_are_refused(audio: FakeSound):
    piece, _ = piece_of(end=10.0)
    music = piece.song(audio, btv.between(0.0, 4.0))
    with pytest.raises(InvalidError, match="no drop"):
        music.drop  # noqa: B018  (the drops at 5 and 14 are outside 0 to 4)
    with pytest.raises(InvalidError, match="song already"):
        piece.song(audio, btv.whole())
    with pytest.raises(InvalidError, match="past the song's end"):
        btv.Piece(piece.profile).song(audio, btv.around_drop(before=4.0, length=30.0))


def test_the_song_reaches_the_encoder_cut_and_interleaved(audio: FakeSound, ffmpeg: Path, tmp_path: Path):
    piece, _ = piece_of(end=2.0)
    piece.song(audio, btv.between(0.0, 2.0), fade_in=0.25, fade_out=0.5)
    piece["a"].map("level", Time())
    piece.render(tmp_path / "clip.mp4")
    assert (tmp_path / "clip.mp4").stat().st_size == 8 * FRAME_BYTES, "two seconds at four a second"
    wav = (tmp_path / "sound.wav").read_bytes()
    assert (wav[8:16], int.from_bytes(wav[22:24], "little"), int.from_bytes(wav[24:28], "little")) == (
        b"WAVEfmt ",
        2,
        4,
    )
    samples = np.frombuffer(wav[56:], dtype="<f4")
    # the fake gives one row a channel, [0..7] and [-0..-7]; the encoder wants them interleaved by frame
    assert samples.tolist() == [0.0, -0.0, 1.0, -1.0, 2.0, -2.0, 3.0, -3.0, 4.0, -4.0, 5.0, -5.0, 6.0, -6.0, 7.0, -7.0]


def test_a_missing_audio_library_is_a_port_error_that_says_how_to_get_it(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "bullterrier_audio", None)
    piece, _ = piece_of()
    with pytest.raises(PortError, match="install bullterrier-audio"):
        piece.song(object(), btv.whole())


def test_a_slow_picture_in_one_thread_does_not_lock_another_threads_piece_calls():
    """A piece call waiting for another thread's call must not hold the GIL while it waits: that thread may need it."""
    entered, release = threading.Event(), threading.Event()

    class Slow(FakeScene):
        def parameters(self) -> dict[str, Described]:
            entered.set()
            release.wait()  # a picture that takes its time, with the GIL free, as a scene's render does
            return super().parameters()

    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4))
    adding = threading.Thread(target=lambda: piece.clip("slow", Slow(), end=1.0))
    adding.start()
    entered.wait()
    copying = threading.Thread(target=piece.copy)  # needs what the first thread holds
    copying.start()
    release.set()  # only runs if the copying thread is not holding the GIL while it waits
    adding.join()
    copying.join()
    assert piece["slow"].name == "slow"


def test_a_sheet_is_the_chosen_moments_side_by_side(ffmpeg: Path, tmp_path: Path):
    piece, _ = piece_of()
    piece["a"].map("level", Time())
    out = tmp_path / "sheet.png"
    piece.sheet(out, [0.0, 0.5], width=6)
    data = out.read_bytes()
    cell_width, gap = WIDTH, 6  # the fake scene draws 4 by 6 whatever size it is asked for; the gap is the library's
    row = (2 * cell_width + gap) * 6  # bytes in a row of the sheet
    assert len(data) == row * HEIGHT
    pixel = lambda column: int.from_bytes(data[column * 6 : column * 6 + 2], "little")  # noqa: E731
    assert pixel(0) == 0, "the level at 0 s"
    assert pixel(cell_width) == round(0.12 * 65535), "the grey between the cells"
    assert pixel(cell_width + gap) == 32768, "the level at 0.5 s"


def test_a_sheet_in_columns_wraps_into_rows(ffmpeg: Path, tmp_path: Path):
    piece, _ = piece_of()
    out = tmp_path / "sheet.png"
    piece.sheet(out, [0.0, 0.25, 0.5], width=6, columns=2)
    gap = 6
    assert len(out.read_bytes()) == (2 * WIDTH + gap) * (2 * HEIGHT + gap) * 6
    with pytest.raises(InvalidError, match="column"):
        piece.sheet(out, [0.0], columns=0)
    with pytest.raises(InvalidError, match=r"last frame is at 0\.75"):
        piece.sheet(out, [1.0])


def test_a_sheet_that_cannot_be_made_is_an_invalid_error(tmp_path: Path):
    piece, _ = piece_of()
    with pytest.raises(InvalidError, match="at least one moment"):
        piece.sheet(tmp_path / "s.png", [])
    with pytest.raises(InvalidError, match="not inside the piece"):
        piece.sheet(tmp_path / "s.png", [0.5, 2.0])


def test_render_all_makes_one_file_for_each_name_and_names_the_piece_that_fails(ffmpeg: Path, tmp_path: Path):
    good, _ = piece_of()
    good["a"].map("level", Time())
    other = good.copy()
    made = btv.render_all({"one": good, "two": other}, tmp_path / "out" / "deep", workers=1)
    assert sorted(made) == ["one", "two"]
    assert [p.name for p in made.values()] == ["one.mp4", "two.mp4"]
    assert made["one"].read_bytes() == made["two"].read_bytes() != b""
    broken = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4))  # nothing gives it a length
    with pytest.raises(InvalidError, match="piece `broken`"):
        btv.render_all({"first": good, "broken": broken}, tmp_path / "again")
    assert (tmp_path / "again" / "first.mp4").exists(), "what was made before the failure is kept"
    with pytest.raises(InvalidError, match="file name"):
        btv.render_all({"a/b": good}, tmp_path / "x")


def test_a_render_says_how_many_frames_it_drew_and_a_held_frame_is_not_drawn_again(ffmpeg: Path, tmp_path: Path):
    held, _ = piece_of()
    held["a"].set({"level": 0.5})
    assert held.render(tmp_path / "held.mp4") == btv.RenderStats(frames=4, drawn=1, composed=0)
    assert first_values(tmp_path / "held.mp4") == [32768] * 4, "every frame is there, drawn once"
    moving, _ = piece_of()
    moving["a"].map("level", Time())
    assert moving.render(tmp_path / "moving.mp4") == btv.RenderStats(frames=4, drawn=4, composed=0)


class Scaling(FakeScene):
    """A picture that draws its 2:3 shape at whatever size it is asked for, as a scene does."""

    def render(self, size: int) -> np.ndarray:
        return np.zeros((size, size * 2 // 3, 4), dtype=np.float32)

    def with_values(self, values: dict[str, Any]) -> Scaling:
        return Scaling()


def test_a_draft_is_the_same_piece_smaller_and_slower_and_the_original_is_unchanged(ffmpeg: Path, tmp_path: Path):
    piece = btv.Piece(btv.Profile(8, 12, 4))
    piece.clip("a", Scaling(), end=1.0)
    draft = piece.draft(0.5, fps=2)
    assert (draft.profile.width, draft.profile.height, draft.profile.fps) == (4, 6, 2)
    assert (piece.profile.width, piece.profile.height, piece.profile.fps) == (8, 12, 4), "the original is as it was"
    assert draft.frame(0.0).shape == (6, 4, 4)
    assert piece.frame(0.0).shape == (12, 8, 4)
    assert draft.render(tmp_path / "draft.mp4").frames == 2, "one second at two a second"
    assert piece.draft().profile.width == 4, "half size is the default"
    with pytest.raises(InvalidError, match="positive"):
        piece.draft(0)


@dataclass(frozen=True)
class Handle:
    """Anything with an `.address`: the only thing video asks of a typed parameter."""

    address: str


def test_a_handle_stands_in_for_an_address_in_map_and_set():
    piece, scene = piece_of()
    values: dict[str | Handle, object] = {Handle("title"): "PILOT", "mode": "screen"}
    piece["a"].map(Handle("level"), Constant(0.5)).set(values)
    piece.frame(0.0)
    seen = scene.seen[-1]
    assert (seen["level"], seen["title"], seen["mode"]) == (0.5, "PILOT", "screen")


def test_an_address_mapped_by_string_is_refused_again_by_handle_naming_the_string():
    piece, _ = piece_of()
    piece["a"].map("level", Time())
    with pytest.raises(InvalidError, match=r"`level`.*already mapped"):
        piece["a"].map(Handle("level"), Constant(1.0))


def test_a_handle_to_a_missing_address_gets_the_nearest_names_and_set_stays_all_or_nothing():
    piece, scene = piece_of()
    with pytest.raises(InvalidError, match=r"`levle`.*`level`"):
        piece["a"].map(Handle("levle"), Time())
    with pytest.raises(InvalidError, match="levle"):
        piece["a"].set({Handle("title"): "X", Handle("levle"): 1.0})
    piece.frame(0.0)
    assert "title" not in scene.seen[-1]


def test_a_key_that_is_neither_a_string_nor_a_handle_is_a_type_error():
    piece, _ = piece_of()
    with pytest.raises(TypeError, match="address"):
        piece["a"].map(3, Time())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="address"):
        piece["a"].set({None: 1.0})  # type: ignore[type-var]


# the camera and the transitions: the compose adapter is scene, so those tests need it (skipped without it)


class Still:
    """A picture that is one given array whatever it is asked."""

    def __init__(self, pixels: np.ndarray) -> None:
        self.pixels = pixels.astype(np.float32)

    def parameters(self) -> dict[str, Described]:
        return {}

    def with_values(self, values: dict[str, Any]) -> Still:
        return self

    def render(self, size: int) -> np.ndarray:
        return self.pixels


def stripes(*colours: tuple[float, float, float], height: int = 4, each: int = 2) -> np.ndarray:
    """A picture `height` high whose columns are the `colours`, `each` columns wide, opaque."""
    row = np.repeat(np.array([(*c, 1.0) for c in colours], dtype=np.float32), each, axis=0)
    return np.repeat(row[None], height, axis=0)


RED, GREEN, BLUE, WHITE = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 1.0, 1.0)


def camera_piece(pixels: np.ndarray, **camera: Any) -> btv.Piece:
    """A one-second piece of `pixels` seen through a camera of constants."""
    pytest.importorskip("bullterrier_scene")
    height, width = pixels.shape[:2]
    piece = btv.Piece(btv.Profile(width, height, 4.0))
    piece.clip("a", Still(pixels), end=1.0)
    return piece.camera(**{name: Constant(value) for name, value in camera.items()})


def test_a_camera_zoom_scales_about_the_centre():
    source = stripes(RED, GREEN, BLUE, WHITE)  # 8 columns, two to a colour
    shown = camera_piece(source, zoom=2.0).frame(0.0)
    # by hand: output column c looks at source x = 4 + (c + 0.5 - 4) / 2: 1 is at 2.75 (green), 6 at 5.25 (blue)
    np.testing.assert_allclose(shown[:, 1], np.tile([*GREEN, 1.0], (4, 1)), atol=1e-4)
    np.testing.assert_allclose(shown[:, 6], np.tile([*BLUE, 1.0], (4, 1)), atol=1e-4)


def test_dx_and_dy_are_fractions_of_the_long_side_and_move_the_picture_right_and_down():
    source = stripes(RED, GREEN, BLUE, WHITE)
    right = camera_piece(source, dx=0.25).frame(0.0)  # 2 of the 8 pixels
    np.testing.assert_allclose(right[:, 3], np.tile([*RED, 1.0], (4, 1)), atol=1e-4)  # source column 1
    np.testing.assert_allclose(right[:, 4], np.tile([*GREEN, 1.0], (4, 1)), atol=1e-4)  # source column 2
    assert right[:, :2, 3].max() == 0.0, "what was moved off leaves the frame clear"
    down = camera_piece(source, dy=0.25).frame(0.0)  # 2 of the 4 rows
    np.testing.assert_allclose(down[2:], source[:2], atol=1e-4)
    assert down[:2, :, 3].max() == 0.0


def test_a_positive_rotation_turns_the_picture_clockwise():
    source = np.zeros((4, 4, 4), dtype=np.float32)
    source[..., 2] = source[..., 3] = 1.0  # blue
    source[:2, :2] = [1.0, 0.0, 0.0, 1.0]  # red top left
    shown = camera_piece(source, rotate=90.0).frame(0.0)
    # a quarter turn clockwise takes the top left corner to the top right
    np.testing.assert_allclose(shown[0, 3], [1.0, 0.0, 0.0, 1.0], atol=1e-3)
    np.testing.assert_allclose(shown[0, 0], [0.0, 0.0, 1.0, 1.0], atol=1e-3)


MAGENTA = (1.0, 0.0, 1.0, 1.0)


def title_over(source: np.ndarray, **camera: Any) -> btv.Piece:
    """`source` through a camera of constants, and over it from 0.5 s a clear picture with a magenta corner."""
    title = np.zeros((4, 8, 4), dtype=np.float32)
    title[:2, :2] = MAGENTA
    piece = camera_piece(source, **camera)
    piece.overlay("title", Still(title), start=0.5)
    return piece


def test_an_overlay_stays_put_while_the_camera_moves_the_picture_under_it():
    source = stripes(RED, GREEN, BLUE, WHITE)
    shaken = title_over(source, dx=0.25).frame(0.75)  # the picture 2 of the 8 pixels right
    np.testing.assert_allclose(shaken[:2, :2], np.tile(MAGENTA, (2, 2, 1)), atol=1e-4)  # the corner, where it was drawn
    np.testing.assert_allclose(shaken[2:, 0], np.zeros((2, 4)), atol=1e-4)  # the moved-off ground is clear under it
    np.testing.assert_allclose(shaken[:, 3], np.tile([*RED, 1.0], (4, 1)), atol=1e-4)  # source column 1, moved
    still = title_over(source).frame(0.75)
    np.testing.assert_allclose(still[:2, :2], shaken[:2, :2], atol=1e-4)
    np.testing.assert_allclose(still[2:], source[2:], atol=1e-4)


def test_an_overlay_shows_only_between_its_start_and_end_and_leaves_the_length_alone():
    piece = title_over(stripes(RED, GREEN, BLUE, WHITE))
    np.testing.assert_allclose(piece.frame(0.25)[0, 0], [*RED, 1.0], atol=1e-4)  # before it starts
    np.testing.assert_allclose(piece.frame(0.5)[0, 0], MAGENTA, atol=1e-4)
    assert piece.duration == 1.0, "an overlay with no end runs to the piece's end and does not set it"
    assert piece["title"].name == "title"
    longer = camera_piece(stripes(RED, GREEN, BLUE, WHITE))
    longer.overlay("late", Still(np.zeros((4, 8, 4), np.float32)), start=0.0, end=9.0)
    assert longer.duration == 1.0


def test_an_overlay_cannot_be_a_transition_end_nor_made_without_scene(monkeypatch: pytest.MonkeyPatch):
    piece = title_over(stripes(RED, GREEN, BLUE, WHITE))
    piece.clip("b", Still(stripes(BLUE, BLUE, BLUE, BLUE)), start=1.0, end=2.0)
    with pytest.raises(InvalidError, match=r"title.*overlay"):
        piece.transition("a", "title", 1.0, 0.5)
    monkeypatch.setitem(sys.modules, "bullterrier_scene", None)
    with pytest.raises(PortError, match="bullterrier_scene"):
        btv.Piece(btv.Profile(8, 4, 4.0)).overlay("t", Still(np.zeros((4, 8, 4))))


def transition_piece(kind: Any, a: np.ndarray, b: np.ndarray) -> btv.Piece:
    """`a` until two seconds, `b` from one: a one second transition centred on 1.5 covers the overlap."""
    pytest.importorskip("bullterrier_scene")
    piece = btv.Piece(btv.Profile(a.shape[1], a.shape[0], 4.0))
    piece.clip("a", Still(a), end=2.0)
    piece.clip("b", Still(b), start=1.0, end=3.0)
    return piece.transition("a", "b", 1.5, 1.0, kind)


def test_a_dissolve_midway_is_the_average_of_both_clips():
    a, b = stripes(RED, GREEN, BLUE, WHITE), stripes(WHITE, BLUE, GREEN, RED)
    piece = transition_piece(btv.Dissolve(), a, b)
    np.testing.assert_allclose(piece.frame(1.5), (a + b) / 2, atol=1e-3)
    np.testing.assert_allclose(piece.frame(1.0), a, atol=1e-4)  # the start is the first clip alone
    np.testing.assert_allclose(piece.frame(2.0), b, atol=1e-4)  # and the end the second


@pytest.mark.parametrize("kind", ["light", "dark"])
def test_a_sweep_shows_only_the_first_clip_at_its_start_and_only_the_second_at_its_end(kind: str):
    a, b = stripes(RED, GREEN, BLUE, WHITE), stripes(WHITE, BLUE, GREEN, RED)
    piece = transition_piece(btv.Sweep(kind), a, b)
    np.testing.assert_allclose(piece.frame(1.0), a, atol=1e-4)
    np.testing.assert_allclose(piece.frame(2.0 - 1e-6), b, atol=1e-3)
    middle = piece.frame(1.5)  # the edge runs left to right: the second clip is behind it, on the left
    np.testing.assert_allclose(middle[:, 0, :3], b[:, 0, :3], atol=1e-2)
    np.testing.assert_allclose(middle[:, -1, :3], a[:, -1, :3], atol=1e-2)


def test_a_light_sweep_brightens_the_edge_and_a_dark_one_darkens_it():
    grey = np.full((4, 8, 4), 0.5, dtype=np.float32)
    grey[..., 3] = 1.0
    light = transition_piece(btv.Sweep("light", feather=0.5), grey, grey).frame(1.5)
    dark = transition_piece(btv.Sweep("dark", feather=0.5), grey, grey).frame(1.5)
    assert light[..., :3].max() > 0.6, "the white bar adds light on the edge"
    assert dark[..., :3].min() < 0.4, "the black bar takes light off it"
    assert abs(light[0, 0, 0] - 0.5) < 1e-3, "away from the edge nothing changes"


def test_a_piece_with_no_camera_or_transition_never_needs_scene(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setitem(sys.modules, "bullterrier_scene", None)  # importing it fails
    piece, _ = piece_of()
    piece["a"].map("level", Constant(0.5))
    assert piece.frame(0.0)[0, 0, 0] == 0.5
    with pytest.raises(PortError, match="bullterrier_scene is not installed"):
        piece.camera(zoom=Constant(2.0))


def test_a_camera_at_rest_is_never_composed_and_a_moving_one_always(ffmpeg: Path, tmp_path: Path):
    pytest.importorskip("bullterrier_scene")
    still = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0))
    still.clip("a", FakeScene(), end=1.0)
    still.camera(dx=Constant(0.0), zoom=Constant(1.0))
    assert still.render(tmp_path / "still.mp4").composed == 0
    moving = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0))
    moving.clip("a", FakeScene(), end=1.0)
    moving.camera(zoom=lambda t: 1.0 + t)
    assert moving.render(tmp_path / "moving.mp4") == btv.RenderStats(
        frames=4, drawn=4, composed=3
    )  # the first frame's zoom is 1: at rest


def test_an_overlap_outside_a_transition_and_a_bad_kind_are_refused_naming_the_fix():
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0))
    piece.clip("a", FakeScene(), end=1.5)
    piece.clip("b", FakeScene(), start=1.0, end=2.0)
    with pytest.raises(InvalidError, match=r"overlap.*transition\(\"a\", \"b\""):
        piece.frame(0.0)
    with pytest.raises(InvalidError, match=r"light.*dark"):
        btv.Sweep("grey")
    with pytest.raises(InvalidError, match="Cut"):
        piece.transition("a", "b", 1.25, 0.5, "dissolve")  # type: ignore[arg-type]
    piece.transition("a", "b", 1.25, 0.5)  # a Cut covers the overlap and needs no scene
    assert piece.frame(0.0).shape == (HEIGHT, WIDTH, 4)


# a colour follows a signal through a Ramp


@dataclass(frozen=True)
class ByHandle:
    address: str


def test_a_ramp_hands_the_picture_a_triple_of_floats_per_frame_from_one_bulk_read():
    piece, scene = piece_of()
    piece["a"].map(ByHandle("tint"), btv.Ramp("#000", (1.0, 0.5, 0.0), lambda t: np.asarray(t) / 0.75))
    for i in range(4):  # 0, 1/3, 2/3, 1
        piece.frame(i / 4.0)
    first, last = scene.seen[-4]["tint"], scene.seen[-1]["tint"]
    assert first == (0.0, 0.0, 0.0), "the first stop is exact, a tuple of floats"
    assert last == (1.0, 0.5, 0.0), "the last stop is exact, not rounded to 8 bits"
    assert all(isinstance(c, float) for c in last)


def test_a_ramp_takes_hex_short_hex_triples_and_arrays_as_stops():
    piece, scene = piece_of()
    piece["a"].map("tint", btv.Ramp("#ff0000", "#00f", np.array([0.0, 1.0, 0.0]), Constant(1.0)))
    piece.frame(0.0)
    assert scene.seen[-1]["tint"] == (0.0, 1.0, 0.0)


def test_a_ramp_is_refused_where_it_does_not_belong_and_a_bare_signal_for_a_colour():
    piece, _ = piece_of()
    ramp = btv.Ramp("#000", "#fff", Constant(0.5))
    with pytest.raises(InvalidError, match=r"`level`.*not a colour"):
        piece["a"].map("level", ramp)
    with pytest.raises(InvalidError, match=r"`tint`.*colour.*btv\.Ramp"):
        piece["a"].map("tint", Constant(0.5))
    with pytest.raises(InvalidError, match="two or more colours"):
        btv.Ramp("#000", Constant(0.5))
    with pytest.raises(InvalidError, match="not a colour"):
        piece["a"].map("tint", btv.Ramp("red", "#fff", Constant(0.5)))
    with pytest.raises(InvalidError, match="ramp is Ramp"):
        btv.Ramp(Constant(0.5))


def test_a_mapped_colour_changes_a_scenes_lit_pixels_across_frames():
    bts = pytest.importorskip("bullterrier_scene")
    height, width = 16, 24
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    photo = np.stack([x / width, y / height, (x + y) % 7 / 7], axis=-1).astype(np.float32)
    depth = np.clip(1.5 - np.hypot(x - width / 2, y - height / 2) / (0.25 * width), 0, 1).astype(np.float32)
    lamp = {"steps": [{"effect": "point_light", "params": {"color": "#ffe2b8"}}]}
    scene = bts.Scene(width, height).add(
        bts.Layer.fill("#202020").named("ground"),
        bts.Layer.picture(photo, maps={"depth": depth}).look(lamp).named("glow"),
    )
    piece = btv.Piece(btv.Profile(width, height, 4.0))
    piece.clip("lamp", scene, end=1.0).map(
        "glow.look.point_light.color", btv.Ramp("#3060ff", "#ff2020", lambda t: np.asarray(t) / 0.75)
    )
    frames = np.stack([piece.frame(i / 4.0) for i in range(4)])
    red_over_blue = (frames[..., 0] - frames[..., 2]).mean(axis=(1, 2))
    assert np.all(np.diff(red_over_blue) > 1e-4), f"the lamp turns from blue to red: {red_over_blue}"


def test_a_looped_piece_renders_when_every_mapping_closes_and_names_the_one_that_does_not(ffmpeg: Path, tmp_path: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0), loop=True)
    piece.clip("a", FakeScene(), end=1.0)
    piece["a"].map("angle", lambda times: times * 360.0)  # 0 at the start, 360 (= 0) at the end of the one second
    assert piece.render(tmp_path / "loop.mp4").frames == 4
    piece["a"].map("level", Time())
    with pytest.raises(InvalidError, match=r"`level` of clip `a` is 0 at 0 s and 1 at 1 s"):
        piece.render(tmp_path / "loop2.mp4")


def test_a_draft_and_a_copy_of_a_looped_piece_stay_looped(ffmpeg: Path, tmp_path: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0), loop=True)
    piece.clip("a", FakeScene(), end=1.0)
    piece["a"].map("level", Time())
    for variant in (piece.copy(), piece.draft(1.0)):
        with pytest.raises(InvalidError, match="does not close"):
            variant.render(tmp_path / "x.mp4")


def test_a_looped_piece_with_two_clips_is_refused(ffmpeg: Path, tmp_path: Path):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 4.0), loop=True)
    piece.clip("a", FakeScene(), end=1.0)
    piece.clip("b", FakeScene(), start=1.0, end=2.0)
    with pytest.raises(InvalidError, match="one clip"):
        piece.render(tmp_path / "x.mp4")


def test_a_looped_piece_with_a_song_lasts_whole_frames_and_the_music_says_so(
    audio: FakeSound, ffmpeg: Path, tmp_path: Path
):
    piece = btv.Piece(btv.Profile(WIDTH, HEIGHT, 24.0), loop=True)
    piece.clip("a", FakeScene())
    music = piece.song(audio, btv.between(0.0, 7.3846))  # 177.2 frames: 177 whole ones, 7.375 s
    assert piece.duration == music.duration == 177 / 24
    turn = piece.duration
    piece["a"].map("angle", lambda times: times * 360.0 / turn)  # closes at the piece's own duration
    assert piece.render(tmp_path / "loop.mp4").frames == 177


# ---- transparent export: the files are read back with the real ffmpeg (skipped where it is not installed) ----------

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None, reason="needs ffmpeg and ffprobe on PATH"
)
CLEAR_SIDE = 8  # the left half of the logo picture is clear, the right half drawn
SIZE = 16


class Logo:
    """A picture of a drawn red right half (alpha one) and a clear left half (alpha zero)."""

    def parameters(self) -> dict[str, Described]:
        return {}

    def with_values(self, values: dict[str, Any]) -> Logo:
        return self

    def render(self, size: int) -> np.ndarray:
        pixels = np.zeros((SIZE, SIZE, 4), dtype=np.float32)
        pixels[:, CLEAR_SIDE:] = [1.0, 0.0, 0.0, 1.0]
        return pixels


class HalfGlass(Logo):
    """A picture of red at half alpha everywhere: a soft edge or a glow."""

    def render(self, size: int) -> np.ndarray:
        return np.full((SIZE, SIZE, 4), [1.0, 0.0, 0.0, 0.5], dtype=np.float32)


def logo_piece(*, start: float = 0.0, **profile: Any) -> btv.Piece:
    piece = btv.Piece(btv.Profile(SIZE, SIZE, 4, **profile))
    piece.clip("logo", Logo(), start=start, end=start + 1.0)
    return piece


def probe(path: Path, entry: str, stream: str = "v:0") -> str:
    """One field of a stream, read by ffprobe."""
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            stream,
            "-show_entries",
            f"stream={entry}",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return result.stdout.strip()


def decoded(path: Path, frame: int = 0) -> np.ndarray:
    """One frame of the file as 8-bit RGBA `(SIZE, SIZE, 4)`, decoded by ffmpeg."""
    result = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            f"select=eq(n\\,{frame})",
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgba",
            "-",
        ],
        capture_output=True,
        check=True,
    )
    return np.frombuffer(result.stdout, dtype=np.uint8).reshape(SIZE, SIZE, 4)


def assert_logo(pixels: np.ndarray) -> None:
    """Clear (alpha near 0) where nothing is drawn, opaque red where the logo is, within the codecs' rounding."""
    assert pixels[:, :CLEAR_SIDE, 3].max() <= 2, "the left half stays clear"
    assert pixels[:, CLEAR_SIDE:, 3].min() >= 253, "the right half stays opaque"
    drawn = pixels[:, CLEAR_SIDE:, :3].astype(int)
    assert (drawn[..., 0] >= 250).all(), "red, not blended with black"
    assert (drawn[..., 1:] <= 6).all(), "and nothing else"


@needs_ffmpeg
def test_a_mov_with_alpha_is_prores_4444_and_reads_back_clear_where_clear_and_opaque_where_drawn(tmp_path: Path):
    logo_piece(alpha=True).render(tmp_path / "logo.mov")
    assert probe(tmp_path / "logo.mov", "codec_name") == "prores"
    assert probe(tmp_path / "logo.mov", "codec_tag_string") == "ap4h", "the 4444 profile"
    assert probe(tmp_path / "logo.mov", "pix_fmt").startswith("yuva444p"), (
        "4:4:4 with an alpha plane (ffprobe says 12-bit)"
    )
    assert_logo(decoded(tmp_path / "logo.mov"))
    assert_logo(decoded(tmp_path / "logo.mov", frame=3))


@needs_ffmpeg
@pytest.mark.parametrize("name", ["glass.mov", "glass_%04d.png"])
def test_partial_alpha_is_kept_straight_not_darkened_into_the_colour(name: str, tmp_path: Path):
    piece = btv.Piece(btv.Profile(SIZE, SIZE, 4, alpha=True))
    piece.clip("glass", HalfGlass(), end=1.0)
    piece.render(tmp_path / name)
    pixels = decoded(tmp_path / name.replace("%04d", "0001"))
    assert abs(int(pixels[..., 3].mean()) - 128) <= 2, "half alpha"
    assert pixels[..., 0].min() >= 250, "full red under it: straight alpha, as editors read it"


@needs_ffmpeg
def test_a_png_sequence_with_alpha_is_one_numbered_rgba_file_a_frame(tmp_path: Path):
    logo_piece(alpha=True).render(tmp_path / "logo_%04d.png")
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"logo_{n:04d}.png" for n in range(1, 5)]
    assert probe(tmp_path / "logo_0001.png", "pix_fmt") == "rgba"
    for number in (1, 4):
        assert_logo(decoded(tmp_path / f"logo_{number:04d}.png"))


@needs_ffmpeg
def test_a_moment_no_clip_covers_is_clear_in_a_file_with_alpha_and_black_without(tmp_path: Path):
    logo_piece(start=0.5, alpha=True).render(tmp_path / "late.mov")
    assert decoded(tmp_path / "late.mov", frame=0)[..., 3].max() <= 2, "nothing drawn at the start: clear"
    assert decoded(tmp_path / "late.mov", frame=3)[:, CLEAR_SIDE:, 3].min() >= 253
    logo_piece(start=0.5).render(tmp_path / "late.mp4")
    assert probe(tmp_path / "late.mp4", "pix_fmt") == "yuv420p"


@needs_ffmpeg
def test_the_soundtrack_stays_in_the_mov_with_alpha(audio: FakeSound, tmp_path: Path):
    piece = logo_piece(alpha=True)
    piece.song(audio, btv.between(0.0, 1.0))
    piece.render(tmp_path / "logo.mov")
    assert probe(tmp_path / "logo.mov", "codec_name", "a:0") == "pcm_s24le"


@needs_ffmpeg
@pytest.mark.parametrize("name", ["logo.mp4", "logo.gif"])
def test_a_format_that_cannot_hold_alpha_refuses_naming_the_ones_that_can(name: str, tmp_path: Path):
    with pytest.raises(PortError, match=rf"{name}.*\.mov.*%04d\.png"):
        logo_piece(alpha=True).render(tmp_path / name)
    assert list(tmp_path.iterdir()) == []


def test_a_profile_says_whether_it_keeps_alpha_and_a_draft_and_a_copy_keep_it():
    assert not btv.Profile(SIZE, SIZE, 4).alpha
    for make in (btv.Profile, btv.Profile.vertical, btv.Profile.landscape, btv.Profile.square):
        args = (SIZE, SIZE, 4) if make is btv.Profile else (SIZE * 4, 4)
        assert make(*args, alpha=True).alpha
    piece = logo_piece(alpha=True)
    assert piece.draft(0.5).profile.alpha
    assert piece.copy().profile.alpha


RENDER_PEAK = """
import resource, sys, types
import numpy as np
import bullterrier_video as btv

SIDE, frames = 512, int(sys.argv[2])


class Picture:
    def __init__(self, level=0.0):
        self.level = level

    def parameters(self):
        level = types.SimpleNamespace(kind="float", meaning="", unit="fraction", min=0.0, max=1.0, cyclic=False)
        return {"level": level}

    def with_values(self, values):
        return Picture(values["level"])

    def render(self, size):
        return np.full((SIDE, SIDE, 4), self.level, dtype=np.float32)


class Ramp:
    def sample(self, times):
        return np.asarray(times) / (frames / 4)


piece = btv.Piece(btv.Profile(SIDE, SIDE, 4))
piece.clip("a", Picture(), end=frames / 4).map("level", Ramp())
assert piece.render(sys.argv[1]).drawn == frames, "every frame is a new picture"
peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(peak // 1024 if sys.platform == "darwin" else peak)  # kilobytes
"""


def render_peak_mb(frames: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> float:
    """The peak resident memory, in MB, of a process that renders `frames` distinct 512 by 512 frames (4 MB each)."""
    discard = tmp_path / "discard-ffmpeg"
    discard.write_text('#!/bin/sh\nfor a; do last="$a"; done\ncat > /dev/null\n: > "$last"\n', encoding="utf-8")
    discard.chmod(discard.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("BT_VIDEO_FFMPEG", str(discard))
    done = subprocess.run(
        [sys.executable, "-c", RENDER_PEAK, str(tmp_path / "out.mp4"), str(frames)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout) / 1024


def test_a_render_holds_no_more_memory_for_a_longer_piece(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A picture that keeps nothing: what the render itself holds is a few frames per worker, not the piece."""
    short = render_peak_mb(40, tmp_path, monkeypatch)
    long = render_peak_mb(400, tmp_path, monkeypatch)
    assert long - short < 300, (
        f"360 more distinct frames (1440 MB if kept) grew the peak from {short:.0f} to {long:.0f} MB"
    )


@given(
    t=st.floats(min_value=-1000.0, max_value=1000.0),
    later=st.floats(min_value=0.0, max_value=10.0),
    fps=st.sampled_from([24.0, 25.0, 29.97, 30.0, 60.0]),
)
def test_snap_is_the_nearest_frame_time(t: float, later: float, fps: float):
    piece = btv.Piece(btv.Profile(32, 48, fps))
    snapped = piece.snap(t)
    assert abs(snapped - t) <= 0.5 / fps + 1e-9, "no further than half a frame"
    assert abs(snapped * fps - round(snapped * fps)) < 1e-6, "a frame's own time"
    assert piece.snap(snapped) == snapped, "snapping again changes nothing"
    assert piece.snap(t + later) >= snapped, "a later moment is never snapped to an earlier frame"
