"""掃描：把焦點掃過一段，找出真正最銳利的位置。

掃描是**學習迴路唯一花錢的動作** —— 它會拉焦，看得見。跟焦迴路一秒三十次而
使用者看不見它；這裡每一次都要付代價，所以什麼時候該掃是 `budget.py` 的事，
這個模組只負責「掃得好」。

## 三條規則，全部是踩出來的

**一、只能內插，不能外插。** 三點拋物線的頂點必須落在那三個樣本之間。少了這道
檢查，實測它把峰外插到 2712，而掃描最低只到 3228 —— 得出「影像年齡 0.448 秒」
這種垃圾（正確約 0.30）。舊版也踩過：頂點往回跳 356 單位到一個從沒量過的地方，
而那正是我們要避免的搜尋。

**二、量測區域在掃描期間固定。** 不要每幀重新偵測。實測用偵測框時，臉一糊偵測器
就找不到，回程樣本從 62 掉到 20、對比從 11.6× 掉到 6.2× —— 曲線的尾巴消失了，
而尾巴正是判斷「這裡到底有沒有峰」的依據。

**三、指令必須節流。** 不節流時實測一秒送 499 筆，而相機接受約 8.7 筆 —— 鏡頭
只走完一半行程。在這個修正之前的每一次掃描測量，測的都是一段從未走完的行程。

## 範圍：邊界也是參數

峰的半高全寬實測 671 單位，而窗內可得的對比是：

    ±150   1.1×      ±600   3.6×
    ±300   1.4×      ±1200  11.1×

**±300 永遠過不了門檻，那是結構問題不是 bug。** 最小可用 ±600。

沒有模型時掃**全行程**，不是繞著鏡頭現在的位置 —— 實測繞中心掃出來的峰全是
背景（3173–4400，全部低於無限遠的 4583）；全行程則三次都落在主體。

## 速度：平滑度和速度共用同一筆預算

相機每秒收得下的指令有限，每個指令就是一個台階：

    每步 36 單位（¼ 景深，看不出來）   最大 ~600 單位/秒
    每步 72（½ 景深，幾乎）            ~1200
    每步 145（1 景深，看得出台階）      ~2400

而**單向掃描必須通過峰值才知道峰在哪**，所以一定會過頭再回來。過頭多少由速度
決定：5000 單位/秒時一格 167 單位（看得見），1000 單位/秒時 33 單位（看不見）。

## 連續掃描有一個 ~250 單位的系統誤差，原因不明

同一個主體、同一塊區域，分段掃描和連續掃描的峰差 **250–310 單位（1.7–2.1 個
景深）**，而分段那邊兩趟只差 8 單位。排除過三個嫌疑犯：

    延遲          0 —— 兩趟的平均對延遲幾乎不敏感（0–0.5 秒之間只擺 168 單位）
    拋物線跨度     0 —— ±1 樣本反而更差（−324 對 −257）
    量測框        52 單位

**剩下約 250 單位不明。** 所以：

    要準（學模型、定錨點）  → 分段掃描，位置精確
    只要大概（先找到在哪）  → 連續掃描，快，之後再確認

這是**待查**，不是可以忽略的。1.7 個景深看得出來。

## 去延遲：解出來，不要用常數

影格顯示的是一個影像年齡之前的鏡頭位置。那個年齡目前**沒有可信的定值**
（135 / 193 / 240 / 300 四個數字對不起來，見 DESIGN 第十九節）。

所以雙向掃描時**把它解出來**：找一個延遲，讓去程和回程的曲線疊得最好。這對
任何速度曲線都成立，不需要等速，也不需要知道速率。

實測有效：離線在錄好的掃描上跑，兩趟峰位的分歧從 **~3000 單位降到 15–56**，
解出來的延遲是 0.32 / 0.35 秒（兩份資料互相吻合到 9%）。
"""
from __future__ import annotations

import time

import numpy as np

from .sharpness import DEFAULT, gray

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "掃描（產品）": (1, "S 曲線、雙向、在 0.05–0.55 秒上搜映射延遲、只內插"),
}

