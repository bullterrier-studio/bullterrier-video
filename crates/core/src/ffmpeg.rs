//! The ffmpeg adapter of the encode port: ffmpeg runs as a separate program, fed raw frames on its standard input.
//!
//! Never linked: a program needs no C headers at build time, puts no GPL encoder into our binary, and a missing one is one clear
//! error. Frames are written as 16-bit RGB flattened over black, or as 16-bit RGBA with their alpha when the job keeps it; ffmpeg's own scaler dithers them down to the codec's 8 or 10
//! bits (BT.709, limited range, tagged so players agree), which is where banding in dark gradients is decided.

use std::ffi::OsString;
use std::io::{ErrorKind, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

use crate::error::Error;
use crate::ports::{Audio, Encode, Job};
use crate::types::Frame;

/// How many characters of ffmpeg's complaint an error carries (the end, where the cause is).
const STDERR_TAIL: usize = 2000;

/// Writes video files by running `ffmpeg`.
#[derive(Debug, Clone)]
pub struct Ffmpeg {
    pub(crate) program: PathBuf,
}

impl Ffmpeg {
    /// An adapter that runs `program` (a name looked up on `PATH`, or a path).
    #[must_use]
    pub fn new(program: impl Into<PathBuf>) -> Self {
        Self {
            program: program.into(),
        }
    }

    /// The program named by `BT_VIDEO_FFMPEG`, else `ffmpeg` on `PATH`.
    #[must_use]
    pub fn discover() -> Self {
        Self::new(std::env::var_os("BT_VIDEO_FFMPEG").unwrap_or_else(|| "ffmpeg".into()))
    }
}

/// The container, from the file's extension: its ffmpeg name and what it can hold.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Container {
    Mp4,
    Mov,
    Gif,
    /// One picture.
    Png,
    /// A numbered file a frame, the name holding the number (`logo_%04d.png`).
    PngSequence,
}

impl Container {
    fn of(path: &Path) -> Result<Self, Error> {
        match path
            .extension()
            .and_then(|e| e.to_str())
            .map(str::to_ascii_lowercase)
            .as_deref()
        {
            Some("mp4") => Ok(Self::Mp4),
            Some("mov") => Ok(Self::Mov),
            Some("gif") => Ok(Self::Gif),
            Some("png") if numbered(path) => Ok(Self::PngSequence),
            Some("png") => Ok(Self::Png),
            other => Err(port(format!(
                "cannot write `{}`: the extension {other:?} is not one of mp4, mov, gif, png",
                path.display()
            ))),
        }
    }
}

/// Whether the file name holds a frame number the way ffmpeg writes it: `%d` or `%` and digits then `d` (`%04d`).
fn numbered(path: &Path) -> bool {
    let name = path.file_name().map(|n| n.to_string_lossy()).unwrap_or_default();
    name.match_indices('%').any(|(at, _)| {
        let rest = name[at + 1..].trim_start_matches(|c: char| c.is_ascii_digit());
        rest.starts_with('d')
    })
}

