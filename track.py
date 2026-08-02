"""Hold focus on whatever is in the target region, without hunting.

The whole design follows from four measurements in FINDINGS.md:

  * the lens gives no direction from a single frame, so direction has to be
    measured by moving
  * a move of about 10% of the depth of field is enough to measure it, and
    cannot be seen
  * a command takes 193 ms to appear in the live view, so the wobble cannot
    alternate faster than about 1.4 Hz
  * the dominant noise is the subject breathing, not the sensor

So: square-wave wobble, measure only the frames that arrived after the dead
time, take the difference as the gradient, walk up it with a rate limit. Near
focus the gradient goes to zero and the loop stops on its own -- there is no
peak detector to overshoot and no search to get stuck in.

    .venv/bin/python focus_ai/track.py            # centre of frame
    .venv/bin/python focus_ai/track.py --dry-run  # measure, never move
"""
import argparse
import io
import json
import sys
import threading
import time

import numpy as np
from PIL import Image

from client import FrameStream, request, set_position

#: 相機宣告的對焦行程，開場會用實際值覆蓋
LO, HI = 5974, 11116

#: 位置 → 距離。從三個實測點擬合，見 FINDINGS.md
DIOPT_K, DIOPT_A, INF_POS = 5.447167e-04, 5.352094e-08, 5974

FOCAL_M, COC_M = 0.045, 0.030e-3

#: 相機管線的延遲：命令送出後，影像要這麼久才反映它。實測 193 ms。
#: 現在不再用「睡這麼久」的方式等 —— 每張影格自帶 pos_age_ms，超過這個
#: 值就代表它拍的是新位置。省下的是保守餘裕，而且遇到延遲變動會自動跟上。
PIPELINE_MS = 195
#: 每個相位要收幾張影格。死區之後才開始收，收滿就進下一個相位。
FRAMES_PER_PHASE = 5
#: 擺動幅度佔景深的比例。實測 10% 看不出來。
WOBBLE_DOF_FRACTION = 0.10
#: 位置變化的速率上限（單位／秒）。拉焦要看起來是人拉的。
MAX_SLEW = 350.0
#: 起始步長。方向一反轉就砍半，所以這個值只影響最初幾步有多快。
STEP_START = 300.0
#: 開場掃描的範圍與時間。窗口不是越大越好 —— 掃得越寬越容易掃到別的
#: 焦平面，而且每個位置分到的取樣越少。
SCAN_WINDOW, SCAN_SECONDS = 2400.0, 1.1
#: 步長下限。小於擺動幅度就沒有意義了 —— 量不出比擺動更細的位置差。
STEP_FLOOR_MULT = 1.0
#: 最近這幾步的位置全部落在這麼小的範圍內，就認定在峰值上了。
#: 先前是數掉頭次數，但掉頭大約每三步才一次，五步的窗口永遠湊不到三次，
#: 於是永遠不會停。看位置的離散度直接得多。
SETTLE_WINDOW = 6
SETTLE_SPREAD_MULT = 3.0
#: 保持狀態下，銳利度掉超過這個比例才重新啟動。
WAKE_DROP = 0.04
#: 差值要大過同位置變化的幾倍才算數。門檻來自當下實際量到的東西，
#: 不是寫死的比例 —— 場景對比、光線、主體活動程度都會改變雜訊。
CONFIDENCE_SIGMA = 1.5



def distance_m(position):
    x = max(1.0, position - INF_POS)
    return 1.0 / (DIOPT_K * x + DIOPT_A * x * x)


def depth_of_field_m(position, f_number):
    """景深總深度。無限遠側發散時回傳一個很大的數，不特別處理。"""
    d = distance_m(position)
    hyper = FOCAL_M ** 2 / (f_number * COC_M) + FOCAL_M
    near = d * (hyper - FOCAL_M) / (hyper + d - 2 * FOCAL_M)
    if d >= hyper:
        return 1e6
    far = d * (hyper - FOCAL_M) / (hyper - d)
    return far - near


def wobble_units(position, f_number):
    """要擺多少單位，才等於景深的 WOBBLE_DOF_FRACTION。

    用單位當預算是錯的 —— 同樣的步數在近端是很大一段景深、在遠端微不足道。
    景深比例才是看得見與否的判準，而景深由光圈和距離決定，兩者都已知。
    """
    want = depth_of_field_m(position, f_number) * WOBBLE_DOF_FRACTION
    for guess in range(1, 200):
        if abs(distance_m(position + guess) - distance_m(position)) >= want:
            return guess
    return 200


