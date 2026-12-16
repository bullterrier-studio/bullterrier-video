//! The ffmpeg adapter of the decode port: `ffprobe` once for the shape and grid of a clip, then `ffmpeg` as a separate program that
//! writes raw 8-bit RGBA frames to a pipe as they are pulled. Never linked, as the encoder (`ffmpeg.rs`).
//!
//! ffmpeg turns a phone's rotation (the display matrix) itself, `ffprobe` reports the unturned sides and the turn, so the adapter
//! swaps them to the picture as shown. The `fps` filter holds a clip of variable rate to a constant grid (its average rate), so
//! frame `i` is the one shown at `i / rate` however the file was made.

use std::io::{ErrorKind, Read};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdout, Command, Stdio};
use std::thread::JoinHandle;

use crate::error::Error;
use crate::ffmpeg::Ffmpeg;
use crate::ports::{Decode, Source};
use crate::types::{Image8, Seconds};

/// How many characters of the program's complaint an error carries (the end, where the cause is).
const STDERR_TAIL: usize = 2000;

impl Ffmpeg {
    /// `ffprobe`, which comes with ffmpeg: the program of the same folder (or on `PATH`, when ffmpeg is).
    fn probe_program(&self) -> PathBuf {
        self.program.with_file_name("ffprobe")
    }
}

impl Decode for Ffmpeg {
    fn probe(&self, path: &Path) -> Result<Source, Error> {
        if !path.is_file() {
            return Err(port(format!("cannot read `{}`: there is no such file", path.display())));
        }
        let program = self.probe_program();
        let output = Command::new(&program)
            .args([
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,avg_frame_rate,duration:stream_side_data=rotation:format=duration",
                "-of",
                "default",
            ])
            .arg(path)
            .stdin(Stdio::null())
            .output()
            .map_err(|e| missing_program(&program, "ffprobe", &e))?;
        if !output.status.success() {
            return Err(port(format!(
                "ffprobe could not read `{}`: {}",
                path.display(),
                tail(&String::from_utf8_lossy(&output.stderr))
            )));
        }
        parse_probe(&String::from_utf8_lossy(&output.stdout))
            .map_err(|problem| port(format!("`{}` {problem}", path.display())))
    }

