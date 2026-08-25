"""中心對比對焦。**不用臉、不用曲線、不用幾何、不用預測。**

    .venv/bin/python cdaf.py              對一次就停
    .venv/bin/python cdaf.py --keep       一直盯著，糊了就重對
    .venv/bin/python cdaf.py --box 0.25   中心框佔畫面短邊的比例（預設 0.3）
    .venv/bin/python cdaf.py --near       只搜近的一半行程（快一倍）
    .venv/bin/python cdaf.py --from-here  從現在的位置附近開始搜

## 為什麼要有這一支

其餘所有東西 —— 主體大小、學來的曲線、延遲補償 —— 都是**推論**。這一支只做
一件事：把鏡頭移到某個位置，看畫面中心變銳利還是變糊，往銳利的方向走。它會
錯的方式只有一種，就是畫面中心不是你要的東西。

所以它是那把**尺**：任何「聰明」的做法都應該比它快、比它穩，比不過就是還沒
做好。它也是後備 —— 沒有曲線、沒有主體、換了新鏡頭的時候，這個一定能用。

## 它慢是本質，不是沒寫好

每量一個位置要付兩筆帳：

    鏡頭走過去          距離 / 22000 秒
    影像追上來          ~0.3 秒（曝光 + 讀出 + 編碼 + 傳輸 + 解碼）

所以一個取樣點大約 0.4–0.6 秒，而**這是相機給的，不是程式的問題**。一趟粗掃
十三格就是七八秒。相機自己的對比對焦快，是因為它在感光元件那一端量，沒有這
兩筆帳。

粗掃 → 細掃的兩段式就是為了少付這個帳：粗掃只要**框住**峰在哪一格之間，細掃
才需要精度。

## 兩段式，以及為什麼細掃要來回

粗掃取樣點之間隔很開，只取最大的那一格，不擬合 —— 隔太開的三點擬出來的拋物線
沒有意義。

細掃用 `sweep_stepped(both_ways=True)`：走過去再走回來，兩趟各自擬峰再平均。
兩趟差多少直接就是這次量測的可信度，**差太多就不要用**（`SPREAD_MAX`）。
單向掃描沒有這個檢查，會給出一個看起來很篤定的錯答案。
"""
from __future__ import annotations

import argparse
import sys
import time

import baseline
import client
from capture import speak
from client import request
from focus.sharpness import DEFAULT, measure
from focus.sources import LensDriver, LiveFrames
from focus.sweep import sweep_stepped

#: 量測框佔畫面**短邊**的比例。
#:
#: **0.30（273 px）太大，那不是點對焦。** 同一次掃描、同一個場景，只換框：
#:
#:     位置      0.30(273px)   0.12(109px)   0.06(55px)
#:      4559        0.0184        0.0004       0.0001    ← 三公尺外的房間
#:      8732        0.0387        0.0286       0.0186    ← 三十公分外的瓶子
#:
#: 大框裡遠處那個假峰有真峰的 **48% 高**，於是任何局部搜尋都可能鎖在它上面
#: —— 而且會很有自信，因為那真的是一個峰。框縮小之後它直接消失，峰谷比
#: 從 150× 升到 295×。
#:
#: 下限是 `sharpness.gray()` 的 24 px；0.06（55 px）已經要全尺寸解碼了。
BOX_FRAC = 0.08
#: 粗掃幾格。行程 11128 單位 ÷ 12 格 ≈ 930 單位一格。
COARSE_N = 13
#: 細掃的半寬 —— 粗掃的一格再多一點，確保峰在裡面。
FINE_HALF = 1100.0
#: 細掃幾格。
FINE_N = 9
#: 細掃兩趟的峰差超過這麼多單位就不採用（約一個景深）。
SPREAD_MAX = 150.0
#: 粗掃最高與最低的比值低於這個，就認定畫面中心根本沒有可對的東西。
COARSE_MIN_SPAN = 1.25

