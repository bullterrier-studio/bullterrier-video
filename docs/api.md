# The code API

Video decides what happens when, what drives what, and renders it. **The code API is the product**; it is designed from the
programs in [examples/](examples/): a mill video, the same piece in several styles, a growing-letter poster, a
montage of stills, a loop, a template run for many posts. A hand-written driver for such a piece types about 50 addresses a
frame, clamps by hand, adds one shake to twelve layers and needs a shell script for the soundtrack and ffmpeg; the mill here is 23
lines of choreography.

The examples show the designed surface; the built part is `examples/mill.py`'s calls.

**What is built:** the ports and video's own types; the core (profile, spans, a song in piece time, clips with their mappings, the
piece and its parallel frame loop, contact sheets, the camera and transitions, the ffmpeg adapter, footage read by time); the Python package (`Piece`, `Clip`, `Ramp`, `Profile`, spans, `Music`,
`Levels`, `render_all`, `Cut`, `Dissolve`, `Sweep`, the audio and scene compose adapters), the mill piece and its variants on it.

## Principles

1. **Video's own concepts, outside libraries behind ports.** A piece, a clip, music, a mapping, a camera, a profile are video's.
   A scene, a signal, a sound and an encoder are met through a trait of video's own (a *port*); one adapter per library. A
   sibling that changes or is replaced touches its adapter only. Video does not mirror a sibling's API.
2. **Python objects are never serialised.** An adapter wraps any Python object that has the port's methods (duck typing), so an
   in-memory picture works and scene's cache survives from frame to frame; a picture that is not a scene is a small class with the
   three methods below. Adapters video constructs itself (compose, encode) import their library. Why, and the options weighed:
   [design-decisions.md](design-decisions.md).
3. **Time is seconds.** Frames exist inside a render only. Musical time is a number of seconds read from the song (`m.drop`,
   `m.downbeats`), so it composes with every other signal.
4. **A mapping reads the parameter's description.** No clamping, no wrapping, no per-effect code in a piece.
5. **A piece is built, then rendered.** Builder calls mutate and return the piece; `copy()` is cheap, so a variant never
   touches its source.

## The surface (Python, `import bullterrier_video as btv`)

```python
piece = btv.Piece(btv.Profile.vertical(width=720, fps=30))  # 9:16 frame, rate, safe areas, codec, loudness
clip = piece.clip("mill", scene)  # a Picture on the timeline, named; its addresses are the scene's
m = piece.song(sound, span=btv.around_drop(before=4.0, length=10.0), fade_out=0.5)  # the soundtrack and what it knows
clip.map("glow.look.swell.amount", 0.05 + 0.35 * m.band("bass"))  # a signal drives an address
piece.render("mill.mp4")
```

