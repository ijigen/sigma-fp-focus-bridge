"""掃描預算的測試。**每一條都對應一個實際發生過的失敗。**

    .venv/bin/python test_budget.py
"""
from __future__ import annotations

import sys

from focus.budget import EVERY_S, QUIET_S, RETRY_S, STILL_S, Budget
from focus.model import Model
from focus.sweep import MIN_SPAN, min_span

LO, HI = 3168.0, 14296.0


def model(ready=True, scale_learned=True):
    m = Model(LO, HI, 28.0)
    if ready:
        m.coef = [527.14, 593.97, 4582.60]
    m.scale_learned = scale_learned
    return m


class FakeSubject:
    """只回答 Budget 會問的那幾件事。"""

    def __init__(self, visible=True, direct=True, gone=0.0, still=99.0):
        self.visible, self.direct = visible, direct
        self._gone, self._still = gone, still

    def gone_for(self, t):
        return self._gone

    def still_for(self, t):
        return self._still


def ok(name, cond):
    print(f"  {'✓' if cond else '✗'} {name}")
    return bool(cond)


def main():
    good = []
    t = 1000.0

    # ── 靜態場景不該掃。「瘋狂拉焦」的迴歸測試 ────────────────────────
    print("靜態場景，模型完備：")
    b = Budget(model(), LO, HI)
    b.best_sharp = {'face': 0.05}
    b.last_t = t - 100                      # 節流早就過了
    wants = [b.consider(t + i * 5, FakeSubject(), geom=5900, sharp=0.05)
             for i in range(20)]
    good.append(ok("100 秒內一次都不掃", not any(wants)))

    # ── 冷啟動要掃，而且要掃全行程 ────────────────────────────────────
    print("\n冷啟動：")
    b = Budget(model(ready=False), LO, HI)
    p = b.consider(t, FakeSubject(), geom=None)
    good.append(ok("沒有曲線 → 要掃", p is not None))
    good.append(ok("沒有幾何 → 掃全行程（不是繞著鏡頭現在的位置）",
                   p and p.half > 5000))
    b2 = Budget(model(scale_learned=False), LO, HI)
    good.append(ok("有曲線但尺度沒學過 → 要掃",
                   b2.consider(t, FakeSubject(), geom=5900) is not None))

    # ── 幾何指到行程盡頭 = 尺度錯了 ───────────────────────────────────
    print("\n幾何指到行程盡頭：")
    b = Budget(model(), LO, HI)
    b.last_t = t - 100
    good.append(ok("要掃", b.consider(t, FakeSubject(), geom=HI - 10) is not None))

    # ── 短空檔什麼都不做 ──────────────────────────────────────────────
    print("\n偵測空檔（實測中位 220 ms、77% 短於一秒）：")
    b = Budget(model(), LO, HI)
    b.last_t = t - 100
    good.append(ok(f"空檔 0.5 秒 → 不掃",
                   b.consider(t, FakeSubject(visible=False, gone=0.5)) is None))
    good.append(ok(f"空檔 {QUIET_S+1} 秒 → 要掃",
                   b.consider(t, FakeSubject(visible=False, gone=QUIET_S + 1))
                   is not None))

    # ── 變糊了才重新確認，而且只在靜止時 ──────────────────────────────
    print("\n畫面變糊：")
    b = Budget(model(), LO, HI)
    b.last_t, b.best_sharp = t - 100, {'face': 0.05}
    good.append(ok("靜止且變糊 → 要掃",
                   b.consider(t, FakeSubject(still=STILL_S + 1), geom=5900,
                              sharp=0.01, kind="face") is not None))
    good.append(ok("變糊但主體在動 → 不掃（動態模糊冒充失焦 150 單位）",
                   b.consider(t, FakeSubject(still=0.0), geom=5900,
                              sharp=0.01, kind="face") is None))
    # 換量測區域時，銳利度不可比 —— 實測切換那一幀跳 2794%，共用基準會
    # 直接觸發一次假掃描（使用者看得見的拉焦）
    good.append(ok("同樣的值但換成量眼睛 → **不掃**（沒有那個區域的基準）",
                   b.consider(t, FakeSubject(still=STILL_S + 1), geom=5900,
                              sharp=0.01, kind="eye") is None))

    # ── 節流 ──────────────────────────────────────────────────────────
    print("\n節流：")
    b = Budget(model(ready=False), LO, HI)
    b.last_t = t
    good.append(ok(f"{EVERY_S-1} 秒內不再掃",
                   b.consider(t + EVERY_S - 1, FakeSubject()) is None))
    good.append(ok(f"{EVERY_S+1} 秒後可以",
                   b.consider(t + EVERY_S + 1, FakeSubject()) is not None))

    # ── 錄影中：單向、慢、絕不回頭 ────────────────────────────────────
    print("\n錄影中：")
    b = Budget(model(), LO, HI)
    b.last_t = t - 100
    p = b.consider(t, FakeSubject(visible=False, gone=QUIET_S + 1),
                   recording=True)
    good.append(ok("單向（抽風=來回，單向是允許的）", p and not p.both_ways))
    good.append(ok("慢（過頭要看不見）", p and p.rate <= 1000))
    p2 = b.consider(t, FakeSubject(visible=False, gone=QUIET_S + 1),
                    recording=False)
    good.append(ok("不錄影 → 雙向", p2 and p2.both_ways))

    # 錄影中只做「救畫面」，不做「建模型」。
    # 分界是「這一刻的畫面已經毀了嗎」—— 預防性的掃描只會讓還好的畫面變壞。
    b = Budget(model(scale_learned=False), LO, HI)
    b.last_t = t - 100
    good.append(ok("尺度沒學過 + 錄影中 → 不掃（用預設 k）",
                   b.consider(t, FakeSubject(), geom=5900,
                              recording=True) is None))
    good.append(ok("尺度沒學過 + 不錄影 → 掃",
                   b.consider(t, FakeSubject(), geom=5900,
                              recording=False) is not None))
    b = Budget(model(ready=False), LO, HI)
    b.last_t = t - 100
    good.append(ok("沒有曲線 + 錄影中 → 不掃",
                   b.consider(t, FakeSubject(), recording=True) is None))
    b = Budget(model(), LO, HI)
    b.last_t, b.best_sharp = t - 100, {'face': 0.05}
    good.append(ok("變糊了 + 錄影中 → 不掃（修模型是開拍前的事）",
                   b.consider(t, FakeSubject(still=STILL_S + 1), geom=5900,
                              sharp=0.01, recording=True, kind="face") is None))
    good.append(ok("幾何指到行程盡頭 + 錄影中 → **仍然掃**（畫面已經毀了）",
                   b.consider(t, FakeSubject(), geom=HI - 10,
                              recording=True) is not None))
    good.append(ok("主體不見很久 + 錄影中 → **仍然掃**",
                   b.consider(t, FakeSubject(visible=False, gone=QUIET_S + 1),
                              recording=True) is not None))

    print("\n開拍前的檢查：")
    b = Budget(model(ready=False), LO, HI)
    good.append(ok("沒有曲線 → 還不能拍", not b.ready_to_record()[0]))
    b = Budget(model(scale_learned=False), LO, HI)
    good.append(ok("尺度沒學過 → 還不能拍", not b.ready_to_record()[0]))
    b = Budget(model(), LO, HI)
    good.append(ok("都好了 → 可以拍", b.ready_to_record()[0]))

    # ── 找不到就別再找 ────────────────────────────────────────────────
    print("\n關燈、沒東西可對（實測會每 2.2 秒無限重掃）：")
    b = Budget(model(ready=False), LO, HI)
    b.half = b.max_half
    tt = t
    for i in range(2):
        p = b.consider(tt, FakeSubject())
        assert p is not None
        b.done(tt, p, {"pos": None, "span": 1.0})
        tt += EVERY_S + 1
    good.append(ok("連續失敗兩次後停手",
                   b.consider(tt, FakeSubject(visible=False, gone=99)) is None))
    good.append(ok(f"{RETRY_S:.0f} 秒後才再試",
                   b.consider(tt + RETRY_S + 1,
                              FakeSubject(visible=False, gone=99)) is not None))

    # ── 掃描期間動了就作廢 ────────────────────────────────────────────
    print("\n掃描結果的驗收：")
    b = Budget(model(), LO, HI)
    p = b.consider(t, FakeSubject(), geom=HI - 10)
    r = {"pos": 5900.0, "span": MIN_SPAN + 5}
    good.append(ok("主體沒動 → 採用",
                   b.done(t, p, r, size_before=200, size_after=204)[0]))
    good.append(ok("大小差 15% → 作廢（實測尺度會在 188/291 之間跳）",
                   not b.done(t, p, r, size_before=200, size_after=230)[0]))
    # 對比門檻現在住在 sweep 裡（只有它知道自己掃了多寬），所以掃不出峰時
    # 回的是 pos=None。budget 只要認得那個就好。
    good.append(ok("掃不出峰（pos=None）→ 不採用",
                   not b.done(t, p, {"pos": None, "span": 1.0,
                                     "why": "對比不足（1.0× < 3.9）"})[0]))

    print("\n移過去 vs 寫進曲線（不同的嚴格度）：")
    clean = {"pos": 5900.0, "span": 20.0, "why": None, "spread": 19.0}
    g, l, _ = b.done(t, p, clean)
    good.append(ok("乾淨的掃描 → 移過去，而且拿去學", g and l))
    fall = {"pos": 13692.0, "span": 11.0, "why": "頂點外插", "spread": 1191.0}
    g, l, w = b.done(t, p, fall)
    good.append(ok("兩趟差 1191（實測的中毒案例）→ 移過去，但**不學**",
                   g and not l))
    okish = {"pos": 5900.0, "span": 20.0, "why": "頂點外插", "spread": 40.0}
    g, l, w = b.done(t, p, okish)
    good.append(ok("頂點外插但兩趟只差 40 → **學**（argmax 精度 ±42 單位夠用）",
                   g and l))
    junk = {"pos": 5900.0, "span": 20.0, "why": "開口向上", "spread": 40.0}
    g, l, w = b.done(t, p, junk)
    good.append(ok("開口向上 → 不學（資料是垃圾）", g and not l))
    wide = {"pos": 5900.0, "span": 20.0, "why": None, "spread": 500.0}
    g, l, w = b.done(t, p, wide)
    good.append(ok("兩趟差 500 單位 → 移過去，但**不學**", g and not l))

    print(f"\n{sum(good)}/{len(good)} 通過")
    return 0 if all(good) else 1


if __name__ == "__main__":
    sys.exit(main())
