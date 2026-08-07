"""大小 → 距離 → 對焦位置。兩層，不是一層。

## 兩層

**鏡頭曲線** `位置 = a·d² + b·d + c`（d = 屈光度）。鏡頭的性質，量一次固定。

**主體尺度** `k`：`大小 = k · d`。只是一個數字，取決於那個東西實際多大 ——
海報、人頭、手，各有各的 k。

先前把兩者混成一條「大小 → 位置」的曲線是錯的：海報的配對和人臉的配對不在
同一個尺度上，混進同一次擬合就毀了。分開之後，換主體只要重解一個純量。

## 二次式，不分類

實測五個距離（30/40/50/100/200 cm，每個用雙向對比掃描定位）：

| 擬合 | RMS | 留一驗證最壞 |
|---|---|---|
| 線性 | 439 | — |
| **二次** | **27** | **117** |
| 三次 | 27 | 623（過擬合） |

景深 ~145 單位，所以二次式在樣本內準到五分之一個景深。三次式在自己的樣本上
一樣好、預測新點卻爛五倍 —— 它在背誦量測誤差。

**不做「線性/二次/三次」分類。** 對理想薄透鏡，伸出量本來就線性於屈光度；
二次項是偏離理想的部分（浮動鏡組、內對焦、凸輪曲線、編碼器單位不等距）。
永遠擬二次式，線性鏡頭的 `a` 自己趨近零。分類多了一個**會分錯**的決定，而
連續擬合不可能分錯類。

## 整體尺度錯是無害的 —— 所以不需要尺

`k` 是**用曲線解出來的**，所以曲線誤差分兩種：

**整體尺度錯 → 完全無害。** 曲線把所有屈光度乘上同一個倍率 λ，解出來的 `k`
就除以 λ，兩者相消，預測的位置分毫不差。

> 不拿尺量距離，λ 就永遠測不出來 —— 而它也永遠不需要被測出來。

**形狀錯（曲率相對於線性項）→ 有害**，而且離校正點越遠越糟。所以錨點的
**跨度**比**數量**重要得多。

## 換鏡頭不必重來：曲線可以從日常使用自己學

把兩層代進彼此：

    位置 = a·d² + b·d + c        d = 屈光度
    大小 = k·d
    ⇒ 位置 = (a/k²)·大小² + (b/k)·大小 + c

所以**直接擬「位置 = A·大小² + B·大小 + C」就夠了** —— 不需要屈光度、不需要
距離、不需要尺、不需要規格表。三個係數對四個未知數（a, b, c, k），差的那一個
自由度正是上面說的 λ：不可辨識，而且無害。

要的只有**四組掃描確認過的 (大小, 位置)，而且跨度要夠**。那在日常使用中自己
會累積 —— 主體走近走遠，每次確認掃描就是一組。

**硬限制：所有配對必須來自同一個主體。** 換人就換了 k，配對不在同一條拋物線上。
換人時 `learn_from_sweep` 會偵測到 k 跳動超過 35%，那時候要把配對清掉重來。

**誠實的限制：** FINDINGS 記著單場次冷啟動試過兩次、兩次都失敗 —— 因為大部分
尺寸區間從來沒有跨過峰值兩側。所以日常累積足夠**精修**，不足以**從零開始**。
從零那次仍然需要刻意在幾個明顯不同的距離各掃一次。

## 唯一的規則

**只從對比掃描確認過的位置學，絕不從「鏡頭當時在哪」學。**

舊的 `lens.py` 用後者，而退場機制常把鏡頭推到錯的地方 —— 位置 12000 以上的
樣本框寬中位只有 345 px，那是「鏡頭在近端、主體在遠處」的鐵證，殘差 −336%。

API 把這條規則寫進名字裡：`learn_from_sweep()`，沒有別的入口。
"""
from __future__ import annotations

import json
import pathlib

