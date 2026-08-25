"""兩點的銳利度比值 → 峰還有多遠。**不用掃過峰就知道峰在哪。**

## 為什麼比值可以用

銳利度可以拆成兩項：

    S(位置) = S₀ × f(位置 − 峰)
              ─┬─   ───┬───
               │       └── 只跟離焦量有關的形狀，鏡頭 + 光圈的性質
               └────────── 這個場景有多少高頻，跟對焦完全無關

兩點相除，`S₀` 消掉：

    S₁ / S₂ = f(Δ) / f(Δ + step)

右邊只剩一個未知數 Δ。**所以不需要知道場景有多少細節，也不需要任何絕對
基準** —— 而絕對基準正是舊做法一直在踩的坑（換個背景、換個 ISO，門檻就
不對了）。

驗過：三個完全不同的隨機場景，正規化後的 f 在 |Δ|≤400 差 0.2%，800 差
1.1%，1600 差 3.8%。前提成立，而且誤差隨離焦量增加 —— 也就是說**離峰越近
越可信**，正好是我們要的方向。

## 兩點的可解範圍比看起來窄得多

`R(Δ) = f(Δ)/f(Δ+step)` **不是單調的**，而且不單調的方式比直覺糟：它在
Δ ≈ −step/2 通過 1（兩點對峰對稱），在 Δ ≈ +step/4 到最大，然後兩端都退回 1
（離很遠時兩點都糊成一樣）。含 R=1 的那個單調分支只有：

    step = 400   →   Δ ∈ [−600, +225]
    step = 800   →   Δ ∈ [−975, +175]

大約是 `[−1.5·step, +0.5·step]`。**所以 step 要照「還有多不確定」來訂，
不是照「離峰多遠」** —— 要蓋住 ±U 的不確定度，step 至少要 2U。

踩過兩個：

1. 曾經寫「Δ ∈ [−2000, +step/2] 都可解」。那是拿一段含有極小值的資料硬做
   反查表得到的假象 —— 表不單調時 `np.interp` 不會報錯，只會給你一個平均，
   看起來很像對的答案。**單元測試才抓得到，實拍抓不到。**
2. 曾經把 `R ≈ 1` 當成「兩點一樣糊，沒有訊息」而擋掉。錯得剛好相反：
   Δ = −step/2 時 R 正好是 1，而那是**峰就在兩點正中間**，是最有用的一次
   量測。真正沒訊息的 R≈1 在尾巴上，而那個已經被分支邊界擋掉了。

## 所以不用反查表，用擬合

`fit()` 在對數空間上找一個峰位，讓量到的點最貼近曲線形狀：

    log S_i = log S₀ + log f(位置_i − 峰)

`log S₀` 是常數，扣掉平均就消失 —— 一樣不需要知道場景。剩下的殘差就是
「這組量測有多像這條曲線」，**直接就是可信度**，而且兩點、三點、十點都是
同一段程式。兩點時它和比值法完全等價。

三點比兩點值得：兩點在峰兩側有鏡像解，三點幾乎不會。實測（見下面的
`fit` 說明）三點把「從峰上方接近」從整個解錯變成 20 單位以內。

## 形狀要學，不要假設

內建的形狀是解析近似（見 `LORENTZ_W`）。真的離焦不是高斯，而且**曲線寬度
隨距離變**（實測近距離比中距離寬 1.76 倍）。所以正式用法是
`Defocus.from_sweep()` —— 從一次分段掃描直接學這顆鏡頭在這個距離的形狀。
"""
from __future__ import annotations

import numpy as np

#: 內建形狀 `f = 1/(1+(Δ/w)²)` 的寬度。
#:
#: **這是近似，不是量到的。** 對假相機（純高斯模糊）在 |Δ|≤800 內吻合到 1%，
#: 尾巴偏離得多。真的鏡頭請用 `from_sweep()` 學。
LORENTZ_W = 413.0

#: 低於這組樣本最大值這麼多倍的點，直接丟掉不擬。
#:
#: 加權還不夠 —— 尾巴的點不只沒資訊，形狀模型在那裡還是錯的（實測真鏡頭
#: 的尾巴比內建近似低 10%，而冷啟動時樣本可以差到一千倍）。留著它們會讓
#: 擬合報「有第二個一樣好的解」而提早停下，實測差真值 276 單位。
TAIL_CUT = 0.05

#: 擬合殘差（對數空間的標準差）超過這個就不採用。
#:
#: 0.15 大約是「每一點都差 15%」。實測乾淨的量測殘差 <0.02。
MAX_RESID = 0.15


