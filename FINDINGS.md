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

**Writing focus withholds about seven frames.** Frame capture spacing jumps from
39 ms to 235–239 ms whenever focus is being driven. It is not congestion:

| Command rate | Stalls/s | Blackout |
|---|---|---|
| 0/s | 0.00 | 0% |
| 2/s | 0.44 | 10.4% |
| 5/s | 0.56 | 33.2% |
| 30/s | 0.28 | 7.6% |

Sparse writing is no better — slightly worse. A single write takes 28.6 ms, and
the queue already coalesces superseded positions.

In the shorter runs (8 s) the largest gap landed on 235–239 ms under every
condition, and one frame is 33.4 ms: 7.04 of them. Congestion varies with load;
that did not. **But longer runs (18 s) produced gaps of 437, 638, 839 and 1243
ms**, so the honest statement is that stalls come in units of roughly seven
frames, not that they are always seven. An earlier version of this section
claimed a fixed seven; that was generalising from the short runs.

**Whether the frames are delayed or dropped is not established.** Frame *rate*
fell only 4% (30.2 → 29.1/s) while gaps accounted for far more than 4% of the
time, which implies the missing frames arrive later in a burst — but the direct
check (are the sequence numbers contiguous across a stall?) timed out and was
never repeated. It matters: if they are merely late, the subject's trajectory
during the blackout is recoverable from the burst, and the tracker currently
throws it away by keeping only the newest frame.

Either way the cost is a ~230 ms hole in the feedback — at 500 units/s of subject
motion, 115 units unobserved, more than a depth of field.
**Focus control switches off its own feedback.** Nothing on our side changes it;
what changes is whether the consumer drops stale frames or queues them.

---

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

## Not yet measured

- Low-contrast subjects have a shallower slope, so the required move grows.
  The controller has to measure its own confidence at runtime rather than
  trusting a table.
- Only one lens, one aperture, one distance. The numbers will move; the shape
  of the argument should not.
- Live view occasionally returns a frame captured mid-exposure-change
  (brightness 75 where its neighbours are 125). Those must be rejected, or they
  read as an enormous focus change.
