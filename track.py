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
import subprocess
import sys
import threading
import time

import numpy as np
from PIL import Image

BASE = "http://localhost:1025"

#: 相機宣告的對焦行程，開場會用實際值覆蓋
LO, HI = 5974, 11116

#: 位置 → 距離。從三個實測點擬合，見 FINDINGS.md
DIOPT_K, DIOPT_A, INF_POS = 5.447167e-04, 5.352094e-08, 5974

FOCAL_M, COC_M = 0.045, 0.030e-3

#: 下指令到影像上看得到的時間。量到 193 ms，抓 210 留一點餘裕。
DEAD_TIME_S = 0.21
#: 每個相位要收幾張影格。死區之後才開始收，收滿就進下一個相位。
FRAMES_PER_PHASE = 5
#: 擺動幅度佔景深的比例。實測 10% 看不出來。
WOBBLE_DOF_FRACTION = 0.10
#: 位置變化的速率上限（單位／秒）。拉焦要看起來是人拉的。
MAX_SLEW = 350.0
#: 起始步長。方向一反轉就砍半，所以這個值只影響最初幾步有多快。
STEP_START = 300.0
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



def api(method, path, body=None, timeout=20):
    cmd = ["curl", "-s", "--max-time", str(timeout), "-X", method, BASE + path]
    if body is not None:
        cmd += ["-H", "Content-Type: application/json", "-d", json.dumps(body)]
    out = subprocess.run(cmd, capture_output=True).stdout
    try:
        return json.loads(out) if out else {}
    except Exception:
        return {}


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


class Stream:
    """背景讀 MJPEG，保留最新影格。

    永遠開著同一條連線。每次重開的話，一次握手就吃掉大半個半週期。
    """

    def __init__(self):
        self.proc = subprocess.Popen(
            ["curl", "-s", "--max-time", "3600", BASE + "/liveview.mjpeg"],
            stdout=subprocess.PIPE)
        self.latest = None
        self._stop = False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        buf = b""
        while not self._stop:
            chunk = self.proc.stdout.read(65536)
            if not chunk:
                break
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                b = buf.find(b"\xff\xd9", a + 2)
                if a < 0 or b < 0:
                    break
                self.latest = (time.time(), buf[a:b + 2])
                buf = buf[b + 2:]

    def close(self):
        self._stop = True
        self.proc.kill()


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


def sample_after_settling(stream, want=FRAMES_PER_PHASE, timeout=0.6):
    """只收「下指令並過了死區時間之後」到達的影格，收滿 want 張為止。

    早到的那些拍的是上一個位置，把它們算進去等於拿舊資料當新資料。

    收「固定張數」而不是「固定時間」：時間窗口只有 150 ms 時，影格率稍微
    抖一下就湊不到樣本，實測有一半的週期因此作廢。
    """
    values, brightness, seen = [], [], None
    until = time.time() + timeout
    while time.time() < until and len(values) < want:
        if stream.latest and stream.latest[0] != seen:
            seen = stream.latest[0]
            got = measure(stream.latest[1])
            if got:
                values.append(got[0])
                brightness.append(got[1])
        time.sleep(0.002)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="量測並顯示，但不移動對焦")
    ap.add_argument("--seconds", type=float, default=60.0)
    args = ap.parse_args()

    global LO, HI
    status = api("GET", "/api/status")
    if not status.get("connected"):
        print("相機沒連上"); return 1
    if status.get("focus_range"):
        LO, HI = status["focus_range"]
    settings = api("GET", "/api/settings").get("settings", {})
    f_number = float(settings.get("aperture") or 2.0)

    base = float(status.get("focus_position") or (LO + HI) / 2)
    print(f"行程 {LO}–{HI}   起點 {base:.0f}   光圈 f/{f_number}")
    print(f"死區 {DEAD_TIME_S*1000:.0f} ms   每相位 {FRAMES_PER_PHASE} 張   "
          f"擺動 = 景深的 {WOBBLE_DOF_FRACTION*100:.0f}%")
    print(f"{'時間':>6} {'位置':>7} {'距離':>8} {'擺幅':>5} {'差值':>11} "
          f"{'信心':>7}   {'方向':>4} {'速度':>8}")

    stream = Stream()
    time.sleep(1.0)
    t0 = time.time()
    last_move = time.time()

    try:
        prev_value, direction, step_size = None, +1, STEP_START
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
                api("POST", "/api/focus", {"position": int(round(target))})
                base = target
            time.sleep(DEAD_TIME_S)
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
                        api("POST", "/api/focus", {"position": int(round(base))})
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
        api("POST", "/api/focus", {"position": int(round(base))})
    return 0


if __name__ == "__main__":
    sys.exit(main())