impl Encode for Ffmpeg {
    fn encode(&self, job: &Job<'_>, frames: &mut dyn Iterator<Item = Result<Frame, Error>>) -> Result<(), Error> {
        let container = Container::of(job.path)?;
        if job.alpha && matches!(container, Container::Mp4 | Container::Gif) {
            return Err(port(format!(
                "cannot keep alpha in `{}`: mp4 (h264, hevc) and gif have none; write a `.mov` (`ProRes` 4444) or a PNG sequence (`name_%04d.png`)",
                job.path.display()
            )));
        }
        let first = frames
            .next()
            .ok_or_else(|| port("there are no frames to encode".into()))??;
        let (width, height) = (first.width(), first.height());
        if matches!(container, Container::Mp4 | Container::Mov)
            && !(width.is_multiple_of(2) && height.is_multiple_of(2))
        {
            return Err(port(format!(
                "a frame of {width} by {height} cannot be encoded as video: the sides must be even"
            )));
        }
        // a sequence is written under its own numbered names, so there is no one file to write aside and rename
        // shortcut: a sequence that fails midway leaves the frames written so far, until its names can be listed safely
        let sequence = container == Container::PngSequence;
        let part = sibling(job.path, "part");
        let audio_file = job
            .audio
            .as_ref()
            .filter(|_| matches!(container, Container::Mp4 | Container::Mov))
            .map(|_| sibling(job.path, "audio.part"));
        // removed however this returns: a refused job, a failed write, a failed rename (the renamed file is gone from `part`)
        let _cleanup = Cleanup(
            [(!sequence).then(|| part.clone()), audio_file.clone()]
                .into_iter()
                .flatten()
                .collect(),
        );
        if let (Some(audio), Some(file)) = (&job.audio, &audio_file) {
            std::fs::write(file, wav(audio))
                .map_err(|e| port(format!("cannot write the soundtrack to `{}`: {e}", file.display())))?;
        }
        let target = if sequence { job.path } else { &part };
        let arguments = arguments(job, container, (width, height), audio_file.as_deref(), target)?;
        self.run(&arguments, first, frames, job.alpha)?;
        if sequence {
            return Ok(());
        }
        std::fs::rename(&part, job.path).map_err(|e| {
            port(format!(
                "cannot move the finished file to `{}`: {e}",
                job.path.display()
            ))
        })
    }
}

/// Files removed when it goes out of scope: the temporary names a write leaves beside its target.
struct Cleanup(Vec<PathBuf>);

impl Drop for Cleanup {
    fn drop(&mut self) {
        for path in &self.0 {
            let _ = std::fs::remove_file(path);
        }
    }
}

impl Ffmpeg {
    /// Runs the program, streams the frames to it and waits; ffmpeg's own message is the error if it fails.
    fn run(
        &self,
        arguments: &[OsString],
        first: Frame,
        rest: &mut dyn Iterator<Item = Result<Frame, Error>>,
        alpha: bool,
    ) -> Result<(), Error> {
        let mut child = Command::new(&self.program)
            .args(arguments)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .spawn()
            .map_err(|e| match e.kind() {
                ErrorKind::NotFound => port(format!(
                    "ffmpeg was not found (looked for `{}`): install it or set BT_VIDEO_FFMPEG",
                    self.program.display()
                )),
                _ => port(format!("cannot run `{}`: {e}", self.program.display())),
            })?;
        let mut stderr = child.stderr.take();
        let reader = std::thread::spawn(move || {
            let mut text = String::new();
            if let Some(stream) = stderr.as_mut() {
                let _ = stream.read_to_string(&mut text);
            }
            text
        });
        let fed = feed(&mut child, first, rest, alpha);
        let status = child.wait();
        let said = reader.join().unwrap_or_default();
        match (fed, status) {
            (Err(error), _) => Err(error),
            (Ok(Fed::Closed), _) => Err(port(format!("ffmpeg stopped: {}", tail(&said)))),
            (Ok(Fed::All), Ok(status)) if status.success() => Ok(()),
            (Ok(Fed::All), Ok(status)) => Err(port(format!("ffmpeg failed ({status}): {}", tail(&said)))),
            (Ok(Fed::All), Err(e)) => Err(port(format!("cannot wait for ffmpeg: {e}"))),
        }
    }
}

/// How feeding the frames ended.
enum Fed {
    /// Every frame was written.
    All,
    /// ffmpeg closed its input first: it stopped, and its own message says why.
    Closed,
}

/// Writes the frames to the child's standard input and closes it. A frame that is an error kills the child and is the result.
fn feed(
    child: &mut Child,
    first: Frame,
    rest: &mut dyn Iterator<Item = Result<Frame, Error>>,
    alpha: bool,
) -> Result<Fed, Error> {
    let Some(mut stdin) = child.stdin.take() else {
        return Err(port("ffmpeg has no input".into()));
    };
    let size = (first.width(), first.height());
    let mut next = Some(Ok(first));
    while let Some(frame) = next.take().or_else(|| rest.next()) {
        let frame = match frame {
            Ok(frame) => frame,
            Err(error) => {
                let _ = child.kill();
                return Err(error);
            }
        };
        if (frame.width(), frame.height()) != size {
            let _ = child.kill();
            return Err(port(format!(
                "a frame of {} by {} follows frames of {} by {}",
                frame.width(),
                frame.height(),
                size.0,
                size.1
            )));
        }
        if stdin.write_all(&sixteen_bit(&frame, alpha)).is_err() {
            return Ok(Fed::Closed);
        }
    }
    Ok(Fed::All)
}

