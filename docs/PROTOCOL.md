# The Sigma fp over USB PTP

**The protocol is Sigma's. The measuring is ours.** Everything here was checked
against a real fp; where the SDK and the camera disagree, the camera wins.

Not in the SDK, worked out from behaviour: the `+100` relationship that names
the movie tags, `0x902C`, the single-slot movie download, where the AF point may
go, the fp's colour mode table.

*(The HTTP API this project puts in front of it is [a separate thing](API.md).)*

```
     your code
         │
    sigma-ptpy ──── patched, see GOTCHAS
         │
       ptpy
         │
       pyusb ──── libusb
         │
     ┌───┴────┐
     │Sigma fp│  vendor opcodes 0x90xx
     └────────┘
```

- [Getting on the bus](#getting-on-the-bus)
- [The session](#the-session)
- [How data is encoded](#how-data-is-encoded)
- [Opcodes](#opcodes)
- [Settings: the data groups](#settings-the-data-groups)
- [What the camera says it can do](#what-the-camera-says-it-can-do)
- [Focus](#focus)
- [Live view](#live-view)
- [Stills](#stills)
- [Movies](#movies)
- [The image database](#the-image-database)
- [What is not reachable](#what-is-not-reachable)

---

## Getting on the bus

Standard USB PTP device, vendor `0x1003`. Any PTP library gets you a session;
everything interesting is a vendor opcode in `0x90xx`.

[sigma-ptpy](https://github.com/makanikai/sigma-ptpy) models the SDK closely but
was written for the SD Quattro — several of its tables are wrong for the fp
([which ones](GOTCHAS.md#3-sigma-ptpy-is-for-a-different-camera)).

On macOS you are [competing for the device](GOTCHAS.md#1-macos-takes-the-camera-first).

---

## The session

```
                    ConfigApi 0x9035
   body controls  ─────────────────────►  body controls DEAD
   work                                   vendor opcodes work
   vendor opcodes                         settings were RESET
   return nothing
                    CloseApplication 0x902F
                  ◄─────────────────────
```

`ConfigApi` is not optional, and it costs two things:

| | |
|---|---|
| Every control on the body goes dead | dial, buttons, touchscreen — until `CloseApplication` |
| Settings are reset | whatever the operator set before you connected is gone |

To hand the camera back and take it again without destroying their setup, read
the settings before closing and write them back after re-opening.

---

## How data is encoded

**There are two encodings, and which one you get depends on the operation.**
Assuming one shape for everything is the first thing that will break your
implementation.

| Encoding | Used by |
|---|---|
| Bitmask struct | DataGroup 1, 2, 3, 4, 5 |
| IFD | ApiConfig, DataGroupFocus, DataGroupMovie, CanSetInfo5 |

### Bitmask struct — DataGroup 1 to 5

```
offset  size  field
0       1     header        on reads: byte count of the two rows below
                            on writes: 0 is accepted
1       2     FieldPresent  bitmask — see below
3       ...   the present fields, in the schema's fixed order
last    1     parity        sum of every preceding byte, mod 256
```

`FieldPresent` says which fields follow. **The fields are not tagged** — they
appear in a fixed order and you work out which is which by walking the bitmask.
Set a bit to include that field in a write; leave it clear and the camera keeps
its current value.

**The first byte of the mask carries fields 1–8, the second carries 9–16, least
significant bit first.** Equivalently: a little-endian uint16 where bit *n* is
the *n*-th field of the schema.

An earlier version of this section called the mask **big-endian**. It is not, and
a read settles it: a payload whose mask is `ff 7f` decodes to exactly fifteen
fields. Little-endian makes that bits 0–14, contiguous, which is what "the camera
sent everything it has" looks like. Big-endian would make it bits 0–6 and 8–15 —
a hole at bit 7, claiming the eighth field is absent while a sixteenth field that
does not exist is present.

Verified encodings, one field at a time and then together:

```
ISOAuto  only    00  08 00  00      00
ISOSpeed only    00  10 00  28      00
both             00  18 00  00 28   00
                 ↑   ↑      ↑       ↑
            header  mask   values  one parity, always last
```

The masks OR together and the values queue up behind them in bit order. There is
only ever **one** parity byte, so two payloads do not concatenate — reading the
tails as separate units is the mistake this example exists to prevent.

Parity is a plain checksum: every byte before it, summed, mod 256. Two reads
confirm it (`0xaf`, `0xe9`). Writes from sigma-ptpy send `0x00` instead and the
camera accepts them, so it is only load-bearing in the read direction.

### IFD — everything else

The same shape as a TIFF directory, little-endian throughout.

```
offset  size  field
0       4     DataLength     total bytes of the payload
4       4     DirectoryCount number of entries
8       12×N  entries
```

Each entry:

```
offset  size  field
0       2     Tag
2       2     Type      1=UInt8 2=Int8 3=UInt16 4=Int16 5=UInt32
                        6=Int32 7=String 8=Rational 9=Any8 ...
4       4     Count
8       4     Value, or an offset into the payload when the value
              does not fit in four bytes
```

Focus geometry lives here, and the range is the part that matters most:

| Tag | Holds | On this body |
|---|---|---|
| 658 | **focus position range** | 45mm `5974–11116`, 28mm `3168–14296` |
| 612 | canvas | `682 × 1024` |
| 613 | where the box may land | `y 85–597 · x 96–928` |
| 614 / 615 | how many box sizes, and their dimensions | `3` → `128 · 64 · 32` |
| 616 | movement step | `32 × 16` under OnePointSelection |

The range is per lens and the two measured bodies do not even share a domain, so
any hardcoded position constant breaks on a lens change. The bridge re-reads it
on connect, on regaining control, and whenever the once-a-second focal-length
poll notices a different lens.

Box sizes and step follow the **focus area**, not the lens: OnePointSelection
declares three sizes with a 32×16 step, MultiAutoFocusPoints declares four much
larger ones with a step of 0 and pins the coordinate to the centre — writing
`[200, 300]` there reads back `[340, 512]`. Reading sizes while in multi-point
and drawing them is how a focus marker ends up covering half the frame.

One reading of the step came back `64 × 112`, under a focus area that was not
checked first, and nine subsequent reads were all `32 × 16`. Recorded because it
happened, not because it is a rule.

**Tags in the SDK documentation are decimal, not hexadecimal.** This costs an
afternoon if you assume otherwise: every tag you look up lands on a plausible
but wrong field, and the camera answers plausibly to all of them.

`ifd.py` in this repo parses and builds these. It exists because sigma-ptpy's
own parser raises `IndexError` on this body's `CanSetInfo5` payload, and losing
the whole structure to one bad entry is not acceptable when the rest is
correct.

---

## Opcodes

Confirmed against the fp. Names are sigma-ptpy's.

| Op | Name | Notes |
|---|---|---|
| `0x9012` | GetCamDataGroup1 | exposure |
| `0x9013` | GetCamDataGroup2 | mode, quality, WB |
| `0x9014` | GetCamDataGroup3 | colour, destination |
| `0x9015` | GetCamCaptStatus | poll after a shot |
| `0x9016` | SetCamDataGroup1 | |
| `0x9017` | SetCamDataGroup2 | |
| `0x9018` | SetCamDataGroup3 | |
| `0x9019` | SetCamClockAdj | |
| `0x901B` | SnapCommand | shutter / AF drive |
| `0x901C` | ClearImageDBSingle | release one database entry |
| `0x9022` | GetBigPartialPictFile | pull a still |
| `0x9023` / `0x9024` | Get/SetCamDataGroup4 | corrections, stabilisation |
| `0x9027` / `0x9028` | Get/SetCamDataGroup5 | colour temp, aspect, interval |
| `0x9029` | GetLastCommandData | |
| `0x902A` | FreeArrayMemory | |
| `0x902B` | GetViewFrame | live view JPEG |
| `0x902C` | — | undocumented; see below |
| `0x902D` | GetPictFileInfo2 | describes the pending stills |
| `0x902F` | CloseApplication | |
| `0x9030` | GetCamCanSetInfo5 | what is settable right now |
| `0x9031` / `0x9032` | Get/SetCamDataGroupFocus | |
| `0x9033` / `0x9034` | Get/SetCamDataGroupMovie | |
| `0x9035` | ConfigApi | |
| `0x9036` | GetMovieFileInfo | |
| `0x9037` | GetPartialMovieFile | **only serves index 0** |

### Superseded: the camera carries its own command table

Everything above was inferred from behaviour, with sigma-ptpy's names. The
firmware carries the real thing — **71 commands, opcode, handler and the
camera's own name for each**, and it includes a whole family sigma-ptpy has
never heard of.

The table is in the data segment (`seg1`, base `0xC2EF6E00`) starting at
`0xC2F22F2C`, 16 bytes per record:

```
u32  opcode
ptr  handler
ptr  name        → an ASCII string in seg0
ptr  aux         → shared per family; the GIMBAL entries all point at 0xC04EF528
```

**Finding it does not need Ghidra.** The name strings have no pointers into them
from the code segment and no `movw`/`movt` pair builds their addresses — which is
why an xref hunt comes up empty. The pointers live in the *data* segment, so a
plain byte search for a known string address finds the table immediately.

What this settles about the scan of `0x9010`–`0x9042`:

| was recorded as | actually |
|---|---|
| `0x902C` "undocumented; a change notification" | `GetCamStatus2` — the guess was right |
| `0x9039` "a small flag whose meaning is unknown" | `GetCamOpPermission` |
| `0x9010` / `0x9011` / `0x901A` "payload with no structure" | `GetCamConfig` / `GetCamStatus` / `GetCamCanSetInfo` |
| `0x902E` "always empty" | `GetCamCanSetInfo4` |
| `0x901D` "USBTimeoutError, camera dropped off, power cycle only" | **`ClearImageDBAll`** — a write, and a destructive one |
| `0x9038` same | `SetCamDataGroupGPS` — also a write |
| `0x901E`, `0x901F`, `0x903B`–`0x9042` "no data phase" | **not in the table.** They do not exist. |

### The GIMBAL family

Sixteen commands in `0x94xx`, absent from sigma-ptpy. This is the second focus
entry point, and the reason any of this matters.

| Op | Name | Handler |
|---|---|---|
| `0x9401` | `GIMBAL_OpenApplication` | `0xC04EECC8` |
| `0x9402` | `GIMBAL_CloseApplication` | `0xC04EEE50` |
| `0x9403` | `GIMBAL_GetCamState` | `0xC04EEEF8` |
| `0x9404` | `GIMBAL_SetCamFocusAllowance` | `0xC04EEFB0` |
| `0x9405` | `GIMBAL_GetFocusPosition` | `0xC04EEF50` |
| `0x9411` | `GIMBAL_ExecRelativeFocusDriving` | `0xC04EF000` |
| `0x9412` | `GIMBAL_ExecAbsoluteFocusDriving` | `0xC04EF1F8` |
| `0x9413` / `0x9414` | `GIMBAL_Start/StopAutoFocus` | `0xC04EF298` / `0xC04EF2C0` |
| `0x9421` / `0x9422` | `GIMBAL_Start/StopStillCapture` | `0xC04EF2E8` / `0xC04EF340` |
| `0x9423` / `0x9424` | `GIMBAL_Start/StopMovieRecording` | `0xC04EF390` / `0xC04EF3B8` |
| `0x9431` | `GIMBAL_ShiftParameter` | `0xC04EF478` |
| `0x9432` | `GIMBAL_GetParameter` | `0xC04EF560` |
| `0x9433` | `GIMBAL_SetGpsParam` | `0xC04EF6D8` |

Everything below is tagged: **[M]** measured on the body, **[D]** read out of the
firmware, **[?]** inferred and *not* verified. The tags are not decoration — one
claim in the first draft of this section was an untagged inference, and it was
wrong (see [Corrected](#corrected-the-gimbal-session-locks-the-body-too)).

Measurements are from **fp firmware 5.02, 45mm-equivalent 28mm lens, 2026-08-13**,
focus range `3168–14296`.

#### The gate

**[D]** Both focus drives share one entry check (`aux 0xC04EF528`):

```
mgr[0x728] == 3          else 0x2003   session not open
state[0x220] != 1        else AF status  (==1 permitted when AF is idle)
mode == 2 (LiveView)     else 0x200F
capture-state != 2       else 0x200F
param[0x10] != 1         else 0x200F
→ drive
```

Against `0x9032`'s `state[0x220] == 0`, that is the whole opportunity.

#### Parameters

| | |
|---|---|
| `0x9411` Parameter1 | **[D]** the bits of an IEEE-754 float32. `pulses = (f × config[3]) / 20`, clamped to the lens limits. Parameter2 must be 0. |
| `0x9411` scale | **[M]** `pulses = f × 30` — `f=100 → +3000`, `f=-100 → −2981`, `f=50 → +1500`. So `config[3]` is 600 on this lens. |
| `0x9412` Parameter1 | **[D]** a plain integer position, not a float. |
| `0x9412` accuracy | **[M]** exact, and **the same coordinate space as `0x9032`**: asked 4000/12000/8000/6000/11000/8183, read back 4000/11999/8000/6000/10999/8184. Parameter2 may be omitted. |

Sending an integer where `0x9411` wants the float does not fail — `1` reads as
`1.4e-45`, a drive of about zero, indistinguishable from the gate refusing.
`ptp_probe.f32_bits()` exists for this.

#### Data phases — get this wrong and the camera drops off the bus

**[M]** Only `0x9401` has one. Everything else in the family is no-data and
returns its values **in the response parameters**, which is why data-in probing
reports them as empty:

| | |
|---|---|
| `0x9401` | data-in — must go through `/api/probe/ptp` |
| all other `0x94xx` | no-data — must go through `/api/probe/send` |

The asymmetry matters. Probing a no-data command with data-in raises a clean
`AttributeError` and the camera is unharmed. Sending a command that *has* a data
phase down the no-data path makes the camera wait for a phase that never comes:
`USBTimeoutError`, device off the bus, bridge restart. That is how
`SigmaCloseApplication` — data-out, ten bytes of payload — took the camera down
here. **Probe unknown commands data-in first.** `ptp_probe.send_raw()` now
refuses the known data-phase commands outright.

#### The session

**[M]** `0x9401` returns a 79-byte IFD:

```
tag 1  String   "SIGMA fp"     model
tag 2  String   "91411817"     body serial
tag 3  String   "V91"
tag 4  Float32  1.07           gimbal protocol version
```

`ConfigApi` (`0x9035`) answers with the same shape and the same three identity
fields, but carries **tag 5 = 1.24** instead. Two parallel "open" commands, each
reporting its own protocol version.

**[M]** `GIMBAL_GetCamState` (`0x9403`) reads **1** idle, **2** recording,
**3** just after a take ends. It stayed at 3 rather than returning to 1.

**[?]** Whether that value *is* `state[0x220]`. It matches the prediction (the
gate needs `!= 1`, and recording reads 2), but nothing measured here ties the two
together.

Order: `0x9401` → `0x9404` → `0x9411`/`0x9412` → `0x9402`. Response codes as the
firmware uses them: `0x2001` OK, `0x2003` session not open or wrong state,
`0x200F` gate refused, `0x2019` failed. **[M]** `0x2003` and `0x200F` come back
from ptpy as the *names* `SessionNotOpen` and `AccessDenied`, not as numbers.

### API mode and the GIMBAL session are mutually exclusive

**[M]** With `ConfigApi`'s API mode active, **all sixteen GIMBAL commands return
`0x2003`** — including `GIMBAL_OpenApplication` itself. After
`CloseApplication`, `0x9401` succeeds immediately.

**[M]** The reverse is not symmetrical. `ConfigApi` sent while a GIMBAL session
is open **is accepted and returns its 79 bytes — but does not take effect**: the
whole `0x90xx` family still answers with 0 bytes. Closing the GIMBAL session does
not retroactively enable it either; `ConfigApi` has to be sent again afterwards.

**[M]** Outside API mode the `0x90xx` family is answered but empty — live view,
focus group, exposure, capabilities and movie group all return **0 bytes**. Not
an error. Just nothing.

So a GIMBAL session gives you focus, AF, shutter and recording, and costs you
live view, every setting read and write, focus mode, focus area, face/eye
detection and image transfer.

#### Corrected: the GIMBAL session locks the body too

**[M]** Opening a GIMBAL session locks the physical controls, exactly as API mode
does. Closing it releases them.

An earlier draft of this section said body controls stayed live under GIMBAL —
reasoning from `leave_api_mode` restoring them, which is true of *plain* non-API
mode and does not survive a second application taking the camera. It was never
tested and it was wrong. Both sessions are an external application claiming the
body; neither leaves the operator their buttons.

#### Switching costs about three quarters of a second

**[M]** Verified step by step — each transition confirmed to have actually taken
effect before timing the next:

| | |
|---|---|
| `CloseApplication` (+ bridge bookkeeping) | 183 ms |
| `0x9401 GIMBAL_OpenApplication` | 104 ms |
| `GIMBAL_CloseApplication` | 118 ms |
| `ConfigApi` | 351 ms |
| **round trip** | **≈ 750 ms** |
| for scale: one cheap PTP read | 3.5 ms |
| for scale: one live view frame | 29.7 ms |

**This kills interleaving.** Alternating "grab a frame in API mode, drive focus
in GIMBAL mode" inside a take would cost 22 dropped frames per switch.

> Two earlier attempts at this number were invalid and are recorded so nobody
> repeats them. The first sent `CloseApplication` instead of
> `SigmaCloseApplication`; the name check rejected it before the USB, so nothing
> switched and the measured 4–5 ms was pure HTTP overhead — the errors were
> invisible because the timing harness discarded them. The second let the
> bridge's own bookkeeping fall out of sync with the camera, so `/api/release`
> took a no-op fast path and reported success without closing anything. **Verify
> that a transition happened before timing it.**

#### Known bad: `GIMBAL_GetParameter` (`0x9432`)

**[M]** Repeated calls desynchronise the PTP transaction — responses start
arriving one behind their requests, surfacing as alternating
`AttributeError: ResponseCode`. It resynchronised on its own here, but this is
the state that precedes the camera dropping off the bus. Leave it alone until
someone reads the handler.

**[?]** `0x9431 ShiftParameter` and `0x9433 SetGpsParam` are unprobed.
`ShiftParameter` changes something, and `SetGpsParam` is probably data-out —
which is the shape that kills the camera when probed wrong.

### What a GIMBAL session can actually do

**[M]** All of it on the body, in one session:

| | |
|---|---|
| `0x9412` absolute focus | exact, `0x9032`'s coordinate space |
| `0x9411` relative focus | `f × 30` pulses |
| `0x9413` autofocus | the camera really focuses — `8000 → 7187` |
| `0x9414` stop AF | OK |
| `0x9423` / `0x9424` recording | OK, **and a real clip lands on the card** |
| `0x9421` / `0x9422` stills | OK; `Start` answers `[1]` |
| `0x9403` / `0x9405` | state and focus position |
| `0x9404` focus allowance | OK with Parameter1 = 1 |

**[M] Focus drives during an actual take.** Started with `0x9423`, drove
`f32=-100` while `GetCamState` read 2, position went `10513 → 7532`, and the
resulting clip was confirmed present on the card. This is the thing `0x9032`
cannot do.

**[M]** It also drives at state 3 — after the take has stopped — which is exactly
where the `0x9032` path stays dead until release + acquire.

#### The whole camera layer is seven commands

**[M]** Nothing from the `0x90xx` family is needed. No `ConfigApi`, no
`CloseApplication`. Measured end to end through ImageCaptureCore, as an ordinary
user with no `sudo`:

```
0x9401  GIMBAL_OpenApplication        0x2001, 79 bytes    107 ms
0x9404  GIMBAL_SetCamFocusAllowance   Parameter1 = 1        6 ms
0x9412  ExecAbsoluteFocusDriving      Parameter1 = target   0.9 ms
0x9405  GIMBAL_GetFocusPosition       → response params     0.9 ms
0x9402  GIMBAL_CloseApplication                           103 ms
```

Opening and closing cost about 100 ms each and happen once per take. Everything
inside the loop is under a millisecond: a drive plus a read-back is **0.79 ms
median** over 17,481 rounds. At 60 Hz that is a twentieth of the frame budget, so
the transport is nowhere near being the limit.

`0x9401` is the only one with a data phase; the rest are no-data and return their
values in the **response parameters**. Probing them data-in reports them as empty,
which is what made them look broken at first.

#### Corrected: the drive is refused, not swallowed

This is the difference that decides how a focus loop is written.

`0x9032` **silently drops** commands while the motor is moving — acknowledged,
gone, indistinguishable from a command that landed. The whole retry-and-resend
machinery in `_drive_focus` exists because of that.

**[M] `0x9412` refuses them, out loud.** 17,481 drives at roughly 1,100 per second
against a moving motor: **98 accepted, 17,383 answered `0x200F`**, zero silent
losses. The camera tells you every time.

So the loop does not have to guess when the motor is free — it sends, reads the
code, and knows. Two consequences worth writing down:

- The **retarget rate is bounded by how long a move takes, not by how fast you can
  send.** About six accepted drives per second in that run. Sending faster buys
  nothing; a tracker that recomputes per frame will have most of its commands
  refused, and that is normal rather than a fault.
- Slow tracking follows well: a triangle sweep across 6,000 units at 4 s per cycle
  held a median error of 470 units.

> **[M] One response code is not survivable on macOS.** `0x200F` is harmless —
> 17,383 of them, zero transport errors. `0x2003` takes the ImageCaptureCore
> device away entirely, because that code means *your PTP session is gone* in
> standard PTP and Sigma has overloaded it for *the GIMBAL session is not open*.
> Track the session state and never send a command that can answer `0x2003`:
> nothing before `0x9401` succeeds, and never `0x9401` twice.
> [Trap 11](GOTCHAS.md#11-imagecapturecore-dies-on-0x2003-and-only-on-0x2003).

**[?]** Whether switching modes mid-take interrupts recording. Never measured,
and at 750 ms per switch there is no design that wants to.

**[?]** Whether `ConfigApi` after a `CloseApplication` resets settings. The SDK
says `ConfigApi` resets to defaults; this project measured that a *second*
`ConfigApi` inside one session resets nothing, but a switch cycle opens a **new**
API session, so that measurement does not cover it.

### The trade-off this leaves

Not a bug, and not something to route around — it is how the camera is built:

| | live view + settings | focus during recording | body controls |
|---|---|---|---|
| API mode (`ConfigApi`) | yes | **no** | locked |
| GIMBAL session (`0x9401`) | **no** | yes | locked |
| neither | no | no | yes |

Autofocus tracking needs live view as its sensor input, so it lives in the first
row. Manual focus pulls during a take live in the second. **There is no row with
both.**

### "API mode" is one mode among several

Worth saying plainly, because everything else in this document is written from
inside one of them and it is easy to mistake it for *the* way to talk to the
camera. It is not. It is the one that happened to be documented.

**[D]** The command table has a visible shape: an *open* command, a *close*
command, and a block of opcodes that only answer in between.

| Opens | Closes | The block | What it is |
|---|---|---|---|
| `ConfigAPI` `0x9035` | `CloseApplication` `0x902F` | `0x9010`–`0x903A` | the tethering API — all of this document |
| `ConfigAdjustment` `0x9101` | `CloseAdjustment` `0x9102` | `0x9103`–`0x910A` | service / calibration |
| `GIMBAL_OpenApplication` `0x9401` | `GIMBAL_CloseApplication` `0x9402` | `0x9403`–`0x9433` | [gimbals and follow focus](#the-gimbal-family) |

**[M]** Two of these are mutually exclusive, measured. **[?]** Whether the third
is exclusive with the other two has not been tested, but the symmetry of the
naming makes it the obvious guess.

The service block is not a mystery either — the names say what it is:
`LoadAdjustmentData` / `SaveAdjustmentData` (`0x9103` / `0x9104`),
`ResetCommand` (`0x9105`), `CaptureRAWImage` / `TransferRAWImage`
(`0x9106` / `0x9107`), `GetCamAdjustmentStatus` / `SetCamAdjustmentStatus`
(`0x9108` / `0x9109`), `SwitchSpecialMode` (`0x910A`).

> ### Do not probe the adjustment block
>
> This is the only warning in this document that is about damage rather than
> inconvenience. Everything else here recovers with a power cycle.
>
> `SaveAdjustmentData` and `SetCamAdjustmentStatus` **write**, and what they
> write is almost certainly the per-body factory calibration. `ResetCommand`
> speaks for itself. There is no reason to believe any of it is reversible from
> the host, and no way to know what a wrong parameter does until it has done it.
>
> `POST /api/probe/ptp` and `POST /api/probe/send` will send these — the guards
> in `ptp_probe.py` are about data phases, not about consequences. The
> `0x9101`–`0x910A` range is off limits unless you can restore a body you have
> bricked.

There is a fourth group with no open/close of its own: `XCSetLong` `0x9201`,
`XCGetLong` `0x9202`, `XCSetVar` `0x9203`, `XCGetVar` `0x9204`, `XCExecute`
`0x9205`. **[?]** Named like a scripting or debug console — set a variable,
read a variable, execute — but nothing has been sent to them and the guess rests
entirely on four identifiers.

And two commands sit outside every block: `GetCamOpPermission` `0x9039` and
`SetCamOpPermission` `0x903A`. **[?]** A permission gate of some kind, plausibly
the thing that decides which of these modes a given host is allowed to open.
`0x9039` answers with a one-byte flag whose meaning is still unknown.

**What this means for anyone reading this document as a specification:** it
describes one mode of one camera. The focus problem that drove most of this work
turned out to be unsolvable inside that mode and trivial in another one. That is
worth remembering before concluding that the fp cannot do something.

**`0x902C` is a change notification.** It is not in the SDK. It returns an IFD
whose tag 4 is a list of opcodes, and that list changes as you operate the
camera — it is the camera telling you which groups have new data. Useful if you
want to avoid polling everything.

The gaps (`0x9010`, `0x9011`, `0x901A`, `0x901D`–`0x9021`, `0x9025`, `0x9026`,
`0x902E`, `0x9038`–`0x9042`) were scanned on this body. Three answer:
`0x9010`, `0x9011`, `0x901A` return payloads with no discernible structure;
`0x902E` always returns empty; `0x9039` returns a small flag whose meaning is
unknown. The rest are silent or drop the device off the bus.

---

## Settings: the data groups

Settings live in six groups. **One write touches one group**, so batching
changes means sorting them by group first.

Groups 1 to 5 use the bitmask struct; Movie uses an IFD. The bit values below
are the `FieldPresent` mask — set the bit and the field is included.

### DataGroup1 — `0x9012` / `0x9016`

| Bit | Field | Type |
|---|---|---|
| `0x8000` | ABSetting | enum |
| `0x4000` | ABValue | uint8 |
| `0x2000` | ExpComp | uint8, APEX |
| `0x1000` | ISOSpeed | uint8, APEX |
| `0x0800` | ISOAuto | enum |
| `0x0400` | ProgramShift | enum |
| `0x0200` | Aperture | uint8, APEX |
| `0x0100` | ShutterSpeed | uint8, APEX |
| `0x0040` | ExpCompExcludeAB | uint8 |
| `0x0020` | ABShotRemainNumber | uint8 |
| `0x0010` | BatteryState | uint8, read-only |
| `0x0008` | CurrentLensFocalLength | fixed-point uint16, read-only |
| `0x0004` | MediaStatus | uint8, read-only |
| `0x0002` | MediaFreeSpace | uint16, read-only |
| `0x0001` | FrameBufferState | uint8, read-only |

### DataGroup2 — `0x9013` / `0x9017`

| Bit | Field | Type |
|---|---|---|
| `0x0800` | AEMeteringMode | enum |
| `0x0400` | ExposureMode | enum |
| `0x0200` | SpecialMode | enum |
| `0x0100` | DriveMode | enum |
| `0x0080` | ImageQuality | enum |
| `0x0040` | Resolution | enum |
| `0x0020` | WhiteBalance | enum |
| `0x0008` | FlashSetting | enum |
| `0x0004` | FlashMode | enum |
| `0x0001` | FlashType | enum |

### DataGroup3 — `0x9014` / `0x9018`

| Bit | Field | Type |
|---|---|---|
| `0x8000` | LensTeleFocalLength | fixed-point uint16, read-only |
| `0x4000` | LensWideFocalLength | fixed-point uint16, read-only |
| `0x2000` | BatteryKind | enum, read-only |
| `0x1000` | ColorMode | enum |
| `0x0800` | ColorSpace | enum |
| `0x0080` | DestToSave | enum |
| `0x0020` | TimerSound | uint8 |
| `0x0002` | AFBeep | uint8 |
| `0x0001` | AFAuxLight | enum |

### DataGroup4 — `0x9023` / `0x9024`

| Bit | Field | Type |
|---|---|---|
| `0x8000` | ContShootSpeed | enum |
| `0x4000` | HighISOExt | enum |
| `0x2000` | LVMagnifyRatio | enum |
| `0x1000` | DCCropMode | enum |
| `0x0020` | ShutterSound | uint8 |
| `0x0010` | EImageStab | enum |
| `0x0008` | LOC | struct — the four lens corrections together |
| `0x0004` | FillLight | int8 |
| `0x0002` | DNGQuality | enum |
| `0x0001` | HDR | enum |

`LOC` is one bit covering distortion, chromatic aberration, diffraction and
vignetting; they cannot be written separately.

### DataGroup5 — `0x9027` / `0x9028`

| Bit | Field | Type |
|---|---|---|
| `0x2000` | ToneEffect | enum |
| `0x0800` | AspectRatio | enum |
| `0x0200` | ColorTemp | uint16, kelvin |
| `0x0100` | IntervalTimer | struct — seconds and frame count |
| `0x0080` | AFAuxLightEF | enum |

Exposure values are **APEX-encoded**, not raw. f/2.0 is `24`, not `2`.
sigma-ptpy ships the conversion tables and one of its aperture codes is wrong
(`101` is missing, its neighbours being 99 = f/51 and 104 = f/64) — see
[the patches](GOTCHAS.md#3-sigma-ptpy-is-for-a-different-camera).

### DataGroupMovie

Tags are decimal:

| Tag | Field |
|---|---|
| 1 | CaptureMode — 1 = STILL, 2 = CINE. **More reliable than inferring it.** |
| 6 | ShutterUnit — 1 = speed, 2 = angle |
| 7 | ShutterAngle |
| 10 | AudioRecord |
| 11 | NumOfVoiceChannels |
| 12 | GainAdjustMethod |
| 13 | ManualGainAdjustEV |
| 14 | WindNoiseCanceller |
| 50 | RecordFormat — 1 = CinemaDNG, 2 = MOV |
| 51 | CinemaDNGQuality |
| 52 | MovImageQuality |
| 60 | MovieResolution |
| 61 | FrameRate (rational) |
| 62 | Binning |

Tags 10–14 and 62 were identified through the relationship in the next section,
not from documentation.

**In CINE, `shutter_unit` (movie tag 6) decides which shutter field is live.**
Measured in CINE with Manual exposure, writing a value taken from the camera's
own declared list:

| `shutter_unit` | `shutter_speed` | `shutter_angle` |
|---|---|---|
| 1 — speed | 61 choices, writes land | no list |
| 2 — angle | no list | 18 choices, writes land |

An earlier version of this section said the shutter is *always* set by angle in
CINE and that `ShutterSpeed` in DataGroup1 is silently dropped. That is only true
in angle mode. In speed mode DataGroup1 carries the shutter exactly as it does in
STILL.

The claim came from comparing STILL against CINE and seeing `shutter_speed` offer
61 choices in one and none in the other — but `shutter_unit` was in angle mode on
the CINE side. Two variables moved and the result was credited to the wrong one.

**No list is not the same as not writable.** They fail identically from the
outside: the write returns 0x2001 and nothing happens. Check which field has a
list before deciding a write is being refused.

**`shutter_unit` also changes what tag 7 holds.** In angle mode it is the
angle × 10. In speed mode the numerator is the **shutter's APEX code** — read back
as `(112, 3600)` while DataGroup1 independently reported code 112 = 1/125.
Decoding tag 7 as an angle regardless of the unit produces nonsense (11.2°); the
bridge currently does this.

**Manual (or Shutter Priority) is a precondition for setting the shutter at
all.** In P or A mode the camera owns it: the write returns 0x2001 and the value
never changes. See the exposure-mode table below for which field each mode
leaves to you. `ConfigApi` resets the camera to its defaults, so a fresh session
is *not* in Manual — configure inside the session.

**Frame rate and shutter overwrite each other.** Writing the frame rate coerces
the shutter to suit it (1/60 became 1/25 after a 29.97 write); writing the
shutter knocks the frame rate back to 23.98. Six orderings were tried through the
raw protocol without getting both to stick; the bridge's settings layer manages it
by sending back the camera's own declared encoding from `CanSetInfo5` rather than
deriving one (`movie_settings._encode_preferring_camera_form`). Do not hand-roll
these writes.

⚠️ `CanSetInfo5` declares no capability tag for the shutter (107) or for
`shutter_unit` (106), so there is no allowed-value list to send back for those
two — which is why they are the two that resist.

**The shutter APEX table has a hole**: code 100 decodes to `None`, the same class
of gap as the missing aperture code 101.

---

## What the camera says it can do

`GetCamCanSetInfo5` (`0x9030`) returns an IFD describing what is settable *right
now* — it changes with body mode, record format, resolution. This is how you
avoid offering a control that does nothing.

**The mapping that unlocks the movie tags:**

```
CanSetInfo5 tag = DataGroupMovie tag + 100
```

So `110` describes tag 10, `162` describes tag 62. That is how the audio fields
were named.

Three ways this will mislead you, all measured:

| | Example | What to do |
|---|---|---|
| Contents are **not** a consistent value list | `DCCropMode` → `[1, 0, -1]`; `LOCVignetting` → `[0, -1]`, missing the value in effect | trust it only when it has no negatives **and** contains the current value |
| **Absence ≠ refusal** | WB declares `[1..12]`; `14` Color Temp. is accepted anyway. `13` really is refused. | it lists the body menu, not what the API takes |
| **Empty = refusal**, reliably | `810 EImageStab` → `[0,1]` under MOV, `[]` under CinemaDNG | grey it out |

Focus-related entries:

| Tag | Meaning | This body |
|---|---|---|
| 600 | FocusMode | `[MF, AF_C, AF_S]` — no plain `AF` |
| 602 | FaceEyeAF | |
| 610 | FocusArea | |
| 612 | FocusAreaOverallArea | `[682, 1024]` |
| 613 | FocusAreaValidArea | `[85, 597, 96, 928]` |
| 614 | NumOfDMFSizes | `[3]` |
| 615 | DMFSize | `[128,128, 64,64, 32,32]` |
| 616 | DMFMovement | `[32, 16]` |

---

## Focus

`DataGroupFocus` (`0x9031` / `0x9032`), tags decimal:

| Tag | Field |
|---|---|
| 1 | FocusMode |
| 2 | AFLock |
| 3 | FaceEyeAF |
| 4 | FaceEyeAFStatus |
| 10 | FocusArea |
| 11 | OnePointSelection |
| 12 | DMFSize |
| 13 | DMFPos |
| 14 | DMFDetection |
| 51 | PreConstAF |
| 52 | FocusLimit |
| 80 | FocusState |
| 81 | FocusPosition |

### Driving the motor

`FocusPosition` (81) is the lens's internal motor position. On the 45mm F2.8 the
usable range reads `5974 – 11116`; it is lens- and zoom-dependent, so read it
rather than assuming.

Writing a position requires `FocusMode = MF` in the same write, or the camera
takes the focus back immediately. This repo writes `MF`, `AFLock = Off`,
`PreConstAF = Off` alongside every position. **Nothing writes those back** unless
you provide a way to — which is why a focus-mode control is not optional if you
offer a focus slider.

### The AF point

`DMFPos` (13) is `Any8` with count 4: two little-endian `UInt16`, **`(y, x)`**.
The factory value `54 01 00 02` is `(340, 512)` — dead centre of the 682×1024
space, which is how the ordering was confirmed.

The coordinate space is 682×1024, a 3:2 frame:

```
  x=0                                            x=1024
y=0 ┌──────────────────────────────────────────────┐
    │                                              │
    │        ┌────────────────────────────┐        │ ← AF area
 85 │        │                            │        │   613
    │        │      ┌──────────────┐      │        │
    │        │      │              │      │        │ ← where the
    │        │      │   ● 340,512  │      │        │   point may go
    │        │      │              │      │        │   (64×64 frame)
    │        │      └──────────────┘      │        │
597 │        │      117          565      │        │
    │        └────────────────────────────┘        │
    │        96   128        896   928             │
y=682 ──────────────────────────────────────────────┘
```

**A 16:9 preview only shows the middle band**, so mapping a click has to account
for the crop or the marker drifts vertically.

```
reachable centre = FocusAreaValidArea inset by half the current DMFSize
```

Measured at all three sizes by writing each of the four corners and reading back:

| Frame | Reachable y | Reachable x |
|---|---|---|
| 128×128 | 149 – 533 | 160 – 864 |
| 64×64 | 117 – 565 | 128 – 896 |
| 32×32 | 101 – 581 | 112 – 912 |

The camera also snaps to a grid — `DMFMovement` `[32, 16]` — so a written
position comes back rounded. That is not a failed write.

**The AF area is genuinely smaller than the frame**: `[85, 597] × [96, 928]` out
of 682×1024 is about 75% × 81%. There is no focus point in the outer band. A UI
that hides this looks broken when clicks near the edge snap inward.

### Modes

`FocusArea` must be `OnePointSelection` for `DMFPos` to mean anything. In
multi-point the camera pins the point to the centre and every click focuses the
same place.

`PreConstAF` (51) is the body's **Pre-AF**, not AF-C. Turning it on for AF-S
makes the camera hunt continuously — single AF that behaves like continuous AF.
Tie it to AF-C only.

**AF-C is refused in CINE.** Write it and it reads back `AF_S`. In STILL it
takes. Measured in both modes.

Moving the point does not focus. Send `SnapCommand` (`0x901B`) with AF-drive-only
afterwards, or nothing moves and it looks like the point did not take.

---

## What each command costs

Measured through ImageCaptureCore, 30 calls each, camera in CINE / CinemaDNG /
FHD. The libusb path lands within 0.4 ms of these, so the numbers are the
camera's, not the transport's.

| Command | Median | p90 | Returns |
|---|---|---|---|
| `SetCamDataGroupFocus` 0x9032 | **0.42 ms** | 0.48 | — |
| `GetCamCaptStatus` 0x9015 | 0.53 ms | 0.68 | 8 B |
| `GetDeviceInfo` 0x1001 | 0.59 ms | 1.41 | 277 B |
| `GetCamDataGroupFocus` 0x9031 | 0.90 ms | 1.15 | 177 B |
| `GetCamDataGroup1..5` | ~1.0 ms | ~1.6 | 14–21 B |
| `GetCamDataGroupMovie` 0x9033 | 1.06 ms | 2.26 | 221 B |
| `GetCamCanSetInfo5` 0x9030 | 1.67 ms | 2.45 | 1311 B |
| `SetCamDataGroup1` 0x9016 | **4.42 ms** | 5.60 | — |
| `GetViewFrame` 0x902B | **29.7 ms** | 31.2 | 600–644 KB |

Three things worth taking from this.

**Reads cost the same regardless of size.** 8 bytes and 1439 bytes are both about
a millisecond, so the cost is per-transaction overhead, not payload.

**Writes are not all alike.** Changing exposure (`SetCamDataGroup1`) takes 4.4 ms
— ten times a focus write. Driving the lens (`SetCamDataGroupFocus`) is 0.42 ms
and does not depend on whether the motor actually moves (0.41 ms alternating
between two positions, 0.42 ms rewriting the same one), so the command returns
before the motor does.

**A frame is 30× everything else**, which is why the priority queue puts live
view last: running the 1 ms job first delays the frame by 1 ms, running the frame
first delays control by 30 ms.

At 30 fps live view plus a focus command and readback every frame, the line needs
891 + 13 + 27 = **931 ms per second** — tight, but not over.

---

## Every setting, and where its legal values come from

Generated from `camera_settings.SETTINGS` and `movie_settings.MOVIE_SETTINGS` —
if this table and the code disagree, the code is right.

**DataGroup 1–5** (bitmask encoding, opcodes 0x9012–0x9028):

| Setting | Group | Field | Type | Enum / converter | Writable |
|---|---|---|---|---|---|
| `aperture` | 1 | `Aperture` | apex | APEX converter | yes |
| `exposure_compensation` | 1 | `ExpComp` | apex | APEX converter | yes |
| `iso` | 1 | `ISOSpeed` | apex | APEX converter | yes |
| `iso_auto` | 1 | `ISOAuto` | enum | ISOAuto | yes |
| `shutter_speed` | 1 | `ShutterSpeed` | apex | APEX converter | yes |
| `drive_mode` | 2 | `DriveMode` | enum | DriveMode | yes |
| `exposure_mode` | 2 | `ExposureMode` | enum | ExposureMode | yes |
| `image_quality` | 2 | `ImageQuality` | enum | ImageQuality | yes |
| `metering_mode` | 2 | `AEMeteringMode` | enum | AEMeteringMode | yes |
| `resolution` | 2 | `Resolution` | enum | Resolution | yes |
| `white_balance` | 2 | `WhiteBalance` | enum | WhiteBalance | yes |
| `color_mode` | 3 | `ColorMode` | enum | FpColorMode | yes |
| `color_space` | 3 | `ColorSpace` | enum | ColorSpace | yes |
| `dest_to_save` | 3 | `DestToSave` | enum | DestToSave | yes |
| `cont_shoot_speed` | 4 | `ContShootSpeed` | enum | ContShootSpeed | yes |
| `dc_crop_mode` | 4 | `DCCropMode` | enum | DCCropMode | yes |
| `dng_quality` | 4 | `DNGQuality` | enum | DNGQuality | yes |
| `electronic_stabilization` | 4 | `EImageStab` | enum | EImageStab | yes |
| `fill_light` | 4 | `FillLight` | int | — | yes |
| `hdr` | 4 | `HDR` | enum | HDR | yes |
| `high_iso_ext` | 4 | `HighISOExt` | enum | HighISOExt | yes |
| `loc_chromatic_aberration` | 4 | `LOCChromaticAberration` | enum | LOCChromaticAberration | yes |
| `loc_diffraction` | 4 | `LOCDiffraction` | enum | LOCDiffraction | yes |
| `loc_distortion` | 4 | `LOCDistortion` | enum | LOCDistortion | yes |
| `loc_vignetting` | 4 | `LOCVignetting` | enum | LOCVignetting | yes |
| `aspect_ratio` | 5 | `AspectRatio` | enum | AspectRatio | yes |
| `color_temp` | 5 | `ColorTemp` | int | — | yes |
| `interval_timer_frames` | 5 | `IntervalTimerFrame` | int | — | yes |
| `interval_timer_seconds` | 5 | `IntervalTimerSecond` | int | — | yes |
| `tone_effect` | 5 | `ToneEffect` | enum | ToneEffect | yes |

**DataGroupMovie** (IFD encoding, 0x9033 / 0x9034):

| Setting | Tag | Capability tag | Type | Meaning |
|---|---|---|---|---|
| `capture_mode` | 1 | 101 | UInt8 | int |
| `shutter_unit` | 6 | 106 | UInt8 | int |
| `shutter_angle` | 7 | 107 | URational | angle |
| `audio_record` | 10 | 110 | UInt8 | int |
| `voice_channels` | 11 | 111 | UInt8 | int |
| `gain_adjust_method` | 12 | 112 | Int8 | int |
| `manual_gain_ev` | 13 | 113 | Int8 | int |
| `wind_noise_canceller` | 14 | 114 | UInt8 | int |
| `record_format` | 50 | 150 | UInt8 | int |
| `cinema_dng_quality` | 51 | 151 | UInt8 | int |
| `mov_image_quality` | 52 | 152 | UInt8 | int |
| `movie_resolution` | 60 | 160 | UInt8 | int |
| `frame_rate` | 61 | 161 | URational | rational |

Legal values come from `GetCamCanSetInfo5` (0x9030), where **the capability tag
is the movie tag plus 100**. Two settings have no capability tag at all —
`shutter_unit` (106) and the shutter (107) — so for those there is no declared
list, and `movie_settings.FALLBACK_CHOICES` supplies `[1, 2]` for
`shutter_unit` and `capture_mode` from observation instead.

---

## Settings that change other settings

Writing one field can move another. Everything below was observed on the camera;
where it was not, it says so. Read this before hand-rolling any write sequence —
six orderings were tried through the raw protocol before the pattern was clear.

### What restricts what

Measured by writing each setting and reading the camera's declared choice lists
back. The schema endpoint re-reads capabilities before answering, so these lists
are live, not cached.

**Recording format and resolution each restrict the frame rate, and they stack:**

| Format | Resolution | Frame rates offered | DNG bit depth |
|---|---|---|---|
| CinemaDNG | FHD | 23.98, 25, 29.97, 50, 59.94 | 12 / 10 / 8 |
| CinemaDNG | UHD | 23.98, 25 | **not adjustable** |
| MOV | FHD | 23.98, 25, 29.97, 50, 59.94, **100, 111.98** | 12 / 10 / 8 |
| MOV | UHD | 23.98, 25, 29.97 | 12 / 10 / 8 |

UHD is stricter than FHD, CinemaDNG is stricter than MOV, and the two combine —
CinemaDNG at UHD leaves only 23.98 and 25. The high-speed rates exist only in
MOV at FHD. (MOV still reports a DNG bit depth; it means nothing in that format.)

**Choosing a rate that the next mode cannot offer loses it.** Set 59.94 at FHD,
switch to UHD, and the camera does not fall back to the nearest legal rate
(29.97) — it drops to 23.98.

**STILL ↔ CINE swaps the whole instrument.** Eighteen capability lists change:

```
STILL only   aspect_ratio(7) color_space(3) drive_mode(4) hdr(6) image_quality(5)
             resolution(3) dng_quality(2) tone_effect(2) high_iso_ext(3)
             cont_shoot_speed(3)   shutter_speed(61)
CINE only    frame_rate(5) movie_resolution(2) record_format(2)
             cinema_dng_quality(3) shutter_unit(2)
both, differ exposure_compensation 19 → 31,  shutter_angle 18 → 10
```

The camera also rewrites five values on the way across: `aspect_ratio`
(16:9 → 3:2), `resolution`, `shutter_speed`, `shutter_unit` (2 → 1) and, with ISO
on auto, the ISO itself.

`shutter_speed` offering **61 choices in STILL and none in CINE** is the cleanest
statement of the rule that cost the most time to find: in CINE the shutter is not
in DataGroup1 at all, and the camera does not even claim it is.

**Exposure mode decides who owns the shutter and the aperture.** Tested by
writing a value taken from the camera's own list, in CINE:

| Exposure mode | shutter | aperture | ISO |
|---|---|---|---|
| Manual | ✓ | ✓ | ✓ |
| ShutterPriority | ✓ | ✗ | ✓ |
| AperturePriority | ✗ | ✓ | ✓ |
| ProgramAuto | ✗ | ✗ | ✓ |

Exactly what the mode names promise. Writes to a field the camera owns return
0x2001 and change nothing.

**`shutter_unit` decides which shutter field has a list at all.** In angle mode
`shutter_angle` has choices and `shutter_speed` has none; in speed mode it is the
other way round. *No list* and *not writable* are different failures, and
confusing them is why hand-rolled shutter writes kept failing — they were aimed
at the field that had no list.

### Corrected: ISO is not owned by the camera

An earlier version of this document said `ISOSpeed` is only writable when
`iso_auto` is Manual, and that the camera overrides it otherwise. **Both claims
are wrong.** Writing ISO 400 landed and stayed in all four combinations of
exposure mode × ISO auto, including after forcing a full stop of exposure change
by moving the shutter angle — which would have made an active auto-ISO recompute:

| Exposure mode | `iso_auto` | after write | after 8 s | after forced re-meter |
|---|---|---|---|---|
| ProgramAuto | Auto | 400 | 400 | — |
| ProgramAuto | Manual | 400 | 400 | — |
| Manual | Auto | 400 | 400 | 400 |
| Manual | Manual | 400 | 400 | 400 |

What the earlier claim actually rested on was an ISO of 32 in one probe run and
43 in the next. Those were **two different sessions**, and `ConfigApi` resets the
settings when a session opens — so that difference is the reset, not the camera
re-metering. A gap between runs was read as a change within one.

No case has been seen where the camera takes back a written ISO. If it happens,
it needs a different provocation than any tried here.

### The full dependency map

Every setting with two or more choices was swept: change it, then diff **all**
other values and **all** other choice lists. Run in Manual exposure with Manual
ISO so the camera is not re-metering underneath, and preceded by a null control
— snapshot twice while changing nothing — which came back empty, so anything the
sweep reports is caused by the write.

**Restrictions — X changes what Y is allowed to be:**

| Setting | Restricts |
|---|---|
| `capture_mode` | eighteen lists; STILL and CINE are different instruments |
| `record_format` | `frame_rate`, `cinema_dng_quality`, `mov_image_quality` |
| `movie_resolution` | `frame_rate` |
| `shutter_unit` | which of `shutter_angle` / `shutter_speed` has a list at all |
| `exposure_mode` | `exposure_compensation`; and who owns shutter and aperture |
| `electronic_stabilization` | **`iso`: 100–25600 becomes 100–6400 when on** |

The stabiliser one has a physical reading: EIS crops and adds processing, and the
sensor readout modes that reach 12800 and 25600 are not available in that state.

**Coercions — X changes Y's value:**

| Setting | Changes |
|---|---|
| `exposure_mode` | `shutter_angle`, `shutter_speed` |
| `iso_auto` | `iso` |
| `shutter_unit` | `shutter_speed` |
| `capture_mode` | `aspect_ratio`, `resolution`, `shutter_speed`, `shutter_unit`, `iso` |
| `movie_resolution`, `record_format` | `frame_rate`, when the current rate is no longer legal |

**Not a dependency: `exposure_compensation` in Manual is a meter reading.**

It appeared to move with twelve different settings, which is what a dependency
looks like from a diff. It is not one. In Manual the field reports the deviation
between the metered exposure and the one dialled in — the needle. Closing the
aperture drives it negative, raising ISO drives it back:

```
f/1.4 ISO 125   −3.30
f/2.0 ISO 125   −4.00      stop down → more negative
f/2.8 ISO 125   −4.30      clamped near the end of the range
f/2.8 ISO 200   −4.00      ISO up → back toward zero
f/2.8 ISO 400   −3.30
```

Anything that changes exposure moves it. Reading that as "twelve settings depend
on each other" would have been wrong in a way no amount of care with the
measurement would catch — only knowing what the field means catches it.

### Not verified

- Whether the camera eventually overrides a written ISO while `iso_auto` is Auto.
  Four seconds of stable light was not enough to provoke it, and there is no way
  to force a metering change on demand from here.
- Whether `frame_rate` restricts the available shutter values. `CanSetInfo5`
  declares no tag for the shutter (107) or for `shutter_unit` (106), so there is
  no list to compare.

---

## Call sequences that matter

Taken from what the bridge actually does, not from the SDK docs.

### Connecting

```
SigmaPTPy()                  open the USB device
  cam.session().__enter__()  open the PTP session
  ConfigApi          0x9035  open the vendor API   ← resets settings to defaults
read focus range             GetCamCanSetInfo5 → travel, point sizes, step
read capabilities            CanSetInfo5 + DataGroup1..5 + DataGroupMovie
```

`ConfigApi` is not optional: vendor opcodes before it are not answered, and it
locks the body controls.

**Settings live inside the session.** When it closes, the camera returns to the
values on its own menus, so every connection has to configure again. Calling
`ConfigApi` a second time *within* a session resets nothing — six fields were
watched across a repeat call and none moved — so the reset people describe is
what happens on close, not on open.

This is worth holding onto because it makes cross-session comparisons
meaningless: two probe runs reporting different ISOs look like the camera
re-metering, and are actually just the session boundary.

Closing is the mirror: `CloseApplication` (0x902F), then the session, then USB.
Skipping it leaves the body locked.

### Driving focus manually

```
SetCamDataGroupFocus 0x9032  FocusMode=MF, AFLock=Off, PreConstAF=Off, FocusPosition
GetCamDataGroupFocus 0x9031  read back
  position did not land? → write again   (only when leaving AF; see GOTCHAS 1b)
```

All four fields go in **one** transaction. Any of the three switches left on and
the camera takes focus back: `PreConstAF` defaults to On and will override the
position within a frame or two.

### The focus drive is gated on the capture state

Focus commands sent during recording are accepted and ignored, and stopping the
take does not bring focus back — only release + acquire does. A decompile of the
fp firmware gives the mechanism. The handler for `0x9032` parses the target and
then:

```c
state = getCaptureState();               // global singleton
if (state[0x220] == 0 && state[0x7c] == 0)
    drive_focus(target);                 // only from an idle state
// otherwise: ACKed, nothing moves
```

`state[0x220]` is the capture state, and the same `u16` is handed back to the
host verbatim in the capture-status reply. So the gate is readable from outside.

**Note the second condition.** `state[0x7c]` is *not* reported to the host, so
"the status reads 0 and focus still will not move" is not a contradiction — it is
the other half of the gate, and it cannot be told apart from a wrong field
mapping from this side. That is the one outcome the probes below refuse to call.

The underlying driver additionally requires mode == 2 (LiveView) and answers PTP
error `0x200f` otherwise, but LiveView stays up during recording — **the block is
the handler-level gate, not the mode.**

This looks deliberate rather than broken. Tethered focus is allowed while the
camera is idle; during a take the fp expects focus to belong to its own
continuous AF or to the lens ring.

**There is a second entry point with a looser gate.** Both call the same driver:

| Handler | Reached by | Drives when |
|---|---|---|
| `FUN_c04f5ae8` | `SetCamDataGroupFocus` (`0x9032`) | `state[0x220] == 0` |
| `FUN_c04ef1f8` | `GIMBAL_Exec{Relative,Absolute}FocusDriving` | `state[0x220] != 1` |

The `GIMBAL_*` family serves external gimbals and stabilisers, which pull focus
*while recording* — the whole point of a follow focus — so a looser gate there is
what you would expect.

**Which means the value during recording decides everything:**

```
recording state == 1        both gates block. No fix in this direction.
recording state != 0, != 1  0x9032 blocked, GIMBAL not. Worth testing.
```

#### What is confirmed and what is not

| | |
|---|---|
| `0x9032`'s focus drive is gated on `state[0x220]`, and recording blocks it | decompiled |
| `state[0x220]` is the capture state, reported to the host | decompiled |
| The `GIMBAL_*` entry point exists and gates on `!= 1` | decompiled |
| `state[0x220]` **is** `CamCaptStatus.CaptStatus` | inferred — `Int16ul`, same meaning, returned verbatim. Three matching properties, not a proof. |
| The value during recording | **[?]** still not measured through this field. `GIMBAL_GetCamState` reads 2 while recording, which fits, but nothing ties that reading to `state[0x220]`. |
| **The gimbal path works during recording** | **[M] settled on the body.** `0x9411` drove the lens `10513 → 7532` mid-take and the clip landed on the card. See [the GIMBAL family](#the-gimbal-family). |
| `state[0x220]` **is** `CamCaptStatus.CaptStatus` | **[M] refuted as an operational rule.** See below. |

#### Refuted: the reported capture status is not the gate

`captgate` was built to test the `CaptStatus` inference by shooting a still and
leaving the entry unreleased. **[M]** The result: status `ImageGenCompleted` (5)
and focus drove anyway, 6104 → 4104, arrived.

That does not refute the firmware gate — it refutes using this field to observe
it. `CamCaptStatus` is addressed per database entry, so the still created an
entry and slot 0 returned *that entry's* completion status; the global the gate
reads may never have left 0. `captgate` now reads a second, entry-less slot as a
control and reports `entry_status_is_not_the_global` rather than claiming a
refutation.

**The consequence is that `captgate` cannot confirm the gate at all on this
body.** A still only ever creates an entry; it never moves the global. The
`capt_status_is_the_gate` verdict is unreachable here and is kept only so the
probe can describe a camera that behaves differently. The question was settled
from the other end instead — by driving focus through the GIMBAL path during a
real take.

**A global in the firmware, per-entry over the wire — and slot 0 reconciles
them.** The decompile reads a single global; this project measured the status as
addressed per database entry. `capture.wait_until_done` already records the join:
*slot 0 stays at the previous shot's completion status*, which is why it must
never be polled in place of the real entry. Slot 0 behaving like a leftover
rather than a record is what a global reported through a per-entry API looks
like.

Two probes, both using only known opcodes:

- `POST /api/probe/captgate` — tests the inference itself, **with no recording
  involved**: shoot a still and leave the entry unreleased, and focus should be
  blocked; clear it, and focus should come straight back. If focus drives while
  the status is non-zero, the inference is dead and everything downstream of it
  goes with it.
- `POST /api/probe/focusgate` — measures the recording value, which is what
  decides whether the gimbal path is worth chasing.

Both are kept for the record, but read
[Refuted](#refuted-the-reported-capture-status-is-not-the-gate) first: neither
can settle the question on this body, and the answer came from the GIMBAL path
instead. See [API.md](API.md#post-apiprobecaptgate).

**The opcodes are no longer missing.** They are in
[the GIMBAL family](#the-gimbal-family) — the firmware's own command table gives
opcode, handler and name for all sixteen.

The earlier full scan of `0x9010`–`0x9042` does **not** rule them out, for two
reasons.

**It only ever asked data-in questions.** `ptp_probe.recv_raw()` waits for a data
phase, so a no-data action command is recorded as a failure — indistinguishable
from an empty slot. The decompile settles this: `0x9038` is the GPS command, and
the scan logged it as *"USBTimeoutError, camera dropped off the bus, power cycle
only"*. The command was there all along; the timeout was us waiting for data that
was never coming. Every "dropped off" and "no data phase" row in that scan has to
be re-read in that light. The survivors — completed, no data phase, camera
unharmed — are `0x901E`, `0x901F` and `0x903B`–`0x9042`, all sent with empty
parameters, and a relative drive of zero steps moves nothing.

**And the range was too narrow.** The firmware also carries `0x9109` and `0x9433`
(`SetGpsParam`), both outside `0x9010`–`0x9042`. If the gimbal commands share one
`0x94xx` opcode with a sub-command code — which is the shape to expect from a
family this size — nothing has ever been sent near them.

### Handing focus back to the camera

```
SetCamDataGroupFocus 0x9032  FocusMode=AF_S (PreConstAF as wanted)
SetCamDataGroupFocus 0x9032  FaceEyeAF / FocusArea / DMFPos as wanted
SnapCommand          0x901B  AFDriveOnly   ← without this nothing moves
```

Changing the target is not enough. The settings land, the camera reports it can
see a face, and the lens stays where it was — the AF engine only runs when
something triggers it. Every change of target needs the trigger.

### Changing settings

```
GetCamCanSetInfo5    0x9030  what the camera says it accepts, in its own encoding
SetCamDataGroup1..5  0x9016/17/18/24/28   bitmask groups
SetCamDataGroupMovie 0x9034  IFD, sparse — untouched tags are left alone
read back                    always
```

Send back **the camera's own encoding** from the capability list rather than
deriving one (`movie_settings._encode_preferring_camera_form`). Hand-derived
encodings are where the resistant writes come from: the frame rate is declared as
`(2997, 100)`, and sending an equivalent-but-different rational is not the same
thing to the camera.

Order, when several settings change together: **mode first, format second,
frame rate third, shutter last.** The earlier ones move the later ones.

---

## Live view

`GetViewFrame` (`0x902B`) returns a JPEG. There is no streaming mode: you ask
for a frame, you get a frame. About **24 fps** was measured on this body over
USB 2.0, at roughly 500 KB per frame; through a Thunderbolt hub it reaches
**33 fps at 623 KB** (29.7 ms per frame, 20 MB/s), and both transports tested —
libusb and ImageCaptureCore — land within 0.4 ms of each other, so that ceiling
is the camera's.

**There is no size or quality control for it.** `ConfigApi` (`0x9035`) declares
only identity — name `SIGMA fp`, serial, firmware `V91`, API version 1.24 — and
nothing about the view frame. So a frame costs 29.7 ms of the single PTP line
whatever else is waiting, which is 89% of the line at 30 fps. Every control
command therefore waits an average of 15 ms and at worst 30 ms behind the frame
already in flight. That is structural: PTP has one transaction at a time, and
the frame cannot be made smaller.

The rate you get is the rate the camera answers at. Sleeping a fixed interval
*after* the fetch adds to the round-trip rather than bounding it — the
difference measured here was 15.2 fps versus 24.3 fps for the same target
interval.

---

## Stills

```
  read database tail          ← this is the entry number
         │
  SnapCommand           0x901B      fire
         │
  GetCamCaptStatus      0x9015      poll ──┐
         │                    ▲            │ until ready
         │                    └────────────┘
  GetPictFileInfo2      0x902D      what was produced
         │
  GetBigPartialPictFile 0x9022      pull it, in chunks
         │
  ClearImageDBSingle    0x901C      release, or the shutter stops
```

`GetPictFileInfo2` returns a variable-length structure:

```
DataLength           u32
FileCount            u32
RecordOffset[]       u32 × FileCount    offsets to each record
records:
  FileAddress        u32
  FileSize           u32
  PathNameOffset     u32
  FileNameOffset     u32
  PictureFormat      char[4]
  SizeX, SizeY       u16
```

sigma-ptpy assumes a fixed 12 bytes of unknown header, which is only correct
when `FileCount == 1`. **DNG+JPEG produces two records** and that assumption
puts you at the wrong offset. Walk the offset table.

Both `DNG` and `DNGAndJPEG` work over tethered capture on this body.

---

## Movies

Recording is two opcodes on DataGroupMovie, and the footage lands on the card.

Pulling it back:

```
  GetMovieFileInfo     0x9036   param = database index
         │
         ▼
  is there a movie at index 0?
         │
    no ──┴── yes
     │        │
     ▼        ▼
  DO NOT   GetPartialMovieFile 0x9037  (0, offset, 0, length)
  CALL              │
  (kills the        └── len(data) != requested → error, not a partial read
   connection)
```

`MovieFileInfo` has the same shape as `PictFileInfo2` but with 64-bit fields and
**no `FileAddress`** — the movie is addressed by database slot, not by memory
address.

Measured behaviour of `0x9037`, all load-bearing:

| | |
|---|---|
| Serves **slot 0 only** | the index-looking parameter is not one. Head past 0 → your take is unreachable; release + acquire to reset. |
| **Nothing there → the camera dies** | `USBTimeoutError`, drops off USB, power cycle only. Restarting your program does nothing. |
| **Short read = garbage** | 122,868 bytes of something else. Treat `len != requested` as an error, never accumulate. |
| **Never during recording** | measured twice: once stopped serving, once dropped off the bus. |

~56 MB/s with 1 MB chunks.

### Reading during a take

You cannot. The file is not registered in the database until the take ends, so
there is nothing to address. There is no streaming path over PTP.

---

## The image database

Entries occupy `[ImageDBHead, ImageDBTail)`. A shot's entry is numbered by the
**tail read before the shot**, not after.

**An unreleased entry stops the shutter.** Take a picture, do not release the
entry, and the next `SnapCommand` does nothing — with no error. Release with
`ClearImageDBSingle` (`0x901C`) once you have the data.

This is also why the movie download only ever works on a fresh database.

---

## What is not reachable

**UHD 12-bit CinemaDNG at 29.97 fps.** It needs USB in external-SSD mode, and in
that mode the camera is a mass-storage device — there is no vendor API to ask.
Every undocumented opcode `0x9010`–`0x9042` was scanned for a way in; none. The
data path there is block writes to the volume, not PTP.

**PTP events.** The endpoint exists; this body never uses it. Verified with a
stills capture as a control. Poll instead.

---

## Open questions

Written down so nobody re-derives them:

- What puts the camera into the "will not serve transfers" state. Reproducible
  by misusing `0x9037`, but not fully characterised.
- `0x902E` always returns an empty payload, in every state tried. The firmware
  calls it `GetCamCanSetInfo4`.
- `0x9039` returns a small flag; the firmware calls it `GetCamOpPermission`, but
  what the flag means is still unknown.
- Whether `GIMBAL_GetCamState`'s 1/2/3 is literally `state[0x220]`. It fits the
  gate, but nothing measured connects them.
- What `GIMBAL_GetParameter` (`0x9432`) returns, and why repeated calls
  desynchronise the transaction. Unsafe to probe further blind.
- `GIMBAL_ShiftParameter` (`0x9431`) and `GIMBAL_SetGpsParam` (`0x9433`) — shape
  and data phase both unknown. `SetGpsParam` is probably data-out, which is the
  case that takes the camera off the bus when probed wrong.
- Whether `ConfigApi` after a `CloseApplication` resets settings. A *second*
  `ConfigApi` inside one session does not, but a mode switch opens a new one.
- Whether switching sessions mid-take interrupts recording. At 750 ms a switch
  there is no design that wants to, so this may stay unanswered.
- DataGroupMovie tag 5 is unidentified.
- Movie tags 11–14 are named from the `+100` relationship but their value
  encodings are unverified.
- Whether 682×1024 maps exactly onto the preview, or only approximately.
