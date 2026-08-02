# focus_ai

Working towards autofocus the fp cannot do itself. Experimental; not part of the
bridge and not in the release binary.

It talks to the bridge over HTTP, which keeps the heavy dependencies out of a
7 MB single-file download and means this can be rewritten without touching a
camera driver that works.

Start with [FINDINGS.md](FINDINGS.md) — what the lens does and does not give
away, all of it measured.

```bash
.venv/bin/python -m pip install numpy pillow
.venv/bin/python focus_ai/sweep.py 5974 11116 22 /tmp/out
```

Requires the bridge running: `sudo ./dist/sigma-fp-bridge-macos-arm64`.
