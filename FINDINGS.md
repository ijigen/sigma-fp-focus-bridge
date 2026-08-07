# What the lens will and will not tell us

Measured on a Sigma fp with the 45mm F2.8 DG DN, through the bridge's live view
(JPEG, 1620×911). Focus range on this lens: 5974–11116.

**Settings matter to every number here** and they are pinned in `profile.py`:
CINE, CinemaDNG, 30p, Manual, f/2, 1/60, ISO 100, 5500K, Colour Mode Off. The
metric's slope changes with colour mode, its noise floor with ISO, the available
sample rate with the shutter, the depth of field with the aperture. A number
measured under one profile does not transfer to another, and without recording
the profile you cannot tell a real change from a settings change.

Every number here came from driving the motor and looking, not from theory.

---

## The question

Contrast AF hunts because a single frame does not say *which way*. It only says
"not sharp". So the camera has to wobble to find the gradient, and that wobble
is the hunting that ruins a take.

So: is there anything in the image that gives **direction** without moving?

---

## Optical direction: no, not on this lens

**Longitudinal chromatic aberration.** If the red and blue channels focused at
different positions, the sign of their sharpness difference would give
direction. Measured on a flat, colourful, single-distance target:

```
R focus  7529.9
G focus  7528.7
B focus  7530.0     ← R and B differ by 0.1 units, sampling step was 25
```

There is none. The lens is corrected too well.

**A false positive worth recording.** The first sweep was of an ordinary scene —
a shirt, a wall, a poster at different distances — and R−B *did* change sign
right around focus. It looked like exactly the signal we wanted. It was not:
on a flat target the same measurement produces a **bump** centred on focus, the
same sign on both sides. What the first sweep measured was the colour of
whatever happened to be in focus at each position, not a property of the lens.

**Retested on a 28mm F1.4, wide open.** A fast prime is where axial CA usually
shows, and the 45mm F2.8 could have been too slow to reveal it. Flat colourful
target, 25-unit steps, parabolic peak per channel:

```
R focus  5650.8
G focus  5650.2
B focus  5651.4     ← R and B differ by 0.6 units, on a travel of 11128
```

None here either. R−B stays positive across the whole sweep and, normalised by
luminance, forms a valley centred on focus — the same-sign-both-sides shape that
the false positive above warns about. **Optical direction is closed on both
lenses tested.** What remains for direction: occlusion, and the subject's own
motion.

**Spherical aberration.** The defocus curve near focus is symmetric:

```
-129 units → 10.29        +121 units → 11.19
-229 units →  7.38        +221 units →  7.85
```

Slightly sharper on the far side, but nothing usable as a sign.

Over the full range the asymmetry is large, but that is the non-linear mapping
from motor position to dioptres, not an optical asymmetry.

**Conclusion:** direction has to come from moving, or from somewhere other than
the optics.

---

## How small can the move be?

Small enough to be invisible, over a useful range.

Noise floor of the sharpness metric, 16 frames at a fixed position:

| | 1σ |
|---|---|
| raw gradient energy | 0.33% |
| after removing drift | 0.20% |
| **divided by frame brightness** | **0.10%** |

The raw figure is not noise — it is a monotonic drift that tracks frame
brightness exactly, so normalising by brightness removes most of it. Do that.

Required move for a 3σ direction decision, against defocus:

| Defocus (units) | Move needed | |
|---|---|---|
| ±80 – 350 | 0.4 – 3.4 | invisible |
| ±580 – 890 | 7 – 17 | marginal |
| ±1000 and beyond | 24 – 330 | useless |

The full range is 5142 units, so the tracking regime needs a wobble of about
**0.01% of travel**.

Hunting is not physics. It is what you get from wobbling far more than
necessary.

---

## Direction without moving: occlusion

If a hand covers the poster, the hand is nearer. That is geometry, not optics —
no aberration, no wobble, no training. And we always know what the current focus
plane is, because it is whatever is sharpest, so the ordering of *anything else*
against it gives a direction immediately.

Measured: focus locked on the poster at 7529, a hand held in front of it.
Sweeping and measuring sharpness **only inside the changed region** (the mask
eroded by 10px, so the occlusion boundary itself does not count):

```
hand in focus at  8812
poster in focus at 7529
                  +1283 units apart
```

At 1283 units of defocus, contrast needs a 35-unit wobble to say anything — deep
in the useless regime. A contrast-only system focused on the poster **cannot
find that hand** without a full search, which is exactly the hunt that ruins a
take. Occlusion gave the direction from one frame.

**It also settled a calibration fact for free:** the hand must be nearer, and it
focuses at a higher number, so **larger position = closer**.

The useful corollary: once the direction is known, the distance does not have to
be. Move that way and stop at the peak. Nothing reverses, so nothing hunts.

Other ordinal cues, all of which give a side rather than a distance: relative
size of a known object, height in frame under a level camera, motion parallax
when the camera moves.

---

## Defocus magnitude from one frame

Absolute sharpness cannot say how far out of focus something is — it scales with
whatever contrast the scene happens to have. A *relative* measure can: blur the
frame again and see how much gradient it loses. A sharp frame loses a lot, an
already-blurred one loses little, and the ratio divides the scene contrast out.

28mm F1.4 wide open, same sweep, centre 60%:

| Defocus (units) | Metric | | Defocus | Metric |
|---|---|---|---|---|
| −450 | 0.101 | | +50 | 0.376 |
| −300 | 0.144 | | +150 | 0.273 |
| −150 | 0.267 | | +250 | 0.174 |
| −50 | 0.378 | | +350 | 0.116 |
| 0 | **0.394** | | +450 | 0.100 |

Smooth and monotone in |defocus| out to ±450 units, which is more than four
times the depth of field at f/1.4 (±100 units). **One frame gives the magnitude
of the error, with no wobble at all.**

It does not give the sign. Same defocus on either side differs by −0.003,
+0.008, −0.004 at ±100/200/300 — noise, and not even a consistent sign. That
agrees with the spherical-aberration result above.

So the pair is: magnitude from blur, sign from somewhere else. The subject's own
motion supplies it — while tracking, focus is already moving, so the change in
this metric across frames is a gradient that costs nothing. The deliberate
wobble was only ever needed because a still subject provides no modulation.

⚠️ The peak value is scene-dependent (a soft-edged scene peaks lower), so the
metric→units map is not universal. What transfers is the *shape*; the scale has
to be normalised per subject.

---

## Position to distance

Two measured points — a poster at 98.7 cm focusing at 7529, a hand at ~54 cm
focusing at 8812 — assuming position is linear in dioptres:

```
distance(m) = 1 / (0.0006537 × (position − 5979))
```

**The fit validates itself.** It puts infinity at position 5979. The camera
reports the bottom of its focus travel as 5974, which was never given to the
fit. Five units apart, on a range of 5142.

| | Position | Distance |
|---|---|---|
| travel minimum | 5974 | infinity |
| wardrobe, first scene | 6887 | 168 cm |
| poster | 7529 | 98.7 cm (measured) |
| hand | 8812 | 54 cm (measured) |
| travel maximum | 11116 | 29.8 cm |

The lens is specified at 24 cm minimum focus, not 30 cm. Either the reported
travel does not reach the mechanical stop, or the two are measured from
different references. Unresolved, and it does not affect anything above.

**This is the per-lens calibration the geometry path needs, and it takes two
measurements.** Point the camera at something, focus it, say how far away it is,
twice.

### Which closes the loop

Face width in pixels gives distance, and distance gives position:

```
distance(m) = 0.14 × 0.045 × 1620 / (0.036 × face_width_px)
```

Faces are 13–16 cm wide, and assuming 14 puts the position out by −189 to +120
units.

The micro-wobble regime is ±350 units.

**So acquisition always lands inside the range where tracking takes over**, and
neither stage ever has to search for the direction.

---

## What this implies

Two regimes, with different sources of direction:

```
   far from focus                    near focus
   (>±900 units)                     (<±350 units)
        │                                 │
   no contrast signal              contrast slope is strong
        │                                 │
   direction from GEOMETRY          direction from a MICRO-WOBBLE
   subject size → distance          0.4–3.4 units, invisible
   → position (per-lens map)        continuous, smooth
        │                                 │
        └──────────► acquire ─────────────┘
```

Neither regime needs to hunt. Acquisition knows the direction before it moves;
tracking measures it with a move too small to see.

**What per-lens calibration actually has to learn**, now that it is specific:

1. **position ↔ subject distance** — for the geometry path. Automatic: sweep the
   focus, note where a target of known size is sharp.
2. **slope and noise against defocus** — so the controller knows how big a move
   it needs *right now*, and when to stop trusting the measurement.

Both can be produced by the camera driving itself. No manual labelling.

---

## Does it survive a live subject?

Yes, with less margin than the static numbers suggest.

Focus locked, a person at about 1 m, 31 seconds, 12 fps. Every frame-to-frame
change in the metric is the subject, not the focus:

| | change per frame | wobble needed to beat it 3:1 |
|---|---|---|
| standing still | 0.000367 | 2.6 units |
| moving back and forth | 0.000563 | 3.9 units |
| natural sway | 0.000453 | 3.2 units |

Against sensor noise alone the wobble needed was 0.4–3.4 units. Against a living
subject it is 3–4. Still 0.08% of travel, still invisible, but the margin is
gone rather than generous.

**A person standing still is four times noisier than a static poster**
(0.000367 against 0.00009). Breathing and micro-movement, not the sensor. The
subject is the noise source, so the fixes are about the subject, not the camera:

- **Sample faster.** This ran at 12 fps because frames were being written to
  disk; live view does 24. Halving the gap halves how far the subject moves
  between the two samples.
- **Lock-in detection.** Wobble at a fixed frequency and keep only that
  component. Subject motion lives at other frequencies and is rejected. This is
  standard instrument practice and usually buys an order of magnitude.

Neither needs a bigger move.

---

## Two numbers that constrain the controller

**Command to visible change: 193 ms.** About five frames at the 24.7 fps the
stream actually delivers. So a wobble alternating every frame is impossible —
the period has to be at least twice the dead time, so under about 2.5 Hz.

This does not rule out lock-in detection; it makes it the right shape. A fixed
delay is a known phase offset, not an obstacle: wobble continuously, correlate
at the matching phase.

