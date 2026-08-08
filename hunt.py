"""點對焦：先在原地小幅掃一次，不行才掃全程。**全程不停下來量。**

    .venv/bin/python hunt.py              對畫面正中央
    .venv/bin/python hunt.py --keep       糊了就重對，Ctrl-C 結束
    .venv/bin/python hunt.py --at 0.3,0.6 對別的點（畫面比例，左上 0,0）
    .venv/bin/python hunt.py --box 0.12   量測框大小
    .venv/bin/python hunt.py --fake       假相機（有真值，不用接相機）

## 為什麼不停下來量

停下來量一個位置要付：起動死時間 60 ms + 影像延遲 140 ms + 餘裕 ≈ 0.33 秒。
掃過去的話那個延遲只付一次，中間每一幀都是免費的樣本。實測細調停四次要
1.3 秒只換到 4 個樣本，掃過去 0.9 秒拿 25 個。

## 兩段掃描，速度各有各的道理

    粗掃 12000 單位/秒   只要把峰框到 ±500，取樣間距 430 就夠
    精掃  2800           要 5 個樣本跨過半高全寬 500 ⇒ 間距 100 ⇒ 28fps × 100

**精掃的上限是幀率給的，不是延遲給的。** 相機只給 28 fps，掃太快就沒有足夠
的樣本描出峰的形狀。這一點搞錯過很久，一直在砍延遲而不是砍取樣。

## 先在原地小幅確認

重新對焦通常離上次不遠，而粗掃在那種情況幾乎全是白跑：實測起點離峰只有
130 單位時，**兩個方向都被判成「走錯邊」**（從峰旁邊出發，清晰度升不到
`RISE` 倍，`climbed` 永遠不成立），掃了七千多單位才靠精掃找回來。

實測：近焦 1.6 秒、達到峰值銳利度的 99%；完全失焦要掃全程時 5.9 秒。

## 它會怎麼失敗

量測框落在無紋理的表面、框裡有兩個距離的東西、主體在對焦過程中移動。
前兩者會讓 `_verdict` 判「對比不夠」或「峰貼在掃描邊緣」而說出原因，
不會硬給一個數字。
"""
from __future__ import annotations

import argparse
import sys
import time

import numpy as np

from focus.estimate import Defocus
from focus.sharpness import DEFAULT, gray, measure

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "峰擬合": (2, "半高交叉的中點，退回三點對數拋物線；v1 是拋物線頂點"),
    "位置映射": (1, "MAP_LAG_TABLE 八個實測點內插，掃描中把影格掛回位置"),
    "掃描（研究）": (1, "近掃→粗掃→精掃，窗口段內固定，兩趟分別擬峰"),
}

#: 移動之後等多久才拍（秒）。起動死時間 + 行程 + 影像延遲。
DEAD_S, SPEED = 0.060, 22000.0
#: 連續這麼多幀回報同一個位置就算停穩。28 fps 下是 0.18 秒。
STILL_N = 5

#: 影像延遲（秒）——影格看到的是多久以前的鏡頭。
#:
#: **直接量，不要從掃描反推。** 送一個 2500 單位的跳躍，看畫面什麼時候變：
#:
#:     8ms/0.0122  54ms/0.0121  125ms/0.0121  164ms/0.0110  201ms/0.0018
#:
#: 起動死時間約 60 ms，畫面在 164–201 ms 開始變 ⇒ 影像延遲 **100–140 ms**。
#:
#: 從雙向掃描反推會得到 0.24/0.32/0.40（掃描速度 3000/6000/12000）。那三個
#: 數字不是三個延遲 —— 真延遲一直是 0.14，多出來的是**指令領先鏡頭多少**，
#: 掃越快領先越多，除以速度就偽裝成延遲。見 `bracket()` 的說明。
LAG_S = 0.14

#: **掃描中**把一幀掛到位置上要用的延遲。和上面那個不是同一件事。
#:
#: 相機在鏡頭行進中回報的是**指令位置**（見 `bracket()`），而指令領先鏡頭。
#: 所以掃描的映射要扣的是「影像延遲 + 指令領先」，實測（雙向掃描讓兩趟重合）：
#:
#:     3000 單位/秒 → 0.24 秒      6000 → 0.32      12000 → 0.40
#:
#: 踩過：把這個也改成 0.14，於是每一趟的位置都偏 1080 單位、兩趟方向相反，
#: 峰被抹寬到 1900–2700（真值 700–800）。中心只在兩趟樣本剛好平衡時才對，
#: 一加上提早掉頭就失衡 —— 連跑三次 9879 / 9508 / 9690，散布 371 單位。
#:
#: **等停穩用 0.14，掃描映射用 `map_lag(速度)`。混用會壞，而且壞法不一樣。**

#: 映射延遲對掃描速度，實測（雙向掃描讓兩趟重合，每點的兩趟差 0–18 單位）。
#:
#:     截距 0.202 秒 = 影像延遲 0.14 + 起動死時間 0.06，兩個都是獨立量到的。
#:
#: 用內插不用直線擬合 —— 直線的最大殘差換算成位置是 300 單位。
MAP_LAG_TABLE = ((1000, 0.205), (1500, 0.220), (2200, 0.225), (3200, 0.250),
                 (4500, 0.280), (6000, 0.335), (8500, 0.345), (12000, 0.365))
#: 精細掃描的速度。**上限是幀率給的**：峰的半高全寬約 500 單位，要五個樣本
#: 跨過去就得 100 單位一個。
#:
#: 踩過：用閒置時的 28 fps 去算，得到 2800。但**相機只要鏡頭在動就掉到
#: 19–22 fps**，而且跟掃描快慢幾乎無關（是「移動」本身的固定代價）：
#:
#:     停著 28.1   1000→18.8   2000→19.2   3500→19.9   8500→22.0
#:
#: 所以 2800 的實際間距是 140 單位，不是 100。2000 才給到 104 ——
#: **但改成 2000 實測反而變差**（staged 近焦 1.6 秒 → 2.0 秒，而且開始掉進
#: 全程掃）。多花的時間沒有換到精度，先留 2800，等 bench 能穩定重現再調。
FINE_RATE = 2800.0
#: 精細掃描掃峰的兩側各多遠（**上限**，過了峰會提早折返）。
FINE_HALF = 700.0
#: 精掃中掉到這一趟最高點的這個比例以下就折返。
FINE_TURN_FRAC = 0.50
#: 要連續這麼多幀。
FINE_TURN_RUN = 3
#: 掃描範圍兩側的銳利度要掉到峰的這個比例以下，才算「峰真的在範圍裡面」。
EDGE_FRAC = 0.60
#: 近掃找到的峰離窗口中心超過這麼多，就以它為中心重掃一次。
RECENTRE = 150.0
#: 近掃時，最高/最低低於這個就是「一片平」，峰不在範圍裡，別掃完。
FLAT_RATIO = 1.5
#: 來回最多幾趟。
MAX_PASSES = 5
#: 折返點比慢速區再多走這麼多，確保慢速區被完整掃過。
TURN_MARGIN = 250.0

#: 爬山法用的速度，一輪一個，由快到慢。每一輪的時間都是 2×延遲 ≈ 0.7 秒，
#: 與速度無關，所以多一輪只花 0.7 秒卻把誤差對半砍。
CLIMB_RATES = (8500.0, 3500.0, 1400.0, 600.0)
#: 掉到這一輪看過的最高點的這個比例以下就掉頭。
#:
#: **不是越低越可靠，是越低越慢。** 每一輪的來回距離是
#: `2 × (掉到門檻的距離 + 速度×0.35)`，而前面那一項不隨速度縮小：
#:
#:     0.55 → 離峰 330 單位   0.90 → 離峰 100
#:
#: 用 0.55 時 600 單位/秒那一輪要走 1.8 秒，四輪加起來 7–9 秒還不準。
TURN_FRAC = 0.85
#: 要連續這麼多幀 —— 一幀的雜訊不算。
TURN_RUN = 3
#: 連續兩輪的中點差小於這麼多就收斂。
CLIMB_SETTLE = 60.0

#: ── 對焦員模式 ─────────────────────────────────────────────────────────
#: 還沒找到峰時的速度、找到之後的上限、爬到峰上時的速度。
#: **上限是取樣密度，不是馬達。** 峰寬約 375，20 fps 下 2000 單位/秒是
#: 每 100 單位一個樣本；8500 是每 430 單位一個 —— 峰會整個從樣本之間漏掉。
#: 掃描家族可以用 8500 是因為它**事後取整趟的最大值**，碰到一點點就夠；
#: 爬山家族必須**當場察覺**峰，漏掉就永遠不會折返。
PULL_FAST, PULL_MID, PULL_SLOW = 2000.0, 1200.0, 400.0
#: 速度 = 慢 + (快−慢) × (1 − 現在/峰值)^次方。次方越大，峰附近越慢。
PULL_POWER = 2.0
#: 加速度上限（單位/秒²）。決定反向要多久才轉得過來：2000 單位/秒的速度
#: 在 30000 之下要 0.067 秒。太小會轉不過來，太大就退化成瞬間翻向。
PULL_ACCEL = 30000.0
#: 最近一次的上升量掉到這一趟最大上升量的這個比例以下，才算「上升趨緩」，
#: 才准外插頂點。見 puller 裡的說明。
PULL_FLATTEN = 0.30
#: 這一趟要比它的第一個樣本高這麼多倍，才算「真的爬升過」。
PULL_RISE = 1.6
#: 掉到**這一趟自己的最高點**的這個比例以下就掉頭。
PULL_TURN = 0.70
#: 連續兩個**中點**差在這以內就收斂。見 puller 裡的說明。
PULL_CLOSE = 120.0
#: 最多跑這麼久。
PULL_MAX_S = 9.0
#: 找到的峰要高過這段路上銳利度中位數這麼多倍，才算真的找到東西。
PULL_MIN_SPAN = 4.0

#: ── 山路（zigzag）────────────────────────────────────────────────────
#: 一輪要幾個樣本才擬得出峰。
#:
#: **少拿樣本不會比較快。** 實測 12 → 8（鏡頭轉速提高 50%）：近焦從 2.9 秒
#: 變成 7.3 秒，因為每輪的估計變粗，2 輪變成 5–6 輪。轉得快 ≠ 對得快。
ZIG_ROUND_N = 12
#: 一輪掃多久（秒）。相機在移動中給 ~20 fps，所以這就決定了樣本數。
ZIG_ROUND_S = 0.6
#: 速度的上下限。
ZIG_MIN_RATE, ZIG_MAX_RATE = 400.0, 12000.0
#: 有起點時，第一輪只看起點附近這麼寬的一半。沒有峰的話會自己放大到全行程。
ZIG_FIRST_HALF = 1400.0
#: 下一輪的半寬 = 這一輪的解析度 × 這個倍數。**留餘裕，不然峰會掉到範圍外。**
ZIG_KEEP = 3.0
#: 連續兩輪的估計差在這以內就停。**不看範圍**，見 zigzag 裡的說明。
ZIG_SETTLE = 40.0
#: 量到峰寬之後，下一輪的半寬取它的幾倍。
ZIG_WIDTH_K = 2.0
#: 最多幾輪。
ZIG_ROUNDS = 6

#: ── snap（兩點反解）──────────────────────────────────────────────────
#: 兩個探測點相隔多遠，以半高全寬的倍數計。太近比值被雜訊吃掉，太遠會
#: 掉出可反解的區間（見 focus/estimate.py）。
SNAP_STEP_K = 1.0
#: 解出來的峰離目前位置這麼近就收工。
SNAP_DONE = 60.0

