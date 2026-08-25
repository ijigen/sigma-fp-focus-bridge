"""一台假相機，**真峰在哪是我們自己訂的**。

    .venv/bin/python fakecam.py                 分段 vs 連續，各跑幾次
    .venv/bin/python fakecam.py --true 8000     把真峰放在這裡
    .venv/bin/python fakecam.py --lag 0.30      影像延遲
    .venv/bin/python fakecam.py --rate 2500     連續掃描速度

## 為什麼需要這個

實拍永遠沒有真值。「分段掃描比較準」是**假設**，不是量到的 —— 我們只知道
兩者差 250 單位，不知道誰對。有了已知真峰，才問得出「誰偏、偏多少、為什麼」。

## 它模擬什麼、不模擬什麼

模擬的（每一項都是量過的）：

    馬達閘門       行進中送的指令會消失（`focus.sources.SimDriver`，實測模型）
    影像延遲       畫面落後真實世界 ~0.30 秒
    位置回報年齡   相機回報的位置也是舊的
    離焦模糊       真的高斯模糊 + 真的 JPEG 編碼 + 真的銳利度算子

**銳利度走的是完整的真路徑** —— 模糊、存成 JPEG、`gray()` 半尺寸解碼、
Tenengrad 變異數。不是拿一條解析的鐘形曲線餵進去，不然量到的只是我對自己
假設的自洽。

沒模擬的（所以結論的適用範圍到這裡為止）：

    主體會動、呼吸、轉頭
    曝光期間鏡頭在走造成的動態模糊
    真實離焦的形狀（用高斯近似，真的是散景光斑）
    感光元件雜訊隨 ISO 變化
"""
from __future__ import annotations

import argparse
import io
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

from focus.sharpness import DEFAULT
from focus.sources import Frame, SimDriver
from focus.sweep import sweep, sweep_stepped

#: 畫面尺寸，和真的一樣。
W, H = 1620, 911
#: 幀率。
FPS = 30.0
#: 影像延遲（秒）—— 畫面落後真實世界多久。實測 0.29–0.35。
LAG_S = 0.30
#: 相機回報的位置有多舊（毫秒）。
POS_AGE_MS = 30.0

#: 離焦多少單位會產生 1 px 的模糊半徑。
#:
#: 調到讓 Tenengrad 曲線的半高全寬落在 700–1100 單位（實測範圍）。**這是唯一
#: 一個對著實測調的參數**，其餘都是直接量到的值。
UNITS_PER_PX = 260.0
#: 模糊查表的間距（單位）。比一個景深細得多。
BLUR_STEP = 25.0
#: 最大模糊（超過就都一樣糊了）。
BLUR_MAX_PX = 12.0


def target_image(seed=7):
    """一張有高頻的測試圖。

    用隨機點狀而不是漸層，因為離焦量測本來就在量高頻 —— 沒有高頻的圖，
    整條曲線是平的，測不出任何東西。
    """
    rng = np.random.default_rng(seed)
    a = np.full((H, W), 40.0, np.float32)
    for _ in range(1400):
        x, y = rng.integers(20, W - 20), rng.integers(20, H - 20)
        r = int(rng.integers(3, 11))
        v = float(rng.uniform(90, 255))
        a[y - r:y + r, x - r:x + r] = v
    return Image.fromarray(a.astype(np.uint8), "L")


class FakeCamera:
    """真峰在 `true_pos`。給 `sweep()` / `sweep_stepped()` 當 frames 用。

    `driver` 要用同一個 `SimDriver` 實例 —— 它就是這台相機的鏡頭。
    """

    def __init__(self, driver, true_pos, *, lag_s=LAG_S, fps=FPS,
                 pos_age_ms=POS_AGE_MS, seed=7):
        self.driver = driver
        self.true = float(true_pos)
        self.lag_s = float(lag_s)
        self.dt = 1.0 / fps
        self.pos_age_ms = float(pos_age_ms)
        self.seq = 0
        self._next = time.time()
        self._hist = []                  # (時間, 鏡頭位置)
        base = target_image(seed)
        # 預先做好各種模糊程度的 JPEG —— 現場做的話跟不上 30 fps
        self._bank = {}
        for k in range(int(BLUR_MAX_PX / (BLUR_STEP / UNITS_PER_PX)) + 2):
            r = k * BLUR_STEP / UNITS_PER_PX
            im = base.filter(ImageFilter.GaussianBlur(r)) if r > 0 else base
            buf = io.BytesIO()
            im.save(buf, "JPEG", quality=90)
            self._bank[k] = buf.getvalue()

    def _jpeg_for(self, pos):
        k = int(round(min(abs(pos - self.true) / BLUR_STEP,
                          BLUR_MAX_PX * UNITS_PER_PX / BLUR_STEP)))
        return self._bank[min(k, max(self._bank))]

    def _lens_at(self, when):
        """鏡頭在 `when` 那一刻在哪。歷史是每次取影格時記下來的。"""
        if not self._hist:
            return self.driver.position_at(when)
        t = np.array([h[0] for h in self._hist])
        p = np.array([h[1] for h in self._hist])
        return float(np.interp(when, t, p))

    def __iter__(self):
        while True:
            now = time.time()
            self._hist.append((now, self.driver.position_at(now)))
            if len(self._hist) > 4000:
                del self._hist[:2000]
            if now < self._next:
                time.sleep(min(self._next - now, 0.005))
                yield None
                continue
            self._next = max(self._next + self.dt, now)
            self.seq += 1
            shown = self._lens_at(now - self.lag_s)
            reported = self._lens_at(now - self.pos_age_ms / 1000.0)
            yield Frame(t=now, seq=self.seq, pos=round(reported, 1),
                        pos_age_ms=self.pos_age_ms,
                        jpeg=self._jpeg_for(shown))


