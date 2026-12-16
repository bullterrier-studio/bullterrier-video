//! Footage through the real ffmpeg: clips are written with colour-coded frames (frame `i` is a grey of `10 * (i + 1)`), then read
//! back by time. A test returns at once where ffmpeg or ffprobe is not installed (the Python tests skip with a reason).

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;

use bullterrier_video::ports::{Encode, Job};
use bullterrier_video::{Error, Ffmpeg, Footage, Frame, Image8};
use tempfile::TempDir;

const SIDES: (usize, usize) = (32, 48);

fn installed() -> bool {
    ["ffmpeg", "ffprobe"].iter().all(|program| {
        Command::new(program)
            .arg("-version")
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()
            .is_ok_and(|status| status.success())
    })
}

/// A clip of `count` frames at `fps` in `dir`. Frame `i` is two greys side by side: the left half `10 * (i % 24 + 1)`, the right half
/// `10 * (i / 24 + 1)`, so up to 576 frames are told apart.
fn clip(dir: &Path, count: usize, fps: f64) -> PathBuf {
    let path = dir.join(format!("clip-{count}-{fps}.mp4"));
    let mut frames = (0..count).map(|i| {
        let mut pixels = Vec::new();
        for _row in 0..SIDES.1 {
            for column in 0..SIDES.0 {
                #[expect(clippy::cast_precision_loss, reason = "a small test index")]
                let grey = 10.0 * ((if column < SIDES.0 / 2 { i % 24 } else { i / 24 }) as f32 + 1.0) / 255.0;
                pixels.extend_from_slice(&[grey, grey, grey, 1.0]);
            }
        }
        Frame::new(SIDES.0, SIDES.1, pixels)
    });
    let job = Job {
        path: &path,
        fps,
        depth: 8,
        codec: "h264",
        alpha: false,
        audio: None,
    };
    Ffmpeg::new("ffmpeg")
        .encode(&job, &mut frames)
        .unwrap_or_else(|e| unreachable!("{e}"));
    path
}

fn open(path: &Path) -> Result<Footage, Error> {
    Footage::open(Arc::new(Ffmpeg::new("ffmpeg")), path)
}

fn ready(path: &Path) -> Footage {
    open(path).unwrap_or_else(|e| unreachable!("{e}"))
}

/// The frame number a decoded frame shows: the greys of its left and right halves, read back.
fn shown(footage: &Footage, time: f64) -> i64 {
    let image: Image8 = footage.frame(time).unwrap_or_else(|e| unreachable!("{e}"));
    let grey = |x: usize| {
        let at = ((image.height() / 2) * image.width() + x) * 4;
        (i64::from(image.pixels()[at]) + 5) / 10 - 1
    };
    grey(image.width() / 4) + 24 * grey(3 * image.width() / 4)
}

fn dir() -> TempDir {
    TempDir::new().unwrap_or_else(|e| unreachable!("{e}"))
}

#[test]
fn a_time_gives_the_frame_shown_then() {
    if !installed() {
        return;
    }
    let dir = dir();
    let footage = ready(&clip(dir.path(), 10, 24.0));
    assert_eq!((footage.width(), footage.height()), SIDES);
    assert!((footage.rate() - 24.0).abs() < 1e-9);
    assert!((footage.duration() - 10.0 / 24.0).abs() < 1e-3);
    // a time anywhere inside frame i's interval, by hand: 0.1 s is 2.4 frames in, so the frame at index 2
    for (time, expected) in [(0.0, 0), (0.1, 2), (5.5 / 24.0, 5), (9.99 / 24.0, 9)] {
        assert_eq!(shown(&footage, time), expected, "at {time} s");
    }
}

#[test]
fn a_time_before_the_start_or_past_the_end_holds_the_nearest_frame() {
    if !installed() {
        return;
    }
    let dir = dir();
    let footage = ready(&clip(dir.path(), 10, 24.0));
    assert_eq!(shown(&footage, -3.0), 0);
    assert_eq!(shown(&footage, 60.0), 9);
}

#[test]
fn the_start_instant_of_a_frame_is_that_frame_whatever_the_rounding() {
    if !installed() {
        return;
    }
    let dir = dir();
    let footage = ready(&clip(dir.path(), 130, 30.0));
    // 123 / 30 * 30 is 122.99999999999999 in floating point, yet the instant 123 / 30 s starts frame 123
    assert_eq!(shown(&footage, 123.0 / 30.0), 123);
}

#[test]
fn a_clip_at_one_rate_read_at_another_gives_the_frame_shown_then() {
    if !installed() {
        return;
    }
    let dir = dir();
    let footage = ready(&clip(dir.path(), 24, 24.0));
    // 30 fps output from 24 fps footage, by hand: output frame k is at k/30 s, which is frame floor(k * 24 / 30)
    for (k, expected) in [
        (0_i64, 0_i64),
        (1, 0),
        (2, 1),
        (3, 2),
        (4, 3),
        (5, 4),
        (6, 4),
        (7, 5),
        (14, 11),
        (29, 23),
    ] {
        #[expect(clippy::cast_precision_loss, reason = "a small test index")]
        let time = k as f64 / 30.0;
        assert_eq!(shown(&footage, time), expected, "output frame {k}");
    }
}

