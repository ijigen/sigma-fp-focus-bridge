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
#: 擬合殘差換算成位置單位之後，最多允許多少。景深半寬約 90 單位，取它的
#: 兩倍 —— 比這更差的曲線不值得存，存了會讓對焦系統性地偏掉而看不出來。
MAX_FIT_ERROR_UNITS = 180.0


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
        "pairs": [[float(p[0]), float(p[1])] for p in pairs],
    }
    STORE.parent.mkdir(parents=True, exist_ok=True)
    STORE.write_text(json.dumps(all_, indent=2, ensure_ascii=False))


#: 從一般使用的紀錄裡抽對應關係時用的參數。
LEARN_EDGES = (170, 210, 250, 300, 360, 430, 510, 610, 730, 900, 1120)
LEARN_MIN_SAMPLES = 60          # 每個臉寬區間至少要幾幀
LEARN_MIN_SPAN = 200.0          # 區間內的位置至少要掃過多少單位
#: 頂點的 95% 區間半寬上限。
#:
#: 曾經放寬到 400 並改成按 1/CI² 加權，理由是「六個區間分成兩群（CI 59–73
#: 和 315–325），硬門檻不是丟掉一半就是把兩群當成一樣可信」。**實測那樣
#: 更糟**：係數從 p=0.0890/q=2.15e-6 被拉到 p=0.0693/q=6.64e-6，而真機的
#: 銳利度全區間下降（0.345→0.292、0.290→0.228、0.166→0.121）。那三個不
#: 確定度大的點即使被降權，仍然把曲線帶偏了。
#:
#: 只用定得住的區間。加權仍然留著 —— 它在點都很準的時候近似等權，而
#: 殘差檢查用各點自己的不確定度衡量是對的（固定門檻會讓一個 ±315 的點
#: 把整條曲線判不及格）。
LEARN_MAX_CI = 250.0
LEARN_BOOTSTRAP = 300


#: 樣本存哪、留幾筆。跨場次累積 —— 單次執行往往湊不出足夠的散布，而且
#: 模型越準散布越小（跟焦誤差小＝同一個臉寬只出現在很窄的位置範圍），
#: 拋物線就擬不出頂點。那是對的行為：它只在需要的時候學。
SAMPLES = STORE.with_name("lens_samples.jsonl")
MAX_SAMPLES = 20000


def add_samples(status, rows):
    """把這次跑的樣本存起來，跨場次累積。"""
    if not rows:
        return
    sig = signature(status)
    SAMPLES.parent.mkdir(parents=True, exist_ok=True)
    with SAMPLES.open("a") as f:
        for w, pos, blur in rows:
            f.write(json.dumps([sig, round(float(w), 2), round(float(pos), 1),
                                round(float(blur), 5)]) + "\n")
    # 太長就砍掉最舊的
    try:
        lines = SAMPLES.read_text().splitlines()
        if len(lines) > MAX_SAMPLES:
            SAMPLES.write_text("\n".join(lines[-MAX_SAMPLES:]) + "\n")
    except Exception:
        pass


def load_samples(status):
    """讀回這顆鏡頭累積的樣本。"""
    sig = signature(status)
    out = []
    try:
        for line in SAMPLES.read_text().splitlines():
            try:
                s, w, pos, blur = json.loads(line)
            except Exception:
                continue
            if s == sig:
                out.append((w, pos, blur))
    except FileNotFoundError:
        pass
    return out


