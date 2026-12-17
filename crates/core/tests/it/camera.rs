//! The camera and transitions through a counting fake of the compose port: what is composed, when, and with what.
#![expect(
    clippy::float_cmp,
    reason = "the fakes' levels and masks are exact: 0, 1 and the values written"
)]

use std::path::Path;
use std::sync::{Arc, Mutex, PoisonError};

use bullterrier_video::ports::{Blend, Compose, Encode, Job, Layer, Picture, Signal};
use bullterrier_video::{
    Edge, Error, Frame, Parameter, Piece, Profile, RenderStats, Seconds, TransitionKind, Value, Values, View,
};

use crate::common::fakes::{FnSignal, number, parameter};

/// A picture of one flat colour: its `level` in red.
struct Flat;

impl Picture for Flat {
    fn parameters(&self) -> Result<Vec<Parameter>, Error> {
        Ok(vec![parameter("level", number(0.0, 1.0, false, false))])
    }

    #[expect(clippy::cast_possible_truncation, reason = "a test level")]
    fn render(&self, values: &Values, long_side: u32) -> Result<Frame, Error> {
        let Some(Value::Number(level)) = values.get("level") else {
            return Err(Error::Port {
                port: "picture",
                message: "no level".into(),
            });
        };
        let side = long_side as usize;
        Frame::new(side, side, [*level as f32, 0.0, 0.0, 1.0].repeat(side * side))
    }
}

/// What one layer of a call looked like.
#[derive(Debug, Clone, PartialEq)]
struct Seen {
    level: f32,
    view: View,
    opacity: f64,
    blend: Blend,
    /// The mask's red values, if the layer had one.
    mask: Option<Vec<f32>>,
}

/// A compose that keeps every call's layers and answers with its first layer's frame.
#[derive(Default)]
struct Tape(Mutex<Vec<Vec<Seen>>>);

impl Tape {
    fn calls(&self) -> Vec<Vec<Seen>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner).clone()
    }
}

impl Compose for Tape {
    fn compose(&self, layers: &[Layer<'_>]) -> Result<Frame, Error> {
        let seen = layers
            .iter()
            .map(|l| Seen {
                level: l.frame.pixels()[0],
                view: l.view,
                opacity: l.opacity,
                blend: l.blend,
                mask: l.mask.map(|m| m.pixels().iter().step_by(4).copied().collect()),
            })
            .collect();
        self.0.lock().unwrap_or_else(PoisonError::into_inner).push(seen);
        Ok(layers[0].frame.clone())
    }
}

/// An encoder that keeps the first value of every frame.
#[derive(Default)]
struct Reds(Mutex<Vec<f32>>);

impl Encode for Reds {
    fn encode(&self, _job: &Job<'_>, frames: &mut dyn Iterator<Item = Result<Frame, Error>>) -> Result<(), Error> {
        for frame in frames {
            self.0
                .lock()
                .unwrap_or_else(PoisonError::into_inner)
                .push(frame?.pixels()[0]);
        }
        Ok(())
    }
}

fn constant(piece: &mut Piece, clip: &str, level: f64) {
    piece
        .clip_mut(clip)
        .and_then(|c| c.set(Values::from([("level".to_string(), Value::Number(level))])))
        .unwrap_or_else(|e| unreachable!("{e}"));
}

fn square() -> Piece {
    Piece::new(Profile::square(4, 4.0).unwrap_or_else(|e| unreachable!("{e}")))
}

/// Four frames a second on a 4 by 4 frame: clip `a` 0 to 1.5 s at level 0.2, clip `b` 1 to 3 s at level 0.8, and a tape.
fn two_clips() -> (Piece, Arc<Tape>) {
    let mut piece = square();
    piece
        .clip("a", Arc::new(Flat), 0.0, Some(1.5))
        .and_then(|()| piece.clip("b", Arc::new(Flat), 1.0, Some(3.0)))
        .unwrap_or_else(|e| unreachable!("{e}"));
    constant(&mut piece, "a", 0.2);
    constant(&mut piece, "b", 0.8);
    let tape = Arc::new(Tape::default());
    piece.compose(tape.clone());
    (piece, tape)
}

/// One clip of three seconds at level 0.5 and a tape.
fn one_clip() -> (Piece, Arc<Tape>) {
    let mut piece = square();
    piece
        .clip("a", Arc::new(Flat), 0.0, Some(3.0))
        .unwrap_or_else(|e| unreachable!("{e}"));
    constant(&mut piece, "a", 0.5);
    let tape = Arc::new(Tape::default());
    piece.compose(tape.clone());
    (piece, tape)
}

fn signal(function: impl Fn(Seconds) -> f64 + Send + Sync + 'static) -> Arc<dyn Signal> {
    Arc::new(FnSignal(Box::new(function)))
}

fn render(piece: &Piece) -> (RenderStats, Vec<f32>) {
    let reds = Reds::default();
    let stats = piece
        .render(&reds, Path::new("out.mp4"), 1)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let seen = reds.0.lock().unwrap_or_else(PoisonError::into_inner).clone();
    (stats, seen)
}

fn sweep(edge: Edge, angle: f64, feather: f64) -> TransitionKind {
    TransitionKind::Sweep { edge, angle, feather }
}

fn mask(layer: &Seen) -> Vec<f32> {
    layer.mask.clone().unwrap_or_else(|| unreachable!("no mask"))
}

#[test]
fn no_camera_and_an_identity_camera_never_call_compose() {
    let (piece, tape) = one_clip();
    let (stats, _) = render(&piece);
    assert_eq!((stats.frames, stats.composed, tape.calls().len()), (12, 0, 0));

    let (mut piece, tape) = one_clip();
    piece
        .camera(
            Some(signal(|_| 0.0)),
            None,
            Some(signal(|_| 1.0)),
            Some(signal(|_| 0.0)),
        )
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, _) = render(&piece);
    assert_eq!(
        (stats.composed, tape.calls().len()),
        (0, 0),
        "a camera at rest costs nothing"
    );
}