#[test]
fn reading_forward_and_seeking_give_the_same_pictures_in_any_order() {
    if !installed() {
        return;
    }
    let dir = dir();
    // more frames than the ring keeps, so a request behind it has to seek
    let path = clip(dir.path(), 150, 24.0);
    let streamed = ready(&path);
    for index in 0..150_i64 {
        #[expect(clippy::cast_precision_loss, reason = "a small test index")]
        let time = (index as f64 + 0.5) / 24.0;
        let read = streamed.frame(time).unwrap_or_else(|e| unreachable!("{e}"));
        assert_eq!(shown(&streamed, time), index);
        if index % 7 == 0 {
            // a fresh footage asked for this one time only has to seek to it
            let sought = ready(&path).frame(time).unwrap_or_else(|e| unreachable!("{e}"));
            assert!(
                read.pixels() == sought.pixels(),
                "frame {index} differs, streamed and sought"
            );
        }
    }
    // out of order: to the end, back to the start, into the middle, a little ahead, far back, a little back, far ahead
    let scrambled = ready(&path);
    for index in [149_i64, 0, 100, 103, 20, 18, 140, 30, 31, 149, 0] {
        #[expect(clippy::cast_precision_loss, reason = "a small test index")]
        let time = (index as f64 + 0.5) / 24.0;
        assert_eq!(shown(&scrambled, time), index, "asked for {index} out of order");
    }
}

#[test]
fn a_phone_clip_turned_by_its_display_matrix_is_read_the_right_way_up() {
    if !installed() {
        return;
    }
    let dir = dir();
    // left half red, right half blue, in a 32 by 48 picture
    let mut pixels = Vec::new();
    for _row in 0..SIDES.1 {
        for column in 0..SIDES.0 {
            pixels.extend_from_slice(if column < SIDES.0 / 2 {
                &[0.9, 0.0, 0.0, 1.0]
            } else {
                &[0.0, 0.0, 0.9, 1.0]
            });
        }
    }
    let upright = dir.path().join("upright.mp4");
    let mut frames = std::iter::repeat_with(|| Frame::new(SIDES.0, SIDES.1, pixels.clone())).take(3);
    let job = Job {
        path: &upright,
        fps: 24.0,
        depth: 8,
        codec: "h264",
        alpha: false,
        audio: None,
    };
    Ffmpeg::new("ffmpeg")
        .encode(&job, &mut frames)
        .unwrap_or_else(|e| unreachable!("{e}"));
    // a counterclockwise quarter turn on display (ffmpeg's own documentation of `-display_rotation`): the left edge ends at the bottom
    let turned = dir.path().join("turned.mp4");
    let made = Command::new("ffmpeg")
        .args(["-y", "-loglevel", "error", "-display_rotation:v:0", "90", "-i"])
        .arg(&upright)
        .args(["-c", "copy"])
        .arg(&turned)
        .status()
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert!(made.success());
    let footage = ready(&turned);
    assert_eq!(
        (footage.width(), footage.height()),
        (SIDES.1, SIDES.0),
        "the sides swap"
    );
    let image = footage.frame(0.0).unwrap_or_else(|e| unreachable!("{e}"));
    let at = |x: usize, y: usize| {
        let i = (y * image.width() + x) * 4;
        let p = &image.pixels()[i..i + 3];
        (p[0] > 128, p[2] > 128)
    };
    assert_eq!(
        at(image.width() / 2, 2),
        (false, true),
        "the right half (blue) is now on top"
    );
    assert_eq!(
        at(image.width() / 2, image.height() - 3),
        (true, false),
        "the left half (red) is now at the bottom"
    );
}

#[test]
fn a_file_that_is_missing_or_not_video_or_a_missing_ffprobe_is_refused_in_words() {
    if !installed() {
        return;
    }
    let dir = dir();
    let message = |result: Result<Footage, Error>| match result {
        Err(Error::Port { port, message }) => format!("{port}: {message}"),
        other => unreachable!("expected a port refusal, got {:?}", other.map(|_| ())),
    };
    let text = message(open(&dir.path().join("nothing.mp4")));
    assert!(text.starts_with("decode: ") && text.contains("nothing.mp4"), "{text}");
    let not_video = dir.path().join("note.mp4");
    std::fs::write(&not_video, "hello").unwrap_or_else(|e| unreachable!("{e}"));
    let text = message(open(&not_video));
    assert!(text.contains("note.mp4") && text.contains("ffprobe"), "{text}");
    let real = clip(dir.path(), 3, 24.0);
    let text = message(Footage::open(Arc::new(Ffmpeg::new("/nonexistent/ffmpeg")), &real));
    assert!(text.contains("ffprobe") && text.contains("/nonexistent"), "{text}");
}
