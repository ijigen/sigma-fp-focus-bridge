"""誰要清楚 —— 從線索的觀測，跨幀維持同一個主體。

**這個模組不跑偵測器。** 它吃觀測的 dict（`enrich.py` 寫進附加檔的形狀），
所以實時和重放餵給它的是同一種東西。偵測器怎麼跑是 `cues.py` 的事。

## 主體 = 一個會延續的框 + 一個尺度

臉不特別，臉只是最容易拿到框的東西。幾何要的是「這東西多大」加上「多大對應
多遠」，而後者（尺度）掃描一次就解得出來（見 model.py）。

所以對著手指、杯子、貓，不需要新演算法 —— 需要一個框和一次掃描。

## 直接量到 vs 推算的，必須分開

    直接量到   偵測器這一幀真的看到了   → 可以拿來學尺度
    推算的     從別的線索換算出來的     → 只能跟焦，不能學

實測不分的下場：兩次校正給出幾乎相同的位置（6843/6928）卻是差 1.6 倍的大小
（343/217 px），尺度在 202→207→134 之間跳，而尺度一錯，幾何就把鏡頭推到
行程盡頭。

比例是免費學的：實測 `人框/臉框 = 2.85`，散布 3.9%，整段漂移 0.8%，**2.2 秒
就學到可用的信心**。拿它去頂替（假裝臉不見了跟真值比）中位誤差 +0.2%。

**`_Ratio` 存的是它的倒數**（`參考/自己` = 臉/人 = 0.35），因為用的時候是
`人框寬 × 比例 = 等效臉寬`。在 1040 幀的舊素材上重新學到 **0.35**，
和 FINDINGS 的 2.85 完全對得起來（1/2.85 = 0.351）。

## 失去偵測時，前一刻就說了是哪一種

不是用銳利度分辨 —— **那條路試過而且是假的**：拿一張平的海報做對照（中央 vs
角落，距離完全相同），臉框/角落的銳利度比仍然從 0.52 擺盪到 4.65，而兩個峰
只差 76 單位。沒有深度差，比值照樣擺 9 倍。

用因果：偵測器**為什麼**失效，寫在失效前的軌跡裡。

| | 主體離開 | 主體貼近 |
|---|---|---|
| 消失前尺寸趨勢 | 縮小或不變 | 快速放大 |
| 消失前框的位置 | 移向邊緣 | 停在中央 |
| 消失前佔畫面 | 小 | 很大，接近或超出 |

四個訊號全部已經在手上。**門檻是待測的** —— 驗證方法見 DESIGN 第七節：
`fixtures/turn_and_walk.jsonl` 那 1040 幀正好是「面對鏡頭 → 轉開 → 出框 →
回來」。
"""
from __future__ import annotations

import collections
import math

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "量測區域": (2, "眼睛優先；框也正規化到 1620 寬（v1 用影格原始像素）"),
    "臉寬": (2, "**一律正規化到 1620 寬的座標**；v1 用影格原始像素"),
}

