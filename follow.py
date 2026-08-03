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
import json
import io
import sys
import time

import numpy as np
from PIL import Image

import defocus
import detect
import predict
import lens
from client import FrameStream, Motion, request, set_position
from track import fast_scan

#: 位置 → 距離。三個實測點擬合，見 FINDINGS.md。
#:
#: ⚠️ **這組數字綁在當時那顆鏡頭上。** 換一顆之後連對焦行程都不一樣
#: （45mm 是 5974–11116，28mm 是 3168–14296），沿用的預測平均偏掉 7.7 個
#: 景深，五站沒有一站落在景深內。所以只有在 lens.py 還沒學到這顆鏡頭時
#: 才會走到這裡，而且會講出來。
DIOPT_K, DIOPT_A, INF_POS = 5.447167e-04, 5.352094e-08, 5974
FOCAL_M, SENSOR_W_M = 0.045, 0.036

#: 成年人臉寬的起點。這只是起點 —— 追蹤過程中會自己修正到這個人的實際值。
DEFAULT_FACE_M = 0.14
#: 臉在影像上塗抹超過這麼多像素，這一幀就不拿來修偏差。
#:
#: 取垂直於移動方向的那一軸能拿掉一部分（衰減 2.17 → 1.74 倍），但拿不乾淨：
#: 方向分離只對純橫向平移有效，而人接近或遠離時影像在**縮放**，那是徑向
#: 塗抹，兩個軸都髒 —— 偏偏接近正是跟焦最吃緊的時候。頭部轉動同理。
#:
#: 資料指出更簡單的路。修正後塗抹 0–2 像素是 0.2389、2–5 是 0.2299，只差 4%
#: （換算約 11 單位的假失焦，在 90 單位的景深裡可以忽略）；斷崖在 5 像素之後
#: （5–10 掉到 0.1663，10 以上 0.1369）。所以門檻設在 5，超過就整幀不用。
#:
#: 代價是丟掉約三分之一的樣本。可以接受 —— 偏差是緩慢變化的常數，不需要
#: 每一幀都有貢獻，而餵進髒樣本會讓它往錯的方向跑。
MAX_SMEAR_PX = 5.0
#: 鏡頭自學：留多少幀、多久重擬一次。
#:
#: 這取代了「請使用者站五個位置量測」那條路。站定本身就是問題：一次掃描
#: 三秒半，人一定會晃，臉寬和掃出來的位置不是同一個瞬間的東西。從一般使用
#: 的紀錄抽反而更準（實測 RMS 55 對上站定量測的 159，景深半寬 90）。
LEARN_KEEP, LEARN_EVERY_S = 6000, 60.0
#: 還沒學過的鏡頭多久試一次。比 LEARN_EVERY_S 短 —— 那時候每一秒都在對錯的
#: 地方，早一點學起來就早一點好。
LEARN_FIRST_S = 20.0
#: 散景那條路多久沒擬出東西，才回頭用擺動。這段時間內主體等於沒在動 ——
#: 而擺動正是為了在沒有調變的時候製造調變。
BIAS_STALE_S = 8.0
#: 每隔多久做一次隱形檢查。
#:
#: 沒有校正階段。要求使用者站著不動讓系統校正，在拍片現場是不可能的，
#: 而且那幾秒正好是每個鏡頭的開頭。改成在正常追蹤中順便做：擺動 8 個
#: 單位（景深的 10%，實測看不見）問「現在在峰值上嗎」，答案拿去修正
#: **臉寬那個常數**，不是修正位置。常數是這個人的性質，修好就不用再問。
CHECK_EVERY_S = 2.0
#: 每次檢查最多把常數改動這麼多。一次修完會被單次量測的雜訊帶偏；
#: 慢慢收斂在幾次檢查內就夠準，而那幾次都在正常拍攝中發生。
CHECK_GAIN = 0.25
#: 擺動幅度佔景深的比例。實測 10% 看不出來。
WOBBLE_DOF_FRACTION = 0.10
FOCAL_M_LENS, COC_M = 0.045, 0.030e-3