#: ── stages（照相機的軌跡）────────────────────────────────────────────
#: 衝刺速度。
#:
#: **不能超過延遲對照表量過的範圍。** 相機自己跑 13335，但我們的位置換算
#: 要靠 `MAP_LAG_TABLE`，而它只量到 12000 —— 跑 13000 時 `np.interp` 把
#: 延遲夾在 0.365，補不夠的部分直接變成位置誤差。
#:
#: 實測 13000 時衝刺定位偏 900–1700 單位，**而且正負跟著掃描方向走**
#: （往上掃偏高、往下掃偏低），那是補不夠的指紋。折返窗口只有 ±700，
#: 真峰因此常常不在窗口裡，三次全錯。
ST_FAST = 8500.0
#: 折返時降速幾倍。相機實測 13335 → 3000 左右。
ST_SLOWDOWN = 4.0
#: 掉到這一段最高點的這個比例以下就算過峰。
ST_TURN_FRAC = 0.50
#: 要真的升上來過（相對於這一段的第一個樣本）才算數。
ST_RISE = 2.0
#: 一段最多跑這麼久。
ST_LEG_MAX_S = 2.5
#: 折返段掃峰的兩側各多遠。**要蓋得住衝刺定位的誤差。**
ST_MEASURE_HALF = 1000.0
#: 折返段的速度 —— 由取樣密度決定：峰寬 375，五個樣本跨過去 = 75 單位一格，
#: 而鏡頭移動時只有 20 fps ⇒ 1500。
ST_MEASURE_RATE = 1500.0
#: 一輪之內對比低於這個就當作「這一段沒有峰」。
ZIG_MIN_CONTRAST = 2.0

#: 粗掃的速度（單位/秒）。
#:
#: **上限是取樣密度，不是馬達。** 峰的半高全寬約 500 單位，而 28 fps 下
#: 取樣間距 = 速度/28。12000 的間距是 430 —— 半高以上只剩一個樣本，粗掃
#: 就退化成「回報最高的那一格」，實測整體偏 830 單位、害精掃的窗口整個
#: 錯過真峰。8500 的間距 300，半高以上有兩三個，擬得出峰。
#:
#: 雙向快掃，和可信的分段掃描（兩趟差 2 單位）對照：
#:
#:     速度     解出的延遲   兩趟差    峰      誤差    秒
#:     12000      0.40 秒      79     9630     +609   2.5
#:      6000      0.32          4     8903     −118   4.6
#:      3000      0.24         29     9043      +22   7.4
#:
#: 解出來的「延遲」隨速度變大 —— 那多出來的一截不是影像延遲，是馬達跟不上
#: 指令。12000 時它已經大到把整個估計帶偏 609 單位（4 個景深）。
BRACKET_RATE = 8500.0
#: 爬上去之後掉到最高點的這個比例以下就算「過了峰」。
STOP_FRAC = 0.30
#: 要連續這麼多幀都掉下去才收手 —— 一幀的雜訊不算。
STOP_RUN = 4
#: **還沒爬過**就掉到起點的這個比例以下 → 走錯方向了，立刻掉頭。
#:
#: 真的相機看到清晰度從第一幀就在掉就馬上反向。舊寫法規定「必須先爬上去
#: 才准收手」，所以錯的方向一定走到底 —— 實測一趟白走 4612 單位、1.3 秒。
WRONG_FRAC = 0.45
WRONG_RUN = 4
#: 比起點高這麼多才算「真的爬上去了」。
RISE = 2.0


def settle_s(distance):
    return DEAD_S + abs(distance) / SPEED + LAG_S + 0.05


def map_lag(rate):
    """這個掃描速度下，一幀該往回推多久。見 `MAP_LAG_TABLE`。"""
    r = np.array([x[0] for x in MAP_LAG_TABLE], float)
    v = np.array([x[1] for x in MAP_LAG_TABLE], float)
    return float(np.interp(abs(rate), r, v))


def _leg(frames, driver, box, a, b, *, rate, op=None):
    """從 a 掃到 b 一趟，不停。回傳 [(位置, 銳利度), ...]。

    山路（`zigzag`）的基本動作。和 `fine_pass` 的差別是**只掃一趟**：
    來回的抵銷交給輪與輪之間的方向交替去做，不必在同一輪內來回。
    """
    op = op or DEFAULT
    it = iter(frames)
    lag = map_lag(rate)
    hist, obs = [], []

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    here = driver.position_at(time.time())
    gap = abs((here if here is not None else a) - a)
    # **已經在起點上就不用等停穩。** 那個等待是在等影像追上剛才的移動；
    # 沒移動就沒有東西要追。方向交替之後每一輪都從上一輪結束的地方開始，
    # 所以這個 0.25 秒每輪都省得下來。
    if gap > 30.0:
        driver.go(time.time(), a)
        t0 = time.time()
        while time.time() - t0 < settle_s(gap):
            note(next(it, None))
    dur = max(abs(b - a) / rate, 1e-3)
    t0, sent = time.time(), 0.0
    while True:
        u = (time.time() - t0) / dur
        if u >= 1.0:
            break
        if time.time() - sent >= 1.0 / 20.0:
            sent = time.time()
            driver.drive(sent, a + (b - a) * u)
        f = next(it, None)
        note(f)
        if f is None or f.jpeg is None:
            continue
        g = gray(f.jpeg, box)
        if g is not None:
            obs.append((f.t - lag, op(*g)))
    # **折返不要停。**
    #
    # 掃完之後還有 `lag` 秒的影格在路上（它們拍的是剛走過的最後一段）。
    # 舊做法是停在終點等它們到 —— 使用者在旁邊看得到那個停頓，而且每一輪
    # 都停一次。
    #
    # 但每一幀掛到哪個位置是靠指令歷史內插的，**鏡頭在不在動都算得出來**。
    # 所以直接往回走，邊走邊收。順便讓鏡頭往範圍中心靠，下一輪要重新定位
    # 的距離也短了。就像山路，車過髮夾彎不會停下來。
    back = (a + b) / 2.0
    t0, sent, cur = time.time(), 0.0, b
    while time.time() - t0 < lag + 0.05:
        now = time.time()
        step = (back - b) / max(lag, 1e-3) * (now - t0)
        cur = b + step
        if now - sent >= 1.0 / 20.0:
            sent = now
            driver.drive(sent, cur)
        f = next(it, None)
        note(f)
        if f is not None and f.jpeg is not None:
            g = gray(f.jpeg, box)
            if g is not None:
                obs.append((f.t - lag, op(*g)))
    driver.go(time.time(), cur)
    if len(hist) < 4 or not obs:
        return []
    h = sorted(hist)
    ht = np.array([x[0] for x in h])
    hp = np.array([x[1] for x in h])
    return [(float(np.interp(t, ht, hp)), v) for t, v in obs]


def fine_pass(frames, driver, box, centre, *, rate=FINE_RATE, half=FINE_HALF,
              op=None, lo=None, hi=None, bail_flat=False):
    """慢慢掃過峰一次，**不停**。回傳 [(位置, 銳利度), ...]。

    取代「停下來量三四個點」的細調。每停一次要付起動死時間 60 ms + 影像延遲
    140 ms + 等待餘裕，四次就是 1.3 秒；掃過去只付一次延遲，而且拿到的樣本
    多四倍。

    速度不是隨便挑的：峰的半高全寬約 500 單位，要五個樣本跨過去就是 100 單位
    一個，而相機只給 28 fps ⇒ 2800 單位/秒。**再快就看不清楚峰，再慢只是浪費
    時間。**
    """
    op = op or DEFAULT
    a, b = centre - half, centre + half
    if lo is not None:
        a, b = max(a, lo), min(b, hi if hi is not None else b)
    if abs(b - a) < 100:
        return []
    # 從離現在較近的那端開始，省一次長距離移動
    #
    # **試過從 here 直接開掃（here→a→b），省掉那趟定位的 0.5 秒 —— 退回來了。**
    # 那樣做 [here, b] 那一段只被單一方向掃過，映射誤差在那裡沒有東西可以
    # 抵銷。實測散布從 52 單位爆到 400，而且常常判成「峰可能在範圍外」而
    # 掉進掃全程的慢路徑。**兩趟必須覆蓋同一段範圍，這不能省。**
    here = driver.position_at(time.time())
    if here is not None and abs(here - b) < abs(here - a):
        a, b = b, a
    lag = map_lag(rate)
    it = iter(frames)
    hist, obs = [], []

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    flat = False
    driver.go(time.time(), a)
    t0 = time.time()
    while time.time() - t0 < settle_s((here if here is not None else a) - a):
        note(next(it, None))
    # **來回各一趟。** 單向掃描的映射誤差會直接變成偏差：實測單向精掃把
    # 粗掃的 −47 單位改成 −126。來回的誤差方向相反，合在一起擬就抵銷。
    for n_leg, (x, y) in enumerate(((a, b), (b, a))):
        # 鏡頭原本就在範圍外時 here 會被夾到端點上，第一趟長度變零。
        # 那一趟本來就沒事做，跳過；不跳的話是 ZeroDivisionError。
        if abs(y - x) < 50.0:
            continue
        dur = abs(y - x) / rate
        t0, sent = time.time(), 0.0
        best, run, seen = 0.0, 0, []
        while True:
            u = (time.time() - t0) / dur
            if u >= 1.0:
                break
            if time.time() - sent >= 1.0 / 20.0:
                sent = time.time()
                driver.drive(sent, x + (y - x) * u)
            f = next(it, None)
            note(f)
            if f is None or f.jpeg is None:
                continue
            g = gray(f.jpeg, box)
            if g is None:
                continue
            obs.append((f.t - lag, op(*g), n_leg))
            # **試過「過了峰就折返」—— 退回來了。**
            #
            # 想法沒錯（窗口 ±700 而峰在中間，掃滿等於多走 350 去看已知會
            # 糊的地方），但它和 `_verdict` 的判準直接衝突：那個判準問的是
            # 「兩側有沒有掉下去」，而提早折返正好把兩側切掉。實測 staged
            # 近焦從穩定的 1.6 秒變成 2.0 秒、而且開始掉進 6 秒的全程掃。
            #
            # 要救的話得同時改判準（例如改成看擬合殘差而不是看邊緣），
            # 兩個一起改才有意義。
            # **一片平就別掃完。**
            #
            # 峰有 500 單位寬，而一趟是 1400 —— 掃到七成還完全平坦的話，
            # 峰不可能躲在剩下的三成裡（真要在那，這裡早就看到爬升了）。
            # 完全失焦時這一趟本來就是白跑的，實測省 0.9 秒。
            if (bail_flat and n_leg == 0 and u > 0.7 and len(obs) >= 8):
                vv = [x[1] for x in obs]
                if max(vv) < min(vv) * FLAT_RATIO:
                    flat = True
                    break
        if flat:
            break
    driver.go(time.time(), float(np.interp(min(u, 1.0), [0, 1], [x, y]))
              if not flat else a)
    t0 = time.time()
    while time.time() - t0 < (0.0 if flat else lag + 0.05):
        f = next(it, None)
        note(f)
        if f is not None and f.jpeg is not None:
            g = gray(f.jpeg, box)
            if g is not None:
                obs.append((f.t - lag, op(*g), 1))
    if len(hist) < 4 or not obs:
        return []
    h = sorted(hist)
    ht = np.array([x[0] for x in h])
    hp = np.array([x[1] for x in h])
    return [(float(np.interp(t, ht, hp)), v, leg) for t, v, leg in obs]


