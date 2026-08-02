"""量測「下指令 → 影像上看得到」的延遲。

這決定控制迴路能跑多快。持續讀同一條 MJPEG 連線（不是每次重開），
在中途下一個大步移動，看銳利度從第幾張開始變。
"""
import io
import json
import subprocess
import threading
import time

import numpy as np
from PIL import Image

BASE = "http://localhost:1025"


class Stream:
    """背景讀 MJPEG，永遠保留最新一張影格與它的到達時間。"""

    def __init__(self):
        self.proc = subprocess.Popen(
            ["curl", "-s", "--max-time", "120", BASE + "/liveview.mjpeg"],
            stdout=subprocess.PIPE)
        self.latest = None
        self.frames = []
        self.stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        buf = b""
        while not self.stop:
            chunk = self.proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2)
                if a < 0 or b < 0:
                    break
                self.latest = (time.time(), buf[a:b + 2])
                buf = buf[b + 2:]

    def close(self):
        self.stop = True
        self.proc.kill()


def sharp(jpeg, crop=0.5):
    im = Image.open(io.BytesIO(jpeg)).convert("L")
    w, h = im.size
    cw, ch = int(w * crop), int(h * crop)
    a = np.asarray(im.crop(((w-cw)//2, (h-ch)//2, (w+cw)//2, (h+ch)//2)), np.float32)
    return float((np.abs(np.diff(a, axis=1)).mean()
                  + np.abs(np.diff(a, axis=0)).mean()) / a.mean())


def move(pos):
    subprocess.run(["curl", "-s", "--max-time", "10", "-X", "POST",
                    "-H", "Content-Type: application/json",
                    "-d", json.dumps({"position": int(pos)}),
                    BASE + "/api/focus"], capture_output=True)
