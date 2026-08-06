"""在錄好的掃描資料上比較銳利度算子。**完全離線，不動馬達。**

    .venv/bin/python measure.py sharpness data/still data/dark

## 三個指標，兩個不需要真值

**兩趟差** —— 雙向掃描時，去程和回程各給一個峰位。它們的分歧是算子可靠度的
直接量度，**而且完全不需要外部真值**。這是最乾淨的一個。

**對比**（峰/谷）—— 訊號有多強。低對比表示這個算子在這個範圍裡分不出東西，
而我們的搜尋門檻就是拿這個在比。

**峰位** —— 需要真值，所以只當參考。真值只有一個來源：**用眼睛看**
（`look.py`）。算子之間對峰位有分歧時，去看圖，不要投票。

## 為什麼要有負對照

`正規化（壞的）` 是已知會失效的那個算子。任何結論如果不能在同一份資料上明確
分開它和其他算子，那就是**量測方法有問題**，不是算子有問題。
"""
from __future__ import annotations

import argparse
import sys

import numpy as np

from focus.record import Reader
from focus.sharpness import OPERATORS, gray


def curve(r, rows, op, box=None):
    """整份錄影跑一次算子。回傳 (位置, 值) 陣列。

    **用固定的框，不是每幀各自偵測到的框。** 比較算子的前提是「同一塊區域，
    只有焦點在變」；每幀用各自的框等於量測區域一直在動。而且臉一糊偵測器就
    找不到，曲線的尾巴會跟著消失 —— 實測回程樣本從 62 掉到 20。
    """
    if box is None:
        best = None
        for x, ro in zip(r.frames, rows):
            fa = (ro or {}).get("face")
            if fa and fa.get("box"):
                got = gray(r.jpeg(x), fa["box"])
                if got is None:
                    continue
                v = OPERATORS["帶通（現用）"](*got)
                if best is None or v > best[0]:
                    best = (v, fa["box"])
        box = best[1] if best else None
    out = []
    for x in r.frames:
        got = gray(r.jpeg(x), box)
        if got is not None and x.get("pos") is not None:
            out.append((x["pos"], op(*got)))
    return np.array(out, float), box


def peak(seg, half=2):
    """峰位。三點拋物線，**只能內插不能外插**。

    少了這道檢查，實測它把峰外插到 2712，而掃描最低只到 3228 —— 得出「影像
    年齡 0.448 秒」這種垃圾（正確值 0.30）。
    """
    s = seg[np.argsort(seg[:, 0])]
    i = int(np.argmax(s[:, 1]))
    lo, hi = max(0, i - half), min(len(s), i + half + 1)
    x, y = s[lo:hi, 0], s[lo:hi, 1]
    if len(x) < 3:
        return s[i, 0]
    c = np.polyfit(x, y, 2)
    if c[0] >= 0:
        return s[i, 0]
    v = -c[1] / (2 * c[0])
    return v if x.min() <= v <= x.max() else s[i, 0]


def maxima(seg, rel=0.25):
    """局部極大值的個數。假峰會讓搜尋落在錯的地方。

    只數高過峰值這個比例的，不然雜訊會製造一堆微小的起伏。
    """
    s = seg[np.argsort(seg[:, 0])]
    y = s[:, 1]
    if len(y) < 5:
        return 0
    thr = y.min() + rel * (y.max() - y.min())
    return int(sum(1 for i in range(1, len(y) - 1)
                   if y[i] > y[i - 1] and y[i] >= y[i + 1] and y[i] > thr))


def run(paths):
    for path in paths:
        r = Reader(path)
        _, rows = r.side("cues")
        pos = [x.get("pos") for x in r.frames]
        turn = pos.index(max(p for p in pos if p is not None))
        iso = (r.meta.get("camera") or {}).get("iso")
        print(f"\n{path}   ISO {iso}   {len(r.frames)} 幀   "
              f"{r.meta.get('note') or ''}")
        print(f"{'算子':<18}{'峰':>8}{'兩趟差':>9}{'對比':>9}{'局部極大':>10}")
        print("─" * 56)
        box = None
        for name, op in OPERATORS.items():
            a, box = curve(r, rows, op, box)
            if len(a) < 8:
                print(f"{name:<18}   資料不足")
                continue
            up = a[:turn + 1]
            dn = a[turn:]
            pu = peak(up) if len(up) >= 3 else None
            pd = peak(dn) if len(dn) >= 3 else None
            both = (f"{abs(pu-pd):>8.0f}" if pu is not None and pd is not None
                    else f"{'—':>8}")
            p = peak(a)
            span = a[:, 1].max() / max(a[:, 1].min(), 1e-12)
            print(f"{name:<18}{p:>8.0f}{both}{span:>8.1f}×{maxima(a):>9}")
        print(f"（框：中心 {box['cx']:.0f},{box['cy']:.0f}  寬 {box['w']:.0f}）"
              if box else "")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    s = sub.add_parser("sharpness", help="比較銳利度算子")
    s.add_argument("paths", nargs="+")
    args = ap.parse_args()
    run(args.paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
