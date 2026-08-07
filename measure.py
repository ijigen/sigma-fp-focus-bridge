"""在錄好的素材上做離線量測。**完全離線，不動馬達。**

    .venv/bin/python measure.py sharpness data/still data/dark    # 比較算子
    .venv/bin/python measure.py geometry  data/rectest data/t3    # 幾何的真實誤差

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
from focus.sharpness import DEFAULT, OPERATORS, gray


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


#: 頂點要離造訪範圍的兩端至少這麼遠（佔範圍的比例），才算「峰被框住了」。
#:
#: **不加這道檢查，量到的是模型自己。** 鏡頭走過的範圍是模型指揮的，所以模型
#: 偏到哪裡、樣本就集中在哪裡；頂點落在邊緣時，擬合只是把它拉回樣本的重心。
VERTEX_MARGIN = 0.15
#: 一個尺寸區間至少要有這麼多幀。
MIN_FRAMES = 25
#: 景深半寬。
DOF = 145.0


def vertices(path, nbins=10):
    """從**跟焦**素材反推 (臉寬, 真實對焦位置)。回傳落在範圍內部的那些。

    真值哪裡來：**跟焦滯後讓每個臉寬都被在一段位置範圍內造訪過，那段裡最銳利
    的位置就是答案**（見 FINDINGS〈位置↔距離屬於鏡頭〉）。掃描確認的配對太少
    （四份跟焦素材加起來只有六次掃描，其中一次還是中毒的），這是唯一夠用的
    真值來源。

    **兩個陷阱，都擋掉了：**

    - 頂點在邊緣的區間不算 —— 見 `VERTEX_MARGIN`
    - 信心 <0.75 的臉寬不算 —— 見 FINDINGS〈一糊一糊是偵測失敗〉
    """
    r = Reader(path)
    _, rows = r.side("cues")
    rec = []
    for x, ro in zip(r.frames, rows):
        fa = (ro or {}).get("face")
        if not (fa and fa.get("box") and x.get("pos") is not None):
            continue
        if fa.get("conf", 0) < 0.75 or not fa.get("trusted", True):
            continue
        got = gray(r.jpeg(x), fa["box"])
        if got:
            rec.append((fa["size"], x["pos"], DEFAULT(*got)))
    if not rec:
        return []
    sz = np.array([a for a, _, _ in rec])
    po = np.array([b for _, b, _ in rec])
    sh = np.array([c for _, _, c in rec])
    edges = np.geomspace(sz.min(), sz.max() * 1.001, nbins + 1)
    out = []
    for i in range(nbins):
        m = (sz >= edges[i]) & (sz < edges[i + 1])
        if m.sum() < MIN_FRAMES:
            continue
        p, v = po[m], sh[m]
        c = np.polyfit(p, v, 2)
        if c[0] >= 0:                      # 開口向上 = 這個區間沒有峰
            continue
        vx = -c[1] / (2 * c[0])
        lo, hi = p.min(), p.max()
        pad = VERTEX_MARGIN * (hi - lo)
        if not (lo + pad <= vx <= hi - pad):
            continue
        out.append((float(np.median(sz[m])), float(vx), int(m.sum()), float(hi - lo)))
    return out


def geometry(paths):
    """幾何的**樣本外**誤差：用同一份的其他點擬，預測留掉的那一個。

    **樣本內殘差不算數** —— 那是內部一致性，這個專案的第三條規矩。
    """
    got = {}
    for path in paths:
        vs = vertices(path)
        got[path] = vs
        print(f"\n{path}   {len(vs)} 個區間的頂點落在範圍內部")
        for szm, vx, n, rng in vs:
            print(f"   臉寬 {szm:6.0f}  位置 {vx:8.0f}  n={n:4}  造訪範圍 {rng:5.0f}")

    print("\n── 每份內部的留一驗證 ─────────────────────────────────")
    for path, vs in got.items():
        if len(vs) < 3:
            print(f"{path}: 點太少（{len(vs)}）"); continue
        s = np.array([a for a, _, _, _ in vs]); y = np.array([b for _, b, _, _ in vs])
        print(f"{path}   跨度 {s.max()/s.min():.1f}×")
        for deg, nm in ((1, "線性"), (2, "二次")):
            if len(vs) < deg + 2:
                continue
            e = []
            for i in range(len(vs)):
                m = np.ones(len(vs), bool); m[i] = False
                e.append(np.polyval(np.polyfit(s[m], y[m], deg), s[i]) - y[i])
            e = np.abs(e)
            print(f"   {nm}：中位 {np.median(e):5.0f} 單位（{np.median(e)/DOF:.1f} 景深）"
                  f"   最壞 {e.max():6.0f}（{e.max()/DOF:.1f}）")

    print("\n── 跨錄影：拿一份擬、預測另一份（線性）──────────────")
    for a, va in got.items():
        for b, vb in got.items():
            if a == b or len(va) < 2 or not vb:
                continue
            sa = np.array([x for x, _, _, _ in va]); ya = np.array([y for _, y, _, _ in va])
            sb = np.array([x for x, _, _, _ in vb]); yb = np.array([y for _, y, _, _ in vb])
            m = (sb >= sa.min()) & (sb <= sa.max())
            if not m.any():
                continue
            e = np.abs(np.polyval(np.polyfit(sa, ya, 1), sb[m]) - yb[m])
            print(f"   {a} → {b}：{m.sum()} 點，中位差 {np.median(e):4.0f} 單位"
                  f"（{np.median(e)/DOF:.1f} 景深）")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    for name, help_ in (("sharpness", "比較銳利度算子"),
                        ("geometry", "幾何的樣本外誤差")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("paths", nargs="+")
    args = ap.parse_args()
    if args.what == "geometry":
        return geometry(args.paths)
    run(args.paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