import numpy as np

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "鏡頭曲線": (2, "位置 ↔ 屈光度；**次數看跨度決定**（v1 一律二次）"),
    "自學曲線": (2, "位置 ↔ 大小；**次數看跨度決定**（v1 一律二次）"),
}

#: 至少要幾組配對才敢擬 —— **線性用的**。兩個係數，三組才有一個自由度。
MIN_PAIRS = 3
#: 跨度低於這個就完全不擬。連斜率都會是雜訊。
MIN_SPREAD = 1.5

#: **准用二次式的門檻。** 跨度不夠時二次項描不出彎度，只會去描雜訊。
#:
#: 實測（留一驗證，單位是對焦編碼器單位）：
#:
#:     跨度   點數        線性          二次
#:     1.4×    4      198（最壞）   **8357（57.6 個景深）**
#:     2.9×    4      406           647
#:     3.2×    4       53           167
#:     7.1×    5      —             117   ← 屈光度那條，二次在這裡明顯贏
#:                                        （樣本內 RMS 27 對線性的 439）
#:
#: **四份資料裡線性全贏，而跨度越小二次輸越慘。** 已知 3.2× 還不夠；7.1× 夠。
#: 中間沒有量過，所以門檻訂在靠近已知會贏的那一端 —— **寧可少一個係數，
#: 也不要多一個描雜訊的**。
QUAD_MIN_SPREAD, QUAD_MIN_PAIRS = 5.0, 5
#: 擬合殘差超過這麼多單位就不接受 —— 大約一個景深。
MAX_RMS = 150.0
#: 景深半寬。實測整段行程幾乎常數（位置對屈光度接近線性，而景深在屈光度上
#: 是常數）。
DOF = 145.0

#: 一般人頭的寬度（公尺）。**不是假設值** —— 從資料反推得到 ~17.5 cm，兩個
#: 相距很遠的錨點反推出來一致（比值 1.06）。
HEAD_M = 0.175
#: 感光元件寬度（公釐）。fp 是全片幅。
SENSOR_MM = 36.0


def default_scale(focal_mm, frame_px=1620.0, object_m=HEAD_M):
    """預設的主體尺度 `k`：不知道是誰的時候用這個。

    `大小 = k · 屈光度`，而投影給出 `大小 = 焦距(像素) × 實際寬度 / 距離`，
    所以 `k = 焦距(像素) × 實際寬度`。

    28mm 全片幅、1620 px 寬 → **k ≈ 221**。實測學到的尺度是 188/200/206/215/291
    —— 預設值落在中間。

    **這個地板非有不可。** 沒有它的話「不認得這個人」就等於「完全沒有幾何」，
    只能靠對比掃描；有了它，誤差是兩人臉寬的差距，大約一個景深。實測參考：
    假設 14 cm 而實際 15.2 cm（差 8%）造成 120 單位偏差。
    """
    return frame_px * focal_mm / SENSOR_MM * object_m


def _fit_poly(s, y):
    """擬合，**次數由跨度和點數決定**。回傳 (係數, RMS) 或 None。

    見 `QUAD_MIN_SPREAD` 的實測表：二次式在跨度不夠時是在描雜訊。
    線性只是二次式的 `a → 0`，所以這不是「分類」，是**不去估一個估不出來的
    係數** —— 資料夠好的時候二次會自己被啟用。
    """
    if len(s) < MIN_PAIRS:
        return None
    spread = s.max() / max(s.min(), 1e-6)
    if spread < MIN_SPREAD:
        return None
    deg = 2 if (spread >= QUAD_MIN_SPREAD and len(s) >= QUAD_MIN_PAIRS) else 1
    coef = np.polyfit(s, y, deg)
    if deg == 1:                    # 補一個 0 的二次項，下游一律用 polyval
        coef = np.r_[0.0, coef]
    rms = float(np.sqrt(((y - np.polyval(coef, s)) ** 2).mean()))
    if not np.all(np.isfinite(coef)) or rms > MAX_RMS:
        return None
    return coef, rms