#[test]
fn a_moving_camera_composes_every_frame_with_its_view_and_a_static_one_costs_one() {
    let (mut piece, tape) = one_clip();
    piece
        .camera(
            Some(signal(|t| t / 10.0)),
            Some(signal(|_| 0.25)),
            Some(signal(|t| 1.0 + t)),
            Some(signal(|_| 5.0)),
        )
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, _) = render(&piece);
    let calls = tape.calls();
    assert_eq!(
        (stats.frames, stats.drawn, stats.composed, calls.len()),
        (12, 12, 12, 12)
    );
    // frame 4 is at one second
    assert_eq!(
        calls[4][0].view,
        View {
            dx: 0.1,
            dy: 0.25,
            zoom: 2.0,
            rotate: 5.0
        }
    );

    let (mut piece, tape) = one_clip();
    piece
        .camera(None, None, Some(signal(|_| 1.5)), None)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, _) = render(&piece);
    assert_eq!(
        (stats.frames, stats.drawn, stats.composed, tape.calls().len()),
        (12, 1, 1, 1)
    );
}

#[test]
fn a_camera_needs_a_compose_and_a_zoom_above_zero() {
    let mut bare = square();
    bare.clip("a", Arc::new(Flat), 0.0, Some(1.0))
        .unwrap_or_else(|e| unreachable!("{e}"));
    let Err(Error::Invalid { message }) = bare.camera(None, None, Some(signal(|_| 2.0)), None) else {
        unreachable!("accepted")
    };
    assert!(message.contains("compose"), "{message}");

    let (mut piece, _) = one_clip();
    piece
        .camera(None, None, Some(signal(|_| 0.0)), None)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let Err(Error::Invalid { message }) = piece.frame(0.0) else {
        unreachable!("drawn")
    };
    assert!(message.contains("zoom"), "{message}");
}