**Colour mode Off doubles the wobble needed: 3.8 → 7.9 units.** Off applies
minimal processing, so the metric's slope drops 2.5× while the noise does not.
Calibrate in the mode you shoot in.

### Measure the wobble in depth of field, not in units

8 units of wobble, across the whole travel:

| Position | Distance | DoF at f/2 | 8 units | of DoF |
|---|---|---|---|---|
| 6500 | 332 cm | 650 mm | 52.2 mm | 8.0% |
| 7500 | 105 cm | 62 mm | 6.2 mm | 9.9% |
| 9500 | 39 cm | 8 mm | 1.1 mm | 14.1% |
| 10500 | 28 cm | 4 mm | 0.6 mm | 16.5% |

Nearly constant, which is how a focus scale ought to be laid out. And at f/2.8
the same 8 units is 7.1% of the depth, at f/5.6 3.5%.

So the budget is a **fraction of depth of field** — call it 15% — and the
controller works out the amplitude it may use from aperture and distance, both
of which it knows. Ten percent of the depth of field cannot be seen.

---

## The controller, and what it cost to get right

Working: from 800 units out it reaches focus in **9 seconds**, lands on the
position a sweep says is correct, and then stops moving entirely.

Four things had to be wrong first.

**Proportional control on the gradient is backwards.** The obvious loop — speed
proportional to the measured slope — moves slowly when far away and fast when
close, which is the opposite of what you want. Because the defocus curve is flat
far from focus and steepest just before the peak, so **gradient magnitude is not
distance to focus**. Measured: 48 units/s at 800 out, 193 units/s at 20 out. It
overshot and oscillated ±350 units forever.

Hill-climbing on the *sign* alone, halving the step at every reversal, converges
instead.

**The move is the probe.** The first version wobbled ±A to measure a gradient and
then moved — 4 phases, 1.64 s per decision. But while travelling, the step itself
is the wobble: compare this position's sharpness with the last one. One phase,
0.45 s. Only a stationary controller needs to wobble deliberately.

**The noise estimate has to span the comparison.** Estimating it from the spread
*within* one phase (150 ms) misses everything the subject does *between* phases
(360 ms), so subject motion was read as focus signal at 235σ and the direction
flipped every cycle. Same-position pairs, an ABBA sequence apart, give the right
timescale.

**A parabola through three points must interpolate, never extrapolate.** Fitting
the last three measurements and jumping to the vertex cuts convergence from
12.5 s to 9 s. Without a check that the vertex lies *between* the three
positions, it jumped 356 units backwards to a place nothing had been measured —
which is precisely the hunt we are trying to avoid.

And it has to know when it has arrived. Detecting settling by counting
reversals never fired: reversals come about every third step, so a five-step
window never contained three. Watching the spread of recent positions works.

Once settled it holds, and only re-acquires when the sharpness drops more than
4%. Not moving is a feature, not an omission.

### Scanning while moving

Stopping to measure costs a 195 ms pipeline delay at every position. Moving
continuously does not: the delay becomes a fixed lag, and a fixed lag can be
subtracted. **A frame shows the position that was commanded one pipeline delay
before it was captured** — the client knows its own command history, so it can
label every frame without the camera helping.

That turns "find the peak" into "read it off a curve". A 2400-unit window in
1.4 s, direction never needed, no probing at all.

Convergence, same scene, from 800 and 1000 units out:

| | before | with the scan |
|---|---|---|
| from 6600 | 7.9 s | 5.7 s |
| from 8400 | 7.9 s | **3.0 s** |

The variance is the scan's own resolution: 31–43 points across 2400 units is one
sample per 60–80 units, so its peak estimate lands 100–150 units out and the
fine loop still has work to do. A second, narrower scan around the first result
is the obvious next move.

Two things it got wrong first, both worth keeping:

**Scanning the whole travel finds the wrong peak.** This scene has two focus
planes 500 units apart with almost identical sharpness — a full-range scan
returns whichever is marginally higher. Which one is wanted is not a question
sharpness can answer; it needs subject detection. Until then, scanning a window
around the current position encodes a better guess at intent: the nearest peak
rather than the highest.

**Smoothing with `mode="same"` loses peaks at the window edge**, because it pads
with zeros and dilutes them. Measured: starting at 8400 put the real peak on the
boundary and the scan picked a different one. `mode="valid"` with the index
offset back.

---

## Commands belong on the socket too

Focus commands can go out far faster than frames come in, so deciding and
actuating do not have to share a rate:

| | rate | cost per command |
|---|---|---|
| HTTP POST | 73.8/s | 13.5 ms, all of it waiting for the reply |
| **WebSocket** | **745/s** | negligible |

The HTTP figure is not a camera limit — it is the round trip. And it is enough
to break things: an actuation thread sending at 60/s over HTTP spends 810 ms of
every second waiting, which starved the decision loop. Measured: the decision
interval went from 0.25 s to between 0.5 and 2.2 s, and tracking error from ±30
units to ±300. The optimisation made it worse.

Over the WebSocket the send costs nothing and the two stop competing. A focus
command needs no reply anyway — position is absolute, so a dropped one is
overwritten by the next.

Worth doing because the rates genuinely differ: a target can only be computed
when a new frame arrives, but during a fast pull at 400 units/s, commanding at
frame rate means 13-unit steps — about 15% of the depth of field, enough to see
as stepping. At 60/s it is 5.4 units.

---

## Two things that cannot be improved

### What actually sets the live view rate

```
live view fps = min( 1 / exposure time , PTP fetch ceiling ~42.8/s )
```

Measured at a fixed frame rate, changing only the shutter:

| Shutter | Exposure allows | Distinct frames | Limited by |
|---|---|---|---|
| 1/30 | 30/s | **30.2/s** | the exposure |
| 1/60 | 60/s | 42.4/s | our fetch rate |
| 1/125 | 125/s | 42.6/s | our fetch rate |
| 1/1000 | 1000/s | 42.2/s | our fetch rate |

The sensor cannot produce frames faster than it is exposing them. Obvious in
hindsight, and it explains a result that looked like something else: setting the
recording frame rate to 59.94 lifted live view from 30 to 42.6, which looked
like "live view follows the recording rate". It does not — the camera shortened
the shutter to fit 59.94, and it was the shutter that had been the constraint.

Practical consequence: **a 180° shutter is worth 43% more autofocus samples than
360°.** At 30p that is 1/60 against 1/30. The cinematic default is also the fast
one.

The remaining 42.8/s ceiling is the PTP transaction itself: 511 KB a frame,
21.9 MB/s.

**Live view produces 30 distinct frames a second at 1/30s exposure.** ~~24.5~~ — that earlier
figure was the *client*, not the camera: curl piping an MJPEG stream while
scanning a growing buffer for JPEG markers. Reading the same frames over a
WebSocket in-process gives 42.5 a second, of which **30 are new** and 30% are
the same frame fetched again.

Which is a reason to keep a throttle rather than remove one. Those duplicate
fetches are PTP transactions, the bus runs one at a time, and they come straight
out of the budget for focus commands. The interval now defaults to 33 ms, which
sits just above what the camera actually produces.

**JPEG size is not a sharpness proxy.** It would have been free — sharper image,
more high-frequency content, bigger file — and it does not work here at all:
correlation 0.08. The sizes sawtooth (676k, 551k, 680k, 612k) because the
camera's encoder is rate-controlled, so size tracks the bitrate target rather
than the content.

What does help: decoding at half scale via PIL's draft mode, 11.0 ms to 7.0 ms a
frame, with the peak moving by 2 units. Quarter and eighth scale are barely
faster and blunt the measurement badly — peak-to-trough falls from 2.75 to 1.80
and 1.28 — because high frequency is the thing being measured.

---

## Detection: better than the plan needed

macOS's Vision framework, in-process, 12 ms a frame for faces and 10 ms for
bodies. Faces, eyes and human rectangles all available.

**Defocus barely matters.** A face at 1 m stays detectable from focus position
5974 (infinity — extreme defocus) through 9157, 14 of 22 samples across the
whole travel. Confidence sags at the ends (0.64–0.73) and peaks near focus
(0.83), so confidence is itself a weak focus signal.

An earlier frame where detection failed was a profile view, half out of frame
and badly blurred — the blur was not what did it.

Eyes need more: 6708 to 8177, about half the range faces manage. Which gives a
natural hierarchy — find the face far out, switch to the eye once roughly there.

**Face width does not change with defocus** (274–303 px across everything), so
the distance estimate survives blur:

| Measured at | Face px | Estimated position | Error against 7443 |
|---|---|---|---|
| 5974 | 294 | 7614 | +171 |
| 6953 | 276 | 7525 | +82 |
| 7443 | 284 | 7565 | +122 |
| 8422 | 268 | 7485 | +42 |
| 9157 | 303 | 7658 | +215 |

Every estimate lands inside the ±350 unit envelope where the invisible wobble
works. **So the scan is not needed at all when there is a face**: detect,
compute, move once, refine.

The +120 unit bias is not noise. It is the assumed face width — 14 cm against a
real one nearer 15.2. Which means it calibrates itself: the first time contrast
finds focus on a person, the face width in pixels and the position together
solve for that person's actual face width, and geometry is unbiased from then
on. The per-subject calibration needs no one to measure anything.

---

## End to end

`follow.py`, running against a person walking towards the camera:

```
0.8s   nothing detectable    → contrast scan → 7163 (138cm)
       calibrate             → focus at 7498 = 104.8cm
                             → this person's face is 13.3cm wide
6.5s   tracking
       face 274px → 403px,  98cm → 67cm,  position 7589 → 8228
```

Three stages, each doing what only it can:

| Stage | Uses | Needed because |
|---|---|---|
| bootstrap | contrast scan | detection has a range; with the lens at the wrong end nothing is recognisable |
| calibrate | contrast + face width | solves this person's face width, removing the geometry bias |
| track | geometry alone | nothing is probed, so nothing can hunt |

During tracking the error held between +7 and +50 units with no reversals and no
dither, and eyes were detected throughout.

### There is no calibration step

There cannot be one. Nobody on a set is going to stand still for three seconds
so the camera can measure them, and those three seconds are the beginning of
every take.

