# sigma-fp-bridge

[中文](README.md) · **English**

Control a **Sigma fp** over USB — focus, exposure, movie settings, recording,
tethered stills — from a browser, a script, or anything that speaks HTTP.

<!-- GitHub renders this bare URL as a player because it hosts the file itself;
     a relative path to docs/demo.mp4 would not play, on GitHub or on Forgejo.
     The file stays in docs/ for anyone reading the repo elsewhere. -->

https://github.com/user-attachments/assets/32b5e32b-f669-43c7-a34f-81bc41edbcac

*1:49 — focus, tap-to-focus, settings, recording.
Not playing? [docs/demo.mp4](docs/demo.mp4)*

> Built with [Claude Code](https://claude.com/claude-code). The protocol
> reverse-engineering, the library patches and most of the code came out of
> pair-programming with it.

---

> ### Status: research instrument, not a dependency
>
> This was built to feed an autofocus system — live view in, focus positions
> out. **It cannot do that job, and the camera is the reason.** Focus commands
> sent through the tethering API are silently ignored while recording; the
> firmware gates them behind an idle capture state on purpose. There is a second
> entry point that works mid-take, and its session is mutually exclusive with the
> one this bridge holds open.
>
> So the autofocus work moved off it entirely — image over HDMI, control over the
> gimbal command set. **Neither path goes through this server.**
>
> It still does everything below, and does it well; nothing here is broken. But
> it is no longer on anyone's product path, and it should not be treated as a
> runtime dependency. What outlived it is
> [the protocol documentation](#what-outlived-it) and the probes that produced
> it. [The full autopsy](#why-it-is-not-the-plan-any-more).
>
> **The autofocus system it was built for is now in [`focus-ai/`](focus-ai/)**,
> merged in with its history. Where the work went after that:
>
> | | |
> |---|---|
> | Focus during recording, over the gimbal command set | [**ijigen/sigma-fp-gimbal-ai**](https://github.com/ijigen/sigma-fp-gimbal-ai) |
> | Current direction — the firmware itself | [**ijigen/fpSup**](https://github.com/ijigen/fpSup) |
>
> The second pivot is the same lesson twice over: this repository ends where
> black-box measurement ends, and the answers to what it could not settle turned
> out to be readable in the firmware all along.

---

## Run it

**1.** Download `sigma-fp-bridge-v0.1.1-macos-arm64` from [**Releases**](../../releases).
For an **Apple Silicon** Mac. On an Intel Mac, [build it](#from-source).

**2.** Turn the camera on. Connect it to the computer with a USB-C cable.

**3.** The camera screen asks how to connect. Tap **Camera Control**.

**4.** Open Terminal and paste these four lines:

```bash
cd ~/Downloads
chmod +x sigma-fp-bridge-v0.1.1-macos-arm64
xattr -d com.apple.quarantine sigma-fp-bridge-v0.1.1-macos-arm64
sudo ./sigma-fp-bridge-v0.1.1-macos-arm64
```

It asks for your Mac password. Typing shows nothing — that is normal.

**5.** Open this in a browser:

```
http://localhost:1025/
```

Done. To stop it, press `Ctrl` + `C` in the Terminal.

Next time, only the last line is needed.

### If it does not work

| | |
|---|---|
| *"cannot be opened because the developer cannot be verified"* | You skipped the `xattr` line. Run it and try again. |
| `Permission denied` | You skipped the `chmod` line. |
| `Bad CPU type in executable` | Intel Mac. [Build from source](#from-source). |
| `No such file or directory` | The file is not in `~/Downloads`. `cd` to wherever you put it. |
| The camera screen shows no menu | Camera menu: **SYSTEM → USB Mode → Camera Control** |
| The buttons on the camera do nothing | Normal. Click **Release to Body** in the browser to get them back. |
| Nothing appears in the browser | Wait a few seconds and reload. The bridge keeps retrying on its own. |
| Port 1025 is taken | `SIGMA_BRIDGE_PORT=9000 sudo -E ./sigma-fp-bridge-v0.1.1-macos-arm64`, then open `http://localhost:9000/` |

<sub>The binary is ad-hoc signed, not notarised — hence the `xattr` line. If you
would rather not do that, build it yourself; the source is right here.</sub>

---

## What it does

**Focus** — drive the lens motor to an absolute position, with the range read
from the mounted lens; a slider that sends continuously while dragged; MF /
AF-S / AF-C; tap the preview to place the AF point, with the camera's real AF
area drawn on the frame; AF frame size, face and eye detection.

**Exposure and image** — aperture, shutter (speed or angle), ISO, ISO Auto,
exposure compensation, metering, white balance and colour temperature, colour
mode, colour space, tone, lens optics compensation, DC crop, electronic
stabilisation, HDR, fill light.

**Movie** — start and stop recording; format, resolution, bit depth, frame rate,
audio; pull a recorded MOV back at around 56 MB/s.

**Stills** — tethered capture downloaded to the computer, DNG or JPEG or both,
optionally without writing to the card.

**Live view** — MJPEG at about 24 fps, which is what the camera answers at.

Options come from what the camera declares it can do *right now*, and every
write is read back and compared — so a setting the camera silently ignored is
reported rather than accepted.

### Scope

- **CINE is the tested path.** STILL works — tethered capture, DNG+JPEG,
  stills-only settings — but has had far less use.
- **macOS is the tested platform.** There is a Linux launcher and nothing
  should stop it working there, but it has not been run.
- One body, one lens (45mm F2.8 DG DN). If yours behaves differently, please
  open an issue.
- **UHD 12-bit CinemaDNG is not reachable** over USB
  ([why](docs/PROTOCOL.md#what-is-not-reachable)).

---

## Why it is not the plan any more

The goal was never HTTP control of a camera. It was a focus-pulling AI: watch the
frame, decide where focus belongs, drive the lens. This server was the plumbing
for that, and every measured fact below is why the plumbing got routed around.

**Focus cannot be driven through the tethering API while recording.** Commands
are acknowledged and dropped — no error, focus state reports idle, mode flags all
correct, lens does not move. Stopping the take does not restore it; only release
and re-acquire does. Decompiling the firmware showed why: the `0x9032` handler
only reaches the focus driver from an idle capture state. It is deliberate. A
tethered app pulls focus while the camera sits still; during a take the fp
expects focus to belong to its own AF or to the lens ring.

**A second entry point does work mid-take.** `GIMBAL_ExecAbsoluteFocusDriving`
(`0x9412`) drives the same motor, in the same coordinate space — asked
4000/12000/8000, read back 4000/11999/8000 — and it drives during a genuine take,
measured, with the clip confirmed on the card. It carries a looser gate because
it exists for follow-focus rigs, which pull focus while recording by definition.

**But its session is mutually exclusive with this one.** With the tethering API
active, all sixteen gimbal commands answer `0x2003`. Inside a gimbal session, the
entire `0x90xx` family answers with zero bytes: no live view, no settings, no
focus mode or area, no image transfer. Both sessions lock the physical controls.
Switching between them costs about 750 ms — far too slow to interleave with a
33 ms frame interval, and `CloseApplication` may well stop the take.

That left a straight choice: live view *or* focus during recording. Never both.

**So the autofocus system took the image from elsewhere.** HDMI capture instead
of live view, gimbal commands instead of this API. At which point neither leg of
the loop touches this server.

**And the last reason to keep it dissolved too.** Setup was the remaining
argument — exposure, format, frame rate all need the tethering API. But a gimbal
session leaves the user's own camera settings alone, so setup happens on the body
where the operator already is. The one thing that genuinely looked API-only, the
lens focus range from `GetCamCanSetInfo5`, turns out to be reachable by driving
to each limit and reading back what the firmware clamps to.

Zero dependency, not "mostly redundant".

### The client it was built for: [`focus-ai/`](focus-ai/)

The autofocus system named at the top of this file is not hypothetical — it is in
this repository, merged in with its own history. It follows a face by focus
position, over HTTP and WebSocket, never touching the camera directly. Three
complementary signals: face width on the frame (signed, coarse), defocus blur
(unsigned, fine), and linear prediction to cover the camera's 135 ms pipeline
delay. The lens's own "face width → focus position" curve is learned during
ordinary use, with no calibration step asked of the operator.

Read [`focus-ai/FINDINGS.md`](focus-ai/FINDINGS.md) before the code. It carries
three optical approaches that **did not work** — axial chromatic aberration,
spherical aberration and astigmatism all measured zero on these two lenses, so a
single frame cannot tell you front-focus from back-focus. Negative results are
worth more than the code here, because they stop the next person measuring it
again.

It is not maintained. Recording is where it stopped: a follow-focus that cannot
pull focus during a take does not do the job, and that is what sent everything in
the direction below.

### Where it went

That work became [**ijigen/sigma-fp-gimbal-ai**](https://github.com/ijigen/sigma-fp-gimbal-ai) —
HDMI in, gimbal commands out, no tethering API anywhere in the loop.
[docs/HANDOVER.md](docs/HANDOVER.md) is what was handed over to it: the macOS
transport, the seven commands that make up the whole camera layer, and the traps
that cost the most to find.

Then it moved again. The questions this repository could not answer from the
outside — which commands carry a data phase, what the focus driver does with a
target that arrives mid-move, what else the camera will accept — are all readable
in the firmware, and reading them is cheaper and safer than probing a camera that
drops off the USB bus when you guess wrong. That work is
[**ijigen/fpSup**](https://github.com/ijigen/fpSup);
[docs/RE_REQUESTS.md](docs/RE_REQUESTS.md) is the list of questions it started
from.

Both pivots have the same shape. Every wrong conclusion recorded in
[PROTOCOL.md](docs/PROTOCOL.md) came from measuring a black box and generalising;
every one of them was settled, in the end, by reading something instead.

### What outlived it

The server was the disposable part. These are not:

| | |
|---|---|
| **[docs/PROTOCOL.md](docs/PROTOCOL.md)** | The camera's protocol, measured — including the firmware's own 71-command table, the gimbal set, and the focus gate |
| **[docs/GOTCHAS.md](docs/GOTCHAS.md)** | The traps, each one paid for |
| `ptp_probe.py` | Raw opcode probing, both data phases, with the guard that stops the wrong one taking the camera off the bus |
| `sigma_fp_focus.open_camera` | USB backend selection, the libusb fallback, taking the device from `ptpcamerad` |
| `tests/fake_camera.py` | Every measured camera behaviour, including the ones that surprised us |

Read PROTOCOL.md's provenance tags before trusting anything: **[M]** measured on
the body, **[D]** read out of the firmware, **[?]** inferred and not verified.
That distinction exists because an untagged inference in an earlier draft turned
out to be wrong.

### What it is still good for

Nothing here regressed. If you want HTTP control of an fp — tethered stills,
settings, live view, recording, protocol research — this does that, and the
probe endpoints make the next round of reverse-engineering cheap. It just is not
the thing that pulls focus during a take.

---

## Documentation

| | |
|---|---|
| **[docs/API.md](docs/API.md)** | Every endpoint and WebSocket message |
| **[docs/PROTOCOL.md](docs/PROTOCOL.md)** | The camera's PTP protocol, measured |
| **[docs/GOTCHAS.md](docs/GOTCHAS.md)** | The traps, likeliest first |
| **[docs/HANDOVER.md](docs/HANDOVER.md)** | For whoever builds the focus-pulling tool: the macOS transport, and what actually happens when you drive the gimbal command set |
| **[docs/RE_REQUESTS.md](docs/RE_REQUESTS.md)** | What the firmware still has to answer, and why each one blocks something |

Writing your own implementation: GOTCHAS first, PROTOCOL second. The protocol is
just work; the traps are what cost time.

```bash
curl http://localhost:1025/api/status
curl -X POST http://localhost:1025/api/focus -H 'Content-Type: application/json' \
     -d '{"position": 8500}'
curl -X POST http://localhost:1025/api/settings -H 'Content-Type: application/json' \
     -d '{"iso": 400, "shutter_angle": 180}'
curl -X POST http://localhost:1025/api/record/start
```

---

## From source

`run_mac.sh` runs the tree, never the binary — that is the one to use while
changing code. Both need `sudo`, for the same unrelated reason.

```bash
git clone https://github.com/ijigen/sigma-fp-bridge.git
cd sigma-fp-bridge
sudo ./run_mac.sh                # creates the venv on first run
.venv/bin/python diagnose.py     # reads the camera, never drives the motor
```

Homebrew is not required: [`libusb-package`](https://pypi.org/project/libusb-package/)
ships a libusb loaded by absolute path, which matters because
[`sudo` strips `DYLD_*`](docs/GOTCHAS.md#2-sudo-strips-dyld_).

Build a single file:

```bash
.venv/bin/python -m pip install pyinstaller
.venv/bin/python -m PyInstaller sigma-fp-bridge.spec
```

Output is `dist/sigma-fp-bridge-v<version>-<os>-<arch>`, one file, about 10 MB.
The version comes from `VERSION` in `mac_bridge_server.py`; the os and arch come
from the machine you build on, not from a constant. It is what gets
attached to a release; it is not committed, because a binary in the tree is
downloaded by everyone who clones and wanted by almost none of them.

Tests need no camera — a fake one stands in:

```bash
for t in tests/test_*.py; do .venv/bin/python "$t"; done
```

---

## How it is put together

```
browser ──HTTP/WS──┐
scripts ──HTTP─────┤
                   ▼
            mac_bridge_server.py     aiohttp; one asyncio loop
                   │
            CameraWorker             one thread owning the camera,
                   │                 with priorities and timeouts
                   ▼
            sigma_fp_focus.py        vendor PTP: focus, settings, capture
            camera_settings.py       settings table, APEX conversion
            movie_settings.py        DataGroupMovie
            recording.py             record, list, download
            capture.py               tethered stills
            ifd.py                   the wire encoding
                   │
                   ▼
              sigma-ptpy → ptpy → pyusb → libusb → Sigma fp
```

USB PTP runs one transaction at a time, so camera access is serialised through a
single worker. Requests carry a priority — a focus command beats a live-view
frame — and stale live-view requests are dropped rather than queued. When an
operation wedges, `/api/status` still answers and names the step it stalled on.

---

## Contributing

Most useful: hardware I do not have. Focus ranges, `GET /api/dump/info5` output,
anything that behaves differently.

Corrections to [PROTOCOL.md](docs/PROTOCOL.md) especially — it was all measured
on one body, and measured once is not the same as true.

---

MIT — see [LICENSE](LICENSE). Not affiliated with SIGMA.