class Defocus:
    """一條正規化的離焦曲線 f(Δ)，Δ = 位置 − 峰。

        c = Defocus.default()
        peak, why = c.solve(s1, p1, s2, p2)

    表是**帶正負號**的 —— 真的離焦在近側和遠側不對稱，硬對摺會把那個資訊丟掉。
    """

    def __init__(self, d, f):
        d = np.asarray(d, float)
        f = np.asarray(f, float)
        o = np.argsort(d)
        self.d, self.f = d[o], f[o] / max(f.max(), 1e-12)

    # ── 造出來 ────────────────────────────────────────────────────────
    @classmethod
    def default(cls, w=LORENTZ_W, half=2500.0, n=401):
        d = np.linspace(-half, half, n)
        return cls(d, 1.0 / (1.0 + (d / w) ** 2))

    @classmethod
    def from_sweep(cls, pos, val, peak=None):
        """從一次掃描的 (位置, 銳利度) 學形狀。

        `peak` 沒給就用樣本的最大值當峰 —— 但**掃描本來就會給你一個擬合的
        峰，用那個比較準**（argmax 只有取樣格距那麼細）。
        """
        pos = np.asarray(pos, float)
        val = np.asarray(val, float)
        if peak is None:
            peak = float(pos[np.argmax(val)])
        return cls(pos - peak, val)

    # ── 用 ────────────────────────────────────────────────────────────
    def at(self, d):
        return np.interp(d, self.d, self.f, left=self.f[0], right=self.f[-1])

    def fwhm(self):
        hi = self.f.max() / 2.0
        above = self.d[self.f >= hi]
        return float(above.max() - above.min()) if len(above) else 0.0

    def fit(self, points, *, lo=None, hi=None, grid=10.0, span=None):
        """一組 (位置, 銳利度) → (峰的位置, 不能用的話為什麼)。

        在對數空間上掃一遍候選峰位，取殘差最小的。殘差是扣掉平均之後的標準
        差，所以場景亮度、對比、有多少細節全部消掉。

        兩個點就能算（等價於比值法），三個點才擺脫鏡像解。
        """
        pts = [(float(p), float(v)) for p, v in points
               if v is not None and v > 0 and p is not None]
        if pts:
            top = max(v for _, v in pts)
            kept = [(p, v) for p, v in pts if v >= top * TAIL_CUT]
            if len(kept) >= 2:
                pts = kept
        if len(pts) < 2:
            return None, "有效樣本不足兩點"
        pos = np.array([p for p, _ in pts])
        val = np.log(np.array([v for _, v in pts]))
        if pos.max() - pos.min() < 50.0:
            return None, f"樣本只散開 {pos.max()-pos.min():.0f} 單位，太密"

        span = span if span is not None else (self.d.max() - self.d.min()) / 2
        cand = np.arange(pos.min() - span, pos.max() + span + grid, grid)
        if lo is not None and hi is not None:
            cand = cand[(cand >= lo) & (cand <= hi)]
        if len(cand) < 3:
            return None, "候選範圍太窄"
        # 形狀取對數；下限夾住，不然尾巴的 log 會炸掉
        model = np.log(np.maximum(self.at(cand[:, None] - pos[None, :]), 1e-6))
        r = val[None, :] - model
        # **按銳利度加權。** 糊掉的點對峰在哪幾乎沒有資訊（曲線在那裡是平的），
        # 而形狀模型在尾巴又最不準 —— 不加權的話一個尾巴點就能把整個擬合帶走。
        # 實測：冷啟動時三點全在尾巴，不加權會擬出 945 單位的誤差還自稱良好。
        wt = np.array([v for _, v in pts])
        wt = wt / wt.max()
        sw = wt.sum()
        mean = (r * wt).sum(axis=1) / sw
        resid = np.sqrt((wt * (r - mean[:, None]) ** 2).sum(axis=1) / sw)

        i = int(np.argmin(resid))
        best = float(cand[i])
        # **鏡像解檢查。** 另一個明顯分開的局部極小值代表這組點分不出方向。
        far = np.abs(cand - best) > max(self.fwhm() / 2, 200.0)
        if far.any():
            second = float(resid[far].min())
            if second < resid[i] * 1.5 + 1e-9:
                return None, (f"有第二個一樣好的解（殘差 {resid[i]:.3f} 對 "
                              f"{second:.3f}）—— 分不出在峰的哪一邊")
        if resid[i] > MAX_RESID:
            return None, f"擬不上這條曲線（殘差 {resid[i]:.2f}）"
        return best, None

    def solve(self, s1, p1, s2, p2, **kw):
        """兩點版的 `fit()`，留著給只有兩點的呼叫端。"""
        return self.fit([(p1, s1), (p2, s2)], **kw)

    def probe_step(self, guess_delta=None):
        """建議這一輪探測要跨多遠。

        離峰遠時要跨大（不然兩點一樣糊），近時要跨小（不然跨過峰）。
        沒有估計值時用半高全寬的一半 —— 那是「不知道在哪」的合理預設。
        """
        w = self.fwhm() or 800.0
        if guess_delta is None:
            return w
        # 要蓋住 ±U 的不確定度，單調分支（≈[−1.5·step, +0.5·step]）要求
        # step ≥ 2U。下限用 w/6，不然收斂之後步伐小到全被雜訊吃掉。
        return float(np.clip(2.0 * abs(guess_delta), w / 6.0, 2.0 * w))
