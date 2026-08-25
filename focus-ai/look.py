"""用眼睛驗收對焦，不要只看數字。

為什麼要有這個：整整一段開發我只讀銳利度、殘差、散布，從來沒看過畫面。
結果是好幾個結論建在看不見的東西上 —— 而使用者一眼就看得出「根本沒對到
臉」「瘋狂拉焦」。

畫面還會說出數字說不出的事。第一次看的時候就發現：房間很暗（低對比 →
銳利度量測本來就噪）、主體偏右而畫面中央是有強紋理的門（所以掃中央會鎖
到背景）。那兩件事解釋了先前一整批莫名其妙的結果。

    .venv/bin/python look.py                # 現在這一張
    .venv/bin/python look.py --sweep 300    # 目前位置 ±300 的對照條
    .venv/bin/python look.py --at 6019      # 指定位置

輸出在 /tmp/look/。暗的畫面會自動拉亮拉對比 —— 要判斷的是銳不銳利，
不是曝光。
"""
from __future__ import annotations

import argparse
import io
import pathlib
import sys
import time

from PIL import Image, ImageDraw, ImageEnhance, ImageOps

import client
import cues
from client import request
from focus import sharpness

OUT = pathlib.Path("/tmp/look")
#: 裁切臉框的幾倍 —— 留一點周圍才看得出對焦落在哪個平面上。
CROP = 1.5
#: 放大幾倍。看銳利度要看到像素。
ZOOM = 2


def enhance(im):
    """拉亮拉對比。判斷銳不銳利跟曝光無關，而暗的畫面看不出差別。"""
    im = im.convert("L")
    im = ImageOps.autocontrast(im, cutoff=1)
    return ImageEnhance.Contrast(im).enhance(1.6)


def grab(stream, face, motion=None, pos=None, settle=1.0):
    """（可選）移到某個位置，取一張新影格，回傳 (裁好的圖, 銳利度, 位置)。"""
    if motion is not None and pos is not None:
        motion.go(pos)
        time.sleep(settle)
    got = None
    deadline = time.time() + 2.0
    while time.time() < deadline:
        got = stream.take()
        if got:
            break
        time.sleep(0.01)
    if not got:
        return None, None, pos
    meta, jpeg = got
    o = face.measure(jpeg, 0.0)
    im = Image.open(io.BytesIO(jpeg))
    if o:
        b = o.box
        w, h = b["w"] * CROP, b["h"] * CROP
        im = im.crop((max(0, int(b["cx"] - w / 2)), max(0, int(b["cy"] - h / 2)),
                      int(b["cx"] + w / 2), int(b["cy"] + h / 2)))
    v = sharpness.measure(jpeg, o.box if o else None)
    im = enhance(im)
    im = im.resize((im.width * ZOOM, im.height * ZOOM), Image.LANCZOS)
    return im, v, (meta.get("pos") if pos is None else pos)


def strip(tiles, path):
    """把幾張圖並成一條，每張標上位置和銳利度。"""
    tiles = [t for t in tiles if t[0] is not None]
    if not tiles:
        return None
    W = sum(t[0].width for t in tiles)
    H = max(t[0].height for t in tiles)
    out = Image.new("L", (W, H + 26), 255)
    d = ImageDraw.Draw(out)
    x = 0
    for im, label in tiles:
        out.paste(im, (x, 26))
        d.text((x + 6, 6), label, fill=0)
        d.line([(x, 0), (x, H + 26)], fill=0)
        x += im.width
    OUT.mkdir(exist_ok=True)
    out.save(path, quality=92)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sweep", type=float,
                    help="以目前位置為中心，做 ±這麼多的對照條")
    ap.add_argument("--at", type=float, help="移到這個位置再看")
    ap.add_argument("--steps", type=int, default=5)
    args = ap.parse_args()

    OUT.mkdir(exist_ok=True)
    stream = client.FrameStream()
    while stream.latest is None:
        time.sleep(0.02)
    face = cues.FaceCue()
    here = float(request("GET", "/api/focus")["focus_position"])
    motion = client.Motion(here)
    time.sleep(0.3)

    try:
        if args.sweep:
            half, n = args.sweep, max(3, args.steps)
            centre = args.at if args.at else here
            tiles = []
            for i in range(n):
                p = centre - half + 2 * half * i / (n - 1)
                im, v, _ = grab(stream, face, motion, p)
                tiles.append((im, f"{p:.0f}  {v:.3f}" if v else f"{p:.0f}"))
                print(f"  {p:>7.0f}   {v:.4f}" if v else f"  {p:>7.0f}   —")
            motion.go(centre)
            print(f"→ {strip(tiles, OUT / 'sweep.jpg')}")
        else:
            im, v, p = grab(stream, face, motion,
                            args.at if args.at else None)
            if im is None:
                print("拿不到影格")
                return 1
            im.save(OUT / "now.jpg", quality=92)
            print(f"位置 {p}   銳利度 {v:.4f}" if v else f"位置 {p}")
            print(f"→ {OUT / 'now.jpg'}")
    finally:
        stream.close()
        motion.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