#: `--keep`：銳利度掉到當初峰值的這個比例以下就重對。
BLUR_BELOW = 0.80
#: 而且要連續這麼多幀都掉下去 —— 一幀的雜訊不算。
BLUR_FRAMES = 5
#: 兩次重對之間至少隔這麼久。對比對焦是**看得見的來回**，不能一直做。
RECHECK_MIN_S = 2.0


def centre_box(frac=BOX_FRAC):
    """畫面正中央的一個方框，座標系和線索一樣是 1620 寬。"""
    w, h = 1620.0, 911.0
    s = min(w, h) * frac
    return {"x": (w - s) / 2, "y": (h - s) / 2, "w": s, "h": s}


def coarse(frames, driver, box, lo, hi, n=COARSE_N, op=None):
    """粗掃一趟（單向），回傳 (最好的位置, 最高/最低)。

    **只取最大的那一格，不擬合。** 格距 900 單位而離焦曲線半高全寬約 700–1100,
    三點擬出來的拋物線是外推不是內插。
    """
    op = op or DEFAULT
    grid = [lo + (hi - lo) * i / max(n - 1, 1) for i in range(n)]
    it = iter(frames)
    best_pos = best_val = None
    lowest = None
    for target in grid:
        driver.go(time.time(), target)
        # 等鏡頭到位（相機回報的位置就是真相），再等影像追上來
        t0 = time.time()
        while time.time() - t0 < 2.0:
            f = next(it, None)
            if f is None:
                continue
            if f.pos is not None and abs(f.pos - target) <= 2 \
                    and (f.pos_age_ms or 0) >= 300:
                break
        got = None
        deadline = time.time() + 0.6
        while time.time() < deadline:
            f = next(it, None)
            if f is not None and f.jpeg is not None:
                got = f
                break
        if got is None:
            continue
        v = measure(got.jpeg, box, op)
        if v is None:
            continue
        pos = got.pos if got.pos is not None else target
        print(f"    {pos:>7.0f}   {v:.4f}")
        if best_val is None or v > best_val:
            best_pos, best_val = pos, v
        if lowest is None or v < lowest:
            lowest = v
    if best_val is None:
        return None, 0.0
    return best_pos, best_val / max(lowest, 1e-12)


