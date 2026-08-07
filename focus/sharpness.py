"""銳利度算子。**這是整套系統的地基,而它壞過一次。**

`defocus.blurness` 曾經正規化掉場景對比（`(梯度 − 模糊後梯度) / 梯度`），結果是
**越糊越銳利**：全行程掃描時它的最大值落在 13275（行程近端、極度離焦），而正確
答案是 5731。原因是離焦畫面的梯度幾乎全是感測器雜訊，而 σ=1 的高斯把雜訊清得
一乾二淨，於是「掉了很大一個比例」被讀成「非常銳利」。

那一個缺陷解釋了一整串各自被追過的症狀：全行程掃描落在背景或行程盡頭、特寫
永遠對不到、追蹤器停在 14048 卻回報高銳利度。

**教訓不是「正規化是錯的」，是一個指標被整個開發期信任卻從來沒有端到端掃過一次
並用眼睛檢查。那個檢查只要一次掃描。**

## 文獻怎麼說

Pertuz 等人 2013（*Pattern Recognition* 46(5)）比較 36 個算子、五個雜訊等級：

| 家族 | 乾淨畫面 | 高雜訊 |
|---|---|---|
| 拉普拉斯（二階導數） | **最好** | **掉最快** |
| 統計（灰階變異數） | 普通 | **最好** |
| 梯度（Tenengrad 變異數） | 普通 | 第二 |
| 小波 | 好 | 差 |

還有一條推翻了我先前的說法：**對比降低的影響是邊際的**，即使降到 10%。
「房間太暗」的問題不是對比，是**雜訊**。

而高斯差（DoG）是拉普拉斯算子的標準近似 —— 我們現在用的正是最不耐雜訊的
那一族，而且在 ISO 12800 下拍。

## 所有算子都除以亮度

不是為了跨場景比較（那從來沒可靠過），是為了**同一次掃描內不受曝光波動影響**。
live view 偶爾會回傳曝光切換中拍的影格。
"""
from __future__ import annotations

import io

import numpy as np
from PIL import Image, ImageFilter

#: 方法版號 —— **行為變了就 +1**。改名字、搬位置、重構都不算。
#:
#: 版號一動，`methods.py` 就會列出 FINDINGS 裡引用到它的每一條結論，
#: 那些結論全部要重測。**這是唯一能自動偵測「結論的地基動了」的機制。**
METHODS = {
    "解碼": (2, "160 px 以下全尺寸，以上半尺寸；v1 一律半尺寸"),
    "銳利度算子": (1, "Tenengrad 變異數（梯度大小的變異數）"),
}

#: 帶通的兩個尺度（高斯 σ，像素）。
#:
#: 實測（四張離焦 −300/0/+300/+600 的臉，加上實測的 ISO 12800 雜訊，看
#: 「峰值 / 離焦 600 單位」的比值）：
#:
#:     相鄰差（np.diff）  1.11×   ← 幾乎沒有訊號，雜訊全住在最高頻
#:     帶通 σ1−σ2        1.55×
#:     帶通 σ1.5−σ3      1.72×   ← 現在用這個
#:     帶通 σ2−σ4        1.51×（而且峰跑掉了）
#:
#: 乾淨條件下 σ1−σ2 略好（2.81 對 2.05），雜訊下差很多。而暗處才是對焦最難的
#: 時候 —— 這條曲線就是「高斯預平滑買雜訊魯棒性」，也正是文獻對付拉普拉斯
#: 雜訊敏感的標準做法。
BAND_LO, BAND_HI = 1.5, 3.0
#: 取高百分位時的門檻。
#:
#: 想法和**峰值對焦**、和 Tenengrad **變異數**是同一個：忽略均勻的雜訊底噪，
#: 只看稀少而強的邊緣。臉框裡絕大多數像素是平坦的皮膚，帶通輸出接近零但帶著
#: 雜訊，取平均會被這一大票稀釋掉。
TOP_PCT = 95.0


