# Design decisions

This project's own decisions and their reasons, one section each: what was chosen, why, and what it costs. The
template's are in [template-decisions.md](template-decisions.md). This file is the project's: an update never changes it.

## Ports and adapters; Python objects stay Python (2026-11-20)

Every outside library (a scene, a signal, music, a sound, an encoder) is met through a trait of video's own, `bullterrier_video::ports`,
with its own small types (`Frame`, `Parameter`, `Kind`, `Value`, `View`), and one adapter per library. *Reason:* the sibling
libraries will break their APIs and one may be replaced; only an adapter then changes. A port exists only where an outside library
sits, and video does not mirror a sibling's API (that would be a pass-through layer and two APIs to keep).

**A Python caller's objects are not serialised.** A scene, a control signal and an audio sound built in Python live in the sibling's
own extension module, so video's cannot take them as Rust values. Options weighed: (1) *duck-typed ports (chosen):* the adapter
wraps any Python object that has the port's methods; (2) *data across the boundary* (scene JSON, a control patch, an audio bundle):
not lossless today (scene's `to_json` refuses a picture held as an array and a plugin layer, a patch refuses a callback, audio's
bundle leaves out drum hits); (3) *video links the sibling crates and re-exposes them:* a mirror of three Python APIs.
*Cost of (1):* Python calls in the frame loop for Python callers; scene's `render` releases the GIL, so frames still draw in
parallel threads, and a sibling that does not release it would need processes. A pure-Rust caller gets a Rust adapter, so the core has no Python.

**The core crate depends on no sibling.** Adapters for Rust callers are separate crates, so a sibling's pin never constrains the core.
The picture port is one long-lived instance rendered with new values each frame: scene's cache is worth 0.19 s a frame against 0.95 s
without, and a port that rebuilt per frame would throw it away.

**A compose port, and music as plain data (2026-11-20).** Tracks, transitions and the camera put finished frames together, which is
scene's job (layers, masks, blends), not the picture port's and not video's own pixel code: so `Compose` takes frames with a
placement, opacity, blend and mask, and the picture port has no view. Video makes the transition masks (arithmetic on its own
`Frame`). The camera moves the finished frame, so no layer is drawn again and scene's cache holds. Music returns times and
levels, not signals: a signal video made would be control's type in video's own return values, and control's functions take
only control's signals, so the caller makes them from the levels.

## ffmpeg is a program, not a library (2026-11-20)

The encode port's adapter runs `ffmpeg` as a separate process fed on its standard input; it is never linked (`ffmpeg-next`, libav). *Reasons:*
linking needs C headers at build time, makes the wheels bundle libav, complicates cross builds, puts GPL x264 inside our binary
(a common ffmpeg build is `--enable-gpl`), and neither form works in WebAssembly; a program adds no crate, keeps our licence
unaffected (GPL duties attach to whoever distributes a binary), and a pure-Rust user needs only `ffmpeg` on `PATH` or in
`BT_VIDEO_FFMPEG`, with one clear error when it is missing. *What can replace it later,* one adapter each: audio decoding is
already pure Rust (symphonia); an AV1 path could be rav1e with an mp4 muxer; there is no production permissive pure-Rust H.264,
HEVC or AAC encoder, so footage and social formats keep ffmpeg or an operating system's encoder. *Not checked:* whether
`ffmpeg-next`'s licence is in `deny.toml`'s allow list (believed WTFPL, which is not).

**Frames cross the pipe as 16-bit RGB flattened over black.** ffmpeg's scaler does the reduction to 8 or 10 bits and dithers it by
default (measured: a 16-bit dark ramp comes out as 8 distinct row patterns in 64, whatever `sws_dither` is set to), so video does no
dithering of its own and banding in dark gradients is decided where the colour conversion is. BT.709, limited range, with the
tags a player reads. The soundtrack goes in as a float WAV, padded with silence to the picture, so the two end together. The file
is written under a temporary name and renamed when ffmpeg succeeded; a failure returns the end of ffmpeg's own message.

## Transparent export: a profile flag, the form from the extension (2026-12-16, BTVID-0012)

