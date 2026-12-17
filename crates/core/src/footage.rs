//! Footage: a clip file read by time, through the decode port.
//!
//! Frames are pulled, not scheduled: a request inside what is already read costs nothing, a request a little ahead reads forward
//! through the decoder, and a request behind or far ahead opens the decoder again at that frame (a seek). A ring of the last frames
//! read serves the several threads of a render, which ask for times that differ by a few frames. Memory is the ring and nothing else,
//! however long the clip, and a clip nobody asks for any more gives its ring and its decoder back, so a piece of many clips holds
//! the rings of the few being played.

use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, PoisonError, Weak};

use crate::error::Error;
use crate::ports::{Decode, Source};
use crate::types::{Image8, Seconds};

/// How many bytes of decoded frames the ring keeps (256 MiB: 32 frames of 1080 by 1920, as many as eight render threads need at
/// double speed).
const RING_BYTES: usize = 256 << 20;

/// The fewest frames the ring keeps, however large they are.
const RING_LEAST: usize = 8;

/// The most frames the ring keeps, however small they are: a render thread is never more than a few dozen frames from another.
const RING_MOST: usize = 64;

/// A clip is idle when this many calls to [`Footage::frame`] (to every clip of the process) have passed since it was last asked: its
/// ring and decoder are released then. A render's threads (a few, drawing frames in order) are a handful of frames apart, and a
/// frame in a transition asks two clips, so thirty-two calls is a clip no thread needs any more; one that is asked again after all
/// only opens its decoder again (a seek), the frames it gives unchanged.
const IDLE_CALLS: u64 = 32;

/// The most decoders (ffmpeg processes, each holding a few frames and threads of its own) open at once across clips: a clip that
/// opens one beyond this closes the least recently asked clip's. A render needs two (a transition), a contact sheet asks every
/// clip once and would leave one a clip.
const MAX_DECODERS: usize = 6;

/// How often, in calls, the clips are checked for idleness.
const IDLE_CHECK: u64 = 8;

/// Calls to [`Footage::frame`] so far, in the whole process: the clock of idleness (a count, not time).
static CALLS: AtomicU64 = AtomicU64::new(0);

/// Every open clip, so that an idle one can be found and released.
static OPEN: Mutex<Vec<Weak<Held>>> = Mutex::new(Vec::new());

/// A time is nudged this far into its frame (a millionth of one) so that `5 / 24` s is frame 5, not the one before: a mathematical
/// guard against rounding, not a tunable.
const FRAME_NUDGE: f64 = 1e-6;

/// An open clip: its shape and a ring of its latest frames.
pub struct Footage {
    decoder: Arc<dyn Decode>,
    path: PathBuf,
    source: Source,
    kept: usize,
    held: Arc<Held>,
}

/// What a clip holds in memory, and the call count at which it was last asked for a frame.
struct Held {
    last_call: AtomicU64,
    state: Mutex<State>,
}

impl Held {
    /// Drops the decoder and the ring, unless a thread is reading this clip at this moment (it is not idle then).
    fn release(&self) {
        if let Ok(mut state) = self.state.try_lock() {
            state.reading = None;
            state.ring.clear();
            state.ring.shrink_to_fit();
        }
    }
}

struct State {
    reading: Option<Reading>,
    /// The last frames read, oldest first, each with its index; contiguous, ending at what `reading` read last.
    ring: VecDeque<(usize, Image8)>,
}

struct Reading {
    frames: Box<dyn Iterator<Item = Result<Image8, Error>> + Send>,
    /// The index of the frame `frames` yields next.
    next: usize,
}

impl Footage {
    /// Opens the clip in `path`: asks the decoder for its shape and grid.
    ///
    /// # Errors
    /// The decoder's [`Error::Port`] when the file is missing or unreadable, holds no picture, or the decoder is not installed.
    pub fn open(decoder: Arc<dyn Decode>, path: impl Into<PathBuf>) -> Result<Self, Error> {
        let path = path.into();
        let source = decoder.probe(&path)?;
        let kept = (RING_BYTES / (source.width * source.height * 4).max(1)).clamp(RING_LEAST, RING_MOST);
        let held = Arc::new(Held {
            last_call: AtomicU64::new(CALLS.load(Ordering::Relaxed)),
            state: Mutex::new(State {
                reading: None,
                ring: VecDeque::new(),
            }),
        });
        let mut open = OPEN.lock().unwrap_or_else(PoisonError::into_inner);
        open.retain(|clip| clip.strong_count() > 0);
        open.push(Arc::downgrade(&held));
        Ok(Self {
            decoder,
            path,
            source,
            kept,
            held,
        })
    }

