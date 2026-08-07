"""掃描預算：什麼時候值得花一次掃描。**唯一花錢的地方。**

## 為什麼這是核心

把這個專案量到的每一個失敗排出來看：

| 症狀 | 真正的原因 |
|---|---|
| 瘋狂拉焦 | 掃太頻繁 |
| 特寫對不到焦 | 搜尋範圍不含答案（`REFINE_HALF_MAX=1600`，而需要 8000） |
| 關燈後每 2.2 秒無限重掃 | 沒東西可找卻一直掃 |
| 尺度 188↔291 跳 | 主體在那 2.7 秒裡動了 |
| 掃到背景不是臉 | 量錯區域（畫面中央是有紋理的門） |

**沒有一個是控制迴路的問題** —— 目標穩定時致動誤差是 1 單位。全部是掃描預算
的失敗。所以它是一個有名字的元件，規則一句話：

> 只有在「答案會改變行為」而且「主體會靜到答案還有效」而且「答案在範圍裡」
> 的時候，才花一次掃描。

## take 是天然的界線

使用者的原話：「**一次抽風，整個 take 就廢了**」。單位是 take，所以規則的單位
也是 take。而 bridge 已經在廣播錄影狀態了，這是免費的。

    錄影中      禁止雙向掃描。幾何失效 → 單向、慢、絕不回頭
    不錄影      盡量掃。這是唯一該建模型的時候
    按下錄影前   模型沒好就先掃到好

## 抽風是「來回」，不是「移動」

使用者的定義。單向、平順、有明確目的地的移動是允許的 —— 那正是跟焦員在做的
事。禁止的是**反向**。

單向掃描的代價算得出來：實測單向偏 −47 單位、雙向偏 +13，而景深約 145。
**不到三分之一個景深，用得起。**

## 計時器不是理由，只能當節流

舊版拿 `SEARCH_EVERY_S / CALIB_EVERY_S / CALIB_BURST_S` 當觸發，結果是對著
靜態畫面每三秒掃一次、無限重複。觸發只有三個，每個都有實測：

1. **沒有模型** —— 冷啟動
2. **幾何指到行程盡頭** —— 尺度錯了的特徵
3. **主體靜止，但畫面比曾經達到的糊**

第三個裡「靜止」非有不可：動態模糊和失焦模糊對指標是同一件事，而且大得多
（0.5 m/s 橫移塗抹 10.5 px，是容許彌散圓的八倍，實測讓指標掉 46%，冒充約
150 單位的失焦）。不加這個條件，主體一動就誤判成失焦，**在最不該拉焦的時候
拉焦**。
"""
from __future__ import annotations

from dataclasses import dataclass

from .sweep import HALF, MIN_SPAN, RATE_FAST, RATE_SLOW, WIDEN

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "掃描預算": (1, "三個觸發：沒有模型／幾何指到行程盡頭／靜止但變糊"),
}

#: 兩次掃描至少隔這麼久。**這是節流，不是觸發。**
EVERY_S = 3.0
#: 掃描前要求主體已經靜止多久。
#:
#: 事前判斷不夠 —— 雙向掃描 2.7 秒，比任何合理的判斷窗口都長。所以還要
#: **事後對照**（掃描前後的大小差 ≤8%），那才是真正的檢查。
STILL_S = 1.2
#: 追蹤中的銳利度掉到「上次確認時」的這個比例，就值得重新確認。
#:
#: 只在主體靜止時判斷 —— 見模組說明。
BLUR_BELOW = 0.55
#: 看不到主體多久才開始主動搜尋。
#:
#: 實測偵測空檔中位只有 **220 ms**、77% 短於一秒，而一次掃描要 1.4 秒 ——
#: **反應比它要反應的事件還長**。那些短空檔應該什麼都不做。
QUIET_S = 1.5
#: 在最大範圍上連續失敗這麼多次就放棄，直到有新線索或過了這麼久。
#:
#: 找不到就是找不到 —— 關燈、沒有主體、或畫面根本沒有可對焦的細節。而每一次
#: 「再試」都是一趟全行程掃描。實測關燈之後它每 2.2 秒掃一次、無限重複，
#: 那是使用者睡覺時最不該發生的事。
GIVE_UP_AFTER, RETRY_S = 2, 60.0
#: 兩趟的峰要差在這個範圍內，才敢拿去**學**。
#:
#: 「移過去」和「寫進曲線」是兩件不同嚴格度的事：移過去錯了下一幀就修正，
#: 寫進曲線錯了一輩子錯。實測的五次掃描：19 / 77 / 165 / 224 / **1191**。
#: 那個 1191（8 個景深）配上「頂點外插」，卻被舊版接受並餵去學習 —— 而它的
#: 位置是 13692，距離近端只剩 604 單位。
LEARN_MAX_SPREAD = 200.0