def _pass(frames, driver, box, a, b, *, slow_at=None, slow_half=FINE_HALF,
          op=None, tail=True):
    """從 a 掃到 b，**中途不停**。`slow_at` 附近用慢速，其他地方用快速。

    回傳 [(位置, 銳利度, 這一趟的編號佔位)]，編號由呼叫端填。

    ## 減速要照位置排，不能照訊號

    畫面比鏡頭慢 0.14 秒，而回報的位置又是指令位置（領先鏡頭），合起來
    在 8500 單位/秒下是 3000 單位。**等訊號說「變清楚了」再減速，早就衝過
    去了。** 但加速可以照訊號 —— 晚了無所謂，反正那一段本來就沒東西。

    所以節奏是：不知道峰在哪就一路快，知道之後下一趟**預先**在那個位置
    附近排一段慢的。

    ## 每一幀掛到哪個位置

    用當下的速度查 `map_lag()`，往回內插指令位置的歷史。速度是我們自己
    排的，所以查得到；而慢速那一段的延遲距離只有 670 單位（快速那段是
    3000），**精度自動集中在峰附近** —— 那正是我們要的地方。
    """
    op = op or DEFAULT
    it = iter(frames)
    hist, obs = [], []
    sgn = 1.0 if b > a else -1.0

    def rate_at(pos):
        if slow_at is None:
            return BRACKET_RATE
        return FINE_RATE if abs(pos - slow_at) <= slow_half else BRACKET_RATE

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    pos = float(a)
    t_last = time.time()
    sent = 0.0
    while (pos - b) * sgn < 0:
        now = time.time()
        v = rate_at(pos)
        pos += sgn * v * (now - t_last)
        t_last = now
        pos = float(np.clip(pos, min(a, b), max(a, b)))
        if now - sent >= 1.0 / 20.0:
            sent = now
            driver.drive(sent, pos)
        f = next(it, None)
        note(f)
        if f is None or f.jpeg is None:
            continue
        g = gray(f.jpeg, box)
        if g is not None:
            obs.append((f.t - map_lag(v), op(*g)))
    driver.go(time.time(), pos)
    if tail:
        t0 = time.time()
        while time.time() - t0 < map_lag(rate_at(pos)) + 0.05:
            f = next(it, None)
            note(f)
            if f is not None and f.jpeg is not None:
                g = gray(f.jpeg, box)
                if g is not None:
                    obs.append((f.t - map_lag(rate_at(pos)), op(*g)))
    if len(hist) < 4 or not obs:
        return [], pos
    h = sorted(hist)
    ht = np.array([x[0] for x in h])
    hp = np.array([x[1] for x in h])
    return [(float(np.interp(t, ht, hp)), v) for t, v in obs], pos


def chase(frames, driver, box, lo, hi, *, start=None, op=None, log=print):
    """**不是預設。** 要用 `--chase`。實測比分階段的 `hunt()` 差，見下面。

    來回掃，每一趟在目前最好的猜測附近放慢。回傳 (峰位, 樣本數, 說明)。

    ## 實測結果：想法對，這個實作不行

        分階段 hunt()   近焦 1.6 秒  誤差 0 / −94 / −47
        合併  chase()   近焦 1.7–4.3 秒  誤差 −2135 / −342 / −15

    失敗的機制：猜測會在趟與趟之間跳動，於是這一趟的慢速區壓在上一趟的猜測
    上，而峰已經不在那裡了；接著兩個方向的配對就不再覆蓋同一段，映射誤差
    沒有東西可以抵銷。再加上「一片平」會觸發整段重找，有時就鎖到別的東西上。

    分階段之所以穩，是因為粗掃和精掃的職責是分開的：粗掃只負責框住、精掃
    只負責在**固定的**窗口裡來回一次。合併之後那個「固定」沒了。

    要救的話方向是：慢速區一旦排定就**不准在收斂前移動**，讓兩趟一定覆蓋
    同一段。還沒試。

    取代「近掃 → 粗掃 → 精掃」三個各自獨立的階段。每個階段都要付一次
    「開到起點 + 等停穩 + 收延遲尾巴」約 1 秒，付三次就是 3 秒 —— 而這三段
    做的其實是同一件事，只是速度和範圍不同。合併之後每一趟都從上一趟結束
    的地方直接開始，一次都不用重新定位。

    ## 折返點要照猜測排，不是掃到行程盡頭

    踩過：讓每一趟都走到行程端點，近焦時第一趟就白走四千單位、第二趟一萬一，
    3.1 秒還比分階段的 1.6 秒差，誤差也大三倍（慢速區停在舊猜測上，而峰已經
    移動了）。**有猜測就只掃猜測附近；沒有猜測（一片平）才掃到底找。**
    """
    op = op or DEFAULT
    used = 0
    guess = start if start is not None else driver.position_at(time.time())
    pos = guess
    legs = []
    searching = False
    for n in range(MAX_PASSES):
        sgn = 1.0 if n % 2 == 0 else -1.0
        if searching:                       # 不知道在哪 —— 掃到底
            target = hi if sgn > 0 else lo
        else:
            target = guess + sgn * (FINE_HALF + TURN_MARGIN)
        target = float(np.clip(target, lo, hi))
        if abs(target - pos) < 100:
            sgn = -sgn
            target = float(np.clip(guess + sgn * (FINE_HALF + TURN_MARGIN),
                                   lo, hi))
        got, pos = _pass(frames, driver, box, pos, target,
                         slow_at=None if searching else guess, op=op)
        used += len(got)
        if not got:
            continue
        legs.append(got)
        v = np.array([x[1] for x in got])
        flat = v.max() < v.min() * FLAT_RATIO
        pk = peak_of(got)[0]
        log(f"  第 {n+1} 趟 →{target:.0f}  {len(got)} 樣本  "
            + ("一片平" if flat else f"最好 {pk:.0f}")
            + ("（找）" if searching else f"（慢速區 {guess:.0f}±{FINE_HALF:.0f}）"))
        if flat:
            searching, legs = True, []      # 這附近沒有東西，重新找
            continue
        searching = False
        guess = float(np.clip(pk, lo, hi))
        if len(legs) >= 2:
            tagged = [(p, val, i % 2) for i, leg in enumerate(legs)
                      for p, val in leg if abs(p - guess) <= FINE_HALF]
            peak, fell, why = _verdict(tagged, FINE_HALF)
            if peak is not None and why is None:
                ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
                return peak, used, f"{n+1} 趟" + ("" if ok else "（沒走到）")
            if peak is not None:
                guess = float(np.clip(peak, lo, hi))
            legs = legs[-1:]                # 猜測動了，舊的那趟不再對稱
    if legs:
        peak = peak_of([x for leg in legs for x in leg])[0]
        ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
        return peak, used, f"跑滿 {MAX_PASSES} 趟" + ("" if ok else "（沒走到）")
    return None, used, "找不到峰"



#: ── 平台停止（DESIGN 第七節的 b 模式）──────────────────────────────────
#: 移動速度。離線模擬（`simulate.py stop`）說 ≤800 單位/秒 時 98–100% 停在
#: 平台內，1600 崩掉 —— 20 fps 下每個樣本走 80 單位，而平台只有 ±123。
PLATEAU_RATE = 800.0
#: 連續這麼多個樣本的總升幅低於門檻，就算「不再變好」。
PLATEAU_RUN, PLATEAU_FRAC = 3, 0.02
#: 要比這一趟的第一個樣本高這麼多倍，才准停。
#:
#: **沒有這道守衛，規則在起點就觸發** —— 離峰很遠的地方曲線也是平的。
#: 模擬獨立撞到一次，而 `PULL_RISE` 早就記著同一件事。
PLATEAU_RISE = 1.5
#: 走了這麼多還沒爬升過，就掉頭。**產品裡不需要**（幾何給方向），
#: 這只是為了讓 bench 能在沒有幾何的靜物上測。
PLATEAU_GIVEUP = 2500.0



def _walk_stream(frames, driver, box, a, b, *, rate, op=None):
    """從 a 走向 b，**邊走邊吐 (位置, 銳利度)**，呼叫端可以隨時 break 停下來。

    和 `_leg` 的差別只有一個：`_leg` 走完整趟才回傳，所以停止規則沒辦法在
    半路生效。這裡用 generator，break 出去就停在當下。

    **位置一樣是從指令歷史內插的**（扣掉 `map_lag(rate)`），所以和 `_leg`
    的映射完全一致 —— 見〈相機在鏡頭行進中回報的是指令位置〉。
    """
    op = op or DEFAULT
    it = iter(frames)
    lag = map_lag(rate)
    hist = []

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    here = driver.position_at(time.time())
    gap = abs((here if here is not None else a) - a)
    if gap > 30.0:
        driver.go(time.time(), a)
        t0 = time.time()
        while time.time() - t0 < settle_s(gap):
            note(next(it, None))
    dur = max(abs(b - a) / rate, 1e-3)
    t0, sent = time.time(), 0.0
    while True:
        u = (time.time() - t0) / dur
        if u >= 1.0:
            return
        if time.time() - sent >= 1.0 / 20.0:
            sent = time.time()
            driver.drive(sent, a + (b - a) * u)
        f = next(it, None)
        note(f)
        if f is None or f.jpeg is None:
            continue
        g = gray(f.jpeg, box)
        if g is None:
            continue
        # 影格看到的是 lag 秒前的鏡頭；用指令歷史把它掛回當時的位置
        when = f.t - lag
        pos = np.interp(when, [h[0] for h in hist], [h[1] for h in hist]) \
            if len(hist) >= 2 else None
        if pos is not None:
            yield float(pos), op(*g)


def plateau(frames, driver, box, lo, hi, *, start=None, op=None, log=print,
            fit_after=True, rate=PLATEAU_RATE):
    """走向峰，問「不再變好了嗎」就停。**不折返。**

    DESIGN 第七節的 b 模式。和量過而失敗的爬山（`climb` / `puller`）差在問法：

        爬山   問「變糟了嗎」→ 必須先開過頭 → 一定會折返 → 那是抽風
        這裡   問「不再變好了嗎」→ 可以在平台裡就停

    停在平台裡就夠了：離峰 ±123 單位銳利度只掉 10%，而十分之一個景深看不出來。

    ## 移動本身就是取樣

    沿路每一幀都在量，所以停下來的時候手上已經有一整條曲線 —— `fit_after=True`
    就再擬一次峰、做一次修正。**那條掃描是免費的，它就是本來就要做的移動。**

    ## 方向

    產品裡由幾何免費給（主體變大就是走近）。這裡沒有幾何，所以走 `PLATEAU_GIVEUP`
    還沒爬升過就掉頭一次 —— **那一次折返是 bench 的成本，不是方法的**。
    """
    op = op or DEFAULT
    here = start if start is not None else driver.position_at(time.time())
    pts, hist = [], []
    t_start = time.time()

    for leg in range(2):
        target = hi if (leg == 0) == (here < (lo + hi) / 2) else lo
        first = None
        moved = 0.0
        for pos, val in _walk_stream(frames, driver, box, here, target,
                                     rate=rate, op=op):
            pts.append((pos, val))
            hist.append(val)
            if first is None:
                first = val
            moved = abs(pos - here)
            climbed = first > 0 and max(hist) / first >= PLATEAU_RISE
            if climbed and len(hist) > PLATEAU_RUN:
                base = hist[-PLATEAU_RUN - 1]
                if base > 0 and (hist[-1] - base) / base < PLATEAU_FRAC:
                    # **回報趨緩開始的那一點，不是觸發的那一點。**
                    #
                    # 規則要看 `PLATEAU_RUN` 個樣本才敢說「不再變好」，而那
                    # 幾個樣本期間鏡頭一直在走。假相機實測（真峰已知）沒有這個
                    # 修正時偏 +112 / +87 / −90 / −110 —— 方向一致，量級正好是
                    # `PLATEAU_RUN × 速度 / 幀率` = 3 × 800 / 20 = 120 單位。
                    stop_at = pts[-PLATEAU_RUN - 1][0]
                    log(f"[{time.time()-t_start:4.1f}s] 平台  停在 {stop_at:.0f}"
                        f"（觸發於 {pos:.0f}，回退 {PLATEAU_RUN} 個樣本；"
                        f"{len(pts)} 個樣本）")
                    return _plateau_finish(frames, driver, pts, stop_at,
                                           lo, hi, fit_after, log, t_start)
            if not climbed and moved > PLATEAU_GIVEUP:
                log(f"    走了 {moved:.0f} 還沒爬升 → 掉頭（產品裡幾何會給方向）")
                here = pos
                hist, first = [], None
                break
        else:
            here = target
    return (pts[int(np.argmax([v for _, v in pts]))][0] if pts else None,
            len(pts), "走完整段都沒停")


