"""拿錄下來的真實移動，離線重跑控制器 —— 調參不必再請人在鏡頭前走。

為什麼需要：每次改一個參數就要人走 45 秒，而每次走法都不一樣。實測連續三次
比較都得到「RMS 308 → 295 → ?」這種分不出訊號的結果，因為兩次量的不是同一
件事。改到後來根本不知道是變好還是變壞。

能離線重跑，是因為**臉寬不受對焦影響**（見 FINDINGS：從無限遠到近端都偵測
得到，寬度不隨失焦改變）。所以錄下來的臉寬序列是控制器動不到的真值，可以
餵給任何一組參數重跑，得到可比較的數字。

不能離線重跑的：散景修偏差。那需要在**當時那個位置**拍到的畫面，換了控制器
就換了位置，畫面也就不存在了。所以這裡評的是控制的那一半 —— 而速度正是住
在那一半。

    ../.venv/bin/python follow.py --seconds 90 --log /tmp/take1.jsonl
    ../.venv/bin/python replay.py /tmp/take1.jsonl --sweep lead
"""
import argparse
import json
import sys

import numpy as np

import lens
import predict
from client import request

def load(path):
    """讀 follow.py --log 寫的 JSONL：(時間, 原始臉寬)。

    刻意不吃印出來的文字。那裡的時間戳只有 0.1 秒解析度，重放時樣本會被
    擠成每 0.1 秒一筆，預測器的視窗裝不滿而整個失效 —— 於是量出「前瞻沒有
    作用」，而那是假的。用平滑前的 width_raw：平滑本身是被評估的對象之一，
    不能先套在資料上。
    """
    out = []
    for line in open(path):
        line = line.strip()
        if not line:
            continue
        d = json.loads(line)
        if d.get("skip"):          # 被擋掉的幀只記錄，不進控制器
            continue
        out.append((d["t"], d["width_raw"]))
    if not out:
        raise SystemExit(f"{path} 裡沒有資料")
    return np.array(out)


def simulate(t, target, *, lead_s, window_s, smoothing, max_slew, deadband,
             rate_hz=60.0):
    """把目標序列餵給控制器，回傳每個時刻的實際位置。

    運動模型照 client.Motion：以 rate_hz 逼近目標，每步不超過 max_slew·dt。
    """
    pred = predict.Predictor(window_s=window_s, lead_s=lead_s)
    smoothed = None
    pos = float(target[0])
    out = np.empty_like(target)
    want = pos
    step = 1.0 / rate_hz
    next_motion = t[0]
    for i, (ti, tgt) in enumerate(zip(t, target)):
        smoothed = tgt if smoothed is None else (
            smoothing * smoothed + (1 - smoothing) * tgt)
        w = pred.predict(ti, smoothed)
        if abs(w - pos) > deadband:
            want = w
        # 追到這一幀為止的馬達運動
        while next_motion < ti:
            d = want - pos
            pos += float(np.clip(d, -max_slew * step, max_slew * step))
            next_motion += step
        out[i] = pos
    return out


def score(t, target, pos, dof_half, pipeline_s):
    """評分用的真值要往前移一個管線延遲。

    錄到的臉寬反映的是 pipeline_s 之前的世界，所以「時刻 t 該對在哪」等於
    目標序列在 t + pipeline_s 的值。控制器看到的仍然是延遲的版本 —— 那才是
    它實際的處境。

    少了這一步，重放會獎勵「不要補延遲」，而那正好是錯的結論：第一版就這樣
    告訴我前瞻 0 最好。
    """
    truth = np.interp(t + pipeline_s, t, target)
    err = truth - pos
    keep = t > t[0] + 0.25 * (t[-1] - t[0])      # 開頭的收斂不算
    e = err[keep]
    return {"rms": float(np.sqrt((e ** 2).mean())),
            "dof": float((np.abs(e) <= dof_half).mean() * 100),
            "max": float(np.abs(e).max())}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("log")
    ap.add_argument("--sweep", choices=["lead", "smoothing", "slew", "window"])
    args = ap.parse_args()

    st = request("GET", "/api/status")
    prof = lens.load(st)
    if prof is None:
        raise SystemExit("這顆鏡頭還沒學過 —— 先用 follow.py 正常跑一分鐘，"
                         "它會自己學好")
    lo, hi = st["focus_range"]

    data = load(args.log)
    # 時間戳只印到 0.1 秒，同一刻會有好幾筆 —— 內插和梯度都需要嚴格遞增
    t, width = data[:, 0], data[:, 1]
    keep = np.concatenate([[True], np.diff(t) > 1e-6])
    t, width = t[keep], width[keep]
    target = np.array([lens.position_for_width(w, prof["p"], prof["q"],
                                               prof["inf_pos"], lo, hi)
                       for w in width])

    # 景深半寬，用這段資料的中位位置算（f/1.4）
    f_number = float(request("GET", "/api/settings")["settings"].get("aperture") or 1.4)
    focal = float((st.get("camera_status") or {}).get("lens_focal_mm") or 28.0)
    x = np.median(target) - prof["inf_pos"]
    grad = prof["p"] + 2 * prof["q"] * x
    dof_half = lens.tolerance_px(0.15, 1620, f_number, focal) / max(grad, 1e-9)

    print(f"{args.log}：{len(t)} 幀 / {t[-1]-t[0]:.0f} 秒   "
          f"目標速度中位數 {np.median(np.abs(np.gradient(target, t))):.0f}/秒")
    print(f"景深半寬 {dof_half:.0f} 單位（f/{f_number}，{focal:.0f}mm）\n")

    base = dict(lead_s=predict.LEAD_S, window_s=predict.WINDOW_S,
                smoothing=0.35, max_slew=2500.0, deadband=12.0)

    pipeline_s = 0.135          # 實測，見 follow.PIPELINE_MS
    if not args.sweep:
        r = score(t, target, simulate(t, target, **base), dof_half, pipeline_s)
        print(f"目前參數：RMS {r['rms']:.0f}   景深內 {r['dof']:.0f}%   "
              f"最大 {r['max']:.0f}")
        return 0

    grids = {"lead": ("lead_s", [0.0, 0.06, 0.12, 0.18, 0.24, 0.30, 0.40]),
             "smoothing": ("smoothing", [0.0, 0.2, 0.35, 0.5, 0.7, 0.85]),
             "slew": ("max_slew", [400, 800, 1500, 2500, 5000, 10000]),
             "window": ("window_s", [0.15, 0.25, 0.35, 0.45, 0.7, 1.0])}
    key, values = grids[args.sweep]
    print(f"{key:>12} {'RMS':>7} {'景深內':>8} {'最大':>7}")
    best = None
    for v in values:
        r = score(t, target, simulate(t, target, **{**base, key: v}),
                  dof_half, pipeline_s)
        mark = ""
        if best is None or r["rms"] < best[1]["rms"]:
            best = (v, r)
        print(f"{v:>12} {r['rms']:7.0f} {r['dof']:7.0f}% {r['max']:7.0f}{mark}")
    print(f"\n最好：{key} = {best[0]}   RMS {best[1]['rms']:.0f}   "
          f"景深內 {best[1]['dof']:.0f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
