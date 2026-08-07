"""在錄好的離焦曲線上重播規則。**不動鏡頭、不用相機、不用主體。**

    .venv/bin/python simulate.py stop    data/still data/close    # 停止規則
    .venv/bin/python simulate.py wobble  data/still data/close    # 看不見的擺動

## 為什麼這能算數

分段掃描把鏡頭停在每一格上量，所以位置是**精確**的；來回各一趟，所以同一個
位置量了兩次 —— **那兩次的差就是雜訊，不需要另外估**。

有了「真實的曲線形狀」加「真實的雜訊」，任何**只讀銳利度、只決定要不要繼續走**
的規則都可以離線重播。這涵蓋了停止規則和擺動兩者。

## 為什麼它是樂觀的上界

分段掃描的每一格都是**鏡頭停穩之後**量的。真正的接近是連續移動，那會多兩樣
東西，兩樣都讓事情變難：

    位置映射誤差   相機在行進中回報的是指令位置（見 FINDINGS）
    動態模糊       鏡頭在動，畫面本身就糊

實測今天：連續掃描算出來的 σ 是垃圾（非單調、亂跳），分段的乾淨。
**所以這裡的數字是「最好的情況」。過不了這一關就一定不用做了；過了也還要實測。**
"""
from __future__ import annotations

import argparse
import collections
import sys

import numpy as np

from focus.record import Reader
from focus.sharpness import DEFAULT, gray

#: 方法版號 —— **行為變了就 +1**。
METHODS = {
    "離線重播": (1, "在錄好的分段掃描曲線上重播規則，雜訊取自兩趟的差"),
}

#: 景深半寬（單位）。見 FINDINGS〈位置對屈光度是二次式〉。
DOF = 145.0
#: 鏡頭移動中的幀率。**不是靜止時的 28** —— 見 FINDINGS〈硬限制〉。
FPS_MOVING = 20.0


def curve(path, box=None, op=DEFAULT):
    """讀一份分段掃描 → (位置, 每格的兩趟值)。

    **量測框固定**：取整份錄影裡最銳利的那一幀的臉框；沒有臉就用畫面中央。
    見 FINDINGS：用每幀各自偵測到的框會讓量測區域跟著移動。
    """
    r = Reader(path)
    try:
        _, rows = r.side("cues")
    except Exception:
        rows = [None] * len(r.frames)
    if box is None:
        best = None
        for x, ro in zip(r.frames, rows):
            fa = (ro or {}).get("face")
            if fa and fa.get("box"):
                got = gray(r.jpeg(x), fa["box"])
                if got and (best is None or op(*got) > best[0]):
                    best = (op(*got), fa["box"])
        box = best[1] if best else {"x": 1620 * .35, "y": 911 * .35,
                                    "w": 1620 * .30, "h": 911 * .30}
    d = collections.defaultdict(list)
    for x in r.frames:
        got = gray(r.jpeg(x), box)
        if got and x.get("pos") is not None:
            d[round(x["pos"])].append(op(*got))
    pos = np.array(sorted(d), float)
    return pos, [d[p] for p in pos], box


def _shape(pos, lanes):
    """→ (位置, 平均值, 每格的兩趟差)。只留量到兩趟的格。"""
    keep = [i for i, v in enumerate(lanes) if len(v) >= 2]
    p = pos[keep]
    v = np.array([np.mean(lanes[i]) for i in keep])
    n = np.array([abs(lanes[i][0] - lanes[i][1]) for i in keep])
    return p, v, n


# ── 一、停止規則 ────────────────────────────────────────────────────────
def stop(paths, rates=(400., 800., 1600.), runs=(3, 5), fracs=(0.02, 0.05)):
    """從遠處走向峰，問「不再變好了嗎」就停。**不折返。**

    量過而失敗的爬山問的是「變糟了嗎」—— 那必須先開過頭，而開過頭就是抽風
    （SPEC 第一節）。這裡問的是導數趨近零，可以在平台裡就停。

    停在平台裡就夠了：離峰 ±123 單位銳利度只掉 10%，而十分之一個景深看不出來。

    **必須先真的爬升過才准停。** 第一版沒有這道守衛，於是規則在起點就觸發 ——
    離峰很遠的地方曲線也是平的，「不再變好」在那裡同樣成立。`hunt.py` 早就用
    `PULL_RISE` 擋這件事，模擬又獨立撞到一次。
    """
    for path in paths:
        pos, lanes, box = curve(path)
        p, v, n = _shape(pos, lanes)
        if len(p) < 6:
            print(f"{path}: 格數不足"); continue
        peak = p[int(np.argmax(v))]
        noise = float(np.median(n / np.maximum(v, 1e-12)))   # 相對雜訊
        print(f"\n{path}   {len(p)} 格   峰 {peak:.0f}   "
              f"相對雜訊中位 {noise*100:.1f}%   框寬 {box['w']:.0f}px")
        print(f"{'速度':>6}{'連續N':>6}{'門檻':>7}"
              f"{'誤差中位':>10}{'最壞':>10}{'停在平台內':>10}"
              f"   （80 趟：40 個雜訊實現 × 兩個方向）")
        for rate in rates:
            step = rate / FPS_MOVING            # 每個樣本走多遠
            for run in runs:
                for frac in fracs:
                    # **跑 40 次不同的雜訊實現** —— 單一實現說不了話，
                    # 而整個問題就是「雜訊會不會讓它停錯地方」。
                    err = []
                    for seed in range(40):
                        rng = np.random.default_rng(seed)
                        for sign in (+1, -1):
                            start = p.min() if sign > 0 else p.max()
                            landed = _walk(p, v, noise, start, sign, step,
                                           run, frac, rng)
                            err.append(abs(landed - peak) if landed is not None
                                       else np.nan)
                    e = np.array(err)
                    good = np.isfinite(e)
                    inside = float((e[good] <= 123).mean() * 100) if good.any() else 0
                    print(f"{rate:>6.0f}{run:>6}{frac*100:>6.0f}%"
                          f"{np.nanmedian(e):>10.0f}{np.nanmax(e):>10.0f}"
                          f"{inside:>9.0f}%")
    return 0