def _plateau_finish(frames, driver, pts, stop_at, lo, hi, fit_after, log, t0):
    """停下來之後：要不要用沿路收到的樣本再擬一次峰。"""
    if not fit_after:
        arrive(frames, driver, float(np.clip(stop_at, lo, hi)))
        return stop_at, len(pts), "平台停止"
    near = [(p, v) for p, v in pts if abs(p - stop_at) <= FINE_HALF]
    if len(near) < 5:
        arrive(frames, driver, float(np.clip(stop_at, lo, hi)))
        return stop_at, len(pts), "平台停止（樣本不足，沒擬合）"
    peak, width, n = peak_of(near)
    # **修正量要小。** 大的修正表示停錯地方，那不該靠一次跳躍補救。
    if abs(peak - stop_at) > FINE_HALF:
        arrive(frames, driver, float(np.clip(stop_at, lo, hi)))
        return stop_at, len(pts), f"平台停止（擬合差 {abs(peak-stop_at):.0f}，不採信）"
    log(f"[{time.time()-t0:4.1f}s] 擬合  {stop_at:.0f} → {peak:.0f}"
        f"（修正 {peak-stop_at:+.0f}，{len(near)} 點）")
    arrive(frames, driver, float(np.clip(peak, lo, hi)))
    return peak, len(pts), "平台停止+擬合修正"


def plateau_only(frames, driver, box, lo, hi, **kw):
    """純平台停止，不做擬合修正。"""
    kw["fit_after"] = False
    return plateau(frames, driver, box, lo, hi, **kw)


def sample_at(frames, driver, box, target, *, op=None, n=4):
    """移到 `target`，等停穩，量 n 幀取中位數。回傳 (實際位置, 銳利度)。

    停下來量一次的固定成本：起動死時間 60 ms + 行程 + 影像延遲 140 ms +
    餘裕 ≈ 0.3 秒。多取一幀只要 35 ms，**所以 n 不該省** —— 單幀的雜訊會
    直接變成距離誤差，而固定成本已經付了。
    """
    op = op or DEFAULT
    it = iter(frames)
    here = driver.position_at(time.time())
    driver.go(time.time(), target)
    deadline = time.time() + settle_s(
        target - (here if here is not None else target))
    while time.time() < deadline:
        next(it, None)
    vals, poss = [], []
    stop = time.time() + 1.0
    while len(vals) < n and time.time() < stop:
        f = next(it, None)
        if f is None or f.jpeg is None:
            continue
        v = measure(f.jpeg, box, op)
        if v is None:
            continue
        vals.append(v)
        poss.append(f.pos if f.pos is not None else target)
    if not vals:
        return None, None
    return float(np.median(poss)), float(np.median(vals))


def measure_shape(frames, driver, box, peak, *, half=900.0, op=None,
                  log=print):
    """在已知的峰附近掃一趟，把**離焦曲線的形狀**量下來。

    形狀是這顆鏡頭在這個距離的性質，量一次就能一直用 —— 就像人臉那條
    「大小 → 距離」的曲線一樣。而有了形狀，之後每次對焦只要兩個樣本。
    """
    op = op or DEFAULT
    pts = _leg(frames, driver, box, peak - half, peak + half,
               rate=FINE_RATE, op=op)
    if len(pts) < 8:
        return None
    pos = np.array([x[0] for x in pts])
    val = np.array([x[1] for x in pts])
    pk, width, _ = peak_of(pts)
    c = Defocus.from_sweep(pos, val, pk)
    log(f"  量形狀：{len(pts)} 樣本，峰 {pk:.0f}，半高全寬 "
        + (f"{width:.0f}" if width else f"{c.fwhm():.0f}"))
    return c


def snap(frames, driver, box, lo, hi, *, start=None, op=None, log=print,
         curve=None):
    """**兩個樣本 + 已知形狀 → 直接跳到峰。不搜尋。**

    人臉對焦快是因為它不搜尋：臉的大小 → 學好的曲線 → 位置，一次移動就
    結束。點對焦沒有「大小」這個線索，但它有**離焦曲線的形狀**，而形狀
    一樣是量一次就能一直用的東西。

        銳利度 = 場景有多少細節 × 只跟離焦量有關的形狀

    兩點相除，「場景有多少細節」消掉，剩下的比值只跟「峰在兩點之間的哪裡」
    有關 —— 這就是使用者說的「A 比 B 糊，峰就更靠近 B，用比例推」。實測
    三個完全不同的場景，正規化後的形狀在 ±400 單位內只差 0.2%。

    ## 為什麼之前沒用它

    `focus/estimate.py` 早就做好也驗證過（±400 內兩個樣本把峰釘在 ±20），
    但內建的形狀是解析近似，對不上真鏡頭（實測 412 單位掉 12 倍，模型說掉
    2 倍）。**當時轉去用掃描，然後就一直在掃描，忘了回頭把形狀量好。**

    形狀沒給的話這裡會先掃一趟量形狀（一次性成本），之後就都是兩個樣本。
    """
    op = op or DEFAULT
    used = 0
    here = float(start if start is not None
                 else driver.position_at(time.time()))
    if curve is None:
        return None, used, "還沒有形狀 —— 先跑一次 measure_shape"

    step = max(curve.fwhm() * SNAP_STEP_K, 120.0)
    for attempt in (1, 2, 3):
        # **三點，不是兩點。**
        #
        # 兩點的比值在峰的兩側是鏡像的，可反解的區間只有大約
        # `[−1.5×步長, +0.5×步長]`（見 focus/estimate.py）。從峰的上方接近
        # 時 `fit()` 不會說「解不出來」，它會給一個看起來很正常的錯答案 ——
        # 實測從 +600 和 +900 出發分別錯 172 和 1293，而從 −800 出發是 +4。
        #
        # 第三個點只多 0.3 秒，卻讓兩邊都能解（單元測試 13/13 對 12/13）。
        pts = []
        for target in (here - step, here, here + step):
            pp, vv = sample_at(frames, driver, box,
                               float(np.clip(target, lo, hi)), op=op)
            used += 1
            if vv is not None:
                pts.append((pp, vv))
        if len(pts) < 2:
            return None, used, "量不到銳利度"
        peak, why = curve.fit(pts, lo=lo, hi=hi)
        if peak is None:
            log(f"  第 {attempt} 次：{why}")
            step *= 2.0                     # 太糊就跨大一點再試
            continue
        moved = abs(peak - here)
        log(f"  第 {attempt} 次："
            + " ".join(f"{a:.0f}={b:.4f}" for a, b in pts)
            + f" → 峰 {peak:.0f}（移動 {moved:.0f}）")
        if moved <= SNAP_DONE:
            ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
            return peak, used, f"{attempt} 次探測" + ("" if ok else "（沒走到）")
        here = float(np.clip(peak, lo, hi))
    ok = arrive(frames, driver, here)
    return here, used, "探測三次還沒收斂" + ("" if ok else "（沒走到）")


def _sweep_leg(frames, driver, box, a, b, *, rate, op, hist, obs):
    """從 a 掃到 b，樣本附加到 obs、位置歷史附加到 hist。回傳樣本數。"""
    op = op or DEFAULT
    it = iter(frames)
    lag = map_lag(rate)
    n0 = len(obs)

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    here = driver.position_at(time.time())
    gap = abs((here if here is not None else a) - a)
    if gap > 30.0:
        driver.go(time.time(), a)
        t0 = time.time()
        while time.time() - t0 < settle_s(gap):
            note(next(it, None))
    dur = max(abs(b - a) / rate, 1e-3)
    t0, sent = time.time(), 0.0
    while True:
        u = (time.time() - t0) / dur
        if u >= 1.0:
            break
        if time.time() - sent >= 1.0 / 20.0:
            sent = time.time()
            driver.drive(sent, a + (b - a) * u)
        f = next(it, None)
        note(f)
        if f is None or f.jpeg is None:
            continue
        g = gray(f.jpeg, box)
        if g is not None:
            obs.append((f.t - lag, op(*g)))
    # 折返不停：邊往回走邊收剩下的影格（見 _leg 的說明）
    back = (a + b) / 2.0
    t0, sent = time.time(), 0.0
    while time.time() - t0 < lag + 0.05:
        now = time.time()
        cur = b + (back - b) / max(lag, 1e-3) * (now - t0)
        if now - sent >= 1.0 / 20.0:
            sent = now
            driver.drive(sent, cur)
        f = next(it, None)
        note(f)
        if f is not None and f.jpeg is not None:
            g = gray(f.jpeg, box)
            if g is not None:
                obs.append((f.t - lag, op(*g)))
    return len(obs) - n0


def stages(frames, driver, box, lo, hi, *, start=None, op=None, log=print,
           curve=None):
    """照相機自己的軌跡分四段。**導航用對焦員，答案用掃描。**

    錄下 fp 的 AF-S 過程（`camaf`），逐幀是這樣：

        0.00–0.25  不動                反應
        0.25–0.57  小幅試探 ±200        定方向
        0.66–1.09  全速 13335 單位/秒   衝
        1.19       過頭 700 單位
        1.27–1.58  減速折返
        1.66–1.74  一次小修正 → 停
                   共 1.5 秒，落點 98.3%

    關鍵是**它只過頭一次**。`zigzag` 跑 4–6 輪、每輪一次來回，所以慢三倍。

    四段各用各的手法：

        定方向  兩個停下來的樣本，比哪邊清楚
        衝      全速，只要察覺「升上來又掉下去」就好，不需要取樣密度
        折返    降速一次，再過一次峰
        答案    衝和折返收集到的樣本**一起擬合** —— 兩個方向都有，誤差抵銷
    """
    op = op or DEFAULT
    it = iter(frames)
    here = float(start if start is not None
                 else driver.position_at(time.time()))
    used = 0
    hist, obs = [], []

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    # ── 一、往哪邊衝 ─────────────────────────────────────────────────
    #
    # **不用試探。** 衝刺段本來就掃到行程盡頭，所以往哪邊開始都會掃到峰；
    # 從離現在較近的那一端出發，走的距離最短。
    #
    # 踩過：照相機的做法先花兩個停下來的樣本試探方向（0.7 秒）—— 但相機的
    # 衝刺是「往對的方向衝到峰就停」，方向錯了要重來；我們的衝刺是「掃完
    # 整段」，方向只影響從哪頭開始。**照抄別人的步驟而不問它為什麼存在。**
    pos = float(driver.position_at(time.time()))
    sgn = 1.0 if abs(pos - lo) < abs(pos - hi) else -1.0
    if sgn < 0:
        pos = float(np.clip(pos, lo, hi))

    # ── 二、衝（只負責定位，不折返）────────────────────────────────
    #
    # **相機能在 13000 單位/秒折返，我們不能。** 它在感光元件端量，延遲
    # 近乎 0；我們是 0.36 秒 × 13000 = 4700 單位的盲區 —— 等看到峰升起來
    # 早就衝到底了。實測兩段都撞到行程盡頭，全程只拿到 11 個樣本。
    #
    # 所以第一段只求「峰大概在哪」：全速掃過去，取最高的那一格。
    far = hi if sgn > 0 else lo
    rough = _sweep_leg(frames, driver, box, pos, far, rate=ST_FAST, op=op,
                       hist=hist, obs=obs)
    used += rough
    if len(obs) < 5:
        return None, used, "衝刺段沒有樣本"
    h = sorted(hist)
    ht = np.array([x[0] for x in h]); hp = np.array([x[1] for x in h])
    mapped = [(float(np.interp(t, ht, hp)), v) for t, v in obs]
    guess = max(mapped, key=lambda x: x[1])[0]
    log(f"  衝刺 {len(mapped)} 樣本 → 大概在 {guess:.0f}")

    # ── 三、量測 ─────────────────────────────────────────────────────
    if curve is not None:
        # **C：形狀反解。** 知道離焦曲線長什麼樣，三個停下來的樣本就夠反推
        # 峰在哪 —— 不必掃過去。三點而不是兩點，因為兩點的比值在峰的兩側是
        # 鏡像的（見 focus/estimate.py）。
        step = max(curve.fwhm() * 0.6, 120.0)
        pts = []
        for t in (guess - step, guess, guess + step):
            pp, vv = sample_at(frames, driver, box,
                               float(np.clip(t, lo, hi)), op=op, n=4)
            used += 1
            if vv is not None:
                pts.append((pp, vv))
        peak, why = curve.fit(pts, lo=lo, hi=hi) if len(pts) >= 2 else (None, "樣本不足")
        log(f"  反解 {len(pts)} 點（步長 {step:.0f}）→ "
            + (f"峰 {peak:.0f}" if peak else why))
        if peak is not None:
            ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
            return peak, used, "定位→反解" + ("" if ok else "（沒走到）")
        log("    反解失敗，退回掃描量測")

    # 掃描量測：速度由取樣密度決定（峰寬約 375，五個樣本跨過去 = 75 單位
    # 一格，而鏡頭移動時只有 20 fps ⇒ 1500 單位/秒）
    obs.clear()
    lo2 = max(lo, guess - ST_MEASURE_HALF)
    hi2 = min(hi, guess + ST_MEASURE_HALF)
    at = float(driver.position_at(time.time()))
    x, y = (hi2, lo2) if abs(at - hi2) < abs(at - lo2) else (lo2, hi2)
    used += _sweep_leg(frames, driver, box, x, y, rate=ST_MEASURE_RATE,
                       op=op, hist=hist, obs=obs)
    log(f"  折返 {x:.0f}→{y:.0f}（{ST_MEASURE_RATE:.0f} 單位/秒）"
        f"  {len(obs)} 樣本")

    # ── 四、答案 ─────────────────────────────────────────────────────
    if len(hist) < 4 or len(obs) < 6:
        return None, used, "樣本不足"
    h = sorted(hist)
    ht = np.array([x[0] for x in h])
    hp = np.array([x[1] for x in h])
    pts = [(float(np.interp(t, ht, hp)), v) for t, v in obs]
    peak, width, n_top = peak_of(pts)
    log(f"  擬合 {len(pts)} 個樣本 → 峰 {peak:.0f}"
        + (f"（半高全寬 {width:.0f}）" if width else ""))
    ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
    return peak, used, "定方向→衝→折返→擬合" + ("" if ok else "（沒走到）")