#: 起手的半寬，以及放不下時的放大倍率。
HALF, WIDEN = 1200.0, 2.5
#: 掃描速度（單位/秒）。
#:
#: 上限不是馬達（22000）也不是指令率，是**取樣密度**：30 fps 下每秒只有 30 個
#: 樣本，所以間隔 = 速度/30。峰的半高全寬 671 單位，要在峰上取到 7 個樣本就
#: 需要間隔 ≤96，也就是速度 ≤2900。
#:
#: 實測 5000 單位/秒時 ±1200 的掃描每趟只有 13 個樣本、間隔 185 —— 峰上只有
#: 3.6 個點，拋物線擬不穩（連續三次得到 4692/4780/4894）。
RATE_SLOW, RATE_FAST = 1000.0, 2500.0
#: 每秒送幾個位置。**必須節流**，見模組說明。
COMMAND_HZ = 20.0
#: 對比門檻，**在 ±1200 這個參考寬度下**。低於它就是這個範圍裡沒有峰。
#:
#: **這個門檻和算子綁在一起**：換算子就要重訂（Tenengrad 變異數的對比比舊的
#: 帶通高 4–10 倍，所以舊的 2.5 在新算子上太鬆）。
MIN_SPAN = 6.0
#: 訂 MIN_SPAN 時用的參考半寬。
SPAN_REF_HALF = 1200.0


def min_span(half):
    """這個掃描寬度下，對比至少要多少。

    **固定門檻是錯的，因為對比本來就取決於掃描寬度。** 實測的離焦曲線
    （半高全寬 671 單位）在不同窗寬內可得的對比：

        ±150  1.1×    ±600  3.6×
        ±300  1.4×    ±1200 11.1×

    拿 ±1200 訂的門檻去套 ±700 的掃描，後者永遠過不了 —— 實測近距離連續
    四次以「對比不足 3.9×／6.0×」被拒絕，而那些掃描其實是好的。

    這和「±300 永遠過不了 2.5×」是同一個結構性錯誤（見模組說明的搜尋範圍
    那節），只是換了個地方再犯一次。

    線性縮放是近似 —— 真正的落差曲線是非線性的（50% 在 ±367、20% 在 ±669）。
    但它至少不會系統性地把窄掃全部擋掉。
    """
    return 1.0 + (MIN_SPAN - 1.0) * min(1.0, float(half) / SPAN_REF_HALF)
#: 起動死時間 + 行進速度，用來估「到位要多久」。
DEAD_S, SPEED = 0.060, 22000.0
#: 解延遲時搜尋的範圍與解析度（秒）。
LAG_RANGE, LAG_STEP = (0.05, 0.55), 0.01


def _profile(u):
    """S 形位置曲線：兩端速度為零，中間最快。

    `3u² − 2u³`（smoothstep）。峰值速度是平均的 1.5 倍，加減速連續 —— 畫面上
    看起來是「拉」不是「彈」。
    """
    return u * u * (3.0 - 2.0 * u)


def _settle_s(distance, lag_s=0.35):
    """移動這麼遠之後，多久才拍得到到位後的畫面。"""
    return DEAD_S + abs(distance) / SPEED + lag_s + 0.08


def _peak(pos, val, half=2):
    """峰位。三點（±half）拋物線，**只能內插**。回傳 (位置, 為什麼不用擬合)。"""
    order = np.argsort(pos)
    p, v = pos[order], val[order]
    i = int(np.argmax(v))
    lo, hi = max(0, i - half), min(len(p), i + half + 1)
    x, y = p[lo:hi], v[lo:hi]
    if len(x) < 3:
        return float(p[i]), "樣本太少"
    c = np.polyfit(x, y, 2)
    if c[0] >= 0:
        return float(p[i]), "開口向上"
    vx = -c[1] / (2 * c[0])
    if not (x.min() <= vx <= x.max()):
        return float(p[i]), "頂點外插"
    return float(vx), None


def _solve_lag(t, val, cmd_t, cmd_p, turn):
    """找一個延遲，讓去程和回程的曲線疊得最好。

    影格顯示的是 `lag` 之前的鏡頭位置，所以每個樣本該標的位置是「指令序列在
    `t − lag` 的值」。延遲對了，兩趟的曲線就會重合；錯了就會分開，而且方向相反。

    這對任何速度曲線都成立 —— 不需要等速，也不需要知道速率。
    """
    best = (None, np.inf)
    for lag in np.arange(*LAG_RANGE, LAG_STEP):
        p = np.interp(t - lag, cmd_t, cmd_p)
        up, dn = (p[:turn], val[:turn]), (p[turn:], val[turn:])
        if len(up[0]) < 4 or len(dn[0]) < 4:
            continue
        # 在兩趟共同覆蓋的位置上比較
        lo = max(up[0].min(), dn[0].min())
        hi = min(up[0].max(), dn[0].max())
        if hi - lo < 200:
            continue
        grid = np.linspace(lo, hi, 40)
        a = np.interp(grid, *[x[np.argsort(up[0])] for x in (up[0], up[1])])
        b = np.interp(grid, *[x[np.argsort(dn[0])] for x in (dn[0], dn[1])])
        s = max(a.max(), b.max()) or 1.0
        err = float(np.mean((a - b) ** 2)) / (s * s)
        if err < best[1]:
            best = (float(lag), err)
    return best[0]