#[test]
fn clips_overlap_only_inside_a_transition_and_the_message_names_the_fix() {
    let (piece, _) = two_clips();
    let Err(Error::Invalid { message }) = piece.frame(0.0) else {
        unreachable!("accepted")
    };
    assert!(
        message.contains("transition") && message.contains("`a`") && message.contains("`b`"),
        "{message}"
    );

    // a window shorter than the overlap does not cover it
    let (mut short, _) = two_clips();
    short
        .transition("a", "b", 1.25, 0.25, TransitionKind::Dissolve)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert!(matches!(short.frame(0.0), Err(Error::Invalid { .. })));

    let (mut covered, _) = two_clips();
    covered
        .transition("a", "b", 1.25, 0.5, TransitionKind::Dissolve)
        .unwrap_or_else(|e| unreachable!("{e}"));
    covered.frame(0.0).unwrap_or_else(|e| unreachable!("{e}"));
}

#[test]
fn a_dissolve_fades_the_second_clip_in_by_its_progress() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, TransitionKind::Dissolve)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, reds) = render(&piece);
    let calls = tape.calls();
    // the frames at 1.0 s and 1.25 s are inside the window [1.0, 1.5)
    assert_eq!((stats.composed, calls.len()), (2, 2));
    let opacities: Vec<f64> = calls.iter().map(|c| c[1].opacity).collect();
    assert_eq!(opacities, vec![0.0, 0.5]);
    assert!(
        calls
            .iter()
            .all(|c| c.len() == 2 && c[0].opacity == 1.0 && c[0].level == 0.2 && c[1].level == 0.8)
    );
    // before the window the first clip alone, after it the second, none of them composed
    assert_eq!((reds[3], reds[6]), (0.2, 0.8));
}

#[test]
fn a_cut_switches_at_the_middle_of_its_window_without_composing() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, TransitionKind::Cut)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, reds) = render(&piece);
    assert_eq!((stats.composed, tape.calls().len()), (0, 0));
    assert_eq!(&reds[3..8], &[0.2, 0.2, 0.8, 0.8, 0.8]);
}

#[test]
fn a_sweep_starts_with_the_first_clip_alone_and_moves_a_soft_edge_across() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, sweep(Edge::Light, 0.0, 0.5))
        .unwrap_or_else(|e| unreachable!("{e}"));
    render(&piece);
    let calls = tape.calls();
    let [start, middle] = &calls[..] else {
        unreachable!("{calls:?}")
    };
    // first clip, second clip masked, and the light under screen
    assert_eq!(start.len(), 3);
    assert!(
        mask(&start[1]).iter().all(|&m| m == 0.0),
        "the second clip shows nowhere"
    );
    assert!(mask(&start[2]).iter().all(|&m| m == 0.0), "the light is off");
    assert_eq!((start[2].blend, start[1].blend), (Blend::Screen, Blend::Normal));
    // half way the edge is in the middle: by hand, a column's distance from the middle is -0.375, -0.125, 0.125, 0.375 long sides,
    // u = 0.5 - distance / 0.5 = 1, 0.75, 0.25, 0 (held to 0..1) and the mask is the smoothstep of u: 1, 0.84375, 0.15625, 0
    let close = |got: &[f32], want: [f32; 4]| got.iter().zip(want).all(|(g, w)| (g - w).abs() < 1e-6);
    assert!(
        close(&mask(&middle[1])[..4], [1.0, 0.84375, 0.15625, 0.0]),
        "{:?}",
        mask(&middle[1])
    );
    // the light is brightest on the edge: 1 - |2 m - 1|
    assert!(
        close(&mask(&middle[2])[..4], [0.0, 0.3125, 0.3125, 0.0]),
        "{:?}",
        mask(&middle[2])
    );
}

#[test]
fn a_dark_sweep_is_an_ordinary_layer_and_the_mask_ends_covering_everything() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, sweep(Edge::Dark, 0.0, 0.5))
        .unwrap_or_else(|e| unreachable!("{e}"));
    // the last instant before the window's end
    piece.frame(1.5 - 1e-9).unwrap_or_else(|e| unreachable!("{e}"));
    let calls = tape.calls();
    assert_eq!(calls[0][2].blend, Blend::Normal);
    assert!(
        mask(&calls[0][1]).iter().all(|&m| m > 0.999),
        "{:?}",
        mask(&calls[0][1])
    );
}