    /// Columns of a frame, as shown (a phone's rotation applied).
    #[must_use]
    pub fn width(&self) -> usize {
        self.source.width
    }

    /// Rows of a frame, as shown.
    #[must_use]
    pub fn height(&self) -> usize {
        self.source.height
    }

    /// The clip's frames a second.
    #[must_use]
    pub fn rate(&self) -> f64 {
        self.source.rate
    }

    /// How long the clip lasts, in seconds.
    #[must_use]
    pub fn duration(&self) -> Seconds {
        #[expect(clippy::cast_precision_loss, reason = "a frame count is far below 2^52")]
        let frames = self.source.frames as f64;
        frames / self.source.rate
    }

    /// The frame shown at `time` seconds into the clip; before the start the first frame, past the end the last.
    ///
    /// Safe to call from several threads: a call waits while another reads.
    ///
    /// # Errors
    /// [`Error::NotFinite`] when `time` is NaN or infinite; the decoder's [`Error::Port`] when a frame cannot be read.
    pub fn frame(&self, time: Seconds) -> Result<Image8, Error> {
        if !time.is_finite() {
            return Err(Error::NotFinite { name: "time" });
        }
        let wanted = self.index_at(time);
        let now = CALLS.fetch_add(1, Ordering::Relaxed) + 1;
        self.held.last_call.store(now, Ordering::Relaxed);
        if now.is_multiple_of(IDLE_CHECK) {
            release_idle(now);
        }
        let mut state = self.held.state.lock().unwrap_or_else(PoisonError::into_inner);
        if let Some((_, image)) = state.ring.iter().find(|(index, _)| *index == wanted) {
            return Ok(image.clone());
        }
        let continues = state
            .reading
            .as_ref()
            .is_some_and(|reading| (reading.next..reading.next + self.kept).contains(&wanted));
        if !continues {
            close_beyond(MAX_DECODERS - 1);
            #[expect(clippy::cast_precision_loss, reason = "a frame index is far below 2^52")]
            let from = wanted as f64 / self.source.rate;
            let frames = self.decoder.open(&self.path, &self.source, from)?;
            state.ring.clear();
            state.reading = Some(Reading { frames, next: wanted });
        }
        let State { reading, ring } = &mut *state;
        while let Some(current) = reading.as_mut().filter(|r| r.next <= wanted) {
            match current.frames.next() {
                Some(Ok(image)) => {
                    ring.push_back((current.next, image));
                    current.next += 1;
                    if ring.len() > self.kept {
                        ring.pop_front();
                    }
                }
                // the file holds fewer frames than its length said: the last one read is held
                None => {
                    *reading = None;
                    break;
                }
                Some(Err(error)) => {
                    *reading = None;
                    return Err(error);
                }
            }
        }
        ring.back().map(|(_, image)| image.clone()).ok_or_else(|| Error::Port {
            port: "decode",
            message: format!("`{}` gave no frame at {time} s", self.path.display()),
        })
    }

    /// The index of the frame shown at `time`, held to the clip.
    fn index_at(&self, time: Seconds) -> usize {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "held to zero and to the frame count below"
        )]
        let index = (time * self.source.rate + FRAME_NUDGE).floor().max(0.0) as usize;
        index.min(self.source.frames - 1)
    }
}

/// Drops the ring and the decoder of every clip not asked for in the last [`IDLE_CALLS`] calls, `now` being the count. A clip that is
/// being read at this moment is not idle, so it is skipped rather than waited for.
fn release_idle(now: u64) {
    let open = OPEN.lock().unwrap_or_else(PoisonError::into_inner);
    for held in open.iter().filter_map(Weak::upgrade) {
        if now.saturating_sub(held.last_call.load(Ordering::Relaxed)) > IDLE_CALLS {
            held.release();
        }
    }
}

/// Closes the decoder and drops the ring of every clip but the `keep` most recently asked among those with a decoder open. The clip
/// calling holds its own lock, so it is never among them.
fn close_beyond(keep: usize) {
    let open = OPEN.lock().unwrap_or_else(PoisonError::into_inner);
    let mut reading: Vec<_> = open
        .iter()
        .filter_map(Weak::upgrade)
        .filter(|held| held.state.try_lock().is_ok_and(|state| state.reading.is_some()))
        .map(|held| (held.last_call.load(Ordering::Relaxed), held))
        .collect();
    reading.sort_by_key(|(last_call, _)| std::cmp::Reverse(*last_call));
    for (_, held) in reading.iter().skip(keep) {
        held.release();
    }
}