#: 相機管線延遲，影格要這麼久才反映新位置。
#:
#: 實測 135 ms（大步跳一次對焦，看模糊指標第幾張開始變；n=5，範圍 74–270，
#: 散布來自影格 33 ms 的量化）。原本寫 195 是保守估計 —— 而它同時被拿去當
#: 預測的前瞻量，於是外推過頭。
PIPELINE_MS = 135
#: 每秒送幾次位置。每一筆都是一筆 PTP 交易，跟 live view 搶同一條 USB 通道，
#: 而對焦是最高優先權、影格是最低 —— 實測 60/秒時，bridge 偶爾整整 240 ms
#: 抓不到影格（沒在對焦時最大只有 39 ms）。
#:
#: 那個停頓就是使用者看到的「live 好 lag」：MJPEG 不丟影格，每次停頓之後
#: 積壓的影格照順序播完，延遲永久留下來，而且每停一次加一次。
#:
#: 離線重放：30/秒 和 60/秒 幾乎一模一樣（兩段素材 RMS 124 對 122、
#: 211 對 212）。送慢一半不花代價，那就別佔著通道。
MOTION_HZ = 30.0
#: 位置變化的速率上限（單位／秒）。拉焦要看起來是人拉的，不是硬體限制 ——
#: 實測馬達跑得到 19000–21500 單位/秒。離線重放：400 → 2500 大幅改善，
#: 5000 之後飽和。
#:
#: 原本是 400，而人正常走動就要 600 以上，所以它一直在飽和：主體以 −584
#: 單位/秒移動時，跟焦誤差一路擴大到 −247，而 f/1.4 的景深只有 ±100。
#: 限速的目的是不要看起來像在抽動，不是慢到跟不上人走路。
MAX_SLEW = 5000.0
#: 小於這個距離就不動 —— 每次微幅修正都是一次 PTP 交易和一次馬達動作。
DEADBAND = 12.0
#: 臉寬每秒最多變幾倍。超過就是偵測錯了，不是人在動。
#:
#: 這裡要的是**相對**變化率，不是絕對像素數。臉寬的變化率 = 臉寬 × 速度 /
#: 距離，除以臉寬之後剩下速度/距離 —— 跟臉在畫面上多大無關。
#:
#: 原本用絕對值 900 px/秒，那換算成相對率會隨臉變大而越來越嚴：臉寬 300px
#: 時允許每秒 3 倍，600px 時只剩 1.5 倍。於是人靠近到 0.67 m 以內、以 1 m/s
#: 移動就被擋掉 —— **合法的接近被判成偵測錯誤，連續丟幀，焦點就凍在那裡**。
#: 使用者回報的「臉太靠近就卡在某個地方，明明相機可以拍更近」就是這個。
#:
#: 6 倍/秒 允許 1 m/s 靠近到 0.17 m（比鏡頭的最近對焦距離還近）。真正的偵測
#: 跳動分得很開：實測 134→290px 出現在同一幀，換算每秒 35 倍，而正常移動的
#: 90 分位只有 1.3–2.1 倍。
MAX_WIDTH_RATE_REL = 6.0

#: 臉寬的低通 —— 現在關掉。
#:
#: 離線重放掃出來：0.0 最好（RMS 148），每加一點都變差，0.85 是 340。平滑
#: 交給 predict.py 的線性擬合就夠了，那個同時做到平滑和消滯後，指數平滑只能
#: 二選一；再疊一層只剩延遲。突發的偵測跳動由 MAX_WIDTH_RATE 擋，那是照物理
#: 上限擋的，比低通準。
WIDTH_SMOOTHING = 0.0
#: 眼睛多久偵測一次。它只影響顯示用的對焦點，不影響對焦位置。
EYES_EVERY_S = 0.33
#: 臉不見之後，要等多久才放棄並改對場景。
#:
#: 拍片時人轉個身、低頭、走出畫面一下再回來是常態，而那段時間裡焦點
#: 應該**待在原地**。焦點自己跑掉比暫時沒對到主體嚴重得多 —— 前者毀掉
#: 整個鏡頭，後者只是那一兩秒不夠銳利。
#:
#: 分兩種情況，因為它們的含意不同：
#:   人還在畫面裡（只是臉轉開）→ 幾乎可以無限等，他沒有走
#:   人也不見了               → 場景可能真的換了，等短一點
HOLD_WITH_BODY_S = 12.0
HOLD_WITHOUT_BODY_S = 4.0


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


