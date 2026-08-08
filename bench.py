"""把每一種對焦方法放在同一個場景上比，結果寫進 FINDINGS.md。

    .venv/bin/python bench.py                  全部方法，各兩輪
    .venv/bin/python bench.py --only staged     只跑一個
    .venv/bin/python bench.py --rounds 4
    .venv/bin/python bench.py --near            只測近焦（重新對焦）
    .venv/bin/python bench.py --far             只測完全失焦

## 真值怎麼來

**停下來一格一格量。** 鏡頭停著的時候相機回報的是真實位置（行進中回報的
是指令位置），所以停著量是這台機器上唯一的真值來源。

真值在**開頭和結尾各量一次**。場景會漂（瓶子被碰到、光線變、人走動），
而今天已經因為拿相隔二十分鐘的兩次量測互比而做出過錯誤結論。漂超過門檻
就把整批結果標成不可信。

## 為什麼要交錯跑

同一輪裡每個方法各跑一次，再進下一輪 —— 不是「A 跑五次再換 B」。慢慢漂
的場景會把先跑的和後跑的系統性地分開，那個差異看起來會很像方法的差異。

## 誤差怎麼換算成「看得出來嗎」

位置誤差本身不直觀。真值那次掃描順便給了完整的離焦曲線，所以可以直接查
「停在這個位置時，銳利度是峰值的百分之幾」。**那才是使用者看得到的東西。**
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

import client
from cdaf import BOX_FRAC, centre_box
from client import request
from focus.sharpness import DEFAULT, gray
from focus.sources import LensDriver, LiveFrames

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "真值": (1, "停下來每 40 單位、每格 5 幀取中位；前後各量一次防場景漂"),
}

#: 真值掃描的格距（單位）與半寬。
TRUTH_STEP, TRUTH_HALF = 40.0, 700.0
#: 每格量幾幀取中位數。
TRUTH_FRAMES = 5
#: 前後兩次真值差超過這麼多單位，就判定場景漂了。
DRIFT_MAX = 120.0
#: 真值掃描的峰谷比低於這個就拒跑 —— 框裡沒有可對的東西。
#:
#: 踩過：框落在瓶身的空白處（框內銳利度 0.0002），整批 bench 照跑，六個
#: 方法全部「誤差幾百到幾千、銳利度 9%」。那不是方法的問題，是輸入是垃圾。
#: **測量工具必須自己認得出沒有訊號，不然它會很有自信地產出一張表。**
MIN_TRUTH_SPAN = 8.0
#: 近焦測試的起點離真峰多遠；完全失焦的起點離多遠。
NEAR_OFFSET, FAR_OFFSET = 350.0, 4200.0


def _methods():
    """名字 → (函式, 一句話特性)。加新方法只要在這裡登記。"""
    import hunt
    return {
        # ── 原理 A：掃描擬合 ── 收集一堆樣本，最後一次擬合整條曲線。
        #    誤差隨樣本數平均掉。
        "A1-固定窗口": (hunt.hunt,
                        "近掃→粗掃→精掃，每段窗口固定，來回擬合"),
        "A2-合併來回": (hunt.chase,
                        "取消階段，慢速區跟著猜測移動"),
        "A3-逐輪收縮": (hunt.zigzag,
                        "每輪範圍和速度一起縮，輪內擬合、輪間幾何收斂"),
        "A4-定位+量測": (hunt.stages,
                         "定方向→全速定位一趟→慢速量測一趟→擬合"),
        # ── 原理 B：爬山折返 ── 折返點本身就是答案，取中點。
        #    誤差全押在兩三個決定上。
        "B1-固定速度": (hunt.climb,
                        "變糊就掉頭，分輪降速細修"),
        "B2-遞減速度": (hunt.puller,
                        "越清楚轉得越慢（方向翻轉壞掉，不可用）"),
        # ── 原理 E：平台停止 ── 問「不再變好了嗎」，可以在平台裡就停。
        #    不折返，所以按 SPEC 的定義不是抽風。DESIGN 第七節。
        "E1-平台停止": (hunt.plateau_only,
                        "升幅趨緩就停，不折返、不擬合"),
        "E2-平台+擬合": (hunt.plateau,
                         "停下來後用沿路收到的樣本再擬一次峰"),
        # ── 原理 C：形狀反解 ── 量一次曲線形狀，之後兩三點反推。
        #    需要先有形狀（measure_shape），bench 不能單獨跑。
        #
        # ── 組合型 D ── 不同階段用不同原理。
        #    D1 已測：定位用 A、量測用 C。快 0.2 秒但誤差差 3 倍（284 對 95）
        #    —— 反解完全靠形狀曲線，而形狀每次量出來都不一樣
        #    （198 / 454 / 552 / 601）。掃描不需要形狀。**不採用。**
    }


class Rig:
    def __init__(self, box_frac=BOX_FRAC, at=None):
        st = request("GET", "/api/status")
        self.lo, self.hi = st["focus_range"]
        self.box = centre_box(box_frac)
        if at:
            fx, fy = (float(v) for v in at.split(","))
            self.box = {**self.box, "x": 1620.0 * fx - self.box["w"] / 2,
                        "y": 911.0 * fy - self.box["h"] / 2}
        self.stream = client.FrameStream()
        while self.stream.latest is None:
            time.sleep(0.02)
        self.motion = client.Motion(
            float(request("GET", "/api/focus")["focus_position"]))
        self.driver = LensDriver(self.motion)
        self.frames = LiveFrames(self.stream)
        self._it = iter(self.frames)

    def sharp_at(self, pos, n=TRUTH_FRAMES):
        """開到 pos，**停穩**再量 n 幀取中位數。"""
        self.driver.go(time.time(), pos)
        t0 = time.time()
        while time.time() - t0 < 0.8:
            next(self._it, None)
        vs = []
        deadline = time.time() + 2.0
        while len(vs) < n and time.time() < deadline:
            f = next(self._it, None)
            if f is None or f.jpeg is None:
                continue
            g = gray(f.jpeg, self.box)
            if g is not None:
                vs.append(DEFAULT(*g))
        return float(np.median(vs)) if vs else None

    def truth(self, around=None):
        """回傳 (峰位, 位置陣列, 銳利度陣列)。around 沒給就先粗找一次。"""
        if around is None:
            grid = np.linspace(self.lo, self.hi, 15)
            v = [self.sharp_at(p, 3) or 0.0 for p in grid]
            around = float(grid[int(np.argmax(v))])
        g = np.arange(around - TRUTH_HALF, around + TRUTH_HALF + 1, TRUTH_STEP)
        g = g[(g >= self.lo) & (g <= self.hi)]
        v = np.array([self.sharp_at(p) or 0.0 for p in g])
        i = int(np.argmax(v))
        # 三點拋物線細化，但只在內部
        if 0 < i < len(g) - 1:
            j = slice(i - 1, i + 2)
            c = np.polyfit(g[j], v[j], 2)
            if c[0] < 0:
                pk = -c[1] / (2 * c[0])
                if g[j].min() <= pk <= g[j].max():
                    return float(pk), g, v
        return float(g[i]), g, v

    def close(self):
        self.stream.close()
        self.motion.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--rounds", type=int, default=2)
    ap.add_argument("--only", help="只跑這個方法")
    ap.add_argument("--near", action="store_true", help="只測近焦")
    ap.add_argument("--far", action="store_true", help="只測完全失焦")
    ap.add_argument("--box", type=float, default=BOX_FRAC)
    ap.add_argument("--at", metavar="x,y")
    args = ap.parse_args()

    methods = _methods()
    if args.only:
        if args.only not in methods:
            print(f"沒有這個方法。有的是：{'、'.join(methods)}")
            return 1
        methods = {args.only: methods[args.only]}
    cases = ([("近焦", NEAR_OFFSET)] if args.near else
             [("失焦", FAR_OFFSET)] if args.far else
             [("近焦", NEAR_OFFSET), ("失焦", FAR_OFFSET)])

    rig = Rig(args.box, args.at)
    try:
        print("量真值（停下來一格一格）…")
        truth0, gp, gv = rig.truth()
        top = float(gv.max())
        span = top / max(float(gv.min()), 1e-12)
        print(f"  真峰 {truth0:.0f}   峰值銳利度 {top:.4f}"
              f"   峰谷比 {span:.1f}×   量了 {len(gp)} 格")
        if span < MIN_TRUTH_SPAN:
            print(f"\n✗ 峰谷比只有 {span:.1f}×（要 {MIN_TRUTH_SPAN:.0f}× 以上）"
                  f"—— 量測框裡沒有可對的東西，不跑。")
            print("  把框移到有紋理的地方：bench.py --at 0.41,0.30")
            return 1
        print()

        def frac(pos):
            """停在 pos 時，銳利度是峰值的幾成 —— 使用者看得到的那個數字。"""
            return float(np.interp(pos, gp, gv)) / top

        rows = {}
        for r in range(args.rounds):
            for name, (fn, _) in methods.items():
                for label, off in cases:
                    sgn = 1.0 if (r % 2 == 0) else -1.0
                    start = float(np.clip(truth0 + sgn * off, rig.lo, rig.hi))
                    rig.driver.go(time.time(), start)
                    t0 = time.time()
                    while time.time() - t0 < 0.6:
                        next(rig._it, None)
                    t0 = time.time()
                    pos, used, why = fn(rig.frames, rig.driver, rig.box,
                                        start=start, lo=rig.lo, hi=rig.hi,
                                        log=lambda *_: None)
                    # **等鏡頭真的停穩再讀落點。** 相機在行進中回報的是指令
                    # 位置，讀太早會讀到上一輪的位置 —— 踩過一次，六個方法
                    # 全被記成誤差幾百到幾千，而它們其實是對的。
                    ran = time.time() - t0
                    landed, stable = None, 0
                    while time.time() - t0 < ran + 3.0:
                        v = float(request("GET",
                                          "/api/focus")["focus_position"])
                        stable = stable + 1 if v == landed else 0
                        landed = v
                        if stable >= 3:
                            break
                        time.sleep(0.08)
                    took = time.time() - t0
                    rows.setdefault((name, label), []).append(
                        (took, (landed - truth0) if pos is not None else None,
                         used, why))
                    print(f"  第{r+1}輪 {name:<8}{label}  "
                          + (f"{landed - truth0:+6.0f} 單位"
                             f"  {frac(landed)*100:>3.0f}%" if pos is not None
                             else "   失敗      ")
                          + f"  {took:>4.1f}s  {used:>3} 樣本  {why}")

        print("\n再量一次真值（確認場景沒漂）…")
        truth1, _, _ = rig.truth(around=truth0)
        drift = truth1 - truth0
        print(f"  {truth0:.0f} → {truth1:.0f}，漂 {drift:+.0f} 單位"
              + ("" if abs(drift) <= DRIFT_MAX else "  ⚠️ 超過門檻，結果不可信"))

        print(f"\n{'方法':<10}{'情況':<6}{'中位時間':>9}{'誤差中位':>9}"
              f"{'最差':>7}{'銳利度':>8}{'失敗':>6}")
        print("─" * 56)
        for (name, label), got in rows.items():
            ok = [g for g in got if g[1] is not None]
            if not ok:
                print(f"{name:<10}{label:<6}{'':>9}{'全部失敗':>9}")
                continue
            t = np.median([g[0] for g in ok])
            e = np.abs([g[1] for g in ok])
            f = np.median([frac(truth0 + g[1]) for g in ok])
            print(f"{name:<10}{label:<6}{t:>8.1f}s{np.median(e):>9.0f}"
                  f"{e.max():>7.0f}{f*100:>7.0f}%{len(got)-len(ok):>6}")
    finally:
        rig.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