It went through two wrong designs first. A dedicated sweep at startup gave
13.3 cm on one run and 15.7 cm on the next — 18% apart, because the subject
moved during the three-second sweep and the face width no longer matched the
focus position found beside it. Gating on stillness fixed the number and broke
the product: breathing and ordinary sway exceed a 2% threshold, so it simply
waited forever.

What works is to remove the step entirely. Start from 14 cm, track immediately,
and **correct the constant during normal tracking**: every couple of seconds,
wobble 8 units — 10% of the depth of field, measured to be invisible — and ask
whether the peak is where the constant says. Any bias adjusts the *constant*,
not the position, because the constant is a property of the person and stops
needing correction once it is right.

Measured, walking around normally: it corrected 14.0 → 15.0 cm on its own. Two
earlier and unrelated estimates put that person at 15.2. The operator is not
asked for anything and cannot see it happen.

With that, tracking settles to **±3 units** and holds there:

```
6.3s  +18
6.5s   +7  +3  -0  -1  -3  +3  +1  +2     position pinned at 8101
```

The catch-up before it, +232 to +404, is the rate limiter doing its job while
the subject walked in quickly — it closes over about two seconds, which is what
makes it look pulled rather than snapped.

**The bootstrap is the one thing detection cannot do for itself.** A person at
1 m with the lens at its closest (23.7 cm) is blurred past recognition — far
worse than the infinity end, where a face is still found. So the scan earns its
place, but only as a way in.

---

## Turning the head: smaller than feared, and the obvious fix is wrong

A face turned 45° projects to cos(45°) = 0.71 of its width, which would read as
the subject having stepped 40% further away. At 1 m that is 40 cm — far outside
anything the tracker could absorb.

Measured, at a fixed distance, turning through −40°:

| | variation |
|---|---|
| raw face width | **2.9%** (233–276 px) |
| divided by cos(yaw) | 3.4% |

**The correction makes it worse.** Vision's box is square — height and width are
identical to the pixel — so it is tracking the extent of the head, not the
projection of the face, and it barely foreshortens: at −35.8° the cosine model
predicts 19% narrower and the measurement says 7%.

2.9% of width is about 3% of distance, 3 cm at a metre. Ignorable.

So: a gate, not a correction. Frames beyond 40° of yaw do not update the
distance — the face is still tracked and the focus point still follows it, but
turning your head is not the same as moving.

Full profile was not reached in this test, and detection itself probably fails
before the geometry does. `faceCaptureQuality` is not populated by the
rectangles request; it needs its own request.

---

## Motion blur is indistinguishable from defocus, and it is larger

The blur metric asks how blurred a region is. It cannot ask *why*.

    image smear = focal length × (speed / distance) × exposure

28mm, 1/60 s, a person at 1 m moving 0.5 m/s sideways: **10.5 px**, against a
circle of confusion of 1.35 px. Eight times larger than the thing we are trying
to measure.

Measured on frames that were already in focus (defocus under 45 units, minus the
tracked bias; depth of field is ±90):

| Smear | Metric |
|---|---|
| 0–2 px | 0.3373 |
| 2–5 px | 0.2550 |
| 5–10 px | 0.1854 |
| 10 px + | 0.1555 |

The metric halves while focus does not move — it impersonates about 150 units of
defocus, 1.7× the depth of field. And it lands in the worst possible place: the
bias tracker gets its spread from tracking lag, so it samples exactly when the
subject is moving.

**Direction separates some of it.** Motion smears along the direction of travel;
defocus is isotropic. Taking only the gradient perpendicular to the measured
motion loses nothing in defocus sensitivity (peak-to-300-units contrast: both
axes 3.27, horizontal 3.24, vertical 3.25) and cuts the contamination from
2.17× to 1.74×.

**The rest has to be thrown away.** Perpendicular only works for pure lateral
translation. A subject approaching scales the image — that smears radially, and
no axis is clean — which is precisely when tracking matters most. Head rotation
too. The data shows a cliff at 5 px (0–2 and 2–5 differ by 4%, ≈11 units of
apparent defocus; 5–10 drops to 0.1663), so frames above it are dropped:

    residual correlation   −0.39 → −0.11
    residual bias          11 units, against a 90-unit depth of field
    frames kept            69%

---

## Everything about position ↔ distance belongs to the lens

Swapping the 45mm for a 28mm changed even the focus travel: **5974–11116 becomes
3168–14296**. Reusing the old constants put the prediction an average of **7.7
depths of field** out, with none of five stations inside.

But the distance cancels. With `1/distance = K·x + A·x²` and `distance = S /
face_px` (S absorbing both the real face size and the focal length):

```
face_px = (S·K)·x + (S·A)·x²        x = position − infinity
```

Two coefficients, and fitting them needs no distance measurement at all — only
"how wide is the face" and "where was it actually sharp", both of which the
camera and the frame already provide. Infinity is taken as the reported bottom of
travel; the free-parameter fit puts it within 5 units of that.

**Asking the user to stand at five stations does not work**, and not only because
nobody would. A scan takes 3.6 s, a standing person drifts, and the face width
and the scanned peak then belong to different instants; every model fitted to
such data lands at 270–320 units of residual against a 90-unit depth of field.
The camera's own AF as a teacher is worse: it put a 725 px face at 12701 and a
*nearer* 899 px face at 8831 — impossible, and it was believed.

**Ordinary use provides better data than any procedure.** Tracking lag means each
face width is visited across a range of positions; the sharpest position in that
range is the answer. Fit a parabola per width bin, bootstrap the vertex. The
parabolas are shallow (R² 0.01–0.07) but there are thousands of samples, and the
vertex holds to ±59–73 units.

A property worth noticing: **the better the model, the weaker the learning
signal** — small tracking error means each width is visited over a narrow range,
and no vertex can be fitted. It learns when it needs to.

Not solved: a cold start inside one session. Two 100-second attempts failed, both
because most width bins never bracketed the peak. That needs deliberate
exploration, which is fine — it happens once per lens, not while shooting.

---

## Rate limits belong in the units physics uses

A gate on "face width may not change more than 900 px per second" was rejecting
legitimate movement. The physical bound is on the *relative* rate: the width
changes at `width × speed / distance`, so dividing by width leaves `speed /
distance`, independent of how large the face is on screen.

    width 300 px → 3.0 /s allowed → blocked at 1 m/s inside 0.33 m
    width 600 px → 1.5 /s allowed → blocked at 1 m/s inside 0.67 m

Stricter the closer the subject, which is backwards. The user's report was
"it sticks when the face gets close, though the camera can focus nearer" — every
frame was being discarded, so focus froze. With a relative gate (6 /s), face
width reached 1093 px and focus reached 11817, on a travel that ends at 14296.

Detection glitches remain easy to separate: a measured 134→290 px jump in one
frame is 35 /s, while the 90th percentile of real movement is 1.3–2.1 /s.

---

## What the camera does that cannot be worked around

**Live view is 30 fps regardless of the shooting frame rate.** Switching to 60p
changed nothing (29.8/s either way), and the camera refused the 1/120 shutter
that would have kept a 180° angle.

**Pipeline latency is 135 ms** (n=5, range 74–270, the spread being frame
quantisation) — not the 195 ms the code assumed.

**Writing focus does *not* withhold frames — that was our own bug.** ~~Frame
capture spacing jumps from 39 ms to 235–239 ms whenever focus is being driven.~~

The 235 ms constant was `await asyncio.sleep(0.2)` in the bridge's live view
loop. `camera.get_view_frame()` raises `AttributeError: Data` when the camera
has no frame ready; a broad `except Exception` treated that as a failure and
backed off for 200 ms. Counters settled it: over one run, `expired 0, empty 0,
error 17` — and 17 × 200 ms = 3.4 s, which is the entire loss. Nothing was being
withheld; we were sleeping.

Fixed by treating "no frame this time" as an ordinary outcome rather than an
error. Measured 23.1 → 28.9 fps, and over 120 k frames since: `error 0,
expired 0`.

The lesson is the expensive part. The original table (stalls per second at 0/2/5/30
commands per second) was real data, correlated with the real cause, and pointed
at the wrong culprit — because every condition that wrote focus also hit the
`AttributeError` path more often. A control that would have failed if the setup
were broken — counting *why* frames were lost, not just that they were — would
have found it immediately. Correlation with a plausible mechanism is not
evidence for that mechanism.

## How to know whether a change helped

Every wrong conclusion in this project came from measuring the wrong thing.

**`target − position` is not focus quality.** It only proves the lens went where
it was told. With an extrapolated lens model it reported RMS 219 at close range
while the blur metric showed 0.166 against 0.345 — badly out of focus. Focus
quality is the blur metric, nothing else.

**Sharpness from two different takes cannot be compared.** Different movement,
light, background. That comparison said the self-learned model was worse, so it
was reverted; an interleaved test then showed it was 9.1% *better*. Use
`follow.py --ab`, which switches models every 5 seconds inside one run so both
face the same movement.

**Residuals against the points the model was fitted to are not validation.** That
is internal consistency, and it reported RMS 55 for a model that lost the A/B.

**Do not filter output when checking whether something worked.** A grep for three
expected strings hid a traceback; a crash on the first frame was read as "the
feature did not trigger", and 100 seconds of a person walking were wasted.

**Offline replay is the way to tune.** Recorded face widths are independent of
what focus did, so a controller can be re-run against them. It predicted RMS 277
where the camera measured 298. Two traps, both hit: the ground truth must be
shifted forward by the pipeline latency (otherwise it rewards *not* compensating
for latency), and the log must carry full-precision timestamps (0.1 s resolution
squeezed samples into 100 ms bins, emptied the predictor's window, and produced a
third false conclusion).

---

## The camera silently drops focus commands while the lens is moving

Send a 4000-unit move (which takes ~250 ms), then send a second command after a
delay D. The second command takes effect only if D is past the end of the
first move:

| D (ms) | 0 | 20 | 40 | 60 | 80 | 120 | 200 | 300 | 600 |
|---|---|---|---|---|---|---|---|---|---|
| landed | no | no | no | no | no | no | no | **yes** | **yes** |

Four staged-ramp experiments agree exactly. Splitting the same 4000-unit travel
into N steps at 30 Hz:

