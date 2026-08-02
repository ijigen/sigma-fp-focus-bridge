"""不靠任何距離量測，把鏡頭的「臉多寬 → 對焦在哪」學出來。

FINDINGS 的「Position to distance」說這是每顆鏡頭要兩次量測：指著東西、對好焦、
說出它多遠，做兩次。但實際上不需要說出距離 ——

    1/距離 = K·x + A·x²          x = 位置 − 無限遠位置
    距離   = S / 臉的像素寬        S 一併吸收了臉的實際大小與焦距

兩式相乘，距離整個消掉：

    臉的像素寬 = (S·K)·x + (S·A)·x²

只剩兩個係數，而且擬合它們只需要「臉在畫面上多寬」和「那時候真正的合焦位置」，
兩個都是相機和畫面自己就有的東西。無限遠位置也不用猜：相機回報的行程下限與
擬合出來的無限遠只差 5 個單位（FINDINGS 記過），直接拿來用。

真正的合焦位置由**相機自己的自動對焦**提供。它慢、會來回搜尋，拍攝時不能用 ——
但拿來學一次鏡頭剛好：抽風一次，之後永遠不用再抽。自己掃比它慢，也比它不準。

這支程式是拿來驗證那個模型的。驗過之後，同一套擬合會搬進 follow.py 的隱形檢查，
在正常跟焦的過程中自己累積資料點 —— 到那時候就完全不需要任何步驟。

    ../.venv/bin/python lens_fit.py
"""
import sys
import time

import numpy as np

import detect
import lens
from client import FrameStream, request
from follow import fresh, sharpness

#: 相機的 AF 要停住多久才算對完，以及最多等多久。
AF_STILL_S, AF_TIMEOUT_S = 0.9, 12.0
#: 臉寬要變化多少才算換了一站。太小的話整批資料擠在同一個距離，
#: 擬合出來的曲率純粹是雜訊。
STATION_CHANGE = 0.16


def peak_position(stream, lo, hi):
    """叫相機自己對焦到臉上，回傳它停住的位置。

    比自己掃描準也快。自己掃的第一版還有個 bug：掃完沒把鏡頭跳回峰值，
    於是每一站的視窗都從上一站的右緣往外開，走出一串跟臉寬對不上的階梯。
    相機的 AF 沒有這個問題 —— 它就是停在合焦點上。

    回傳 None 表示它沒停下來（一直在搜尋，或根本沒找到臉）。
    """
    request("POST", "/api/focus/mode", {"mode": "AF_S"})
    request("POST", "/api/focus/mode", {"face_eye_af": "FaceOnly"})

    last, still_since, until = None, time.time(), time.time() + AF_TIMEOUT_S
    while time.time() < until:
        f = request("GET", "/api/focus")
        pos = f.get("focus_position")
        if pos is None:
            continue
        if last is None or abs(pos - last) > 4:
            last, still_since = pos, time.time()
        elif time.time() - still_since >= AF_STILL_S:
            return float(pos)
        time.sleep(0.15)
    return None


def face_width(stream):
    """目前臉在畫面上的寬度。轉太多的臉不採信 —— 側臉的框量到的是頭的範圍。"""
    frames = fresh(stream, want=1, timeout=1.5, settled=False)
    if not frames:
        return None
    boxes, _ = detect.faces(frames[-1])
    if not boxes:
        return None
    return detect.trusted_width(max(boxes, key=lambda b: b["w"]))


def main():
    st = request("GET", "/api/status")
    if not st.get("connected"):
        print("相機沒連上")
        return 1
    lo, hi = st.get("focus_range") or (5974, 11116)
    cam = st.get("camera_status") or {}
    focal = cam.get("lens_focal_mm")
    inf_pos = float(lo)
    print(f"鏡頭 {focal} mm   行程 {lo}–{hi}   無限遠取行程下限 {inf_pos:.0f}")
    print("請在鏡頭前來回走動：走到一個距離、站定兩三秒，等相機對到你，再換下一個。")
    print("距離差越開越好（最近到最遠都走一遍）。收滿五站就會自己擬合。\n")

    stream = FrameStream()
    pairs = []
    try:
        last_w = None
        while len(pairs) < 5:
            w = face_width(stream)
            if w is None:
                time.sleep(0.2)
                continue
            if last_w is not None and abs(w - last_w) / last_w < STATION_CHANGE:
                time.sleep(0.2)
                continue
            time.sleep(0.6)                      # 等站定
            w2 = face_width(stream)
            if w2 is None or abs(w2 - w) / w > 0.06:
                continue                         # 還在動，等一下再說
            pos = peak_position(stream, lo, hi)
            if pos is None:
                print("  相機沒對上（一直在搜尋），換個位置再試")
                continue
            pairs.append((w2, pos))
            last_w = w2
            print(f"  第 {len(pairs)} 站   臉寬 {w2:6.1f}px   合焦位置 {pos:7.0f}")
    finally:
        stream.close()

    if len(pairs) < 3:
        print("資料點不夠，擬合不了")
        return 1

    got = lens.fit(pairs, inf_pos)
    if got is None:
        print("資料點不夠開（臉寬範圍太窄），擬不出曲率")
        return 1
    p, q = got
    resid = [w - (p * (pos - inf_pos) + q * (pos - inf_pos) ** 2)
             for w, pos in pairs]
    print(f"\n擬合   臉寬 = {p:.6g}·x + {q:.6g}·x²   （x = 位置 − {inf_pos:.0f}）")
    print(f"{'臉寬':>9} {'實測位置':>9} {'預測位置':>9} {'差':>7}")
    for (w, pos), r in zip(pairs, resid):
        pred = lens.position_for_width(w, p, q, inf_pos, lo, hi)
        cell = f"{pred:9.0f}" if pred is not None else f"{'解不出':>9}"
        diff = f"{pos - pred:+7.0f}" if pred is not None else f"{'—':>7}"
        print(f"{w:9.1f} {pos:9.0f} {cell} {diff}")

    # 對照組：沿用舊鏡頭的常數會預測到哪裡。臉寬用 follow.py 自己修正到的
    # 15 cm，對它最有利。
    from follow import position_for, distance_from_face
    print("\n對照：沿用舊鏡頭常數（45mm、臉寬 15cm）的預測")
    print(f"{'臉寬':>9} {'實測位置':>9} {'舊常數':>9} {'差':>7}")
    for w, pos in pairs:
        old = position_for(distance_from_face(w, 1620, 0.15))
        print(f"{w:9.1f} {pos:9.0f} {old:9.0f} {pos - old:+7.0f}")
    lens.save(st, p, q, pairs)
    print(f"\n存到 {lens.STORE}（鏡頭指紋 {lens.signature(st)}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