@dataclass
class Plan:
    """要掃什麼。`None` 表示現在不值得掃。"""

    centre: float
    half: float
    both_ways: bool
    rate: float
    why: str                    #: 為什麼要掃 —— 進紀錄，事後檢討用

    @property
    def span(self):
        return 2 * self.half


class Budget:
    """管掃描的帳。

        b = Budget(model)
        plan = b.consider(t, subject, geom=..., sharp=..., recording=...)
        if plan: ... 掃 ...  b.done(plan, result, size_before, size_after)
    """

    def __init__(self, model, lo, hi):
        self.model = model
        self.lo, self.hi = float(lo), float(hi)
        self.max_half = (hi - lo) / 2
        self.half = HALF
        self.last_t = 0.0
        self.fails = 0              #: 在最大範圍上連續失敗幾次
        self.gave_up_at = None
        #: 上次確認成功時的銳利度，**按量測區域分開存**。
        #:
        #: 眼睛和臉框的絕對銳利度差一個數量級（實測切換那一幀相對跳動
        #: **2794%**，而沒切換時是 3%），共用一個基準的話，換區域就等於觸發
        #: 一次假的「變糊了」→ 一次使用者看得見的拉焦。
        #:
        #: **但這個修正在現有的三份素材上一次都沒救到。** 因為眼睛幾乎一直
        #: 偵測得到，換區域的幀只有 2%（t4 是 29/1219，rectest2 是 0）。
        #: 留著的理由不是實測效益，是**尺度不一致本身就是錯的**：拿一個區域
        #: 的值去比另一個區域的基準，在邏輯上不成立。代價是一個 dict 取代一個
        #: float，沒有新門檻、沒有新參數。
        #:
        #: 而且它會在最糟的時候發生：眼睛偵測失敗 = 主體轉太多或太糊 = 正是
        #: 最需要正確判斷的時候，而三份素材剛好都是眼睛穩定的情況。
        self.best_sharp = {}
        self.spent = 0              #: 這次執行掃了幾次 —— 「瘋狂拉焦」的量化

    # ── 要不要掃 ──────────────────────────────────────────────────────
    def consider(self, t, subject, *, geom=None, sharp=None, recording=False,
                 kind=None):
        """回傳 Plan 或 None。**不做任何動作，只回答值不值得。**"""
        if t - self.last_t < EVERY_S:
            return None                          # 節流

        if self.gave_up_at is not None:
            # 放棄之後，只有新線索或時間到才重新開始
            if not (subject.visible or t - self.gave_up_at > RETRY_S):
                return None
            self.gave_up_at, self.fails, self.half = None, 0, HALF

        why = self._why(t, subject, geom, sharp, recording,
                        kind or getattr(subject, "focus_kind", "?"))
        if why is None:
            return None

        # ── 範圍 ──────────────────────────────────────────────────────
        # 有模型就繞著幾何預測掃；沒有就掃全行程。
        #
        # 沒有模型時**不能**繞著鏡頭現在的位置 —— 鏡頭可能停在背景上，±1200
        # 根本搆不到主體。實測繞中心掃出來的峰全是背景（3173–4400，全部低於
        # 無限遠的 4583）；改成全行程之後三次都落在主體（5974/5932/5817，
        # 對比 33–44×）。
        if geom is not None:
            centre, half = geom, self.half
        else:
            centre, half = (self.lo + self.hi) / 2, self.max_half - 60

        # ── 錄影中：單向、慢 ──────────────────────────────────────────
        both = not recording
        rate = RATE_SLOW if recording else RATE_FAST
        return Plan(centre=float(centre), half=float(min(half, self.max_half)),
                    both_ways=both, rate=rate, why=why)

    def _why(self, t, subject, geom, sharp, recording, kind="?"):
        """有沒有理由。**計時器不算理由。**

        `recording` 會把理由分成兩類：

            建模型   還沒有曲線、尺度沒學過、變糊了要修
                     → **錄影中一律不做**。那是開拍前的事
            救畫面   幾何指到行程盡頭、主體不見很久
                     → 錄影中仍然做，但單向、慢、絕不回頭

        分界是「這一刻的畫面已經毀了嗎」。建模型的三個理由都是**預防性**的 ——
        畫面現在還好，掃描只會讓它變壞。救畫面的兩個是畫面已經在壞了。

        使用者的話：「一次抽風，整個 take 就廢了」。所以 take 進行中只做
        不做會更糟的事。
        """
        # ── 救畫面：錄影中也做 ────────────────────────────────────────
        if geom is not None and self.model.at_end_of_travel(geom):
            # 幾何指到行程盡頭，通常是尺度錯了而不是主體貼在鏡頭上。
            # 照做的話畫面會整個糊掉 —— 那比一次單向拉焦糟。
            return "幾何指到行程盡頭"
        if not subject.visible:
            gone = subject.gone_for(t)
            if gone is not None and gone > QUIET_S:
                return f"看不到主體 {gone:.1f} 秒"
            return None                          # 短空檔什麼都不做

        # ── 建模型：只在不錄影時 ──────────────────────────────────────
        if recording:
            return None
        if not self.model.ready:
            return "還沒有鏡頭曲線"
        if not self.model.scale_learned and subject.visible and subject.direct:
            return "主體尺度還沒學過"
        base = self.best_sharp.get(kind)
        if (sharp is not None and base
                and sharp < base * BLUR_BELOW
                and subject.still_for(t) >= STILL_S):
            return f"靜止但變糊了（{sharp:.4f} → 當初 {base:.4f}，量{kind}）"
        return None

    def ready_to_record(self):
        """開拍前的檢查。回傳 (可以了嗎, 說明)。

        「按下錄影前，模型沒好就先掃到好」—— 而使用者要知道什麼時候算好。
        沒有這個的話，模型還沒建好就開拍，整個 take 只能靠預設尺度。
        """
        if not self.model.ready:
            return False, "還沒有鏡頭曲線 —— 讓它掃幾次"
        if not self.model.scale_learned:
            return False, "主體尺度還沒學過 —— 對著主體站一下"
        if self.gave_up_at is not None:
            return False, "找不到可對焦的東西"
        return True, f"可以拍了（尺度 {self.model.scale:.0f}）"

    # ── 掃完之後 ──────────────────────────────────────────────────────
    def done(self, t, plan, result, *, size_before=None, size_after=None,
             sharp_after=None, kind="?"):
        """回報結果。回傳 (要不要移過去, 能不能拿去學, 說明)。

        **兩個判斷，不同的嚴格度。** 移過去錯了下一幀就修正；寫進曲線錯了
        一輩子錯，而且會把之後所有的幾何預測帶歪。所以學習要求：

            兩趟的峰差 ≤ 200 單位（≈1.4 個景深）—— 這是主要的守衛
            峰不是「樣本太少」或「開口向上」—— 那兩種表示資料是垃圾

**「頂點外插」不擋。** 它只表示細部的拋物線沒擬成、退回用 argmax，而 argmax
的精度就是取樣間隔的一半：2500 單位/秒、30 fps 下是 ±42 單位（0.3 個景深），
拿來學夠用。實測第一版連它一起擋，結果連續三次採集全被拒絕 —— 而抓到那個
中毒配對（峰 13692）的其實是兩趟差 1191，不是外插。


        **主體在掃描期間動了的話整次作廢。** 這是校正唯一的對照，而且非有不可：
        雙向掃描 2.7 秒，遠長於「靜止 1.2 秒」的判準。實測沒有這道檢查時，
        兩次校正給出相差 120 單位的位置卻是差 1.5 倍的大小 —— 尺度因此在
        188/291 之間跳，而尺度一錯，幾何就把鏡頭推到行程盡頭。
        """
        self.last_t = t
        self.spent += 1
        at_max = plan.half >= self.max_half - 200

        if result.get("pos") is None:
            # 對比不足 = 這個範圍裡沒有峰。不要照雜訊移動，放大再找。
            self.half = min(self.half * WIDEN, self.max_half)
            self.fails = self.fails + 1 if at_max else 0
            if self.fails >= GIVE_UP_AFTER:
                self.gave_up_at = t
                return False, False, (f"整段行程都找不到東西可對（對比 "
                                      f"{result.get('span') or 0:.1f}×）—— 停手")
            return False, False, (f"對比不足 {result.get('span') or 0:.1f}×，"
                                  f"下次 ±{self.half:.0f}")

        if size_before and size_after:
            drift = abs(size_after - size_before) / size_before
            if drift > 0.08:
                return False, False, (f"主體在掃描期間動了（{size_before:.0f}→"
                                      f"{size_after:.0f} px）—— 這次作廢")

        self.half = max(HALF, self.half / WIDEN)
        self.fails = 0
        if sharp_after is not None:
            self.best_sharp[kind] = sharp_after

        spread = result.get("spread")
        if result.get("why") in ("樣本太少", "開口向上"):
            return True, False, f"移過去了，但資料是垃圾（{result['why']}）—— 不拿去學"
        if spread is not None and spread > LEARN_MAX_SPREAD:
            return True, False, (f"移過去了，但兩趟差 {spread:.0f} 單位"
                                 f"（>{LEARN_MAX_SPREAD:.0f}）—— 不拿去學")
        return True, True, None

    def status(self):
        return (f"掃了 {self.spent} 次   下次半寬 ±{self.half:.0f}"
                + (f"   已放棄（{RETRY_S:.0f}s 後再試）"
                   if self.gave_up_at is not None else ""))