def zigzag(frames, driver, box, lo, hi, *, start=None, op=None, log=print):
    """山路：**每一彎都比上一彎短**，範圍和速度一起縮。

    ## 兩個家族的合成

    掃描家族的長處是「收集全部樣本一次擬合」—— 雜訊被 12 個樣本平均掉，
    不會變成一個決定。山路家族的長處是「每一輪都比上一輪短」—— 精度幾何
    收斂，而不是靠一開始就猜對範圍。

    這一支在**每一輪內部**用掃描（一趟掃過去、全部樣本一起擬），在**輪與
    輪之間**用山路（下一輪的範圍由這一輪的結果決定）。

    ## 每一輪都是同樣的時間，與範圍無關

    一輪要 `ROUND_N` 個樣本才擬得出峰，而相機在鏡頭移動時給 19–22 fps，
    所以一輪的時間就是 `ROUND_N ÷ 20 ≈ 0.6 秒` —— **範圍縮小時速度自動
    跟著縮小**，時間不變。於是：

        第一輪  範圍 11128（全行程）  → 峰準到 ±1100
        第二輪  範圍 2200            → 準到 ±220
        第三輪  範圍 450             → 準到 ±45

    三輪 ≈ 1.8 秒加上每輪的延遲尾巴。

    ## 方向交替

    每一輪都從離現在較近的那一端開始，所以方向自然左右交替。兩個方向的
    映射誤差（影像延遲 + 指令領先鏡頭）符號相反，合起來看會互相抵銷。
    """
    op = op or DEFAULT
    here = start if start is not None else driver.position_at(time.time())
    a, b = lo, hi
    if start is not None:                      # 有起點就先只看它附近
        a = max(lo, here - ZIG_FIRST_HALF)
        b = min(hi, here + ZIG_FIRST_HALF)
    used, peak, why = 0, None, None
    for rnd in range(1, ZIG_ROUNDS + 1):
        span = abs(b - a)
        rate = float(np.clip(span / ZIG_ROUND_S, ZIG_MIN_RATE, ZIG_MAX_RATE))
        # **從離現在較近的那一端開始**，重新定位的距離最短。
        #
        # 方向會自己交替：這一輪掃到遠端結束，下一輪的範圍以新的峰為中心，
        # 我們所在的那一側就是新範圍的近端 —— 於是自然往回掃。兩個方向的
        # 映射誤差符號相反，輪與輪之間互相抵銷。
        #
        # 踩過兩次：先是每一輪都傳 (小, 大) 所以永遠往上掃、每輪都得拉回
        # 起點（而 docstring 裡我寫著「方向自然交替」）；改成硬性交替之後
        # 又忽略了範圍每輪在縮、端點跟著移，還是要移動。
        at = driver.position_at(time.time())
        x, y = ((a, b) if at is None or abs(at - a) <= abs(at - b)
                else (b, a))
        pts = _leg(frames, driver, box, x, y, rate=rate, op=op)
        used += len(pts)
        if len(pts) < 5:
            return peak, used, f"第 {rnd} 輪樣本太少（{len(pts)}）"
        pk, width, n_top = peak_of(pts)
        v = np.array([x[1] for x in pts])
        contrast = float(v.max() / max(v.min(), 1e-12))
        log(f"  第 {rnd} 輪  {a:.0f}→{b:.0f}（{span:.0f} 寬，{rate:.0f} 單位/秒）"
            f"  {len(pts)} 樣本  峰 {pk:.0f}  對比 {contrast:.0f}×")
        if contrast < ZIG_MIN_CONTRAST and peak is None:
            # 這一段裡沒有峰。範圍已經是全行程的話就真的沒有。
            if span >= (hi - lo) - 1:
                return None, used, f"整段行程都沒有峰（對比 {contrast:.1f}×）"
            a, b = lo, hi                      # 放大到全行程重來
            continue
        last, peak = peak, pk
        # **停止條件看估計值穩了沒，不看範圍。**
        #
        # 範圍縮不下去是正常的：掃描的範圍不能比峰本身還窄，否則整段都在
        # 峰頂上、對比只剩 2×，再掃也問不出東西。實測範圍在 387 卡住不動，
        # 而估計值從第 3 輪起就已經是 10223 / 10214 / 10219 / 10224 —— 白跑
        # 了三輪 3.6 秒。
        if last is not None and abs(peak - last) <= ZIG_SETTLE:
            break
        # **試過「量到峰寬就直接跳到它的幾倍」，退回來了。**
        #
        # 想法沒錯（峰寬是鏡頭的性質，量到就不必再一半一半磨），但粗掃量到
        # 的峰寬不可信：取樣間隔 464 單位而峰只有 375 寬，拿相鄰兩個樣本去
        # 內插半高交叉等於瞎猜，量出來兩三千。用那個假寬度訂範圍，結果範圍
        # 幾乎不縮（5564 → 5043 → 3910），比一半一半還慢。
        #
        # 要救的話得先判斷「這一輪的取樣夠不夠細到能量寬度」（大約要
        # 取樣間隔 < 峰寬/3），還沒做。
        half = span / 4
        a = max(lo, peak - half)
        b = min(hi, peak + half)
        if abs(b - a) < 120:
            break
    if peak is None:
        return None, used, why or "沒找到峰"
    ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
    return peak, used, f"{rnd} 輪" + ("" if ok else "（沒走到）")


def puller(frames, driver, box, lo, hi, *, start=None, op=None, log=print):
    """B2 對焦員：**越清楚走得越慢，變糊就掉頭。**

    重寫版。舊版補了四次都沒對過，問題全在狀態太多（`found` / `back_in` /
    走錯邊偵測互相打架）。這一版只有一條規則，其餘都從它推出來：

        每一趟各自記自己的最高點。掉到那個最高點的一定比例以下就掉頭。

    ## 為什麼是「每一趟自己的最高點」

    走對方向的一趟：先爬升、過峰、再下降 —— 掉頭發生在真的過峰之後。

    走錯方向的一趟：一路下降，所以那一趟的最高點就是第一個樣本，第五幀就
    掉頭了。**走錯邊不需要另外偵測，它自己會很快掉頭。** 舊版用全域最高點
    當基準，於是折返後那幾幀（還在糊區裡往回走）也算「低於基準」，第八幀
    就又掉頭 —— 在 600 單位的距離裡來回彈，永遠回不到峰。

    只有真的爬升過的那一趟才算數（`PULL_RISE`），沒爬升過的只是修正方向。

    ## 越清楚越慢

    速度 = 慢 + (快−慢) × (1 − 現在/看過的最高)²。離峰遠時全速趕路，接近時
    自己收手。這件事直接決定精度：掉頭一定會過頭 `速度 × 延遲`，而慢下來
    之後那個過頭量只剩一兩百單位。

    ## 收斂

    連續兩趟折返點的**中點**差在 `PULL_CLOSE` 以內就停。折返點在峰的兩側，
    它們的距離是擺盪振幅（不會變小），中點才是峰的估計。
    """
    op = op or DEFAULT
    it = iter(frames)
    pos = float(np.clip(start if start is not None
                        else driver.position_at(time.time()), lo, hi))
    arrive(frames, driver, pos)          # 內部位置和鏡頭要對齊
    sgn, used = 1.0, 0
    vel = 0.0                       # 帶正負號的速度，反向時平滑經過零
    best = 0.0
    turns, mids, allv = [], [], []
    deadline = time.time() + PULL_MAX_S

    while time.time() < deadline:
        leg_best, leg_first, run, seen = 0.0, None, 0, []
        trail = []
        t_last, sent = time.time(), 0.0
        while time.time() < deadline:
            now = time.time()
            # **只有真的看過峰才准減速。**
            #
            # 一片糊的地方當下值 ≈ 看過的最高值（兩個都是雜訊），比值 ≈ 1，
            # 速度就掉到最慢 —— 實測 9.3 秒只走了 2800 單位、40 個樣本。
            # 這個坑在舊版的說明裡就寫著，重寫時又踩回去了。
            floor = (float(np.percentile(allv, 10)) if len(allv) >= 10
                     else 0.0)
            seen_peak = best > floor * PULL_RISE and best > 0
            r = (min(seen[-1] / best, 1.0)
                 if (seen and seen_peak) else 0.0)
            v = PULL_SLOW + (PULL_FAST - PULL_SLOW) * (1.0 - r) ** PULL_POWER
            # **速度有加速度上限 —— 反向時平滑地經過零，不是瞬間翻。**
            #
            # 瞬間翻向的話，內部的目標位置立刻往反方向跑，而真的鏡頭還帶著
            # 慣性往原方向走。指令和鏡頭脫節，記下來的折返點就不是鏡頭真正
            # 在的地方，之後每一步都建立在錯的位置上。
            #
            # 這也是使用者一開始就要求的「平滑的 S 曲線過程」：速度連續地
            # 從 +v 降到 0 再到 −v，畫面上看起來是「拉」不是「彈」。
            dt = now - t_last
            want = sgn * v
            dv = float(np.clip(want - vel, -PULL_ACCEL * dt, PULL_ACCEL * dt))
            vel += dv
            pos = float(np.clip(pos + vel * dt, lo, hi))
            t_last = now
            if now - sent >= 1.0 / 20.0:
                sent = now
                driver.drive(sent, pos)
            # **只有還在往盡頭走的時候才翻。**
            #
            # 踩過：翻向之後 vel 從 0 慢慢建立，那幾幀 pos 還貼在盡頭上，
            # 於是又觸發一次翻向、把方向翻回去 —— 在邊界上左右互翻，
            # 9.3 秒只拿到 18 個樣本。
            if (pos >= hi - 1 and sgn > 0) or (pos <= lo + 1 and sgn < 0):
                # **撞到行程盡頭就地翻向，不要結束這一趟。**
                #
                # 踩過：在這裡 break 出去、翻向、重新進迴圈 —— 但 pos 還在
                # 盡頭上，第一次判斷又立刻 break，於是原地空轉。實測 9.2 秒
                # 只拿到 19 個樣本。
                sgn, vel = -sgn, 0.0
                leg_best, leg_first, run, seen, trail = 0.0, None, 0, [], []
                continue
            f = next(it, None)
            if f is None or f.jpeg is None:
                continue
            g = gray(f.jpeg, box)
            if g is None:
                continue
            used += 1
            allv.append(op(*g))
            seen.append(allv[-1])
            if len(seen) < 3:
                continue
            vv = float(np.median(seen[-3:]))
            if leg_first is None:
                leg_first = vv
            leg_best = max(leg_best, vv)
            best = max(best, vv)
            trail.append((pos, vv))   # 給診斷用
            # **必須真的爬升過才准折返。**
            #
            # 模糊區裡訊號全是雜訊，而「掉到這一趟最高點的 70% 以下」在
            # 雜訊裡每三幀就成立一次 —— 實測從 7000 出發，在還沒到峰的
            # 9932 就折返，那一趟最高只有 0.0002（雜訊），而全程最高是
            # 0.1466。走錯方向的那一趟就一路走到行程盡頭，那是對的。
            climbed = leg_best > (leg_first or 1e9) * PULL_RISE
            run = run + 1 if (climbed and vv < leg_best * PULL_TURN) else 0
            if run >= 3 and len(seen) >= 5:
                break
            # **試過「上升途中就外插峰在哪」—— 兩次都退回來了。**
            #
            # 想法是對的：上升中的樣本已經帶著「峰還有多遠」的資訊，不必衝
            # 過去才知道剛才是清楚的。實作出來快很多（1.3–4.0 秒對 7.5 秒）
            # 但誤差 −979 到 +1225。
            #
            # 失敗的原因是**「多清楚」只能相對於「看過最清楚的」來說**，而
            # 第一次接近時我們還沒看過峰 —— 山腳下的每一幀都是「目前最清楚
            # 的」。加了「上升趨緩才准外插」也沒用：趨緩的判斷在雜訊裡每隔
            # 幾幀就成立一次。
            #
            # 所以第一趟**必須**越過峰，那一趟結束後 `best` 才真的是峰值，
            # 之後的每一趟才知道 `vv/best` 是什麼意思。這也正是減速能運作的
            # 原因 —— 它只在第一趟之後才有意義。
        climbed = (leg_first is not None
                   and leg_best > leg_first * PULL_RISE)
        log(f"  {'折返' if climbed else '修正方向'} {pos:>7.0f}"
            f"  這趟最高 {leg_best:.4f}  全程最高 {best:.4f}")
        sgn = -sgn
        if not climbed:
            continue                     # 只是走錯邊，不算一次折返
        turns.append(pos)
        if len(turns) >= 2:
            mids.append(float(np.mean(turns[-2:])))
        if len(mids) >= 2 and abs(mids[-1] - mids[-2]) <= PULL_CLOSE:
            span = best / max(float(np.percentile(allv, 10)), 1e-12)
            if span < PULL_MIN_SPAN:
                return None, used, (f"收斂了但峰只有雜訊底的 {span:.1f} 倍"
                                    f"—— 框裡沒有可對的東西")
            ok = arrive(frames, driver, float(np.clip(mids[-1], lo, hi)))
            return mids[-1], used, (f"{len(turns)} 次折返"
                                    + ("" if ok else "（沒走到）"))
    if mids:
        ok = arrive(frames, driver, float(np.clip(mids[-1], lo, hi)))
        return mids[-1], used, "逾時" + ("" if ok else "（沒走到）")
    return None, used, "沒找到峰"