def settled_sharpness(frames, box, op=None, n=5):
    """停在現在這個位置，量幾幀取中位數。給 `--keep` 當基準用。

    **不用擬合出來的峰值。** 擬合的峰是「如果去到那裡會有多銳利」的外推值，
    而基準要的是「實際停在那裡量到多少」—— 兩者差多少正是擬合的誤差，用錯
    的那個會讓 `--keep` 一停下來就判自己糊了。
    """
    op = op or DEFAULT
    it = iter(frames)
    vals = []
    deadline = time.time() + 2.0
    while len(vals) < n and time.time() < deadline:
        f = next(it, None)
        if f is None or f.jpeg is None:
            continue
        v = measure(f.jpeg, box, op)
        if v is not None:
            vals.append(v)
    if not vals:
        return None
    return sorted(vals)[len(vals) // 2]


def focus_once(frames, driver, box, lo, hi, *, start=None, span=None, op=None):
    """粗掃 → 細掃。回傳 (位置, 說明)。"""
    if start is not None and span is not None:
        c_lo, c_hi = max(lo, start - span), min(hi, start + span)
    else:
        c_lo, c_hi = lo, hi
    print(f"  粗掃 {c_lo:.0f} → {c_hi:.0f}（{COARSE_N} 格）")
    speak("開始對焦")
    rough, span_ratio = coarse(frames, driver, box, c_lo, c_hi, op=op)
    if rough is None:
        return None, "粗掃什麼都沒量到"
    if span_ratio < COARSE_MIN_SPAN:
        return None, (f"畫面中心沒有可對的東西"
                      f"（最高只有最低的 {span_ratio:.2f}×）")
    print(f"  粗掃最好 {rough:.0f}（{span_ratio:.1f}×）→ 細掃 ±{FINE_HALF:.0f}")

    r = sweep_stepped(frames, driver, box, rough - FINE_HALF, rough + FINE_HALF,
                      n=FINE_N, both_ways=True, op=op, lo=lo, hi=hi)
    if r["pos"] is None:
        return None, r.get("why") or "細掃沒有峰"
    if (r.get("spread") or 0) > SPREAD_MAX:
        return None, f"兩趟差 {r['spread']:.0f} 單位（>{SPREAD_MAX:.0f}）"

    driver.go(time.time(), r["pos"])
    return r["pos"], f"對比 {r['span']:.1f}×，兩趟差 {r['spread']:.0f}"


def watch(frames, box, peak, op=None, budget_s=None):
    """盯著銳利度，掉下去就回 True。Ctrl-C 或超時回 False。"""
    op = op or DEFAULT
    it = iter(frames)
    bad = 0
    t0 = time.time()
    while budget_s is None or time.time() - t0 < budget_s:
        f = next(it, None)
        if f is None or f.jpeg is None:
            continue
        v = measure(f.jpeg, box, op)
        if v is None:
            continue
        bad = bad + 1 if (peak and v < peak * BLUR_BELOW) else 0
        if bad >= BLUR_FRAMES:
            print(f"  糊了（{v:.4f} < {peak:.4f} × {BLUR_BELOW}）")
            return True
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--box", type=float, default=BOX_FRAC,
                    help="中心框佔畫面短邊的比例")
    ap.add_argument("--keep", action="store_true", help="糊了就重對，一直做")
    ap.add_argument("--near", action="store_true", help="只搜近的一半行程")
    ap.add_argument("--far", action="store_true", help="只搜遠的一半行程")
    ap.add_argument("--from-here", type=float, nargs="?", const=2500.0,
                    metavar="半寬", help="從現在的位置附近開始搜")
    ap.add_argument("--at", metavar="x,y",
                    help="對哪一點（畫面比例 0–1，左上是 0,0；預設正中央）")
    ap.add_argument("--seconds", type=float, default=0.0,
                    help="--keep 時最多跑這麼久（0 = 直到 Ctrl-C）")
    args = ap.parse_args()

    bad, _ = baseline.check(verbose=False)
    if bad:
        print(f"⚠️  相機不在標準設定上（{'、'.join(bad)}）")

    st = request("GET", "/api/status")
    lo, hi = st["focus_range"]
    mid = (lo + hi) / 2
    if args.near:                 # 位置高 = 近
        lo = mid
    if args.far:
        hi = mid
    box = centre_box(args.box)
    if args.at:
        fx, fy = (float(v) for v in args.at.split(","))
        box = {**box, "x": 1620.0 * fx - box["w"] / 2,
               "y": 911.0 * fy - box["h"] / 2}
    print(f"行程 {lo:.0f}–{hi:.0f}   中心框 {box['w']:.0f}×{box['h']:.0f} px"
          f"（畫面 1620×911）")

    stream = client.FrameStream()
    while stream.latest is None:
        time.sleep(0.02)
    here = float(request("GET", "/api/focus")["focus_position"])
    motion = client.Motion(here)
    driver = LensDriver(motion)
    frames = LiveFrames(stream)

    t_start = time.time()
    try:
        while True:
            t0 = time.time()
            pos, why = focus_once(
                frames, driver, box, lo, hi,
                start=(driver.position_at(time.time())
                       if args.from_here else None),
                span=args.from_here)
            took = time.time() - t0
            peak = None
            if pos is None:
                print(f"  ✗ {why}（{took:.1f} 秒）")
                speak("對不到")
                if not args.keep:
                    return 1
            else:
                print(f"  ✓ {pos:.0f}   {why}   花了 {took:.1f} 秒")
                speak("好了")
                peak = settled_sharpness(frames, box)
            if not args.keep:
                return 0
            left = (args.seconds - (time.time() - t_start)
                    if args.seconds else None)
            if left is not None and left <= 0:
                return 0
            # **重對之間強制留白。** 對比對焦是看得見的來回，連著做就是抽風。
            time.sleep(RECHECK_MIN_S)
            if not watch(frames, box, peak, budget_s=left):
                return 0
    except KeyboardInterrupt:
        print("\n中斷")
        return 0
    finally:
        stream.close()
        motion.close()


if __name__ == "__main__":
    sys.exit(main())