An editor needs the piece over other footage, so a render can keep alpha: `Profile(alpha=True)`; `.mov` is then ProRes 4444 and a
`%04d` png name a PNG sequence. Options weighed: (1) *a `render(alpha=...)` argument:* the same piece would render two ways, and `draft`
and `render_all` would each need it passed; (2) *`codec="prores"`:* alpha would be a side effect of a codec, and "ask for alpha, get a
refusal naming what holds it" would have no request to refuse; (3) *chosen, a profile flag:* the profile already says what the output
is, copies and drafts carry it, and the refusal (mp4, gif) is the encoder's, naming `.mov` and the sequence. *Cost:* `codec` and `depth`
are silently not used with alpha (they describe h264 and hevc, whose defaults cannot be told from a choice); the docs say so. *The gap:*
a moment no clip covers is clear with alpha, black without, so existing files are unchanged. *Straight alpha:* frames cross the pipe as
rgba64le; ffmpeg's scaler makes the 4:4:4 YUV and its alpha plane (BT.709, limited range, as the other files). ProRes carries sound as PCM
(editors expect it). A sequence is written under its own names, not aside and renamed: a failure leaves the frames written so far.
Not built: WebM VP9 alpha (for the web), premultiplied output, 16-bit PNG.

## The frame loop (2026-11-20)

Every mapped signal is read once for all the frames of its clip, on the calling thread, before any frame is drawn (control's
`sample` takes arrays). Frames are drawn on N threads; a worker may be at most two frames per worker ahead of the one the
encoder wants next (`FRAMES_AHEAD_PER_WORKER`), so memory stays flat (a frame in flight is 16 bytes a pixel) and the file does not
depend on N. The Rust loop runs with the GIL released; each worker takes it only to call the picture (`with_values`, then scene's
own `render`, which releases it). `DEFAULT_WORKERS` is a named parameter, chosen by measurement (BTVID-0003's demo), because scene
and image already use every core inside one frame.

## Mapping rules (2026-11-20)

A mapped value is held to the parameter's described range: a cyclic one wraps, an integer rounds, a bool is on from one half. A pixel
value is not scaled: scene reads `px` as design pixels at any size, so scaling here would do it twice. A signal is read at
`max(t - lag, 0)`. A text, colour, choice or picture is set, never mapped; an address that is unknown (with the three nearest
names), mapped twice, or both mapped and set is refused when the call is made, not at render. `Music.band` scales over the
stretch asked for (the piece, or a part of it), not over the song, as a clip measured alone would be.

## A colour is mapped through a ramp video owns (2026-11-21)

A colour is a settable kind in image and scene, so a signal cannot drive it as a number, and three channel mappings would leave every caller
to decide what a blend is (per-channel mixes go muddy between hues). `Ramp(*stops, signal)` is video's: stops evenly spaced, the signal 0..1
picks the place, the mix is in OKLab (perceptually even), done once in the core with the exact sRGB transfer, ends equal the stops exactly.
The value handed to the picture is three floats (`Value::Color`), so a slow fade never steps in 8-bit hex. Stop positions are left out until a piece needs them.

## numpy and the audio adapter (2026-11-20)

numpy is a runtime dependency of the package and of the bindings crate (`deny.toml` names it a wrapper there): pictures, signals and
levels cross as arrays, and every sibling library uses it. The core names no numpy. The audio library is reached only through
`bullterrier_video.adapters.audio`, which is imported lazily and returns plain lists and arrays, so the core never learns a
sibling's method names, enums or array layout (audio gives one row a channel; the adapter interleaves).

## Contact sheets and batches (2026-11-20)

A sheet asks each picture to draw its moment at the cell size (`render(values, width)`), rather than shrinking a full frame, so it
costs a few small frames (five moments of the mill in 0.1 to 0.3 s against 38 s for the render) and the picture's own design-size
rules still hold. Cells are tiled in one row with `SHEET_GAP` pixels of dark grey between, cells must agree in size, and a moment no
clip draws is a black cell of their size. The adapter asks for even sides only of video (4:2:0 needs them), not of a picture or a
gif: a 135-pixel cell is normal. `render_all` is a plain loop in the package, one piece after another with all the workers (a piece
already uses every core), not a scheduler. A timing variant is the piece built again, because its mappings hold the song's moments;
so a piece's choreography is best written relative to the drop (the mill's intro scales with the build length), or the keyframes of a
shorter build run backwards, which the demo's first timing variant showed.