| N | step | deaf window | predicted stop | measured |
|---|---|---|---|---|
| 3 | 1333 | 60+72 ms | 8033 (only the 1st landed) | 8032 |
| 10 | 400 | 60+21 ms | 10700 | 10697–10699 |
| 30 | 133 | 60+7 ms | 10567 or 10433 (phase-dependent) | 10570 / 10438 |

`FocusState` is 1 while moving and 0 when idle, and that is the only signal —
**the body emits no PTP events**. Four stimuli (manual position move, focus mode
change, AF-S onto two different points, a stills capture), 3-second windows, queue
drained before each: zero events. The interrupt endpoint is live and ptpy's
background thread is reading it; the queue is simply always empty.

Three consequences, all measured on hardware:

- **Ramping to a target in software is worse than useless.** Each accepted
  command re-pays the ~60 ms start-up delay, so N steps cost N × 60 ms, while
  the travel itself is cheap (22 000 units/s). Worse, the old controller stopped
  sending once its *internal* position reached the target — and that last command
  routinely landed mid-flight and was dropped. Going 1000 units: one direct
  command arrives in 186 ms; the six-step ramp **never arrives**, parking 329
  units short, three times out of three. Depth of field at f/1.4 is ±100 units.
- **The focus slider had the same bug.** Drag and release: the slider reads
  11000, the lens sits at 9296. Four trials, 521–1704 units short. The image
  looks entirely normal; it is simply not in focus.
- **The fix belongs in the bridge, not in each client.** `cam_set_position` now
  records a target and a driver loop writes it whenever the camera is idle, until
  the reported position matches. Slider: −1 to +1 units. Software ramp: 0 to +4.
  Mid-flight retarget: 0 to +1. It is also *cheaper* — a slider drag now costs
  5–6 writes instead of ~30, with 35–44 deferrals that used to be commands thrown
  into the deaf window.

The deaf window is roughly `60 ms + distance/22000`, matching 8 of 10 experiments;
the two misses are phase-sensitive edge cases where a few ms of send jitter flips
whether the last command lands. Do not tune anything to that model — the
controller does not depend on it, being closed-loop on the reported position.

## The 40° yaw cutoff was throwing away good measurements

Face width was trusted only below 40° of yaw; beyond that the controller held
position. Using the human-detection box width as an independent second estimate
(calibrated on |yaw| < 30°, tested on disjoint frames):

| \|yaw\| | frames | median error | spread |
|---|---|---|---|
| 15–30° | 159 | −0.1% | 3.9% |
| 30–40° | 432 | −1.4% | 2.8% |
| 40–50° | 189 | −2.6% | 3.6% |
| 50–70° | 35 | +4.0% | 6.1% |

40–50° is barely worse than the band already trusted, and 50–70° costs 4% in
distance (2.6 cm at 65 cm). The cost of discarding them is not a little precision
— it is **not updating distance at all**, which is what "focus drifts off when
the head turns" looks like. In one 60-second clip the cutoff discarded 15% of
frames. Raised to 60°; beyond that the face detector itself gives up.

## When the face is gone, the body box can carry the distance

`lens.py` maps "how large is a fixed-size object on screen" to a position. Face
width is one such object; the human box is another — only the constant differs,
and that constant is learnable for free while the face is still visible.

Measured over 1040 frames (facing camera → turning away → out of frame → back):

- `body_w / face_w` = **2.85**, spread 3.9%, drift across the clip 0.8%
- Learned to usable confidence in **2.2 seconds**
- Hold-out (pretend the face is missing, compare against truth): median error
  **+0.2%**, spread 3.9% — the same order as face width's own spread

Only side clipping matters. Bottom clipping (legs out of frame) leaves width
alone and accounts for 107 of 115 clipped frames; using box *height* instead
would have to discard all of them and carries twice the noise (7.0% vs 3.0%).

Where the face is genuinely absent but a person is present, the body box covers
51 of 65 frames. `VNDetectHumanHeadRectanglesRequest` covers more of them (50 of
72 in the raw counts) and fires almost exclusively when the face detector does
not — but face and head co-occur in only 2 frames out of 1040, so there is no way
to learn its scale by handover. It is not used.

**The head position inside the body box has to be learned too.** Guessing "8%
down from the top, horizontally centred" put the point 87% of a face width above
the actual head. Measured: 0.366 / 0.445. Learned alongside the ratio, the
residual is −1 px horizontal and −12 px vertical on a 225 px face.

The synthetic head box is *not* accurate enough to measure sharpness on — its
position scatters by 19–24% of a face width, so the blur metric would take in
background. Frames derived from the body therefore drive focus but are excluded
from bokeh bias tracking and lens self-learning, both of which are gated on the
blur value.

## The predictor's jitter is the price of using recent information, not a defect

Where the target jitter comes from, measured on a 300 s take with the subject
essentially still (face width changing < 1% between frames):

```
face width (detector noise)   1.3 px
     ↓ geometry amplifies ×7.9
geom                         10.8 units
     ↓ predictor
want                         21.0 units   (90th 71, max 456)
```

Depth of field half-width is 89 units, so 6% of frames move the target by more
than a depth of field while the subject is not moving. That looks like a defect.
Two fixes were tried and **both were falsified by offline replay on the same
recorded material** — the only kind of comparison that controls for the subject
behaving differently between runs.