class Model:
    """鏡頭曲線 + 主體尺度。

        m = Model(lo, hi, focal_mm=28, path=...)
        m.position(size_px)                 # 大小 → 該去哪
        m.learn_from_sweep(size_px, pos)    # 掃描確認過的配對 → 更新尺度
    """

    def __init__(self, lo, hi, focal_mm=28.0, path=None):
        self.lo, self.hi = float(lo), float(hi)
        self.focal_mm = float(focal_mm)
        self.path = pathlib.Path(path) if path else None
        #: [a, b, c]，位置 = a·d² + b·d + c。鏡頭的性質。
        self.coef = None
        self.pairs: list[tuple[float, float]] = []   # (屈光度, 位置)
        self.rms = None
        #: 主體尺度。**永遠有值** —— 沒學過就是預設值，見 default_scale。
        self.scale = default_scale(self.focal_mm)
        self.scale_learned = False
        #: [A, B, C]，位置 = A·大小² + B·大小 + C。**從日常使用自己學的那條。**
        #: 有它就優先用它 —— 它是在這顆鏡頭、這個主體上直接量到的，沒有假設。
        self.coef_size = None
        self.pairs_size: list[tuple[float, float]] = []   # (大小, 確認的位置)
        self.rms_size = None
        if self.path and self.path.exists():
            self._load()

    # ── 使用 ──────────────────────────────────────────────────────────
    @property
    def ready(self):
        """能不能把大小換算成位置。兩條曲線任一條備好就算。"""
        return self.coef is not None or self.coef_size is not None

    def position_for_dioptre(self, d):
        if self.coef is None or d is None or d <= 0:
            return None
        return float(np.clip(np.polyval(self.coef, d), self.lo, self.hi))

    def dioptre_at(self, position):
        """位置 → 屈光度。解二次式，取落在合理範圍的那個根。"""
        if self.coef is None:
            return None
        r = np.roots(np.r_[self.coef[:-1], self.coef[-1] - float(position)])
        r = np.real(r[np.isreal(r)])
        r = r[r > 0]
        return float(r.min()) if len(r) else None

    def position(self, size_px):
        """給視角大小，回傳該去的位置。

        **優先用自己學的那條（大小空間）** —— 它是在這顆鏡頭、這個主體上直接
        量到的，中間沒有屈光度、沒有 k、沒有任何假設。屈光度那條是後備，給
        「還沒累積夠配對」和「剛換主體只有一組配對」的時候用。
        """
        if not size_px:
            return None
        if self.coef_size is not None:
            return float(np.clip(np.polyval(self.coef_size, size_px),
                                 self.lo, self.hi))
        if self.coef is None:
            return None
        return self.position_for_dioptre(size_px / self.scale)

    def at_end_of_travel(self, position, margin=50.0):
        """幾何指到行程盡頭 —— 通常是尺度錯了，不是主體真的貼在鏡頭上。

        照做的話畫面會整個糊掉，而且下一次校正也會在錯的地方做。
        """
        return position is not None and (position >= self.hi - margin
                                         or position <= self.lo + margin)

    # ── 學習：只有這一個入口 ──────────────────────────────────────────
    def learn_from_sweep(self, size_px, confirmed_position):
        """用一組**對比掃描確認過**的配對解出主體尺度。

        一個數字，一組配對就夠 —— 鏡頭曲線已經固定了。

        呼叫端必須保證 `size_px` 是**參考線索直接量到**的，不是推算的等效值。
        實測混進推算值的下場：兩次校正給出幾乎相同的位置（6843/6928）卻是差
        1.6 倍的大小（343/217 px），尺度在 202→207→134 之間跳。
        """
        if not size_px or confirmed_position is None:
            return False

        # ── 大小空間的配對：這是曲線自己學的來源 ──────────────────────
        self.add_pair(size_px, confirmed_position)

        # ── 主體尺度（後備用，也用來偵測換主體）────────────────────────
        d = self.dioptre_at(confirmed_position)
        if d is None or d <= 0:
            return bool(self.coef_size is not None)
        k = size_px / d
        if not self.scale_learned:
            self.scale = k
        elif abs(k - self.scale) / self.scale > 0.35:
            # **換主體了。** 大小空間的配對混了兩個 k，不在同一條拋物線上，
            # 全部作廢重來 —— 留著只會把曲線擬歪。
            self.pairs_size, self.coef_size, self.rms_size = [], None, None
            self.pairs_size.append((float(size_px), float(confirmed_position)))
            self.scale = k
        else:
            self.scale = 0.7 * self.scale + 0.3 * k     # 壓雜訊
        self.scale_learned = True
        self._save()
        return True

    def add_pair(self, size_px, confirmed_position):
        """記一組**掃描確認過**的 (大小, 位置)，並重擬大小空間的曲線。

        不需要距離。四組夠、跨度夠就擬得出來，而那在日常使用中自己會累積。
        """
        size, pos = float(size_px), float(confirmed_position)
        # 同一個大小附近的舊配對換掉，不然靜止的主體會灌爆同一格
        self.pairs_size = [(s_, p_) for s_, p_ in self.pairs_size
                           if abs(s_ - size) / max(size, 1e-6) > 0.08]
        self.pairs_size.append((size, pos))
        self.pairs_size = self.pairs_size[-40:]
        ok = self._fit_size()
        # **配對本身一定要存**，不管擬不擬得出來。
        # 踩過：`_fit_size` 在不足 4 組時提早 return，還沒走到 _save() ——
        # 於是採集了兩輪、每輪存下 0 組，下一次啟動全部歸零。
        self._save()
        return ok

    def _fit_size(self):
        got = _fit_poly(np.array([p[0] for p in self.pairs_size]),
                        np.array([p[1] for p in self.pairs_size]))
        if got is None:
            return False
        self.coef_size, self.rms_size = got
        self._save()
        return True

    def add_anchor(self, dioptre, position):
        """加一個**鏡頭曲線**的錨點並重擬。校正鏡頭用，需要知道距離。

        日常追蹤用 `learn_from_sweep`，不需要距離。
        """
        if not dioptre or dioptre <= 0:
            return False
        self.pairs = [(d, p) for d, p in self.pairs
                      if abs(d - dioptre) / dioptre > 0.08]
        self.pairs.append((float(dioptre), float(position)))
        self.pairs = self.pairs[-40:]
        return self._fit()

    def _fit(self):
        got = _fit_poly(np.array([p[0] for p in self.pairs]),
                        np.array([p[1] for p in self.pairs]))
        if got is None:
            return False
        self.coef, self.rms = got
        self._save()
        return True

    # ── 驗收 ──────────────────────────────────────────────────────────
    def check_size(self):
        """自己學的那條的外部驗收。回傳 (訊息, 通過嗎)。

        **不需要 k 也有一個外部檢查可用**：大小趨近 0 就是無限遠，而無限遠的
        對焦位置應該落在行程的遠端附近。那就是常數項 C。

        規格的最近對焦距離檢查需要距離，所以只有屈光度那條做得到 —— 這是
        自學曲線唯一少掉的驗收。
        """
        if self.coef_size is None:
            need = MIN_PAIRS - len(self.pairs_size)
            if need > 0:
                return f"{len(self.pairs_size)}/{MIN_PAIRS} 組配對", False
            return "跨度不夠 —— 需要主體在明顯不同的距離上各掃一次", False
        s = [p[0] for p in self.pairs_size]
        spread = max(s) / max(min(s), 1e-6)
        inf_pos = float(self.coef_size[-1])
        ok = self.lo - 2000 <= inf_pos <= self.lo + 3000
        return (f"{len(self.pairs_size)} 組，跨度 {spread:.1f}×，"
                f"RMS {self.rms_size:.0f}，無限遠 {inf_pos:.0f}"
                f"（行程下限 {self.lo:.0f}）{'' if ok else '  ✗'}"), ok

    def check(self, mfd_m=None):
        """把曲線外推到行程兩端，看合不合物理。回傳 (訊息, 通過嗎)。

        規格是**擬合從沒看過的事實** —— 這是唯一的外部驗收。實測 28mm Art：
        外推到近端得 26.6 cm，規格是 28 cm。
        """
        if self.coef is None:
            return "還沒學好", False
        msgs, ok = [], True
        dd = self.dioptre_at(self.hi)
        if dd:
            d = 1.0 / dd
            msgs.append(f"近端 {d*100:.1f} cm")
            if mfd_m and not (0.6 * mfd_m <= d <= 1.6 * mfd_m):
                msgs.append(f"**和規格 {mfd_m*100:.0f} cm 差太多**")
                ok = False
        inf_pos = float(self.coef[-1])
        msgs.append(f"無限遠 {inf_pos:.0f}（行程下限 {self.lo:.0f}）")
        if inf_pos < self.lo - 2000 or inf_pos > self.lo + 3000:
            msgs.append("**無限遠不在行程附近**")
            ok = False
        msgs.append(f"RMS {self.rms:.0f}／{len(self.pairs)} 組")
        return "，".join(msgs), ok

    def progress(self):
        """給使用者看的進度。**缺什麼要講成人話。**"""
        lines = []
        smsg, sok = self.check_size()
        lines.append(f"自學曲線  {smsg}"
                     + ("" if self.coef_size is not None
                        else " —— 讓主體在不同距離各掃一次就會自己長出來"))
        if self.coef is not None:
            spread = (max(d for d, _ in self.pairs) /
                      max(min(d for d, _ in self.pairs), 1e-6)) if self.pairs else 0
            msg, ok = self.check(0.28)
            lines.append(f"量測曲線  {len(self.pairs)} 組，跨度 {spread:.1f}×，"
                         f"{msg}{'' if ok else '  ✗'}")
        else:
            lines.append("量測曲線  無")
        lines.append(f"主體尺度  {self.scale:.0f}"
                     f"（{'學過' if self.scale_learned else '預設'}）"
                     f"   幾何用：{'自學曲線' if self.coef_size is not None else ('量測曲線+尺度' if self.coef is not None else '沒有')}")
        return "\n".join(lines)

    # ── 存檔 ──────────────────────────────────────────────────────────
    def _save(self):
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(
            {"coef": list(self.coef) if self.coef is not None else None,
             "pairs": self.pairs, "rms": self.rms,
             "lo": self.lo, "hi": self.hi,
             "scale": self.scale, "scale_learned": self.scale_learned,
             "coef_size": (list(self.coef_size)
                           if self.coef_size is not None else None),
             "pairs_size": self.pairs_size, "rms_size": self.rms_size}))

    def _load(self):
        try:
            d = json.loads(self.path.read_text())
        except Exception:
            return
        if abs(d.get("lo", -1) - self.lo) > 1 or abs(d.get("hi", -1) - self.hi) > 1:
            return                      # 換鏡頭了，舊的不算
        self.pairs = [tuple(p) for p in d.get("pairs", [])]
        c = d.get("coef")
        if c:
            self.coef, self.rms = np.array(c, float), d.get("rms")
        if d.get("scale"):
            self.scale = float(d["scale"])
            self.scale_learned = bool(d.get("scale_learned", True))
        self.pairs_size = [tuple(p) for p in d.get("pairs_size", [])]
        cs = d.get("coef_size")
        if cs:
            self.coef_size = np.array(cs, float)
            self.rms_size = d.get("rms_size")