    fn open(
        &self,
        path: &Path,
        source: &Source,
        from: Seconds,
    ) -> Result<Box<dyn Iterator<Item = Result<Image8, Error>> + Send>, Error> {
        let mut command = Command::new(&self.program);
        command.args(["-v", "error"]);
        if from > 0.0 {
            // a quarter of a frame early: the frame shown at `from` is the first read, the one before is not
            command.arg("-ss").arg(format!("{}", from - 0.25 / source.rate));
        }
        command
            .arg("-i")
            .arg(path)
            .args(["-map", "0:v:0", "-an", "-sn", "-vf"])
            .arg(format!("fps={}", source.rate))
            .args(["-f", "rawvideo", "-pix_fmt", "rgba", "-"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = command
            .spawn()
            .map_err(|e| missing_program(&self.program, "ffmpeg", &e))?;
        let (Some(stdout), Some(mut stderr)) = (child.stdout.take(), child.stderr.take()) else {
            return Err(port("ffmpeg has no output".into()));
        };
        let complaint = std::thread::spawn(move || {
            let mut text = String::new();
            let _ = stderr.read_to_string(&mut text);
            text
        });
        Ok(Box::new(Decoded {
            child,
            stdout,
            complaint: Some(complaint),
            size: (source.width, source.height),
            ended: false,
        }))
    }
}

/// The frames a running `ffmpeg` writes: read one at a time as they are pulled, the program killed when this is dropped.
struct Decoded {
    child: Child,
    stdout: ChildStdout,
    complaint: Option<JoinHandle<String>>,
    size: (usize, usize),
    ended: bool,
}

impl Decoded {
    /// What the program said to its error output, once it has ended.
    fn said(&mut self) -> String {
        self.complaint
            .take()
            .and_then(|thread| thread.join().ok())
            .unwrap_or_default()
    }
}

impl Iterator for Decoded {
    type Item = Result<Image8, Error>;

    fn next(&mut self) -> Option<Self::Item> {
        if self.ended {
            return None;
        }
        let mut bytes = vec![0_u8; self.size.0 * self.size.1 * 4];
        let mut filled = 0;
        while filled < bytes.len() {
            match self.stdout.read(&mut bytes[filled..]) {
                Ok(0) => break,
                Ok(n) => filled += n,
                Err(e) if e.kind() == ErrorKind::Interrupted => {}
                Err(e) => {
                    self.ended = true;
                    return Some(Err(port(format!("cannot read ffmpeg's output: {e}"))));
                }
            }
        }
        if filled == bytes.len() {
            return Some(Image8::new(self.size.0, self.size.1, bytes));
        }
        self.ended = true;
        let status = self.child.wait();
        let said = self.said();
        match status {
            Ok(status) if status.success() && filled == 0 => None,
            Ok(status) => Some(Err(port(format!("ffmpeg stopped ({status}): {}", tail(&said))))),
            Err(e) => Some(Err(port(format!("cannot wait for ffmpeg: {e}")))),
        }
    }
}

impl Drop for Decoded {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        let _ = self.said();
    }
}

/// The shape and grid in `ffprobe`'s default text output (`key=value` lines in `[STREAM]`, `[SIDE_DATA]` and `[FORMAT]` blocks).
fn parse_probe(text: &str) -> Result<Source, String> {
    let (mut width, mut height, mut rate, mut stream_seconds, mut format_seconds, mut turn) =
        (None, None, None, None, None, 0.0_f64);
    let mut in_format = false;
    for line in text.lines() {
        match line.trim() {
            "[FORMAT]" => in_format = true,
            "[/FORMAT]" => in_format = false,
            other => {
                let Some((key, value)) = other.split_once('=') else {
                    continue;
                };
                match (key, in_format) {
                    ("width", false) => width = value.parse::<usize>().ok(),
                    ("height", false) => height = value.parse::<usize>().ok(),
                    ("avg_frame_rate", false) => rate = fraction(value),
                    ("duration", false) => stream_seconds = value.parse::<f64>().ok(),
                    ("duration", true) => format_seconds = value.parse::<f64>().ok(),
                    ("rotation", _) => turn = value.parse::<f64>().unwrap_or(0.0),
                    _ => {}
                }
            }
        }
    }
    let (Some(mut width), Some(mut height)) = (width, height) else {
        return Err("holds no video stream".into());
    };
    let rate = rate.filter(|r| *r > 0.0).ok_or("has no frame rate")?;
    let seconds = stream_seconds.or(format_seconds).ok_or("has no duration")?;
    // a quarter turn either way shows the sides swapped
    if (turn.abs() % 180.0 - 90.0).abs() < 1e-6 {
        std::mem::swap(&mut width, &mut height);
    }
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "a duration times a rate, rounded, is a small positive count"
    )]
    let frames = ((seconds * rate).round() as usize).max(1);
    if width == 0 || height == 0 {
        return Err("has an empty picture".into());
    }
    Ok(Source {
        width,
        height,
        rate,
        frames,
    })
}

/// `24/1` or `30000/1001` as a number; `0/0` and the like are none.
fn fraction(text: &str) -> Option<f64> {
    let (top, bottom) = text.split_once('/')?;
    let (top, bottom) = (top.parse::<f64>().ok()?, bottom.parse::<f64>().ok()?);
    (bottom != 0.0).then_some(top / bottom)
}

/// The refusal for a program that cannot be started: its name, where it was looked for, and the fix.
fn missing_program(program: &Path, name: &str, error: &std::io::Error) -> Error {
    match error.kind() {
        ErrorKind::NotFound => port(format!(
            "{name} was not found (looked for `{}`): install ffmpeg (it brings ffprobe) or set BT_VIDEO_FFMPEG",
            program.display()
        )),
        _ => port(format!("cannot run `{}`: {error}", program.display())),
    }
}

/// The end of the program's message.
fn tail(text: &str) -> String {
    let text = text.trim();
    let start = text.char_indices().rev().nth(STDERR_TAIL).map_or(0, |(i, _)| i);
    text[start..].to_string()
}

fn port(message: String) -> Error {
    Error::Port {
        port: "decode",
        message,
    }
}