def learn(rows, seed=7):
    """從一般使用的紀錄裡抽出「臉多寬 → 對焦在哪」。

    **不需要使用者配合任何步驟。** 站定量測那條路試過，站定本身就是問題：
    一次掃描要三秒半，人一定會晃，臉寬和掃出來的位置不是同一個瞬間的東西，
    而鎖住的量測框在人飄走之後會量到背景。實測那樣做出來的點，不管用哪種
    模型擬合殘差都是 270–320 單位，而景深只有 90。

    這裡靠的是跟焦本來就有的滯後：同一個臉寬會出現在一段位置範圍上，其中
    最銳利的那個位置就是答案。分臉寬區間各擬一條拋物線，用重抽樣確認頂點
    穩定 —— 拋物線很淺（R² 只有 0.01–0.07），但樣本上千，頂點仍然定得住，
    實測 95% 區間半寬 114–230 單位。

    rows: [(臉寬, 位置, 銳利度)]，銳利度已經濾掉動態模糊的那些。
    """
    import numpy as _np
    rng = _np.random.default_rng(seed)
    w = _np.array([r[0] for r in rows], float)
    pos = _np.array([r[1] for r in rows], float)
    b = _np.array([r[2] for r in rows], float)

    def vertex(P, B):
        c = _np.polyfit(P, B, 2)
        if c[0] >= 0:
            return None
        v = -c[1] / (2 * c[0])
        return v if P.min() <= v <= P.max() else None

    pairs = []
    for lo, hi in zip(LEARN_EDGES[:-1], LEARN_EDGES[1:]):
        m = (w >= lo) & (w < hi)
        if m.sum() < LEARN_MIN_SAMPLES:
            continue
        P, B = pos[m], b[m]
        if P.max() - P.min() < LEARN_MIN_SPAN:
            continue
        if vertex(P, B) is None:
            continue
        boot = []
        for _ in range(LEARN_BOOTSTRAP):
            i = rng.integers(0, len(P), len(P))
            v = vertex(P[i], B[i])
            if v is not None:
                boot.append(v)
        if len(boot) < LEARN_BOOTSTRAP * 0.6:
            continue
        q = _np.percentile(boot, [2.5, 97.5])
        ci = (q[1] - q[0]) / 2
        if ci > LEARN_MAX_CI:
            continue
        pairs.append((float(_np.median(w[m])), float(vertex(P, B)), float(ci)))
    return pairs


def positions_of(pairs):
    return [p[1] for p in pairs]


def fit(pairs, inf_pos):
    """臉寬 = p·x + q·x²。回傳 (p, q)，資料不合格就回 None。

    合格與否要擋在存檔之前。實測有一次相機自己的 AF 在近距離給了矛盾的答案
    （臉寬 725px 對到 12701，而更近的 899px 卻對到 8831 —— 臉更大位置卻更遠，
    物理上不可能），而程式無條件擬合、無條件存檔，結果比原本更糟。壞掉的
    設定檔比沒有設定檔危險，因為它看起來是好的。
    """
    if len(pairs) < MIN_POINTS:
        return None
    widths = [p[0] for p in pairs]
    if max(widths) / max(min(widths), 1e-6) < MIN_SPREAD:
        return None

    # 臉越大必然越近（位置越大）。排序之後看有沒有逆序 —— 大的逆序表示某一
    # 站量錯了，而一個錯的站足以毀掉整條曲線。
    #
    # 小逆序要放行：量測雜訊本來就會造成。實測好資料裡最大的逆序是 143 單位
    # （臉寬 139px 對到 4594、113px 對到 4737），而壞資料是 3870 單位，
    # 差 27 倍。門檻取「跨度的 12%」或 200 單位，兩者取大。
    positions = [p[1] for p in sorted(pairs)]
    span = max(positions) - min(positions)
    worst = max((a - b for a, b in zip(positions, positions[1:])), default=0.0)
    if worst > max(200.0, 0.12 * span):
        return None

    x = np.array([pos - inf_pos for pos in positions_of(pairs)], float)
    y = np.array(widths, float)
    # 按 1/CI² 加權：頂點定得準的區間多說話。沒帶 CI 的（手動給的點）等權。
    ci = np.array([(p[2] if len(p) > 2 else 1.0) for p in pairs], float)
    wt = 1.0 / np.maximum(ci, 1e-6) ** 2
    wt = wt / wt.mean()
    A = np.vstack([x, x * x]).T * wt[:, None] ** 0.5
    (p, q), *_ = np.linalg.lstsq(A, y * wt ** 0.5, rcond=None)
    if p <= 0:
        return None                 # 越近臉越大，斜率不可能是負的

    # 殘差要小到有意義。換算回位置單位比較好講：每個點的臉寬誤差除以該處的
    # 斜率，就是「這條曲線在這一點會把焦點放錯多少單位」。
    #
    # 拿它跟**那個點自己的不確定度**比，不是跟一個固定值比。一個 ±315 的點
    # 偏離 300 單位是正常的，用固定門檻會讓它把整條曲線判不及格。沒帶 CI 的
    # 點（手動給的）就用固定門檻。
    pred = p * x + q * x * x
    slope = p + 2 * q * x
    off = np.abs(y - pred) / np.maximum(slope, 1e-9)
    tol = np.maximum(ci * 1.5, MAX_FIT_ERROR_UNITS)
    if float(np.sqrt(((off / tol) ** 2).mean())) > 1.0:
        return None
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