**Velocity noise floor** (don't extrapolate below 170 units/s, since the velocity
estimate's own noise is ≈ 85). Jitter barely moved: 20.7 → 18.8 median, and the
90th percentile got *worse* at higher thresholds. The lead term is not where the
jitter comes from.

**Evaluate the fit at the window centre instead of the edge.** The edge is where
a linear fit has its largest variance, so this should reduce noise at no cost to
lag compensation. It lost on four takes of five:

| | edge (current) | centre |
|---|---|---|
| take1 | 141 / 60% | 142 / 60% |
| take2 | **134 / 58%** | 157 / 56% |
| take3 | **293 / 26%** | 310 / 23% |
| take4 | **239 / 42%** | 293 / 42% |
| close | 103 / 70% | **101 / 70%** |

The reason is that the variance at the edge is not pure noise — it contains the
most recent motion. Moving to the centre discards the newest information, and
for a moving subject that costs more than the noise it saves.

**And the predictor as a whole is worth having.** Against plain median smoothing
over the same window (no extrapolation), it wins on all five takes:

| | predictor | median only |
|---|---|---|
| take1 | 141 / 60% | 180 / 55% |
| take2 | 134 / 58% | 207 / 49% |
| take3 | 293 / 26% | 364 / 25% |
| take4 | 239 / 42% | 358 / 39% |
| close | 103 / 70% | 134 / 55% |

So the jitter is not a bug to remove. Chasing it further is chasing the cost of
something that is paying for itself.

## Subject-versus-background sharpness: a false positive, caught by the flat-target control

The idea was sound: the background is always *behind* the subject, so a known
relative depth should give the sign that the optics cannot. Unlike chromatic
aberration it depends on scene geometry, not on the lens being uncorrected.

Sweeping over a person, the ratio of face-box sharpness to corner sharpness ran
**7–8 at focus and dropped to 0.73** when badly off. That looked like the signal.

**It is not.** The same sweep on a flat poster — centre versus corners, both at
*identical* distance — gives a ratio running **0.52 to 4.65**, and the two peaks
land 76 units apart, i.e. the same place. There is no depth difference and the
ratio still swings by 9×.

The cause is amplitude, not depth: the two regions have different texture
contrast, so their sharpness curves have different heights. Both rise and fall
together, and the ratio bulges wherever the taller one peaks.

This is **exactly the trap the chromatic-aberration section warns about** —
measuring what happens to be in the two regions rather than a property of the
geometry. It was documented, and it caught me anyway. The control that exposes
it is always the same: **a flat, single-distance target**.

Two claims have to be withdrawn: the direction signal, and the "at least it gives
a confidence measure" consolation — that swing appears on a flat target too, so
it is not evidence of anything.

What is left for confidence is the subject region's own sharpness against its own
recent maximum. No second region, no ratio.

## Flooding the bridge stalls the lens — every sweep before this was measuring a partial travel

`refine.sweep` sent a position on every loop iteration: **499 commands in one
second**, against a camera that accepts roughly **8.7 per second**. Two orders of
magnitude.

Commanded versus actual, polled independently during one sweep:

```
t=0.34   commanded 7985   actual 7364
t=0.66   commanded 8959   actual 7504
t=1.01   commanded 9539   actual 7662   FocusState 0 (idle)
```

The lens crawled at ~435 units/s while idle 1877 units from the commanded
position. Asked to traverse 2200 units, it covered 1100.

**So every `refine` measurement taken before this fix was over a travel that never
completed** — including the "0.71 s, spread 22 units" repeatability and the
close-up find at 14288. Those numbers have to be retaken.

Throttled to 20 commands/s: 16 commands instead of 499, and the lens covered
2147 of 2200 units.

The general lesson: **the controlled test that said "commands are fine" sent 33
per second.** Nothing between 33 and 499 was tested, so the failure lived in an
untested regime while a passing test gave false confidence.

## The shape of the defocus curve, and what it forces on the search

Measured on a flat poster, full travel, 275 samples:

```
peak 5704    dynamic range 21.1×    FWHM 671 units
falls to 90% at ±123      50% at ±367      20% at ±669      10% at ±857
```

Contrast available inside a bracket of a given half-width:

| half-width | ±150 | ±300 | ±600 | ±1200 | ±2400 |
|---|---|---|---|---|---|
| max/min | 1.1× | **1.4×** | 3.6× | 11.1× | 22.5× |

**±300 can never clear a 2.5× threshold.** Every "對比只有 1.2×" failure was
structural, not a bug — the bracket was narrower than the peak. The smallest
usable half-width is about **±600**, and ±1200 is a comfortable default.

The peak is parabolic only near the top: fitting over ±400 gives R² 0.960, over
±200 0.899 (too few points), over ±800 0.809 (the tails are not parabolic).
`_peak` takes ±2 samples around the argmax, which at 5000 units/s and 30 fps is
±333 units — inside the good range by luck rather than design, but inside it.

Depth of field half-width is ~76 units and sharpness only falls 10% by ±123, so
**there is nothing to gain by trying to land more precisely than a depth of
field** — the measurement cannot see the difference either.

## Position is quadratic in dioptres — five anchors, cross-validated

Five distances measured sensor-plane to a poster (±0.5 cm), each focus position
found by a bidirectional contrast sweep and confirmed by three fine sweeps:

```
200 cm → 5018      100 cm → 5685      50 cm → 7921
 40 cm → 9325       30 cm → 12427
```

| fit | RMS | leave-one-out worst |
|---|---|---|
| linear | 439 | — |
| **quadratic** | **27** | **117** |
| cubic | 27 | 623 (overfit) |

Depth of field is ~145 units, so the quadratic is good to a fifth of a depth of
field in-sample and stays inside one depth of field under cross-validation.
Cubic matches in-sample and is five times worse out-of-sample — the classic
signature of fitting noise.

```
position = 492.5·d² + 652.1·d + 4583          (d = dioptres)
```

**External validation**: extrapolating to the near end of travel (14296) gives
**26.6 cm** against the Sigma 28mm F1.4 Art's published minimum focus distance of
**28 cm**. The lens spec is an outside fact the fit never saw.

Extrapolating the other way (0 dioptres → position 4583) leaves 1415 units of
travel below it. That may be real travel past infinity, or the fit failing beyond
its data — the farthest anchor is 200 cm = 0.5 dioptres, so reaching 0 doubles
the extrapolation. It does not matter inside the working range.

### What this replaces, and why the old model failed

`lens.py` fitted **apparent size as a quadratic in position**, from 20 000 pairs
collected during tracking. Two separate faults:

**Wrong direction.** The inverse of a quadratic is not a quadratic. Fitting
size = f(position) and then inverting it does not give position = f(size) over a
wide range.

**Poisoned data.** The pairs used *where the lens happened to be*, not where it
should have been. In the 12000–14296 band the recorded box widths are ~345 px —
the lens racked to the close end while the subject was far away, which is exactly
what the runaway fallback machinery produced. Residuals there reached **−336%**.

### Calibration needs no ruler and no datasheet

Distance was a convenience for this experiment, not a requirement. Apparent size
is proportional to dioptres, so the same quadratic holds directly between
**apparent size and position** — no distance ever needs to be known.

So per-lens calibration is: whenever a contrast sweep *confirms* focus, record
(apparent size, confirmed position). Three or four pairs spanning a wide range,
fit a quadratic. Minutes, no user involvement, no lens database — and nothing
published would have helped anyway, since these position units are internal to
the body/lens pair.

**The one rule that makes it work: learn only from sweep-confirmed positions,
never from commanded ones.** That single constraint removes both faults above.

Published specs still earn their keep as acceptance checks: the near end should
land near the MFD, the far end near infinity. The old model failed both (it put
the near end at 9.8 cm).

## The sharpness metric said "blurrier is sharper" — and it explains most of tonight

`defocus.blurness` normalised out scene contrast: `(grad − grad_blurred) / grad`.
The idea was that absolute gradient depends on what is in frame, so normalising
makes it comparable across scenes.

**It also divides out the signal.** Swept over the full travel with the metric
measured on a 199 px face box:

```
position   normalised   absolute
   3318       0.117      0.026
   6120       0.241      0.085   ← the face is here
  10071       0.302      0.035
  13148       0.355      0.034
```

| | peak | peak/valley |
|---|---|---|
| normalised | **13275** (near end of travel — wrong) | 3.04× |
| absolute (grad / brightness) | **5731** (correct) | 4.81× |

The normalised metric **rises monotonically as focus gets worse**, and has a
spurious global maximum at extreme defocus.

The cause: a badly defocused image has almost no real detail, so its gradient is
mostly sensor noise — and a σ=1 Gaussian removes noise completely. A large
fractional drop is read as "very sharp".

**Why it looked fine for so long.** Near focus the metric behaves correctly
(±400 around focus: 0.394 → 0.071). Only a wide sweep reaches the region where
noise wins. Every narrow measurement agreed with the eye; every wide search went
to the wrong place.

That single fault explains a long list of symptoms that were each chased
separately: full-range sweeps landing on the background or the end of travel,
close-ups never focusing, the tracker parking at 14048 while reporting high
sharpness, and "no matter what I shoot close up it cannot focus".

**Absolute gradient divided by mean brightness is the right metric for finding a
peak within one sweep** — the scene is fixed during a sweep, so there is nothing
to normalise away. Normalisation would only matter for comparing across scenes,
and it was never reliable enough for that either.

Confirmed a second time at **ISO 12800 in a dark room with a face present** —
the hardest case for an unnormalised metric, since gradient noise scales with
ISO:

```
            peak      far end    margin
normalised  0.341     0.299      1.14×   ← one noisy sample flips it
absolute    0.112     0.032      3.5×
```

Both peaked in the right place this time, but the normalised metric's spurious
far-end rise sat only 14% below its true peak. That is why it picked 13275 on
the earlier sweep: the margin is inside the noise.

The lesson is not "normalising is wrong". It is that **a metric was trusted for
an entire build without once being swept end to end and checked against the
eye.** The check costs one sweep.

## Not yet measured

- Low-contrast subjects have a shallower slope, so the required move grows.
  The controller has to measure its own confidence at runtime rather than
  trusting a table.
- Only one lens, one aperture, one distance. The numbers will move; the shape
  of the argument should not.
- Live view occasionally returns a frame captured mid-exposure-change
  (brightness 75 where its neighbours are 125). Those must be rejected, or they
  read as an enormous focus change.


## Tenengrad variance beats the band-pass by 10x in the dark — and the literature's ranking did not transfer

Six focus operators, run offline on four recorded sweeps (two ISOs x narrow-stepped
and wide-continuous). Peak-to-valley contrast:

| operator | still (ISO 100) | dark (12800) | still-wide2 | dark-wide |
|---|---|---|---|---|
| band-pass DoG s1.5-s3 (was default) | 12.0x | 1.7x | 11.6x | 18.2x |
| band-pass, top 5% only | 5.4x | 1.9x | 6.6x | 16.7x |
| gray-level variance (STA3) | 1.9x | 1.3x | 1.6x | 3.5x |
| **Tenengrad variance (GRA7)** | **46.1x** | **6.7x** | **41.6x** | **186.9x** |
| modified Laplacian (LAP2) | 4.0x | 2.5x | 4.8x | 3.7x |
| normalised (the broken one) | 16.9x | 3.4x | 35.7x | 3.2x |

**Steepness near the peak matters more than the ratio.** One step off the peak
(170 units, ~1.2 depths of field) on the ISO 12800 stepped sweep:

    band-pass       drops 2.4%     <- almost buried in noise
    Tenengrad var   drops 11%      <- 4.6x steeper

Peak/valley says whether the peak can be *found*; steepness says how *precisely*.

**Confirmed by eye.** On the ISO 12800 stepped sweep (exact positions), the eye
picks 5810 - eyelashes crisp, individual hair strands separable, skin texture
visible. Tenengrad variance peaks there. Gray-level variance peaks at 6150, which
the eye calls one of the softest frames.

Cost is identical (6.16 ms vs 6.20 ms); all of it is the half-scale JPEG decode.

### The literature's ranking did not transfer, and the reason is measurable

Pertuz et al. 2013 rank statistics-based operators (gray-level variance) as the
most noise-robust family. Here it is the **worst**: contrast 1.3-3.5x, and its
forward/backward peaks disagree by **526-621 units** (3.6-4.3 depths of field).

Because variance of a 225 px face crop is dominated by the *shape* of the face -
dark hair against bright skin - which does not change with focus. Blur preserves
low frequencies. The paper's setting was small windows over textured scenes in
shape-from-focus, not a semantic crop.

**Taking the top percentile was worse than the plain mean** (5.4x vs 12.0x),
which contradicts the peaking intuition. Thresholding throws away too many
samples; **subtracting the mean** (what the variance form does) removes the noise
floor without discarding data.

### The negative control only fires on a wide sweep

`normalised` is the operator already documented as broken. On the *narrow* sweeps
it looks fine (peak 5926/5855, contrast 16.9x/3.4x) - it only fails on the
**wide + ISO 12800** recording, where it puts the peak at **13338**, the near end
of travel.

So a narrow dataset cannot tell a good operator from a known-broken one. Any
operator comparison must include a full-travel sweep at the working ISO.

### Two measurement guards this exercise needed

**A three-point parabola must interpolate.** Without the check that the vertex
lies between the samples, the peak fit extrapolated to 2712 on a sweep whose
lowest sample was 3228, yielding "image age 0.448 s" (correct: ~0.30).

**Sharpness must be measured on a fixed box, not a per-frame detected box.**
Using the detected box means the measured region moves, and the detector loses
the face exactly where the tail of the curve is needed - return-pass samples fell
from 62 to 20, and contrast from 11.6x to 6.2x.


## The "blurs, blurs, blurs" is not predictor jitter — it is one 0.7 s detection failure

User report, running `run.py --no-sweep` (tracking only, no sweeps at all):
"the face blurs, blurs, blurs". Measured on a 45 s recording with per-frame
decisions, 775 tracked frames.

### The target is normally very quiet

| | median | 90th | 99th | max |
|---|---|---|---|---|
| frame-to-frame `\|Δwant\|` | 9.1 units | 30 | 201 | 476 |
| frame-to-frame `Δ` face width | 1.2% | 2.9% | 5.0% | 10.6% |

9 units is 0.06 of a depth of field — invisible. So the pulsing is entirely in
the tail: **11 frames out of 774 move the target by more than one depth of
field.**

### All eleven are the same event

They are consecutive, spanning **t=31.1–31.8 s**. Raw detector output there:

```
31.06  width 201  cx 768  conf 0.82  yaw  −2.5°
31.17  width 212  cx 769  conf 0.83  yaw  +4.6°     yaw flips
31.24  width 235  cx 798  conf 0.83               width +23, cx +18 in one frame
31.47  width 182  cx 782  conf 0.71
31.54  no face   (4 consecutive frames)
31.69  width 177  cx 802  cy 461  conf 0.63  yaw −14.4°   reacquired elsewhere
31.84  width 201  cx 772  cy 472  conf 0.87
```

A fast head turn. Motion blur destabilises the detector: confidence falls
0.85 → 0.63, detection drops for four frames, and the box reacquires 30 px away
with a wildly different yaw. Width swings 201 → 235 → 177 → 201 in 0.7 s.

Geometry amplifies face-width noise about **9×** (measured: median Δwidth 2.6 px
→ median Δgeom 24.1 units), so a ±15% width swing becomes ±200 units — 1.4
depths of field, back and forth. That is what the eye sees.

**So the fault is in the detector under motion, not in the control loop.**

### Three diagnoses falsified along the way

**"The lead term is saturating and flipping sign."** `MAX_LEAD_DOF = 1.5` is 217
units and the observed maximum lead was 218 — which looked conclusive. It was
not: only **9 of 775 frames** exceed 200. A maximum that touches the cap once is
not a cap that binds. Shrinking the lead by the velocity estimate's
signal-to-noise (`slope²/(slope²+se²)`) changed the count of >1-DoF frames from
13 to 11 — i.e. nothing. *An extremum is not a distribution.*

**"Box-centre jitter causes the width jitter."** Real but negligible in coverage:
`|Δcx| > 12 px` happens on **one** frame, and that frame's width does jump 10.6%
against 1.2% elsewhere. One frame out of 755 explains nothing.

**"Pure geometry explains the jumps."** During the big-jump frames, Δgeom is only
**54%** of Δwant. The rest is the lead — but see above, it is not saturation.

### What is not yet fixed

The reacquisition frame is trusted immediately. At 31.69 the detector returns
`width 177, conf 0.63, yaw −14.4°` after a four-frame gap, and the loop moves
the lens on it at once. `subject.py` distinguishes *directly measured* from
*derived*, but has no notion of **just reacquired** — which is the state where
the measurement is least trustworthy.

### Fixed — but not by the mechanism that looked obvious

Offline A/B across **three** takes (45 s mostly-still, 90 s walking right up to
the camera, 60 s normal), same loop, only the `Subject` gate changed:

| | run1 | rectest | rectest2 |
|---|---|---|---|
| baseline, frames >1 DoF | 11 / 775 | 116 / 1537 | 20 / 1361 |
| suppress size 0.2–0.8 s after reacquisition | 11 | 109 | 18 |
| **reject size when confidence < 0.75** | **7** | **73** | **17** |
| reject when confidence < 0.80 | 5 | 39 | 19 |

**"Distrust the reacquisition frame" does nothing** — 11→11, 116→109, 20→18
across every hold length tried. Because most of those jumps happen *before* the
detector drops out: confidence is already falling and the box already moving.
The event starts earlier than the moment I happened to look at.

**Confidence is the right signal** because it is depressed across the whole
event (0.85 → 0.63 on the measured head turn), not just at the tail. On the
hardest take it cuts lens travel from 374 to 147 depth-of-field cells and the
90th-percentile miss from 2.82 to 1.78 DoF.

**0.80 is too aggressive**: it discards 60% of frames, and on rectest2 the miss
gets *worse* (0.18 → 0.21) while the >1-DoF count barely moves. Filtering frames
does not delete a jump, it moves the jump to the surviving neighbours.

Adopted: `MIN_CONF = 0.75`, box still reported (the focus point still tracks),
only the size is refused.

**Five mechanisms were proposed in this session before the data was consulted;
four were wrong.** The one that worked was not on the list until the raw detector
output was printed frame by frame.


## The curve can be learned with no ruler, no distance, and no subject scale

`position = a·d² + b·d + c` (dioptres) plus `size = k·d` substitute into each
other:

```
position = (a/k²)·size² + (b/k)·size + c
```

So fitting **position against apparent size directly** needs no dioptres, no
distance, no ruler, no datasheet. Three coefficients against four unknowns
(a, b, c, k) — the missing degree of freedom is the overall scale λ, which is
unidentifiable *and* harmless (a wrong λ is absorbed exactly by k).

Four sweep-confirmed pairs, collected in about four minutes of ordinary standing:

```
182 px → 5506     278 → 6263     399 → 7085     524 → 8410
spread 2.9x   RMS 63 units (0.43 DoF)   residuals −89…+77
```

**Independent check that needs no k**: extrapolating to size → 0 (infinite
distance) gives 4689; the ruler-and-lens-scale curve says 4545. Two datasets
that share nothing — one only ever saw a face, the other only ever saw a tape
measure and the lens barrel — agree on infinity to within one depth of field.

Against the old two-layer model (measured curve + single k = 238) the difference
is **1.2–1.4 DoF in the 0.8–1.6 m band** and zero at 0.48 m — which is exactly
where the user reported "mid distance still soft, close-ups now sharp".

### A single k cannot cover the range

Solving k from one sweep at one distance and using it everywhere is what broke:
implied k from three trustworthy stepped sweeps was **197 / 239 / 238**. With
k = 186 (learned from two sweeps at nearly the same size) the close-range error
was **15.8 depths of field**. The quadratic amplifies a scale error.

### The lens's own distance scale is a free, independent calibration

The focus ring is mechanically coupled and manual focus still works under PTP —
so turning the ring and reading the printed distance gives (distance, position)
pairs directly, with no sweeps, no subject, no sharpness metric. Against the
ruler-measured curve:

| marking | lens scale | ruler curve | diff |
|---|---|---|---|
| 1 m | 5689 | 5704 | 0.1 DoF |
| 0.5 m | 7821 | 7879 | 0.4 |
| 0.35 m | 10546 | 10583 | 0.3 |
| 0.28 m | 13231 | 13428 | 1.4 |

Two minutes, eight points, and it settled a question that three rounds of
sweeping had not. `dial.py`.

**The cam curve cannot be computed.** Thin-lens theory says extension is nearly
linear in dioptres (quadratic/linear ratio = the focal length, 0.033). Measured
on this lens the ratio is **0.888 — 27× larger**. The dominant nonlinearity is
the lens's mechanical cam, a manufacturer's design decision, not physics.
Predicting position from thin-lens theory is off by 43 depths of field at MFD.

## Eyes beat the face box at every distance, and "which eye" needs no convention

Measured contrast (peak/valley) on stepped sweeps:

| face width | face box | eye region |
|---|---|---|
| 235 px | 10.8x | 21.9x |
| 260 px | 6.5x | 11.5x |
| 611 px | 12.5x | 35.4x |

**Twice the discrimination everywhere.** The threshold I first set (use eyes only
above 300 px face width) was a guess in the wrong direction and was removed; the
only real limit is the eye crop falling below the minimum measurable size, which
`sharpness.gray` already enforces.

Why it matters at close range is physics: at f/1.4 and 28 mm the depth of field
is **9.9 mm at 0.5 m and 3.1 mm at 0.28 m**, while a face is ~100 mm deep — 10
and 32 depths of field. "Focus on the face" stops meaning anything; only "focus
on which part" does.

**Which eye is nearer needs no yaw and no convention**: sweep both, and the one
whose peak lands at the *higher position* is the nearer one, because higher
position is nearer. Vision's `VNDetectFaceLandmarksRequest` does not populate
yaw at all (measured: 0.0° on every frame of every recording), so the convention
approach would have been built on an empty field.

A false negative worth recording: measuring the two eyes with boxes at 0.42× the
face width gave **identical peaks, 0 units apart** — which looked like "the eyes
are coplanar". The eye separation is about 0.4× the face width, so the two boxes
overlapped by half and were measuring the same region. At 0.30× they separate.

## Glasses change the measurement enough to matter

Calibrating with glasses on and shooting without them is the same error as
calibrating in a different colour mode. The metal rims sit exactly at the eye
plane and are the highest-contrast edges on the face, so they dominate the
sharpness metric; without them the signal is eyelashes and iris.

Two-pass agreement across sweeps, same subject, same tool:

```
with glasses     55 … 224 units
without glasses   7 … 17 units
```

**An order of magnitude.** Calibrate in the state you shoot in.

## The operator is in front of the camera and cannot read the terminal

Every guidance message this tool printed — "move closer", "hold still", "go" —
was invisible to the person it was addressed to, because they were looking at
the lens. Three calibration rounds were wasted before this was noticed.

macOS `say` fixes it completely. For a solo-operated tool, **console output is
not a user interface**.

## Face width is unusable above about 20° of yaw; shoulder width is not

`data/t4` is the recording that made the subject say "側臉的抖動非常明顯"
(the jitter on turned faces is very obvious). It is not a regression — it is a
different pose. Yaw distribution across the material:

```
t3        yaw median  3.1°     3% above 20°     ← praised the day before
run1                  3.8°     0%
rectest              16.4°    30%
rectest2             27.2°    78%
t4                   24.5°    60%               ← "it jitters"
```

Frame-to-frame size noise, same recording, split by yaw:

```
              yaw ≤ 20°   yaw > 20°
face width       1.2%        2.4%
body width       0.2%        0.2%     ← shoulders do not narrow when you turn
```

Geometry amplifies size noise about ninefold, so 2.4% is several depths of
field. Skipping the face's **size** above 20° yaw (the face box is still used
for the focus point) and substituting body width × a learned ratio:

