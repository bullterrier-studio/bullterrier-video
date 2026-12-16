//! The decode port: what video needs of whatever reads the frames of a clip file.

use std::path::Path;

use crate::error::Error;
use crate::types::{Image8, Seconds};

/// What a decoder says of a clip file: the picture as it is shown (a phone's rotation applied) and its own frame grid.
///
/// Frame `i` is shown from `i / rate` seconds to the next frame. A clip of variable rate is read as the constant `rate` (its
/// average) the decoder holds it to, so the grid is the same however the clip is entered.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Source {
    /// Columns of a frame, as shown.
    pub width: usize,
    /// Rows of a frame, as shown.
    pub height: usize,
    /// Frames a second, above zero.
    pub rate: f64,
    /// How many frames there are, at least one.
    pub frames: usize,
}

/// Reads the frames of a clip file: ffmpeg is the first adapter, a separate program as the encoder.
pub trait Decode: Send + Sync {
    /// The shape and grid of the clip in `path`.
    ///
    /// # Errors
    /// [`Error::Port`] when the file is missing or unreadable, holds no picture, or the decoder is not installed.
    fn probe(&self, path: &Path) -> Result<Source, Error>;

    /// The frames of `path` in order, from the one shown at `from` seconds to the last, as `source` (a probe of the same file)
    /// grids them. The stream is read as it is pulled and ends when dropped.
    ///
    /// # Errors
    /// [`Error::Port`] when the decoder cannot start; a frame it fails to read is an `Err` item, after which the stream ends.
    fn open(
        &self,
        path: &Path,
        source: &Source,
        from: Seconds,
    ) -> Result<Box<dyn Iterator<Item = Result<Image8, Error>> + Send>, Error>;
}
