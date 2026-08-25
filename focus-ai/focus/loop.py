"""跟焦迴路。把偵測、幾何、預測接起來 —— **沒有邏輯，只有順序**。

    影格 → 主體（誰要清楚）
         → 幾何（那一塊該對在哪）
         → 預測（補影像年齡 + 致動延遲）
         → 死區 → 送出

沒有分支，除了「有沒有主體」。沒有滑行、沒有爬山、沒有擺動、沒有退場機器。
舊的 `follow.py` 有 898 行和四台互相牽制的狀態機，而實測十分鐘裡 **33% 的幀
在退場路徑上**、最後四分鐘景深內 0%。

## 量不到大小時什麼都不做

實測空檔中位只有 **220 ms**、77% 短於一秒，而一次掃描要 1.4 秒 —— **反應比它
要反應的事件還長**。空檔一結束追蹤要把鏡頭拉回來，還沒拉完又進下一個空檔。
加上沉默閘門後退場路徑從 33% 的幀降到 20%。

## 掃描不在這裡

這是跟焦迴路，一秒三十次，看不見它在運作。掃描是**另一條迴圈**，速率低三個
數量級，而且看得見（會拉焦）—— 它住在 `budget.py` / `sweep.py`，還沒做。

分開的理由：兩者速率差三個數量級，擠在同一個 `while` 裡的結果是校正那 90 行
擠在每幀路徑上、還改著六個變數（`track2.py` 就是那樣）。

## 實時和重放跑的是同一份程式

`frames` / `driver` / `observe` 三個都是注入的（見 sources.py）。重放不是抄
一份控制邏輯來模擬 —— **它跑的就是這個函式**。舊 `replay.py` 抄了一份，於是
重放可能說「好」而正式版做的是別的事。
"""
from __future__ import annotations

from dataclasses import dataclass, asdict

from . import predict as predict_mod
from .subject import Subject

#: 目標變化小於這麼多就不下指令。
#:
#: 景深半寬實測 ~145 單位（整段行程幾乎常數），所以 12 很保守 —— 而保守是對的：
#: 每一個被接受的指令都讓相機聾掉 60 ms 以上，送得太碎只是讓它一直在忙。
DEADBAND = 12.0


@dataclass
class Decision:
    """這一幀決定了什麼。**版本專屬的衍生資料** —— 寫附加檔，不寫 log.jsonl。

    迴歸測試比的就是它：同樣的影格，不同版本的 Decision 差多少。
    """

    t: float
    i: int                      #: 影格索引，附加檔對齊用
    size: float | None
    source: str | None
    direct: bool
    geom: float | None          #: 幾何說該去哪
    want: float | None          #: 補完延遲之後
    sent: bool                  #: 這一幀有沒有真的下指令
    pos: float | None           #: 鏡頭在哪（模擬或相機回報）
    why: str | None             #: 沒動的話，為什麼


def step(frame, obs, subject: Subject, model, predictor, driver,
         deadband=DEADBAND):
    """一幀。回傳 Decision。"""
    t = frame.t
    subject.update(t, obs)

    d = Decision(t=t, i=frame.i, size=subject.size_px, source=subject.source,
                 direct=subject.direct, geom=None, want=None, sent=False,
                 pos=driver.position_at(t), why=None)

    if not subject.visible:
        # **什麼都不做。** 空檔中位 220 ms，而任何反應都比它長。
        d.why = "看不到"
        return d
    if not subject.trusted:
        # 框還在（對焦點跟得住），但尺寸是假的 —— 轉太多、或被畫面邊緣切掉。
        # 實測貼邊那一幀量到 293 px，而前一幀還是 362（小了 19%）。
        d.why = "尺寸不可信"
        return d

    geom = model.position(subject.size_px)
    if geom is None:
        d.why = "還沒有鏡頭曲線"
        return d
    if model.at_end_of_travel(geom):
        # 幾何指到行程盡頭，通常是尺度錯了而不是主體貼在鏡頭上。照做的話
        # 畫面會整個糊掉，而且下一次校正也會在錯的地方做。
        d.geom, d.why = geom, "幾何指到行程盡頭"
        return d

    d.geom = geom
    want = predictor.predict(t, subject.size_px, model)
    d.want = want
    if want is None:
        d.why = "預測不出來"
        return d
    if abs(want - d.pos) <= deadband:
        d.why = "死區內"
        return d
    driver.go(t, want)
    d.sent = True
    return d


def run(frames, observe, driver, model, *, coords="distance",
        deadband=DEADBAND, on_decide=None, until=None, subject=None):
    """跑到影格用完（重放）或 `until(t)` 為真（實時）。

    `observe(frame) -> dict`：實時是跑偵測器，重放是讀附加檔。**同一個迴圈。**
    """
    subject = subject or Subject()
    predictor = predict_mod.Predictor(coords=coords)
    n = 0
    for frame in frames:
        if frame is None:                 # 實時：還沒有新影格
            if until is not None and until(None):
                break
            continue
        d = step(frame, observe(frame), subject, model, predictor, driver,
                 deadband)
        n += 1
        if on_decide is not None:
            on_decide(d)
        if until is not None and until(frame.t):
            break
    return n


def decide_writer(side):
    """把 Decision 寫進附加檔。`side` 是 record.Side。"""
    def go(d):
        row = asdict(d)
        i = row.pop("i")
        for k in ("size", "geom", "want", "pos"):
            if row[k] is not None:
                row[k] = round(row[k], 1)
        row["t"] = round(row["t"], 4)
        side.put(i, **row)
    return go