def full_box():
    return {"x": 0.0, "y": 0.0, "w": float(W), "h": float(H)}


def curve_fwhm(cam, box, half=2000.0, n=41):
    """直接量這台假相機的離焦曲線半高全寬（單位）—— 校準用，不經過掃描。"""
    op = DEFAULT
    from focus.sharpness import gray
    xs = np.linspace(cam.true - half, cam.true + half, n)
    vs = []
    for x in xs:
        g = gray(cam._jpeg_for(x), box)
        vs.append(op(*g))
    v = np.array(vs)
    top, bot = v.max(), v.min()
    hi = bot + (top - bot) / 2
    above = xs[v >= hi]
    return float(above.max() - above.min()), float(top / max(bot, 1e-12))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--true", type=float, default=8000.0, help="真峰位置")
    ap.add_argument("--lag", type=float, default=LAG_S)
    ap.add_argument("--rate", type=float, default=2500.0, help="連續掃描速度")
    ap.add_argument("--half", type=float, default=1200.0, help="掃描半寬")
    ap.add_argument("--offset", type=float, default=0.0,
                    help="掃描中心相對真峰的偏移（測「峰不在正中間」）")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--lo", type=float, default=3168.0)
    ap.add_argument("--hi", type=float, default=14296.0)
    args = ap.parse_args()

    box = full_box()
    probe = FakeCamera(SimDriver(args.true), args.true, lag_s=args.lag)
    fwhm, span = curve_fwhm(probe, box)
    print(f"真峰 {args.true:.0f}   離焦曲線半高全寬 {fwhm:.0f} 單位"
          f"（實測 700–1100），峰谷比 {span:.1f}×")
    centre = args.true + args.offset
    print(f"掃描 {centre - args.half:.0f} → {centre + args.half:.0f}"
          f"（中心偏離真峰 {args.offset:+.0f}）\n")

    print(f"{'':<10}{'峰':>9}{'誤差':>8}{'兩趟差':>8}{'對比':>8}{'秒':>7}")
    print("─" * 50)
    for label, fn in (("分段", "stepped"), ("連續", "cont")):
        errs = []
        for _ in range(args.runs):
            drv = SimDriver(centre - args.half)
            cam = FakeCamera(drv, args.true, lag_s=args.lag)
            t0 = time.time()
            if fn == "stepped":
                r = sweep_stepped(cam, drv, box, centre - args.half,
                                  centre + args.half, n=9, both_ways=True,
                                  lo=args.lo, hi=args.hi)
            else:
                r = sweep(cam, drv, box, centre - args.half,
                          centre + args.half, rate=args.rate,
                          both_ways=True, lag_s=args.lag,
                          lo=args.lo, hi=args.hi)
            took = time.time() - t0
            if r["pos"] is None:
                print(f"{label:<10}{'—':>9}{'':>8}{'':>8}"
                      f"{r.get('span') or 0:>8.1f}{took:>7.1f}   {r['why']}")
                continue
            e = r["pos"] - args.true
            errs.append(e)
            sp = r.get("spread")
            print(f"{label:<10}{r['pos']:>9.0f}{e:>+8.0f}"
                  f"{(f'{sp:.0f}' if sp is not None else '—'):>8}"
                  f"{r['span']:>8.1f}{took:>7.1f}")
        if errs:
            print(f"{'  中位':<10}{'':>9}{np.median(errs):>+8.0f}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