def parabolic_vertex(points):
    """三個 (位置, 銳利度) 點的拋物線頂點。

    只有中間那點最高時才有意義 —— 否則頂點在區間外，那不是內插是外推，
    而外推到一個沒量過的地方正是抽風的來源。
    """
    if len(points) < 3:
        return None
    (x1, y1), (x2, y2), (x3, y3) = points[-3:]
    if not (y2 >= y1 and y2 >= y3):
        return None
    denom = (x1 - x2) * (x1 - x3) * (x2 - x3)
    if abs(denom) < 1e-9:
        return None
    a = (x3 * (y2 - y1) + x2 * (y1 - y3) + x1 * (y3 - y2)) / denom
    b = (x3 * x3 * (y1 - y2) + x2 * x2 * (y3 - y1) + x1 * x1 * (y2 - y3)) / denom
    if abs(a) < 1e-12 or a > 0:          # a > 0 是開口向上，那是谷不是峰
        return None
    return -b / (2 * a)


def measure(jpeg, crop=0.4):
    """目標區域的銳利度，除以亮度。

    正規化不是裝飾：live view 的亮度會慢慢漂移，而未正規化的指標跟著漂，
    幅度大到會蓋過擺動訊號。

    用 draft 只解到一半尺度：快 36%（11.0 → 7.0 ms），峰值只差 2 個單位。
    再往下 1/4、1/8 雖然又快一點，但峰谷比從 2.75 掉到 1.80、1.28 ——
    高頻正是我們要量的東西，丟掉就沒得比了。
    （試過用 JPEG 檔案大小當代理，完全不行：相關係數 0.08。相機的編碼器
    會做位元率控制，大小反映的是碼率而不是內容。）
    """
    im = Image.open(io.BytesIO(jpeg))
    im.draft("L", (im.width // 2, im.height // 2))
    im = im.convert("L")
    w, h = im.size
    cw, ch = int(w * crop), int(h * crop)
    a = np.asarray(im.crop(((w - cw) // 2, (h - ch) // 2,
                            (w + cw) // 2, (h + ch) // 2)), np.float32)
    mean = a.mean()
    if mean < 8:
        return None
    grad = np.abs(np.diff(a, axis=1)).mean() + np.abs(np.diff(a, axis=0)).mean()
    return float(grad / mean), float(mean)


def sample_after_settling(stream, want=FRAMES_PER_PHASE, timeout=1.2):
    """收 want 張「確定反映最新位置」的影格。

    判斷依據是影格自帶的 pos_age_ms，不是我們睡了多久。早到的那些拍的是
    上一個位置，算進去等於拿舊資料當新資料。

    收「固定張數」而不是「固定時間」：時間窗口只有 150 ms 時，影格率稍微
    抖一下就湊不到樣本，實測有一半的週期因此作廢。
    """
    values, brightness = [], []
    until = time.time() + timeout
    while time.time() < until and len(values) < want:
        got = stream.take()
        if got is None:
            time.sleep(0.002)
            continue
        meta, jpeg = got
        age = meta.get("pos_age_ms")
        if age is None or age < PIPELINE_MS:
            continue                       # 還在管線裡，拍的是上一個位置
        m = measure(jpeg)
        if m:
            values.append(m[0])
            brightness.append(m[1])
    if len(values) < 3:
        return None
    # 亮度異常的影格丟掉 —— live view 偶爾會回一張在曝光切換中拍的
    b = np.array(brightness)
    keep = np.abs(b - np.median(b)) < 0.25 * np.median(b)
    if keep.sum() < 3:
        return None
    v = np.array(values)[keep]
    # 回傳平均值和它的標準誤。標準誤才是判斷「這個差值是不是真的」的依據。
    return float(v.mean()), float(v.std(ddof=1) / np.sqrt(len(v)))


def fast_scan(stream, lo, hi, seconds=1.6, samples=70):
    """一邊連續移動一邊取樣，掃完整個行程建出銳利度曲線。

    停下來量的話，每個位置都要付一次 195 ms 的管線延遲。一直移動的話，
    那個延遲只是一個固定的落後 —— 而落後可以算掉：一張影格反映的位置，
    是它拍攝時間往前推 195 ms 時的指令位置。

    所以不需要先知道方向，也不需要試探：整條曲線一次拿到，峰值直接看見。
    42 fps 掃完 5142 個單位大約 1.5 秒。
    """
    history = []                       # (下令時間, 位置)
    t0 = time.time()
    samples_out = []
    step_dt = seconds / samples
    next_cmd = t0

    while True:
        now = time.time()
        frac = (now - t0) / seconds
        if frac > 1.0 and now - t0 > seconds + PIPELINE_MS / 1000 + 0.1:
            break
        if now >= next_cmd and frac <= 1.0:
            pos = lo + (hi - lo) * frac
            set_position(pos)
            history.append((now, pos))
            next_cmd = now + step_dt

        got = stream.take()
        if got is None:
            time.sleep(0.001)
            continue
        meta, jpeg = got
        # 這張影像反映的是「拍攝時間往前推一個管線延遲」時的位置
        shown_at = meta["t"] - PIPELINE_MS / 1000
        pos = None
        for t, p in history:
            if t <= shown_at:
                pos = p
            else:
                break
        if pos is None:
            continue
        m = measure(jpeg)
        if m:
            samples_out.append((pos, m[0]))
    return samples_out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="量測並顯示，但不移動對焦")
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--no-scan", action="store_true",
                    help="跳過開場的全行程掃描，直接用逐步搜尋")
    args = ap.parse_args()

    global LO, HI
    status = request("GET", "/api/status")
    if not status.get("connected"):
        print("相機沒連上"); return 1
    if status.get("focus_range"):
        LO, HI = status["focus_range"]
    settings = request("GET", "/api/settings").get("settings", {})
    f_number = float(settings.get("aperture") or 2.0)

    base = float(status.get("focus_position") or (LO + HI) / 2)
    print(f"行程 {LO}–{HI}   起點 {base:.0f}   光圈 f/{f_number}")
    print(f"管線 {PIPELINE_MS} ms   每相位 {FRAMES_PER_PHASE} 張   "
          f"擺動 = 景深的 {WOBBLE_DOF_FRACTION*100:.0f}%")
    print(f"{'時間':>6} {'位置':>7} {'距離':>8} {'擺幅':>5} {'差值':>11} "
          f"{'信心':>7}   {'方向':>4} {'速度':>8}")

    stream = FrameStream()
    time.sleep(1.0)

    if not args.no_scan and not args.dry_run:
        # 只掃目前位置附近的窗口，不掃全行程。
        #
        # 全行程掃出來的是**全域**最高峰，而場景常常有好幾個焦平面（實測
        # 這個場景有兩個高度幾乎一樣的峰，相距 500 單位）。挑哪一個不是
        # 銳利度能回答的問題 —— 那要靠主體偵測。在那之前，「離現在最近的
        # 峰」比「最高的峰」更接近使用者的意圖。
        t_scan = time.time()
        half = SCAN_WINDOW / 2
        pts = fast_scan(stream, max(LO, base - half), min(HI, base + half),
                        seconds=SCAN_SECONDS)
        if len(pts) >= 10:
            pos_arr = np.array([p for p, _ in pts])
            val_arr = np.array([v for _, v in pts])
            order = np.argsort(pos_arr)
            pos_arr, val_arr = pos_arr[order], val_arr[order]
            # 平滑之後再取峰值：單張影格的雜訊會製造假峰。
            # 用 'valid' 並把索引補回去 —— 'same' 會在兩端用零填補，讓邊緣
            # 的值被稀釋，於是落在窗口邊緣的峰會被漏掉。實測就漏過一次：
            # 從 8400 出發時真正的峰在窗口邊上，掃描挑了錯的位置。
            k = min(5, max(1, len(val_arr) // 4))
            smooth = np.convolve(val_arr, np.ones(k) / k, mode="valid")
            peak_i = int(np.argmax(smooth)) + k // 2
            best = float(pos_arr[peak_i])

            # 掃描已經把整條曲線給我們了 —— 峰值附近三點擬合拋物線，直接
            # 落在頂點上，不必再一格格走過去。少了這一步，微調階段要 4.5 秒。
            if 0 < peak_i < len(pos_arr) - 1:
                vertex = parabolic_vertex([
                    (pos_arr[peak_i - 1], val_arr[peak_i - 1]),
                    (pos_arr[peak_i], val_arr[peak_i]),
                    (pos_arr[peak_i + 1], val_arr[peak_i + 1])])
                if vertex is not None and pos_arr[peak_i - 1] < vertex < pos_arr[peak_i + 1]:
                    best = float(vertex)
            base = float(np.clip(best, LO, HI))
            set_position(base)
            print(f"  全行程掃描 {len(pts)} 點 / {time.time()-t_scan:.1f}s"
                  f"  →  峰值 {base:.0f} ({distance_m(base)*100:.0f}cm)")
            step_start_override = 25.0
        else:
            print(f"  掃描只拿到 {len(pts)} 點，改用逐步搜尋")
            step_start_override = None
    else:
        step_start_override = None
    t0 = time.time()
    last_move = time.time()

    try:
        prev_value, direction = None, +1
        step_size = step_start_override or STEP_START
        history = []
        recent, holding, hold_ref = [], False, None
        while time.time() - t0 < args.seconds:
            amp = wobble_units(base, f_number)

            # 移動本身就是擺動。往前走一步之後量到的銳利度，跟上一步比，
            # 差值就是梯度 —— 不需要再額外擺一次。原本每個決策要跑完整的
            # A→B→B→A（1.6 秒），現在只要一步（0.33 秒）。
            #
            # ABBA 留給停下來之後偵測漂移用：那時位置不動，沒有「走一步」
            # 可以當訊號，才需要主動擺。
            if holding:
                # 停著不動，只看畫面有沒有變。變了才重新啟動 ——
                # 這是「不抽風」的另一半：沒有理由動的時候就完全不動。
                got = sample_after_settling(stream)
                if got is None:
                    continue
                value, spread = got
                drop = (hold_ref - value) / max(hold_ref, 1e-9)
                if drop > WAKE_DROP:
                    holding, prev_value = False, None
                    step_size, recent = STEP_START * 0.25, []
                    print(f"{time.time()-t0:6.1f} {base:7.0f} "
                          f"{distance_m(base)*100:7.1f}cm   ── 畫面變了，重新對焦 "
                          f"(掉 {drop*100:.1f}%)")
                else:
                    print(f"{time.time()-t0:6.1f} {base:7.0f} "
                          f"{distance_m(base)*100:7.1f}cm   保持 "
                          f"(變化 {drop*100:+.1f}%)")
                continue

            target = float(np.clip(base + direction * step_size, LO, HI))
            if not args.dry_run:
                set_position(target)
                base = target
            got = sample_after_settling(stream)
            if got is None:
                print("  影格不足，跳過這一輪")
                continue
            value, spread = got

            now = time.time()
            if prev_value is None:
                prev_value = value
                continue

            diff = value - prev_value
            se = max(spread, 0.002 * value)
            confident = abs(diff) > CONFIDENCE_SIGMA * se

            # 上升就繼續，下降就掉頭並把步長砍半。
            # 不用比例控制 —— 梯度大小不是離焦距離：曲線離焦遠時平坦、
            # 接近合焦時最陡，正比於梯度會變成「遠時慢、近時衝」。
            history.append((base, value))
            history = history[-3:]

            turned = False
            jumped = None
            if confident and diff < 0:
                # 越過峰值了。最後三點正好夾住它 —— 直接用拋物線求頂點，
                # 不要一步一步砍步長走回去。
                #
                # 砍半法要砍六次才從 300 收到 9，中間每次都會再越過峰值一次。
                # 三點擬合一次就到，之後只需要確認。
                jumped = parabolic_vertex(history)
                direction = -direction
                step_size = max(step_size * 0.5, amp * STEP_FLOOR_MULT)
                turned = True
            prev_value = value

            # 頂點必須落在那三個點的區間內才接受。落在外面就是外推 ——
            # 跳到一個沒量過的位置，而那正是抽風的來源。實測過：不檢查的話
            # 會出現從 7445 跳到 7089 這種倒退 356 單位的動作。
            if jumped is not None:
                xs = [x for x, _ in history]
                if min(xs) < jumped < max(xs):
                    base = float(np.clip(jumped, LO, HI))
                    if not args.dry_run:
                        set_position(base)
                    step_size = max(amp * STEP_FLOOR_MULT, (max(xs) - min(xs)) * 0.25)
                    prev_value = None
                    history = history[-1:]

            recent.append(base)
            recent = recent[-SETTLE_WINDOW:]
            spread = max(recent) - min(recent) if len(recent) == SETTLE_WINDOW else 1e9
            if (step_size <= amp * STEP_FLOOR_MULT
                    and spread <= amp * SETTLE_SPREAD_MULT):
                holding, hold_ref = True, value
                print(f"{now-t0:6.1f} {base:7.0f} {distance_m(base)*100:7.1f}cm"
                      f"   ══ 合焦，停止移動")
                continue

            mark = "掉頭" if turned else ("→近" if direction > 0 else "→遠")
            print(f"{now-t0:6.1f} {base:7.0f} {distance_m(base)*100:7.1f}cm "
                  f"{amp:5d} {diff:+11.8f} {abs(diff)/max(se,1e-12):6.1f}σ "
                  f"{'✓' if confident else '·'} {mark:>4} 步長{step_size:6.0f}")
    except KeyboardInterrupt:
        pass
    finally:
        stream.close()
        set_position(base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