/// BT.709, limited range, from full-range sRGB: the conversion video files are made with.
const TO_709: &str = "scale=in_range=full:out_range=tv:out_color_matrix=bt709:flags=accurate_rnd+full_chroma_int";

/// The tags a player reads to agree with [`TO_709`].
const TAGS_709: [&str; 8] = [
    "-colorspace",
    "bt709",
    "-color_primaries",
    "bt709",
    "-color_trc",
    "bt709",
    "-color_range",
    "tv",
];

/// The encoder and pixel format of a delivery file (h264 or hevc at 8 or 10 bits).
fn delivery(codec: &str, depth: u8) -> Result<(&'static str, &'static str), Error> {
    match (codec, depth) {
        ("h264", 8) => Ok(("libx264", "yuv420p")),
        ("h264", 10) => Ok(("libx264", "yuv420p10le")),
        ("hevc", 8) => Ok(("libx265", "yuv420p")),
        ("hevc", 10) => Ok(("libx265", "yuv420p10le")),
        (other, depth) => Err(port(format!(
            "no encoder for codec `{other}` at {depth} bits: h264 and hevc are written at 8 or 10"
        ))),
    }
}

/// The arguments of the program for `job`: raw 16-bit RGB frames in, a file out at `target`.
fn arguments(
    job: &Job<'_>,
    container: Container,
    size: (usize, usize),
    audio: Option<&Path>,
    target: &Path,
) -> Result<Vec<OsString>, Error> {
    let mut args: Vec<OsString> = Vec::new();
    let mut push = |items: &[&str]| args.extend(items.iter().map(OsString::from));
    push(&[
        "-y",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        if job.alpha { "rgba64le" } else { "rgb48le" },
        "-s",
        &format!("{}x{}", size.0, size.1),
        "-r",
        &job.fps.to_string(),
        "-i",
        "-",
    ]);
    if let Some(audio) = audio {
        push(&["-f", "wav", "-i"]);
        args.push(audio.into());
    }
    let mut push = |items: &[&str]| args.extend(items.iter().map(OsString::from));
    match container {
        Container::Mov if job.alpha => {
            // `ProRes` 4444 with its 16-bit alpha: what Resolve, Premiere, Final Cut and After Effects read; sound as PCM, as editors expect
            push(&["-vf", TO_709]);
            push(&[
                "-c:v",
                "prores_ks",
                "-profile:v",
                "4444",
                "-pix_fmt",
                "yuva444p10le",
                "-vendor",
                "apl0",
            ]);
            push(&TAGS_709);
            if audio.is_some() {
                push(&["-c:a", "pcm_s24le", "-af", "apad", "-shortest"]);
            }
            push(&["-f", "mov"]);
        }
        Container::Mp4 | Container::Mov => {
            let (encoder, pixel_format) = delivery(job.codec, job.depth)?;
            push(&["-vf", TO_709]);
            push(&[
                "-c:v",
                encoder,
                "-preset",
                "medium",
                "-crf",
                "18",
                "-pix_fmt",
                pixel_format,
            ]);
            if (job.codec, job.depth) == ("h264", 8) {
                // High profile: what every phone decodes; 10-bit has no profile that plays on most
                push(&["-profile:v", "high"]);
            }
            push(&TAGS_709);
            if job.codec == "hevc" {
                push(&["-tag:v", "hvc1"]);
            }
            if audio.is_some() {
                // pad the sound with silence to the picture, then stop with the picture: the two end together
                push(&["-c:a", "aac", "-b:a", "192k", "-af", "apad", "-shortest"]);
            }
            push(&[
                "-movflags",
                "+faststart",
                "-f",
                if container == Container::Mp4 { "mp4" } else { "mov" },
            ]);
        }
        Container::Gif => push(&[
            "-vf",
            "split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=5",
            "-loop",
            "0",
            "-f",
            "gif",
        ]),
        Container::Png | Container::PngSequence => {
            let pixel_format = if job.alpha { "rgba" } else { "rgb24" };
            push(&["-c:v", "png", "-pix_fmt", pixel_format]);
            if container == Container::Png {
                push(&["-frames:v", "1", "-update", "1"]);
            }
            push(&["-f", "image2"]);
        }
    }
    args.push(target.into());
    Ok(args)
}

