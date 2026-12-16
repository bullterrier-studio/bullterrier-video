//! The integration tests of the core: one binary, a module per area, through the public API only.
//! A test stays next to its code only when no public route reaches what it checks (a private kernel, a `pub(crate)`
//! item); an item is never made `pub` to move a test out. Run one area: `cargo test -p bullterrier-video --test it scale::`.

mod common;

mod architecture;
mod camera;
mod clip;
mod ffmpeg;
mod footage;
mod piece;
mod ports;
mod profile;
mod scale;
mod song;
mod span;