```
                  frames   >1 DoF   90% jump   travel   miss
t4       before     1151      130        156      182   0.33
         after      1221       17         32       49   0.09
rectest  before      986       41         73      106   0.31
         after      1094       37         61      100   0.24
rectest2 before     1301        5         22      115   0.12
         after      1342        7         17       45   0.05
t3       before     1611       16         35      117   0.20
         after      1647       18         35      117   0.20
run1     before      772        5         19       24   0.11
         after       772        5         19       24   0.11    ← identical
```

Frontal material is untouched because the threshold never fires. 30° was tried
and gave about half the benefit.

## Switching cues is a step, and the long-term ratio is what makes it one

Handing size estimation from face to body moves the target by the difference
between *this moment's* face/body ratio and the long-term average of it.
Measured at the switching frame:

```
              switches   |Δwant| at the switch   |Δwant| otherwise
rectest2          11              150                    1
t4                 4              283                    5
rectest            1             1033                    —
```

Six of rectest2's fourteen jumps beyond one depth of field happen exactly at a
switch.

The fix is bumpless transfer: at the instant of taking over, align to the ratio
**measured on the frames where both cues were visible**, then bleed that offset
back to the long-term mean exponentially. The step becomes a slow single-
direction drift, which is not hunting.

**Always using the recent ratio is much worse than always using the mean** —
that connects the reference cue's noise to the substitute cue on every frame,
and the moment you need the substitute is exactly when the reference is noisy:

