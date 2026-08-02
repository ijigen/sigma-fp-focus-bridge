"""每顆鏡頭自己的「臉多寬 → 對焦在哪」，學一次就存起來。

為什麼需要：位置↔距離那條曲線整個綁在鏡頭上。實測換一顆鏡頭之後，連對焦
行程都不一樣（45mm 是 5974–11116，28mm 是 3168–14296），而沿用舊常數的
預測偏掉平均 7.7 個景深 —— 五站沒有一站落在景深內。不是需要微調。

模型只有兩個係數，而且擬合它們不需要任何距離量測：

    1/距離 = K·x + A·x²          x = 位置 − 無限遠位置
    距離   = S / 臉的像素寬        S 一併吸收臉的實際大小與焦距
    ⇒ 臉的像素寬 = (S·K)·x + (S·A)·x²

距離消掉了。剩下的兩個係數，用「臉在畫面上多寬」對「真正的合焦位置」就擬
得出來，兩個都是相機和畫面自己有的東西。使用者不必量任何東西 —— 而要求
使用者拿捲尺校正，在拍片現場本來就不會發生。

無限遠位置直接取相機回報的行程下限：擬合出來的無限遠與行程下限只差 5 個
單位（見 FINDINGS.md 的 Position to distance），沒必要多一個自由度。

⚠️ 存起來的**尺度**同時含有鏡頭和當時那個人的臉。p 與 q 的比值才是純鏡頭
的性質（曲線形狀），整體乘數則是「鏡頭 × 這個人的臉多寬」。換人拍不必重學
—— follow.py 的隱形檢查會把那個乘數推到新的人身上，幾秒就收斂。分開存兩個
數字沒有意義：它們在數學上是同一個乘數，量不開。
"""
import json
import os
import pathlib

import numpy as np

#: 存哪裡。跟 bridge 的狀態目錄放一起 —— 使用者已經知道那個目錄的存在，
#: 而多一個位置就多一個「我的設定跑到哪去了」。
STORE = pathlib.Path(
    os.environ.get("SIGMA_FOCUS_AI_DIR",
                   pathlib.Path.home() / ".sigma_fp_bridge")) / "lenses.json"

#: 至少要幾個資料點才擬合。兩個係數理論上兩點就夠，但兩點會把雜訊當成曲率。
MIN_POINTS = 4
#: 資料點的臉寬要橫跨多大範圍才算夠開。全擠在同一個距離的話，二次項是雜訊。
MIN_SPREAD = 1.6


def signature(status: dict) -> str:
    """認鏡頭用的指紋。

    fp 不回報鏡頭型號，所以用「焦距 + 對焦行程」當指紋 —— 行程本身就很有
    辨識度（兩顆鏡頭差了 6000 個單位）。變焦鏡另外帶廣角與望遠端，免得
    同一顆鏡頭在不同焦段被當成同一組係數。
    """
    cam = status.get("camera_status") or {}
    lo, hi = status.get("focus_range") or (0, 0)
    return (f"{cam.get('lens_focal_mm')}-{cam.get('lens_wide_mm')}-"
            f"{cam.get('lens_tele_mm')}-{lo}-{hi}")


def _load_all() -> dict:
    try:
        return json.loads(STORE.read_text())
    except Exception:
        return {}


def load(status: dict):
    """回傳這顆鏡頭學到的東西，沒有就回 None。"""
    return _load_all().get(signature(status))


def save(status: dict, p: float, q: float, pairs: list) -> None:
    """存起來，連原始資料點一起 —— 之後多收到幾點可以重擬，不用從頭來。"""
    all_ = _load_all()
    lo, _ = status.get("focus_range") or (0, 0)
    cam = status.get("camera_status") or {}
    all_[signature(status)] = {
        "focal_mm": cam.get("lens_focal_mm"),
        "inf_pos": float(lo),
        "p": p, "q": q,
        "pairs": [[float(w), float(pos)] for w, pos in pairs],
    }
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(all_, indent=2, ensure_ascii=False))


def fit(pairs, inf_pos):
    """臉寬 = p·x + q·x²。回傳 (p, q)，資料不夠或不夠開就回 None。"""
    if len(pairs) < MIN_POINTS:
        return None
    widths = [w for w, _ in pairs]
    if max(widths) / max(min(widths), 1e-6) < MIN_SPREAD:
        return None
    x = np.array([pos - inf_pos for _, pos in pairs], float)
    y = np.array(widths, float)
    (p, q), *_ = np.linalg.lstsq(np.vstack([x, x * x]).T, y, rcond=None)
    if p <= 0:
        return None                 # 越近臉越大，斜率不可能是負的
    return float(p), float(q)


def position_for_width(width_px, p, q, inf_pos, lo, hi):
    """反解：臉這麼寬的話，該對在哪個位置。"""
    if abs(q) < 1e-12:
        x = width_px / p
    else:
        disc = p * p + 4 * q * width_px
        if disc < 0:
            return None
        x = (-p + np.sqrt(disc)) / (2 * q)
    return float(np.clip(inf_pos + x, lo, hi))


def tolerance_px(face_m, frame_w, f_number, focal_mm, coc_mm=0.030,
                 sensor_mm=36.0):
    """景深換算成「臉寬還能差幾個像素」。

    景深本來要絕對距離才算得出來，而我們刻意不量距離。但容許誤差寫在臉寬
    這個空間裡的時候，尺度 S 剛好消掉：

        容許臉寬誤差 = 臉實際寬 × 畫面寬 × 彌散圓 × 光圈值 / (感光元件寬 × 焦距)

    右邊沒有一項需要距離。
    """
    return (face_m * 1000.0) * frame_w * coc_mm * f_number / (sensor_mm * focal_mm)