def climb(frames, driver, box, lo, hi, *, start=None, op=None, log=print):
    """**不是預設，量下來比掃描差。** 要用 `--climb`。

    只往變清楚的方向走，變糊了就掉頭。想法很乾淨：不需要把影格掛回位置，
    只需要「變好還是變壞」，而兩個銳利度值延遲一樣多，相減就把延遲消掉了。

    ## 實測

        掉頭門檻 0.55   7–9 秒   誤差 −261 / −551
        掉頭門檻 0.85   4–5 秒   誤差 +1666 / +327 / −978
        分階段掃描      1.6 秒   誤差 ±50

    ## 為什麼會這樣

    要判斷「變糊了」，就得拿現在跟一個**已經走過的**最高點比。門檻訂低
    （0.55）的話，每一次掉頭都得多走 330 單位過去再走回來，而那 330 是曲線
    的形狀給的，**不隨速度縮小** —— 於是越慢的那幾輪反而越久。門檻訂高
    （0.85）的話，峰頂本來就平，幀間雜訊就足以觸發掉頭，折返點落在隨機的
    地方。

    **峰頂平坦正是對焦有容忍度的原因，也正是「我過峰了沒」在本地問不出來
    的原因。** 掃描之所以贏，是因為它不問這個本地問題：它把整段形狀收集
    起來一次擬合，每個樣本都參與，雜訊被平均掉而不是變成一個決策。

    如果哪天回饋快很多（相機自己在感光元件端做對比對焦就是這樣），每一步
    都便宜，爬山就會划算。在 28 fps + 0.35 秒延遲下不划算。

    ## 為什麼這比「掃描 + 換算位置」乾淨

    掃描的做法要回答「這一幀拍的是鏡頭在哪」，而那需要知道影像延遲、指令
    領先、當下速度 —— 今天三個 bug 全出在這個換算上（速度改了忘了換延遲、
    來回兩趟覆蓋不同段、單向掃描沒東西抵銷）。

    爬山只需要回答「變好還是變壞」。兩個銳利度值延遲一樣多，相減時延遲就
    消失了。**唯一用到的位置是折返的那一刻的指令位置，那個我們自己知道。**

    ## 衝過頭是可以用的，不是要消滅的

    看到變糊時鏡頭早就過峰了，過多遠 = 速度 × 0.35 秒（8500 時 3000 單位）。
    但**只要來回兩次速度一樣，兩邊衝過頭的量就一樣，兩個折返點的中點就是峰**。

    而且每一輪的時間 = 2 × 衝過頭 ÷ 速度 = 2 × 0.35 秒，**與速度無關**。
    所以降速細修不花額外時間，只是把誤差對半砍：

        8500 → 折返點誤差 ±3000，中點誤差 = 兩邊的不對稱量
        2800 → ±670
        1000 → ±205

    ## 停下來的條件

    連續兩輪的中點差小於 `CLIMB_SETTLE` 就停。不是「銳利度不再上升」——
    那個要多走一趟才知道，而且在雜訊裡很容易誤判。
    """
    op = op or DEFAULT
    it = iter(frames)
    pos = float(start if start is not None
                else driver.position_at(time.time()))
    sgn = 1.0
    used, last_mid = 0, None
    for rate in CLIMB_RATES:
        turns = []
        for _ in range(3):                  # 最多三次折返湊出兩個同速的
            best, run, t_last, sent = 0.0, 0, time.time(), 0.0
            seen = []
            edge = hi if sgn > 0 else lo
            while (pos - edge) * sgn < 0:
                now = time.time()
                pos = float(np.clip(pos + sgn * rate * (now - t_last), lo, hi))
                t_last = now
                if now - sent >= 1.0 / 20.0:
                    sent = now
                    driver.drive(sent, pos)
                f = next(it, None)
                if f is None or f.jpeg is None:
                    continue
                g = gray(f.jpeg, box)
                if g is None:
                    continue
                used += 1
                seen.append(op(*g))
                if len(seen) < 3:
                    continue
                # **三幀中位數。** 掉頭的判準是「掉到這一趟看過的最高點的
                # 一半以下」，而單幀的雜訊尖峰會把「最高點」抬高，之後每
                # 一幀看起來都像已經掉下來了。中位數把尖峰吃掉。
                #
                # 這裡**不能**加「必須先爬上去才准掉頭」那個前提：從峰旁邊
                # 出發時清晰度只會一路往下，永遠不成立，結果是一路撞到行程
                # 盡頭（實測折返點 14296，中點整個是錯的）。
                vv = float(np.median(seen[-3:]))
                best = max(best, vv)
                run = run + 1 if vv < best * TURN_FRAC else 0
                if run >= TURN_RUN and len(seen) >= 6:
                    break
            turns.append(pos)
            sgn = -sgn
            if len(turns) >= 2:
                break
        if len(turns) < 2:
            log(f"  {rate:.0f} 單位/秒：只折返 {len(turns)} 次，找不到峰")
            return (None, used, "找不到峰") if last_mid is None else \
                   (last_mid, used, "後面幾輪沒訊號")
        mid = float(np.mean(turns[-2:]))
        log(f"  {rate:>5.0f} 單位/秒  折返 {turns[-2]:.0f} / {turns[-1]:.0f}"
            f"  → 中點 {mid:.0f}"
            + (f"（比上一輪動了 {abs(mid-last_mid):.0f}）" if last_mid else ""))
        if last_mid is not None and abs(mid - last_mid) <= CLIMB_SETTLE:
            ok = arrive(frames, driver, float(np.clip(mid, lo, hi)))
            return mid, used, "中點收斂" + ("" if ok else "（沒走到）")
        last_mid = mid
    ok = arrive(frames, driver, float(np.clip(last_mid, lo, hi)))
    return last_mid, used, "跑完所有速度" + ("" if ok else "（沒走到）")