```
t4, >1 DoF     long-term mean 18    recent median of 5: 47    of 3: 92
```

The bleed time has a genuine optimum near 5 s, in both directions:

```
rectest2, >1 DoF    0.5s 11    3s 7    5s 7    10s 8    30s 9    never 11
```

"Never return to the mean" is the anchor drift that killed the old `target.py`.

## Recording into a directory that already holds a recording destroyed one

`run.py --record data/t4` was pointed at an existing recording. `log.jsonl` was
truncated from 1269 frames to 31 and the first 29 JPEGs were overwritten. The
derived `cues.jsonl` survived, but every frame's timestamp and focus position
was gone — and t4 was the only material with substantial head turning.

Recorded material is a measurement result. `record.Writer` now refuses by
default (`overwrite=True` to insist).

Partial recovery is possible and worth knowing about: replay only needs each
frame's **time** plus the cues, because the lens position is simulated. JPEG
mtimes reconstruct the timing well enough — validated by rebuilding intact
material the same way and reproducing its A/B to within a frame or two:

```
rectest2   real log    5 / 16 / 8 / 9      rebuilt    5 / 13 / 7 / 10
```

## The continuous sweep pulls the peak toward the middle of its own range

A synthetic camera with a *known* true peak (`fakecam.py` — real Gaussian blur,
real JPEG encode, real half-scale decode, real Tenengrad operator; only the true
focus is stipulated) settles a question that had been marked "cause unknown" for
a long time. Real shooting could never answer it, because real shooting has no
ground truth — it only ever showed that the two methods disagreed by 250 units,
never which one was right.

```
true peak minus sweep centre     stepped error    continuous error    2-pass spread
              +800                    -17              -322               443
              +400                    -34               -47               193
                 0                      0                 0                25
              -400                    +34               +73               168
              -800                    +17              +233               636
```

Both are exact when the peak is dead centre. The continuous sweep's error is
about 30% of the displacement, always **toward the centre of the swept range**.
Since the sweep is centred on a geometry guess, and a geometry guess is routinely
700–900 units off, this is the whole of the observed 250-unit discrepancy.

The two-pass spread is a usable alarm: 25 units when the answer was right, 443
and 636 when it was off by 322 and 233.

## Sharpness factorises, and that is enough to skip the search

```
S(position) = S₀ × f(position − peak)
```

`S₀` is how much high-frequency content the scene has; `f` is the lens's defocus
shape. Three different random scenes, normalised, agreed to 0.2% at |Δ|≤400, 1.1%
at 800, 3.8% at 1600 — so `f` really is scene-independent, and taking logs makes
`S₀` an additive constant that vanishes when you subtract the mean.

So a handful of samples can be fitted against the shape to locate the peak
**without ever passing over it**. Two failed attempts on the way, both caught by
a unit test and invisible in any live test:

1. Inverting the ratio `R(Δ) = f(Δ)/f(Δ+step)` through a lookup table. `R` is not
   monotone — the invertible branch is only about `[−1.5·step, +0.5·step]`. Over
   a non-monotone table `np.interp` does not fail, it returns a plausible average.
   The claimed working range was three times the real one.
2. Rejecting `R ≈ 1` as "both samples equally blurred, no information". Exactly
   backwards: `R = 1` at `Δ = −step/2` means the peak is precisely midway between
   the samples, which is the most informative measurement available.

Both disappear with a weighted least-squares fit in log space over ≥3 points.
Three points rather than two is not optional — two points have a mirror solution
when the peak lies between them, and that is the common case near convergence.
Weighting by the measured sharpness is also not optional: blurred samples carry
almost no information about peak position *and* sit where the shape model is
least accurate, so one tail sample can carry the whole fit (measured: 945 units
of error, self-reported as a good fit).

Verified on the real camera, real bokeh, real noise, against a stepped scan whose
own two passes agreed to 3 units:

```
three-point fit    4768    15 samples    8.7 s
stepped scan       4797    31 samples   11.2 s
```

29 units apart — 0.2 of a depth of field.

The built-in shape (a Lorentzian, `1/(1+(Δ/w)²)`, chosen as a guess) turns out to
match this lens within about 10% over |Δ| ≤ 1200:

```
Δ        -1200  -900  -600  -300     0   +300  +600  +900  +1200
measured  .097  .161  .320  .846  .991  .692  .301  .168   .112
built-in  .106  .174  .321  .655 1.000  .655  .321  .174   .106
```

## The camera reports the commanded focus position, not where the lens is

Send a 2500-unit jump, which takes about 114 ms of travel, and log every frame:

```
  8ms/12183   54ms/12183   125ms/12183   164ms/12183
```

The target value appears in the very first frame after the command, and there is
not one intermediate value. **During travel, `pos` is the command, not the lens.**
It is only the true position once the lens has stopped — which is why stepped
scans have always worked and continuous ones have not.

This invalidates "use the camera's own reported positions rather than the
commanded trajectory, because those are measured rather than computed." Both are
the same number. The code and its docstring made that claim confidently.

## The image lag is about 140 ms, and the 0.32 s figure was an artifact

From the same step response: motor start-up is about 60 ms, and the image first
changes at 164–201 ms, so the image lag is **100–140 ms**. That agrees with the
`IMAGE_AGE_S = 0.135` that had been in `predict.py` all along and was suspected
of being wrong.

Solving for the lag by aligning the two passes of a bidirectional sweep gives a
different answer at every sweep rate:

```
3000 units/s → 0.24 s      6000 → 0.32 s      12000 → 0.40 s
```

Those are not three lags. The lag is 0.14 throughout; the excess is **how far the
command leads the lens**, which grows with rate and, divided by rate, disguises
itself as time. Any "measurement" of latency taken through a moving lens inherits
this, so it has to be measured from a step response instead.

Correcting the constant from 0.32 to 0.14, with nothing else changed:

```
                 before            after           reference (stepped scan)
position          9604              9675            9679  (2-pass spread 4)
time               6.6 s             4.7 s          11.1 s
```

79 units of error became 4.

## The through-focus curve's shape is subject-dependent, and no operator fixes it

`focus/estimate.py` rests on `S = S₀ × f(defocus)` — that the shape `f` belongs to
the lens and the scene only sets a scale. On synthetic scenes that held to 0.2%.
On real ones it does not: a Lorentzian fitted to a room at 3 m was within 10%,
and the same model was off by 6× on a bottle's fine print at 30 cm.

The MTF reading of this is that `f` is the through-focus MTF weighted by the
operator's passband *and the subject's spectrum*, so a broadband operator inherits
the subject's spectrum. Measured, two subjects, half-max width of the normalised
curve:

```
operator            bottle text    manga wall    width ratio    shape diff
band-pass                  1200          1400          1.17         0.225
band-pass top pct          1100          1400          1.27         0.257
grey variance               700          1400          2.00         0.408
Tenengrad variance          500           600          1.20         0.229
modified Laplacian          500           400          1.25         0.343
```

The prediction holds where it is strong: plain grey variance, the only genuinely
broadband operator here, is twice as subject-dependent as the rest.

It does not deliver the hoped-for win. Band-pass and Tenengrad are the same within
the measurement's resolution (the scan grid was 100 units, so each width carries
±100, and 1.17 vs 1.20 is not a difference), and Tenengrad's curve is 2.3×
narrower, which is worth more — a narrow curve gives more position per unit of
sharpness change. **No reason to switch operators.**

What follows is the design conclusion, not an operator choice: about 20% of width
variation between subjects survives whatever operator is used, so a universal
shape model cannot be accurate. `hunt.py` already measures the width from its own
bracket sweep on every run, which is the right answer — the shape is cheap to
measure and expensive to assume.

Two subjects only; a third with a different spectrum (foliage, skin, printed text
at a distance) would be worth adding before treating the 20% as a constant.

## Point autofocus: 11.2 s to 1.6 s, and what each step was worth

Measured against a peak located by parking the lens at 25-unit intervals and
reading the sharpness, which is the only ground truth available on real hardware.

```
                                              time     error      spread
stepped coarse + stepped fine (cdaf.py)      11.2 s     +42            —
non-stop coarse sweep + 4 stopped samples     3.2 s     ±40           77
local sweep first, full sweep only if needed  1.6 s     ±42           54
```

Repeatability over five consecutive runs: 10267 / 10248 / 10213 / 10231 / 10222
against a true peak of 10225, and the lens lands at 99% of peak sharpness.

The three things that bought the time, in order:

**Never stop to measure.** Each stop costs 60 ms of motor dead time plus 140 ms
of image lag plus margin — about 0.33 s for one sample. A sweep pays the lag once
and every frame in between is free: 25 samples in 0.9 s rather than 4 in 1.3 s.

**Sweep locally first.** Refocusing usually starts near the answer, and the coarse
sweep is nearly useless there: starting 130 units from the peak, *both* directions
were judged "wrong way", because from beside a peak the sharpness never rises by
the factor that counts as having climbed it. Seven thousand units of travel, and
the fine pass found it anyway.

**Two sweep rates, each for its own reason.** Coarse only has to bracket the peak
to ±500, so 430-unit spacing suffices and it can run at 12000 units/s. Fine has to
resolve a peak whose half-width is about 500 units, which needs five samples
across it, which is 100-unit spacing — and at 28 fps that caps the rate at 2800.
**The fine sweep's speed limit comes from the frame rate, not from latency.** That
was misdiagnosed for a long time, and effort went into shaving latency instead.

### What was tried and reverted

Starting the fine sweep from wherever the lens already is, instead of driving to
one end first, saves the 0.5 s positioning move. It also leaves one part of the
range covered in only one direction, so the mapping error there has nothing to
cancel against: scatter went from 54 units to 400, and runs began falling through
to the slow path. **Both passes must cover the same span.**

### Bugs found in this pass

- The coarse sweep's rate was raised from 6000 to 12000 while it kept using the
  lag measured at 6000. Every sample landed about 540 units off.
- The accept test asked "is the contrast large" rather than "is the peak inside
  the swept range". Contrast depends on how wide the sweep is relative to the
  peak, so identical scenes scored 23× / 6× / 7× and randomly took the 1.6 s or
  the 5 s path. Asking whether both edges fell below 60% of the peak is stable.
- A sweep leg of zero length when the lens started outside the window: crash.
- Repeated string-patching left four unused constants, an unused function and two
  unused imports — 36 lines that read as live code.

