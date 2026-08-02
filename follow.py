"""跟著人的臉對焦。

架構來自量測，不是來自直覺（數字全在 FINDINGS.md）：

  * 臉寬不隨失焦改變，而且從無限遠對焦到近端都偵測得到 —— 所以幾何在
    任何失焦程度下都能用，不需要先掃描、也不需要判斷方向。
  * 幾何的誤差是 +42 到 +215 單位，而且是**系統性偏移**：來自假設的臉寬
    14 cm 與這個人實際臉寬的差。不是雜訊。
  * 所以擺動只用來校正那一個常數，不用來追蹤。校正完之後，純幾何連續
    跟人，鏡頭一次都不需要抖。

對焦點選眼睛而不是臉的中心 —— 臉框的中心落在鼻子上，而人像的慣例是眼睛。

    .venv/bin/python focus_ai/follow.py
    .venv/bin/python focus_ai/follow.py --face-cm 15.2   # 已知臉寬就跳過校正
"""
import argparse
import io
import sys
import time

import numpy as np
from PIL import Image

import detect
from client import FrameStream, request, set_position
from track import fast_scan

#: 位置 → 距離。三個實測點擬合，見 FINDINGS.md
DIOPT_K, DIOPT_A, INF_POS = 5.447167e-04, 5.352094e-08, 5974
FOCAL_M, SENSOR_W_M = 0.045, 0.036

#: 成年人臉寬的起點。校正會用實測值取代它。
DEFAULT_FACE_M = 0.14

#: 相機管線延遲，影格要這麼久才反映新位置
PIPELINE_MS = 195
#: 位置變化的速率上限（單位／秒）。拉焦要看起來是人拉的。
MAX_SLEW = 400.0
#: 小於這個距離就不動 —— 每次微幅修正都是一次 PTP 交易和一次馬達動作。
DEADBAND = 12.0
#: 臉寬的低通。偵測框每張都會抖幾個像素，直接餵進幾何會變成持續的抖動。
WIDTH_SMOOTHING = 0.75
#: 校正前要求主體多穩。校正要掃約 3 秒，人在那段時間裡移動的話，掃出來
#: 的合焦位置就不對應當初那個臉寬 —— 實測兩次校正解出 13.3 與 15.7 cm，
#: 差 18%，而那直接變成 18% 的距離誤差。
STILL_FRACTION, STILL_FRAMES = 0.02, 12
#: 連續這麼多張找不到臉，就用對比掃描把焦點帶回大致範圍。
#:
#: 偵測有作用範圍：一公尺外的人，鏡頭停在最近端（23.7 cm）時模糊到什麼
#: 都認不出來，幾何因此無法啟動。掃描不需要任何偵測就能把焦點帶進範圍，
#: 這是它在有了偵測之後仍然必要的唯一理由。
MISSES_BEFORE_SCAN = 12


def distance_m(position):
    x = max(1.0, position - INF_POS)
    return 1.0 / (DIOPT_K * x + DIOPT_A * x * x)


def position_for(distance_m_):
    t = 1.0 / max(distance_m_, 1e-6)
    disc = DIOPT_K ** 2 + 4 * DIOPT_A * t
    return INF_POS + (-DIOPT_K + np.sqrt(disc)) / (2 * DIOPT_A)


def distance_from_face(face_px, frame_w, face_m):
    """臉在畫面上佔多寬 → 距離。純幾何，跟失焦無關。"""
    return face_m * FOCAL_M * frame_w / (SENSOR_W_M * max(face_px, 1e-6))


def face_m_from(face_px, frame_w, distance_m_):
    """反過來：已知距離與像素寬，解出這個人的臉實際多寬。"""
    return distance_m_ * SENSOR_W_M * face_px / (FOCAL_M * frame_w)