def gray(jpeg, box=None, crop=0.6):
    """JPEG → 灰階陣列。**半尺寸解碼**。

    實測 11.0 ms → 7.0 ms，而峰只移動 2 個單位。四分之一和八分之一幾乎沒有
    更快，卻把量測鈍化得很嚴重（峰谷比從 2.75 掉到 1.80 和 1.28）—— 因為
    被量的東西就是高頻。
    """
    im = Image.open(io.BytesIO(jpeg))
    # **小框不能半尺寸解碼。** 點對焦的框只有 36–55 px，砍半之後剩 18–27，
    # 低於下面那個 24 px 的下限就整個回 None —— 症狀是「這個框永遠量不到
    # 東西」，看起來像偵測壞了，其實是解碼把它縮沒了。
    # **小框一律全尺寸解碼。**
    #
    # 半尺寸把每一邊的像素砍半，砍掉的正是最細的高頻 —— 而最細的高頻正是
    # 分辨準焦與否的東西。實測同一個 73px 的點對焦框，在使用者手動對準的
    # 位置附近一格一格量：
    #
    #     半尺寸  峰 10234（離人眼 +12）  半高全寬 500
    #     全尺寸  峰 10228（離人眼  +6）  半高全寬 375
    #
    # 窄 25%，而且峰更靠近人眼判定的位置。曲線越窄，同樣的位置偏移造成的
    # 銳利度變化越大，也就是分辨力越強。
    #
    # 當初「半尺寸只讓峰移動 2 個單位」是在 280px 的臉框上驗的，那個尺寸
    # 砍半之後還有 140px，細節沒被砍到見骨。點對焦的框沒有這個餘裕。
    half_ok = box is None or min(box["w"], box["h"]) >= 160.0
    if half_ok:
        im.draft("L", (im.width // 2, im.height // 2))
    im = im.convert("L")
    if box is not None:
        s = im.width / 1620.0
        x, y = box["x"] * s, box["y"] * s
        w, h = box["w"] * s, box["h"] * s
        l, t = int(max(0, x)), int(max(0, y))
        rgt, bot = int(min(im.width, x + w)), int(min(im.height, y + h))
        if rgt - l < 24 or bot - t < 24:
            return None
        im = im.crop((l, t, rgt, bot))
    else:
        w, h = im.size
        cw, ch = int(w * crop), int(h * crop)
        im = im.crop(((w - cw) // 2, (h - ch) // 2,
                      (w + cw) // 2, (h + ch) // 2))
    a = np.asarray(im, np.float32)
    return None if a.mean() < 8 else (im, a)


# ── 算子 ────────────────────────────────────────────────────────────────
def _dog(im):
    lo = np.asarray(im.filter(ImageFilter.GaussianBlur(BAND_LO)), np.float32)
    hi = np.asarray(im.filter(ImageFilter.GaussianBlur(BAND_HI)), np.float32)
    return np.abs(lo - hi)


def bandpass(im, a):
    """高斯差帶通的平均。曾經是正式用的，2026-08-05 被 Tenengrad 變異數取代。"""
    return float(_dog(im).mean() / a.mean())


def bandpass_top(im, a):
    """帶通的高百分位 —— 只看稀少而強的邊緣，忽略雜訊底噪。

    這是**峰值對焦**在做的事：過門檻、塗色。差別只在我們不塗色，取平均。
    """
    b = _dog(im)
    return float(b[b >= np.percentile(b, TOP_PCT)].mean() / a.mean())


def variance(im, a):
    """灰階變異數（Pertuz 的 STA3）—— 文獻說雜訊魯棒性最高的一族。

    為什麼耐雜訊：`var(訊號+雜訊) = var(訊號) + var(雜訊)`，雜訊只加一個
    **固定偏移**，峰的位置不會偏，只有峰谷比被壓縮。相對地梯度和拉普拉斯
    是把雜訊**放大**（微分在高頻的增益）。

    除以平均值的平方才是無因次的，不然它隨曝光二次方變。
    """
    return float(a.var() / (a.mean() ** 2))


def tenengrad_var(im, a):
    """梯度大小的**變異數**（Pertuz 的 GRA7）—— 高雜訊下排第二。

    減掉平均等於**扣掉雜訊底噪**：雜訊讓每個像素都有一點梯度，那是一個
    幾乎均勻的偏移；銳利邊緣稀少但強，貢獻的是變異數。

    和 `bandpass_top`、和峰值對焦是同一個想法的三種寫法。
    """
    gx = np.zeros_like(a)
    gy = np.zeros_like(a)
    gx[:, 1:-1] = a[:, 2:] - a[:, :-2]
    gy[1:-1, :] = a[2:, :] - a[:-2, :]
    g = np.hypot(gx, gy)
    return float(g.var() / (a.mean() ** 2))


def laplacian(im, a):
    """修正拉普拉斯（Nayar，Pertuz 的 LAP2）—— 乾淨畫面下文獻的第一名。

    `|I*[1 -2 1]| + |I*[1 -2 1]ᵀ|`。沒有預平滑，所以預期它在暗處掉最快 ——
    放進來就是為了驗證文獻這句話在我們的硬體上成不成立。
    """
    lx = np.zeros_like(a)
    ly = np.zeros_like(a)
    lx[:, 1:-1] = np.abs(2 * a[:, 1:-1] - a[:, :-2] - a[:, 2:])
    ly[1:-1, :] = np.abs(2 * a[1:-1, :] - a[:-2, :] - a[2:, :])
    return float((lx + ly).mean() / a.mean())


def normalised(im, a):
    """**已知壞掉的那個** —— 留著當負對照。

    `(梯度 − 模糊後梯度) / 梯度`。它在全行程掃描上單調上升，最大值落在極度
    離焦處。任何新算子都必須在同一份資料上明確勝過它，不然就是我們的量測
    方法有問題，不是算子有問題。
    """
    g = np.abs(np.diff(a, axis=1)).mean()
    b = np.asarray(im.filter(ImageFilter.GaussianBlur(1.0)), np.float32)
    gb = np.abs(np.diff(b, axis=1)).mean()
    return float((g - gb) / max(g, 1e-6))


#: **正式用的算子：梯度大小的變異數（Tenengrad 變異數）。**
#:
#: 2026-08-05 在四份錄好的掃描資料上比較六個算子（`measure.py sharpness`），
#: 它全勝，而且在最難的那份（全行程 + ISO 12800）是原本帶通的 10 倍：
#:
#:     對比（峰/谷）      still   dark   still-wide2   dark-wide
#:     帶通（原本）       12.0×   1.7×      11.6×       18.2×
#:     Tenengrad 變異數  46.1×   6.7×      41.6×      186.9×
#:
#: 峰附近的陡度差更多。離峰一格（170 單位 ≈ 1.2 個景深）時：
#:
#:     帶通掉 2.4%      ← 在暗處幾乎埋在雜訊裡
#:     Tenengrad 掉 11%  ← 陡 4.6 倍
#:
#: 峰谷比講的是**找不找得到**，峰附近的陡度講的是**對得多準**。
#:
#: **用眼睛驗收過**：ISO 12800、位置精確的分段掃描，眼睛挑出 5810 那一格
#: （睫毛清楚、髮絲根根分開），而 Tenengrad 變異數的最大值就在那裡。
#: 灰階變異數指到 6150 —— 眼睛說那是最軟的一格之一。
#:
#: 成本一樣（6.16 ms 對 6.20 ms），全部落在半尺寸解碼裡。
DEFAULT = tenengrad_var

#: 名字 → 函式。`measure.py` 用這個做 A/B。
OPERATORS = {
    "帶通（現用）": bandpass,
    "帶通高百分位": bandpass_top,
    "灰階變異數": variance,
    "Tenengrad變異數": tenengrad_var,
    "修正拉普拉斯": laplacian,
    "正規化（壞的）": normalised,
}


def measure(jpeg, box=None, op=None):
    got = gray(jpeg, box)
    return None if got is None else (op or DEFAULT)(*got)