#: 偏好順序。前面的優先，而**參考線索是第一個 metric 線索** —— 比例都相對
#: 於它學。
PREFER = ("face", "body", "head")
#: 臉寬超過這個就改用眼睛當「該清楚的區域」。
#:
#: 依據是景深的物理：f/1.4、28mm 下，臉寬 340 px（0.7 m）時一張臉已經橫跨
#: **5 個景深**，568 px（0.42 m）時是 14 個，850 px（0.28 m）時是 32 個。
#: 到那個程度「對到臉」不再有意義，只有「對到哪一片」有意義。
#:
#: 遠距離不換，因為整張臉只佔一到三個景深，而臉框的訊號比眼睛多。
#: 實測：眼睛區域的對比在**每個距離**都是臉框的兩倍 ——
#:
#:     臉寬 235   臉框 10.8×   眼睛 21.9×
#:     臉寬 260   臉框  6.5×   眼睛 11.5×
#:     臉寬 611   臉框 12.5×   眼睛 35.4×
#:
#: 所以沒有理由設門檻。原本設 300 是猜「遠距離臉框訊號多」，量出來是反的。
#: 而太小的眼睛框會被 `sharpness.gray` 的最小尺寸擋掉（半尺寸解碼後 <24 px），
#: 那時自己退回臉框 —— 門檻由物理決定，不用我訂。
EYE_ABOVE_PX = 0.0
#: 學比例至少要幾次共同出現。實測 2.2 秒（~60 幀）到可用信心，取保守值。
RATIO_MIN_N = 20
#: 比例的相對散布超過這個就不採用 —— 那表示兩個線索量的不是同一個東西。
RATIO_MAX_SPREAD = 0.15
#: 接手的那一刻，用最近這麼多次共同出現的中位數當「當下的比例」。
RATIO_RECENT_N = 5
#: 接手時的落差用這麼長的時間化掉（秒）。見 `_Ratio` 的說明。
#:
#: **0 = 關閉，維持舊行為（直接用長期平均）。實拍當場否決，見 BODY_ABOVE_YAW。**
#:
#: 離線掃過 0.5 / 2 / 3 / 5 / 10 / 30 / 永不，5 秒是極值（30 秒和「永不回到
#: 平均」反而變差，那是舊 target.py 的錨點漂移）。但 5 秒的落差化解過程本身
#: 就是一段持續五秒的緩慢移動 —— 而使用者實拍看到的正是「很久才會對焦」。
RATIO_BLEND_S = 0.0
#: 偵測中斷多久算「不見了又回來」。實測空檔中位 220 ms，所以要比它長。
REACQUIRE_GAP_S = 0.15
#: **重新取得之後不信尺寸多久 —— 實測無效，留 0。**
#:
#: 假設是「重新找到的第一幀最不可信」。離線在三份素材上 A/B（0.2/0.4/0.8 秒）：
#: 超過一個景深的目標跳動 11→11、116→109、20→18 —— 等於沒動。
#:
#: 原因：那些跳動只有少數發生在重新取得之後，多數在**掉幀之前**就開始了
#: （信心已經在掉、框已經在亂跳）。事件的起點比我看的那一刻早。
REACQUIRE_HOLD_S = 0.0
#: **信心低於這個就不更新尺寸。** 框仍然回報，對焦點跟得住。
#:
#: 這是真正有效的那個。同樣三份素材：
#:
#:     >1 景深的跳動   11→7 · 116→73 · 20→17     三份都改善
#:     rectest（走到相機前）：總行程 374→147、失焦 90% 2.82→1.78
#:
#: 為什麼是信心而不是「剛重新找到」：信心在**整個事件**裡都是低的（實測一次
#: 快速轉頭 0.85→0.63），而重新取得只是事件的尾巴。
#:
#: 0.80 試過，太狠：丟掉 60% 的幀，而且 rectest2 上失焦從 0.18 惡化到 0.21。
#:
#: **每個線索一個門檻，不能共用。** 踩過：0.75 是拿臉框的分布訂的，而人框的
#: 信心天生低 0.1（中位 0.69–0.75 對臉框的 0.79–0.86），套上去之後
#: **99–100% 的人框被擋掉** —— 於是「轉頭時改用人框」實際上變成「轉頭時什麼
#: 都不做」，而抖動的指標看起來變好，只是因為抖動的幀被整批丟掉。
#:
#: 這和「把距離座標的相對門檻套到位置座標」是同一個錯誤：**在一個分布上訂的
#: 門檻，套到另一個分布上**。
MIN_CONF = {"face": 0.75, "body": 0.60, "head": 0.60, "eye": 0.60}
#: 沒列到的線索用這個。
MIN_CONF_DEFAULT = 0.60
#: 因果判別看失去偵測前多久的軌跡。
CAUSE_WINDOW_S = 0.6
#: 「靜止」的判準：視角大小的相對變化在這個範圍內。
#:
#: 8% 是實測校正掃描的作廢門檻（掃描前後大小差超過 8% 就是人在掃描期間動了）。
#: 用同一個數字，因為問的是同一件事。
STILL_REL = 0.08
#: 「貼近」的判準（**待測**，見 DESIGN 第七節）：框佔畫面寬度的比例，
#: 以及消失前的相對放大率（每秒）。
CLOSE_FRACTION = 0.55
CLOSE_GROWTH = 0.8
#: 「離開」的判準：框中心離畫面中心超過半寬的這個比例。
LEAVE_OFFSET = 0.7
#: 軌跡保留多久。取兩個用途裡長的那個。
TRAIL_S = 4.0