#: 分段掃描的等待條件：等鏡頭停穩夠久，而不是死等一個固定秒數。
#:
#: `pos_age_ms` 實測是「位置上次改變到現在多久」—— 三小時沒動時是 1064 萬，
#: 分段掃描時是 460，連續掃描時是 24。所以它直接就是一個到位計時器。
#: 要等的是「到位之後又過了一個影像年齡」，不然拍到的還是移動途中的畫面。
STEP_SETTLE_MS = 300.0
STEP_MAX_WAIT_S = 1.5


def _pick_nearest(curves, both_ways, lo, hi, need):
    """好幾個區域各一條曲線 → 取**較近**的那一個的峰。

    「哪隻眼睛比較近」不需要 yaw、不需要慣例：**峰值落在較高位置的那個區域
    就是較近的**，因為位置越高越近。那是這台相機的定義。

    使用者的要求：「眼睛也可能不在平面上，所以以近的眼睛為主」。轉頭時兩眼
    可以差好幾個景深，而人像的慣例是對近的那隻。
    """
    best = None
    for label, pos, val in curves:
        span = float(val.max() / max(val.min(), 1e-12))
        if span < need:
            continue
        half_n = len(pos) // 2 if both_ways else 0
        if both_ways and half_n >= 4 and len(pos) - half_n >= 4:
            pu, wu = _peak(pos[:half_n], val[:half_n])
            pd, wd = _peak(pos[half_n:], val[half_n:])
            p, why, spread = (pu + pd) / 2, (wu or wd), abs(pu - pd)
        else:
            p, why = _peak(pos, val)
            spread = None
        cand = {"pos": float(np.clip(p, lo, hi)), "span": span, "lag": None,
                "n": len(pos), "why": why, "spread": spread, "where": label}
        if best is None or cand["pos"] > best["pos"]:   # 位置高 = 近
            best = cand
    return best


def sweep_stepped(frames, driver, box, start, end, n=13, *, both_ways=True,
                  op=None, lo=None, hi=None):
    """一格一格移動、等停穩再拍。**位置精確，不需要去延遲。**

    比連續掃描慢得多（13 格來回約 17 秒），但它在近距離是唯一可靠的：

        近距離的離焦曲線半高全寬實測 1122 單位（中距離 637，寬 1.76 倍）
        連續掃描 2500 單位/秒 × 延遲 0.3 秒 = 位移 750 單位
        → 去程和回程的表觀峰差 1500 單位，而曲線只有 1122 寬，幾乎不重疊
        → 去延遲的求解沒有東西可以對齊

    實測同一個近距離：連續掃描連續六次以「對比不足 1.8–3.3×」失敗，
    分段掃描一次就給出對比 23.1×、兩趟差 61 單位。

    所以**校正用這個**，日常搜尋用連續的（快，而且中距離撐得住）。
    """
    op = op or DEFAULT
    boxes = box if isinstance(box, (list, tuple)) else [box]
    lo = lo if lo is not None else min(start, end)
    hi = hi if hi is not None else max(start, end)
    grid = [start + (end - start) * i / max(n - 1, 1) for i in range(n)]
    grid = [float(np.clip(g, lo, hi)) for g in grid]
    if both_ways:
        grid = grid + grid[::-1]

    it = iter(frames)
    pos_s, val_s = [], []
    for target in grid:
        driver.go(time.time(), target)
        t0 = time.time()
        while time.time() - t0 < STEP_MAX_WAIT_S:
            f = next(it, None)
            if f is None:
                continue
            if (f.pos_age_ms or 0) >= STEP_SETTLE_MS and \
                    abs((f.pos if f.pos is not None else -1) - target) <= 2:
                break
        # 停穩之後才取的那一張
        got = None
        deadline = time.time() + 0.6
        while time.time() < deadline:
            f = next(it, None)
            if f is not None and f.jpeg is not None:
                got = f
                break
        if got is None:
            continue
        vals = [gray(got.jpeg, b) for b in boxes]
        if any(v is None for v in vals):
            continue
        pos_s.append(got.pos if got.pos is not None else target)
        val_s.append([op(*v) for v in vals])

    if len(pos_s) < 6:
        return {"pos": None, "span": 0.0, "lag": None, "n": len(pos_s),
                "why": f"樣本太少（{len(pos_s)}）", "spread": None}
    pos = np.array(pos_s, float)
    val = np.array(val_s, float)
    need = min_span(abs(end - start) / 2)
    curves = [(boxes[i].get("side", i) if isinstance(boxes[i], dict) else i,
               pos, val[:, i]) for i in range(val.shape[1])]
    best = _pick_nearest(curves, both_ways, lo, hi, need)
    if best is None:
        top = max(float(val[:, i].max() / max(val[:, i].min(), 1e-12))
                  for i in range(val.shape[1]))
        return {"pos": None, "span": top, "lag": None, "n": len(pos),
                "why": f"對比不足（{top:.1f}× < {need:.1f}）", "spread": None}
    return best