def bracket(frames, driver, box, lo, hi, *, start=None, rate=BRACKET_RATE,
            op=None, lag_s=None, log=None, single=False):
    """從現在的位置往外掃，**過了峰就收手**。回傳 [(位置, 銳利度), ...]。

    停下來量一次要付 0.5 秒（起動 + 行程 + 0.32 秒影像延遲）。掃過去的話那
    0.32 秒只付一次，中間每一幀都是免費的樣本。

    ## 兩件事讓它不用掃完全程

    **一、過了峰就停。** 銳利度從最高點掉到 `STOP_FRAC` 以下連續 `STOP_RUN`
    次就收手 —— 後面不可能更好了。

    **二、從現在的位置往外走，先走短的那一邊。** 重新對焦通常離上次不遠，
    所以短邊常常就中了；沒中再走長邊。

    ## 收手的決定一定會晚 0.32 秒

    影格看到的是 0.32 秒前的鏡頭，所以等我們「看到」變糊時，鏡頭已經多走了
    0.32 × 速度 ≈ 1900 單位。**這不是 bug，是延遲的定義**，而且沒有損失 ——
    那 1900 單位裡的影格照樣是有效樣本。

    ## 每一幀該掛在哪個位置 —— 這裡有一個還沒解決的問題

    我原本寫「用相機回報的位置往回內插，不要用自己下的指令，那才是量到的」。
    **那是錯的，而且錯得很難看：兩者是同一個東西。**

    實測送一個 2500 單位的跳躍（行程 114 ms），第 8 ms 的那一幀就已經回報
    目標位置了，中間一個過渡值都沒有：

        8ms/12183  54ms/12183  125ms/12183  164ms/12183

    **相機在鏡頭行進中回報的是指令位置，不是鏡頭實際在哪。** 所以這裡的
    內插仍然是在用指令，只是繞了一圈。

    後果是掃越快、指令領先鏡頭越多，而那個領先會偽裝成額外的延遲
    （3000/6000/12000 單位/秒分別偽裝成 0.24/0.32/0.40 秒）。

    正確的作法是用閘門模型（`focus.sources.SimDriver`，實測十組對八組）
    推算鏡頭實際位置，或在每段掃描的頭尾用**停下來**時的真實回報去校準。
    **兩個都還沒做**，所以目前把速度壓在 6000 讓誤差維持在一百多單位。
    """
    op = op or DEFAULT
    # **換算延遲要跟著掃描速度走。** 踩過：把粗掃從 6000 提到 12000，卻
    # 留著 6000 量到的 0.32 —— 每一趟的位置就都錯 0.045×12000 ≈ 540 單位。
    lag_s = map_lag(rate) if lag_s is None else lag_s
    it = iter(frames)
    here = start if start is not None else driver.position_at(time.time())
    here = float(np.clip(here, lo, hi))
    # 短邊先走
    ends = sorted((lo, hi), key=lambda e: abs(e - here))
    if single:
        # **近掃已經說了「這附近沒有峰」，所以一定很遠 —— 一趟掃完全程。**
        # 兩趟的意義是「先試近的一邊」，而那個前提在這裡已經被否定了。
        # 實測省 0.8 秒（少一次回頭定位 0.36 + 少一條延遲尾巴 0.42）。
        here, ends = ends[0], [ends[1]]
    hist, obs = [], []

    def note(f):
        if f is not None and f.pos is not None:
            hist.append((f.t - (f.pos_age_ms or 0) / 1000.0, f.pos))

    def mapped():
        if len(hist) < 4 or not obs:
            return []
        h = sorted(hist)
        ht = np.array([x[0] for x in h])
        hp = np.array([x[1] for x in h])
        return [(float(np.interp(t, ht, hp)), v) for t, v in obs]

    for leg, b in enumerate(ends):
        if abs(b - here) < 200:
            continue
        # **第一趟不用等停穩** —— 鏡頭本來就在 here。第二趟才要走回來。
        if leg > 0 or abs(driver.position_at(time.time()) - here) > 40:
            driver.go(time.time(), here)
            t0 = time.time()
            while time.time() - t0 < settle_s(b - here):
                note(next(it, None))
        dur = abs(b - here) / max(rate, 1e-6)
        t0, sent, run, wrong = time.time(), 0.0, 0, 0
        seen, best, climbed, v0 = [], 0.0, False, None
        stopped = turned = None
        while True:
            u = (time.time() - t0) / dur
            if u >= 1.0:
                break
            if time.time() - sent >= 1.0 / 20.0:
                sent = time.time()
                driver.drive(sent, here + (b - here) * u)
            f = next(it, None)
            note(f)
            if f is None or f.jpeg is None:
                continue
            g = gray(f.jpeg, box)
            if g is None:
                continue
            v = op(*g)
            obs.append((f.t - lag_s, v))
            seen.append(v)
            best = max(best, v)
            # **要先真的爬上去，才談得上掉下來。**
            #
            # 踩過：只用「從跑動最大值掉下來」當判準，開頭一個雜訊尖峰就讓
            # 後面每一幀都像過了峰。實測整段畫面都是 0.0002（框裡沒東西）
            # 時，它照樣「過峰收手」並報出一個位置。
            #
            # 底線是**這一趟起點的水準**，不是跑動最小值 —— 最小值本身就是
            # 雜訊的一次抽樣，用它會讓開頭一個尖峰把整趟判成「已經過峰」。
            if v0 is None and len(seen) >= 4:
                v0 = float(np.median(seen))
            climbed = climbed or (v0 is not None and best > v0 * RISE)
            if climbed:
                run = run + 1 if v < best * STOP_FRAC else 0
                if run >= STOP_RUN:
                    stopped = here + (b - here) * u
                    break
            elif v0 is not None and v0 > 0:
                # 還沒爬過就一路掉 → 走錯方向，立刻掉頭，不要走到底
                wrong = wrong + 1 if v < v0 * WRONG_FRAC else 0
                if wrong >= WRONG_RUN:
                    turned = here + (b - here) * u
                    break
        # 掃完（或收手後）再收一個延遲的量 —— 那些影格拍的是剛走過的最後一段
        driver.go(time.time(), next(x for x in (stopped, turned, b)
                                    if x is not None))
        # **掉頭的那一趟不用收延遲尾巴。** 尾巴拍的是剛走過的最後一段，而
        # 我們掉頭正是因為那個方向越走越糊 —— 收它只是多花 0.37 秒買更糊的
        # 樣本。過峰收手就要收，那段尾巴含著峰的另一側。
        tail = 0.0 if turned is not None else lag_s + 0.1
        t0 = time.time()
        while time.time() - t0 < tail:
            f = next(it, None)
            note(f)
            if f is not None and f.jpeg is not None:
                g = gray(f.jpeg, box)
                if g is not None:
                    obs.append((f.t - lag_s, op(*g)))
        got = mapped()
        if log:
            end = next(x for x in (stopped, turned, b) if x is not None)
            log(f"  {'第一趟' if leg == 0 else '掉頭'} {here:.0f}→{end:.0f}"
                + ("（過峰收手）" if stopped is not None else
                   "（走錯邊，掉頭）" if turned is not None else "（走完）")
                + (f"，原本要到 {b:.0f}" if end != b else "")
                + f"  {len(got)} 個樣本")
        # 這一邊就找到了峰的話，另一邊不用走
        if stopped is not None:
            return got                # 真的爬上去又掉下來了，另一邊不用走
    return mapped()


def arrive(frames, driver, target, timeout_s=2.5):
    """送出最後一個位置，**等相機回報的位置真的穩下來**。

    ## 為什麼不能只等一個算出來的時間

    舊版等 `起動死時間 + 距離/速度` 就回傳 True。那個「距離」是從
    `driver.position_at()` 算的，而它是**指令位置**不是鏡頭在哪 —— 剛掃描
    完的時候兩者差很遠，算出來的等待時間就沒有意義。

    後果是報出來的對焦時間少算了最後那段移動：實測程式結束時鏡頭在 10619，
    1.5 秒後才走到 10219。**所有 `hunt.py` 印出來的秒數都因此偏短。**
    （`bench.py` 沒有受影響 —— 它本來就會輪詢到位置穩定才記錄。）

    ## 判準

    連續 `STILL_N` 幀回報同一個位置，而且那個位置就是目標。回報值在鏡頭
    移動時會一直變，停了才不變 —— 這是這台相機上唯一能直接觀察到的「停了」。
    """
    driver.go(time.time(), target)
    it = iter(frames)
    t0 = time.time()
    last, still, resent = None, 0, False
    while time.time() - t0 < timeout_s:
        f = next(it, None)
        if f is None or f.pos is None:
            continue
        still = still + 1 if f.pos == last else 0
        last = f.pos
        if still >= STILL_N and abs(f.pos - target) <= 6:
            return True
        if not resent and time.time() - t0 > timeout_s * 0.5:
            resent = True
            driver.go(time.time(), target)      # 被丟掉了就補送一次
    return False


def peak_of(points, keep=0.50):
    """一堆 (位置, 銳利度) → (峰位, 半高全寬, 用了幾點)。

    ## 峰位用半高交叉的中點，不用拋物線頂點

    對數空間的拋物線 = 高斯，而離焦曲線只有頂端近似高斯、尾巴是長的。峰
    偏在取樣範圍的一側時，兩側的樣本數不對稱，擬合的頂點會被拉向**資料的
    重心**，也就是取樣範圍的中心。

    最糟的是那個偏差**看不出來**：估計值永遠靠近窗口中心，所以「估計離
    窗口中心多遠」這種自我檢查永遠說沒事。實測（bench，起點刻意離真峰
    350 單位）誤差中位 231、落點銳利度只有 43%，而同一個方法在窗口置中時
    是 65 和 93%。

    半高交叉的中點不吃這一套：它只問「曲線在哪兩個位置掉到一半」，兩側各
    一個，中點就是峰。哪一側樣本多寡、尾巴多長都不影響。

    兩個交叉點都要在取樣範圍內才算數 —— 只有一側的話回退到拋物線。
    """
    p = np.array([x[0] for x in points], float)
    v = np.array([x[1] for x in points], float)
    o = np.argsort(p)
    p, v = p[o], v[o]
    top = v.max()
    i = int(np.argmax(v))
    half = top / 2.0

    def cross(lo_i, hi_i):
        """在兩個相鄰樣本之間內插半高的位置。"""
        x0, x1, y0, y1 = p[lo_i], p[hi_i], v[lo_i], v[hi_i]
        if y1 == y0:
            return None
        return float(x0 + (half - y0) * (x1 - x0) / (y1 - y0))

    a = i
    while a > 0 and v[a - 1] >= half:
        a -= 1
    b = i
    while b + 1 < len(v) and v[b + 1] >= half:
        b += 1
    left = cross(a - 1, a) if a > 0 else None
    right = cross(b + 1, b) if b + 1 < len(v) else None
    n_top = int((v >= top * keep).sum())

    if left is not None and right is not None:
        return (left + right) / 2.0, float(right - left), n_top

    # ── 只有一側掉到半高 ──────────────────────────────────────────────
    #
    # 粗掃很常落在這裡：取樣間隔 400 單位而峰只有 375 寬，半高以上往往只有
    # 一個樣本，兩側的交叉點量不到。
    #
    # **這時用最高點和它左右兩個鄰居的比例去內插。** 哪一邊的鄰居比較亮，
    # 峰就偏向那一邊；一樣亮就在正中間。取對數之後高斯形狀正好是拋物線，
    # 所以三點擬一條對數拋物線，頂點就是那個「比例反推」的答案。
    #
    # 這一步很值錢：不做的話粗掃只能回報「最高的那一格」，精度被取樣間隔
    # 鎖死在 ±400，後面得多跑好幾輪才追得回來。
    # **量不到兩側交叉就不要回報寬度。** 那個「寬度」只是樣本索引的距離，
    # 被取樣間隔量化過，拿去當下一輪的範圍會錯得離譜。
    width = None
    if 0 < i < len(p) - 1:
        x = p[i - 1:i + 2]
        y = v[i - 1:i + 2]
        if (y > 0).all():
            c = np.polyfit(x, np.log(y), 2)
            if c[0] < 0:
                pk = -c[1] / (2 * c[0])
                if x.min() <= pk <= x.max():
                    return float(pk), width, n_top
    # 三點也不行（峰在取樣範圍的端點上）—— 退回頂端那一群
    m = v >= top * keep
    if m.sum() < 3:
        return float(p[i]), width, n_top
    c = np.polyfit(p[m], np.log(v[m]), 2)
    if c[0] >= 0:
        return float(p[i]), width, n_top
    pk = -c[1] / (2 * c[0])
    if not (p[m].min() <= pk <= p[m].max()):
        return float(p[i]), width, n_top
    return float(pk), width, n_top