#[test]
fn a_sweep_at_an_angle_spreads_along_it() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, sweep(Edge::Light, 90.0, 0.25))
        .unwrap_or_else(|e| unreachable!("{e}"));
    piece.frame(1.25).unwrap_or_else(|e| unreachable!("{e}"));
    // downwards: the top row is shown, the bottom row is not
    let m = mask(&tape.calls()[0][1]);
    assert!(
        m[..4].iter().all(|&v| v == 1.0) && m[12..].iter().all(|&v| v == 0.0),
        "{m:?}"
    );
}

#[test]
fn a_transition_refuses_what_cannot_work() {
    let (mut piece, _) = two_clips();
    for (a, b, at, length) in [
        ("a", "zz", 1.0, 0.5),
        ("a", "a", 1.0, 0.5),
        ("a", "b", 1.0, 0.0),
        ("a", "b", f64::NAN, 0.5),
    ] {
        assert!(
            matches!(
                piece.transition(a, b, at, length, TransitionKind::Dissolve),
                Err(Error::Invalid { .. })
            ),
            "{a} {b} {at} {length}"
        );
    }
    piece
        .transition("a", "b", 1.25, 0.5, TransitionKind::Dissolve)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let Err(Error::Invalid { message }) = piece.transition("b", "a", 1.3, 0.5, TransitionKind::Cut) else {
        unreachable!("two windows at once")
    };
    assert!(message.contains("overlap"), "{message}");
    assert!(matches!(
        piece.transition("a", "b", 2.5, 0.2, sweep(Edge::Light, f64::NAN, 0.1)),
        Err(Error::Invalid { .. })
    ));
}

#[test]
fn a_camera_moves_both_clips_of_a_transition_by_the_same_view() {
    let (mut piece, tape) = two_clips();
    piece
        .transition("a", "b", 1.25, 0.5, TransitionKind::Dissolve)
        .unwrap_or_else(|e| unreachable!("{e}"));
    piece
        .camera(None, None, Some(signal(|_| 2.0)), None)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, _) = render(&piece);
    // four different drawings (the first clip held, two in the window, the second held), one call each
    assert_eq!((stats.drawn, stats.composed, tape.calls().len()), (4, 4, 4));
    assert!(tape.calls().iter().all(|c| c.iter().all(|l| l.view.zoom == 2.0)));
}

/// `one_clip` (level 0.5, three seconds, four frames a second) with an overlay `title` at level 0.9 from `start` to `end`.
fn titled(start: Seconds, end: Option<Seconds>) -> (Piece, Arc<Tape>) {
    let (mut piece, tape) = one_clip();
    piece
        .overlay("title", Arc::new(Flat), start, end)
        .unwrap_or_else(|e| unreachable!("{e}"));
    constant(&mut piece, "title", 0.9);
    (piece, tape)
}

#[test]
fn an_overlay_sits_over_the_camera_at_rest_while_the_picture_moves() {
    let (mut piece, tape) = titled(0.0, None);
    piece
        .camera(Some(signal(|t| t / 10.0)), None, Some(signal(|_| 2.0)), None)
        .unwrap_or_else(|e| unreachable!("{e}"));
    let (stats, _) = render(&piece);
    let calls = tape.calls();
    assert_eq!((stats.frames, stats.drawn, stats.composed), (12, 12, 12));
    assert_eq!(calls.len(), 24, "the camera's call, then the overlay's, for each frame");
    let moved = View {
        dx: 0.1,
        dy: 0.0,
        zoom: 2.0,
        rotate: 0.0,
    };
    assert_eq!(calls[8].len(), 1, "frame 4 (1 s): the camera moves the picture alone");
    assert_eq!((calls[8][0].level, calls[8][0].view), (0.5, moved));
    let over = &calls[9];
    assert_eq!(
        over.iter().map(|l| (l.level, l.view)).collect::<Vec<_>>(),
        [(0.5, View::IDENTITY), (0.9, View::IDENTITY)],
        "then the moved picture and the overlay, both at rest: the title does not shake"
    );
    assert_eq!((over[1].opacity, over[1].blend), (1.0, Blend::Normal));
}

#[test]
fn an_overlay_without_a_camera_is_one_call_over_the_picture_and_a_still_one_draws_once() {
    let (piece, tape) = titled(0.0, None);
    let (stats, _) = render(&piece);
    assert_eq!(
        (stats.frames, stats.drawn, stats.composed, tape.calls().len()),
        (12, 1, 1, 1)
    );
    assert_eq!(tape.calls()[0].len(), 2);
}