def wobble_units(position, f_number):
    """擺多少單位等於景深的 WOBBLE_DOF_FRACTION。

    用單位當預算是錯的：同樣的步數在近端是一大段景深、在遠端微不足道。
    看得見與否的判準是景深比例，而景深由光圈和距離決定，兩者都已知。
    """
    d = distance_m(position)
    hyper = FOCAL_M_LENS ** 2 / (f_number * COC_M) + FOCAL_M_LENS
    if d >= hyper:
        return 40
    near = d * (hyper - FOCAL_M_LENS) / (hyper + d - 2 * FOCAL_M_LENS)
    far = d * (hyper - FOCAL_M_LENS) / (hyper - d)
    want = (far - near) * WOBBLE_DOF_FRACTION
    for guess in range(1, 200):
        if abs(distance_m(position + guess) - distance_m(position)) >= want:
            return guess
    return 200


def check_and_correct(stream, motion, base, face_m, f_number, lo, hi,
                      prof=None, focal_mm=45.0, frame_w=1620):
    """隱形檢查：現在是不是在峰值上？偏了就修常數，不是修位置。

    用 A→B→B→A 的順序，線性漂移自己抵消，而同位置的那一對給出「在比較
    的時間尺度上」的雜訊 —— 主體自己會動，用單一相位內的離散度當門檻會
    把主體的動作讀成對焦訊號（實測會出現 235σ 的假信心）。

    回傳修正後的 face_m，判斷不出來就原樣回傳。
    """
    amp = (wobble_units_learned(base, prof, f_number, focal_mm, frame_w, face_m)
           if prof else wobble_units(base, f_number))
    vals = []
    # 用 jump 而不是 go —— 擺動要立刻到位才量得準，走斜坡的話量到的是
    # 移動途中的模糊。而且不能直接呼叫 set_position，那會跟運動執行緒
    # 互相覆蓋。
    for phase in (+1, -1, -1, +1):
        motion.jump(float(np.clip(base + phase * amp, lo, hi)))
        frames = fresh(stream, want=3)
        if not frames:
            motion.jump(base)
            return face_m, None, amp
        boxes, _ = detect.faces(frames[-1])
        if not boxes:
            motion.jump(base)
            return face_m, None, amp
        v = sharpness(frames[-1], max(boxes, key=lambda b: b["w"]))
        if v is None:
            motion.jump(base)
            return face_m, None, amp
        vals.append(v)
    motion.jump(base)

    s1, s2, s3, s4 = vals
    diff = (s1 + s4) / 2 - (s2 + s3) / 2
    noise = float(np.hypot(s1 - s4, s2 - s3) / np.sqrt(2))
    scale = sum(vals) / 4
    if abs(diff) <= 1.5 * max(noise, 0.002 * scale):
        return face_m, 0.0, amp          # 已經在峰值上，常數是對的

    # diff > 0 表示位置再大一點更銳利 = 真正的主體比我們以為的更近
    #  = 我們把距離估大了 = 臉寬的假設值太大。反之亦然。
    rel = float(np.clip(diff / max(scale, 1e-9) * 40.0, -0.3, 0.3))
    return face_m * (1.0 - CHECK_GAIN * rel), rel, amp


def wobble_units_learned(base, prof, f_number, focal_mm, frame_w, face_m):
    """學到的模型下，擺多少單位等於景深的 WOBBLE_DOF_FRACTION。

    景深本來要絕對距離才算得出來，而學鏡頭那條路刻意不量距離。繞法是把
    容許誤差寫在「臉寬像素」這個空間裡 —— 那裡的尺度剛好消掉（見
    lens.tolerance_px）。再除以「一個位置單位改變多少臉寬」，就回到位置單位。
    """
    x = max(1.0, base - prof["inf_pos"])
    grad = prof["p"] + 2 * prof["q"] * x
    half = lens.tolerance_px(face_m, frame_w, f_number, focal_mm) / max(grad, 1e-9)
    return max(2.0, round(half * 2 * WOBBLE_DOF_FRACTION))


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


