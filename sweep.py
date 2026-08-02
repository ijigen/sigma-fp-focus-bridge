"""掃過整個對焦行程，每一步抓一張影格並算銳利度。

這是所有後續工作的地基：沒有「真正的合焦位置在哪」這個基準，就沒辦法
判斷任何演算法是好是壞。

順便驗證第一個關鍵假設 —— live view 這條 JPEG 管線裡，還留不留得住
方向訊號（縱向色差造成的紅／藍通道銳利度差）。
"""
import io
import json
import subprocess
import sys
import time

import numpy as np
from PIL import Image

BASE = "http://localhost:1025"


def call(method, path, body=None, timeout=90):
    cmd = ["curl", "-s", "--max-time", str(timeout), "-X", method, BASE + path]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    out = subprocess.run(cmd, capture_output=True).stdout
    try:
        return json.loads(out) if out else {}
    except Exception:
        return {}


def frame(timeout=12):
    """從 MJPEG 串流抓一張完整影格。

    每次開新連線，而不是持續讀同一條 —— 移動對焦之後，舊連線裡還排著
    移動前拍的影格，拿到的會是上一個位置的畫面。
    """
    proc = subprocess.Popen(
        ["curl", "-s", "--max-time", str(timeout), BASE + "/liveview.mjpeg"],
        stdout=subprocess.PIPE)
    buf = b""
    try:
        while len(buf) < 4_000_000:
            chunk = proc.stdout.read(32768)
            if not chunk:
                break
            buf += chunk
            start = buf.find(b"\xff\xd8")
            end = buf.find(b"\xff\xd9", start + 2)
            if start >= 0 and end > 0:
                return buf[start:end + 2]
    finally:
        proc.kill()
    return None


def sharpness(jpeg, crop=0.6):
    """每個通道的梯度能量，取畫面中央那一塊。

    邊緣不取：對焦點在中央，而畫面邊角可能是完全不同距離的東西，
    那會把曲線的峰值拖歪。
    """
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    w, h = im.size
    cw, ch = int(w * crop), int(h * crop)
    im = im.crop(((w - cw) // 2, (h - ch) // 2, (w + cw) // 2, (h + ch) // 2))
    a = np.asarray(im, dtype=np.float32)
    out = {}
    for i, name in enumerate("RGB"):
        c = a[:, :, i]
        dx = np.abs(np.diff(c, axis=1)).mean()
        dy = np.abs(np.diff(c, axis=0)).mean()
        out[name] = float(dx + dy)
    lum = a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    out["L"] = float(np.abs(np.diff(lum, axis=1)).mean()
                     + np.abs(np.diff(lum, axis=0)).mean())
    out["mean"] = float(lum.mean())
    return out


def sweep(lo, hi, steps, settle=0.55, save_dir=None):
    rows = []
    for i in range(steps):
        pos = int(round(lo + (hi - lo) * i / (steps - 1)))
        call("POST", "/api/focus", {"position": pos})
        time.sleep(settle)
        jpg = frame()
        if jpg is None:
            print(f"  {pos}: 抓不到影格")
            continue
        if save_dir:
            open(f"{save_dir}/{pos:06d}.jpg", "wb").write(jpg)
        s = sharpness(jpg)
        s["pos"] = pos
        rows.append(s)
        print(f"  {pos:>6}  L={s['L']:7.3f}  R={s['R']:7.3f}  G={s['G']:7.3f}  "
              f"B={s['B']:7.3f}  R-B={s['R']-s['B']:+7.3f}  亮度={s['mean']:5.1f}")
    return rows


if __name__ == "__main__":
    lo, hi, steps = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    save = sys.argv[4] if len(sys.argv) > 4 else None
    rows = sweep(lo, hi, steps, save_dir=save)
    if save:
        json.dump(rows, open(f"{save}/sweep.json", "w"), indent=1)