#[test]
fn an_overlay_shows_from_its_start_to_its_end_and_does_not_lengthen_the_piece() {
    // 4 frames a second: 0.5 to 1.0 s is frames 2 and 3
    let (piece, tape) = titled(0.5, Some(1.0));
    let (stats, _) = render(&piece);
    assert_eq!(
        (stats.frames, stats.drawn, stats.composed),
        (12, 3, 1),
        "bare, over, bare"
    );
    assert_eq!(tape.calls().len(), 1);

    let (long, _) = titled(0.0, Some(99.0));
    assert_eq!(long.duration(), Ok(3.0), "the clips' end, not the overlay's");
    let (mut open, _) = one_clip();
    open.overlay("t", Arc::new(Flat), 2.0, None)
        .unwrap_or_else(|e| unreachable!("{e}"));
    assert_eq!(
        open.duration(),
        Ok(3.0),
        "an overlay without an end needs none for the piece to have a length"
    );
}

#[test]
fn overlays_stack_in_the_order_made_and_may_overlap_clips_and_each_other() {
    let (mut piece, tape) = titled(0.0, Some(1.0));
    piece
        .overlay("note", Arc::new(Flat), 0.5, Some(1.5))
        .unwrap_or_else(|e| unreachable!("{e}"));
    constant(&mut piece, "note", 0.7);
    render(&piece);
    let calls = tape.calls();
    let levels: Vec<Vec<f32>> = calls.iter().map(|c| c.iter().map(|l| l.level).collect()).collect();
    assert!(levels.contains(&vec![0.5, 0.9]), "the title alone");
    assert!(
        levels.contains(&vec![0.5, 0.9, 0.7]),
        "both, the note above the title: {levels:?}"
    );
    assert!(levels.contains(&vec![0.5, 0.7]), "the note alone");
}

#[test]
fn an_overlay_over_a_gap_is_drawn_over_the_ground() {
    let mut piece = square();
    let tape = Arc::new(Tape::default());
    piece.compose(tape.clone());
    piece
        .clip("a", Arc::new(Flat), 0.0, Some(1.0))
        .and_then(|()| piece.clip("b", Arc::new(Flat), 2.0, Some(3.0)))
        .and_then(|()| piece.overlay("title", Arc::new(Flat), 0.0, None))
        .unwrap_or_else(|e| unreachable!("{e}"));
    for name in ["a", "b", "title"] {
        constant(&mut piece, name, 0.5);
    }
    let (stats, reds) = render(&piece);
    assert_eq!(stats.frames, 12);
    assert_eq!(reds[6], 0.0, "1.5 s: no clip, so the ground is black under the title");
    assert_eq!(tape.calls().len(), 3, "a, the gap and b each composed once");
}

#[test]
fn an_overlay_refuses_what_cannot_work() {
    let mut bare = square();
    bare.clip("a", Arc::new(Flat), 0.0, Some(1.0))
        .unwrap_or_else(|e| unreachable!("{e}"));
    let Err(Error::Invalid { message }) = bare.overlay("t", Arc::new(Flat), 0.0, None) else {
        unreachable!("accepted without a compose port")
    };
    assert!(message.contains("compose"), "{message}");

    let (mut piece, _) = titled(0.0, None);
    let Err(Error::Invalid { message }) = piece.overlay("a", Arc::new(Flat), 0.0, None) else {
        unreachable!("a name taken")
    };
    assert!(message.contains("`a`"), "{message}");
    let Err(Error::Invalid { message }) = piece.transition("a", "title", 1.0, 0.5, TransitionKind::Cut) else {
        unreachable!("a transition to an overlay")
    };
    assert!(message.contains("overlay") && message.contains("`title`"), "{message}");
    assert!(matches!(
        piece.set_looped(true).and_then(|()| render_error(&piece)),
        Err(Error::Invalid { .. })
    ));
}

fn render_error(piece: &Piece) -> Result<(), Error> {
    piece.render(&Reds::default(), Path::new("out.mp4"), 1).map(|_| ())
}