def fresh_with_meta(stream, timeout=1.0):
    """收一張影格，連同它的 metadata。

    模糊值必須配到**拍攝當下**的位置，不是現在的位置 —— 管線延遲 195 ms，
    這段時間裡運動執行緒以 60/s 在推，配錯的話拋物線會被抹平。
    """
    until = time.time() + timeout
    while time.time() < until:
        got = stream.take()
        if got is not None:
            return got
        time.sleep(0.002)
    return None, None


def fresh(stream, want=1, timeout=1.0, settled=True):
    """收影格。settled=True 表示只要「確定反映最新位置」的那些。

    追蹤時要 settled=False。運動執行緒以 60/s 持續微調位置，所以位置永遠
    是「剛剛才變的」，pos_age_ms 一直很小 —— 用穩定條件去濾，一張都收不到，
    每次都空等到逾時。實測 8 秒只跑出一次更新。

    量測時才要 settled=True：擺動和掃描都是「移到某處、停下、量」，那時
    早到的影格拍的是上一個位置，算進去等於拿舊資料當新資料。
    """
    out, until = [], time.time() + timeout
    while time.time() < until and len(out) < want:
        got = stream.take()
        if got is None:
            time.sleep(0.002)
            continue
        meta, jpeg = got
        if not settled or (meta.get("pos_age_ms") or 0) >= PIPELINE_MS:
            out.append(jpeg)
    return out


def target_point(frame_w, frame_h, face, eyes):
    """要對在哪裡：有眼睛就對眼睛，否則對臉框中心偏上。"""
    if eyes:
        xs = [p[0] for p in eyes.values()]
        ys = [p[1] for p in eyes.values()]
        return sum(xs) / len(xs), sum(ys) / len(ys)
    return face["cx"], face["y"] + face["h"] * 0.4