## Where the render time goes, and the cheap wins kept (2026-11-20)

Measured on the 300-frame mill (720 by 1280, one worker): drawing the frames 76.0 s, the whole render 77.6 s, the encoder alone about 1 s
for 300 frames, so video's own pipeline (values, quantising, the pipe) is about 2 percent and the picture is almost all of it.
Micro-optimising video would gain nothing; what can pay is not drawing, and drawing smaller. Kept for that: signals read once in
bulk, one long-lived picture (scene's per-layer cache), frames streamed to the encoder and never stored, `Frame` pixels private (so
half-float or 8-bit storage or another backend changes no API), a frame equal to the one before it drawn once (held poses, stills,
gaps), and `draft` (a smaller, optionally slower copy of the piece). The render returns counts (`frames`, `drawn`) and no timings: the
library keeps no clock (`docs/rules.md`), so a caller times the render, as the demos do. Deliberately later: sending the picture only
the values that changed, letting a picture say how many cores it wants (scene and image already use every core inside a frame, so four
workers gave 2.0 times, not 4), process workers for pictures that hold the GIL, hardware encoders (pointless while encoding costs a
second).

## Camera and transitions: compose in Python, the view on every layer (2026-11-21)

A frame is made of layers (the clips drawn for it), an optional mix (a dissolve or a sweep and its progress) and the camera's view;
that value is compared with the one before it, so a moving camera is never skipped and a held frame is drawn once. The Compose
port's first adapter is Python (`adapters/scene_compose.py`), not a Rust crate on scene: scene is not published and pins image
and vector by git, so a Rust dependency would be a second pin set to keep in step, and the Python path measured fast enough
(5 ms from array to raster at 1080p after scene's bulk copy; 110 ms before it, which is why the conversion was fixed in scene
and not worked round here). *The camera is a view on every layer of the stack, in one compose call,* not a second pass over
the finished frame: each layer is resampled once from its own pixels (a second pass would resample twice, and cost a second
array conversion), and the result is the same picture. A frame with one layer and a view at rest makes no compose call at all.
*Sweep's bar* is a layer of its own (white under screen, or black) with a mask that is the edge's: 0 away from it, 1 on it,
so a sweep is exactly the first clip at progress 0 and the second at 1. The masks are made in the core as frames (scene reads
the red channel as a map); the hand-built sweeps of the cenobite piece had an exposure lift and a bloom under the bar and a
ragged edge, which stay piece-level looks. *Counts, no clock:* `RenderStats.composed` counts the composed frames; a caller times
the render. The tests that need scene skip without it, so the gate stays green on a machine without the sibling.

## Loops: a circle checked at the seam, one clip, no fades (2026-11-21)

`Piece(profile, loop=True)` makes frame N equal frame 0. The loop repeats every `frame_count / fps`, so a looped piece's duration is cut down to a whole number of frames where it is decided (the song is cut to it, `duration` and `Music.duration` report it): the period, the sound and the seam check are then one number. Down, not up: rounding up would pull the next bar's attack into the tail; a non-whole length is not refused, as a song's bars rarely come out whole. The render compares what each mapping and camera signal gives at
0 s and at `duration`, as the picture would receive it (held to its range, a cyclic address wrapped; a cyclic gap is measured the
short way round, so a hair under 360 closes with 0), and refuses the first that differs, before any frame is drawn. A looped piece
is refused with more than one clip, any transition (which needs two clips) or a song fade above zero: each would show or be heard
at the seam, and cutting them silently would change the piece. The tolerance is `SEAM_TOLERANCE`, 1e-6 of the address's unit:
above the rounding of a periodic signal read at its last moment, below anything visible. The check is by sampling two moments, not
a proof of periodicity: a signal that agrees at both ends and wanders between is allowed, because that is a loop that moves.
Audio is not measured: the span's whole bars are the caller's, and `bars(n)` already ends on the beat.