## Hill climbing loses to sweeping, and the reason is that the peak is flat

"Only ever move toward sharper, and reverse the moment it blurs" is the obvious
rule and it needs no position mapping at all — only whether the last frame is
better or worse, and both frames carry the same lag, so the lag cancels in the
comparison. Worth trying on that basis alone, since the mapping arithmetic caused
three separate bugs in one session.

Measured against a peak located by parking the lens:

```
reverse at 55% of the leg's best    7–9 s    error −261 / −551
reverse at 85%                      4–5 s    error +1666 / +327 / −978
staged sweep (coarse then fine)     1.6 s    error ±50
```

Deciding "it got blurrier" means comparing against a maximum you have already
driven past. A low threshold means every reversal travels a fixed extra distance
— 330 units at 55% — set by the curve's shape and therefore **not shrinking as
you slow down**, so the slow refinement passes are the expensive ones. A high
threshold puts the turn inside the frame-to-frame noise, because the top of the
curve is flat, and the reversals land in random places.

**The flat top is what makes focus forgiving and it is also what makes "have I
passed it yet" unanswerable locally.** Sweeping wins by not asking that question:
it collects the whole shape and fits it, so noise averages out instead of becoming
a decision. On a camera that measures at the sensor, each step is cheap enough
that hill climbing pays; at 28 fps with 0.35 s of loop delay it does not.

A related correction: "each refinement round costs 2 × lag, independent of speed"
is wrong. A round costs `2 × (distance to the threshold + rate × lag) / rate`, and
the first term is fixed by the curve, so halving the rate nearly doubles the time.

## The operator's peak is where a human puts focus, and the half-scale decode was costing accuracy

Two things had never been checked. Both were checked at once by asking the
operator to turn the focus ring by hand until the image looked right, reading the
resulting position, and only then scanning around it.

The subject was a bottle label; the measurement box sat on a single character,
and the human focused on that same character, so both references describe the
same plane.

```
human, by hand                    10222
Tenengrad peak, full-scale        10228   (+6)    half-width 375
Tenengrad peak, half-scale        10234   (+12)   half-width 500
```

**The metric agrees with the eye.** Every "hundreds of units of error" measured
before this was a fault in a method, not in what was being measured.

The half-scale decode in `sharpness.gray()` throws away exactly the finest detail,
which is exactly what distinguishes in-focus from nearly-in-focus. Its
justification — "the peak moved only 2 units" — was measured on a 280 px face box,
which still has 140 px after halving. A 73 px point-AF box does not have that
slack. Switching boxes below 160 px to full-scale decode, with nothing else
changed:

```
half-scale   10184 / 10269 / 10221              worst error 47   spread 85
full-scale   10215 / 10228 / 10196 / 10205      worst error 26   spread 32
```

Same 1.6 s. Worst error halved and the spread cut to a third.

## There is no way to ask "is this sharp?" — only "is this sharper than that?"

Sharpness factorises into `S = S₀ × f(defocus)`, and `S₀` — how much detail the
scene contains — is unknowable from the image. A low-contrast subject in perfect
focus can score below a high-contrast subject badly out of focus. So a single
frame cannot answer "am I in focus", and every method here is a way of asking the
comparative question efficiently.

Three candidates for an absolute measure were tested and none survived:

```
Tenengrad (ours)      no absolute scale by construction
two-band ratio        peak ratio 0.364 vs 1.065 on two boxes in the same frame
VNImageBlurScore      0.032–0.065 noise across the whole in-focus region, while
                      Tenengrad moved 0.021 → 0.109 → 0.004 over the same span;
                      and 0.5 means "in focus" on one box, "hopeless" on another
```

Apple's blur score is a photo-culling tool ("was this snapshot ruined"), not a
focus metric. Inference is 7.3 ms, which is affordable — it simply does not
resolve what we need.

**Edge width remains untested, not refuted.** Measuring the physical width of an
edge transition in pixels would be absolute — a focused edge is 1–2 px whatever
its contrast. The attempt here returned ~30 px inside a 73 px box, and ran
backwards on one of the two boxes, so the estimator was wrong; the idea was never
actually tested. Worth doing properly: fit the 10–90% rise distance across the
strongest edge, rather than the ad-hoc `Σ|∇| / (peak·√n)` used here.

The remaining routes to an absolute answer are a monocular depth model (metric
depth exists, but ±10–20% is roughly ten times coarser than the depth of field,
so it can replace the search stage and not the measurement stage) and a defocus
estimator trained on self-labelled data, which the rig can generate — drive to a
known offset from a known peak and save the patch.

### Why a human can answer the question and the pixels cannot

The operator, watching the same live view, can say "that's in focus" from a
single glance — no back-and-forth required. The reason is not a better metric.
It is that they know what the object *should* look like: that is printed text,
and printed text has crisp edges when it is sharp.

That knowledge is exactly the missing `S₀`. So the correct statement is not
"absolute sharpness is unknowable" but:

**Absolute sharpness cannot be recovered from the pixels alone, but it can be
recovered from knowing what the subject is.**

This reframes the learned-model route into a far more natural problem. Not "learn
to estimate defocus", which is a physical quantity the network must infer
indirectly, but "learn what this kind of thing looks like when it is sharp" —
text, skin, fabric, foliage each have their own signature. That is what the
operator is doing.

The face tracker already relies on the same principle from the other side: it
recovers distance from face *width*, which works only because the size of a human
face is known in advance. The same prior applied to sharpness rather than size
would remove the search entirely.

### Blur radius in pixels is the absolute scale, and it needs no model

The re-blur estimator (Zhuo & Sim): blur the image again by a known σr and compare
gradient magnitudes on the strongest edges.

```
R = |∇I| / |∇(I ⊛ G_σr)| = √((σ² + σr²) / σ²)     ⇒     σ = σr / √(R² − 1)
```

Numerator and denominator are both proportional to edge contrast, so it cancels —
which is exactly the property every other candidate lacked. Measured on two
subjects, each at its own focus:

```
                     at focus     ±400        ±800
bottle fine print      0.54    1.04 / 1.25  1.34 / 1.30
bottle edge            0.47    0.76 / 0.83  1.49 / 1.31
```

**0.54 against 0.47 — 15% apart**, where the same two boxes gave 5× for Tenengrad
and 2.9× for the two-band ratio. The premise behind wanting a trained model holds,
and fifteen lines of code deliver it; no model, no training, no conversion.

Two limits:

- **It only works near focus.** Beyond about ±800 units σ saturates around 1.3–1.6,
  because the re-blur ratio approaches 1 once the image is already smooth. It
  cannot drive a search.
- **Small dynamic range**: 0.54 → 1.4 is 2.6×, where Tenengrad moves 100× over the
  same span. σ is the worse discriminator and the better absolute scale.

So the two are complementary, and the division of labour is clear: search and
refine with Tenengrad, then ask σ whether the result counts as focused. That also
supplies the stopping condition the searches never had — `σ < 0.6` and you are
done, with no extra pass needed to confirm.

Two boxes on one object is not a cross-subject test. Skin, fabric and foliage
have very different spectra and should be measured before this is treated as
settled.

#### Correction: two boxes on one bottle was not a cross-subject test

The 15% agreement above came from two boxes on the same object. Repeating with
nine boxes spread across the frame — five distinct focus positions, so five
genuinely different depths and textures — gives a weaker result. Each box at its
*own* focus:

```
box (frame fraction)   own focus    σ there   Tenengrad   contrast
0.20,0.28                 4731        0.45      0.0445        570
0.50,0.28                10206        0.61      0.0601        539
0.80,0.28                 6416        0.78      0.0074         75
0.20,0.50                 4731        0.61      0.0151        126
0.50,0.50                10206        0.53      0.1084       1160
0.80,0.50                 7258        0.97      0.0021         21
0.20,0.72                 7258        0.48      0.0043         47
0.50,0.72                10206        0.49      0.0378        161
0.80,0.72                 5574        0.66      0.0546        199

σ spans 0.45–0.97 — a factor of 2.16, not 1.15
```

Tenengrad over the same nine is 0.0021 to 0.1084, a factor of 52. So σ is about
24× more scene-independent, and still **not an absolute threshold**: telling
"focused" from "slightly off" needs finer resolution than a factor of two.

Worse, the earlier scan shows the bottle-edge box reading σ = 0.50 at 300 units
off its own peak against 0.47 at the peak. For that subject the measure does not
discriminate at all over the range that matters.

The two largest σ values belong to the two lowest-contrast boxes (spans 21 and
75), so part of the spread is the estimator degrading where there is little
texture. Restricted to the six boxes with contrast ≥ 100 the spread is 0.45–0.66,
a factor of 1.47 — but requiring adequate texture is exactly the scene dependence
the measure was supposed to remove.

**Verdict: the best absolute-ish measure found, and still not good enough to
answer "am I in focus" on its own.** The honest position remains that comparison
works and absolute judgement does not.

## The depth model runs here, and the data we have cannot test it

`apple/coreml-depth-anything-v2-small` (48 MB) loads through CoreML with no
PyTorch and no conversion, and takes **87 ms** per frame — affordable for a
one-shot focus decision, not for every frame.

Output is a 518×392 depth map in **float16**, values 0.107–1.000. (Reading it as
float32 gives 0.000–0.008 with NaNs and looks like a broken model rather than a
broken reader.)

Tested against `data/rectest`, where each of twelve boxes has its own focus
position measured from the recording itself:

```
box            measured focus    model depth
0.40,0.50            6217           0.299
0.60,0.25            6352           0.198
0.85,0.75            6352           0.353   ← same focus, depth differs by 0.155
0.15,0.25            6399           0.694
0.15,0.50            6399           0.617
0.15,0.75            6399           0.663
0.40,0.25            7176           0.272
0.60,0.50            7894           0.271   ← focus differs by 1700, depth equal

correlation −0.404
```

**This is not evidence against the model.** The whole scene spans 1677 units of
focus — 4.5 depths of field. `data/rectest` is a room where everything is at
roughly one distance, so there is nothing for a depth estimator to order.

Testing it properly needs a recording with objects at genuinely different
distances — something near and something far in the same frame, focus positions
thousands of units apart. None of the existing recordings has that.
