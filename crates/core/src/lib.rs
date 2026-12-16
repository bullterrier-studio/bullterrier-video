//! The core of bullterrier-video: its logic, in pure Rust. No Python, no numpy, safe code: the `bullterrier-video-python` crate binds
//! it to the Python package.
//!
//! The one feature is [`scale`], which shows the layout: a documented function here, a binding in
//! `crates/python`, a test through the public API in `tests/it/`, and an inline test only for the private kernel.

#![forbid(unsafe_code)]

mod clip;
mod colour;
mod error;
mod ffmpeg;
mod ffmpeg_decode;
mod footage;
mod piece;
pub mod ports;
mod profile;
mod scaling;
mod song;
mod span;
mod transition;
mod types;

pub use clip::{Clip, SEAM_TOLERANCE};
pub use colour::{Ramp, Rgb, parse_hex};
pub use error::Error;
pub use ffmpeg::Ffmpeg;
pub use footage::Footage;
pub use piece::{FRAMES_AHEAD_PER_WORKER, Piece, RenderStats, SHEET_GAP};
pub use profile::Profile;
pub use scaling::scale;
pub use song::{Levels, Song};
pub use span::Span;
pub use transition::{Edge, TransitionKind};
pub use types::{Band, Frame, Hit, Image8, Kind, Moment, Parameter, Seconds, Section, Value, Values, View};
