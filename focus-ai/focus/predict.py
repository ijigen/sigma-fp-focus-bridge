"""補延遲：主體現在在哪、等鏡頭到位時會在哪。

## 兩個座標系，這是重點

舊的 `predict.py` 在**對焦位置**上擬直線再外推。但人是在**距離**上等速走的，
而位置對距離是二次的 —— 外推的模型從一開始就不對。

算出來的誤差（等速 0.5 m/s、前瞻 0.24 秒，見 DESIGN 第十九節）：

    2.0m   誤差   3 單位  0.0 個景深
    1.0m         36       0.2
    0.7m        147       1.0
    0.5m        594       4.1
    0.4m       1566      10.8      ← 近距離整個崩掉

**正確的座標是 `1/視角大小`，而且它有一個漂亮的性質：**

    視角大小 ∝ 1/距離        （投影的定義）
    ⇒ 1/視角大小 ∝ 距離
    ⇒ 等速運動 ⇒ 1/視角大小 對時間是**嚴格線性**

所以外推只要對 `1/size` 擬一條直線。**而且比例常數會自己消掉** —— 不需要
知道主體尺度 `k`，不需要鏡頭曲線，也就不需要先校正過才能用。

兩種都留著是為了**離線 A/B**（DESIGN 第十三節：不受控的比較無效）。等資料
說話之後再刪掉輸的那個。

## 殘差閘門在錯的座標系上會誤觸

`MAX_RESIDUAL` 的本意是「不是等速就別外推」。但在位置座標上，**等速運動本身
就會產生殘差** —— 那是座標的曲率，不是主體在加速：

    1.0m   0.25 秒窗內走 244 單位   殘差   4
    0.5m                  1967             73
    0.4m                  4175            204   ← 超過門檻 90，預測器關掉自己

於是在 0.4 公尺，預測器一邊少補一大截、一邊還會把自己關掉。換到 `1/size`
之後殘差就只剩偵測雜訊，閘門量的才是真正的「不等速」。

## 為什麼值得留著預測器

實測對五段素材全勝過純中位數平滑（RMS 141/134/293/239/103 對
180/207/364/358/134）。它的抖動（中位 21 單位）是「使用最新資訊」的代價，
兩種降噪嘗試都被離線重放否定過。
"""
from __future__ import annotations

import collections

import numpy as np

#: 用多長的窗擬速度。太短把偵測雜訊當速度，太長跟不上加速。
#: 離線重放：0.15–0.35 一樣好，0.45 以上開始變差。
WINDOW_S = 0.25
#: 至少幾個樣本才敢外推。
MIN_SAMPLES = 5

#: 影像年齡：主體真的在那裡 → 我們知道。曝光 + 讀出 + 編碼 + 傳輸 + 偵測。
#: **這個值本身要量**（DESIGN 第十九節：135 / 193 / 240 三個數字對不起來，
#: 而它們可能全都是「影像年齡 + 致動延遲」，只是量測時的移動距離不同）。
IMAGE_AGE_S = 0.135
#: 致動：起動死時間，與距離無關的那一段。實測 ~60 ms。
DEAD_S = 0.060
#: 鏡頭行進速度。實測忙碌時間 800→146 ms、1600→200、3200→250，斜率 ~22000。
SPEED = 22000.0

#: ── 閘門 ───────────────────────────────────────────────────────────────
#:
#: **兩個座標系必須各用各的門檻，不然 A/B 不公平。**
#:
#: 踩過：一開始把距離座標的**相對**門檻套到位置座標上，結果位置座標 71/95
#: 幀被判「太慢」而完全不外推 —— 因為位置有一個任意的原點（無限遠在 4583），
#: 「相對速度」在那裡沒有意義。那會做出「距離座標大勝」的假結論。
#:
#: 位置座標用的就是舊 predict.py 的值 —— 那才是我們要比較的對象。

#: 距離座標：`1/size` 的相對殘差。相對是對的，因為偵測雜訊在 `1/size` 上
#: 的大小隨主體遠近差好幾倍。
MAX_RESIDUAL_REL = 0.06
#: 距離座標：`1/size` 的相對變化率，物理上就是「速度 ÷ 距離」，與主體
#: 多大、多遠都無關。
#:
#: 實測主體靜止時目標仍抖 21 單位（90% 71，最大 456），全部來自前瞻項乘上
#: 一個純雜訊的速度。
MIN_RATE = 0.25

#: 位置座標（舊）：絕對殘差，單位。
MAX_RESIDUAL_UNITS = 90.0
#: 位置座標（舊）：絕對速度，單位/秒。雜訊底線量出來約 85，取兩倍。
MIN_VELOCITY_UNITS = 170.0
#: 外推最多補幾個景深。主體突然停下來時這就是過衝量。
MAX_LEAD_DOF = 1.5
#: 景深半寬（單位）。實測整段行程幾乎是常數 —— 位置對屈光度接近線性，
#: 而景深在屈光度上是常數。
DOF = 145.0