#: 參考影格寬度。**所有尺寸和框座標都換算到這個寬度。**
#:
#: live view 的解析度不是固定的：實測**按下錄影的那一刻從 1620×911 掉到
#: 640×360**。不正規化的話臉寬跟著掉 3.2 倍，幾何以為主體退後三倍，焦點衝到
#: 遠端待著不回來 —— 而那只在錄影時發生，也就是唯一真正重要的時候。
#:
#: **真正不變的量是「佔畫面的比例」**（`size / frame_w`）；乘上 REF_W 只是換個
#: 單位。**1620 不是對 live view 的假設，是校正當時用的單位** —— 存檔裡那四組
#: 配對（172/262/390/549 px）就是在 1620 下量的，所以用它才不會讓曲線作廢。
#:
#: 兩件實測支持這個做法：
#:
#:     視角沒變     把 1620 那張縮到 640 去對，最佳縮放 1.00×（相關 0.824），
#:                 兩側掉得很快 —— 是純縮圖，不是裁切
#:     偏差只有 4%  同一張圖跑兩種解析度，640 量到的臉佔畫面比例是 1620 的
#:                 0.963 倍（n=4）。在 240px 的臉上約 95 單位、0.65 個景深
REF_W = 1620.0


def from_cue(o):
    """`cues.Observation` → 附加檔的 dict。

    住在這裡而不是 record.py，因為它認識 `Observation` 的形狀 —— 那是邏輯，
    而紀錄格式不能跟邏輯綁在一起。`enrich.py` 也 import 這一個。
    """
    if o is None:
        return None
    b = o.box or {}
    box = {k: (None if b.get(k) is None else round(float(b[k]), 1))
           for k in ("x", "y", "w", "h", "cx", "cy")}
    box["conf"] = None if b.get("confidence") is None else round(
        float(b["confidence"]), 3)
    for k in ("yaw", "pitch", "roll", "quality"):
        if b.get(k) is not None:
            box[k] = round(float(b[k]), 3)
    # **一律換算到 1620 寬的座標。**
    #
    # 踩過（2026-08-09，使用者回報「錄影的時候就不會對焦了」）：**按下錄影的
    # 那一刻 live view 從 1620×911 掉到 640×360。** 偵測器在實際影格上量，
    # 所以臉寬跟著從 240 px 掉到 76 —— 幾何以為主體一秒內退後三倍，焦點
    # 直接衝到遠端。而那正好發生在最要緊的那一刻。
    #
    # 第二層：`sharpness.gray()` 假設框是 1620 座標再自己換算成實際影格，
    # 所以不正規化的話框會被縮兩次。
    #
    # 兩個問題同一個修法：**離開偵測器就換算，之後全系統只有一種座標。**
    fw = (getattr(o, "frame", None) or (REF_W, 0))[0] or REF_W
    k = REF_W / float(fw)
    if k != 1.0:
        for f in ("x", "y", "w", "h", "cx", "cy"):
            if box.get(f) is not None:
                box[f] = round(box[f] * k, 1)
    out = {"size": None if o.size_px is None else round(float(o.size_px) * k, 1),
           "box": box, "conf": round(float(o.confidence), 3),
           "clipped": bool(o.clipped), "trusted": bool(o.trusted),
           "frame": list(o.frame) if getattr(o, "frame", None) else None,
           "why": o.why}
    # 有兩個以上的候選才存 —— 「該對誰」需要它，而單人時它只是重複。
    cands = getattr(o, "candidates", None) or []
    if len(cands) > 1:
        out["all"] = [{k: round(float(b[k]), 1)
                       for k in ("x", "y", "w", "h", "cx", "cy")}
                      for b in cands]
    return out


#: 各線索的**幀間相對雜訊**，用來做反變異數加權（`Subject(fuse=True)`）。
#:
#: 實測 `data/me-live`（一個人、60 秒、一直跟焦）：
#:
#:     線索    覆蓋率   Δ中位   Δ90th   超過 5% 的幀
#:     臉      100%     1.4%    5.1%      10.3%
#:     身體    100%     0.2%    1.2%       0.9%    ← 安靜 7 倍，覆蓋率一樣
#:     眼      93%      1.7%    4.5%       8.0%
#:
#: **身體不是反應遲鈍，是臉在抖。** 任何剛體的視角大小都同樣正比於 1/距離，
#: 所以真正的距離變化在兩個線索上一樣大；真訊號的幀間分量必須 ≤0.2%，
#: 所以臉那 1.4% 幾乎全是雜訊。
#:
#: 離線比較（同一份素材，size → position，總行程量化成景深格）：
#:
#:     臉寬（現行）                >1景深 4.7%   Δ90th 107   總行程 539
#:     臉寬 + 信心≥0.75（現行閘門）        4.6%        105        437
#:     臉寬 + 身體交叉檢查 <5%             0.7%         60        250
#:     身體寬 ÷ 長期比值                  0.4%         26         87
#:     **臉+身體 反變異數加權**            **0.3%**     **25**     **92**
#:
#: ⚠️ **這只證明平順，沒證明準。** 那份錄影沒有掃描，所以沒有真值。一個永遠
#: 不動的線索總行程是 0 而且完全沒用 —— 見 FINDINGS〈偏頭：離線指標大勝，
#: 實拍當場否決〉。**要準度要有掃描確認的峰。**
CUE_NOISE = {"face": 0.014, "body": 0.002, "head": 0.014, "eye": 0.017}