## Render memory is the pictures' cache, not the frame loop (2026-12-16)

A render held about 25 MB per distinct frame and passed 4 GB at about 500. Measured: the frame loop holds nothing that grows (a picture
with no cache peaks the same at 400 and at 1600 frames; the `Gate` window bounds frames in flight and `Ordered` drops each frame once
the encoder has it). The cause is scene's cache, 2 GiB a `Scene(w, h)` (one cache shared by the scenes made from it), one per clip when
each clip's scene is built on its own. *Decision:* video does not reach into a picture's cache (the port has no knob and a sibling's
internals stay its own); `docs/api.md` "Memory" says to build a piece's scenes from one base. *Needs from scene:* a budget for the CPU cache
in Python (`Scene::with_cache_budget` exists in Rust), so a caller can set 256 MiB and a long single clip stops at that, not 2 GiB.

## Footage: a clip fills a hole of the caller's scene (2026-12-16, BTVID-0007 slice 1)

*Decided:* `Piece.footage(name, path, scene, *, into, ...)` puts footage in a picture hole of the scene the caller builds, and is the one new verb. The other
shape considered, a footage layer in video's own `Layer`, would need video to compose it with the scene's looks (the compose port) or to mirror scene's layer API
(refused in the architecture decision); a hole costs nothing new, since scene already takes a held picture per frame, and every scene feature applies to
footage as to a still. The clip's time reaches the scene adapter as a parameter, `footage.time`, so the Picture port and the core's mapping are unchanged: `Piece.footage`
is a clip whose `footage.time` is mapped from the piece's clock. *Reading:* a separate program as the encoder (same reasons), `ffprobe` once and one pulled stream per
seek; time is the file's own frame grid (the frame shown at that second), so speed and frame-rate changes are arithmetic on the time and nothing is blended, the same
rule as a still held across frames. A ring of the last frames serves the render's threads (the frame loop asks for times a window apart, out of order within it);
memory is the ring. *Held at the ends:* a time outside the file gives the first or last frame, because the parameter's range holds it there (a clear frame would
need a special case, and slice 2's transitions reading a clip a few frames past its edge look better holding it). *Decoded at the file's size:* the whole frame
costs about the pixels of the footage (209 ms at 1080 by 1920 against 106 ms at 720 by 1280, for a 720 by 1280 canvas), so decoding at the render's size is the next cost
win (ffmpeg's `scale`, keyed by the size `render(size)` is asked for); not done in slice 1, which the plan measured as acceptable. *Memory:* scene's cache is the growth
(2.5 MB a frame), so the caller bounds it with `Scene.with_cache_budget` (the knob scene added after BTVID-0013 asked for it); video does not reach into it.

## Hits keep their strength, and doubled hits are not merged (2026-12-17, BTVID-0014)

*Decided:* `Music.kicks`, `snares` and `hats` are lists of `Hit` dicts, `{"t", "strength"}`, as audio reports them. A dict, not a tuple or a class, because control's `events=` takes
mappings with those keys: the list drives an envelope as it is, and video still imports no sibling type. *Not merged:* the detector can report one kick twice, about 30 ms apart; video
passes them as given, because a merge needs a gap (a tunable video has no reason to own: a flam of two real hits is the same shape) and control's `thin(gap=...)` already merges by a gap the
caller chooses. The cost of the double is a slightly higher envelope for 30 ms; the caller who minds thins.

## A span's first bar (2026-12-17, BTVID-0015)

*Decided:* a beat or downbeat of the grid up to 0.05 s before a span's start is the span's first, reported at 0.0 (`GRID_SLACK` in `song.rs`). A start is typed to a hundredth of a second
(`68.74` for a bar at 68.7379), so the strict test dropped the bar the span begins on and `Music.bars` started a bar late. *Not* hits: a kick before the cut is not in the cut sound. *Why a number:*
no exact answer exists (the span's start and the grid are measured separately); 0.05 s covers a start typed to a tenth and is a fraction of the shortest beat.