def sweep(frames, driver, box, start, end, *, rate=RATE_FAST, both_ways=True,
          lag_s=0.35, op=None, lo=None, hi=None):
    """掃過 [start, end]（雙向的話再掃回來），回傳結果 dict。

        {"pos": 峰位或 None, "span": 對比, "lag": 解出來的延遲,
         "n": 樣本數, "why": 沒有結果的原因}

    `frames` 和 `driver` 是注入的（見 sources.py），所以這支程式實時和離線
    跑的是同一份。`box` 在整段掃描期間**固定**。
    """
    op = op or DEFAULT
    lo = driver_lo = lo if lo is not None else min(start, end)
    hi = hi if hi is not None else max(start, end)
    start = float(np.clip(start, lo, hi))
    end = float(np.clip(end, lo, hi))
    if abs(end - start) < 100:
        return {"pos": None, "span": 0.0, "lag": None, "n": 0, "why": "範圍太窄"}

    legs = [(start, end)] + ([(end, start)] if both_ways else [])
    t_s, v_s, c_t, c_p = [], [], [], []
    turn = None
    it = iter(frames)

    for a, b in legs:
        # 先到起點，等它真的停穩 —— 不然「峰」會等於掃描的起點。
        # 實測沒有這道等待時，四次掃描的峰全部等於起點，散布 0。
        driver.go(time.time(), a)
        settle = _settle_s(b - a if turn is None else abs(b - a), lag_s)
        deadline = time.time() + settle
        while time.time() < deadline:
            next(it, None)
        span = abs(b - a)
        dur = span / max(rate, 1e-6)
        t0 = time.time()
        sent = 0.0
        while True:
            f = next(it, None)
            if f is None:
                if time.time() - t0 > dur + 1.0:
                    break
                continue
            now = f.t
            u = (time.time() - t0) / dur
            if u >= 1.0:
                break
            p = a + (b - a) * _profile(u)
            if time.time() - sent >= 1.0 / COMMAND_HZ:
                sent = time.time()
                driver.drive(sent, p)
                # **指令的時間戳要用送出的時刻，不是影格的時刻。**
                # 踩過：兩者差一個影像年齡，用影格時刻等於在記錄的當下就
                # 把延遲吸收掉了 —— 解出來的延遲掉到 0.05（搜尋範圍下界），
                # 而正確值約 0.32。
                c_t.append(sent)
                c_p.append(p)
            if f.jpeg is not None:
                g = gray(f.jpeg, box)
                if g is not None:
                    t_s.append(now)
                    v_s.append(op(*g))
        if turn is None and both_ways:
            turn = len(t_s)

    if len(t_s) < 8:
        return {"pos": None, "span": 0.0, "lag": None, "n": len(t_s),
                "why": f"樣本太少（{len(t_s)}）"}

    t = np.array(t_s)
    val = np.array(v_s)
    c_t = np.array(c_t)
    c_p = np.array(c_p)

    solved = None
    if both_ways and turn and 4 <= turn <= len(t) - 4:
        solved = _solve_lag(t, val, c_t, c_p, turn)
    use = solved if solved is not None else lag_s
    pos = np.interp(t - use, c_t, c_p)

    span_ratio = float(val.max() / max(val.min(), 1e-12))
    need = min_span(abs(end - start) / 2)
    if span_ratio < need:
        return {"pos": None, "span": span_ratio, "lag": solved, "n": len(t),
                "why": f"對比不足（{span_ratio:.1f}× < {need:.1f}）"}

    # **雙向時各自找峰再平均，不要對合併的資料找。**
    # 延遲一旦解錯，合併的資料就有兩個駝峰，argmax 會挑其中一個 —— 而兩趟
    # 的平均對延遲幾乎不敏感（實測 0–0.5 秒之間只擺 168 單位），所以平均
    # 才是穩健的估計。
    if both_ways and turn and 4 <= turn <= len(t) - 4:
        pu, wu = _peak(pos[:turn], val[:turn])
        pd, wd = _peak(pos[turn:], val[turn:])
        p, why = (pu + pd) / 2, (wu or wd)
        spread = abs(pu - pd)
    else:
        p, why = _peak(pos, val)
        spread = None
    return {"pos": float(np.clip(p, lo, hi)), "span": span_ratio,
            "lag": solved, "n": len(t), "why": why, "spread": spread}