class _Ratio:
    """一個線索相對於參考線索的大小比例。只在兩者同時出現時學。

    **用最近幾次的中位數，不是長期平均。**

    切換線索的那一刻是階躍的來源：實測換線索時目標跳動中位 **150–283 單位
    （1–2 個景深）**，而沒換時只有 1–5 單位。11 次切換裡有 6 次超過一個景深。

    原因是長期平均代表「這個人平均的身/臉比」，而切換的當下要的是「**這一刻**
    的身/臉比」—— 姿勢、轉頭、衣服都會讓它偏離平均，而那個偏離就是階躍的大小。

    而切換的前一幀兩個線索都還看得到，所以那一刻的比例是**直接量得到的**。
    用它，切換就沒有階躍 —— 這也和「只從直接量到的東西學」是同一條規矩。

    但**不能一直用最近幾次** —— 那等於把參考線索的雜訊接到自己身上，每一幀都
    接。實測（`data/t4`，臉大幅轉動）一直用最近 5 次：>1景深 19→47，最近 3 次
    更慘，92。轉頭時臉寬本來就是抖的，而那正是需要換線索的時候。

    所以：**平常用長期平均，只在接手的那一刻對齊當下**，然後把那個落差用
    `RATIO_BLEND_S` 秒指數化掉。階躍變成一段緩慢的單向移動 —— 而單向的緩慢
    移動不是抽風，抽風是看得見的來回。

    長期樣本另外用來判斷這個線索**能不能用**（ready）。
    """

    def __init__(self):
        self.v = collections.deque(maxlen=200)
        self._bias = 0.0
        self._bias_t = 0.0

    def add(self, mine, ref):
        if mine and ref:
            self.v.append(float(ref) / float(mine))

    @property
    def ready(self):
        if len(self.v) < RATIO_MIN_N:
            return False
        m = sum(self.v) / len(self.v)
        sd = (sum((x - m) ** 2 for x in self.v) / len(self.v)) ** 0.5
        return m > 0 and sd / m <= RATIO_MAX_SPREAD

    @property
    def mean(self):
        return sum(self.v) / len(self.v) if self.v else None

    @property
    def recent(self):
        if not self.v:
            return None
        r = sorted(list(self.v)[-RATIO_RECENT_N:])
        return r[len(r) // 2]

    def value(self, t):
        """接手之後的比例：從「當下量到的」平滑地回到「長期平均」。"""
        m = self.mean
        if m is None:
            return None
        if self._bias and t - self._bias_t < RATIO_BLEND_S * 4:
            return m + self._bias * math.exp(-(t - self._bias_t) / RATIO_BLEND_S)
        return m

    def take_over(self, t):
        """這一幀開始由這個線索給尺寸。把當下的落差記起來。"""
        m, r = self.mean, self.recent
        self._bias = (r - m) if (m is not None and r is not None) else 0.0
        self._bias_t = float(t)


#: 轉頭超過這麼多度就不用臉框估距離。見 `Subject.body_above_yaw`。
#:
#: 離線 A/B（同一段素材、同一個迴圈，只換這一個參數）：
#:
#:     t4（yaw 中位 24.5°、60% 超過 20°）
#:         只用臉        1151 幀   >1景深 132   總行程 188   失焦 0.34
#:         轉>20 用人框   1250 幀   >1景深  18   總行程  53   失焦 0.09
#:     run1（正臉，yaw 中位 3°）
#:         兩者**完全一樣** —— 門檻根本沒被觸發
#:
#: 30° 也試過，只拿到一半的效果（>1景深 71）。
#: **實拍當場被否決 —— 預設關閉。**
#:
#: 離線指標說它大勝（見下面的表），實拍的說法是「追蹤變得很慢，要很久才會
#: 對焦」。兩者不衝突：我的離線指標裡「總行程」變小被當成好事，而總行程變小
#: 有一半的原因就是鏡頭乾脆不動了。**沒有任何一個離線指標在量「多久收斂」。**
#:
#: 要再試的話 `Subject(body_above_yaw=20.0)`，但在有「收斂時間」這個指標
#: 之前不要再拿離線數字當證據。
BODY_ABOVE_YAW = None

#: 上面那組離線數字，留著當紀錄（**不足以支持啟用**）：
#:
#:     t4（yaw 中位 24.5°）   >1景深 130→17   總行程 182→49   失焦 0.33→0.09
#:     rectest（16.4°）              41→37          106→100        0.31→0.24
#:     rectest2（27.2°）              5→7           115→45         0.12→0.05
#:     t3 / run1（正臉）      幾乎不變 —— 門檻不會觸發
_BODY_ABOVE_YAW_TRIED = 20.0


class Subject:
    """跨幀維持同一個主體。

        s = Subject()
        s.update(t, obs)          # obs: {"face": {...}|None, "body": ..., ...}
        s.size_px, s.direct, s.box, s.source
    """

    def __init__(self, prefer=PREFER, frame_w=1620.0, frame_h=911.0,
                 fuse=False,
                 reacquire_hold_s=REACQUIRE_HOLD_S, min_conf=MIN_CONF,
                 body_above_yaw=BODY_ABOVE_YAW):
        #: 偵測中斷再回來之後，這麼久之內不更新尺寸。
        #:
        #: 實測一次快速轉頭：信心 0.85→0.63、掉 4 幀、重新找到時框位移 30 px，
        #: 而系統立刻照那一幀移動。那一幀是**最不可信的時刻**，卻和穩定追蹤了
        #: 十秒的那一幀有同樣的權重。
        #:
        #: 框仍然回報（對焦點跟得住），只是尺寸不拿來更新幾何。
        self.reacquire_hold_s = float(reacquire_hold_s)
        #: 信心低於這個就不更新尺寸。同上，框還在。
        self.min_conf = (dict(min_conf) if isinstance(min_conf, dict)
                         else float(min_conf))
        #: 轉頭超過這麼多度就**跳過臉框的尺寸**，改用人框換算。
        #:
        #: 實測（t4，1269 幀，yaw 中位 24.5°）：臉框的幀間尺寸雜訊在 yaw>20°
        #: 時從 1.2% 惡化到 2.4%，而人框是 0.2% 且**完全不隨轉頭惡化** ——
        #: 肩寬不會因為轉頭而改變。而幾何把尺寸雜訊放大約九倍。
        #:
        #: 代價是人框要乘一個學來的比例（實測 2.85，散布 3.9%），但那是**固定
        #: 偏差不是幀間抖動** —— 偏差會被曲線吸收，抖動每一幀都在。
        self.body_above_yaw = body_above_yaw
        self._hold_until = 0.0
        #: 把所有給得出尺寸的線索按雜訊加權合併。**預設關**，見 CUE_NOISE。
        self.fuse = bool(fuse)
        self.prefer = tuple(prefer)
        self.reference = self.prefer[0]
        self.frame_w, self.frame_h = float(frame_w), float(frame_h)
        self.ratios = {c: _Ratio() for c in self.prefer if c != self.reference}
        #: 目前這一幀
        self.size_px = None         #: 換算成**參考線索**尺度的大小
        self.box = None
        self.source = None          #: 哪個線索給的
        self.direct = False         #: 是不是參考線索直接量到的
        #: 參考線索**這一幀直接量到**的大小。合併之後 `size_px` 不再是
        #: 直接量到的，而學習只能用直接量到的（見 model.learn_from_sweep），
        #: 所以那條路要走這個。
        self.size_ref = None
        self.trusted = False
        self.t = None
        self.last_seen = None
        self.why_untrusted = None
        self._eye_box = None
        self._eye_each = None
        self._trail = collections.deque()    # (t, size, box, clipped)

    # ── 每一幀 ────────────────────────────────────────────────────────
    def update(self, t, obs):
        self.t = t
        obs = obs or {}
        # 中斷多久才回來 → 進入「剛重新找到」狀態
        if (self.last_seen is not None
                and t - self.last_seen > REACQUIRE_GAP_S):
            self._hold_until = t + self.reacquire_hold_s
        ref = obs.get(self.reference)

        # 比例只在兩者**同時**出現而且都可信時學
        if ref and ref.get("size") and ref.get("trusted"):
            for name, r in self.ratios.items():
                o = obs.get(name)
                if o and o.get("size") and o.get("trusted"):
                    r.add(o["size"], ref["size"])

        was = self.source          # 上一幀是誰給的尺寸 —— 判斷「接手」要用
        self.size_px = self.box = self.source = None
        self.size_ref = None
        self.direct = self.trusted = False
        self.why_untrusted = None
        e = obs.get("eye")
        self._eye_box = e.get("box") if e and e.get("trusted") else None
        self._eye_each = (e.get("all") if e and e.get("trusted") else None)

        # **兩趟。** 第一趟照規矩來（轉頭就不用臉寬），如果整趟下來沒有任何
        # 線索給得出尺寸，第二趟把那條規矩關掉。
        #
        # 踩過（實拍當場發現）：只跑第一趟的話，轉頭而人框又剛好偵測不到或
        # 比例還沒學好時，系統會**完全沒有尺寸** —— 不是對得差，是根本不動。
        # 使用者的說法是「要很久才會對焦」。抖動的臉寬也遠好過沒有臉寬。
        for name, ignore_yaw in ([(n, False) for n in self.prefer]
                                 + [(n, True) for n in self.prefer]):
            o = obs.get(name)
            if not o or not o.get("size"):
                continue
            if (not ignore_yaw and name == self.reference
                    and self.body_above_yaw is not None
                    and abs(math.degrees((o.get("box") or {}).get("yaw") or 0.0))
                    > self.body_above_yaw):
                continue          # 轉太多，這一幀的臉寬不拿來估距離
            if name == self.reference:
                self.size_px, self.direct = o["size"], True
                self.size_ref = o["size"]
            else:
                r = self.ratios.get(name)
                if not (r and r.ready):
                    continue            # 比例還沒學好，這個線索給不出尺度
                if was != name:
                    r.take_over(t)      # 接手 —— 用當下的比例，別跳
                self.size_px, self.direct = o["size"] * r.value(t), False
            self.box, self.source = o.get("box"), name
            self.trusted = bool(o.get("trusted"))
            # **框留著（對焦點跟得住），但尺寸不一定信。**
            need = (self.min_conf.get(name, MIN_CONF_DEFAULT)
                    if isinstance(self.min_conf, dict) else self.min_conf)
            if (t < self._hold_until
                    or (need and (o.get("conf") or 1.0) < need)):
                self.trusted = False
                self.why_untrusted = ("剛重新找到" if t < self._hold_until
                                      else "信心太低")
            break

        if self.fuse and self.size_px is not None:
            self._fuse(obs, t)

        if self.size_px is not None:
            self.last_seen = t
            self._trail.append((t, self.size_px, self.box,
                                bool((obs.get(self.source) or {}).get("clipped"))))
            # 因果判別只要 0.6 秒，靜止判斷要更長 —— 留長的那個。
            while self._trail and t - self._trail[0][0] > TRAIL_S:
                self._trail.popleft()

    # ── 查詢 ──────────────────────────────────────────────────────────
    @property
    def visible(self):
        return self.size_px is not None

    def _fuse(self, obs, t):
        """把其他給得出尺寸的線索按雜訊加權併進 `size_px`。

        **合併之後 `direct` 一律 False** —— 合併值是推算的，而推算的東西不能
        拿去學（見 `model.learn_from_sweep`）。學習走 `size_ref`。

        只併**比例已經學好**的線索：沒有比例就換算不到同一個尺度上。
        """
        terms = []
        for name in self.prefer:
            o = obs.get(name)
            if not o or not o.get("size"):
                continue
            if name == self.reference:
                v = o["size"]
            else:
                r = self.ratios.get(name)
                if not (r and r.ready):
                    continue
                v = o["size"] * r.value(t)
            w = 1.0 / max(CUE_NOISE.get(name, 0.014), 1e-6) ** 2
            terms.append((v, w))
        if len(terms) < 2:
            return
        tot = sum(w for _, w in terms)
        self.size_px = sum(v * w for v, w in terms) / tot
        self.direct = False

    def gone_for(self, t):
        return None if self.last_seen is None else t - self.last_seen

    def still_for(self, t):
        """主體已經靜止多久（秒）。看不到或正在動就回 0。

        判準是**視角大小的相對變化率**，不是絕對值 —— 物理上那是「速度 ÷
        距離」，與主體多大多遠都無關。用絕對門檻的話近距離會過嚴、遠距離
        過鬆（舊版踩過：「臉寬每秒不得變化超過 900 px」在近距離把所有幀都
        擋掉，focus 直接凍住）。
        """
        if not self._trail or self.size_px is None:
            return 0.0
        since = self._trail[-1][0]
        for tt, size, _, _ in reversed(self._trail):
            if abs(size - self.size_px) / max(self.size_px, 1e-6) > STILL_REL:
                break
            since = tt
        return max(0.0, self._trail[-1][0] - since)

    @property
    def focus_box(self):
        """**該清楚的區域** —— 和「追蹤的框」是兩件事。

        近距離換成眼睛（見 EYE_ABOVE_PX）。銳利度、掃描、「變糊了嗎」都用
        這個；身分延續和對焦點的位置仍然用 `box`。
        """
        if (self._eye_box is not None and self.size_px
                and self.size_px >= EYE_ABOVE_PX):
            return self._eye_box
        return self.box

    @property
    def focus_kind(self):
        """量測區域是哪一種。**銳利度只能和同一種比。**

        眼睛區域小、對比高，臉框大、對比低 —— 兩者的絕對銳利度差一個數量級。
        實測切換的那一幀相對跳動 **2794%**，而沒切換時是 3%。拿新區域的值去
        比舊區域的基準，會直接觸發一次不該有的掃描（使用者看得見的拉焦）。
        """
        if self._eye_box is not None and self.focus_box is self._eye_box:
            return "eye"
        return self.source or "none"

    @property
    def focus_boxes(self):
        """掃描要量的區域們。近距離回傳**兩隻眼睛各一個**。

        哪一隻比較近不用猜：掃描時分別量，**峰值落在較高位置的那隻就是較近
        的** —— 位置越高越近，那是這台相機的定義。使用者的要求是「近距離以
        近的那隻眼睛為主」，而這樣就不需要 yaw 的正負號慣例（實測
        `VNDetectFaceLandmarksRequest` 根本不回報 yaw）。
        """
        if (self._eye_each and len(self._eye_each) >= 2 and self.size_px
                and self.size_px >= EYE_ABOVE_PX):
            return list(self._eye_each)
        fb = self.focus_box
        return [fb] if fb else []

    def why_lost(self):
        """為什麼看不到了：`"close"`（貼太近）/ `"left"`（離開）/ None。

        判斷用的是**失去偵測前的軌跡**，不是現在這一幀 —— 現在這一幀什麼都
        沒有，本來就問不出東西。回傳 None 表示證據不足，呼叫端該保守處理。

        門檻是**待測的**。驗證方法：turn_and_walk 那 1040 幀，把每次失去偵測
        的前 600 ms 抽出來，看四個訊號分不分得開。
        """
        if len(self._trail) < 4:
            return None
        # **只看最後 CAUSE_WINDOW_S。** 軌跡本身留得比較長（靜止判斷要用），
        # 但因果判別問的是「消失前那一刻在做什麼」，吃到幾秒前的資料會把
        # 早就結束的動作算進來。
        end = self._trail[-1][0]
        win = [h for h in self._trail if end - h[0] <= CAUSE_WINDOW_S]
        if len(win) < 4:
            return None
        t0, s0, _, _ = win[0]
        t1, s1, b1, clipped = win[-1]
        dt = t1 - t0
        if dt < 1e-3 or not b1:
            return None
        growth = (s1 - s0) / max(s0, 1e-6) / dt          # 每秒相對放大率
        frac = float(b1.get("w") or 0) / self.frame_w
        off = abs(float(b1.get("cx") or 0) - self.frame_w / 2) / (self.frame_w / 2)

        if frac >= CLOSE_FRACTION or (growth >= CLOSE_GROWTH and clipped):
            return "close"
        if off >= LEAVE_OFFSET or growth < 0:
            return "left"
        return None

    def status(self):
        r = {n: (rr.mean if rr.ready else None) for n, rr in self.ratios.items()}
        return (f"{self.source or '—'}"
                f"{'' if self.direct else '（推算）'}"
                f"  {self.size_px:.0f}px" if self.size_px else "看不到"
                ) + f"   比例 {r}"