#: 要比這一趟的第一個樣本高這麼多倍，才算「真的爬升過」，才准停。
#: 見 `hunt.PULL_RISE`（那裡是 1.6）。
RISE = 1.5


def _walk(p, v, noise, start, sign, step, run, frac, rng=None):
    """走一趟。回傳停在哪（None = 走完整段都沒停）。

    **每個樣本加一次雜訊** —— 用實測的相對雜訊，因為真正卡住這個規則的就是
    「平台上的變化率比雜訊小」。
    """
    rng = rng or np.random.default_rng(0)
    x = start
    hist = []
    lo, hi = p.min(), p.max()
    while lo <= x <= hi:
        s = float(np.interp(x, p, v)) * (1 + rng.normal(0, noise))
        hist.append(s)
        climbed = hist[0] > 0 and max(hist) / hist[0] >= RISE
        if climbed and len(hist) > run:
            base = hist[-run - 1]
            # 連續 run 個樣本的總升幅低於門檻 → 不再變好了
            if base > 0 and (hist[-1] - base) / base < frac:
                return x
        x += sign * step
    return None


# ── 二、看不見的擺動 ────────────────────────────────────────────────────
def wobble(paths, fracs=(0.10, 0.15, 0.25)):
    """DESIGN 第十六節的第一步：**先問有沒有好處。**

    給定振幅 A，訊號是 `S(p+A) − S(p−A)`（那是鎖相能拿到的東西），雜訊是同一
    位置兩趟的差。訊噪比不夠的話這條路就不成立，可見度根本不用測。

    振幅用**局部景深的比例**，不是固定單位 —— 見 FINDINGS。
    """
    for path in paths:
        pos, lanes, box = curve(path)
        p, v, n = _shape(pos, lanes)
        if len(p) < 6:
            print(f"{path}: 格數不足"); continue
        peak = p[int(np.argmax(v))]
        rel_noise = float(np.median(n / np.maximum(v, 1e-12)))
        print(f"\n{path}   峰 {peak:.0f}   相對雜訊中位 {rel_noise*100:.1f}%"
              f"   格距 {np.median(np.diff(p)):.0f} 單位")
        print(f"{'振幅':>8}{'離峰':>8}{'訊號':>9}{'訊噪比':>9}"
              f"{'積分幾幀到 3σ':>15}")
        for frac in fracs:
            A = frac * DOF
            for off in (0.5, 1.0, 2.0):
                x = peak + off * DOF
                if not (p.min() <= x - A and x + A <= p.max()):
                    continue
                s_hi = float(np.interp(x + A, p, v))
                s_lo = float(np.interp(x - A, p, v))
                mid = float(np.interp(x, p, v))
                sig = abs(s_hi - s_lo) / max(mid, 1e-12)
                snr = sig / max(rel_noise, 1e-12)
                # 平均 N 幀讓雜訊降 √N；要到 3σ 需要 N = (3/snr)²
                # 平均 N 幀讓雜訊降 √N；至少要一幀
                need = max(1.0, (3.0 / snr) ** 2) if snr > 0 else np.inf
                print(f"{frac*100:>7.0f}%{off:>7.1f}景深{sig*100:>8.2f}%"
                      f"{snr:>9.2f}{need:>15.0f}")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="what", required=True)
    for name, help_ in (("stop", "停止規則"), ("wobble", "看不見的擺動")):
        s = sub.add_parser(name, help=help_)
        s.add_argument("paths", nargs="+")
    a = ap.parse_args()
    return (stop if a.what == "stop" else wobble)(a.paths)


if __name__ == "__main__":
    sys.exit(main())