def _verdict(pts, half):
    """精掃的結果能不能用？回傳 (峰位, 兩側掉到多少, 不能用的話為什麼)。

    **兩趟各自擬峰再平均，不要對合併的資料擬。** 合併之後兩趟的映射誤差
    變成一個雙峰，擬合會落在中間、而且隨取樣相位跳動 —— 實測近焦重複兩次
    得到 10389 / 10172，散布 217 單位；分開擬之後降到 108。
    `focus/sweep.py` 早就寫著這條，我又犯了一次。

    ## 判準是「峰在裡面」，不是「對比夠大」

    踩過：用「對比 ≥ 5×」當通過條件，實測同一個場景連跑三次拿到 23× / 6× /
    7×，於是有時走近路 1.6 秒、有時掉到全程掃 5.0 秒。**對比高低取決於掃描
    範圍相對峰有多寬**，不是取決於有沒有找到峰 —— 峰很平坦時對比自然低，
    但那正是最好對焦的情況。

    改問兩件直接的事：峰有沒有貼在邊緣、兩側有沒有真的掉下去。
    """
    if not pts:
        return None, 0.0, "一個樣本都沒有"
    legs = [[(p, v) for p, v, L in pts if L == i] for i in (0, 1)]
    peaks = [peak_of(x)[0] for x in legs if len(x) >= 4]
    peak = float(np.mean(peaks)) if peaks else peak_of(
        [(p, v) for p, v, _ in pts])[0]
    p = np.array([x[0] for x in pts])
    v = np.array([x[1] for x in pts])
    o = np.argsort(p)
    p, v = p[o], v[o]
    top = v.max()
    # 兩側各取最外面幾個樣本的中位數，看掉到峰的幾成
    k = max(2, len(v) // 8)
    lo_side = float(np.median(v[:k])) / top
    hi_side = float(np.median(v[-k:])) / top
    fell = max(lo_side, hi_side)          # 掉得比較少的那一側才是瓶頸

    if len(peaks) == 2 and abs(peaks[0] - peaks[1]) > half:
        return peak, fell, f"兩趟差 {abs(peaks[0]-peaks[1]):.0f} 單位"
    if fell > EDGE_FRAC:
        return peak, fell, (f"兩側只掉到 {fell*100:.0f}%"
                            f"（要 <{EDGE_FRAC*100:.0f}%）—— 峰可能在範圍外")
    edge = min(abs(peak - p.min()), abs(peak - p.max()))
    if edge < half * 0.15:
        return peak, fell, "峰貼在掃描邊緣"
    return peak, fell, None


def hunt(frames, driver, box, *, start=None, lo=None, hi=None,
         op=None, log=print):
    """先在原地小幅確認，不行才掃全程。回傳 (峰位, 樣本數, 說明)。

    **全程不停下來量。** 每停一次要付起動死時間 60 ms + 影像延遲 140 ms +
    餘裕 ≈ 0.33 秒，而掃過去只付一次延遲、拿幾十個樣本。

    ## 為什麼先小幅確認

    重新對焦通常離上次不遠，而粗掃在那種情況幾乎全是白跑的：實測起點離峰
    只有 130 單位時，兩個方向都被判成「走錯邊」（因為從峰旁邊出發，清晰度
    升不到 `RISE` 倍），掃了 7000 多單位才回到原點附近，最後還是靠精掃找到。

    ## 兩段的速度各有各的道理

        粗掃 12000   只要把峰框到 ±500，間距 430 就夠
        精掃 2800    要五個樣本跨過半高全寬 500 ⇒ 間距 100 ⇒ 28fps × 100

    **精掃再快就看不清楚峰，再慢只是浪費時間。上限是幀率給的，不是延遲給的。**
    """
    used = 0
    t_start = time.time()

    def stamp(what):
        return f"[{time.time()-t_start:4.1f}s] {what}"

    here = start if start is not None else driver.position_at(time.time())

    # 一、原地小幅確認
    centre = here
    for attempt in (1, 2):
        pts = fine_pass(frames, driver, box, centre, half=FINE_HALF, op=op,
                        lo=lo, hi=hi, bail_flat=(attempt == 1))
        used += len(pts)
        peak, fell, why = _verdict(pts, FINE_HALF)
        off = abs(peak - centre) if peak is not None else None
        log(stamp(f"近掃{attempt}  {len(pts)} 個樣本  ") +
            (f"峰 {peak:.0f}（偏離窗口中心 {off:.0f}，兩側掉到 {fell*100:.0f}%）"
             if why is None else f"不算數：{why}"))
        if why is not None:
            break
        # **峰偏在窗口的一側就重掃一次，以它為中心。**
        #
        # 這是近焦這條捷徑先前唯一缺的東西，而它就是誤差的來源。失焦那條
        # 路的精掃窗口以粗掃找到的峰為中心（峰在正中間），近焦這條卻以
        # 「目前位置」為中心 —— 起點離峰多遠，峰就偏多遠。
        #
        # 實測（bench，起點離真峰 350）：近焦誤差中位 231、落點銳利度 43%，
        # 而同一個方法在失焦時是 65 和 93%。**為了省時間開的捷徑就是誤差
        # 的來源。**
        if off is not None and off <= RECENTRE:
            ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
            return peak, used, (f"原地找到（{attempt} 次）"
                                + ("" if ok else "（沒走到）"))
        centre = float(np.clip(peak, lo, hi))
    if why is None and peak is not None:
        ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
        return peak, used, "原地找到（重掃後仍偏）" + ("" if ok else "（沒走到）")

    # 二、不行才掃全程
    if lo is None or hi is None:
        return None, used, why
    rough = bracket(frames, driver, box, lo, hi, op=op, log=log, single=True)
    used += len(rough)
    if not rough:
        return None, used, "粗掃一個樣本都沒有"
    centre, width, n = peak_of(rough)
    log(stamp(f"粗掃  {len(rough)} 個樣本  峰 {centre:.0f}  半高全寬 ")
        + (f"{width:.0f}" if width else "擬不出") + f"（頂端 {n} 點）")
    # 粗掃連寬度都擬不出來，表示它只看到一兩個樣本 —— 那時候窗口要開大
    half = float(np.clip(width or 1100.0, 800.0, 1200.0))
    for attempt in (1, 2, 3):
        pts = fine_pass(frames, driver, box, centre, half=half, op=op,
                        lo=lo, hi=hi)
        used += len(pts)
        peak, fell, why = _verdict(pts, half)
        log(stamp(f"精掃{attempt}  {len(pts)} 個樣本  峰 ") +
            (f"{peak:.0f}" if peak else "—") + f"（兩側掉到 {fell*100:.0f}%）")
        if peak is None or why is None or attempt == 3:
            break
        # **窗口沒罩到峰就往那邊再掃一次，不要回傳「勉強」。**
        #
        # 粗掃偏掉的時候精掃只看到山坡，擬出來的峰會落在窗口邊緣 —— 那個
        # 數字不是答案，是「往這邊再看一次」的指示。實測粗掃單趟掃全程會
        # 偏 400–900 單位（取樣間距 300 加上單向沒抵銷的映射誤差），所以
        # 這個重掃不是例外處理，是常態的第二步。
        log(f"    {why} → 以 {peak:.0f} 為中心重掃")
        centre = float(np.clip(peak, lo, hi))
    if peak is None:
        return None, used, why
    if why:
        log(f"    注意：{why}")
    ok = arrive(frames, driver, float(np.clip(peak, lo, hi)))
    return peak, used, ("掃全程找到" if not why else f"勉強（{why}）") \
        + ("" if ok else "（沒走到）")


# ── 跑起來 ──────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fake", action="store_true", help="用假相機（有真值）")
    ap.add_argument("--true", type=float, default=8000.0, help="假相機的真峰")
    ap.add_argument("--from", dest="start", type=float, help="從這裡開始找")
    ap.add_argument("--sweep", action="store_true", help="同時跑掃描當對照")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--a1", action="store_true",
                    help="A1 固定窗口（舊預設）")
    ap.add_argument("--zigzag", action="store_true",
                    help="山路：範圍和速度一起縮，幾何收斂")
    ap.add_argument("--puller", action="store_true",
                    help="對焦員模式：越清楚轉得越慢")
    ap.add_argument("--climb", action="store_true",
                    help="爬山法：只往變清楚的方向走，變糊就掉頭")
    ap.add_argument("--chase", action="store_true",
                    help="用合併版（來回變速掃，中間不停）")
    ap.add_argument("--keep", action="store_true",
                    help="糊了就重對，一直做（Ctrl-C 結束）")
    ap.add_argument("--at", metavar="x,y",
                    help="對哪一點（畫面比例，0–1，左上是 0,0；預設正中央）")
    ap.add_argument("--box", type=float, default=None,
                    help="量測框佔畫面短邊的比例（預設見 cdaf.BOX_FRAC）")
    args = ap.parse_args()

    if args.fake:
        from fakecam import FakeCamera, full_box
        from focus.sources import SimDriver
        box, lo, hi = full_box(), 3168.0, 14296.0
        starts = ([args.start] if args.start is not None
                  else [5000.0, 6500.0, 9500.0, 11000.0])
        print(f"假相機   真峰 {args.true:.0f}\n")
        print(f"{'起點':>7}{'找到':>9}{'誤差':>8}{'樣本':>6}{'秒':>7}  說明")
        print("─" * 70)
        for st in starts:
            for _ in range(args.runs):
                drv = SimDriver(st)
                cam = FakeCamera(drv, args.true)
                t0 = time.time()
                pos, used, why = hunt(cam, drv, box, start=st, lo=lo, hi=hi,
                                      log=lambda *_: None)
                took = time.time() - t0
                if pos is None:
                    print(f"{st:>7.0f}{'—':>9}{'':>8}{used:>6}{took:>7.1f}  {why}")
                else:
                    print(f"{st:>7.0f}{pos:>9.0f}{pos-args.true:>+8.0f}"
                          f"{used:>6}{took:>7.1f}  {why}")
        if args.sweep:
            from focus.sweep import sweep, sweep_stepped
            print(f"\n{'對照':>7}{'找到':>9}{'誤差':>8}{'樣本':>6}{'秒':>7}")
            print("─" * 45)
            for name, fn, n in (("分段", sweep_stepped, 18), ("連續", sweep, 60)):
                drv = SimDriver(args.true - 1200)
                cam = FakeCamera(drv, args.true)
                t0 = time.time()
                r = (fn(cam, drv, box, args.true - 1200, args.true + 1200,
                        n=9, both_ways=True, lo=lo, hi=hi)
                     if fn is sweep_stepped else
                     fn(cam, drv, box, args.true - 1200, args.true + 1200,
                        both_ways=True, lo=lo, hi=hi))
                took = time.time() - t0
                p = r["pos"]
                print(f"{name:>7}{(f'{p:.0f}' if p else '—'):>9}"
                      f"{(f'{p-args.true:+.0f}' if p else ''):>8}"
                      f"{n:>6}{took:>7.1f}")
        return 0

    # 真相機
    import baseline
    import client
    from capture import speak
    from client import request
    from cdaf import BOX_FRAC, centre_box
    from focus.sources import LensDriver, LiveFrames

    bad, _ = baseline.check(verbose=False)
    if bad:
        print(f"⚠️  相機不在標準設定上（{'、'.join(bad)}）")
    st = request("GET", "/api/status")
    lo, hi = st["focus_range"]
    box = centre_box(args.box if args.box is not None else BOX_FRAC)
    if args.at:
        fx, fy = (float(v) for v in args.at.split(","))
        box = {**box, "x": 1620.0 * fx - box["w"] / 2,
               "y": 911.0 * fy - box["h"] / 2}
    print(f"行程 {lo:.0f}–{hi:.0f}   量測框 {box['w']:.0f}×{box['h']:.0f} px"
          f" @ ({box['x'] + box['w']/2:.0f}, {box['y'] + box['h']/2:.0f})")
    stream = client.FrameStream()
    while stream.latest is None:
        time.sleep(0.02)
    motion = client.Motion(float(request("GET", "/api/focus")["focus_position"]))
    driver = LensDriver(motion)
    frames = LiveFrames(stream)
    from cdaf import RECHECK_MIN_S, settled_sharpness, watch
    try:
        n = 0
        while True:
            n += 1
            speak("開始")
            t0 = time.time()
            fn = (hunt if args.a1 else
                  zigzag if args.zigzag else puller if args.puller
                  else climb if args.climb
                  else chase if args.chase else stages)
            pos, used, why = fn(frames, driver, box, start=args.start,
                                lo=lo, hi=hi)
            took = time.time() - t0
            if pos is None:
                print(f"  ✗ {why}（{used} 個樣本，{took:.1f} 秒）")
                speak("找不到，" + why)
                if not args.keep:
                    return 1
                time.sleep(RECHECK_MIN_S)
                continue
            print(f"  ✓ {pos:.0f}   {why}   {used} 個樣本，{took:.1f} 秒")
            # **報時間和位置，不報「好了」。** 使用者在鏡頭前面看不到終端機，
            # 而「好了」沒有任何可以拿來判斷對錯的資訊。位置和秒數可以。
            speak(f"{pos/1000:.1f}，{took:.0f} 秒" +
                  ("" if "收斂" in why else "，不確定"))
            if not args.keep:
                return 0
            peak = settled_sharpness(frames, box)
            time.sleep(RECHECK_MIN_S)
            if not watch(frames, box, peak):
                return 0
    except KeyboardInterrupt:
        print("\n中斷")
        return 0
    finally:
        stream.close()
        motion.close()


if __name__ == "__main__":
    sys.exit(main())