| Call | Does |
|---|---|
| `Piece(profile, *, loop=False)` | an empty piece; `duration` is the soundtrack's span (or the clips' end). `loop=True` makes the clock a circle: `render` is refused (`InvalidError`), before any frame is drawn, for a clip that does not cover 0 s to `duration` (a black stretch would show at the seam), more than one clip (so no transition), a song fade above zero, or a mapping or camera signal whose value at 0 s differs from its value at `duration` by more than 1e-6 of the address's unit; the error names the clip, the address and both values. A cyclic address closes at its wrap (360 is 0). A looped piece's duration is cut down to a whole number of frames, song included. Use a span of whole bars (`bars(n)`) so the sound closes too. `copy` and `draft` keep `loop` |
| `Piece[name] -> Clip` | the clip of that name, to `set`, `map` or `swap` it |
| `Piece.clip(name, source, start=0.0, end=None) -> Clip` | puts a picture on the timeline (a cut from one clip to the next; overlap is refused); `source` is a scene or anything with the Picture port's methods. |
| `Piece.overlay(name, source, start=0.0, end=None) -> Clip` | a picture over the finished frame, from `start` to `end` (`None`: the piece's end): a clip on a track of its own, drawn after the camera and the transitions, at rest, by its alpha. A zoom or a shake moves the picture under it and never the type; a scene with a clear ground shows what is under it. May overlap clips and other overlays (a later one is above); it takes no part in the timeline (no length, no `transition`); `piece[name]` and `Clip.map`/`set` work on it. One more compose a frame while it shows. Refused: a name taken, a looped piece. Needs `bullterrier_scene`. See "Titles and notes over footage" |
| `Piece.footage(name, path, scene, *, into, trim=(0.0, None), speed=1.0, start=0.0, end=None) -> Clip` | a clip file on the timeline: its frames fill the picture hole `into` (a layer made with `Layer.picture(None).named(into)`) of `scene`, so the scene's looks, layers and mappings work over footage as over any picture. `trim` is seconds of the file (end `None`: its end), `speed` times the file's rate, `start` seconds of the piece; the clip lasts `(trim end - first) / speed`, or until `end` (piece seconds, as in `Piece.clip`; it sets the trim's end, so give one of the two). See "Cuts on the beat". A frame is the one the file shows at that second (a file of another frame rate needs no conversion; a moment past a transition's edge holds the first or last frame); a phone's rotation is applied; the file's sound is ignored (the soundtrack is `song`); footage is opaque where it plays (a profile with `alpha` keeps what the scene leaves clear). The clip's addresses are the scene's plus `footage.time`, which video maps. Refused: a hole the scene lacks (naming the holes), `speed` not above zero, a `trim` outside the file or with nothing in it, an `end` at or before `start`, more than a piece frame past the file (up to one is allowed: a beat snapped to a frame can land just beyond it, and the file's last frame is held) or given with a trim end, a file ffprobe cannot read (`PortError`). See "Footage" |
| `Piece.snap(t) -> float` | the frame time nearest `t` seconds, `round(t * fps) / fps` (ties go later): the second a frame is drawn at. A cut at a beat is snapped, so the clip before ends on a frame and the one after starts on one. See "Cuts on the beat" |
| `Piece.song(sound, span, *, fade_in=0.0, fade_out=0.0) -> Music` | cuts the sound to `span`, fades it, puts it under the piece, returns what it knows in the piece's own time; once: a second call is an `InvalidError` (a timing variant builds the piece again) |
| `Piece.transition(a, b, at, length, kind=Cut())` | from clip `a` to clip `b` (clips or names), centred on `at`, `length` seconds long; both clips are drawn during the window. `Cut`: the first until the middle, then the second, nothing blended (no compose call). `Dissolve`: the second fades in over the first. `Sweep(kind="light", angle=0, feather=0.15)`: a soft edge (`feather` a fraction of the long side) crosses the frame at `angle` degrees clockwise (0 left to right, 90 downwards) and shows the second clip behind it; `"light"` rides a white bar on the edge under screen blend, `"dark"` a black one. Clips need only touch (a window draws both); they may overlap only inside a transition that covers the overlap (refused otherwise, naming the call to make); two transitions do not overlap each other. The edge is straight, and the bar has no exposure lift or bloom under it |
| `follow(path, at, *, until=None, step=0.1, patch=16, reach=16) -> Followed` | where a feature of a clip file is at each moment, so a note can stay on it: from `at = (second, column, row)` (file seconds, file pixels) to `until` (`None`: the file's end), looking every `step` seconds for the square of `2 * patch + 1` pixels around the last place within `reach` pixels (least mean grey difference). `Followed` has `times`, `xs`, `ys` and `x(time)`, `y(time)` (file seconds in, file pixels out, straight between looks, held at the ends), plain functions `Clip.map` takes. Refused, naming the second: a point too near the edge for `patch + reach`, a flat square, a span outside the file. See "Titles and notes over footage" |
| `Piece.camera(dx=None, dy=None, zoom=None, rotate=None)` | one move over the finished frame; each a signal (anything `Clip.map` takes; `None` is at rest): `dx`, `dy` fractions of the long side, `zoom` one for none (above zero), `rotate` degrees clockwise about the centre; shake is a sum of signals. The compose adapter places each layer of the frame once, so no clip is drawn again and scene's cache holds; a frame whose view is at rest is not composed. A second call replaces the camera |
| `Piece.render(path, *, workers=None)` | the file (mp4, mov, gif or png by its extension; a png name holding a frame number, `logo_%04d.png`, is a sequence, one file a frame) through ffmpeg; `Profile(alpha=True)` keeps alpha: see "Transparent export"; frames drawn on `workers` threads (`DEFAULT_WORKERS`) and handed over in order, so the file does not depend on the number; written under a temporary name and renamed when ffmpeg succeeded; a frame equal to the one before it (same clips, values and camera) is not drawn again, so a held pose or a still costs one drawing; returns `RenderStats(frames, drawn, composed)` (counts only: `composed` is the drawn frames put together by the compose adapter) |
| `Piece.draft(scale=0.5, *, fps=None)` | the same piece smaller (each side `scale` times, to the nearest even number) and, with `fps`, slower: pictures draw at any size, so a draft costs about `scale` squared of a render (the mill, 38 s: half size 7.8 s, half size at 15 fps 4.5 s, quarter size at 15 fps 1.7 s); the piece itself is unchanged |
| `Piece.frame(t) -> ndarray` | one moment at the profile's size, float32 RGBA straight alpha |
| `Piece.sheet(path, at, width=240, *, columns=None)` | a contact sheet (png) of chosen moments side by side (or wrapped into rows of `columns`, the last row padded), each cell drawn `width` pixels along its long side by the picture itself, so it takes a few frames' time, not a render's; a moment no clip draws is a black cell; the last frame is at `duration - 1/fps`, a moment past it is refused naming it |
| `Piece.copy()` | an independent piece sharing the pictures and their caches |
| `render_all(pieces, folder, *, workers=None, extension="mp4")` | one file `<name>.<extension>` per entry of a mapping name to piece, one after another, each with all the workers; a piece that fails stops the run and its error names it |
| `Clip.map(address, signal, *, lag=0.0)` | see "Mapping"; `signal` is a `Ramp` for a colour address |
| `Ramp(*stops, signal)` | a colour that follows a signal: see "Mapping" |
| `Clip.set(values)` | constants by address (numbers, text, colours, pictures); the picture's own values until then |
| `Clip.swap(picture)` | another picture in the clip; refused, naming the address, if it lacks one that is set or mapped (nothing changes then) |

**Music** (`Piece.song` returns it; every time is in piece seconds, so a clip's `start` can be `m.drop - 1.0`): `duration`, `tempo`
(beats a minute), `beats`, `downbeats`, `bars` (each `start`, `end`; the last ends with the song), `phrases(bars=4)` (runs of bars; the last may be shorter; under one is refused), `drop`, `kicks`, `snares`, `hats` (each a list of `Hit`, below), `sections` (each `start`, `end`, `label`), `band(name,
*, over=None) -> Levels`. It is **plain data**, never control's types: `Levels` is `values`, `rate` and `start`, and the caller makes a
signal with `btc.from_values(lv.values, lv.rate, start=lv.start)`. `band(..., over=(a, b))` scales the levels to the song's range
inside that span, as the mill needs for the bass after the drop. A measure the song cannot give raises `InvalidError` naming it:
`drop` when there is no drop, `downbeats` when the meter is unknown, the hits when no drum part can be found. Never an empty list
that looks like silence. A beat or downbeat up to 0.05 s before the span's start counts as the span's first, at 0.0 (a start typed as `68.74` for a bar at 68.7379 begins on that bar); a hit does not.

A hit is `Hit`, a plain dict `{"t": seconds, "strength": 0..1}` as audio reports it, so a list goes straight into control's `events=` and a loud
kick flares an envelope more than a soft one:

```python
flare = lib.envelope(events=m.kicks, attack=0.0, decay=0.2)  # peaks at each kick's strength
```

Video does not merge doubled hits (the detector can report one kick twice, tens of milliseconds apart): `lib.thin(events=m.kicks, gap=0.1)` does, keeping the earlier of two.

**Spans** choose the soundtrack from the song: `around_drop(before, length)`, `bars(n)` (from the first downbeat, so a loop
closes on the beat; an unknown meter raises), `whole()`, `between(start, end)`, `loudest(band, length)`.

**Profile:** `Profile.vertical(width, fps)` (9:16, safe area 12 to 80 percent of the height), `.landscape`, `.square`; fields
`width`, `height`, `fps`, `depth` (8 or 10 bit; delivery: 8-bit h264 is written as High profile and plays everywhere, `depth=10` plays on few phones, so use it for grading or archive, not for sending), `codec` (`h264` or `hevc`), `alpha` (keep the picture's alpha: see "Transparent export"), `loudness` (LUFS, none by default), `safe`; the sides must be even. The scene's own `fit` and
`cover` make the crop; video never crops afterward.

### Mapping

`clip.map(address, signal, lag=0.0)` sets the value at `address` to the signal's value at `t - lag` (a negative lag leads) for
every frame of the clip. `t` is the **piece's** seconds, not the clip's: a clip placed at 3 s reads its signals from 3 s on (`Piece.footage` maps `footage.time` the same way).

- The address is the picture's own, as `scene.parameters()` lists it (`logo.drawing.ring_on`). `map` and `set` take it as a string or as any object with a str `.address` (`btv.Addressed`, a typed parameter handle); the handle's address is what errors name. A number, an integer (rounded) and
  a bool take a mapped signal; a choice, a text and a picture are `set`. A **colour** is mapped through a `Ramp` (below), never as a number.
- The value is held to the described range; a **cyclic** parameter wraps into it instead (an angle of 360 reads as 0); a pixel
  value is read at the picture's own design size, so a preview and a final render agree.
- A signal is control's (or anything with `sample(times)`, or a plain function from an array of seconds to an array); signals add, subtract and multiply with numbers and each other, so a
  mix is an expression.
- Refused, naming the address: one that the picture does not have (with the nearest names), a text or picture parameter
  (those are `set`), a bare signal for a colour or a `Ramp` for anything that is not a colour, an address mapped twice or both mapped and set.
- **Colour:** `clip.map("glow.look.lamp.color", btv.Ramp("#3060ff", "#ff2020", m.band("bass")))`. `Ramp(*stops, signal)`: two or more
  stops (`#rrggbb`, `#rgb` or three floats 0..1: a tuple, list or 1-d array), evenly spaced, then the signal as the last argument. The signal's value
  picks the position (0 the first stop, 1 the last, held between), and the colour between two stops is mixed in OKLab, so a middle
  is never muddy. Read in bulk like any signal (and lagged by `lag`); the picture gets a triple of floats a frame (never a hex string, so no 8-bit steps),
  and a colour parameter of the picture takes it as it takes `set`'s. `Clip.set` still takes a colour as `#rrggbb` text. Stops are checked when the
  ramp is mapped, the error naming the address. No stop positions: put a stop twice to hold a colour.
- A moment no clip covers is black (clear, in a profile with `alpha`). Clips follow one another: a clip with no `end` runs to the next clip's start or the piece's end.
- A clip is drawn outside its own span during a transition (it needs both pictures); its signals are total, so this is safe.

## Transparent export

`Profile(..., alpha=True)` (or `.landscape`, `.vertical`, `.square`) makes `render` keep the picture's alpha, so a logo animation or an
effect layer sits over other footage in an editor. The file's extension picks the form:

| Path | Written | Sound |
|---|---|---|
| `logo.mov` | ProRes 4444, 10-bit, 16-bit alpha: Resolve, Premiere, Final Cut and After Effects read it | kept, as PCM |
| `logo_%04d.png` | one RGBA PNG a frame (`logo_0001.png`, numbered from 1; the folder must exist): every editor imports it as a sequence | none: a sequence holds no sound |
| `logo.png` | one RGBA picture | none |
| `logo.mp4`, `logo.gif` | **refused** (`PortError` naming `.mov` and the PNG sequence): h264, hevc and gif cannot hold alpha, and it is never faked | |

`codec` and `depth` describe delivery files (h264, hevc) and do not apply to the two forms that keep alpha. Alpha is straight (not
premultiplied), as ProRes 4444 and PNG hold it. A moment no clip covers is clear. A sequence that fails midway leaves the frames written so
far. `draft` and `render_all` keep the setting. WebM (VP9) alpha for the web is not built.

## Footage

`piece.footage("clip", "phone.mp4", scene, into="screen", trim=(0.5, 8.0), speed=1.0)` where `scene` has `Layer.picture(None).look(glow).named("screen")`:
the clip's frames are the picture of that hole, the effects over it are the scene's, driven as any address (`clip.map("screen.look.swell.amount",
0.05 + 0.5 * kick)`). The hole is the contract: video never composes footage with a layer of its own, so every scene feature (fit, place, masks, looks,
layers above and below) applies as it does to a still. `footage.time` (seconds of the file) is the one address video adds, and maps from the piece's clock; the scene
holds the frame as a held picture. Needs `ffmpeg` and `ffprobe` (see "ffmpeg").

- **Time is the file's own grid.** Frame `i` is shown from `i / rate` seconds; a time asks for the frame shown then, so speed 2 skips frames, speed 0.5
  holds each for two, and 24 fps footage under a 30 fps piece repeats a frame every fifth; nothing is blended. A file of variable frame rate
  is read as constant at its average rate. A time before the start or past the end holds the first or last frame.
- **Reading is pulled.** One `ffmpeg` process streams raw RGBA as frames are asked for; a ring of the last frames (as many as fit in 256 MiB, 8 to 64: 32 frames
  of 1080 by 1920) serves a render's several threads, which ask for times a few frames apart; a request behind the ring, or far ahead, starts the stream again
  at that frame (a seek). Memory is the ring and nothing else, however long the clip.
- **Colour.** ffmpeg turns the file to RGB as it tags it (BT.709 from a phone or from this package's own encoder); untagged HD footage is read as ffmpeg reads it.

**Measured cost** (720 by 1280 canvas, one frame through `Piece.frame` with a bloom and an rgb split on the footage, machine load average 12 to 16, so read them as
plus or minus 30 percent): footage of 720 by 1280: decode 2.8 ms, the frame 106 ms (p90 137); footage of 1080 by 1920 (a phone): decode 6.5 ms, the frame 209 ms (p90 248).
The frame costs about the pixels of the *footage*, not of the canvas (a draft at 360 by 640 over 1080 by 1920 footage took 157 ms against 165 at 720 by 1280): every
frame is a new picture, so scene hashes it and draws the layers above it again. A render of the demo (300 frames, 4 workers) took 24 s, 80 ms a frame.
**Memory:** every distinct frame adds about 2.5 MB to scene's cache at 360 by 640 (the default 2 GiB bound: peak 676 MiB at 120 frames, 1581 MiB at 480), so give the
scene a budget, `Scene(w, h).with_cache_budget(256 << 20)` (built before `add`, so all its scenes share it): with 64 MiB the same two renders peak at 378 and 458 MiB. The peak does not
depend on the length of the clip any more (about 0.1 MB a frame of drift in the allocator).


### Cuts on the beat

A cut is two footage clips sharing one second, snapped to a frame; the beat is a number the song already gives (`m.downbeats`, `m.drop`):

```python
base = Scene(w, h).with_cache_budget(256 << 20)  # one scene, so one cache, for every clip
scene = base.add(Layer.picture(None).fit(...).look(look).named("screen"))
cuts = [piece.snap(t) for t in (0.0, *m.downbeats[:4], piece.duration)]
for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
    piece.footage(f"c{i}", files[i % 3], scene, into="screen", trim=(first[i], None), start=a, end=b)
piece.transition("c1", "c2", cuts[2], 0.25, btv.Dissolve())  # centred on the beat, as for any clip
```

- **A cut on a frame.** The frame before `snap(t)` is the first clip's last, the frame at it the second's first (tested with `end`, trim and speed).
  A clip's own speed and trim decide which frames of its file play; `end` only says when it stops.
- **A transition window shows real frames of both.** The first clip's time runs on past its end (the file's next frames, held at its last
  if the file ends), the second's runs back before its start (the frames before its trim, the first frame if there are none), so plan a trim that
  leaves room: `trim=(0.5, None)` gives the second a half second of lead-in. Both decoders run in the window, so a frame there costs a second footage
  frame and a compose: 64 ms a frame against 44 ms in the cuts (6 clips of 2 s, 1080 by 1920 footage under a 720 by 1280 canvas, load average 17 to 22).
- **Memory does not grow with the clips.** A clip not asked for in the last 32 calls (to any clip: a render's threads are a few frames apart) gives up
  its ring and closes its ffmpeg, and at most six ffmpeg processes run at once (a contact sheet over many clips closes the stalest); asked again, a clip reads from a seek and the frames are the same. Measured, 1080 by 1920 clips of 2 s, peak resident
  before and after: 1 clip 818 / 736 MiB, 3 clips 1213 / 1143, 6 clips 1382 / 1254, 8 clips 1510 / 1156 (a clip kept about 100 MiB of ring, and a stream
  that had stopped being read). The rest is scene's cache (bound it as above). The sound of a clip is not used, only the song's.

### Titles and notes over footage

Type is scene's, not video's: a `Layer.text` (or a `Layer.drawing`) in a scene. Put it in a scene of its own, an **overlay** (`Piece.overlay`), so the camera does not shake it; the
keyframes come from control and the times from the song:

```python
title = base.add(
    Layer.text("PUL\nSAR", font="bricolage_grotesque", size=400, axes={"wght": 800, "wdth": 75}, align="center")
    .place(anchor=(0.5, 0.5), dx=360, dy=620)
    .named("title")
)  # `base` holds no picture of the footage, so the ground of `title` is clear
on = btc.lib.keyframes(
    points=[
        btc.Keyframe(t=0, value=0, ease="hold"),
        btc.Keyframe(t=t_in, value=1, ease="hold"),
        btc.Keyframe(t=t_out, value=0),
    ]
)  # off, in on a downbeat, off a bar before the drop
over = piece.overlay("title", title)  # until the piece's end; above the camera and every transition
over.map("title.opacity", on)
over.map("title.color", btv.Ramp("#ecd9b0", "#ff7a2f", flip))
```

A title that is a layer of the footage's scene instead (`base.add(Layer.picture(None)..., Layer.text(...))`) is drawn with every clip: map or `set` it on each clip (`clip.set({"title.text": "DROP"})`
a word a clip), and it moves with the camera.

- **Addresses.** `<layer>.opacity`, `.dx`, `.dy`, `.scale`, `.rotate` and `.color` (a `Ramp`) are mapped; `<layer>.text` is `set` (a different word per clip, not animated). A
  mapped `dx`/`dy` replaces the layer's `place` value, so a title that slides is keyframes in canvas pixels. A step is the `hold` ease (the value changes at the next point).
- **A note that follows the footage** is a small text layer and a rule (`Layer.drawing` of a `btvec.Path.rect`) whose `dx`/`dy` follow a point of the footage. Find the point once
  on a contact sheet (`Piece.sheet`), then `followed = btv.follow(file, at=(second, column, row), until=...)` gives its path in the file's pixels; the caller turns them into the
  canvas's (the footage layer's `fit`, `scale` and `dx`) and into the clip's time (`file second = trim start + (t - start) * speed`):
  `clip.map("rule.dx", lambda t: left + k * followed.x(first + (t - start) * speed))`. The square is cut again at each look, so it follows a feature that turns slowly and can drift on a long
  stretch; a feature that moves further than `reach` between looks is lost (give a smaller `step`). One look decodes one frame.
- **The camera moves the type with the picture, unless the type is an overlay.** `Piece.camera` acts on the finished frame, so a title that is a layer of the clip's scene shakes with
  a hit (it reads as printed on the picture). To keep it still, make it a scene of its own and `piece.overlay("title", title_scene, start=a, end=b)`: it is drawn above the camera and the
  transitions, so a `Sweep` passes under it too, and it is mapped as a clip (`piece["title"].map("title.opacity", on)`). The clip scenes then hold the footage alone.
- **A cut or a transition leaves the title in place.** An overlay is outside the timeline, so a cut, a dissolve and a `Sweep` all pass under it. A title in the clips' scene is part of
  each clip's picture and both clips map the same signals (they are total, so the window draws them in step): one title, not two, and a `Sweep`'s bar passes over it as over the footage.
- **Cost.** Two title layers (one a second ink moving on every hit) added 2 to 9 percent of CPU time a frame at 360 by 640 over 1080p footage (median of 60 consecutive frames,
  per-frame `process_time` over all threads, because wall time moved 2x with the machine's load of 20 to 30), so it is not a reason to give up an animated transform.

## Memory

A render holds a few frames per worker and one row of numbers per frame; a picture with no cache peaks about 100 MB higher at 400 frames than at 40, and flat after. What grows is a
picture's own cache. A scene keeps up to 2 GiB of what its layers drew (one animated logo of 500 distinct frames at 960 by 540 reaches
2.7 GB), and every `Scene(w, h)` has a cache of its own: a piece of eight clips with eight such scenes passed 4.8 GB. Scenes made from
one another by `add` or `with_values` share one cache, so **make every clip's scene from one base scene** (`base = Scene(w, h)`, then `base.add(...)`
for each): the whole piece then holds one cache, and 500 distinct frames across eight clips peak at 2.5 GB.

## Soundtrack

One song per piece: cut to the span, faded, set to the profile's loudness if it has one, muxed in step with the frames (the
sound is padded with silence to the picture and both end together). Video does not mix several sounds (voice-over, ducking, crossfades).

## Errors

`BullterrierVideoError` is the base. `InvalidError`: a piece that cannot be rendered (an unknown address, mapped twice, a span
outside the song, a song with no drop, overlapping clips). `PortError`: a library behind a port refused or lacks a method, naming
the port and what it said (`picture: AttributeError: ... no attribute 'with_values'`), or ffmpeg's own words when it fails or is
missing. Every message names the thing and the fix.

## The ports (Rust, `bullterrier_video::ports`)

Each is a trait of video's own, `Send + Sync` so frames can be drawn from several threads. The contract is in the trait's
comments; video's own types (`Frame`, `Parameter`, `Kind`, `Value`, `View`, `Hit`, `Band`, `Moment`, `Section`) cross them and
name no sibling's type.

| Port | Promises | First adapter | Needed by |
|---|---|---|---|
| `Picture` | `parameters()` and `render(values, long_side)`: **one long-lived instance, rendered with new values each frame**, so its cache is kept | scene | slice 1 |
| `Compose` | `compose(layers)`: frames, each with a placement (a `View`), opacity, blend and mask, into one frame of the ground's size: tracks, transitions, the camera | scene (its layers take a frame as a picture) | camera, transitions (built: `bullterrier_video.adapters.scene_compose`) |
| `Signal` | `sample(times)`: a value at any time, many times in one call | control | slice 1 |
| `Music` | duration, beats, downbeats, drops, hits, sections, `band`: times in seconds and levels; an unknown measure is an error, never an empty list | audio | slice 1 |
| `Sound` | rate, channels, duration, `cut`, `fade`, `samples`: one sound edited at a time | audio | slice 1 |
| `Encode` | `encode(job, frames)`: a stream of frames and the soundtrack into one file, at a rate, codec and bit depth | ffmpeg, as a separate program | slice 1 |
| `Decode` | `probe(path)` (sides as shown, rate, frame count) and `open(path, source, from)`: the frames of a clip file in order, from the one shown at `from` seconds, pulled as read | ffmpeg and ffprobe, as separate programs | footage |

**What a Python object must have to be an adapter's input** (an adapter refuses a missing method by name):

| Port | Methods of the Python object |
|---|---|
| Picture | `parameters()` (a mapping from address to an item with `kind`, `meaning`, `unit`, `min`, `max`, `cyclic`: scene's `dict[str, Parameter]`), `with_values(mapping)` returning a picture that shares the cache, `render(size)` returning float32 `(h, w, 4)`, straight alpha. A scene is this shape; a caller's own picture implements the three |
| Signal | `sample(times)` returning an array |
| Music and Sound | a `bullterrier_audio.Sound` (measures and edits are one object in audio; two ports in video, so a replacement may supply either). `bullterrier_video.adapters.audio` wraps it as the plain-data objects the core calls (`beats()`, `hits("kick")`, `band("bass", start, end)`, `cut`, `fade`, `normalised`, `samples()` interleaved); it is the one file that names the audio library |

**Camera and transitions go through `Compose`.** Video draws each clip with the Picture port, then stacks the frames:
a transition is the outgoing frame and the incoming frame with a **mask video generates** (a soft edge at an angle, moved by the
transition's progress), and for a sweep a bar on the edge (white under `Screen`, or black) with the edge's own mask; the camera is
a `View` on every layer of that stack. Video makes the masks (arithmetic on its own `Frame`); scene does the blend and the
placement. The scene adapter is Python (`adapters/scene_compose.py`, imported when a camera or transition is first used): each
call builds a scene of picture-hole layers, fills the holes with the frames, sets place, opacity, blend and a map for the mask,
and renders. The core never names scene; a Python object with `compose(layers)` (each layer `(frame, (dx, dy, zoom, rotate),
opacity, blend, mask)`, returning a float32 `(height, width, 4)` array) is the Compose port's Python shape.

**Measured cost** (1920 by 1080, float32 RGBA, one frame through `Piece.frame`, machine load average 11 to 16, so read them
as about plus or minus 30 percent): a frame with no camera 7 ms (the array copy); the same under a camera (zoom, rotate, dx) 47
ms; a dissolve 75 ms; a light sweep 160 ms. At 960 by 540: 1.5, 19, 29 and 62 ms. Scene alone at 1080p, median of 7: one frame
into a raster 5 ms, a placed layer 22 to 30 ms, three layers with a place, an opacity, a screen blend and a map mask 68 to 87 ms.
A render pays this only for frames that are composed and drawn (a held frame is drawn once, a camera at rest costs nothing).

## ffmpeg

ffmpeg runs as a **separate program**, never linked: the encoder port's first adapter feeds it raw 16-bit RGB frames (flattened over
black, or 16-bit RGBA when the profile keeps alpha) on its standard input and a float WAV of the soundtrack, and ffmpeg's own scaler dithers down to the codec's 8 or 10 bits
(BT.709, limited range, tagged so players agree). It is the program named by `BT_VIDEO_FFMPEG`, else `ffmpeg` on `PATH`; a missing
one is a `PortError` that says so. Containers: mp4, mov (h264, hevc at 8 or 10 bits; ProRes 4444 with alpha), gif, png (one picture, or a numbered sequence). The same program decodes footage: `ffprobe` once per file for the shape, rate and length (it is the program beside ffmpeg, so `BT_VIDEO_FFMPEG=/opt/x/ffmpeg` means `/opt/x/ffprobe`), then `ffmpeg` writes 8-bit RGBA to a pipe, applying a phone's rotation and holding the rate constant with its `fps` filter; a missing file, a missing ffprobe and a file that holds no picture are each a `PortError` naming it. Why a program and not a library:
[design-decisions.md](design-decisions.md).

## Dependencies

The **core crate depends on no sibling and no crate beyond the standard library.** Its ports are traits, its types are its own, and
the ffmpeg adapter is a module in it (it adds nothing to link). Adapters for pure-Rust callers that name a sibling (a scene as a
Picture) are separate crates, so only they need image's and vector's pins, which scene fixes, so video never builds a second copy.
The Python package imports no sibling at import time; `bullterrier_audio` is imported when a song is put under a piece.

## Saved pieces

A piece holds Python objects, so it is built by a program, not loaded; it has no saved (JSON) form.