def lead_time(distance_units=0.0, image_age_s=IMAGE_AGE_S):
    """要往前推多久 = 影像年齡 + 起動死時間 + 行程。

    行程那一項跟這次要移動多遠有關，而移動多遠又取決於補了多少 —— 一個
    小循環。迭代一次就夠（修正是二階的），呼叫端用上一幀的移動量當估計。
    """
    return image_age_s + DEAD_S + abs(distance_units) / SPEED


class Predictor:
    """看著視角大小的歷史，外推到「鏡頭到位的那一刻」。

        p = Predictor(coords="distance")
        want = p.predict(t, size_px, curve)     # 回傳對焦位置

    `coords`:
        "distance"   對 1/size 擬直線 —— 等速運動下嚴格正確
        "position"   對對焦位置擬直線 —— 舊行為，留著做 A/B
    """

    def __init__(self, coords="distance", window_s=WINDOW_S, lead_s=None):
        if coords not in ("distance", "position"):
            raise ValueError(coords)
        self.coords = coords
        self.window_s = window_s
        self.fixed_lead = lead_s          # None = 按 lead_time 動態算
        self.samples = collections.deque()
        self.rate = 0.0                   # 相對變化率，給診斷用
        self.lead = 0.0                   # 這次補了多少單位
        self.confidence = 0.0             # 速度估計的可信度 0–1，給診斷用
        self.why = None                   # 沒外推的話，為什麼
        self._last_move = 0.0

    # ── 內部 ──────────────────────────────────────────────────────────
    def _y(self, size_px, position):
        return position if self.coords == "position" else 1.0 / max(size_px, 1e-6)

    def _to_position(self, y, size_px, curve):
        if self.coords == "position":
            return y
        size = 1.0 / max(y, 1e-9)
        return curve.position(size)

    # ── 使用 ──────────────────────────────────────────────────────────
    def predict(self, t, size_px, curve):
        """回傳補上延遲之後的對焦位置，不能算就回 None。"""
        here = curve.position(size_px)
        if here is None or not size_px:
            return None
        y = self._y(size_px, here)
        self.samples.append((float(t), float(y), float(here)))
        while self.samples and t - self.samples[0][0] > self.window_s:
            self.samples.popleft()

        self.lead, self.why = 0.0, None
        if len(self.samples) < MIN_SAMPLES:
            self.why = "樣本不足"
            return here

        ts = np.array([s[0] for s in self.samples]) - t
        ys = np.array([s[1] for s in self.samples])
        if ts.max() - ts.min() < 1e-3:
            self.why = "時間沒展開"
            return here

        slope, intercept = np.polyfit(ts, ys, 1)
        resid = float(np.sqrt(np.mean((ys - (slope * ts + intercept)) ** 2)))
        # 斜率本身的標準誤 —— 用來判斷「這個速度有多可信」
        sxx = float(np.sum((ts - ts.mean()) ** 2))
        se = (resid / np.sqrt(sxx)) if sxx > 1e-12 else np.inf
        # 各用各的門檻 —— 見上面的常數，套錯會做出假結論
        if self.coords == "distance":
            scale = float(np.mean(np.abs(ys))) or 1.0
            too_noisy = resid / scale > MAX_RESIDUAL_REL
            self.rate = float(slope) / scale
            too_slow = abs(self.rate) < MIN_RATE
        else:
            too_noisy = resid > MAX_RESIDUAL_UNITS
            self.rate = float(slope)
            too_slow = abs(self.rate) < MIN_VELOCITY_UNITS
        if too_noisy:
            # 不是等速。用擬合的當下值（那仍然平滑過），但不外推。
            self.why = "非等速"
            return self._to_position(float(intercept), size_px, curve)

        if too_slow:
            # **分辨不出是移動還是雜訊時，不要外推。** 預測器本來是要減少
            # 滯後的，在這個速度以下它只在增加雜訊。
            self.why = "太慢"
            return self._to_position(float(intercept), size_px, curve)

        lead_s = (self.fixed_lead if self.fixed_lead is not None
                  else lead_time(self._last_move))
        # **前瞻要隨速度估計的可信度縮放，不是靠一個固定上限夾住。**
        #
        # 踩過：`MAX_LEAD_DOF = 1.5`（217 單位）而實測前瞻的最大值正好是
        # 218 —— **上限一直在飽和**。而雜訊會讓擬合的斜率翻正負號，於是前瞻
        # 在 ±1.5 個景深之間彈，峰對峰 3 個景深。使用者看到的是「臉一糊一糊
        # 一糊」，而那不是對焦跟不上，是前瞻自己在震盪。
        #
        # 收縮因子 slope²/(slope²+se²) 是標準做法：速度遠大於它自己的標準誤
        # 時 →1（照補），淹在雜訊裡時 →0（不補）。它沒有門檻，所以不會像
        # MIN_RATE 那樣在門檻附近跳來跳去。
        shrink = float(slope ** 2 / (slope ** 2 + se ** 2)) if np.isfinite(se) else 0.0
        self.confidence = shrink
        want = self._to_position(float(intercept + slope * lead_s * shrink),
                                 size_px, curve)
        if want is None:
            return here
        self.lead = float(np.clip(want - here, -MAX_LEAD_DOF * DOF,
                                  MAX_LEAD_DOF * DOF))
        out = here + self.lead
        self._last_move = out - here
        return out
