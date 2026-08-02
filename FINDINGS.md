# What the lens will and will not tell us

Measured on a Sigma fp with the 45mm F2.8 DG DN at f/2.0, through the bridge's
live view (JPEG, 1620×911, ~24 fps). Focus range on this lens: 5974–11116.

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

## Not yet measured

- Everything above is a **static** target. A moving subject changes the image
  between the two frames of a wobble, which is the confound that matters most.
- Low-contrast subjects have a shallower slope, so the required move grows.
  The controller has to measure its own confidence at runtime rather than
  trusting a table.
- Only one lens, one aperture, one distance. The numbers will move; the shape
  of the argument should not.
- Live view occasionally returns a frame captured mid-exposure-change
  (brightness 75 where its neighbours are 125). Those must be rejected, or they
  read as an enormous focus change.