/// A frame as 16-bit little-endian samples held to zero..one: RGBA with its straight alpha, or RGB flattened over black (colour
/// times alpha).
fn sixteen_bit(frame: &Frame, alpha: bool) -> Vec<u8> {
    let channels = if alpha { 8 } else { 6 };
    let mut bytes = Vec::with_capacity(frame.width() * frame.height() * channels);
    // constant: 16-bit full scale
    #[expect(
        clippy::cast_possible_truncation,
        clippy::cast_sign_loss,
        reason = "held to zero..one, then rounded into u16"
    )]
    let word = |x: f32| x.clamp(0.0, 1.0).mul_add(65535.0, 0.5) as u16;
    for pixel in frame.pixels().as_chunks::<4>().0 {
        let coverage = pixel[3].clamp(0.0, 1.0);
        for &channel in &pixel[..3] {
            let value = if alpha { channel } else { channel * coverage };
            bytes.extend_from_slice(&word(value).to_le_bytes());
        }
        if alpha {
            bytes.extend_from_slice(&word(coverage).to_le_bytes());
        }
    }
    bytes
}

/// The soundtrack as a 32-bit float WAV file.
fn wav(audio: &Audio<'_>) -> Vec<u8> {
    let data_len = audio.samples.len() * 4;
    let channels = audio.channels;
    #[expect(clippy::cast_possible_truncation, reason = "a soundtrack is far below 4 GiB")]
    let (data, frames) = (
        data_len as u32,
        (audio.samples.len() / usize::from(channels.max(1))) as u32,
    );
    let mut bytes = Vec::with_capacity(data_len + 58);
    bytes.extend_from_slice(b"RIFF");
    bytes.extend_from_slice(&(48 + data).to_le_bytes()); // WAVE, fmt (24), fact (12), the data header (8), the data
    bytes.extend_from_slice(b"WAVEfmt ");
    bytes.extend_from_slice(&16u32.to_le_bytes());
    bytes.extend_from_slice(&3u16.to_le_bytes()); // IEEE float
    bytes.extend_from_slice(&channels.to_le_bytes());
    bytes.extend_from_slice(&audio.rate.to_le_bytes());
    bytes.extend_from_slice(&(audio.rate * u32::from(channels) * 4).to_le_bytes());
    bytes.extend_from_slice(&(channels * 4).to_le_bytes());
    bytes.extend_from_slice(&32u16.to_le_bytes());
    bytes.extend_from_slice(b"fact");
    bytes.extend_from_slice(&4u32.to_le_bytes());
    bytes.extend_from_slice(&frames.to_le_bytes());
    bytes.extend_from_slice(b"data");
    bytes.extend_from_slice(&data.to_le_bytes());
    for sample in audio.samples {
        bytes.extend_from_slice(&sample.to_le_bytes());
    }
    bytes
}

/// `path` with `.suffix` added to its file name, beside it.
fn sibling(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.file_name().map_or_else(OsString::new, OsString::from);
    name.push(".");
    name.push(suffix);
    path.with_file_name(name)
}

/// The end of ffmpeg's message.
fn tail(text: &str) -> String {
    let text = text.trim();
    let start = text.char_indices().rev().nth(STDERR_TAIL).map_or(0, |(i, _)| i);
    text[start..].to_string()
}

fn port(message: String) -> Error {
    Error::Port {
        port: "encode",
        message,
    }
}