def main():
    ap = argparse.ArgumentParser()
    # 預設一直跑到 Ctrl-C。原本預設 60 秒，而使用者看到的是「運行久一點就會
    # 閃退」—— 它其實是跑完了。一個跟焦程式跑一分鐘自己關掉，沒有人會把那
    # 讀成「正常結束」。
    ap.add_argument("--seconds", type=float, default=None,
                    help="跑幾秒後自己停。不給就一直跑到 Ctrl-C")
    ap.add_argument("--log", help="把每一幀寫成 JSONL，給 replay.py 重跑用")
    ap.add_argument("--ab", metavar="p,q",
                    help="每 5 秒在存檔的鏡頭模型和這一組之間切換，做對照實驗。"
                         "兩個模型輪流面對同一段移動，才比得出來 —— 分兩次跑"
                         "各走一趟，走法不同，比到的是走法不是模型")
    ap.add_argument("--face-cm", type=float, default=None,
                    help="已知臉寬（公分），給了就跳過校正")
    args = ap.parse_args()

    st = request("GET", "/api/status")
    if not st.get("connected"):
        print("相機沒連上")
        return 1
    lo, hi = st.get("focus_range") or (5974, 11116)
    base = float(st.get("focus_position") or (lo + hi) / 2)
    focal_mm = float((st.get("camera_status") or {}).get("lens_focal_mm") or 45.0)

    # 這顆鏡頭學過了嗎？沒有的話還是能跑，但要講清楚它在用別顆鏡頭的常數。
    # 鏡頭是在一般使用中自己學的 —— 不需要使用者配合任何步驟。每一幀的
    # （臉寬, 位置, 銳利度）都留著，累積夠了就重擬一次（見 lens.learn）。
    learn_rows, last_learn = [], time.time()
    alt = None
    if args.ab:
        pv, qv = (float(v) for v in args.ab.split(","))
        alt = {"p": pv, "q": qv, "inf_pos": float(lo)}
        print(f"對照實驗：每 5 秒切換   A = 存檔的   B = p={pv:.5g} q={qv:.3g}")
    base_prof, ab_which = None, "A"

    bias = defocus.BiasTracker()
    ahead = predict.Predictor()
    prof = lens.load(st)
    if prof is None:
        print(f"⚠️  沒有這顆鏡頭（{focal_mm:.0f}mm，行程 {lo}–{hi}）的資料，"
              f"改用舊鏡頭的常數。")
        print("   實測那樣平均偏掉 7.7 個景深。正常用一分鐘左右它就會自己"
              "學好並存起來，不需要你做任何事。")

    # 給 replay.py 用的記錄。不要去刮印出來的文字 —— 那裡的時間戳只有 0.1 秒
    # 解析度，重放時把樣本擠成每 0.1 秒一筆，預測器的視窗因此裝不滿而整個
    # 失效，量出來的「前瞻無用」是假的。這是同一個原因造成的第三個假結論。
    logf = open(args.log, "w") if args.log else None

    stream = FrameStream()
    motion = Motion(base, rate_hz=MOTION_HZ, max_slew=MAX_SLEW)
    time.sleep(1.2)

    settings = request("GET", "/api/settings").get("settings", {})
    f_number = float(settings.get("aperture") or 2.0)
    face_m = (args.face_cm / 100.0) if args.face_cm else DEFAULT_FACE_M
    last_check = time.time()
    smoothed_px = None
    lost_since, last_report = None, 0.0
    last_face, last_width_t = None, time.time()
    last_eyes_t, eyes = 0.0, None
    last_bias_fit = time.time()
    prev_cx, prev_cy, last_face_t = None, None, time.time()
    last = time.time()
    t0 = time.time()
    print(f"行程 {lo}–{hi}   起點 {base:.0f}   鏡頭 {focal_mm:.0f}mm"
          + (f"   已學（p={prof['p']:.4g}, q={prof['q']:.3g}）" if prof else ""))

    try:
        while args.seconds is None or time.time() - t0 < args.seconds:
            meta, jpeg = fresh_with_meta(stream, timeout=0.5)
            if jpeg is None:
                continue
            now_frame = time.time()
            if alt is not None:
                if base_prof is None:
                    base_prof = prof
                want_b = int((now_frame - t0) // 5.0) % 2 == 1
                ab_which = "B" if want_b else "A"
                prof = alt if want_b else base_prof
            boxes, size = detect.faces(jpeg)
            if not boxes:
                # 臉不見了。先看看人還在不在 —— 轉身跟走掉是兩回事。
                bodies, _ = detect.humans(jpeg)
                if logf:
                    logf.write(json.dumps({
                        "t": round(time.time() - t0, 4), "skip": "no_face",
                        "body": bool(bodies)}) + "\n")
                if lost_since is None:
                    lost_since = time.time()
                gone = time.time() - lost_since
                patience = HOLD_WITH_BODY_S if bodies else HOLD_WITHOUT_BODY_S
                if gone < patience:
                    if time.time() - last_report > 1.0:
                        last_report = time.time()
                        who = "人還在，只是臉轉開" if bodies else "人也不見了"
                        print(f"{time.time()-t0:6.1f}  保持 {base:.0f}"
                              f"（{who}，已 {gone:.1f}s / {patience:.0f}s）")
                    time.sleep(0.05)
                    continue
                # 等夠久了才改對場景。到這裡表示主體大概真的不在了。
                print(f"{time.time()-t0:6.1f}  {gone:.1f}s 沒有主體 —— 改對場景")
                pts = fast_scan(stream, lo, hi, seconds=1.6)
                if len(pts) >= 10:
                    arr = np.array(sorted(pts))
                    k = min(5, max(1, len(arr) // 4))
                    sm = np.convolve(arr[:, 1], np.ones(k) / k, mode="valid")
                    base = float(arr[int(np.argmax(sm)) + k // 2, 0])
                    motion.jump(base)
                    print(f"        掃描 {len(pts)} 點 → {base:.0f} "
                          f"({distance_m(base)*100:.0f}cm)")
                lost_since = None
                continue
            if lost_since is not None:
                # 臉回來了。不必重新校正 —— 臉寬是這個人的性質，不是這一幀的。
                print(f"{time.time()-t0:6.1f}  主體回來了（離開 "
                      f"{time.time()-lost_since:.1f}s），沿用原本的校正")
                lost_since = None
            # 挑「跟上一幀最像的那張臉」，不是最大的那張。兩個人同框時，
            # 取最大會在他們之間來回跳，而每次跳都是一次看得得見的拉焦。
            if last_face is None:
                face = max(boxes, key=lambda b: b["w"])
            else:
                def closeness(b):
                    dx = b["cx"] - last_face["cx"]
                    dy = (b["y"] + b["h"] / 2) - (last_face["y"] + last_face["h"] / 2)
                    dw = abs(b["w"] - last_face["w"]) / max(last_face["w"], 1e-6)
                    return (dx * dx + dy * dy) ** 0.5 / max(last_face["w"], 1e-6) + dw
                face = min(boxes, key=closeness)
            last_face = face
            frame_w = size[0]

            # 轉太多的那幾幀不拿來估距離。臉還在、對焦點還跟著，只是不更新
            # 距離 —— 人轉個頭不代表他移動了。
            usable = detect.trusted_width(face)
            # 物理上不可能的變化 = 偵測跳到別的東西上。丟掉這一幀的寬度，
            # 但畫面照收 —— 不然人真的快速接近時會被誤判成錯誤。
            if usable is not None and smoothed_px is not None:
                dt = max(now_frame - last_width_t, 1e-3)
                if abs(usable - smoothed_px) / dt / max(smoothed_px, 1e-6) \
                        > MAX_WIDTH_RATE_REL:
                    if logf:
                        logf.write(json.dumps({
                            "t": round(now_frame - t0, 4), "skip": "width_rate",
                            "width_raw": round(usable, 2),
                            "prev": round(smoothed_px, 2),
                            "rel": round(abs(usable - smoothed_px) / dt
                                         / max(smoothed_px, 1e-6), 2)}) + "\n")
                    if time.time() - last_report > 1.0:
                        last_report = time.time()
                        print(f"{time.time()-t0:6.1f}  臉寬 {smoothed_px:.0f}→"
                              f"{usable:.0f}px 一幀之內，物理上不可能 —— 丟掉這一幀")
                    continue
            if usable is None:
                # 轉太多，這一幀不更新距離。要說出來 —— 靜默跳過的話，
                # 使用者看到的是程式沒有反應，跟當掉分不出來。
                if time.time() - last_report > 1.0:
                    last_report = time.time()
                    import math
                    print(f"{time.time()-t0:6.1f}  保持 {base:.0f}"
                          f"（臉轉了 {abs(math.degrees(face['yaw'] or 0)):.0f}°，"
                          f"超過 {detect.MAX_TRUSTED_YAW_DEG:.0f}° 就不採信距離）")
                time.sleep(0.02)
                continue
            smoothed_px = (usable if smoothed_px is None else
                           WIDTH_SMOOTHING * smoothed_px
                           + (1 - WIDTH_SMOOTHING) * usable)
            last_width_t = now_frame

            # 距離只拿來顯示 —— 用相機回報的焦距，不是寫死的 45mm
            d = face_m * (focal_mm / 1000.0) * frame_w / (
                SENSOR_W_M * max(smoothed_px, 1e-6))
            # 銳利度要**不管有沒有鏡頭資料都量** —— 沒有資料的時候正是要學的
            # 時候。先前把這段放進 if prof 裡面，於是新鏡頭第一幀就 crash，
            # 而且永遠學不起來（雞生蛋）。
            #
            # 取垂直於移動方向的那一軸，把動態模糊排除掉（見 blurness）。
            # 兩個方向都被塗抹時（斜向移動）就整幀不採用 —— 沒有乾淨的軸可選，
            # 硬用等於拿動態模糊當失焦。
            shot_at = meta.get("pos")
            dt_f = max(now_frame - last_face_t, 1e-3)
            sx = abs(face["cx"] - prev_cx) / dt_f / 60.0 if prev_cx is not None else 0.0
            fcy = face["y"] + face["h"] / 2
            sy = abs(fcy - prev_cy) / dt_f / 60.0 if prev_cy is not None else 0.0
            axis = 0 if sx >= sy else 1
            blur = (defocus.blurness(jpeg, face, axis=axis)
                    if (sx * sx + sy * sy) ** 0.5 <= MAX_SMEAR_PX else None)
            prev_cx, prev_cy, last_face_t = face["cx"], fcy, now_frame

            # 幾何目標：學過的鏡頭用學到的曲線，沒學過的先借舊鏡頭的常數。
            # 兩條路都要接散景偏差修正 —— 冷啟動時尤其需要。
            #
            # 先前偏差修正綁在 if prof 裡面，於是沒學過的鏡頭完全沒有修正，
            # 焦點始終落在真正峰值的同一側，每個臉寬區間的銳利度都是單調的，
            # 擬不出頂點 —— 永遠學不起來。要找到峰值就必須在兩側都待過，而
            # 偏差修正正好會把焦點掃過去。
            if prof:
                geom = lens.position_for_width(
                    smoothed_px, prof["p"], prof["q"], prof["inf_pos"], lo, hi)
            else:
                geom = position_for(
                    distance_from_face(smoothed_px, frame_w, face_m))
            if geom is None:
                continue
            geom = float(np.clip(geom, lo, hi))
            # 散景把幾何的系統性偏差修掉。幾何有號但粗（155 單位），散景準
            # （10 單位）但沒有正負號 —— 合起來才夠用，而 f/1.4 的景深只有
            # ±100，光靠幾何是不夠的。
            if shot_at is not None:
                bias.add(time.time(), float(shot_at) - geom, blur)
            want = float(np.clip(
                ahead.predict(now_frame, geom + bias.bias()), lo, hi))

            now = time.time()
            last = now
            if blur is not None:
                learn_rows.append((usable, float(shot_at if shot_at is not None
                                                 else base), blur))
                if len(learn_rows) > LEARN_KEEP:
                    del learn_rows[:len(learn_rows) - LEARN_KEEP]
            # 沒有鏡頭資料時學得更勤 —— 那時候每一秒都在對錯的地方
            due = LEARN_EVERY_S if prof else LEARN_FIRST_S
            if alt is None and now - last_learn > due and len(learn_rows) > 200:
                last_learn = now
                lens.add_samples(st, learn_rows)
                learn_rows = []
                store = lens.load_samples(st)
                pairs = lens.learn(store)
                got = lens.fit(pairs, float(lo))
                if got:
                    lens.save(st, got[0], got[1], pairs)
                    prof = dict(prof or {}, p=got[0], q=got[1], inf_pos=float(lo))
                    print(f"        鏡頭自學更新：p={got[0]:.5g} q={got[1]:.3g}"
                          f"（累積 {len(store)} 幀，{len(pairs)} 個對應點）")

            fit = bias.update(now)
            if fit:
                print(f"        散景修正：誤差散布 {fit['spread']:.0f} 單位／"
                      f"{fit['n']} 幀 → 幾何偏差 {fit['bias']:+.0f}")
            delta = want - base
            # 只交代目標，斜坡由運動執行緒以 60/s 推 —— 決策 30/s、驅動
            # 60/s，兩者不必同步。
            if abs(delta) > DEADBAND:
                motion.go(want)
            base = motion.current

            # 隱形檢查。它會跳四個相位、每相位等影格，期間跟焦完全凍結 ——
            # 實測 90 秒的素材裡，27 次檢查加上其他停頓吃掉 72% 的時間，而
            # 迴圈本身的間隔中位數只有 34 ms。
            #
            # 散景偏差追蹤器做的是同一件事（修正尺度），而且是從主體自己的
            # 移動免費取得，不需要凍結。所以只有在它擬不出來的時候才擺動 ——
            # 那正是「主體靜止、什麼調變都沒有」的情況，也正是這個檢查當初
            # 存在的理由。
            if fit:
                last_bias_fit = now
            need_check = now - last_bias_fit > BIAS_STALE_S
            if (need_check and time.time() - last_check > CHECK_EVERY_S
                    and abs(delta) < DEADBAND * 3):
                last_check = time.time()
                new_m, rel, amp = check_and_correct(
                    stream, motion, base, face_m, f_number, lo, hi,
                    prof, focal_mm, frame_w)
                # 學過的鏡頭：修的是曲線的尺度，不是「臉寬」那個假設 ——
                # 尺度同時吸收臉的實際大小與焦距，兩者在數學上是同一個乘數。
                if prof and rel:
                    k = 1.0 - CHECK_GAIN * rel
                    prof = dict(prof, p=prof["p"] * k, q=prof["q"] * k)
                if rel is None:
                    print(f"        隱形檢查：判斷不出來（影格或偵測不足）")
                elif rel == 0.0:
                    print(f"        隱形檢查：擺動 {amp} 單位 → 已在峰值上，"
                          f"臉寬 {face_m*100:.1f} cm 不動")
                else:
                    print(f"        隱形檢查：擺動 {amp} 單位（看不見）"
                          f"  臉寬 {face_m*100:.1f} → {new_m*100:.1f} cm")
                face_m = new_m
                last = time.time()

            # 眼睛偵測要 11.7 ms，佔決策迴圈 CPU 的 35%，而它只影響「對焦點
            # 畫在哪」這個顯示值 —— 對焦位置完全不用它。降到 3/秒。
            if now - last_eyes_t > EYES_EVERY_S:
                last_eyes_t = now
                eyes_out, _ = detect.eyes(jpeg)
                eyes = eyes_out[0]["eyes"] if eyes_out else None
            tx, ty = target_point(frame_w, size[1], face, eyes)
            if logf:
                logf.write(json.dumps({
                    "t": round(now - t0, 4),
                    "shot_pos": meta.get("pos"),
                    "shot_age_ms": meta.get("pos_age_ms"),
                    "width_raw": round(usable, 2),
                    "width": round(smoothed_px, 2),
                    "yaw": round(float(face.get("yaw") or 0.0), 4),
                    "geom": round(geom, 1) if prof else None,
                    "bias": round(bias.bias(), 1),
                    "want": round(want, 1),
                    "pos": round(base, 1),
                    # 模糊值和臉在畫面上的位置都要記：動態模糊和失焦模糊對
                    # blurness 來說是同一件事，而 28mm／1/60 秒下，一個人以
                    # 0.5 m/s 橫向移動就塗抹 10.5 像素 —— 是容許彌散圓
                    # （1.35 像素）的八倍。要分辨得出來，得先看得到臉在畫面
                    # 上移動多快。
                    "ab": ab_which if alt is not None else None,
                    "blur": round(blur, 5) if blur is not None else None,
                    "cx": round(float(face["cx"]), 1),
                    "cy": round(float(face["y"] + face["h"] / 2), 1),
                }) + "\n")
            print(f"{now-t0:6.1f}  臉寬 {smoothed_px:5.1f}px  {d*100:6.1f}cm  "
                  f"目標 {want:7.0f}  現在 {base:7.0f}  差 {delta:+6.0f}  "
                  f"偏差 {bias.bias():+5.0f}  "
                  f"速度 {ahead.velocity:+6.0f}/s 預補 {ahead.lead:+5.0f}  "
                  f"對焦點 ({tx:.0f},{ty:.0f}) {'眼' if eyes else '臉'}")
    except KeyboardInterrupt:
        print("\n中斷")
    else:
        if args.seconds is not None:
            print(f"\n跑滿 {args.seconds:.0f} 秒，結束"
                  f"（不給 --seconds 就會一直跑到 Ctrl-C）")
    finally:
        if learn_rows:
            lens.add_samples(st, learn_rows)      # 沒滿一輪的也留著
        if logf:
            logf.close()
        motion.close()
        stream.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