def sharpness(jpeg, box=None):
    """指定區域的銳利度，除以亮度。

    區域用臉框而不是畫面中央 —— 場景常有好幾個焦平面，量錯地方就會對到
    別的東西上（實測過：兩個焦平面相距 500 單位、銳利度幾乎一樣）。
    """
    im = Image.open(io.BytesIO(jpeg))
    im.draft("L", (im.width // 2, im.height // 2))
    im = im.convert("L")
    scale = im.width / 1620.0
    if box is not None:
        x, y, w, h = (box["x"] * scale, box["y"] * scale,
                      box["w"] * scale, box["h"] * scale)
        left, top = int(max(0, x)), int(max(0, y))
        right, bottom = int(min(im.width, x + w)), int(min(im.height, y + h))
        if right - left < 16 or bottom - top < 16:
            return None
        im = im.crop((left, top, right, bottom))
    a = np.asarray(im, np.float32)
    mean = a.mean()
    if mean < 8:
        return None
    return float((np.abs(np.diff(a, axis=1)).mean()
                  + np.abs(np.diff(a, axis=0)).mean()) / mean)


def fresh(stream, want=1, timeout=1.0):
    """收 want 張確定反映最新位置的影格。"""
    out, until = [], time.time() + timeout
    while time.time() < until and len(out) < want:
        got = stream.take()
        if got is None:
            time.sleep(0.002)
            continue
        meta, jpeg = got
        if (meta.get("pos_age_ms") or 0) >= PIPELINE_MS:
            out.append(jpeg)
    return out


def target_point(frame_w, frame_h, face, eyes):
    """要對在哪裡：有眼睛就對眼睛，否則對臉框中心偏上。"""
    if eyes:
        xs = [p[0] for p in eyes.values()]
        ys = [p[1] for p in eyes.values()]
        return sum(xs) / len(xs), sum(ys) / len(ys)
    return face["cx"], face["y"] + face["h"] * 0.4


def calibrate(stream, face_px, frame_w, start_pos):
    """用對比法找到這張臉真正的合焦位置，反解出這個人的臉寬。

    只做一次。做完之後幾何就沒有偏差，追蹤階段一次都不需要再擺動 ——
    而「不需要擺動」正是不會抽風的根本原因。
    """
    guess = position_for(distance_from_face(face_px, frame_w, DEFAULT_FACE_M))
    best_pos, best_val = None, -1.0
    span, steps = 420.0, 13
    print(f"  校正：以幾何估計 {guess:.0f} 為中心掃 ±{span/2:.0f}")
    for i in range(steps):
        pos = float(np.clip(guess - span / 2 + span * i / (steps - 1),
                            INF_POS, 11116))
        set_position(pos)
        frames = fresh(stream, want=2)
        if not frames:
            continue
        boxes, size = detect.faces(frames[-1])
        if not boxes:
            continue
        v = sharpness(frames[-1], boxes[0])
        if v is None:
            continue
        if v > best_val:
            best_pos, best_val = pos, v
    if best_pos is None:
        return None
    d = distance_m(best_pos)
    return best_pos, d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=60.0)
    ap.add_argument("--face-cm", type=float, default=None,
                    help="已知臉寬（公分），給了就跳過校正")
    args = ap.parse_args()

    st = request("GET", "/api/status")
    if not st.get("connected"):
        print("相機沒連上")
        return 1
    lo, hi = st.get("focus_range") or (5974, 11116)
    base = float(st.get("focus_position") or (lo + hi) / 2)

    stream = FrameStream()
    time.sleep(1.2)

    face_m = None if args.face_cm is None else args.face_cm / 100.0
    smoothed_px = None
    recent_px = []
    misses = 0
    last = time.time()
    t0 = time.time()
    print(f"行程 {lo}–{hi}   起點 {base:.0f}")

    try:
        while time.time() - t0 < args.seconds:
            frames = fresh(stream)
            if not frames:
                continue
            jpeg = frames[-1]
            boxes, size = detect.faces(jpeg)
            if not boxes:
                misses += 1
                if misses >= MISSES_BEFORE_SCAN:
                    print(f"{time.time()-t0:6.1f}  偵測不到 —— 用對比掃描找回範圍")
                    pts = fast_scan(stream, lo, hi, seconds=1.6)
                    if len(pts) >= 10:
                        arr = np.array(sorted(pts))
                        k = min(5, max(1, len(arr) // 4))
                        sm = np.convolve(arr[:, 1], np.ones(k) / k, mode="valid")
                        base = float(arr[int(np.argmax(sm)) + k // 2, 0])
                        set_position(base)
                        print(f"        掃描 {len(pts)} 點 → {base:.0f} "
                              f"({distance_m(base)*100:.0f}cm)")
                    misses = 0
                else:
                    time.sleep(0.05)
                continue
            misses = 0
            face = max(boxes, key=lambda b: b["w"])
            frame_w = size[0]

            # 轉太多的那幾幀不拿來估距離。臉還在、對焦點還跟著，只是不更新
            # 距離 —— 人轉個頭不代表他移動了。
            usable = detect.trusted_width(face)
            if usable is None:
                time.sleep(0.02)
                continue
            smoothed_px = (usable if smoothed_px is None else
                           WIDTH_SMOOTHING * smoothed_px
                           + (1 - WIDTH_SMOOTHING) * usable)

            if face_m is None:
                # 先等人站定。移動中校正出來的臉寬是錯的，而那個錯誤會
                # 一路帶進之後所有的距離估計。
                recent_px.append(face["w"])
                recent_px = recent_px[-STILL_FRAMES:]
                if len(recent_px) < STILL_FRAMES:
                    continue
                spread = (max(recent_px) - min(recent_px)) / max(np.mean(recent_px), 1e-6)
                if spread > STILL_FRACTION:
                    print(f"{time.time()-t0:6.1f}  等待站定（臉寬變動 "
                          f"{spread*100:.1f}% > {STILL_FRACTION*100:.0f}%）")
                    time.sleep(0.1)
                    continue
                smoothed_px = float(np.mean(recent_px))
                got = calibrate(stream, smoothed_px, frame_w, base)
                if got is None:
                    print("  校正失敗，改用預設臉寬")
                    face_m = DEFAULT_FACE_M
                else:
                    best_pos, d = got
                    face_m = face_m_from(smoothed_px, frame_w, d)
                    base = best_pos
                    print(f"  校正完成：合焦 {best_pos:.0f} = {d*100:.1f}cm"
                          f"  →  這個人的臉寬 {face_m*100:.1f} cm")
                last = time.time()
                continue

            d = distance_from_face(smoothed_px, frame_w, face_m)
            want = float(np.clip(position_for(d), lo, hi))

            now = time.time()
            dt = max(now - last, 1e-3)
            last = now
            delta = want - base
            if abs(delta) > DEADBAND:
                step = float(np.clip(delta, -MAX_SLEW * dt, MAX_SLEW * dt))
                base += step
                set_position(base)

            eyes_out, _ = detect.eyes(jpeg)
            eyes = eyes_out[0]["eyes"] if eyes_out else None
            tx, ty = target_point(frame_w, size[1], face, eyes)
            print(f"{now-t0:6.1f}  臉寬 {smoothed_px:5.1f}px  {d*100:6.1f}cm  "
                  f"目標 {want:7.0f}  現在 {base:7.0f}  差 {delta:+6.0f}  "
                  f"對焦點 ({tx:.0f},{ty:.0f}) {'眼' if eyes else '臉'}")
    except KeyboardInterrupt:
        pass
    finally:
        stream.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
